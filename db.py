from typing import TYPE_CHECKING

from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from flask_sqlalchemy.model import Model as FlaskModel
from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

# Constraint names follow PostgreSQL's own defaults. The production database was
# created by ``db.create_all()`` without explicit names, so PostgreSQL named every
# constraint this way. Using the same convention lets migrations refer to the
# existing constraints by name (e.g. to drop or rename them).
NAMING_CONVENTION = {
    "pk": "%(table_name)s_pkey",
    "fk": "%(table_name)s_%(column_0_name)s_fkey",
    "uq": "%(table_name)s_%(column_0_name)s_key",
    "ix": "ix_%(table_name)s_%(column_0_name)s",
    "ck": "%(table_name)s_%(constraint_name)s_check",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)

db = SQLAlchemy(model_class=Base)

# Schema migrations (Alembic). ``render_as_batch`` lets the same migration run
# on SQLite (tests, local runs), which cannot alter most column properties in
# place, and on PostgreSQL.
migrate = Migrate(render_as_batch=True)

# Flask-SQLAlchemy types ``db.Model`` without SQLAlchemy's keyword constructor,
# so type checkers (Pylance/Pyright) reject calls like ``User(username=...)``.
# For type checking only, describe the model base as what it is at runtime:
# SQLAlchemy's declarative base (keyword ``__init__``) plus Flask-SQLAlchemy's
# Model (``query``). At runtime ``db.Model`` is used unchanged.
if TYPE_CHECKING:
    class BaseModel(Base, FlaskModel):
        __abstract__ = True
else:
    BaseModel = db.Model
