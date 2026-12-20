"""
Tests for the AI place suggestions.

Claude is never called: a fake client returns prepared responses, so the
tests are free, fast and deterministic. They check how the service builds
the request, follows paused turns, reads the submitted tool input, cleans
the suggestions and reports failures, and how the route maps all that to
HTTP responses.
"""

from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from app.models import User
from app.services import place_suggestion_service as service
from app.services.place_suggestion_service import (
    SUBMIT_TOOL_NAME,
    SuggestionResult,
    SuggestionsFailed,
    SuggestionsUnavailable,
    build_prompt,
    clean_suggestions,
    response_cost,
    suggest_places,
)
from db import db

ROUTE = "/place-to-visit/suggest-places"


def _place(name="Neuschwanstein Castle", latitude=47.5576, longitude=10.7498, **overrides):
    return {
        "name": name,
        "description": "Fairy-tale castle above the Alps.",
        "latitude": latitude,
        "longitude": longitude,
        "link": "https://www.neuschwanstein.de",
        **overrides,
    }


def _usage(input_tokens=10_000, output_tokens=2_000, searches=1, cache_write=0, cache_read=0):
    return SimpleNamespace(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_creation_input_tokens=cache_write,
        cache_read_input_tokens=cache_read,
        server_tool_use=SimpleNamespace(web_search_requests=searches, web_fetch_requests=0),
    )


def _response(
    stop_reason="tool_use",
    places=None,
    content=None,
    container_id=None,
    usage=None,
    model="claude-haiku-5-5",
):
    """A response like the SDK returns it, reduced to the fields the service reads."""
    if content is None:
        content = [
            SimpleNamespace(type="text", text="Here are my picks."),
            SimpleNamespace(
                type="tool_use",
                name=SUBMIT_TOOL_NAME,
                input={"places": places if places is not None else [_place()]},
            ),
        ]
    container = SimpleNamespace(id=container_id) if container_id else None
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=content,
        container=container,
        usage=usage or _usage(),
        model=model,
    )


class FakeClient:
    """Stands in for ``anthropic.Anthropic``: returns the given responses in order."""

    def __init__(self, *responses):
        self._responses = list(responses)
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        # Copy the message list: the service appends to it after the call.
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})
        result = self._responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture(autouse=True)
def default_model(monkeypatch):
    """Every test starts with the default model, whatever the shell sets."""
    monkeypatch.delenv(service.MODEL_ENV_VAR, raising=False)


# ---------------------------------------------------------------------------
# Service: request and response handling
# ---------------------------------------------------------------------------


def test_returns_the_submitted_places():
    client = FakeClient(_response())

    result = suggest_places("Germany", [], client=client)

    assert result.suggestions == [_place()]
    assert result.model == "claude-haiku-5-5"


def test_request_uses_web_search_and_a_strict_submit_tool():
    """The settings that make the feature work: model, tools and fallbacks."""
    client = FakeClient(_response())

    suggest_places("Germany", [], client=client)

    call = client.calls[0]
    assert call["model"] == "claude-haiku-5-5"
    tools = {tool["name"]: tool for tool in call["tools"]}
    assert tools["web_search"]["type"] == "web_search_20260318"
    assert tools[SUBMIT_TOOL_NAME]["strict"] is True
    # Forced tool use is rejected by this model, so the prompt asks for the call.
    assert call["tool_choice"] == {"type": "auto"}
    # Claude Haiku 5.5 has no server-side fallback
    assert "fallbacks" not in call
    assert "betas" not in call


