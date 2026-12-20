"""
Tests for the AI review of a journey's route and schedule.

Claude is replaced by a fake client that returns prepared responses, so the
tests check what is sent (model, schema, prompt) and how the answer is
turned into findings, without calling the API.
"""

import json
from datetime import date
from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from app.models import AiUsage, Journey, Stage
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


@pytest.fixture
def fake_service(monkeypatch):
    """Replaces the Claude call in the route and records the overviews it got."""
    calls = []

    def fake(overview, today):
        calls.append((overview, today))
        return AnalysisResult(
            summary="Fine.",
            findings=[_finding(stages=("Berlin",))],
            cost_usd=0.05,
            model="claude-sonnet-5-5",
        )

    monkeypatch.setattr(service, "analyze_journey", fake)
    return calls


def _analyze(client, auth_header, data, journey_id=None):
    return client.post(
        f"{ROUTE}/{journey_id or data['journey_id']}",
        headers=auth_header(data["user_id"]),
    )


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
    def failing(*_args):
        raise error

    monkeypatch.setattr(service, "analyze_journey", failing)

    response = _analyze(client, auth_header, route_graph_data)

    assert response.status_code == status
    assert "error" in response.get_json()
    if status == 502:
        assert response.get_json()["costUsd"] == error.cost_usd
    assert len(db.session.execute(db.select(AiUsage)).scalars().all()) == saved
