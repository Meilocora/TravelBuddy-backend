"""align the production schema with the models

The production database was created before migrations existed, and its
``media`` table was changed by hand back when it was still called ``images``.
``flask db check`` on production therefore reported differences that a
database built from the migrations does not have:

- ``media`` still carries the names from the ``images`` era (``images_pkey``,
  ``fk_images_user``, ``images_place_to_visit_id_fkey``, ``images_id_seq``).
  They are renamed to the names the naming convention in ``db.py`` gives, so
  later migrations can refer to them.
- A second foreign key on ``media.place_to_visit_id``
  (``fk_images_place_to_visit``, ``ON DELETE CASCADE``) competed with the
  intended one (``SET NULL``): deleting a place also deleted its media. It is
  dropped, so media now keep existing without a place, as the model defines.
- Three hand-made indexes (``idx_images_*``) and a column comment on
  ``media.asset_id`` that the models do not define are dropped.
- ``journeys.scheduled_start_time`` becomes NOT NULL, as in the model.

The old foreign key on ``media.minor_stage_id`` (``CASCADE`` instead of
``SET NULL``) needs nothing here: ``0002`` drops that column.

Every step only runs where the old state is actually found, so databases
built from the migrations (and SQLite) are left unchanged. Nothing is
restored on downgrade: the old state was a mistake, not a version.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-12

"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None

# old name -> name given by the naming convention
MEDIA_CONSTRAINT_RENAMES = {
    'images_pkey': 'media_pkey',
    'fk_images_user': 'media_user_id_fkey',
    'images_place_to_visit_id_fkey': 'media_place_to_visit_id_fkey',
}
OBSOLETE_MEDIA_INDEXES = ('idx_images_minor_stage_id', 'idx_images_place_to_visit_id', 'idx_images_user_id')


def _media_constraint_names(connection):
    return set(connection.execute(sa.text(
        "SELECT conname FROM pg_constraint WHERE conrelid = 'media'::regclass"
    )).scalars())


def upgrade():
    connection = op.get_bind()
    if connection.dialect.name != 'postgresql':
        return

    constraint_names = _media_constraint_names(connection)
    if 'fk_images_place_to_visit' in constraint_names:
        op.execute('ALTER TABLE media DROP CONSTRAINT fk_images_place_to_visit')
    for old_name, new_name in MEDIA_CONSTRAINT_RENAMES.items():
        if old_name in constraint_names and new_name not in constraint_names:
            op.execute(f'ALTER TABLE media RENAME CONSTRAINT {old_name} TO {new_name}')

    for index_name in OBSOLETE_MEDIA_INDEXES:
        op.execute(f'DROP INDEX IF EXISTS {index_name}')
    op.execute('ALTER SEQUENCE IF EXISTS images_id_seq RENAME TO media_id_seq')
    op.execute('COMMENT ON COLUMN media.asset_id IS NULL')

    # Setting NOT NULL again on a column that already has it is a no-op.
    op.alter_column('journeys', 'scheduled_start_time', existing_type=sa.DateTime(), nullable=False)


def downgrade():
    pass
