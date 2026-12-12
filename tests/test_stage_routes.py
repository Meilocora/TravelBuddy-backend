"""
Tests for the stage endpoints (``/stage``).

Stages belong directly to a journey, are ordered by ``position`` across the
whole journey, have a country out of the journey's countries and carry an
accommodation. Validation is stubbed where the test is about route behavior
rather than validation rules; the rules themselves are tested with the real
validator.
"""

from datetime import datetime, timedelta

from conftest import START
from helpers import field, raise_error, stub_validation

from app.models import Accommodation, Costs, Journey, Stage, Transportation, User
from db import db

ROUTES = "app.routes.stage_routes"
SERVICE = "app.services.stage_service"
VALIDATE_STAGE = f"{SERVICE}.StageValidation.validate_stage"


def _stage_payload(title="Hamburg", position=2, **overrides):
    """Builds a complete stage form; ``overrides`` replace single field values."""
    values = {
        "title": title,
        "country": "Germany",
        "scheduled_start_time": "",
        "scheduled_end_time": "",
        "duration_days": 2,
        "budget": 200,
        "spent_money": 0,
        "position": position,
        "accommodation_place": "Hotel",
        "accommodation_costs": 80,
        "accommodation_booked": False,
        "accommodation_latitude": None,
        "accommodation_longitude": None,
        "accommodation_link": "",
    }
    values.update(overrides)
    return {key: field(value) for key, value in values.items()}


def _create_stage(journey_id, title="Munich", position=2, duration_days=1, country="Germany"):
    """Persists an additional stage (with costs and accommodation) in the given journey."""
    stage = Stage(
        title=title,
        scheduled_start_time=START,
        scheduled_end_time=START,
        duration_days=duration_days,
        position=position,
        country=country,
        journey_id=journey_id,
    )
    db.session.add(stage)
    db.session.flush()
    db.session.add_all([
        Costs(stage_id=stage.id, budget=100, spent_money=0, money_exceeded=False),
        Accommodation(stage_id=stage.id, place="Hotel", costs=0, booked=False),
    ])
    db.session.commit()
    return stage


def _create_stage_with_accommodation():
    """
    Creates a dedicated user with a journey -> stage chain, costs on both
    levels and an accommodation ("Old Hotel") with coordinates for the stage.
    """
    start = datetime(2026, 9, 1)
    user = User(username="stage-user", email="stage@example.com", password="password")
    journey = Journey(
        name="Stage update journey",
        description="",
        scheduled_start_time=start,
        scheduled_end_time=start + timedelta(days=8),
        duration_days=9,
        countries="Germany",
        user=user,
    )
    stage = Stage(
        title="Old stop",
        scheduled_start_time=start,
        scheduled_end_time=start + timedelta(days=8),
        duration_days=9,
        position=1,
        country="Germany",
        journey=journey,
    )
    db.session.add_all([user, journey, stage])
    db.session.flush()
    db.session.add_all([
        Costs(journey_id=journey.id, budget=2000, spent_money=0, money_exceeded=False),
        Costs(stage_id=stage.id, budget=300, spent_money=0, money_exceeded=False),
        Accommodation(
            stage_id=stage.id,
            place="Old Hotel",
            costs=80,
            booked=False,
            latitude=1.0,
            longitude=2.0,
            link="",
        ),
    ])
    db.session.commit()
    return user.id, journey.id, stage.id


def _accommodation_update_payload():
    """Valid update payload for ``_create_stage_with_accommodation``."""
    return _stage_payload(
        title="Updated stop",
        position=1,
        duration_days=1,
        budget=400,
        accommodation_place="New Hotel",
        accommodation_costs=120,
        accommodation_booked=True,
        accommodation_latitude=48.137154,
        accommodation_longitude=11.576124,
    )


def _create_url(journey_id):
    return f"/stage/create-stage/{journey_id}"


def _update_url(journey_id, stage_id):
    return f"/stage/update-stage/{journey_id}/{stage_id}"


def _swap_payload(*id_position_pairs):
    return {
        "stagesPositionList": [
            {"id": stage_id, "position": position} for stage_id, position in id_position_pairs
        ]
    }


# ---------------------------------------------------------------------------
# POST /stage/create-stage/<journey_id>
# ---------------------------------------------------------------------------


