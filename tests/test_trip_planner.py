"""
Tests for the trip planning agent (``app.services.trip_planner_service``)
and its endpoints (``/trip-planner``).

Claude is replaced by a fake client that returns prepared responses, and
OpenStreetMap by a fake search, so no test costs money or needs a network.
The real validators and the real dry-run import check the drafts.
"""

import copy
import json
from datetime import date, datetime
from types import SimpleNamespace

import pytest
from test_trip_import import DRAFT

from app.models import AiUsage, Journey, Stage, TripPlan, User
from app.services import trip_planner_service as service
from app.services.osm_search import OsmPlace
from app.services.trip_planner_service import (
    PlannerUnavailable,
    PlanningFailed,
    TurnResult,
)
from db import db

URL = "/trip-planner/plans"
TODAY = date(2027, 1, 10)

LISBON_AIRPORT = OsmPlace(
    osm_id="node/1",
    name="Lisbon Airport",
    latitude=38.77,
    longitude=-9.13,
    category="aeroway/aerodrome",
    address="Lisbon, Portugal",
    link="https://example.com",
)


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class Block(SimpleNamespace):
    """A response content block; ``to_dict`` like the SDK's models."""

    def to_dict(self):
        return dict(vars(self))


def _text(text):
    return Block(type="text", text=text)


def _tool(block_id, name, tool_input):
    return Block(type="tool_use", id=block_id, name=name, input=tool_input)


def _usage(web_searches=0):
    return SimpleNamespace(
        input_tokens=10_000,
        output_tokens=1_000,
        cache_creation_input_tokens=0,
        cache_read_input_tokens=0,
        server_tool_use=SimpleNamespace(web_search_requests=web_searches),
    )


def _response(*blocks, stop_reason="tool_use", model="claude-sonnet-5-5", container=None, web_searches=0):
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=list(blocks),
        usage=_usage(web_searches),
        model=model,
        container=SimpleNamespace(id=container) if container else None,
    )


class FakeClient:
    """Stands in for ``anthropic.Anthropic``: returns the given responses in order."""

    def __init__(self, *responses):
        self._responses = list(responses)
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        # Copy the message list: the service appends to it after the call
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})
        return self._responses.pop(0)


def _search(query, country_code):
    return [LISBON_AIRPORT] if "Lisbon" in query else []


# One turn: Claude reads the context, geocodes, saves a draft and answers
SONNET_COST = (10_000 * 2.00 + 1_000 * 10.00) / 1_000_000


def _planning_client(draft):
    return FakeClient(
        _response(
            _tool("c1", "get_user_context", {}),
            _tool("g1", "geocode", {"query": "Lisbon Airport, Lisbon", "country": "Portugal"}),
        ),
        _response(_tool("s1", "save_draft", draft)),
        _response(_text("Here is your plan."), stop_reason="end_turn"),
    )


@pytest.fixture()
def user_id(app):
    user = User(username="planner", email="planner@example.com", password="StrongPwd1!")
    db.session.add(user)
    db.session.commit()
    return user.id


def _count(model):
    return db.session.execute(db.select(db.func.count()).select_from(model)).scalar_one()


def _tool_results(call):
    """The tool results the service sent back in its last message."""
    return {item["tool_use_id"]: item for item in call["messages"][-1]["content"]}


# ---------------------------------------------------------------------------
# The agent loop
# ---------------------------------------------------------------------------


def test_a_turn_researches_saves_a_valid_draft_and_answers(user_id):
    client = _planning_client(copy.deepcopy(DRAFT))

    result = service.run_turn(user_id, [], "Plan Portugal", client=client, search=_search, today=TODAY)

    assert result.reply == "Here is your plan."
    assert result.draft["name"] == "Portugal Coast"
    assert result.draft_errors == []
    assert result.cost_usd == pytest.approx(3 * SONNET_COST)
    # Only checked: the dry run left no journey behind
    assert _count(Journey) == 0

    context = json.loads(_tool_results(client.calls[1])["c1"]["content"])
    assert context["today"] == "2027-01-10"
    geocoded = json.loads(_tool_results(client.calls[1])["g1"]["content"])
    assert geocoded[0]["latitude"] == 38.77
    assert json.loads(_tool_results(client.calls[2])["s1"]["content"]) == {
        "saved": True, "valid": True, "errors": [],
    }

    # user, assistant, tool results, assistant, tool results, assistant
    assert [message["role"] for message in result.messages] == [
        "user", "assistant", "user", "assistant", "user", "assistant",
    ]
    first_call = client.calls[0]
    assert first_call["cache_control"] == {"type": "ephemeral"}
    assert first_call["output_config"] == {"effort": "medium"}
    assert first_call["fallbacks"] == "default"
    assert [tool["name"] for tool in first_call["tools"]] == [
        "get_user_context", "geocode", "save_draft", "web_search", "web_fetch",
    ]