def test_model_can_be_changed_by_environment_variable(monkeypatch):
    """Models with a server-side fallback get it switched on."""
    monkeypatch.setenv(service.MODEL_ENV_VAR, "claude-opus-5-5")
    client = FakeClient(_response(model="claude-opus-5-5"))

    result = suggest_places("Germany", [], client=client)

    call = client.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert call["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in call["betas"]
    assert result.model == "claude-opus-5-5"


def test_unknown_model_is_refused_before_calling_claude(monkeypatch):
    """Without a price the cost cannot be shown, so the model is not used."""
    monkeypatch.setenv(service.MODEL_ENV_VAR, "claude-unknown")
    client = FakeClient()

    with pytest.raises(SuggestionsUnavailable):
        suggest_places("Germany", [], client=client)

    assert client.calls == []


def test_paused_turn_is_resumed_in_the_same_container():
    """A pause_turn response is sent back unchanged, together with its container."""
    paused_content = [SimpleNamespace(type="server_tool_use", name="web_search", input={})]
    client = FakeClient(
        _response(stop_reason="pause_turn", content=paused_content, container_id="cont_1"),
        _response(),
    )

    result = suggest_places("Germany", [], client=client)

    assert result.suggestions == [_place()]
    assert "container" not in client.calls[0]
    second = client.calls[1]
    assert second["container"] == "cont_1"
    assert second["messages"][-1] == {"role": "assistant", "content": paused_content}
    # No extra user message: the server continues the turn by itself.
    assert [message["role"] for message in second["messages"]] == ["user", "assistant"]


def test_gives_up_when_the_turn_stays_paused():
    paused = _response(stop_reason="pause_turn", content=[])
    client = FakeClient(*[paused] * (service.MAX_RESUMES + 1))

    with pytest.raises(SuggestionsFailed):
        suggest_places("Germany", [], client=client)

    assert len(client.calls) == service.MAX_RESUMES + 1


@pytest.mark.parametrize(
    "response",
    [
        _response(stop_reason="refusal", content=[]),
        _response(stop_reason="max_tokens"),
        _response(stop_reason="end_turn", content=[SimpleNamespace(type="text", text="Sorry")]),
        _response(places=[]),
    ],
    ids=["refusal", "cut-off", "no-tool-call", "no-places"],
)
def test_unusable_answers_raise_suggestions_failed(response):
    with pytest.raises(SuggestionsFailed):
        suggest_places("Germany", [], client=FakeClient(response))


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
    ids=["connection", "status"],
)
def test_api_errors_raise_suggestions_failed(error):
    with pytest.raises(SuggestionsFailed):
        suggest_places("Germany", [], client=FakeClient(error))