def test_create_stage_success(client, auth_header, route_graph_data):
    """A valid stage is stored in the journey and returned in the shape of get-stages-data."""
    response = client.post(
        _create_url(route_graph_data["journey_id"]),
        json=_stage_payload(),
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 201
    stage_json = response.get_json()["stage"]
    assert stage_json["title"] == "Hamburg"
    assert stage_json["position"] == 2
    assert stage_json["country"]["name"] == "Germany"
    assert stage_json["transportations"] == []
    assert stage_json["accommodation"]["place"] == "Hotel"
    # Arrives on the departure day of the 3-day Berlin stage
    assert stage_json["scheduled_start_time"] == (START + timedelta(days=2)).strftime("%d.%m.%Y")

    created = db.session.execute(
        db.select(Stage).filter_by(title="Hamburg", journey_id=route_graph_data["journey_id"])
    ).scalar_one()
    assert created.costs.budget == 200


def test_create_stage_in_between_moves_later_stages_back(client, auth_header, route_graph_data):
    """A stage inserted at position 1 moves the existing stage to position 2."""
    response = client.post(
        _create_url(route_graph_data["journey_id"]),
        json=_stage_payload(position=1),
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 201
    db.session.expire_all()
    stages = db.session.execute(db.select(Stage).order_by(Stage.position)).scalars().all()
    assert [(stage.title, stage.position) for stage in stages] == [("Hamburg", 1), ("Berlin", 2)]
    # Berlin now starts on the departure day of the 2-day Hamburg stage
    assert stages[1].scheduled_start_time.date() == (START + timedelta(days=1)).date()


def test_create_stage_journey_not_found(client, auth_header, route_graph_data):
    """Creating a stage in an unknown journey returns 404."""
    response = client.post(
        _create_url(999999),
        json=_stage_payload(),
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 404


def test_create_stage_validation_fail(client, auth_header, route_graph_data, monkeypatch):
    """Invalid form values are rejected with 400."""
    monkeypatch.setattr(VALIDATE_STAGE, stub_validation(False))

    response = client.post(
        _create_url(route_graph_data["journey_id"]),
        json=_stage_payload(),
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 400
    assert "stageFormValues" in response.get_json()


def test_create_stage_rejects_country_outside_the_journey(client, auth_header, route_graph_data):
    """The country must be one of the journey's countries."""
    response = client.post(
        _create_url(route_graph_data["journey_id"]),
        json=_stage_payload(country="Spain"),
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 400
    assert response.get_json()["stageFormValues"]["country"]["errors"]


def test_create_stage_rejects_budget_above_the_journey_budget(client, auth_header, route_graph_data):
    """All stage budgets together may not exceed the journey's budget (5000, 700 already planned)."""
    response = client.post(
        _create_url(route_graph_data["journey_id"]),
        json=_stage_payload(budget=4301),
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 400
    errors = " ".join(response.get_json()["stageFormValues"]["budget"]["errors"])
    assert "Max available amount for journey: 4.300,00 €" in errors


def test_create_stage_accepts_stages_that_fill_the_journey_sharing_a_travel_day(
    client, auth_header, route_graph_data
):
    """Berlin (3 days) and 7 more days share one travel day: exactly the 9 days of the journey."""
    response = client.post(
        _create_url(route_graph_data["journey_id"]),
        json=_stage_payload(duration_days=7),
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 201
    assert response.get_json()["stage"]["scheduled_end_time"] == (START + timedelta(days=8)).strftime("%d.%m.%Y")


def test_create_stage_rejects_duration_above_the_journey_duration(client, auth_header, route_graph_data):
    """All stages together must fit into the journey: 3 + 8 days sharing one travel day need 10 of 9."""
    response = client.post(
        _create_url(route_graph_data["journey_id"]),
        json=_stage_payload(duration_days=8),
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 400
    assert response.get_json()["stageFormValues"]["duration_days"]["errors"]


def test_create_stage_lookup_error_returns_500(client, auth_header, route_graph_data, monkeypatch):
    """An unexpected database error while loading related data is reported as 500."""
    monkeypatch.setattr(f"{ROUTES}.db.session.execute", raise_error)

    response = client.post(
        _create_url(route_graph_data["journey_id"]),
        json=_stage_payload(),
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 500


def test_create_stage_commit_error_returns_500(client, auth_header, route_graph_data, monkeypatch):
    """A failing database commit is reported as 500."""
    monkeypatch.setattr(f"{ROUTES}.db.session.commit", raise_error)

    response = client.post(
        _create_url(route_graph_data["journey_id"]),
        json=_stage_payload(),
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 500


# ---------------------------------------------------------------------------
# POST /stage/update-stage/<journey_id>/<stage_id>
# ---------------------------------------------------------------------------


def test_update_stage_updates_accommodation_and_coordinates(client, auth_header):
    """The update is applied to the stage and its accommodation, incl. coordinates."""
    user_id, journey_id, stage_id = _create_stage_with_accommodation()

    response = client.post(
        _update_url(journey_id, stage_id),
        json=_accommodation_update_payload(),
        headers=auth_header(user_id),
    )

    assert response.status_code == 200
    stage_json = response.get_json()["stage"]
    assert stage_json["title"] == "Updated stop"
    assert stage_json["costs"]["budget"] == 400
    assert stage_json["accommodation"]["place"] == "New Hotel"
    assert stage_json["accommodation"]["latitude"] == 48.137154
    assert stage_json["accommodation"]["longitude"] == 11.576124

    accommodation = db.session.execute(
        db.select(Accommodation).filter_by(stage_id=stage_id)
    ).scalar_one()
    assert accommodation.place == "New Hotel"
    assert accommodation.latitude == 48.137154
    assert accommodation.longitude == 11.576124


def test_update_stage_recalculates_spent_money(client, auth_header):
    """The stage's spent money is recalculated from what is booked on it, not taken from the form."""
    user_id, journey_id, stage_id = _create_stage_with_accommodation()
    payload = _accommodation_update_payload()
    payload["spent_money"] = field(9999)

    response = client.post(_update_url(journey_id, stage_id), json=payload, headers=auth_header(user_id))

    assert response.status_code == 200
    # Only the accommodation (120) is booked on the stage
    assert response.get_json()["stage"]["costs"]["spent_money"] == 120


def test_update_stage_may_keep_its_own_title(client, auth_header):
    """Saving a stage without renaming it is not a duplicate of itself."""
    user_id, journey_id, stage_id = _create_stage_with_accommodation()
    payload = _accommodation_update_payload()
    payload["title"] = field("Old stop")

    response = client.post(_update_url(journey_id, stage_id), json=payload, headers=auth_header(user_id))

    assert response.status_code == 200


def test_update_stage_rolls_back_when_cost_recalculation_fails(client, auth_header, monkeypatch):
    """If the cost recalculation fails, no partial changes are persisted."""
    user_id, journey_id, stage_id = _create_stage_with_accommodation()
    monkeypatch.setattr(f"{SERVICE}.calculate_journey_costs", raise_error)

    response = client.post(
        _update_url(journey_id, stage_id),
        json=_accommodation_update_payload(),
        headers=auth_header(user_id),
    )

    assert response.status_code == 500
    db.session.expire_all()
    stage = db.session.get(Stage, stage_id)
    accommodation = db.session.execute(
        db.select(Accommodation).filter_by(stage_id=stage_id)
    ).scalar_one()
    assert stage.title == "Old stop"
    assert accommodation.place == "Old Hotel"
    assert accommodation.latitude == 1.0
    assert accommodation.longitude == 2.0


def test_update_stage_not_found(client, auth_header, route_graph_data):
    """Updating an unknown stage returns 404."""
    response = client.post(
        _update_url(route_graph_data["journey_id"], 999999),
        json=_stage_payload("Updated"),
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 404


def test_update_stage_of_other_journey_returns_404(client, auth_header, route_graph_data):
    """The stage must belong to the journey in the URL."""
    other_journey = Journey(
        name="Other journey",
        scheduled_start_time=START,
        duration_days=3,
        countries="Germany",
        user_id=route_graph_data["user_id"],
    )
    db.session.add(other_journey)
    db.session.commit()

    response = client.post(
        _update_url(other_journey.id, route_graph_data["stage_id"]),
        json=_stage_payload("Updated", position=1),
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 404


def test_update_stage_validation_fail(client, auth_header, route_graph_data, monkeypatch):
    """Invalid form values are rejected with 400."""
    monkeypatch.setattr(VALIDATE_STAGE, stub_validation(False))

    response = client.post(
        _update_url(route_graph_data["journey_id"], route_graph_data["stage_id"]),
        json=_stage_payload("Updated"),
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 400


def test_update_stage_without_accommodation_creates_it(client, auth_header, route_graph_data):
    """A stage without accommodation gets one from the form on update."""
    response = client.post(
        _update_url(route_graph_data["journey_id"], route_graph_data["stage_id"]),
        json=_stage_payload("Updated", position=1),
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 200
    accommodation = db.session.execute(
        db.select(Accommodation).filter_by(stage_id=route_graph_data["stage_id"])
    ).scalar_one()
    assert accommodation.place == "Hotel"


def test_update_stage_lookup_error_returns_500(client, auth_header, route_graph_data, monkeypatch):
    """An unexpected database error while loading related data is reported as 500."""
    monkeypatch.setattr(f"{ROUTES}.db.session.execute", raise_error)

    response = client.post(
        _update_url(route_graph_data["journey_id"], route_graph_data["stage_id"]),
        json=_stage_payload("Updated"),
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 500


def test_update_stage_commit_error_returns_500(client, auth_header, monkeypatch):
    """A failing database commit is reported as 500."""
    user_id, journey_id, stage_id = _create_stage_with_accommodation()
    monkeypatch.setattr(f"{ROUTES}.db.session.commit", raise_error)

    response = client.post(
        _update_url(journey_id, stage_id),
        json=_accommodation_update_payload(),
        headers=auth_header(user_id),
    )

    assert response.status_code == 500


# ---------------------------------------------------------------------------
# DELETE /stage/delete-stage/<stage_id>
# ---------------------------------------------------------------------------


def test_delete_stage_removes_it_with_its_children(client, auth_header, route_graph_data):
    """Deleting an own stage removes it together with its costs and transportations."""
    response = client.delete(
        f"/stage/delete-stage/{route_graph_data['stage_id']}",
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 200
    db.session.expire_all()
    assert db.session.get(Stage, route_graph_data["stage_id"]) is None
    assert db.session.get(Transportation, route_graph_data["transportation_id"]) is None
    assert db.session.execute(db.select(Costs).filter_by(stage_id=route_graph_data["stage_id"])).first() is None


def test_delete_stage_moves_later_stages_forward(client, auth_header, route_graph_data):
    """After deleting the first stage, the next one takes position 1 and its start date."""
    second = _create_stage(route_graph_data["journey_id"], position=2)

    response = client.delete(
        f"/stage/delete-stage/{route_graph_data['stage_id']}",
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 200
    db.session.expire_all()
    second = db.session.get(Stage, second.id)
    assert second.position == 1
    assert second.scheduled_start_time.date() == START.date()


def test_delete_stage_not_found(client, auth_header, route_graph_data):
    """Deleting an unknown stage returns 404."""
    response = client.delete(
        "/stage/delete-stage/999999",
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 404


def test_delete_foreign_stage_returns_404(client, auth_header, ownership_data):
    """Deleting another user's stage returns 404 and keeps the stage."""
    response = client.delete(
        f"/stage/delete-stage/{ownership_data['stage_b_id']}",
        headers=auth_header(ownership_data["user_a_id"]),
    )

    assert response.status_code == 404
    assert db.session.get(Stage, ownership_data["stage_b_id"]) is not None


def test_delete_stage_error_returns_500(client, auth_header, route_graph_data, monkeypatch):
    """A failing database delete is reported as 500."""
    monkeypatch.setattr(f"{ROUTES}.db.session.delete", raise_error)

    response = client.delete(
        f"/stage/delete-stage/{route_graph_data['stage_id']}",
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 500


# ---------------------------------------------------------------------------
# POST /stage/swap-stages
# Swapping a foreign stage is covered in test_security_regressions.py.
# ---------------------------------------------------------------------------


def test_swap_stages_success(client, auth_header, route_graph_data):
    """Two stages of the same journey swap their positions and dates."""
    first_id = route_graph_data["stage_id"]
    second_id = _create_stage(route_graph_data["journey_id"]).id

    response = client.post(
        "/stage/swap-stages",
        json=_swap_payload((first_id, 2), (second_id, 1)),
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 200
    db.session.expire_all()
    first, second = db.session.get(Stage, first_id), db.session.get(Stage, second_id)
    assert (first.position, second.position) == (2, 1)
    # The 1-day stage now comes first; Berlin arrives on that same day
    assert second.scheduled_start_time.date() == START.date()
    assert first.scheduled_start_time.date() == START.date()


def test_swap_stages_not_found(client, auth_header, route_graph_data):
    """A swap containing an unknown stage returns 404."""
    response = client.post(
        "/stage/swap-stages",
        json=_swap_payload((route_graph_data["stage_id"], 2), (999999, 1)),
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 404


def test_swap_stages_of_different_journeys_returns_400(client, auth_header, route_graph_data):
    """Stages of different journeys cannot be swapped, even for the same owner."""
    other_journey = Journey(
        name="Other journey",
        scheduled_start_time=START,
        duration_days=3,
        countries="Germany",
        user_id=route_graph_data["user_id"],
    )
    db.session.add(other_journey)
    db.session.commit()
    other_stage = _create_stage(other_journey.id, title="Other stop", position=1)

    response = client.post(
        "/stage/swap-stages",
        json=_swap_payload((route_graph_data["stage_id"], 2), (other_stage.id, 1)),
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 400


def test_swap_stages_flush_error_returns_500(client, auth_header, route_graph_data, monkeypatch):
    """A database error during the swap is reported as 500."""
    second_id = _create_stage(route_graph_data["journey_id"]).id
    monkeypatch.setattr(f"{ROUTES}.db.session.flush", raise_error)

    response = client.post(
        "/stage/swap-stages",
        json=_swap_payload((route_graph_data["stage_id"], 2), (second_id, 1)),
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 500
