"""
Tests for the transportation endpoints (``/transportation``).

A transportation is an arrival at a stage. A stage can have several, e.g. a
flight into the country followed by a train to the city; they are returned
sorted by departure time.

    /transportation/create-transportation/<stage_id>
    /transportation/update-transportation/<stage_id>/<transportation_id>
    /transportation/delete-transportation/<transportation_id>
"""

from datetime import datetime, timedelta

import pytest
from helpers import field, raise_error, stub_validation

from app.models import Costs, Transportation
from db import db

ROUTES = "app.routes.transportation_routes"
# Departures may not lie in the past
DEPARTURE = datetime.now().replace(second=0, microsecond=0) + timedelta(days=30)
VALIDATE_TRANSPORTATION = f"{ROUTES}.TransportationValidation.validate_transportation"


@pytest.fixture()
def headers(auth_header, route_graph_data):
    """Authorization header of the ``route_graph_data`` user."""
    return auth_header(route_graph_data["user_id"])


def _format(moment):
    return moment.strftime("%d.%m.%Y %H:%M")


def _transport_payload(start=DEPARTURE, costs=50):
    """Builds a complete transportation form (2-hour trip) as sent by the frontend."""
    return {
        "type": field("Train"),
        "start_time": field(_format(start)),
        "arrival_time": field(_format(start + timedelta(hours=2))),
        "place_of_departure": field("Hamburg"),
        "departure_latitude": field(53.55),
        "departure_longitude": field(9.99),
        "place_of_arrival": field("Berlin"),
        "arrival_latitude": field(52.52),
        "arrival_longitude": field(13.40),
        "transportation_costs": field(costs),
        "link": field(""),
    }


def _stage_costs(stage_id):
    db.session.expire_all()
    return db.session.execute(db.select(Costs).filter_by(stage_id=stage_id)).scalar_one()


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------


def test_create_transportation_success(client, headers, route_graph_data):
    """A valid transportation is created for the stage and counted in its spent money."""
    stage_id = route_graph_data["stage_id"]

    response = client.post(
        f"/transportation/create-transportation/{stage_id}", json=_transport_payload(), headers=headers
    )

    assert response.status_code == 201
    body = response.get_json()
    assert body["transportation"]["transportation_costs"] == 50
    assert body["backendJourneyId"] == route_graph_data["journey_id"]
    # Existing train (100) + new one (50) + activity (20) + spending (15)
    assert _stage_costs(stage_id).spent_money == 185


def test_stage_can_have_several_transportations_sorted_by_departure(client, headers, route_graph_data):
    """Further arrivals are added, not replacing the first; get-stages-data lists them by departure."""
    stage_id = route_graph_data["stage_id"]
    created_ids = []
    # Created in reverse order: the later departure first
    for start in (DEPARTURE + timedelta(days=1), DEPARTURE):
        response = client.post(
            f"/transportation/create-transportation/{stage_id}",
            json=_transport_payload(start=start),
            headers=headers,
        )
        assert response.status_code == 201
        created_ids.append(response.get_json()["transportation"]["id"])
    later_id, earlier_id = created_ids

    stages = client.get("/journey/get-stages-data", headers=headers).get_json()["journeys"][0]["stages"]
    transportation_ids = [transportation["id"] for transportation in stages[0]["transportations"]]
    # The fixture's transportation departs at the journey start, before both
    assert transportation_ids == [route_graph_data["transportation_id"], earlier_id, later_id]


def test_create_transportation_stage_not_found(client, headers):
    """Creating a transportation for an unknown stage returns 404."""
    response = client.post("/transportation/create-transportation/999999", json=_transport_payload(), headers=headers)

    assert response.status_code == 404


def test_create_transportation_validation_fail(client, headers, route_graph_data, monkeypatch):
    """Invalid form values are rejected with 400."""
    monkeypatch.setattr(VALIDATE_TRANSPORTATION, stub_validation(False))

    response = client.post(
        f"/transportation/create-transportation/{route_graph_data['stage_id']}",
        json=_transport_payload(),
        headers=headers,
    )

    assert response.status_code == 400
    assert "transportationFormValues" in response.get_json()


