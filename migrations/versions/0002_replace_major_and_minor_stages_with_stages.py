"""replace major and minor stages with stages

Journeys used to be split into major stages (one per country) and minor
stages (the stops inside a country). Now a journey has one flat list of
stages, and each stage has a country.

How existing data is converted, per journey:

- Major stages are walked in their order, and inside each one its minor
  stages in their order. Each minor stage becomes a stage with the same id,
  the major stage's country and a position counted across the whole journey.
- Days of a major stage that its minor stages did not cover (including major
  stages without any minor stage) become one extra stage titled like the
  major stage, at the end of that major stage's stages. It has a budget of 0
  and an empty accommodation. That way no planned day and no dates shift.
- The transportation of a major stage (the arrival in that country) moves to
  the first stage of that country. A stage can now have several
  transportations.
- Spendings booked on a major stage's costs move to the costs of that first
  stage. Budgets of major stages and ``additional_info`` are dropped.
- Stages now share their travel day: a stage lasts from its arrival day to
  its departure day, which is the arrival day of the next stage. Existing
  dates are converted to that rule without moving any arrival day:
  - every stage keeps the start date of its minor stage (the extra stage of
    a major stage without minor stages takes the major stage's dates);
  - its end moves to the start of the next stage, e.g. a one-day stage on
    7 April followed by a stage from 8 April now lasts 7-8 April (2 days);
  - the first stage starts on the journey's start;
  - the last stage keeps its end;
  - durations are recounted from the dates.
  Recalculating the dates afterwards (as every change of a stage does)
  then gives the same dates. Stages without dates are placed after the
  previous stage, sharing its last day.

This migration cannot be reverted: restore the backup taken before it ran.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-09

"""
from datetime import timedelta
from itertools import pairwise

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None

TITLE_MAX_LENGTH = 50

# Lightweight table definitions for the data steps. They describe the tables
# as they are at that point of the migration, independent of app.models.
major_stages = sa.table(
    'major_stages',
    sa.column('id', sa.Integer), sa.column('title', sa.String),
    sa.column('duration_days', sa.Integer), sa.column('country', sa.String),
    sa.column('position', sa.Integer), sa.column('journey_id', sa.Integer),
    sa.column('scheduled_start_time', sa.DateTime), sa.column('scheduled_end_time', sa.DateTime),
)
minor_stages = sa.table(
    'minor_stages',
    sa.column('id', sa.Integer), sa.column('title', sa.String),
    sa.column('duration_days', sa.Integer), sa.column('position', sa.Integer),
    sa.column('major_stage_id', sa.Integer),
    sa.column('scheduled_start_time', sa.DateTime), sa.column('scheduled_end_time', sa.DateTime),
)
journeys = sa.table(
    'journeys',
    sa.column('id', sa.Integer), sa.column('scheduled_start_time', sa.DateTime),
)
stages = sa.table(
    'stages',
    sa.column('id', sa.Integer), sa.column('title', sa.String),
    sa.column('scheduled_start_time', sa.DateTime), sa.column('scheduled_end_time', sa.DateTime),
    sa.column('duration_days', sa.Integer), sa.column('position', sa.Integer),
    sa.column('country', sa.String), sa.column('journey_id', sa.Integer),
)
costs = sa.table(
    'costs',
    sa.column('id', sa.Integer), sa.column('budget', sa.Float),
    sa.column('spent_money', sa.Float), sa.column('money_exceeded', sa.Boolean),
    sa.column('journey_id', sa.Integer), sa.column('major_stage_id', sa.Integer),
    sa.column('minor_stage_id', sa.Integer), sa.column('stage_id', sa.Integer),
)
spendings = sa.table('spendings', sa.column('costs_id', sa.Integer))
transportations = sa.table(
    'transportations',
    sa.column('id', sa.Integer), sa.column('major_stage_id', sa.Integer),
    sa.column('minor_stage_id', sa.Integer), sa.column('stage_id', sa.Integer),
)
accommodations = sa.table(
    'accommodations',
    sa.column('place', sa.String), sa.column('costs', sa.Float),
    sa.column('booked', sa.Boolean), sa.column('stage_id', sa.Integer),
)


