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

from app.models import Accommodation, Costs, Journey, MajorStage, MinorStage, User
from app.services import journey_service, major_stage_service, minor_stage_service
from app.services.errors import NotFoundError, ValidationFailed
from db import db

START = datetime.now() + timedelta(days=30)


def _date(day_offset):
    return (START + timedelta(days=day_offset)).strftime("%d.%m.%Y")


def _journey_data(name="Portugal Trip"):
    return {
        "name": field(name),
        "description": field("Three stops along the coast"),
        "scheduled_start_time": field(_date(0)),
        "scheduled_end_time": field(_date(5)),
        "duration_days": field(6),
        "countries": field("Portugal"),
        "budget": field(3000),
        "spent_money": field(0),
    }


def _major_stage_data(title="Portugal Coast"):
    return {
        "title": field(title),
        "duration_days": field(6),
        "additional_info": field(""),
        "country": field("Portugal"),
        "position": field(1),
        "budget": field(2000),
        "spent_money": field(0),
    }


def _minor_stage_data(title, position):
    return {
        "title": field(title),
        "duration_days": field(3),
        "budget": field(500),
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


def test_create_journey_does_not_commit(user_id):
    """A rollback after the service call discards the journey and its costs."""
    journey_service.create_journey(user_id, _journey_data())

    db.session.rollback()

    assert _count(Journey) == 0
    assert _count(Costs) == 0


def test_complete_trip_can_be_created_in_one_transaction(user_id):
    """Journey, major stage and two minor stages are created and committed together."""
    journey = journey_service.create_journey(user_id, _journey_data())
    major_stage = major_stage_service.create_major_stage(user_id, journey.id, _major_stage_data())
    minor_stage_service.create_minor_stage(user_id, major_stage.id, _minor_stage_data("Porto", 1))
    minor_stage_service.create_minor_stage(user_id, major_stage.id, _minor_stage_data("Lisbon", 2))
    db.session.commit()

    db.session.expire_all()
    minor_stages = db.session.execute(
        db.select(MinorStage).order_by(MinorStage.position)
    ).scalars().all()
    assert [stage.title for stage in minor_stages] == ["Porto", "Lisbon"]
    # Dates are derived from the order and duration of the stages
    assert minor_stages[0].scheduled_start_time.date() == START.date()
    assert minor_stages[1].scheduled_start_time.date() == (START + timedelta(days=3)).date()
    assert _count(Accommodation) == 2


def test_failure_in_later_step_rolls_back_the_whole_trip(user_id):
    """If one step of a combined import fails, nothing of the trip is persisted."""
    journey = journey_service.create_journey(user_id, _journey_data())
    major_stage = major_stage_service.create_major_stage(user_id, journey.id, _major_stage_data())

    # 7 days do not fit into the 6-day major stage
    too_long = _minor_stage_data("Porto", 1)
    too_long["duration_days"] = field(7)
    with pytest.raises(ValidationFailed):
        minor_stage_service.create_minor_stage(user_id, major_stage.id, too_long)
    db.session.rollback()

    assert _count(Journey) == 0
    assert _count(MajorStage) == 0
    assert _count(MinorStage) == 0


def test_validation_failure_returns_form_values_with_errors(user_id):
    """``ValidationFailed`` carries the validator's form values including field errors."""
    journey_service.create_journey(user_id, _journey_data())
    db.session.commit()

    with pytest.raises(ValidationFailed) as error:
        journey_service.create_journey(user_id, _journey_data(name="Portugal Trip"))

    assert error.value.form_values["name"]["errors"]


def test_update_journey_removes_country_without_custom_country(user_id):
    """Removing a country the user has no custom country for must not crash."""
    data = _journey_data()
    data["countries"] = field("Portugal, Spain")
    journey = journey_service.create_journey(user_id, data)
    db.session.commit()

    updated = journey_service.update_journey(user_id, journey.id, _journey_data())

    assert updated.countries == "Portugal"


def test_update_journey_removing_country_deletes_its_stages_completely(user_id):
    """Major stages of a removed country are deleted together with everything below them."""
    data = _journey_data()
    data["countries"] = field("Portugal, Spain")
    data["duration_days"] = field(12)
    journey = journey_service.create_journey(user_id, data)
    portugal = major_stage_service.create_major_stage(user_id, journey.id, _major_stage_data())
    spain_data = _major_stage_data("Spanish Coast")
    spain_data["country"] = field("Spain")
    spain_data["position"] = field(2)
    spain_data["budget"] = field(1000)
    spain = major_stage_service.create_major_stage(user_id, journey.id, spain_data)
    minor_stage_service.create_minor_stage(user_id, portugal.id, _minor_stage_data("Porto", 1))
    minor_stage_service.create_minor_stage(user_id, spain.id, _minor_stage_data("Sevilla", 1))
    db.session.commit()
    spain_id = spain.id

    updated_data = _journey_data()
    updated_data["duration_days"] = field(12)
    journey_service.update_journey(user_id, journey.id, updated_data)
    db.session.commit()

    assert [stage.title for stage in db.session.execute(db.select(MajorStage)).scalars()] == ["Portugal Coast"]
    assert [stage.title for stage in db.session.execute(db.select(MinorStage)).scalars()] == ["Porto"]
    assert _count(Accommodation) == 1
    # Costs of the journey, of the Portugal major stage and of Porto remain
    assert _count(Costs) == 3
    assert db.session.execute(db.select(Costs).filter_by(major_stage_id=spain_id)).first() is None


def test_update_journey_removing_country_closes_position_gaps(user_id):
    """The remaining major stages are renumbered 1..n and their dates follow without gaps."""
    data = _journey_data()
    data["countries"] = field("Portugal, Spain")
    data["duration_days"] = field(18)
    journey = journey_service.create_journey(user_id, data)
    for position, (title, country) in enumerate(
        [("North Portugal", "Portugal"), ("Andalusia", "Spain"), ("Algarve", "Portugal")], start=1
    ):
        stage_data = _major_stage_data(title)
        stage_data["country"] = field(country)
        stage_data["position"] = field(position)
        stage_data["budget"] = field(1000)
        major_stage_service.create_major_stage(user_id, journey.id, stage_data)
    db.session.commit()

    updated_data = _journey_data()
    updated_data["duration_days"] = field(18)
    journey_service.update_journey(user_id, journey.id, updated_data)
    db.session.commit()

    db.session.expire_all()
    stages = db.session.execute(db.select(MajorStage).order_by(MajorStage.position)).scalars().all()
    assert [(stage.title, stage.position) for stage in stages] == [("North Portugal", 1), ("Algarve", 2)]
    # The Algarve stage moves up directly behind the first stage (6 days each)
    assert stages[1].scheduled_start_time.date() == (START + timedelta(days=6)).date()


@pytest.mark.parametrize("title", ["Porto", "Portugal Trip", "Portugal Coast"])
def test_create_minor_stage_rejects_assigned_title(user_id, title):
    """A new minor stage may not reuse the title of any journey or stage of the user."""
    journey = journey_service.create_journey(user_id, _journey_data())
    major_stage = major_stage_service.create_major_stage(user_id, journey.id, _major_stage_data())
    minor_stage_service.create_minor_stage(user_id, major_stage.id, _minor_stage_data("Porto", 1))

    with pytest.raises(ValidationFailed) as error:
        minor_stage_service.create_minor_stage(user_id, major_stage.id, _minor_stage_data(title, 2))

    assert "Stage title already assigned" in " ".join(error.value.form_values["title"]["errors"])


def test_update_minor_stage_may_keep_its_own_title(user_id):
    """Saving a minor stage without renaming it is not a duplicate of itself."""
    journey = journey_service.create_journey(user_id, _journey_data())
    major_stage = major_stage_service.create_major_stage(user_id, journey.id, _major_stage_data())
    minor_stage = minor_stage_service.create_minor_stage(user_id, major_stage.id, _minor_stage_data("Porto", 1))

    updated = minor_stage_service.update_minor_stage(
        user_id, major_stage.id, minor_stage.id, _minor_stage_data("Porto", 1)
    )

    assert updated.title == "Porto"


@pytest.mark.parametrize(
    "call",
    [
        lambda data: journey_service.update_journey(data["user_a_id"], data["journey_b_id"], _journey_data()),
        lambda data: journey_service.delete_journey(data["user_a_id"], data["journey_b_id"]),
        lambda data: major_stage_service.create_major_stage(data["user_a_id"], data["journey_b_id"], _major_stage_data()),
        lambda data: major_stage_service.delete_major_stage(data["user_a_id"], data["major_b_id"]),
        lambda data: minor_stage_service.create_minor_stage(data["user_a_id"], data["major_b_id"], _minor_stage_data("X", 1)),
        lambda data: minor_stage_service.delete_minor_stage(data["user_a_id"], data["minor_b_id"]),
    ],
    ids=[
        "update_journey",
        "delete_journey",
        "create_major_stage",
        "delete_major_stage",
        "create_minor_stage",
        "delete_minor_stage",
    ],
)
def test_foreign_resources_raise_not_found(ownership_data, call):
    """Resources of another user are treated as non-existent."""
    with pytest.raises(NotFoundError):
        call(ownership_data)
