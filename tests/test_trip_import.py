"""
Tests for importing a trip draft (``POST /journey/import-draft``).

The drafts are written by hand, as the trip planning agent will write them
later. The real validators and the real ``countryinfo`` data are used.
"""

import copy

import pytest

from app.models import (
    Accommodation,
    Activity,
    CustomCountry,
    Journey,
    PlaceToVisit,
    Stage,
    Transportation,
    User,
)
from db import db

URL = "/journey/import-draft"

DRAFT = {
    "name": "Portugal Coast",
    "description": "From Lisbon to the Algarve",
    "start_date": "2027-05-01",
    "duration_days": 7,
    "budget": 2000,
    "countries": ["Portugal"],
    "stages": [
        {
            "title": "Lisbon",
            "country": "Portugal",
            "duration_days": 4,
            "budget": 800,
            "accommodation": {
                "place": "Hotel Lisboa",
                "costs": 300,
                "link": "https://example.com/hotel",
                "latitude": 38.71,
                "longitude": -9.14,
                "sources": ["https://example.com/review"],
            },
            "transportations": [
                {
                    "type": "Plane",
                    "start_time": "2027-05-01T08:00",
                    "arrival_time": "2027-05-01T11:30",
                    "place_of_departure": "Frankfurt Airport",
                    "departure_latitude": 50.03,
                    "departure_longitude": 8.56,
                    "place_of_arrival": "Lisbon Airport",
                    "arrival_latitude": 38.77,
                    "arrival_longitude": -9.13,
                    "costs": 150,
                }
            ],
            "activities": [
                {"name": "Tram 28 ride", "place": "Lisbon", "costs": 3},
            ],
            "places_to_visit": [
                {"name": "Belem Tower", "latitude": 38.69, "longitude": -9.22},
            ],
        },
        {
            "title": "Lagos",
            "country": "Portugal",
            "duration_days": 4,
            "budget": 600,
        },
    ],
}


@pytest.fixture()
def user_id(app):
    user = User(username="planner", email="planner@example.com", password="StrongPwd1!")
    db.session.add(user)
    db.session.commit()
    return user.id


def _draft(**changes):
    draft = copy.deepcopy(DRAFT)
    draft.update(changes)
    return draft


def _count(model):
    return db.session.execute(db.select(db.func.count()).select_from(model)).scalar_one()


def _locations(response):
    return {error["location"] for error in response.get_json()["errors"]}


def _assert_nothing_saved():
    for model in (Journey, Stage, Accommodation, Transportation, Activity, PlaceToVisit, CustomCountry):
        assert _count(model) == 0, model.__name__


def test_import_creates_the_complete_journey(client, auth_header, user_id):
    response = client.post(URL, json=_draft(), headers=auth_header(user_id))

    assert response.status_code == 201
    journey = db.session.get(Journey, response.get_json()["journeyId"])
    assert journey.user_id == user_id
    assert journey.countries == "Portugal"

    lisbon, lagos = journey.stages
    assert (lisbon.title, lisbon.position) == ("Lisbon", 1)
    assert (lagos.title, lagos.position) == ("Lagos", 2)
    # Consecutive stages share their travel day
    assert lagos.scheduled_start_time == lisbon.scheduled_end_time

    assert lisbon.accommodations[0].place == "Hotel Lisboa"
    assert lisbon.transportations[0].place_of_arrival == "Lisbon Airport"
    assert lisbon.activities[0].name == "Tram 28 ride"
    assert [place.name for place in lisbon.places_to_visit] == ["Belem Tower"]

    # The country did not exist for the user yet: it is added and linked
    assert [country.name for country in journey.custom_countries] == ["Portugal"]
    assert lisbon.places_to_visit[0].custom_country_id == journey.custom_countries[0].id

    # Accommodation 300 + flight 150 + tram 3
    assert journey.costs.spent_money == 453


def test_dry_run_checks_the_draft_without_saving(client, auth_header, user_id):
    response = client.post(f"{URL}?dryRun=true", json=_draft(), headers=auth_header(user_id))

    assert response.status_code == 200
    assert response.get_json() == {"valid": True}
    _assert_nothing_saved()


def test_malformed_draft_is_rejected_with_locations(client, auth_header, user_id):
    draft = _draft()
    del draft["name"]
    draft["stages"][0]["transportations"][0]["type"] = "Spaceship"
    draft["stages"][1]["hotel"] = "typo"

    response = client.post(URL, json=draft, headers=auth_header(user_id))

    assert response.status_code == 400
    assert _locations(response) == {
        "name",
        "stages[0].transportations[0].type",
        "stages[1].hotel",
    }
    _assert_nothing_saved()