def test_the_context_lists_existing_journeys(user_id):
    db.session.add(Journey(
        name="Norway 2027", scheduled_start_time=datetime(2027, 6, 1),
        scheduled_end_time=datetime(2027, 6, 10), duration_days=10,
        countries="Norway", user_id=user_id,
    ))
    db.session.commit()

    context = service.user_context(user_id, TODAY)

    assert context["journeys"] == [{
        "name": "Norway 2027", "start_date": "2027-06-01", "end_date": "2027-06-10",
        "countries": ["Norway"], "stage_titles": [],
    }]


def test_validation_errors_go_back_to_claude(user_id):
    draft = copy.deepcopy(DRAFT)
    draft["stages"][1]["budget"] = 1500  # with Lisbon's 800 more than 2000
    client = _planning_client(draft)

    result = service.run_turn(user_id, [], "Plan Portugal", client=client, search=_search, today=TODAY)

    sent = json.loads(_tool_results(client.calls[2])["s1"]["content"])
    assert sent["saved"] is True
    assert sent["valid"] is False
    assert [error["location"] for error in sent["errors"]] == ["stages[1].budget"]
    # The draft is kept with its errors, so the app can show both
    assert result.draft["stages"][1]["budget"] == 1500
    assert [error["location"] for error in result.draft_errors] == ["stages[1].budget"]
    assert _count(Journey) == 0


def test_a_malformed_draft_does_not_replace_the_last_one(user_id):
    client = _planning_client({"name": "No dates"})

    result = service.run_turn(user_id, [], "Plan", client=client, search=_search, today=TODAY)

    sent = json.loads(_tool_results(client.calls[2])["s1"]["content"])
    assert sent["saved"] is False
    assert "start_date" in {error["location"] for error in sent["errors"]}
    assert result.draft is None


def test_a_paused_turn_is_resumed_in_the_same_container(user_id):
    client = FakeClient(
        _response(_text("Searching"), stop_reason="pause_turn", container="ctr_1", web_searches=3),
        _response(_text("Where do you want to go?"), stop_reason="end_turn"),
    )

    result = service.run_turn(user_id, [], "Plan", client=client, search=_search, today=TODAY)

    assert result.reply == "Where do you want to go?"
    resumed = client.calls[1]
    assert resumed["container"] == "ctr_1"
    # Resumed by sending the paused response back, without a new user message
    assert [message["role"] for message in resumed["messages"]] == ["user", "assistant"]
    # Web searches cost $0.01 each on top of the tokens
    assert result.cost_usd == pytest.approx(2 * SONNET_COST + 0.03)


def test_the_conversation_continues_from_earlier_turns(user_id):
    earlier = [
        {"role": "user", "content": "Plan Portugal"},
        {"role": "assistant", "content": [{"type": "text", "text": "How long?"}]},
    ]
    client = FakeClient(_response(_text("Got it."), stop_reason="end_turn"))

    result = service.run_turn(user_id, earlier, "One week", client=client, search=_search, today=TODAY)

    assert client.calls[0]["messages"][:2] == earlier
    assert client.calls[0]["messages"][2] == {"role": "user", "content": "One week"}
    assert len(earlier) == 2  # the caller's list is not changed
    assert len(result.messages) == 4


def test_premium_model_plans_with_high_effort(user_id):
    client = FakeClient(_response(_text("Hi"), stop_reason="end_turn", model="claude-opus-5-5"))

    service.run_turn(user_id, [], "Plan", model="claude-opus-5-5", client=client, search=_search, today=TODAY)

    assert client.calls[0]["model"] == "claude-opus-5-5"
    assert client.calls[0]["output_config"] == {"effort": "high"}


