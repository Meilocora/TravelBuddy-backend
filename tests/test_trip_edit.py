"""
Tests for editing an existing journey with a trip draft (``trip_edit_service``).

A journey is imported from the hand-written draft of the import tests, then
exported with its ids, changed like the planner would change it, checked
and applied. The real validators run, so the edited journey has to follow
the same rules as a new one.
"""

import copy
from datetime import date, datetime, timedelta

import pytest
from test_trip_import import DRAFT

from app.models import (
    Activity,
    Journey,
    Medium,
    PlaceToVisit,
    Spendings,
    Stage,
    Transportation,
    User,
)
from app.services import trip_edit_service, trip_import_service
from app.services.trip_edit_service import JourneyChanged
from app.services.trip_import_service import DraftRejected
from db import db


@pytest.fixture()
def user_id(app):
    user = User(username="editor", email="editor@example.com", password="StrongPwd1!")
    db.session.add(user)
    db.session.commit()
    return user.id


@pytest.fixture()
def journey(user_id):
    journey = trip_import_service.import_draft(user_id, copy.deepcopy(DRAFT))
    db.session.commit()
    return journey


def _base(journey):
    return trip_edit_service.journey_to_draft(db.session.get(Journey, journey.id))


def _locations(errors):
    return [error["location"] for error in errors]


def _apply(user_id, journey, draft, base=None):
    base = base or _base(journey)
    result = trip_edit_service.apply_edit(user_id, db.session.get(Journey, journey.id), base, draft)
    db.session.commit()
    return result


def _add_spending(stage_id):
    stage = db.session.get(Stage, stage_id)
    db.session.add(Spendings(
        name="Coffee", amount=4, date=datetime(2027, 5, 2), category="Food", costs_id=stage.costs.id,
    ))
    db.session.commit()


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------


def test_the_export_is_a_valid_draft_with_the_ids_of_all_parts(journey):
    base = _base(journey)

    lisbon, lagos = base["stages"]
    stage = db.session.get(Journey, journey.id).stages[0]
    assert lisbon["id"] == stage.id
    assert lisbon["accommodation"]["id"] == stage.accommodations[0].id
    assert lisbon["transportations"][0]["id"] == stage.transportations[0].id
    assert lisbon["activities"][0]["name"] == "Tram 28 ride"
    assert lisbon["places_to_visit"][0]["name"] == "Belem Tower"
    assert base["budget"] == 2000
    assert base["start_date"] == "2027-05-01"
    # The app's empty accommodation of a stage counts as none
    assert lagos["accommodation"] is None
    # It is a draft the planner can send back as it is
    trip_import_service.parse_draft(base)


def test_an_unchanged_export_changes_nothing(user_id, journey):
    base = _base(journey)

    assert trip_edit_service.describe_changes(base, copy.deepcopy(base)) == []
    _apply(user_id, journey, copy.deepcopy(base))

    assert _base(journey) == base


# ---------------------------------------------------------------------------
# Applying
# ---------------------------------------------------------------------------


def test_changes_are_applied_to_the_existing_rows(user_id, journey):
    base = _base(journey)
    lisbon_id = base["stages"][0]["id"]
    transportation_id = base["stages"][0]["transportations"][0]["id"]
    _add_spending(lisbon_id)
    draft = copy.deepcopy(base)
    draft["name"] = "Portugal Coast Trip"
    lisbon = draft["stages"][0]
    lisbon["budget"] = 900
    lisbon["transportations"][0]["costs"] = 180
    lisbon["activities"].append({"name": "Fado evening", "place": "Alfama", "costs": 30})
    draft["stages"][1]["accommodation"] = {"place": "Lagos Camping", "costs": 120}

    _apply(user_id, journey, draft)

    updated = db.session.get(Journey, journey.id)
    assert updated.name == "Portugal Coast Trip"
    stage = db.session.get(Stage, lisbon_id)
    assert stage.costs.budget == 900
    # The same rows: the spending of the stage is still there
    assert db.session.get(Transportation, transportation_id).transportation_costs == 180
    assert [spending.name for spending in stage.costs.spendings] == ["Coffee"]
    assert sorted(activity.name for activity in stage.activities) == ["Fado evening", "Tram 28 ride"]
    lagos = updated.stages[1]
    assert [accommodation.place for accommodation in lagos.accommodations] == ["Lagos Camping"]
    # Accommodation 300 + flight 180 + tram 3 + fado 30 + camping 120 + coffee 4
    assert updated.costs.spent_money == 637


