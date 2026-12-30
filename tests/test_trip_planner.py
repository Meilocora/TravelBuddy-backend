"""
Tests for the trip planning agent (``app.services.trip_planner_service``)
and its endpoints (``/trip-planner``).

Claude is replaced by a fake client that streams prepared responses, and
OpenStreetMap by a fake search, so no test costs money or needs a network.
The real validators and the real dry-run import check the drafts.

The endpoints run a turn in a background thread; the tests run it inline
instead (``inline_turns``), so the answer is saved before the request returns.
"""

import copy
import json
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from test_trip_import import DRAFT

from app.models import AiUsage, Journey, Stage, TripPlan, User
from app.routes import trip_planner_routes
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


def _server_tool(block_id, name, tool_input):
    return Block(type="server_tool_use", id=block_id, name=name, input=tool_input)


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


class FakeStream:
    """Stands in for the SDK's message stream: one stop event per content block."""

    def __init__(self, response):
        self._response = response

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        for block in self._response.content:
            yield SimpleNamespace(type="content_block_stop", content_block=block)

    def get_final_message(self):
        return self._response


class FakeClient:
    """Stands in for ``anthropic.Anthropic``: streams the given responses in order."""

    def __init__(self, *responses):
        self._responses = list(responses)
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))

    def _stream(self, **kwargs):
        # Copy the message list: the service appends to it after the call
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})
        return FakeStream(self._responses.pop(0))


class RecordedProgress:
    def __init__(self):
        self.steps = []
        self.costs = []

    def step(self, step):
        self.steps.append(step)

    def cost(self, total):
        self.costs.append(total)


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


