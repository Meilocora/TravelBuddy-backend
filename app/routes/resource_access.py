from sqlalchemy import or_

from app.models import (
    Accommodation,
    Activity,
    Costs,
    Currency,
    CustomCountry,
    Journey,
    Medium,
    PlaceToVisit,
    Spendings,
    Stage,
    Transportation,
)
from db import db


def _single_result(statement):
    """
    Execute a query that should return at most one resource.
    Returns None if the resource does not exist or does not belong to the user.
    """
    return db.session.execute(statement).scalar_one_or_none()


# ---------------------------------------------------------------------------
# Directly user-owned resources
# ---------------------------------------------------------------------------

def get_user_journey(user_id: int, journey_id: int):
    return _single_result(
        db.select(Journey).where(
            Journey.id == journey_id,
            Journey.user_id == user_id,
        )
    )


def get_user_custom_country(user_id: int, country_id: int):
    return _single_result(
        db.select(CustomCountry).where(
            CustomCountry.id == country_id,
            CustomCountry.user_id == user_id,
        )
    )


def get_user_place(user_id: int, place_id: int):
    return _single_result(
        db.select(PlaceToVisit).where(
            PlaceToVisit.id == place_id,
            PlaceToVisit.user_id == user_id,
        )
    )


def get_user_medium(user_id: int, medium_id: int):
    return _single_result(
        db.select(Medium).where(
            Medium.id == medium_id,
            Medium.user_id == user_id,
        )
    )


def get_user_currency(user_id: int, currency_id: int):
    return _single_result(
        db.select(Currency).where(
            Currency.id == currency_id,
            Currency.user_id == user_id,
        )
    )


# ---------------------------------------------------------------------------
# Journey children
# ---------------------------------------------------------------------------

def _stage_belongs_to_user(user_id: int):
    return Stage.journey.has(Journey.user_id == user_id)


def get_user_stage(
    user_id: int,
    stage_id: int,
    journey_id: int | None = None,
):
    statement = db.select(Stage).where(
        Stage.id == stage_id,
        _stage_belongs_to_user(user_id),
    )

    if journey_id is not None:
        statement = statement.where(
            Stage.journey_id == journey_id
        )

    return _single_result(statement)


# ---------------------------------------------------------------------------
# Stage children
# ---------------------------------------------------------------------------

def get_user_activity(
    user_id: int,
    activity_id: int,
    stage_id: int | None = None,
):
    statement = db.select(Activity).where(
        Activity.id == activity_id,
        Activity.stage.has(_stage_belongs_to_user(user_id)),
    )

    if stage_id is not None:
        statement = statement.where(
            Activity.stage_id == stage_id
        )

    return _single_result(statement)


def get_user_accommodation(
    user_id: int,
    accommodation_id: int,
    stage_id: int | None = None,
):
    statement = db.select(Accommodation).where(
        Accommodation.id == accommodation_id,
        Accommodation.stage.has(_stage_belongs_to_user(user_id)),
    )

    if stage_id is not None:
        statement = statement.where(
            Accommodation.stage_id == stage_id
        )

    return _single_result(statement)


def get_user_transportation(
    user_id: int,
    transportation_id: int,
    stage_id: int | None = None,
):
    statement = db.select(Transportation).where(
        Transportation.id == transportation_id,
        Transportation.stage.has(_stage_belongs_to_user(user_id)),
    )

    if stage_id is not None:
        statement = statement.where(
            Transportation.stage_id == stage_id
        )

    return _single_result(statement)


# ---------------------------------------------------------------------------
# Costs
#
# Costs belong either to a Journey or to a Stage.
# ---------------------------------------------------------------------------

def _costs_belong_to_user(user_id: int):
    return or_(
        Costs.journey.has(
            Journey.user_id == user_id
        ),
        Costs.stage.has(_stage_belongs_to_user(user_id)),
    )


def get_user_costs(user_id: int, costs_id: int):
    return _single_result(
        db.select(Costs).where(
            Costs.id == costs_id,
            _costs_belong_to_user(user_id),
        )
    )


def get_user_spending(user_id: int, spending_id: int):
    return _single_result(
        db.select(Spendings).where(
            Spendings.id == spending_id,
            Spendings.costs.has(
                _costs_belong_to_user(user_id)
            ),
        )
    )


# ---------------------------------------------------------------------------
# Batch access
#
# Useful for endpoints such as stage reordering.
# ---------------------------------------------------------------------------

def get_user_stages_by_ids(user_id: int, stage_ids: list[int]):
    if not stage_ids:
        return []

    return db.session.execute(
        db.select(Stage).where(
            Stage.id.in_(stage_ids),
            _stage_belongs_to_user(user_id),
        )
    ).scalars().all()