def test_left_out_parts_are_removed_and_new_stages_added(user_id, journey):
    base = _base(journey)
    draft = copy.deepcopy(base)
    draft["stages"][0]["activities"] = []
    draft["stages"][0]["transportations"] = []
    draft["stages"] = [
        draft["stages"][0],
        {"title": "Porto", "country": "Portugal", "duration_days": 4, "budget": 500,
         "activities": [{"name": "Port wine tasting", "place": "Gaia", "costs": 25}]},
    ]

    _apply(user_id, journey, draft)

    updated = db.session.get(Journey, journey.id)
    assert [stage.title for stage in updated.stages] == ["Lisbon", "Porto"]
    assert [stage.position for stage in updated.stages] == [1, 2]
    # SQLite may give the new stage the freed id, so look for the title
    assert db.session.execute(db.select(Stage).filter_by(title="Lagos")).first() is None
    assert updated.stages[0].transportations == []
    porto = updated.stages[1]
    assert porto.scheduled_start_time == updated.stages[0].scheduled_end_time
    assert [activity.name for activity in porto.activities] == ["Port wine tasting"]
    assert porto.costs.budget == 500
    # The new stage has the accommodation row the app expects
    assert len(porto.accommodations) <= 1


def test_stages_can_be_reordered(user_id, journey):
    base = _base(journey)
    draft = copy.deepcopy(base)
    draft["stages"].reverse()
    # The flight now arrives at the second stage's day, so it moves along
    draft["stages"][1]["transportations"] = []

    _apply(user_id, journey, draft)

    updated = db.session.get(Journey, journey.id)
    assert [stage.title for stage in updated.stages] == ["Lagos", "Lisbon"]
    assert updated.stages[0].scheduled_start_time == datetime(2027, 5, 1)


def test_places_are_assigned_or_removed_from_the_stage_but_kept(user_id, journey):
    base = _base(journey)
    belem_id = base["stages"][0]["places_to_visit"][0]["id"]
    draft = copy.deepcopy(base)
    draft["stages"][0]["places_to_visit"] = [{"name": "Alfama", "link": "https://example.com/alfama"}]

    _apply(user_id, journey, draft)

    belem = db.session.get(PlaceToVisit, belem_id)
    assert belem is not None
    assert belem.stages == []
    lisbon = db.session.get(Stage, base["stages"][0]["id"])
    assert [place.name for place in lisbon.places_to_visit] == ["Alfama"]


def test_a_place_may_stay_on_several_stages(user_id, journey):
    base = _base(journey)
    belem = base["stages"][0]["places_to_visit"][0]
    lagos = db.session.get(Stage, base["stages"][1]["id"])
    lagos.places_to_visit.append(db.session.get(PlaceToVisit, belem["id"]))
    db.session.commit()
    base = _base(journey)

    _, errors = trip_edit_service.check_edit(user_id, journey.id, base, copy.deepcopy(base))

    assert errors == []


def test_a_journey_changed_since_the_planner_read_it_is_not_touched(user_id, journey):
    base = _base(journey)
    db.session.get(Stage, base["stages"][0]["id"]).title = "Lisboa"
    db.session.commit()
    draft = copy.deepcopy(base)
    draft["budget"] = 2500

    with pytest.raises(JourneyChanged):
        _apply(user_id, journey, draft, base=base)
    db.session.rollback()

    assert db.session.get(Journey, journey.id).costs.budget == 2000


# ---------------------------------------------------------------------------
# Checking
# ---------------------------------------------------------------------------


def test_the_check_uses_the_rules_of_a_new_journey_and_changes_nothing(user_id, journey):
    base = _base(journey)
    draft = copy.deepcopy(base)
    draft["stages"][1]["budget"] = 1500  # with Lisbon's 800 more than 2000

    data, errors = trip_edit_service.check_edit(user_id, journey.id, base, draft)

    assert _locations(errors) == ["stages[1].budget"]
    assert data["stages"][1]["budget"] == 1500
    # The dry run deleted and re-imported the journey; all of it was rolled back
    assert _base(journey) == base
    assert db.session.execute(db.select(db.func.count()).select_from(Journey)).scalar_one() == 1


def test_own_name_and_stage_titles_do_not_count_as_taken(user_id, journey):
    base = _base(journey)

    _, errors = trip_edit_service.check_edit(user_id, journey.id, base, copy.deepcopy(base))

    assert errors == []


def test_ids_must_belong_to_the_journey_and_stay_in_their_stage(user_id, journey):
    base = _base(journey)
    draft = copy.deepcopy(base)
    tram = draft["stages"][0]["activities"].pop()
    draft["stages"][1]["activities"] = [tram]  # moved with its id
    draft["stages"][0]["transportations"][0]["id"] = 99999
    twice = copy.deepcopy(base)
    twice["stages"][1]["id"] = twice["stages"][0]["id"]

    _, errors = trip_edit_service.check_edit(user_id, journey.id, base, draft)
    _, twice_errors = trip_edit_service.check_edit(user_id, journey.id, base, twice)

    messages = {error["location"]: error["messages"][0] for error in errors}
    assert "Belongs to the stage 'Lisbon'" in messages["stages[1].activities[0].id"]
    assert messages["stages[0].transportations[0].id"].startswith("Unknown id")
    assert {"location": "stages[1].id", "messages": ["This id is used twice."]} in twice_errors


