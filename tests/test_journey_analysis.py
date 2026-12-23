"""
Tests for the AI review of a journey's route and schedule.

Claude is replaced by a fake client that returns prepared responses, so the
tests check what is sent (model, schema, prompt) and how the answer is
turned into findings, without calling the API.
"""

import json
from datetime import date, datetime
from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from app.models import AiUsage, Journey, JourneyAnalysis, Stage
from app.services import journey_analysis_service as service
from app.services.journey_analysis_service import (
    AnalysisFailed,
    AnalysisResult,
    AnalysisUnavailable,
    analyze_journey,
    build_prompt,
    clean_findings,
    journey_overview,
)
from db import db

ROUTE = "/journey/analyze-journey"
TODAY = date(2026, 12, 20)

OVERVIEW = {
    "name": "Japan",
    "stages": [{"title": "Tokyo"}, {"title": "Kyoto"}, {"title": "Osaka"}],
}


def _usage(input_tokens=5_000, output_tokens=3_000):
    return SimpleNamespace(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_creation_input_tokens=0,
        cache_read_input_tokens=0,
    )


def _response(answer, stop_reason="end_turn", model="claude-sonnet-5-5"):
    text = answer if isinstance(answer, str) else json.dumps(answer)
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=[
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="text", text=text),
        ],
        usage=_usage(),
        model=model,
    )


def _finding(title="Kyoto is too short", stages=("Kyoto",), severity="problem"):
    return {"severity": severity, "title": title, "details": "Add a day.", "stages": list(stages)}


class FakeClient:
    """Stands in for ``anthropic.Anthropic``: returns one prepared response."""

    def __init__(self, result):
        self._result = result
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


@pytest.fixture(autouse=True)
def default_model(monkeypatch):
    """Every test starts with the default model, whatever the shell sets."""
    monkeypatch.delenv(service.MODEL_ENV_VAR, raising=False)


# ---------------------------------------------------------------------------
# analyze_journey
# ---------------------------------------------------------------------------


def test_returns_summary_findings_and_cost():
    client = FakeClient(_response({"summary": "Mostly fine.", "findings": [_finding()]}))

    result = analyze_journey(OVERVIEW, TODAY, client=client)

    assert result.summary == "Mostly fine."
    assert result.findings == [_finding()]
    assert result.model == "claude-sonnet-5-5"
    # 5,000 input tokens at $2/M plus 3,000 output tokens at $10/M
    assert result.cost_usd == pytest.approx(0.04)


def test_sends_sonnet_with_schema_effort_and_fallback():
    client = FakeClient(_response({"summary": "Fine.", "findings": []}))

    analyze_journey(OVERVIEW, TODAY, client=client)

    [call] = client.calls
    assert call["model"] == "claude-sonnet-5-5"
    assert call["output_config"]["effort"] == "medium"
    assert call["output_config"]["format"] == {"type": "json_schema", "schema": service.ANALYSIS_SCHEMA}
    assert call["betas"] == ["server-side-fallback-2026-07-01"]
    assert call["fallbacks"] == "default"
    assert "route and schedule" in call["system"]
    assert "Today is 2026-12-20" in call["messages"][0]["content"]


def test_model_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv(service.MODEL_ENV_VAR, "claude-haiku-5-5")
    client = FakeClient(_response({"summary": "Fine.", "findings": []}, model="claude-haiku-5-5"))

    result = analyze_journey(OVERVIEW, TODAY, client=client)

    [call] = client.calls
    assert call["model"] == "claude-haiku-5-5"
    # Claude Haiku 5.5 has no server-side fallback
    assert "fallbacks" not in call
    assert result.model == "claude-haiku-5-5"


def test_unknown_model_is_unavailable(monkeypatch):
    monkeypatch.setenv(service.MODEL_ENV_VAR, "claude-unknown")

    with pytest.raises(AnalysisUnavailable):
        analyze_journey(OVERVIEW, TODAY, client=FakeClient(None))


