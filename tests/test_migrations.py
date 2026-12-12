"""
Tests for the database migrations in ``migrations/``.

The other tests build their schema with ``db.create_all()`` because that is
fast. Production uses the migrations instead, so these tests check that both
paths lead to the same schema: if a model changes without a matching
migration, ``test_migrations_match_models`` fails.

``0002`` converts existing major and minor stages into stages. Its test
inserts data in the old schema with plain SQL (the old models no longer
exist), runs the migration and checks the converted data.

Each test uses its own SQLite file, separate from the in-memory database of
the other tests. To run them against PostgreSQL (as in production), point
``MIGRATION_TEST_DATABASE_URI`` to an empty, disposable database; its
``public`` schema is dropped before every test:

    MIGRATION_TEST_DATABASE_URI=postgresql+psycopg2://user:pw@localhost:5432/scratch         python -m pytest tests/test_migrations.py
"""

import os
from datetime import date, datetime
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from flask_migrate import downgrade, upgrade
from sqlalchemy import text

from db import db
from server import create_app

MIGRATIONS_DIR = str(Path(__file__).resolve().parent.parent / "migrations")


@pytest.fixture()
def migration_app(tmp_path):
    database_uri = os.getenv("MIGRATION_TEST_DATABASE_URI") or f"sqlite:///{tmp_path / 'migrations.db'}"
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "migration-test-secret",
        "SQLALCHEMY_DATABASE_URI": database_uri,
    })
    with app.app_context():
        if db.engine.dialect.name == "postgresql":
            with db.engine.begin() as connection:
                connection.execute(text("DROP SCHEMA public CASCADE"))
                connection.execute(text("CREATE SCHEMA public"))
        yield app
        db.session.remove()
        db.engine.dispose()


def _schema_differences():
    with db.engine.connect() as connection:
        context = MigrationContext.configure(connection, opts={"compare_type": True})
        return compare_metadata(context, db.metadata)


def test_migrations_match_models(migration_app):
    upgrade(directory=MIGRATIONS_DIR)

    assert _schema_differences() == []


def test_baseline_can_be_reverted(migration_app):
    upgrade(directory=MIGRATIONS_DIR, revision="0001")
    downgrade(directory=MIGRATIONS_DIR, revision="base")

    tables = set(db.inspect(db.engine).get_table_names())
    assert tables <= {"alembic_version"}


def test_stages_migration_refuses_to_revert(migration_app):
    """0002 drops data that cannot be restored; reverting must fail instead of guessing."""
    upgrade(directory=MIGRATIONS_DIR)

    with pytest.raises(SystemExit):
        downgrade(directory=MIGRATIONS_DIR, revision="0001")


# ---------------------------------------------------------------------------
# 0002: major and minor stages -> stages
# ---------------------------------------------------------------------------

JOURNEY_START = datetime(2027, 1, 1)


def _insert(connection, table, **values):
    columns = ", ".join(values)
    placeholders = ", ".join(f":{name}" for name in values)
    connection.execute(text(f"INSERT INTO {table} ({columns}) VALUES ({placeholders})"), values)