def _plan_stages(connection):
    """
    Computes the new stages from the old major and minor stages.

    Returns the rows for the ``stages`` table, the gap-filling stages that
    need costs and an accommodation, and for every major stage the id of
    the first stage of its country.
    """
    next_id = (connection.execute(sa.select(sa.func.max(minor_stages.c.id))).scalar() or 0) + 1
    rows, filler_ids, first_stage_of_major = [], [], {}

    for journey in connection.execute(sa.select(journeys)).all():
        majors = connection.execute(
            sa.select(major_stages)
            .where(major_stages.c.journey_id == journey.id)
            .order_by(major_stages.c.position, major_stages.c.id)
        ).all()

        position = 0
        start = journey.scheduled_start_time
        for major in majors:
            minors = connection.execute(
                sa.select(minor_stages)
                .where(minor_stages.c.major_stage_id == major.id)
                .order_by(minor_stages.c.position, minor_stages.c.id)
            ).all()
            entries = [
                (minor.id, minor.title, minor.duration_days, minor.scheduled_start_time, minor.scheduled_end_time)
                for minor in minors
            ]

            filler = _uncovered_part_of_major(major, minors)
            if filler is not None:
                entries.append((next_id, major.title[:TITLE_MAX_LENGTH], *filler))
                filler_ids.append(next_id)
                next_id += 1

            for index, (stage_id, title, duration, own_start, own_end) in enumerate(entries):
                if index == 0:
                    first_stage_of_major[major.id] = stage_id
                position += 1
                stage_start = own_start or start
                stage_end = own_end or stage_start + timedelta(days=duration - 1)
                rows.append({
                    'id': stage_id,
                    'title': title,
                    'scheduled_start_time': stage_start,
                    'scheduled_end_time': stage_end,
                    'duration_days': duration,
                    'position': position,
                    'country': major.country,
                    'journey_id': journey.id,
                })
                start = stage_end

        _share_travel_days([row for row in rows if row['journey_id'] == journey.id], journey.scheduled_start_time)

    return rows, filler_ids, first_stage_of_major


def _uncovered_part_of_major(major, minors):
    """
    The days of a major stage that its minor stages leave uncovered at its
    end, as ``(duration, start, end)`` of an extra stage, or None. Uses the
    dates where they exist, because old durations counted travel days
    inconsistently; the extra stage shares the last minor stage's last day.
    """
    if not minors:
        return major.duration_days, major.scheduled_start_time, major.scheduled_end_time
    last_end = minors[-1].scheduled_end_time
    if major.scheduled_end_time is not None and last_end is not None:
        uncovered_days = (major.scheduled_end_time - last_end).days
        return (uncovered_days + 1, last_end, major.scheduled_end_time) if uncovered_days > 0 else None
    covered_days = sum(minor.duration_days for minor in minors) - (len(minors) - 1)
    uncovered_days = major.duration_days - covered_days
    return (uncovered_days + 1, None, None) if uncovered_days > 0 else None


def _share_travel_days(journey_rows, journey_start):
    """
    Converts the dates of one journey's stages (in position order) to the
    shared-travel-day rule: start dates stay, each stage ends when the next
    one starts, the first starts with the journey. Durations follow the dates.
    """
    if not journey_rows:
        return
    journey_rows[0]['scheduled_start_time'] = journey_start
    for row, next_row in pairwise(journey_rows):
        row['scheduled_end_time'] = next_row['scheduled_start_time']
    for row in journey_rows:
        row['scheduled_end_time'] = max(row['scheduled_end_time'], row['scheduled_start_time'])
        row['duration_days'] = (row['scheduled_end_time'] - row['scheduled_start_time']).days + 1


def _move_major_stage_children(connection, first_stage_of_major):
    """Moves transportations and spendings of major stages to the first stage of their country."""
    for major_id, stage_id in first_stage_of_major.items():
        connection.execute(
            transportations.update()
            .where(transportations.c.major_stage_id == major_id)
            .values(stage_id=stage_id)
        )
        major_costs_ids = connection.execute(
            sa.select(costs.c.id).where(costs.c.major_stage_id == major_id)
        ).scalars().all()
        stage_costs_id = connection.execute(
            sa.select(costs.c.id).where(costs.c.stage_id == stage_id)
        ).scalar()
        if major_costs_ids and stage_costs_id is not None:
            connection.execute(
                spendings.update()
                .where(spendings.c.costs_id.in_(major_costs_ids))
                .values(costs_id=stage_costs_id)
            )


