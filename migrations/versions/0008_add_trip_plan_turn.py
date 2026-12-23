"""add trip_plans.turn

The turn the trip planner is working on in the background, with its
progress, or the last one that failed.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-23

"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '0008'
down_revision = '0007'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('trip_plans', schema=None) as batch_op:
        batch_op.add_column(sa.Column('turn', sa.JSON(), nullable=True))


def downgrade():
    with op.batch_alter_table('trip_plans', schema=None) as batch_op:
        batch_op.drop_column('turn')