def test_stages_with_spendings_or_photos_cannot_be_removed(user_id, journey):
    base = _base(journey)
    lisbon_id, lagos_id = (stage["id"] for stage in base["stages"])
    _add_spending(lisbon_id)
    db.session.add(Medium(
        medium_type="image", url="file://photo.jpg", favorite=False, timestamp=datetime(2027, 5, 5),
        storage_type="local", user_id=user_id, stage_id=lagos_id,
    ))
    db.session.commit()
    draft = copy.deepcopy(base)
    draft["stages"] = [{"title": "Porto", "country": "Portugal", "duration_days": 4, "budget": 500}]

    with pytest.raises(DraftRejected) as rejected:
        _apply(user_id, journey, draft)
    db.session.rollback()

    messages = [error["messages"][0] for error in rejected.value.errors if error["location"] == "stages"]
    assert len(messages) == 2
    assert "'Lisbon'" in messages[0] and "spendings or photos" in messages[0]
    assert db.session.get(Stage, lisbon_id) is not None


def test_a_draft_of_a_deleted_journey_cannot_be_checked(user_id, journey):
    base = _base(journey)
    db.session.delete(db.session.get(Journey, journey.id))
    db.session.commit()

    from app.services.errors import NotFoundError

    with pytest.raises(NotFoundError):
        trip_edit_service.check_edit(user_id, journey.id, base, copy.deepcopy(base))


# ---------------------------------------------------------------------------
# Journeys under way
# ---------------------------------------------------------------------------


def _under_way(journey):
    """
    Moves the journey so that it began yesterday, by the real clock: Lisbon
    (4 days) is under way, Lagos still to come, and the flight was yesterday.
    The app's rules do not allow a new transportation in the past.
    """
    from app.routes.db_util import recalculate_stage_dates

    start = datetime.combine(date.today() - timedelta(days=1), datetime.min.time())
    journey = db.session.get(Journey, journey.id)
    journey.scheduled_start_time = start
    journey.scheduled_end_time = start + timedelta(days=journey.duration_days - 1)
    flight = journey.stages[0].transportations[0]
    flight.start_time = start + timedelta(hours=8)
    flight.arrival_time = start + timedelta(hours=11, minutes=30)
    recalculate_stage_dates(journey)
    db.session.commit()
    return journey


def test_what_already_happened_is_known_by_date():
    base = {"start_date": "2027-05-01", "stages": [
        {"id": 1, "duration_days": 4, "transportations": [{"id": 7, "start_time": "2027-05-01T08:00:00"}]},
        {"id": 2, "duration_days": 4, "transportations": []},
    ]}

    # Lisbon (1-4 May) is over, Lagos (4-7 May) began on its first day
    assert trip_edit_service.past_parts(base, date(2027, 5, 5), datetime(2027, 5, 5, 9)) == {
        "ended_stage_ids": [1], "ongoing_stage_ids": [2], "transportation_ids": [7],
    }
    # On the shared day Lisbon is still going on and Lagos has not begun
    assert trip_edit_service.past_parts(base, date(2027, 5, 4), datetime(2027, 5, 4, 9)) == {
        "ended_stage_ids": [], "ongoing_stage_ids": [1], "transportation_ids": [7],
    }
    # On the first day only what has already left counts
    assert trip_edit_service.past_parts(base, date(2027, 5, 1), datetime(2027, 5, 1, 7)) is None
    assert trip_edit_service.past_parts(base, date(2027, 5, 1), datetime(2027, 5, 1, 9)) == {
        "ended_stage_ids": [], "ongoing_stage_ids": [], "transportation_ids": [7],
    }


def test_a_journey_under_way_can_be_changed_from_today_on(user_id, journey):
    journey = _under_way(journey)
    base = _base(journey)
    flight = copy.deepcopy(base["stages"][0]["transportations"][0])
    draft = copy.deepcopy(base)
    draft["stages"][0]["activities"].append({"name": "Fado evening", "place": "Alfama", "costs": 30})
    draft["stages"][1]["budget"] = 700
    draft["stages"].append({"title": "Faro", "country": "Portugal", "duration_days": 1, "budget": 100})

    _, errors = trip_edit_service.check_edit(user_id, journey.id, base, draft)
    assert errors == []
    _apply(user_id, journey, draft)

    updated = _base(journey)
    assert [stage["title"] for stage in updated["stages"]] == ["Lisbon", "Lagos", "Faro"]
    # The flight of yesterday passed the check and is unchanged
    assert updated["stages"][0]["transportations"] == [flight]
    assert updated["start_date"] == base["start_date"]
    assert db.session.execute(db.select(Activity).filter_by(name="Fado evening")).scalar_one()