def _insert_old_data(connection):
    """
    One journey (14 days, Portugal and Spain) in the old schema:

    - Major stage "Portugal Coast" (6 days, budget 2000) with an arrival
      flight (major transportation) and a spending on its costs.
      - Minor stage 10 "Porto" (2 days) with costs, accommodation, activity,
        transportation, a medium and a place to visit.
      - Minor stage 11 "Lisbon" (3 days) with costs and accommodation.
      - 1 day of the major stage is not covered by minor stages.
    - Major stage "Spain Trip" (5 days) without minor stages, with an arrival train.
    """
    _insert(connection, "users", id=1, username="u", email="u@example.com", password="x")
    _insert(connection, "journeys", id=1, name="Iberia", scheduled_start_time=JOURNEY_START,
            duration_days=14, countries="Portugal, Spain", user_id=1)
    _insert(connection, "costs", id=1, journey_id=1, budget=5000, spent_money=0, money_exceeded=False)

    _insert(connection, "major_stages", id=1, title="Portugal Coast", duration_days=6, country="Portugal",
            position=1, journey_id=1, additional_info="Dropped by the migration")
    _insert(connection, "costs", id=2, major_stage_id=1, budget=2000, spent_money=0, money_exceeded=False)
    _insert(connection, "spendings", id=1, name="Taxi", amount=30, date=JOURNEY_START, category="Transport", costs_id=2)
    _insert(connection, "major_stages", id=2, title="Spain Trip", duration_days=5, country="Spain",
            position=2, journey_id=1)
    _insert(connection, "costs", id=3, major_stage_id=2, budget=1000, spent_money=0, money_exceeded=False)

    for minor_id, title, duration, position in ((10, "Porto", 2, 1), (11, "Lisbon", 3, 2)):
        _insert(connection, "minor_stages", id=minor_id, title=title, duration_days=duration,
                position=position, major_stage_id=1)
        _insert(connection, "costs", id=minor_id, minor_stage_id=minor_id, budget=300, spent_money=0, money_exceeded=False)
        _insert(connection, "accommodations", place=f"Hotel {title}", costs=100, booked=False, minor_stage_id=minor_id)

    _insert(connection, "activities", id=1, name="Tram 28", costs=5, booked=False, place="Porto", minor_stage_id=10)
    _insert(connection, "media", id=1, medium_type="image", url="https://example.com/1.jpg", favorite=False,
            timestamp=JOURNEY_START, storage_type="local", user_id=1, minor_stage_id=10)
    _insert(connection, "places_to_visit", id=1, name="Ribeira", visited=False, favorite=False, user_id=1)
    _insert(connection, "minor_stages_places_to_visit", minor_stage_id=10, place_to_visit_id=1)

    transport = {"type": "Flight", "start_time": JOURNEY_START, "arrival_time": JOURNEY_START,
                 "place_of_departure": "A", "place_of_arrival": "B", "transportation_costs": 100}
    _insert(connection, "transportations", id=1, major_stage_id=1, **transport)  # arrival in Portugal
    _insert(connection, "transportations", id=2, minor_stage_id=10, **transport)  # arrival in Porto
    _insert(connection, "transportations", id=3, major_stage_id=2, **transport)  # arrival in Spain

    if connection.dialect.name == "postgresql":
        # The ids above were set explicitly; move the sequences past them as real usage would have.
        for table in ("users", "journeys", "costs", "major_stages", "minor_stages", "spendings", "accommodations",
                      "activities", "media", "places_to_visit", "transportations"):
            connection.execute(text(
                f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), COALESCE((SELECT MAX(id) FROM {table}), 0) + 1, false)"
            ))


@pytest.fixture()
def migrated(migration_app):
    """Runs 0001, inserts the old data, runs 0002 and returns a connection for checks."""
    upgrade(directory=MIGRATIONS_DIR, revision="0001")
    with db.engine.begin() as connection:
        _insert_old_data(connection)
    upgrade(directory=MIGRATIONS_DIR, revision="0002")

    with db.engine.connect() as connection:
        yield connection


def _rows(connection, sql):
    """Rows as tuples; dates as ISO strings, as SQLite returns them."""
    return [
        tuple(value.isoformat() if isinstance(value, date) else value for value in row)
        for row in connection.execute(text(sql))
    ]


def test_stages_keep_ids_order_and_dates(migrated):
    stages = _rows(migrated, "SELECT id, title, country, position, duration_days, "
                             "date(scheduled_start_time), date(scheduled_end_time) FROM stages ORDER BY position")

    # Without dates in the old data, stages follow each other sharing their travel day
    porto, lisbon, portugal_rest, spain = stages
    assert porto == (10, "Porto", "Portugal", 1, 2, "2027-01-01", "2027-01-02")
    assert lisbon == (11, "Lisbon", "Portugal", 2, 3, "2027-01-02", "2027-01-04")
    # The 2 days of the major stage not covered by minor stages (5 and 6 January)
    # become a stage of its own, arriving on Lisbon's departure day
    assert portugal_rest[1:] == ("Portugal Coast", "Portugal", 3, 3, "2027-01-04", "2027-01-06")
    # A major stage without minor stages becomes one stage
    assert spain[1:] == ("Spain Trip", "Spain", 4, 5, "2027-01-06", "2027-01-10")