def test_without_api_key_the_feature_is_unavailable(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    with pytest.raises(SuggestionsUnavailable):
        suggest_places("Germany", [])


# ---------------------------------------------------------------------------
# Service: cost
# ---------------------------------------------------------------------------


def test_cost_adds_tokens_and_searches():
    """Haiku: 10k input at $0.10 and 2k output at $0.50 per million, 3 searches at 1 cent."""
    response = _response(usage=_usage(input_tokens=10_000, output_tokens=2_000, searches=3))

    assert response_cost(response, "claude-haiku-5-5") == pytest.approx(0.001 + 0.001 + 0.03)


def test_cost_includes_cache_writes_and_reads():
    """Cache writes cost 1.25 x input, cache reads the model's cache price."""
    response = _response(
        usage=_usage(input_tokens=0, output_tokens=0, searches=0, cache_write=1_000_000, cache_read=1_000_000),
        model="claude-sonnet-5-5",
    )

    assert response_cost(response, "claude-sonnet-5-5") == pytest.approx(2.00 * 1.25 + 0.10)


def test_long_haiku_prompts_use_the_higher_price():
    response = _response(usage=_usage(input_tokens=200_000, output_tokens=0, searches=0))

    assert response_cost(response, "claude-haiku-5-5") == pytest.approx(200_000 * 0.50 / 1_000_000)


def test_cost_uses_the_model_that_answered():
    """After a fallback, response.model names the model that was billed."""
    response = _response(
        usage=_usage(input_tokens=1_000_000, output_tokens=0, searches=0),
        model="claude-opus-5-5",
    )

    assert response_cost(response, "claude-sonnet-5-5") == pytest.approx(4.00)


def test_cost_sums_all_responses_of_a_paused_turn():
    paused = _response(stop_reason="pause_turn", content=[], usage=_usage(searches=2))
    client = FakeClient(paused, _response(usage=_usage(searches=1)))

    result = suggest_places("Germany", [], client=client)

    one_response = response_cost(_response(usage=_usage(searches=0)), "claude-haiku-5-5")
    assert result.cost_usd == pytest.approx(2 * one_response + 3 * 0.01)


def test_failed_request_reports_what_it_cost():
    client = FakeClient(_response(places=[], usage=_usage(searches=4)))

    with pytest.raises(SuggestionsFailed) as failure:
        suggest_places("Germany", [], client=client)

    assert failure.value.cost_usd > 0.04


# ---------------------------------------------------------------------------
# Service: prompt and cleaning
# ---------------------------------------------------------------------------


def test_prompt_lists_existing_places_and_wishes():
    prompt = build_prompt("Japan", ["Kyoto", "Nara"], "temples and food")

    assert "Japan" in prompt
    assert "- Kyoto" in prompt
    assert "- Nara" in prompt
    assert "temples and food" in prompt


def test_prompt_without_extras_only_names_the_country():
    prompt = build_prompt("Japan", [], None)

    assert "already have" not in prompt
    assert "wishes" not in prompt


def test_long_wishes_are_cut():
    client = FakeClient(_response())

    suggest_places("Germany", [], wishes="x" * 1000, client=client)

    prompt = client.calls[0]["messages"][0]["content"]
    assert "x" * service.WISHES_MAX_LENGTH in prompt
    assert "x" * (service.WISHES_MAX_LENGTH + 1) not in prompt


def test_cleaning_skips_known_duplicate_and_invalid_places():
    raw = [
        _place("Brandenburg Gate"),  # the user already has it
        _place("Zugspitze"),
        _place("zugspitze"),  # duplicate in another case
        _place("Ab"),  # name too short
        _place("N" * 51),  # name too long
        _place("Nowhere", latitude=0, longitude=0),
        _place("Off the map", latitude=95),
        _place("No coordinates", latitude=None),
    ]

    cleaned = clean_suggestions(raw, ["brandenburg gate"])

    assert [place["name"] for place in cleaned] == ["Zugspitze"]


def test_cleaning_fits_text_into_the_form_limits():
    raw = [
        _place(
            "  Lake   Constance ",
            description="word " * 40,
            link="https://example.com/" + "a" * 200,
        ),
        _place("Black Forest", link="javascript:alert(1)"),
    ]

    lake, forest = clean_suggestions(raw, [])

    assert lake["name"] == "Lake Constance"
    assert len(lake["description"]) <= service.DESCRIPTION_MAX_LENGTH
    assert lake["description"].endswith("…")
    assert lake["link"] == ""
    assert forest["link"] == ""


# ---------------------------------------------------------------------------
# Route: POST /place-to-visit/suggest-places/<countryId>
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_service(monkeypatch):
    """Replaces the service call in the route and records its arguments."""
    calls = []

    def fake(country_name, existing_place_names, wishes):
        calls.append((country_name, existing_place_names, wishes))
        return SuggestionResult(suggestions=[_place()], cost_usd=0.042, model="claude-haiku-5-5")

    monkeypatch.setattr(service, "suggest_places", fake)
    return calls


def test_route_returns_suggestions_for_the_users_country(
    client, auth_header, route_graph_data, fake_service
):
    response = client.post(
        f"{ROUTE}/{route_graph_data['custom_country_id']}",
        json={"wishes": "castles"},
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 200
    assert response.get_json() == {
        "suggestions": [_place()],
        "costUsd": 0.042,
        "model": "claude-haiku-5-5",
    }
    assert fake_service == [("Germany", ["Brandenburg Gate"], "castles")]


def test_route_works_without_a_body(client, auth_header, route_graph_data, fake_service):
    response = client.post(
        f"{ROUTE}/{route_graph_data['custom_country_id']}",
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 200
    assert fake_service[0][2] is None


def test_route_rejects_a_foreign_country(client, auth_header, route_graph_data, fake_service):
    """Another user's country is reported as not found, and Claude is not asked."""
    other = User(username="other_user", email="other@example.com", password="StrongPwd1!")
    db.session.add(other)
    db.session.commit()

    response = client.post(
        f"{ROUTE}/{route_graph_data['custom_country_id']}",
        headers=auth_header(other.id),
    )

    assert response.status_code == 404
    assert fake_service == []


def test_route_requires_login(client, route_graph_data, fake_service):
    response = client.post(f"{ROUTE}/{route_graph_data['custom_country_id']}")

    assert response.status_code == 401
    assert fake_service == []


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (SuggestionsUnavailable("not configured"), 503),
        (SuggestionsFailed("no answer", cost_usd=0.03), 502),
        (RuntimeError("bug"), 500),
    ],
)
def test_route_maps_service_errors(
    client, auth_header, route_graph_data, monkeypatch, error, status
):
    def failing(*_args):
        raise error

    monkeypatch.setattr(service, "suggest_places", failing)

    response = client.post(
        f"{ROUTE}/{route_graph_data['custom_country_id']}",
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == status
    assert "error" in response.get_json()
    if status == 502:
        # What the failed attempt cost is shown too
        assert response.get_json()["costUsd"] == 0.03