def test_errors_of_all_parts_are_returned_together(client, auth_header, user_id):
    draft = _draft()
    lisbon = draft["stages"][0]
    lisbon["transportations"][0]["arrival_latitude"] = None
    lisbon["activities"][0]["name"] = "ab"
    lagos = draft["stages"][1]
    lagos["accommodation"] = {"place": "Camping", "link": "not a link"}
    # Together with Lisbon's 800 more than the journey's 2000
    lagos["budget"] = 1500

    response = client.post(URL, json=draft, headers=auth_header(user_id))

    assert response.status_code == 400
    assert _locations(response) == {
        "stages[0].transportations[0].place_of_arrival",
        "stages[0].activities[0].name",
        "stages[1].accommodation.link",
        "stages[1].budget",
    }
    # The leading ", " of the validators' messages is removed
    messages = [message for error in response.get_json()["errors"] for message in error["messages"]]
    assert not any(message.startswith(",") for message in messages)
    # The valid first stage was flushed but rolled back with the rest
    _assert_nothing_saved()


def test_parts_of_an_invalid_stage_are_not_checked(client, auth_header, user_id):
    """Without a stage there is nothing to attach them to; they are checked once the stage is fixed."""
    draft = _draft()
    draft["stages"][0]["title"] = "ab"
    draft["stages"][0]["activities"][0]["name"] = "ab"

    response = client.post(URL, json=draft, headers=auth_header(user_id))

    assert response.status_code == 400
    assert _locations(response) == {"stages[0].title"}


def test_stages_must_fit_into_the_journey(client, auth_header, user_id):
    draft = _draft(duration_days=5)

    response = client.post(URL, json=draft, headers=auth_header(user_id))

    assert response.status_code == 400
    assert _locations(response) == {"stages[1].duration_days"}


def test_invalid_journey_stops_the_import(client, auth_header, user_id):
    response = client.post(URL, json=_draft(name="ab"), headers=auth_header(user_id))

    assert response.status_code == 400
    assert _locations(response) == {"name"}
    _assert_nothing_saved()


def test_unknown_country_is_reported(client, auth_header, user_id):
    response = client.post(URL, json=_draft(countries=["Atlantis"]), headers=auth_header(user_id))

    assert response.status_code == 400
    assert _locations(response) == {"countries[0]"}
    _assert_nothing_saved()


def test_existing_place_is_assigned_instead_of_duplicated(client, auth_header, user_id):
    country = CustomCountry(name="Portugal", visited=False, user_id=user_id)
    db.session.add(country)
    db.session.flush()
    existing = PlaceToVisit(
        name="Belem Tower", visited=True, favorite=True,
        custom_country_id=country.id, user_id=user_id,
    )
    db.session.add(existing)
    db.session.commit()
    draft = _draft()
    # Different case, and a second stage that wants the same place
    draft["stages"][0]["places_to_visit"][0]["name"] = "belem tower"
    draft["stages"][1]["places_to_visit"] = [{"name": "Belem Tower"}]

    response = client.post(URL, json=draft, headers=auth_header(user_id))

    assert response.status_code == 201
    assert _count(PlaceToVisit) == 1
    assert _count(CustomCountry) == 1
    assert {stage.title for stage in existing.stages} == {"Lisbon", "Lagos"}
    # The user's own data on the place stays as it was
    assert existing.favorite is True


def test_place_without_link_gets_its_first_usable_source(client, auth_header, user_id):
    draft = _draft()
    draft["stages"][0]["places_to_visit"] = [
        {"name": "Belem Tower", "link": "https://example.com/official",
         "sources": ["https://example.com/blog"]},
        {"name": "Alfama", "sources": [
            "not a page",
            "https://example.com/" + "x" * 200,  # too long for the link field
            "https://example.com/alfama",
            "https://example.com/other",
        ]},
        {"name": "Miradouro", "sources": ["ftp://example.com/file"]},
    ]

    response = client.post(URL, json=draft, headers=auth_header(user_id))

    assert response.status_code == 201
    links = {
        place.name: place.link
        for place in db.session.execute(db.select(PlaceToVisit)).scalars()
    }
    # A link of its own wins; otherwise the first source that fits; else none
    assert links == {
        "Belem Tower": "https://example.com/official",
        "Alfama": "https://example.com/alfama",
        "Miradouro": "",
    }


def test_body_must_be_a_json_object(client, auth_header, user_id):
    response = client.post(URL, json=["not", "a", "draft"], headers=auth_header(user_id))

    assert response.status_code == 400
    _assert_nothing_saved()


def test_import_requires_a_token(client, user_id):
    response = client.post(URL, json=_draft())

    assert response.status_code == 401
    _assert_nothing_saved()
