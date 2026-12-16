"""Tests for the default app configuration in server.py."""

import pytest

from db import db
from server import create_app


def test_engine_checks_and_recycles_pooled_connections():
    """Stale connections (e.g. after Neon suspended the database) are replaced before use."""
    app = create_app({"SQLALCHEMY_DATABASE_URI": "sqlite://"})

    assert app.config["SQLALCHEMY_ENGINE_OPTIONS"] == {"pool_pre_ping": True, "pool_recycle": 300}


@pytest.mark.parametrize(
    ("configured", "expected"),
    [
        ("postgresql://u:p@host/db?sslmode=require", "postgresql+psycopg2://u:p@host/db?sslmode=require"),
        ("postgres://u:p@host/db", "postgresql+psycopg2://u:p@host/db"),
        ("postgresql+psycopg2://u:p@host/db", "postgresql+psycopg2://u:p@host/db"),
        ("sqlite://", "sqlite://"),
    ],
)
def test_postgres_urls_use_the_installed_driver(configured, expected):
    """SQLAlchemy 2.1 looks for psycopg 3 in URLs without a driver; psycopg2 is installed."""
    app = create_app({"SQLALCHEMY_DATABASE_URI": configured})

    assert app.config["SQLALCHEMY_DATABASE_URI"] == expected
    with app.app_context():
        assert db.engine.url.render_as_string(hide_password=False) == expected