def test_a_refusal_fails_with_its_cost(user_id):
    client = FakeClient(_response(stop_reason="refusal"))

    with pytest.raises(PlanningFailed) as error:
        service.run_turn(user_id, [], "Plan", client=client, search=_search, today=TODAY)

    assert error.value.cost_usd == pytest.approx(SONNET_COST)


def test_a_turn_that_does_not_finish_fails(user_id, monkeypatch):
    monkeypatch.setattr(service, "MAX_ROUNDS", 2)
    client = FakeClient(
        _response(_tool("c1", "get_user_context", {})),
        _response(_tool("c2", "get_user_context", {})),
    )

    with pytest.raises(PlanningFailed, match="did not finish"):
        service.run_turn(user_id, [], "Plan", client=client, search=_search, today=TODAY)


def test_geocoding_is_limited_per_turn(user_id, monkeypatch):
    monkeypatch.setattr(service, "MAX_GEOCODES", 1)
    client = FakeClient(
        _response(
            _tool("g1", "geocode", {"query": "Lisbon Airport", "country": "Portugal"}),
            _tool("g2", "geocode", {"query": "Lisbon Oriente", "country": "Portugal"}),
        ),
        _response(_text("Done"), stop_reason="end_turn"),
    )

    service.run_turn(user_id, [], "Plan", client=client, search=_search, today=TODAY)

    results = _tool_results(client.calls[1])
    assert "is_error" not in results["g1"]
    assert results["g2"]["is_error"] is True


def test_unknown_model_is_unavailable(user_id):
    with pytest.raises(PlannerUnavailable):
        service.run_turn(user_id, [], "Plan", model="claude-unknown", client=FakeClient())


# ---------------------------------------------------------------------------
# Endpoints (the agent turn is replaced)
# ---------------------------------------------------------------------------


@pytest.fixture()
def fake_turn(monkeypatch):
    """Replaces the agent turn; it answers and saves ``fake_turn.draft``."""
    calls = []

    class Fake(list):
        draft = copy.deepcopy(DRAFT)
        draft_errors = ()
        error = None

    fake = Fake()

    def run_turn(user_id, messages, user_message, model=None):
        calls.append({"messages": messages, "message": user_message, "model": model})
        fake.append(calls[-1])
        if fake.error:
            raise fake.error
        return TurnResult(
            reply=f"Answer to {user_message}",
            messages=[*messages, {"role": "user", "content": user_message},
                      {"role": "assistant", "content": [{"type": "text", "text": "ok"}]}],
            draft=copy.deepcopy(fake.draft),
            draft_errors=fake.draft_errors,
            cost_usd=0.25,
            model=model,
        )

    monkeypatch.setattr(service, "run_turn", run_turn)
    return fake


def _start(client, headers, message="Plan Portugal", **extra):
    return client.post(URL, json={"message": message, **extra}, headers=headers)


def test_starting_a_plan_saves_the_chat_draft_and_cost(client, auth_header, user_id, fake_turn):
    response = _start(client, auth_header(user_id))

    assert response.status_code == 201
    data = response.get_json()
    assert data["reply"] == "Answer to Plan Portugal"
    plan = data["plan"]
    assert plan["title"] == "Portugal Coast"
    assert [entry["role"] for entry in plan["chat"]] == ["user", "assistant"]
    assert plan["draft"]["name"] == "Portugal Coast"
    assert plan["costUsd"] == 0.25
    assert fake_turn[0]["model"] == "claude-sonnet-5-5"
    assert db.session.execute(db.select(AiUsage.feature, AiUsage.cost_usd)).one() == ("trip_planner", 0.25)


def test_a_message_continues_the_saved_conversation(client, auth_header, user_id, fake_turn):
    headers = auth_header(user_id)
    plan_id = _start(client, headers).get_json()["plan"]["id"]

    response = client.post(
        f"{URL}/{plan_id}/messages", json={"message": "Cheaper hotels", "model": "claude-opus-5-5"}, headers=headers,
    )

    assert response.status_code == 200
    assert len(fake_turn[1]["messages"]) == 2  # the first turn, from the database
    assert fake_turn[1]["model"] == "claude-opus-5-5"
    plan = response.get_json()["plan"]
    assert len(plan["chat"]) == 4
    assert plan["costUsd"] == 0.5