def test_children_of_minor_stages_move_to_their_stage(migrated):
    assert _rows(migrated, "SELECT stage_id FROM activities") == [(10,)]
    assert _rows(migrated, "SELECT stage_id FROM media") == [(10,)]
    assert _rows(migrated, "SELECT stage_id, place_to_visit_id FROM stages_places_to_visit") == [(10, 1)]
    assert _rows(migrated, "SELECT stage_id, place FROM accommodations WHERE stage_id IN (10, 11) ORDER BY stage_id") == [
        (10, "Hotel Porto"), (11, "Hotel Lisbon"),
    ]


def test_major_stage_transportation_becomes_arrival_of_first_stage_in_its_country(migrated):
    spain_stage_id = _rows(migrated, "SELECT id FROM stages WHERE title = 'Spain Trip'")[0][0]

    assert _rows(migrated, "SELECT id, stage_id FROM transportations ORDER BY id") == [
        (1, 10),  # arrival in Portugal -> Porto, which now has two arrivals
        (2, 10),
        (3, spain_stage_id),
    ]


def test_major_stage_costs_are_dropped_and_their_spendings_kept(migrated):
    # Journey costs (1) and costs of the four stages remain; the budgets of the major stages (2, 3) are gone
    costs = _rows(migrated, "SELECT id, journey_id, stage_id, budget FROM costs ORDER BY id")
    assert [row[0] for row in costs][:3] == [1, 10, 11]
    assert len(costs) == 5
    assert not any(row[0] in (2, 3) for row in costs)
    # Gap-filling stages get a budget of 0
    assert all(row[3] == 0 for row in costs if row[0] not in (1, 10, 11))
    # The taxi booked on the Portugal major stage moves to Porto's costs
    assert _rows(migrated, "SELECT costs_id FROM spendings") == [(10,)]


def test_gap_filling_stages_get_costs_and_an_empty_accommodation(migrated):
    filler_ids = [row[0] for row in _rows(migrated, "SELECT id FROM stages WHERE id NOT IN (10, 11)")]

    for stage_id in filler_ids:
        assert _rows(migrated, f"SELECT place, costs FROM accommodations WHERE stage_id = {stage_id}") == [("", 0)]
        assert len(_rows(migrated, f"SELECT id FROM costs WHERE stage_id = {stage_id}")) == 1


def test_old_tables_are_removed(migrated):
    tables = set(db.inspect(migrated).get_table_names())

    assert {"major_stages", "minor_stages", "minor_stages_places_to_visit"}.isdisjoint(tables)
    assert {"stages", "stages_places_to_visit"} <= tables


def test_new_stages_get_ids_after_the_migrated_ones(migrated):
    """The id sequence continues after the explicitly inserted ids."""
    migrated.execute(text(
        "INSERT INTO stages (title, duration_days, position, country, journey_id) VALUES ('New', 1, 5, 'Spain', 1)"
    ))
    new_id = _rows(migrated, "SELECT id FROM stages WHERE title = 'New'")[0][0]

    assert new_id > max(row[0] for row in _rows(migrated, "SELECT id FROM stages WHERE title != 'New'"))



