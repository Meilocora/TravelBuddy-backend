"""
Checks that the test database behaves like production where it matters.

Production runs on PostgreSQL, which always enforces foreign keys. The tests
run on SQLite by default, which only does so with ``PRAGMA foreign_keys=ON``
(set in ``conftest.py``). If that setup broke, the other tests would silently
accept orphaned rows, so these tests guard it.
"""

import pytest
from sqlalchemy.exc import IntegrityError

from app.models import Costs
from db import db


def test_foreign_keys_are_enforced(app):
    if db.engine.dialect.name != "sqlite":
        pytest.skip("only SQLite needs the PRAGMA")
    assert db.session.execute(db.text("PRAGMA foreign_keys")).scalar_one() == 1


def test_reference_to_missing_parent_is_rejected(app):
    db.session.add(Costs(journey_id=9999, budget=100, spent_money=0, money_exceeded=False))

    with pytest.raises(IntegrityError):
        db.session.commit()
    db.session.rollback()