def test_what_already_happened_stays(user_id, journey):
    journey = _under_way(journey)
    base = _base(journey)

    def errors_of(change):
        draft = copy.deepcopy(base)
        change(draft)
        return trip_edit_service.check_edit(user_id, journey.id, base, draft)[1]

    def later_start(draft):
        draft["start_date"] = date.today().isoformat()

    def changed_flight(draft):
        draft["stages"][0]["transportations"][0]["costs"] = 99

    def removed_flight(draft):
        draft["stages"][0]["transportations"] = []

    def shortened_stage(draft):
        draft["stages"][0]["duration_days"] = 1  # would have ended yesterday

    def stage_before(draft):
        draft["stages"].insert(0, {"title": "Porto", "country": "Portugal", "duration_days": 1, "budget": 50})

    assert _locations(errors_of(later_start)) == ["start_date"]
    assert "has already started" in errors_of(changed_flight)[0]["messages"][0]
    assert _locations(errors_of(changed_flight)) == ["stages[0].transportations[0]"]
    assert _locations(errors_of(removed_flight)) == ["stages"]
    assert _locations(errors_of(shortened_stage)) == ["stages[0].duration_days"]
    assert "'Lisbon'" in errors_of(stage_before)[0]["messages"][0]


def test_a_stage_that_is_over_only_changes_its_budget(user_id, journey):
    base = _base(journey)
    # 5 May: Lisbon (1-4 May) is over, the traveller is in Lagos
    today, now = date(2027, 5, 5), datetime(2027, 5, 5, 9)
    budget = copy.deepcopy(base)
    budget["stages"][0]["budget"] = 700
    title = copy.deepcopy(budget)
    title["stages"][0]["title"] = "Lisboa"
    activity = copy.deepcopy(base)
    activity["stages"][0]["activities"] = []

    assert trip_edit_service.check_edit(user_id, journey.id, base, budget, today, now)[1] == []
    for draft in (title, activity):
        errors = trip_edit_service.check_edit(user_id, journey.id, base, draft, today, now)[1]
        assert _locations(errors) == ["stages[0]"]
        assert "is over" in errors[0]["messages"][0]


def test_a_journey_that_is_over_has_ended(journey):
    journey = db.session.get(Journey, journey.id)

    assert not trip_edit_service.has_ended(journey, date(2027, 5, 7))
    assert trip_edit_service.has_ended(journey, date(2027, 5, 8))


# ---------------------------------------------------------------------------
# What changes, for the app
# ---------------------------------------------------------------------------


def test_the_changes_list_what_applying_does(journey):
    base = _base(journey)
    draft = copy.deepcopy(base)
    draft["budget"] = 2500
    draft["stages"][0]["activities"][0]["costs"] = 5
    draft["stages"][0]["places_to_visit"] = []
    draft["stages"][1]["accommodation"] = {"place": "Lagos Camping", "costs": 120}
    draft["stages"].insert(1, {"title": "Evora", "country": "Portugal", "duration_days": 2, "budget": 100})

    changes = trip_edit_service.describe_changes(base, draft)

    assert changes == [
        {"action": "changed", "kind": "journey", "name": "Portugal Coast", "stage": None,
         "fields": [{"field": "budget", "old": 2000, "new": 2500}]},
        {"action": "changed", "kind": "activity", "name": "Tram 28 ride", "stage": "Lisbon",
         "fields": [{"field": "costs", "old": 3, "new": 5}]},
        {"action": "removed", "kind": "place", "name": "Belem Tower", "stage": "Lisbon"},
        {"action": "added", "kind": "stage", "name": "Evora", "stage": "Evora"},
        {"action": "added", "kind": "accommodation", "name": "Lagos Camping", "stage": "Lagos"},
    ]


def test_a_moved_stage_is_reported_but_not_the_ones_after_an_insert(journey):
    base = _base(journey)
    reordered = copy.deepcopy(base)
    reordered["stages"].reverse()

    changes = trip_edit_service.describe_changes(base, reordered)

    assert {(change["name"], tuple(field["field"] for field in change["fields"])) for change in changes} == {
        ("Lagos", ("position",)), ("Lisbon", ("position",)),
    }


def test_removed_stages_are_listed_last(journey):
    base = _base(journey)
    draft = copy.deepcopy(base)
    draft["stages"] = draft["stages"][:1]

    changes = trip_edit_service.describe_changes(base, draft)

    assert changes == [{"action": "removed", "kind": "stage", "name": "Lagos", "stage": "Lagos"}]

