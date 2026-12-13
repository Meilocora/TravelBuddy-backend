"""Tests for the default app configuration in server.py."""

from server import create_app


def test_engine_checks_and_recycles_pooled_connections():
    """Stale connections (e.g. after Neon suspended the database) are replaced before use."""
    app = create_app({"SQLALCHEMY_DATABASE_URI": "sqlite://"})

    assert app.config["SQLALCHEMY_ENGINE_OPTIONS"] == {"pool_pre_ping": True, "pool_recycle": 300}
