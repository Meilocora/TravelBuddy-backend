"""
Tests for the service layer (``app.services``).

The route tests already cover each service through its endpoint. These tests
check the properties the routes cannot show, because every route commits
right after a single service call:

- services never commit, so the caller controls the transaction,
- several services can be combined into one unit of work that is committed
  or rolled back as a whole (the basis for importing a complete trip plan),
- expected failures are reported as ``NotFoundError`` / ``ValidationFailed``.

The real validators are used, so the payloads below must be valid input.
"""

from datetime import datetime, timedelta

import pytest
from helpers import field

from app.models import Accommodation, Costs, Journey, Stage, User
from app.services import journey_service, stage_service
from app.services.errors import NotFoundError, ValidationFailed
from db import db

START = datetime.now() + timedelta(days=30)


def _date(day_offset):
    return (START + timedelta(days=day_offset)).strftime("%d.%m.%Y")


def _journey_data(name="Portugal Trip", countries="Portugal", duration_days=6):
    return {
        "name": field(name),
        "description": field("Three stops along the coast"),
        "scheduled_start_time": field(_date(0)),
        "scheduled_end_time": field(_date(duration_days - 1)),
        "duration_days": field(duration_days),
        "countries": field(countries),
        "budget": field(3000),
        "spent_money": field(0),
    }


def _stage_data(title, position, country="Portugal", duration_days=3, budget=500):
    return {
        "title": field(title),
        "country": field(country),
        "duration_days": field(duration_days),
        "budget": field(budget),
        "spent_money": field(0),
        "position": field(position),
        "accommodation_place": field(f"Hotel {title}"),
        "accommodation_costs": field(240),
        "accommodation_booked": field(False),
        "accommodation_latitude": field(None),
        "accommodation_longitude": field(None),
        "accommodation_link": field(""),
    }


@pytest.fixture()
def user_id(app):
    user = User(username="planner", email="planner@example.com", password="StrongPwd1!")
    db.session.add(user)
    db.session.commit()
    return user.id


def _count(model):
    return db.session.execute(db.select(db.func.count()).select_from(model)).scalar_one()


def _stages_in_order():
    db.session.expire_all()
    return db.session.execute(db.select(Stage).order_by(Stage.position)).scalars().all()


def test_create_journey_does_not_commit(user_id):
    """A rollback after the service call discards the journey and its costs."""
    journey_service.create_journey(user_id, _journey_data())

    db.session.rollback()

    assert _count(Journey) == 0
    assert _count(Costs) == 0


def test_complete_trip_can_be_created_in_one_transaction(user_id):
    """A journey and two stages are created and committed together."""
    journey = journey_service.create_journey(user_id, _journey_data())
    stage_service.create_stage(user_id, journey.id, _stage_data("Porto", 1))
    stage_service.create_stage(user_id, journey.id, _stage_data("Lisbon", 2))
    db.session.commit()

    stages = _stages_in_order()
    assert [stage.title for stage in stages] == ["Porto", "Lisbon"]
    # Dates are derived from the order and duration of the stages; Lisbon
    # starts on Porto's departure day (the third day)
    assert stages[0].scheduled_start_time.date() == START.date()
    assert stages[0].scheduled_end_time.date() == (START + timedelta(days=2)).date()
    assert stages[1].scheduled_start_time.date() == (START + timedelta(days=2)).date()
    assert _count(Accommodation) == 2


def test_failure_in_later_step_rolls_back_the_whole_trip(user_id):
    """If one step of a combined import fails, nothing of the trip is persisted."""
    journey = journey_service.create_journey(user_id, _journey_data())
    stage_service.create_stage(user_id, journey.id, _stage_data("Porto", 1))

    # 3 + 5 days sharing one travel day cover 7 days: too many for the 6-day journey
    with pytest.raises(ValidationFailed):
        stage_service.create_stage(user_id, journey.id, _stage_data("Lisbon", 2, duration_days=5))
    db.session.rollback()

    assert _count(Journey) == 0
    assert _count(Stage) == 0


def test_validation_failure_returns_form_values_with_errors(user_id):
    """``ValidationFailed`` carries the validator's form values including field errors."""
    journey_service.create_journey(user_id, _journey_data())
    db.session.commit()

    with pytest.raises(ValidationFailed) as error:
        journey_service.create_journey(user_id, _journey_data(name="Portugal Trip"))

    assert error.value.form_values["name"]["errors"]


def test_update_journey_removes_country_without_custom_country(user_id):
    """Removing a country the user has no custom country for must not crash."""
    journey = journey_service.create_journey(user_id, _journey_data(countries="Portugal, Spain"))
    db.session.commit()

    updated = journey_service.update_journey(user_id, journey.id, _journey_data())

    assert updated.countries == "Portugal"