def test_without_api_key_the_planner_is_unavailable(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    with pytest.raises(PlannerUnavailable, match="not configured"):
        service.ensure_available("claude-sonnet-5-5")


def test_every_tool_call_is_reported_as_a_step(user_id):
    draft = copy.deepcopy(DRAFT)
    draft["stages"][1]["budget"] = 1500
    client = FakeClient(
        _response(
            _server_tool("w1", "web_search", {"query": "train  Lisbon Porto\nprice"}),
            _server_tool("w2", "web_fetch", {"url": "https://www.cp.pt/en/timetables"}),
            _server_tool("x1", "code_execution", {"code": "print(1)"}),
            _text("Searching"),
            stop_reason="pause_turn",
        ),
        _response(
            _tool("c1", "get_user_context", {}),
            _tool("g1", "geocode", {"query": "Lisbon Airport, Lisbon", "country": "Portugal"}),
        ),
        _response(_tool("s1", "save_draft", draft)),
        _response(_text("Here is your plan."), stop_reason="end_turn"),
    )
    progress = RecordedProgress()

    service.run_turn(user_id, [], "Plan", client=client, search=_search, today=TODAY, progress=progress)

    assert progress.steps == [
        {"kind": "search", "detail": "train Lisbon Porto price"},
        {"kind": "read", "detail": "cp.pt"},
        {"kind": "analyze", "detail": None},
        {"kind": "context", "detail": None},
        {"kind": "geocode", "detail": "Lisbon Airport, Lisbon"},
        {"kind": "save_draft", "detail": "Portugal Coast"},
        # Reported after the check: the budget is one problem
        {"kind": "draft_checked", "detail": None, "problems": 1},
    ]
    # The cost so far after every response
    assert progress.costs == pytest.approx([SONNET_COST * n for n in (1, 2, 3, 4)])


def test_long_step_details_are_shortened():
    step = service.step_for_block(_server_tool("w1", "web_search", {"query": "x" * 300}))

    assert len(step["detail"]) == service.STEP_DETAIL_LENGTH
    assert step["detail"].endswith("…")


def test_a_turn_past_its_deadline_fails(user_id, monkeypatch):
    monkeypatch.setattr(service, "TURN_DEADLINE_SECONDS", -1)

    with pytest.raises(PlanningFailed, match="did not finish"):
        service.run_turn(user_id, [], "Plan", client=FakeClient(), search=_search, today=TODAY)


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

    def run_turn(user_id, messages, user_message, model=None, progress=None, edit=None):
        calls.append({"messages": messages, "message": user_message, "model": model, "edit": edit})
        fake.append(calls[-1])
        progress.step({"kind": "search", "detail": "Portugal"})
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
    monkeypatch.setattr(service, "ensure_available", lambda model: None)
    return fake


@pytest.fixture(autouse=True)
def inline_turns(monkeypatch):
    """Runs the background part of a turn inside the request instead of a thread."""
    turns = SimpleNamespace(started=[], paused=False)

    def start(work, *args):
        turns.started.append((work, args))
        # Paused: the turn stays running, as while the thread still works
        if not turns.paused:
            work(*args)

    monkeypatch.setattr(trip_planner_routes, "_start_in_background", start)
    return turns


def _plan(client, headers, plan_id):
    return client.get(f"{URL}/{plan_id}", headers=headers).get_json()["plan"]


def _start(client, headers, message="Plan Portugal", **extra):
    return client.post(URL, json={"message": message, **extra}, headers=headers)


def test_starting_a_plan_answers_at_once_and_saves_the_turn_later(client, auth_header, user_id, fake_turn):
    headers = auth_header(user_id)
    response = _start(client, headers)

    assert response.status_code == 202
    started = response.get_json()["plan"]
    assert started["chat"] == []
    assert started["turnStatus"] == "running"
    assert started["turn"]["message"] == "Plan Portugal"
    assert started["turn"]["model"] == "claude-sonnet-5-5"
    assert started["turn"]["steps"] == []

    plan = _plan(client, headers, started["id"])
    assert plan["turn"] is None
    assert plan["turnStatus"] is None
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

    assert response.status_code == 202
    assert len(fake_turn[1]["messages"]) == 2  # the first turn, from the database
    assert fake_turn[1]["model"] == "claude-opus-5-5"
    plan = _plan(client, headers, plan_id)
    assert len(plan["chat"]) == 4
    assert plan["costUsd"] == 0.5


def test_a_failed_turn_keeps_the_plan_and_records_the_cost(client, auth_header, user_id, fake_turn):
    headers = auth_header(user_id)
    plan_id = _start(client, headers).get_json()["plan"]["id"]
    fake_turn.error = PlanningFailed("The AI declined this request.", 0.1)

    response = client.post(f"{URL}/{plan_id}/messages", json={"message": "More"}, headers=headers)

    assert response.status_code == 202
    plan = _plan(client, headers, plan_id)
    assert plan["turnStatus"] == "failed"
    # The message stays, so the app can offer it again
    assert plan["turn"]["message"] == "More"
    assert plan["turn"]["error"] == "The AI declined this request."
    assert plan["turn"]["costUsd"] == 0.1
    assert len(plan["chat"]) == 2
    assert plan["costUsd"] == pytest.approx(0.35)
    assert _count(AiUsage) == 2

    # Sending again starts a new turn and clears the failed one
    fake_turn.error = None
    client.post(f"{URL}/{plan_id}/messages", json={"message": "More"}, headers=headers)
    plan = _plan(client, headers, plan_id)
    assert plan["turn"] is None
    assert len(plan["chat"]) == 4


def test_a_failed_first_turn_keeps_the_new_plan(client, auth_header, user_id, fake_turn):
    fake_turn.error = PlanningFailed("Could not reach the AI service.", 0.0)
    headers = auth_header(user_id)

    plan_id = _start(client, headers).get_json()["plan"]["id"]

    plan = _plan(client, headers, plan_id)
    assert plan["chat"] == []
    assert plan["title"] == "Plan Portugal"
    assert plan["turnStatus"] == "failed"
    assert _count(AiUsage) == 0  # nothing was spent


def test_the_steps_of_a_running_turn_can_be_polled(client, auth_header, user_id, fake_turn, inline_turns):
    inline_turns.paused = True
    headers = auth_header(user_id)
    plan_id = _start(client, headers).get_json()["plan"]["id"]

    progress = service.TurnProgress(plan_id)
    progress.step({"kind": "search", "detail": "Porto hotels"})
    progress.cost(0.07)

    turn = _plan(client, headers, plan_id)["turn"]
    assert turn["status"] == "running"
    assert [(step["kind"], step["detail"]) for step in turn["steps"]] == [("search", "Porto hotels")]
    assert turn["steps"][0]["at"].endswith("Z")
    assert turn["costUsd"] == 0.07


def test_a_running_turn_blocks_another_message_and_the_import(client, auth_header, user_id, fake_turn, inline_turns):
    inline_turns.paused = True
    headers = auth_header(user_id)
    plan_id = _start(client, headers).get_json()["plan"]["id"]

    assert client.post(f"{URL}/{plan_id}/messages", json={"message": "x"}, headers=headers).status_code == 409
    assert client.post(f"{URL}/{plan_id}/import", headers=headers).status_code == 409
    assert len(inline_turns.started) == 1


def test_an_interrupted_turn_counts_as_failed(client, auth_header, user_id, fake_turn, inline_turns):
    inline_turns.paused = True
    headers = auth_header(user_id)
    plan_id = _start(client, headers).get_json()["plan"]["id"]
    plan = db.session.get(TripPlan, plan_id)
    started = datetime.now(UTC).replace(tzinfo=None) - service.STALE_AFTER - timedelta(minutes=1)
    plan.turn = {**plan.turn, "startedAt": started.isoformat(timespec="seconds") + "Z"}
    db.session.commit()

    turn = _plan(client, headers, plan_id)["turn"]
    assert turn["status"] == "failed"
    assert turn["error"] == service.INTERRUPTED_MESSAGE

    # A new message may start
    inline_turns.paused = False
    response = client.post(f"{URL}/{plan_id}/messages", json={"message": "Again"}, headers=headers)
    assert response.status_code == 202


def test_a_plan_deleted_during_its_turn_stays_deleted(client, auth_header, user_id, fake_turn, inline_turns):
    inline_turns.paused = True
    headers = auth_header(user_id)
    plan_id = _start(client, headers).get_json()["plan"]["id"]
    assert client.delete(f"{URL}/{plan_id}", headers=headers).status_code == 204

    work, args = inline_turns.started[0]
    work(*args)

    assert _count(TripPlan) == 0
    # The answer was paid for, so its cost is recorded
    assert _count(AiUsage) == 1


def test_without_api_key_no_plan_is_started(client, auth_header, user_id, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    response = _start(client, auth_header(user_id))

    assert response.status_code == 503
    assert _count(TripPlan) == 0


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


# ---------------------------------------------------------------------------
# Editing an existing journey
# ---------------------------------------------------------------------------


def _existing_journey(user_id):
    from app.services import trip_import_service

    journey = trip_import_service.import_draft(user_id, copy.deepcopy(DRAFT))
    db.session.commit()
    return journey.id


def _edited(user_id, journey_id, **changes):
    """The journey exported with its ids, with ``changes`` applied to it."""
    from app.services import trip_edit_service

    draft = trip_edit_service.journey_to_draft(db.session.get(Journey, journey_id))
    draft.update(changes)
    return draft


def test_an_edit_turn_reads_the_journey_and_checks_the_changes(user_id):
    journey_id = _existing_journey(user_id)
    base = _edited(user_id, journey_id)
    edit = service.EditTarget(journey_id, base)
    client = _planning_client(_edited(user_id, journey_id, budget=2500))

    result = service.run_turn(user_id, [], "More budget", client=client, search=_search, today=TODAY, edit=edit)

    assert client.calls[0]["system"] == service.EDIT_SYSTEM_PROMPT
    context = json.loads(_tool_results(client.calls[1])["c1"]["content"])
    assert context["journey_to_edit"] == base
    assert "already_happened" not in context
    assert json.loads(_tool_results(client.calls[2])["s1"]["content"]) == {
        "saved": True, "valid": True, "errors": [],
    }
    assert result.draft["budget"] == 2500
    # Only checked: the journey is unchanged
    assert db.session.get(Journey, journey_id).costs.budget == 2000
    assert _count(Journey) == 1


def test_an_edit_during_the_journey_tells_what_already_happened(user_id):
    journey_id = _existing_journey(user_id)
    base = _edited(user_id, journey_id)
    client = _planning_client(copy.deepcopy(base))

    # 2 May: the traveller is in Lisbon
    service.run_turn(
        user_id, [], "Change it", client=client, search=_search, today=date(2027, 5, 2),
        edit=service.EditTarget(journey_id, base),
    )

    context = json.loads(_tool_results(client.calls[1])["c1"]["content"])
    assert context["already_happened"]["ongoing_stage_ids"] == [base["stages"][0]["id"]]
    assert context["already_happened"]["ended_stage_ids"] == []
    assert "already_happened" in service.EDIT_SYSTEM_PROMPT


def test_a_new_plan_has_no_journey_to_edit(user_id):
    client = _planning_client(copy.deepcopy(DRAFT))

    service.run_turn(user_id, [], "Plan", client=client, search=_search, today=TODAY)

    assert client.calls[0]["system"] == service.SYSTEM_PROMPT
    assert "journey_to_edit" not in json.loads(_tool_results(client.calls[1])["c1"]["content"])


def _start_edit(client, headers, journey_id, fake_turn, **changes):
    fake_turn.draft = _edited(None, journey_id, **changes)
    return _start(client, headers, "Change it", journeyId=journey_id)


def test_an_edit_plan_shows_the_changes_and_applies_them(client, auth_header, user_id, fake_turn):
    headers = auth_header(user_id)
    journey_id = _existing_journey(user_id)

    response = _start_edit(client, headers, journey_id, fake_turn, budget=2500)

    assert response.status_code == 202
    started = response.get_json()["plan"]
    assert (started["kind"], started["journeyId"], started["title"]) == ("edit", journey_id, "Edit: Portugal Coast")
    assert fake_turn[0]["edit"].journey_id == journey_id
    plan = _plan(client, headers, started["id"])
    assert plan["title"] == "Edit: Portugal Coast"
    assert plan["changes"] == [{
        "action": "changed", "kind": "journey", "name": "Portugal Coast", "stage": None,
        "fields": [{"field": "budget", "old": 2000, "new": 2500}],
    }]

    applied = client.post(f"{URL}/{started['id']}/apply", headers=headers)

    assert applied.status_code == 200
    assert applied.get_json() == {"journeyId": journey_id}
    assert db.session.get(Journey, journey_id).costs.budget == 2500
    assert _plan(client, headers, started["id"])["status"] == "applied"
    assert client.post(f"{URL}/{started['id']}/apply", headers=headers).status_code == 409
    assert client.post(f"{URL}/{started['id']}/messages", json={"message": "x"}, headers=headers).status_code == 409


def test_edit_and_new_plans_cannot_be_mixed_up(client, auth_header, user_id, fake_turn):
    headers = auth_header(user_id)
    journey_id = _existing_journey(user_id)
    edit_id = _start_edit(client, headers, journey_id, fake_turn).get_json()["plan"]["id"]
    fake_turn.draft = copy.deepcopy(DRAFT)
    new_id = _start(client, headers).get_json()["plan"]["id"]

    assert client.post(f"{URL}/{edit_id}/import", headers=headers).status_code == 409
    assert client.post(f"{URL}/{new_id}/apply", headers=headers).status_code == 409
    assert _plan(client, headers, new_id)["kind"] == "new"
    assert _plan(client, headers, new_id)["changes"] == []


def test_changes_made_in_the_app_meanwhile_are_not_overwritten(client, auth_header, user_id, fake_turn):
    headers = auth_header(user_id)
    journey_id = _existing_journey(user_id)
    plan_id = _start_edit(client, headers, journey_id, fake_turn, budget=2500).get_json()["plan"]["id"]
    db.session.get(Journey, journey_id).description = "Changed in the app"
    db.session.commit()

    response = client.post(f"{URL}/{plan_id}/apply", headers=headers)

    assert response.status_code == 409
    assert "changed in the app" in response.get_json()["error"]
    assert db.session.get(Journey, journey_id).costs.budget == 2000

    # The next message continues from the current version and tells the planner
    fake_turn.draft = None
    client.post(f"{URL}/{plan_id}/messages", json={"message": "Again"}, headers=headers)
    assert service.JOURNEY_CHANGED_NOTE in fake_turn[-1]["message"]
    assert fake_turn[-1]["edit"].base["description"] == "Changed in the app"
    plan = _plan(client, headers, plan_id)
    assert plan["draft"] is None
    assert plan["chat"][-2]["text"] == "Again"


def test_only_own_journeys_that_are_not_over_can_be_edited(client, auth_header, user_id, fake_turn):
    headers = auth_header(user_id)
    journey_id = _existing_journey(user_id)

    assert _start(client, headers, "x", journeyId=99999).status_code == 404
    assert _start(client, headers, "x", journeyId="1").status_code == 400

    journey = db.session.get(Journey, journey_id)
    journey.scheduled_start_time = datetime(2020, 1, 1)
    journey.scheduled_end_time = datetime(2020, 1, 7)
    db.session.commit()
    response = _start(client, headers, "x", journeyId=journey_id)

    assert response.status_code == 409
    assert _count(TripPlan) == 0


def test_a_journey_under_way_can_be_edited(client, auth_header, user_id, fake_turn):
    headers = auth_header(user_id)
    journey_id = _existing_journey(user_id)
    journey = db.session.get(Journey, journey_id)
    journey.scheduled_start_time = datetime.combine(date.today() - timedelta(days=1), datetime.min.time())
    journey.scheduled_end_time = journey.scheduled_start_time + timedelta(days=6)
    db.session.commit()

    assert _start(client, headers, "x", journeyId=journey_id).status_code == 202


def test_an_edit_of_a_deleted_journey_cannot_be_applied(client, auth_header, user_id, fake_turn):
    headers = auth_header(user_id)
    journey_id = _existing_journey(user_id)
    plan_id = _start_edit(client, headers, journey_id, fake_turn, budget=2500).get_json()["plan"]["id"]
    db.session.delete(db.session.get(Journey, journey_id))
    db.session.commit()

    response = client.post(f"{URL}/{plan_id}/apply", headers=headers)

    assert response.status_code == 409
    assert _count(TripPlan) == 1
