"""journey name unique per user

The name of a journey was unique across all users, so a user could not
create a journey (or import a trip draft) with a name another user already
had: the database rejected it with an error 500. The validators already
check that a name is unique among the user's own journeys and stages; the
database now enforces the same per user.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-22

"""
from alembic import op

# revision identifiers, used by Alembic.
revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('journeys') as batch_op:
        batch_op.drop_constraint('journeys_name_key', type_='unique')
        batch_op.create_unique_constraint('journeys_user_id_name_key', ['user_id', 'name'])


def downgrade():
    # Fails if two users have a journey with the same name by now
    with op.batch_alter_table('journeys') as batch_op:
        batch_op.drop_constraint('journeys_user_id_name_key', type_='unique')
        batch_op.create_unique_constraint('journeys_name_key', ['name'])