def test_update_journey_removing_country_deletes_its_stages_completely(user_id):
    """Stages of a removed country are deleted together with everything that belongs to them."""
    journey = journey_service.create_journey(user_id, _journey_data(countries="Portugal, Spain", duration_days=12))
    stage_service.create_stage(user_id, journey.id, _stage_data("Porto", 1))
    sevilla = stage_service.create_stage(user_id, journey.id, _stage_data("Sevilla", 2, country="Spain"))
    db.session.commit()
    sevilla_id = sevilla.id

    journey_service.update_journey(user_id, journey.id, _journey_data(duration_days=12))
    db.session.commit()

    assert [stage.title for stage in _stages_in_order()] == ["Porto"]
    assert _count(Accommodation) == 1
    # Costs of the journey and of Porto remain
    assert _count(Costs) == 2
    assert db.session.execute(db.select(Costs).filter_by(stage_id=sevilla_id)).first() is None


def test_update_journey_removing_country_closes_position_gaps(user_id):
    """The remaining stages are renumbered 1..n and their dates follow without gaps."""
    journey = journey_service.create_journey(user_id, _journey_data(countries="Portugal, Spain", duration_days=9))
    for position, (title, country) in enumerate(
        [("Porto", "Portugal"), ("Sevilla", "Spain"), ("Faro", "Portugal")], start=1
    ):
        stage_service.create_stage(user_id, journey.id, _stage_data(title, position, country=country, budget=1000))
    db.session.commit()

    journey_service.update_journey(user_id, journey.id, _journey_data(duration_days=9))
    db.session.commit()

    stages = _stages_in_order()
    assert [(stage.title, stage.position) for stage in stages] == [("Porto", 1), ("Faro", 2)]
    # Faro moves up directly behind Porto (3 days) and arrives on its departure day
    assert stages[1].scheduled_start_time.date() == (START + timedelta(days=2)).date()


@pytest.mark.parametrize("title", ["Porto", "Portugal Trip"])
def test_create_stage_rejects_assigned_title(user_id, title):
    """A new stage may not reuse the title of any journey or stage of the user."""
    journey = journey_service.create_journey(user_id, _journey_data())
    stage_service.create_stage(user_id, journey.id, _stage_data("Porto", 1))

    with pytest.raises(ValidationFailed) as error:
        stage_service.create_stage(user_id, journey.id, _stage_data(title, 2))

    assert "Stage title already assigned" in " ".join(error.value.form_values["title"]["errors"])


def test_update_stage_may_keep_its_own_title(user_id):
    """Saving a stage without renaming it is not a duplicate of itself."""
    journey = journey_service.create_journey(user_id, _journey_data())
    stage = stage_service.create_stage(user_id, journey.id, _stage_data("Porto", 1))

    updated = stage_service.update_stage(user_id, journey.id, stage.id, _stage_data("Porto", 1))

    assert updated.title == "Porto"


def test_stage_can_move_to_another_country_of_the_journey(user_id):
    """Changing a stage's country is an ordinary update, nothing else is deleted."""
    journey = journey_service.create_journey(user_id, _journey_data(countries="Portugal, Spain"))
    stage = stage_service.create_stage(user_id, journey.id, _stage_data("Border town", 1))

    updated = stage_service.update_stage(user_id, journey.id, stage.id, _stage_data("Border town", 1, country="Spain"))

    assert updated.country == "Spain"
    assert _count(Accommodation) == 1


def test_journey_spent_money_is_the_sum_of_its_stages(user_id):
    """The journey's spent money is recalculated from its stages (here: two accommodations)."""
    journey = journey_service.create_journey(user_id, _journey_data())
    stage_service.create_stage(user_id, journey.id, _stage_data("Porto", 1))
    stage_service.create_stage(user_id, journey.id, _stage_data("Lisbon", 2))
    db.session.commit()

    db.session.expire_all()
    assert db.session.get(Journey, journey.id).costs.spent_money == 480


@pytest.mark.parametrize(
    "call",
    [
        lambda data: journey_service.update_journey(data["user_a_id"], data["journey_b_id"], _journey_data()),
        lambda data: journey_service.delete_journey(data["user_a_id"], data["journey_b_id"]),
        lambda data: stage_service.create_stage(data["user_a_id"], data["journey_b_id"], _stage_data("X", 1)),
        lambda data: stage_service.update_stage(data["user_a_id"], data["journey_b_id"], data["stage_b_id"], _stage_data("X", 1)),
        lambda data: stage_service.delete_stage(data["user_a_id"], data["stage_b_id"]),
    ],
    ids=[
        "update_journey",
        "delete_journey",
        "create_stage",
        "update_stage",
        "delete_stage",
    ],
)
def test_foreign_resources_raise_not_found(ownership_data, call):
    """Resources of another user are treated as non-existent."""
    with pytest.raises(NotFoundError):
        call(ownership_data)