def _replace_column(table_name, old_column, ondelete, nullable=True):
    """Adds ``stage_id`` (referencing ``stages``), copies ``old_column`` into it and drops the old column."""
    with op.batch_alter_table(table_name) as batch_op:
        batch_op.add_column(sa.Column('stage_id', sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            op.f(f'{table_name}_stage_id_fkey'), 'stages', ['stage_id'], ['id'], ondelete=ondelete
        )
    if old_column is not None:
        op.execute(f'UPDATE {table_name} SET stage_id = {old_column} WHERE {old_column} IS NOT NULL')


def upgrade():
    connection = op.get_bind()

    op.create_table(
        'stages',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('title', sa.String(length=TITLE_MAX_LENGTH), nullable=False),
        sa.Column('scheduled_start_time', sa.DateTime(), nullable=True),
        sa.Column('scheduled_end_time', sa.DateTime(), nullable=True),
        sa.Column('duration_days', sa.Integer(), nullable=False),
        sa.Column('position', sa.Integer(), nullable=False),
        sa.Column('country', sa.String(), nullable=False),
        sa.Column('journey_id', sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(['journey_id'], ['journeys.id'], name=op.f('stages_journey_id_fkey'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('stages_pkey')),
    )

    rows, filler_ids, first_stage_of_major = _plan_stages(connection)
    if rows:
        op.bulk_insert(stages, rows)
    if connection.dialect.name == 'postgresql':
        # Ids were inserted explicitly, so move the id sequence past them.
        op.execute("SELECT setval(pg_get_serial_sequence('stages', 'id'), COALESCE((SELECT MAX(id) FROM stages), 0) + 1, false)")

    # Columns that pointed to minor stages now point to stages (same ids).
    _replace_column('costs', 'minor_stage_id', 'CASCADE')
    _replace_column('transportations', 'minor_stage_id', 'CASCADE')
    _replace_column('accommodations', 'minor_stage_id', 'CASCADE')
    _replace_column('activities', 'minor_stage_id', 'CASCADE')
    _replace_column('media', 'minor_stage_id', 'SET NULL')

    # Gap-filling stages need what every stage has: costs and an accommodation.
    for stage_id in filler_ids:
        connection.execute(costs.insert().values(budget=0, spent_money=0, money_exceeded=False, stage_id=stage_id))
        connection.execute(accommodations.insert().values(place='', costs=0, booked=False, stage_id=stage_id))

    _move_major_stage_children(connection, first_stage_of_major)

    # Costs of major stages (their budgets) are dropped. Their spendings were
    # moved above; any left over belonged to a major stage without stages.
    major_costs = sa.select(costs.c.id).where(costs.c.major_stage_id.is_not(None)).scalar_subquery()
    op.execute(spendings.delete().where(spendings.c.costs_id.in_(major_costs)))
    op.execute(costs.delete().where(costs.c.major_stage_id.is_not(None)))
    # A transportation always belongs to a stage now.
    op.execute(transportations.delete().where(transportations.c.stage_id.is_(None)))

    with op.batch_alter_table('costs') as batch_op:
        batch_op.drop_column('major_stage_id')
        batch_op.drop_column('minor_stage_id')
    with op.batch_alter_table('transportations') as batch_op:
        batch_op.drop_column('major_stage_id')
        batch_op.drop_column('minor_stage_id')
        batch_op.alter_column('stage_id', existing_type=sa.Integer(), nullable=False)
    for table_name in ('accommodations', 'activities', 'media'):
        with op.batch_alter_table(table_name) as batch_op:
            batch_op.drop_column('minor_stage_id')

    op.create_table(
        'stages_places_to_visit',
        sa.Column('stage_id', sa.Integer(), nullable=False),
        sa.Column('place_to_visit_id', sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(['place_to_visit_id'], ['places_to_visit.id'], name=op.f('stages_places_to_visit_place_to_visit_id_fkey'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['stage_id'], ['stages.id'], name=op.f('stages_places_to_visit_stage_id_fkey'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('stage_id', 'place_to_visit_id', name=op.f('stages_places_to_visit_pkey')),
    )
    op.execute(
        'INSERT INTO stages_places_to_visit (stage_id, place_to_visit_id) '
        'SELECT minor_stage_id, place_to_visit_id FROM minor_stages_places_to_visit'
    )

    op.drop_table('minor_stages_places_to_visit')
    op.drop_table('minor_stages')
    op.drop_table('major_stages')


def downgrade():
    raise NotImplementedError(
        'Major stages cannot be restored from stages. '
        'Restore the database backup taken before upgrading to 0002.'
    )
