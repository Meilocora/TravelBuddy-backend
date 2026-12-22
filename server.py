import os

from dotenv import load_dotenv
from flask import Flask
from flask_cors import CORS

from app.routes.activity_routes import activity_bp
from app.routes.auth_routes import auth_bp
from app.routes.country_routes import country_bp
from app.routes.currency_routes import currency_bp
from app.routes.journey_routes import journey_bp
from app.routes.medium_routes import medium_bp
from app.routes.place_routes import place_bp
from app.routes.spending_routes import spending_bp
from app.routes.stage_routes import stage_bp
from app.routes.transportation_routes import transportation_bp
from app.routes.trip_planner_routes import trip_planner_bp
from app.routes.user_routes import user_bp
from db import db, migrate

load_dotenv()


def use_psycopg2(database_uri):
    """
    Names the psycopg2 driver in PostgreSQL URLs without a driver.

    Neon and Render hand out ``postgresql://`` URLs (or the old ``postgres://``).
    SQLAlchemy 2.1 looks for psycopg 3 there, but this app installs psycopg2.
    """
    if database_uri:
        for prefix in ("postgresql://", "postgres://"):
            if database_uri.startswith(prefix):
                return "postgresql+psycopg2://" + database_uri.removeprefix(prefix)
    return database_uri


def create_app(config=None):
    app = Flask(__name__)

    # Default configuration
    app.config.from_mapping(
        SECRET_KEY=os.getenv("SECRET_KEY"),
        SQLALCHEMY_DATABASE_URI=os.getenv("SQLALCHEMY_DATABASE_URI"),
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        # Neon suspends an idle database after a few minutes and drops its connections:
        # test each pooled connection before use and replace connections older than 5 minutes.
        SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True, "pool_recycle": 300},
    )

    # Override configuration, e.g. during testing
    if config is not None:
        app.config.update(config)

    app.config["SQLALCHEMY_DATABASE_URI"] = use_psycopg2(app.config["SQLALCHEMY_DATABASE_URI"])

    # Extensions
    db.init_app(app)
    migrate.init_app(app, db)

    CORS(
        app,
        resources={
            r"/*": {
                "origins": "*"
            }
        }
    )

    # Blueprints
    app.register_blueprint(
        journey_bp,
        url_prefix="/journey"
    )

    app.register_blueprint(
        stage_bp,
        url_prefix="/stage"
    )

    app.register_blueprint(
        auth_bp,
        url_prefix="/auth"
    )

    app.register_blueprint(
        country_bp,
        url_prefix="/country"
    )

    app.register_blueprint(
        place_bp,
        url_prefix="/place-to-visit"
    )

    app.register_blueprint(
        transportation_bp,
        url_prefix="/transportation"
    )

    app.register_blueprint(
        activity_bp,
        url_prefix="/activity"
    )

    app.register_blueprint(
        spending_bp,
        url_prefix="/spending"
    )

    app.register_blueprint(
        user_bp,
        url_prefix="/user"
    )

    app.register_blueprint(
        medium_bp,
        url_prefix="/medium"
    )

    app.register_blueprint(
        currency_bp,
        url_prefix="/currency"
    )

    app.register_blueprint(
        trip_planner_bp,
        url_prefix="/trip-planner"
    )

    return app

if __name__ == "__main__":
    app = create_app()

    # The schema is managed by migrations: run ``flask db upgrade`` first.
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "5001"))
    debug = os.getenv(
        "FLASK_DEBUG",
        "false"
    ).lower() == "true"

    app.run(
        host=host,
        port=port,
        debug=debug,
    )