def test_dates_are_converted_to_shared_travel_days(migration_app):
    """
    Data entered before dates were calculated: the first stage starts a day
    after the journey, Iguazu and Salta share their travel day, there is a
    free day before the last major stage, which has dates but no minor
    stages. Arrival days stay; each stage ends when the next one starts.
    """
    upgrade(directory=MIGRATIONS_DIR, revision="0001")
    with db.engine.begin() as connection:
        _insert(connection, "users", id=1, username="u", email="u@example.com", password="x")
        _insert(connection, "journeys", id=1, name="Argentina", scheduled_start_time=datetime(2026, 1, 11),
                duration_days=8, countries="Argentina", user_id=1)
        _insert(connection, "major_stages", id=1, title="North", duration_days=5, country="Argentina", position=1,
                journey_id=1, scheduled_start_time=datetime(2026, 1, 11), scheduled_end_time=datetime(2026, 1, 15))
        _insert(connection, "minor_stages", id=1, title="Iguazu", duration_days=3, position=1, major_stage_id=1,
                scheduled_start_time=datetime(2026, 1, 12), scheduled_end_time=datetime(2026, 1, 14))
        _insert(connection, "minor_stages", id=2, title="Salta", duration_days=2, position=2, major_stage_id=1,
                scheduled_start_time=datetime(2026, 1, 14), scheduled_end_time=datetime(2026, 1, 15))
        _insert(connection, "major_stages", id=2, title="Departure", duration_days=2, country="Argentina",
                position=2, journey_id=1,
                scheduled_start_time=datetime(2026, 1, 17), scheduled_end_time=datetime(2026, 1, 18))
    upgrade(directory=MIGRATIONS_DIR, revision="0002")

    with db.engine.connect() as connection:
        stages = _rows(connection, "SELECT title, date(scheduled_start_time), date(scheduled_end_time) "
                                   "FROM stages ORDER BY position")
        durations = _rows(connection, "SELECT duration_days FROM stages ORDER BY position")
    assert stages == [
        ("Iguazu", "2026-01-11", "2026-01-14"),  # starts with the journey
        ("Salta", "2026-01-14", "2026-01-17"),  # ends when Departure starts
        ("Departure", "2026-01-17", "2026-01-18"),
    ]
    assert durations == [(4,), (4,), (2,)]

# ---------------------------------------------------------------------------
# 0003: production schema drift
# ---------------------------------------------------------------------------

# The state of the production database before 0003, applied on top of 0001.
PRODUCTION_DRIFT = [
    "ALTER TABLE media RENAME CONSTRAINT media_pkey TO images_pkey",
    "ALTER TABLE media RENAME CONSTRAINT media_user_id_fkey TO fk_images_user",
    "ALTER TABLE media RENAME CONSTRAINT media_place_to_visit_id_fkey TO images_place_to_visit_id_fkey",
    ("ALTER TABLE media ADD CONSTRAINT fk_images_place_to_visit FOREIGN KEY (place_to_visit_id) "
     "REFERENCES places_to_visit(id) ON DELETE CASCADE"),
    "ALTER TABLE media DROP CONSTRAINT media_minor_stage_id_fkey",
    ("ALTER TABLE media ADD CONSTRAINT fk_images_minor_stage FOREIGN KEY (minor_stage_id) "
     "REFERENCES minor_stages(id) ON DELETE CASCADE"),
    "CREATE INDEX idx_images_minor_stage_id ON media (minor_stage_id)",
    "CREATE INDEX idx_images_place_to_visit_id ON media (place_to_visit_id)",
    "CREATE INDEX idx_images_user_id ON media (user_id)",
    "ALTER SEQUENCE media_id_seq RENAME TO images_id_seq",
    "COMMENT ON COLUMN media.asset_id IS 'Asset Id from the mobile device for a locally saved Medium'",
    "ALTER TABLE journeys ALTER COLUMN scheduled_start_time DROP NOT NULL",
]


def test_production_drift_is_aligned_with_the_models(migration_app):
    if db.engine.dialect.name != "postgresql":
        pytest.skip("the drift only exists in the PostgreSQL production database")
    upgrade(directory=MIGRATIONS_DIR, revision="0001")
    with db.engine.begin() as connection:
        for statement in PRODUCTION_DRIFT:
            connection.execute(text(statement))
    assert _schema_differences() != []

    upgrade(directory=MIGRATIONS_DIR)

    assert _schema_differences() == []
    inspector = db.inspect(db.engine)
    media_constraints = {fk["name"] for fk in inspector.get_foreign_keys("media")}
    media_constraints.add(inspector.get_pk_constraint("media")["name"])
    assert media_constraints == {
        "media_pkey", "media_user_id_fkey", "media_place_to_visit_id_fkey", "media_stage_id_fkey",
    }
    assert inspector.get_indexes("media") == []
    with db.engine.connect() as connection:
        assert connection.execute(text("SELECT pg_get_serial_sequence('media', 'id')")).scalar() == "public.media_id_seq"
