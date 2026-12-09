"""
Tests for the database migrations in ``migrations/``.

The other tests build their schema with ``db.create_all()`` because that is
fast. Production uses the migrations instead, so these tests check that both
paths lead to the same schema: if a model changes without a matching
migration, ``test_migrations_match_models`` fails.

Each test uses its own SQLite file, separate from the in-memory database of
the other tests.
"""

from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from flask_migrate import downgrade, upgrade

from db import db
from server import create_app

MIGRATIONS_DIR = str(Path(__file__).resolve().parent.parent / "migrations")


@pytest.fixture()
def migration_app(tmp_path):
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "migration-test-secret",
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'migrations.db'}",
    })
    with app.app_context():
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


def test_migrations_can_be_reverted(migration_app):
    upgrade(directory=MIGRATIONS_DIR)
    downgrade(directory=MIGRATIONS_DIR, revision="base")

    tables = set(db.inspect(db.engine).get_table_names())
    assert tables <= {"alembic_version"}