def test_missing_api_key_is_unavailable(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    with pytest.raises(AnalysisUnavailable):
        analyze_journey(OVERVIEW, TODAY)


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (_response("", stop_reason="refusal"), "declined"),
        (_response("{", stop_reason="max_tokens"), "cut off"),
        (_response("not json"), "readable"),
        (_response("[1, 2]"), "readable"),
        (_response({"summary": "", "findings": []}), "usable"),
    ],
)
def test_unusable_answers_fail_with_their_cost(response, message):
    with pytest.raises(AnalysisFailed, match=message) as error:
        analyze_journey(OVERVIEW, TODAY, client=FakeClient(response))

    # The attempt reached Claude, so it was paid for
    assert error.value.cost_usd == pytest.approx(0.04)


@pytest.mark.parametrize(
    "error",
    [
        anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com")),
        anthropic.RateLimitError(
            "rate limited",
            response=httpx2.Response(429, request=httpx2.Request("POST", "https://api.anthropic.com")),
            body=None,
        ),
    ],
)
def test_api_errors_fail_without_cost(error):
    with pytest.raises(AnalysisFailed) as raised:
        analyze_journey(OVERVIEW, TODAY, client=FakeClient(error))

    assert raised.value.cost_usd == 0


# ---------------------------------------------------------------------------
# clean_findings
# ---------------------------------------------------------------------------


def test_clean_findings_drops_unknown_stage_names_and_duplicates():
    [finding] = clean_findings([_finding(stages=("Kyoto", "Nara", "Kyoto"))], ["Tokyo", "Kyoto"])

    assert finding["stages"] == ["Kyoto"]


def test_clean_findings_skips_malformed_entries_and_fixes_severity():
    findings = clean_findings(
        [
            "not a finding",
            {"severity": "problem", "title": "", "details": "No title", "stages": []},
            {"severity": "urgent", "title": "Odd severity", "details": "Kept.", "stages": None},
        ],
        ["Tokyo"],
    )

    assert findings == [{"severity": "suggestion", "title": "Odd severity", "details": "Kept.", "stages": []}]


def test_clean_findings_cuts_long_texts_and_limits_the_count():
    long_finding = {"severity": "problem", "title": "T" * 300, "details": "D " * 500, "stages": []}

    findings = clean_findings([long_finding] * 20, [])

    assert len(findings) == service.MAX_FINDINGS
    assert len(findings[0]["title"]) <= service.TITLE_MAX_LENGTH
    assert len(findings[0]["details"]) <= service.DETAILS_MAX_LENGTH
    assert findings[0]["title"].endswith("…")


# ---------------------------------------------------------------------------
# journey_overview and prompt
# ---------------------------------------------------------------------------


def test_overview_has_the_stages_in_order_with_their_travel(route_graph_data):
    journey = db.session.get(Journey, route_graph_data["journey_id"])
    db.session.add(Stage(
        title="Paris",
        scheduled_start_time=journey.stages[0].scheduled_end_time,
        scheduled_end_time=journey.stages[0].scheduled_end_time,
        duration_days=1,
        position=2,
        country="France",
        journey_id=journey.id,
    ))
    db.session.commit()
    db.session.refresh(journey)

    overview = journey_overview(journey)

    assert overview["name"] == "Routes Journey"
    assert overview["countries"] == ["Germany", "France"]
    assert [stage["title"] for stage in overview["stages"]] == ["Berlin", "Paris"]
    berlin = overview["stages"][0]
    assert berlin["country"] == "Germany"
    assert berlin["days"] == 3
    [train] = berlin["arrives_by"]
    assert (train["type"], train["from"], train["to"]) == ("Train", "A", "B")
    # Times as "YYYY-MM-DD HH:MM", two hours apart in the fixture
    assert len(train["departure"]) == 16
    assert int(train["arrival"][11:13]) - int(train["departure"][11:13]) == 2
    assert berlin["activities"] == [{"name": "Museum", "place": "Berlin"}]
    # Costs are not part of a route and schedule review
    assert "budget" not in json.dumps(overview)


def test_prompt_contains_today_and_the_journey_as_json():
    prompt = build_prompt({"name": "Japan – Herbst"}, TODAY)

    assert prompt.startswith("Today is 2026-12-20.")
    # Non-ASCII names stay readable for Claude
    assert "Japan – Herbst" in prompt


# ---------------------------------------------------------------------------
# Route: POST /journey/analyze-journey/<journeyId>
# ---------------------------------------------------------------------------


