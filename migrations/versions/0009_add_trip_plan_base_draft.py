"""add trip_plans.base_draft

For trip plans that edit an existing journey: the journey as the planner
read it, so the changes can be shown and applied against it.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-30

"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '0009'
down_revision = '0008'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('trip_plans', schema=None) as batch_op:
        batch_op.add_column(sa.Column('base_draft', sa.JSON(), nullable=True))


def downgrade():
    with op.batch_alter_table('trip_plans', schema=None) as batch_op:
        batch_op.drop_column('base_draft')