def test_a_failed_turn_keeps_the_plan_and_records_the_cost(client, auth_header, user_id, fake_turn):
    headers = auth_header(user_id)
    plan_id = _start(client, headers).get_json()["plan"]["id"]
    fake_turn.error = PlanningFailed("The AI declined this request.", 0.1)

    response = client.post(f"{URL}/{plan_id}/messages", json={"message": "More"}, headers=headers)

    assert response.status_code == 502
    assert response.get_json()["costUsd"] == 0.1
    plan = db.session.get(TripPlan, plan_id)
    assert len(plan.chat) == 2
    assert _count(AiUsage) == 2


def test_importing_creates_the_journey_once(client, auth_header, user_id, fake_turn):
    headers = auth_header(user_id)
    plan_id = _start(client, headers).get_json()["plan"]["id"]

    response = client.post(f"{URL}/{plan_id}/import", headers=headers)

    assert response.status_code == 201
    journey = db.session.get(Journey, response.get_json()["journeyId"])
    assert journey.name == "Portugal Coast"
    assert _count(Stage) == 2
    plan = client.get(f"{URL}/{plan_id}", headers=headers).get_json()["plan"]
    assert plan["status"] == "imported"
    assert plan["journeyId"] == journey.id

    assert client.post(f"{URL}/{plan_id}/import", headers=headers).status_code == 409
    assert client.post(f"{URL}/{plan_id}/messages", json={"message": "x"}, headers=headers).status_code == 409


def test_an_invalid_draft_is_not_imported(client, auth_header, user_id, fake_turn):
    fake_turn.draft["stages"][1]["budget"] = 1500
    headers = auth_header(user_id)
    plan_id = _start(client, headers).get_json()["plan"]["id"]

    response = client.post(f"{URL}/{plan_id}/import", headers=headers)

    assert response.status_code == 400
    assert [error["location"] for error in response.get_json()["errors"]] == ["stages[1].budget"]
    assert _count(Journey) == 0
    assert db.session.get(TripPlan, plan_id).status == "planning"


def test_a_plan_without_draft_cannot_be_imported(client, auth_header, user_id, fake_turn):
    fake_turn.draft = None
    headers = auth_header(user_id)
    plan_id = _start(client, headers).get_json()["plan"]["id"]

    response = client.post(f"{URL}/{plan_id}/import", headers=headers)

    assert response.status_code == 400


def test_list_get_and_delete(client, auth_header, user_id, fake_turn):
    headers = auth_header(user_id)
    plan_id = _start(client, headers).get_json()["plan"]["id"]

    plans = client.get(URL, headers=headers).get_json()["plans"]
    assert [(plan["id"], plan["hasDraft"]) for plan in plans] == [(plan_id, True)]
    assert "chat" not in plans[0]

    assert client.delete(f"{URL}/{plan_id}", headers=headers).status_code == 204
    assert client.get(f"{URL}/{plan_id}", headers=headers).status_code == 404


def test_another_users_plan_is_not_found(client, auth_header, user_id, fake_turn):
    plan_id = _start(client, auth_header(user_id)).get_json()["plan"]["id"]
    other = User(username="other", email="other@example.com", password="StrongPwd1!")
    db.session.add(other)
    db.session.commit()
    headers = auth_header(other.id)

    assert client.get(f"{URL}/{plan_id}", headers=headers).status_code == 404
    assert client.post(f"{URL}/{plan_id}/messages", json={"message": "x"}, headers=headers).status_code == 404
    assert client.post(f"{URL}/{plan_id}/import", headers=headers).status_code == 404
    assert client.delete(f"{URL}/{plan_id}", headers=headers).status_code == 404
    assert len(fake_turn) == 1


@pytest.mark.parametrize(
    "body",
    [{}, {"message": "   "}, {"message": "x" * 2001}, {"message": "Plan", "model": "gold"}],
)
def test_invalid_requests_are_rejected(client, auth_header, user_id, fake_turn, body):
    response = client.post(URL, json=body, headers=auth_header(user_id))

    assert response.status_code == 400
    assert fake_turn == []
    assert _count(TripPlan) == 0