class _Calls(list):
    """The recorded calls; ``models`` holds the model of each call."""


@pytest.fixture
def fake_service(monkeypatch):
    """Replaces the Claude call in the route and records the overviews it got."""
    calls = _Calls()
    models = []

    def fake(overview, today, model=None):
        calls.append((overview, today))
        models.append(model)
        return AnalysisResult(
            summary="Fine.",
            findings=[_finding(stages=("Berlin",))],
            cost_usd=0.05,
            model="claude-sonnet-5-5",
        )

    monkeypatch.setattr(service, "analyze_journey", fake)
    # The model the route chose, per call (None: the configured default)
    calls.models = models
    return calls


def _analyze(client, auth_header, data, journey_id=None):
    return client.post(
        f"{ROUTE}/{journey_id or data['journey_id']}",
        headers=auth_header(data["user_id"]),
    )


@pytest.mark.parametrize(
    ("chosen", "model"),
    [("claude-fable-5-2", "claude-fable-5-2"), ("claude-haiku-5-5", "claude-haiku-5-5"), (None, "claude-sonnet-5-5")],
)
def test_route_uses_the_chosen_model(
    client, auth_header, route_graph_data, fake_service, monkeypatch, chosen, model
):
    """Without a model (older app versions) the configured one is used."""
    monkeypatch.delenv(service.MODEL_ENV_VAR, raising=False)
    body = {"model": chosen} if chosen else {}

    response = client.post(
        f"{ROUTE}/{route_graph_data['journey_id']}",
        json=body,
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 200
    assert fake_service.models == [model]


@pytest.mark.parametrize("chosen", ["gpt-5", "claude-sonnet-4-6", 42])
def test_route_rejects_a_model_that_is_not_offered(client, auth_header, route_graph_data, fake_service, chosen):
    response = client.post(
        f"{ROUTE}/{route_graph_data['journey_id']}",
        json={"model": chosen},
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 400
    assert fake_service == []


def test_route_returns_the_analysis_and_saves_its_cost(client, auth_header, route_graph_data, fake_service):
    response = _analyze(client, auth_header, route_graph_data)

    assert response.status_code == 200
    data = response.get_json()
    assert data["summary"] == "Fine."
    assert data["findings"][0]["stages"] == ["Berlin"]
    assert data["costUsd"] == 0.05
    assert data["model"] == "claude-sonnet-5-5"
    [(overview, _today)] = fake_service
    assert overview["stages"][0]["title"] == "Berlin"

    [usage] = db.session.execute(db.select(AiUsage)).scalars().all()
    assert (usage.feature, usage.model, usage.cost_usd) == ("journey_analysis", "claude-sonnet-5-5", 0.05)


def test_route_rejects_a_foreign_journey(client, auth_header, route_graph_data, fake_service):
    response = client.post(
        f"{ROUTE}/{route_graph_data['journey_id']}",
        headers=auth_header(route_graph_data["user_id"] + 1),
    )

    assert response.status_code == 404
    assert fake_service == []


def test_route_needs_stages(client, auth_header, route_graph_data, fake_service):
    journey = db.session.get(Journey, route_graph_data["journey_id"])
    for stage in list(journey.stages):
        db.session.delete(stage)
    db.session.commit()

    response = _analyze(client, auth_header, route_graph_data)

    assert response.status_code == 400
    # Nothing was sent to Claude, so nothing was paid
    assert fake_service == []


def test_route_requires_login(client, route_graph_data, fake_service):
    response = client.post(f"{ROUTE}/{route_graph_data['journey_id']}")

    assert response.status_code == 401


@pytest.mark.parametrize(
    ("error", "status", "saved"),
    [
        (AnalysisUnavailable("not configured"), 503, 0),
        (AnalysisFailed("declined", 0.03), 502, 1),
        (AnalysisFailed("unreachable", 0.0), 502, 0),
    ],
)
def test_route_maps_service_errors(
    client, auth_header, route_graph_data, monkeypatch, error, status, saved
):
    def failing(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(service, "analyze_journey", failing)

    response = _analyze(client, auth_header, route_graph_data)

    assert response.status_code == status
    assert "error" in response.get_json()
    if status == 502:
        assert response.get_json()["costUsd"] == error.cost_usd
    assert len(db.session.execute(db.select(AiUsage)).scalars().all()) == saved


# ---------------------------------------------------------------------------
# Saved reports: GET /journey/get-analyses/<journeyId>
# ---------------------------------------------------------------------------


def _saved(client, auth_header, data):
    return client.get(
        f"/journey/get-analyses/{data['journey_id']}", headers=auth_header(data["user_id"])
    )


def _all_reports():
    return db.session.execute(db.select(JourneyAnalysis)).scalars().all()


def _add_report(journey_id, day, summary="Fine."):
    report = JourneyAnalysis(
        journey_id=journey_id, summary=summary, findings=[], model="claude-sonnet-5-5",
        cost_usd=0.05, created_at=datetime(2026, 12, day, 10, 15),
    )
    db.session.add(report)
    db.session.commit()
    return report


def test_analysis_is_saved_and_can_be_read_again(client, auth_header, route_graph_data, fake_service):
    created = _analyze(client, auth_header, route_graph_data).get_json()

    response = _saved(client, auth_header, route_graph_data)

    assert response.status_code == 200
    # Exactly what the app got the first time, without asking Claude again
    assert response.get_json() == {"analyses": [created]}
    assert len(fake_service) == 1
    stage = db.session.execute(db.select(Stage).filter_by(title="Berlin")).scalar_one()
    assert created["findings"][0]["stageIds"] == [stage.id]
    assert created["createdAt"].endswith("Z")


def test_saved_reports_are_newest_first_and_limited(client, auth_header, route_graph_data):
    for day in range(1, 13):
        _add_report(route_graph_data["journey_id"], day, summary=f"Day {day}")

    analyses = _saved(client, auth_header, route_graph_data).get_json()["analyses"]

    assert [item["summary"] for item in analyses] == [f"Day {day}" for day in range(12, 2, -1)]
    assert analyses[0]["createdAt"] == "2026-12-12T10:15:00Z"


def test_journey_without_reports_returns_an_empty_list(client, auth_header, route_graph_data):
    assert _saved(client, auth_header, route_graph_data).get_json() == {"analyses": []}


def test_saved_reports_need_login_and_the_own_journey(client, auth_header, route_graph_data):
    url = f"/journey/get-analyses/{route_graph_data['journey_id']}"

    assert client.get(url).status_code == 401
    assert client.get(url, headers=auth_header(route_graph_data["user_id"] + 1)).status_code == 404


def test_failed_analysis_saves_no_report(client, auth_header, route_graph_data, monkeypatch):
    def failing(*_args, **_kwargs):
        raise AnalysisFailed("declined", 0.03)

    monkeypatch.setattr(service, "analyze_journey", failing)

    assert _analyze(client, auth_header, route_graph_data).status_code == 502
    assert _all_reports() == []


def test_paid_report_is_returned_even_if_saving_fails(
    client, auth_header, route_graph_data, fake_service, monkeypatch
):
    def failing(*_args, **_kwargs):
        raise RuntimeError("database down")

    monkeypatch.setattr(service, "save_analysis", failing)

    response = _analyze(client, auth_header, route_graph_data)

    assert response.status_code == 200
    assert response.get_json()["summary"] == "Fine."
    assert "id" not in response.get_json()
    # The cost was committed before, so it still counts
    assert len(db.session.execute(db.select(AiUsage)).scalars().all()) == 1


def test_deleting_a_journey_deletes_its_reports(client, auth_header, route_graph_data):
    _add_report(route_graph_data["journey_id"], 1)

    response = client.delete(
        f"/journey/delete-journey/{route_graph_data['journey_id']}",
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 200
    assert _all_reports() == []


def test_stage_ids_follow_the_titles_and_the_first_duplicate_wins():
    journey = Journey(stages=[Stage(id=1, title="Tokyo"), Stage(id=2, title="Kyoto"), Stage(id=3, title="Tokyo")])

    ids = service.stage_ids_by_title(journey)
    [finding] = service.add_stage_ids([_finding(stages=("Kyoto", "Tokyo"))], ids)

    assert finding["stageIds"] == [2, 1]