def test_create_transportation_commit_error_returns_500(client, headers, route_graph_data, monkeypatch):
    """A failing database commit is reported as 500."""
    monkeypatch.setattr(VALIDATE_TRANSPORTATION, stub_validation(True))
    monkeypatch.setattr(f"{ROUTES}.db.session.commit", raise_error)

    response = client.post(
        f"/transportation/create-transportation/{route_graph_data['stage_id']}",
        json=_transport_payload(),
        headers=headers,
    )

    assert response.status_code == 500


# ---------------------------------------------------------------------------
# Update
# ---------------------------------------------------------------------------


def test_update_transportation_success(client, headers, route_graph_data):
    """A valid update is applied and the stage's spent money follows the new price."""
    stage_id = route_graph_data["stage_id"]
    transportation_id = route_graph_data["transportation_id"]

    response = client.post(
        f"/transportation/update-transportation/{stage_id}/{transportation_id}",
        json=_transport_payload(costs=60),
        headers=headers,
    )

    assert response.status_code == 200
    assert response.get_json()["transportation"]["transportation_costs"] == 60
    db.session.expire_all()
    assert db.session.get(Transportation, transportation_id).transportation_costs == 60
    # Train (60) + activity (20) + spending (15)
    assert _stage_costs(stage_id).spent_money == 95


def test_update_transportation_not_found(client, headers, route_graph_data):
    """Updating an unknown transportation returns 404."""
    response = client.post(
        f"/transportation/update-transportation/{route_graph_data['stage_id']}/999999",
        json=_transport_payload(),
        headers=headers,
    )

    assert response.status_code == 404


def test_update_transportation_of_other_stage_returns_404(client, headers, route_graph_data):
    """The transportation must belong to the stage in the URL."""
    response = client.post(
        f"/transportation/update-transportation/999999/{route_graph_data['transportation_id']}",
        json=_transport_payload(),
        headers=headers,
    )

    assert response.status_code == 404


def test_update_transportation_validation_fail(client, headers, route_graph_data, monkeypatch):
    """Invalid form values are rejected with 400."""
    monkeypatch.setattr(VALIDATE_TRANSPORTATION, stub_validation(False))

    response = client.post(
        f"/transportation/update-transportation/{route_graph_data['stage_id']}/{route_graph_data['transportation_id']}",
        json=_transport_payload(),
        headers=headers,
    )

    assert response.status_code == 400


def test_update_transportation_commit_error_returns_500(client, headers, route_graph_data, monkeypatch):
    """A failing database commit is reported as 500."""
    monkeypatch.setattr(VALIDATE_TRANSPORTATION, stub_validation(True))
    monkeypatch.setattr(f"{ROUTES}.db.session.commit", raise_error)

    response = client.post(
        f"/transportation/update-transportation/{route_graph_data['stage_id']}/{route_graph_data['transportation_id']}",
        json=_transport_payload(),
        headers=headers,
    )

    assert response.status_code == 500


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------


def test_delete_transportation_success(client, headers, route_graph_data):
    """Deleting removes only this transportation and updates the spent money."""
    transportation_id = route_graph_data["transportation_id"]

    response = client.delete(f"/transportation/delete-transportation/{transportation_id}", headers=headers)

    assert response.status_code == 200
    assert response.get_json()["backendJourneyId"] == route_graph_data["journey_id"]
    db.session.expire_all()
    assert db.session.get(Transportation, transportation_id) is None
    # Activity (20) + spending (15)
    assert _stage_costs(route_graph_data["stage_id"]).spent_money == 35


def test_delete_transportation_not_found(client, headers):
    """Deleting an unknown transportation returns 404."""
    response = client.delete("/transportation/delete-transportation/999999", headers=headers)

    assert response.status_code == 404


def test_delete_foreign_transportation_returns_404(client, auth_header, route_graph_data, ownership_data):
    """Another user's transportation is treated as non-existent."""
    response = client.delete(
        f"/transportation/delete-transportation/{route_graph_data['transportation_id']}",
        headers=auth_header(ownership_data["user_a_id"]),
    )

    assert response.status_code == 404
    assert db.session.get(Transportation, route_graph_data["transportation_id"]) is not None


def test_delete_transportation_commit_error_returns_500(client, headers, route_graph_data, monkeypatch):
    """A failing database commit is reported as 500."""
    monkeypatch.setattr(f"{ROUTES}.db.session.commit", raise_error)

    response = client.delete(
        f"/transportation/delete-transportation/{route_graph_data['transportation_id']}", headers=headers
    )

    assert response.status_code == 500
