"""add journey_analyses

Stores the AI reports on a journey, so the app can show them again without
paying for a new one.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-21

"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('journey_analyses',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('summary', sa.Text(), nullable=False),
    sa.Column('findings', sa.JSON(), nullable=False),
    sa.Column('model', sa.String(length=60), nullable=False),
    sa.Column('cost_usd', sa.Float(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('journey_id', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['journey_id'], ['journeys.id'], name=op.f('journey_analyses_journey_id_fkey'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('journey_analyses_pkey'))
    )
    op.create_index(op.f('ix_journey_analyses_journey_id'), 'journey_analyses', ['journey_id'], unique=False)


def downgrade():
    op.drop_index(op.f('ix_journey_analyses_journey_id'), table_name='journey_analyses')
    op.drop_table('journey_analyses')
