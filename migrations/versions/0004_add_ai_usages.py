"""add ai_usages

Stores every paid AI request (feature, model, cost in USD), so the app can
show what the AI features have cost in total.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-20

"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('ai_usages',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('feature', sa.String(length=40), nullable=False),
    sa.Column('model', sa.String(length=60), nullable=False),
    sa.Column('cost_usd', sa.Float(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('ai_usages_user_id_fkey'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('ai_usages_pkey'))
    )
    op.create_index(op.f('ix_ai_usages_user_id'), 'ai_usages', ['user_id'], unique=False)


def downgrade():
    op.drop_index(op.f('ix_ai_usages_user_id'), table_name='ai_usages')
    op.drop_table('ai_usages')
