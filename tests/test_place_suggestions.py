"""
Tests for the AI place suggestions.

Neither Claude nor OpenStreetMap is called: a fake client returns prepared
responses and a fake search returns prepared places, so the tests are free,
fast and deterministic. They check how the service runs the tool loop,
takes the facts from OpenStreetMap, filters the picks, adds up the cost and
reports failures, and how the route maps all that to HTTP responses.
"""

from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from app.models import User
from app.services import osm_search
from app.services import place_suggestion_service as service
from app.services.osm_search import OsmPlace, OsmSearchError
from app.services.place_suggestion_service import (
    FIND_TOOL_NAME,
    SUBMIT_TOOL_NAME,
    SuggestionResult,
    SuggestionsFailed,
    SuggestionsUnavailable,
    build_prompt,
    build_suggestions,
    response_cost,
    suggest_places,
)
from db import db

ROUTE = "/place-to-visit/suggest-places"

INARI = OsmPlace(
    osm_id="way/1",
    name="Fushimi Inari Taisha",
    latitude=34.9671,
    longitude=135.7727,
    category="amenity/place_of_worship",
    address="Fushimi Inari Taisha, Kyoto, Japan",
    link="https://inari.jp",
)
KINKAKUJI = OsmPlace(
    osm_id="way/2",
    name="Kinkaku-ji",
    latitude=35.0394,
    longitude=135.7292,
    category="tourism/attraction",
    address="Kinkaku-ji, Kyoto, Japan",
    link="https://en.wikipedia.org/wiki/Kinkaku-ji",
)


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


def _usage(input_tokens=10_000, output_tokens=2_000, cache_write=0, cache_read=0):
    return SimpleNamespace(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_creation_input_tokens=cache_write,
        cache_read_input_tokens=cache_read,
    )


def _find(block_id, query):
    return SimpleNamespace(type="tool_use", id=block_id, name=FIND_TOOL_NAME, input={"query": query})


def _submit(*picks):
    places = [{"id": osm_id, "description": f"About {osm_id}"} for osm_id in picks]
    return SimpleNamespace(type="tool_use", id="submit", name=SUBMIT_TOOL_NAME, input={"places": places})


def _response(*blocks, stop_reason="tool_use", usage=None, model="claude-haiku-5-5"):
    """A response like the SDK returns it, reduced to the fields the service reads."""
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=list(blocks),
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


class FakeSearch:
    """Stands in for ``osm_search.search``: answers from a fixed table."""

    def __init__(self, results=None, error=None):
        self.results = results or {}
        self.error = error
        self.queries = []

    def __call__(self, query, country_code):
        self.queries.append((query, country_code))
        if self.error:
            raise self.error
        return self.results.get(query, [])


def _two_round_client():
    """Claude searches two places, then submits both."""
    return FakeClient(
        _response(_find("t1", "Fushimi Inari, Kyoto"), _find("t2", "Kinkaku-ji, Kyoto")),
        _response(_submit("way/1", "way/2")),
    )


def _search_both():
    return FakeSearch({"Fushimi Inari, Kyoto": [INARI], "Kinkaku-ji, Kyoto": [KINKAKUJI]})


@pytest.fixture(autouse=True)
def default_model(monkeypatch):
    """Every test starts with the default model, whatever the shell sets."""
    monkeypatch.delenv(service.MODEL_ENV_VAR, raising=False)


# ---------------------------------------------------------------------------
# Service: the tool loop
# ---------------------------------------------------------------------------


def test_suggestions_take_name_position_and_link_from_openstreetmap():
    result = suggest_places("Japan", [], client=_two_round_client(), search=_search_both())

    assert result.suggestions == [
        {
            "name": "Fushimi Inari Taisha",
            "description": "About way/1",
            "latitude": 34.9671,
            "longitude": 135.7727,
            "link": "https://inari.jp",
        },
        {
            "name": "Kinkaku-ji",
            "description": "About way/2",
            "latitude": 35.0394,
            "longitude": 135.7292,
            "link": "https://en.wikipedia.org/wiki/Kinkaku-ji",
        },
    ]
    assert result.model == "claude-haiku-5-5"


def test_searches_run_in_the_country_and_results_go_back_in_one_message():
    client = _two_round_client()
    search = _search_both()

    suggest_places("Japan", [], client=client, search=search)

    assert search.queries == [("Fushimi Inari, Kyoto", "jp"), ("Kinkaku-ji, Kyoto", "jp")]
    second = client.calls[1]["messages"]
    assert [message["role"] for message in second] == ["user", "assistant", "user"]
    results = second[2]["content"]
    assert [result["tool_use_id"] for result in results] == ["t1", "t2"]
    assert '"id": "way/1"' in results[0]["content"]


def test_request_uses_strict_tools_without_forcing_a_call():
    client = _two_round_client()

    suggest_places("Japan", [], client=client, search=_search_both())

    call = client.calls[0]
    assert call["model"] == "claude-haiku-5-5"
    tools = {tool["name"]: tool for tool in call["tools"]}
    assert set(tools) == {FIND_TOOL_NAME, SUBMIT_TOOL_NAME}
    assert all(tool["strict"] is True for tool in tools.values())
    # Forced tool use is rejected by current models; the prompt asks for the calls.
    assert call["tool_choice"] == {"type": "auto"}
    # Claude Haiku 5.5 has no server-side fallback
    assert "fallbacks" not in call


def test_model_can_be_changed_by_environment_variable(monkeypatch):
    """Models with a server-side fallback get it switched on."""
    monkeypatch.setenv(service.MODEL_ENV_VAR, "claude-opus-5-5")
    client = _two_round_client()

    result = suggest_places("Japan", [], client=client, search=_search_both())

    assert client.calls[0]["model"] == "claude-opus-5-5"
    assert client.calls[0]["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in client.calls[0]["betas"]
    assert result.model == "claude-opus-5-5"


def test_unknown_model_is_refused_before_calling_claude(monkeypatch):
    """Without a price the cost cannot be shown, so the model is not used."""
    monkeypatch.setenv(service.MODEL_ENV_VAR, "claude-unknown")
    client = FakeClient()

    with pytest.raises(SuggestionsUnavailable):
        suggest_places("Japan", [], client=client, search=FakeSearch())

    assert client.calls == []


def test_without_api_key_the_feature_is_unavailable(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    with pytest.raises(SuggestionsUnavailable):
        suggest_places("Japan", [], search=FakeSearch())


def test_invented_ids_are_dropped():
    """Claude can only suggest what a search actually found."""
    client = FakeClient(
        _response(_find("t1", "Fushimi Inari, Kyoto")),
        _response(_submit("way/1", "node/999")),
    )

    result = suggest_places("Japan", [], client=client, search=FakeSearch({"Fushimi Inari, Kyoto": [INARI]}))

    assert [place["name"] for place in result.suggestions] == ["Fushimi Inari Taisha"]


def test_search_errors_and_empty_results_are_reported_to_claude():
    client = FakeClient(
        _response(_find("t1", "Nowhere")),
        _response(_submit()),
    )

    with pytest.raises(SuggestionsFailed):
        suggest_places("Japan", [], client=client, search=FakeSearch())
    assert "No matches" in client.calls[1]["messages"][2]["content"][0]["content"]

    client = FakeClient(_response(_find("t1", "Kyoto Tower")), _response(_submit()))
    with pytest.raises(SuggestionsFailed):
        suggest_places("Japan", [], client=client, search=FakeSearch(error=OsmSearchError("down")))
    result = client.calls[1]["messages"][2]["content"][0]
    assert result["is_error"] is True
    assert result["content"] == "down"


def test_searches_stop_at_the_limit(monkeypatch):
    monkeypatch.setattr(service, "MAX_SEARCHES", 1)
    search = FakeSearch()
    client = FakeClient(
        _response(_find("t1", "A place"), _find("t2", "Another place")),
        _response(_submit()),
    )

    with pytest.raises(SuggestionsFailed):
        suggest_places("Japan", [], client=client, search=search)

    assert len(search.queries) == 1
    second_result = client.calls[1]["messages"][2]["content"][1]
    assert second_result["is_error"] is True
    assert "limit" in second_result["content"]


def test_gives_up_after_too_many_rounds(monkeypatch):
    monkeypatch.setattr(service, "MAX_ROUNDS", 2)
    client = FakeClient(_response(_find("t1", "A")), _response(_find("t2", "B")))

    with pytest.raises(SuggestionsFailed):
        suggest_places("Japan", [], client=client, search=FakeSearch())

    assert len(client.calls) == 2


@pytest.mark.parametrize(
    "response",
    [
        _response(stop_reason="refusal"),
        _response(_find("t1", "A"), stop_reason="max_tokens"),
        _response(SimpleNamespace(type="text", text="Sorry"), stop_reason="end_turn"),
    ],
    ids=["refusal", "cut-off", "no-tool-call"],
)
def test_unusable_answers_raise_suggestions_failed(response):
    with pytest.raises(SuggestionsFailed):
        suggest_places("Japan", [], client=FakeClient(response), search=FakeSearch())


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
        suggest_places("Japan", [], client=FakeClient(error), search=FakeSearch())


# ---------------------------------------------------------------------------
# Service: picking the suggestions
# ---------------------------------------------------------------------------


def _picks(*osm_ids):
    return [{"id": osm_id, "description": "Nice"} for osm_id in osm_ids]


def test_places_the_user_has_are_left_out_by_name_or_position():
    found = {"way/1": INARI, "way/2": KINKAKUJI}
    existing = [
        {"name": "fushimi inari taisha", "latitude": None, "longitude": None},
        # Saved under another name, 50 m away
        {"name": "Golden Pavilion", "latitude": 35.0398, "longitude": 135.7292},
    ]

    assert build_suggestions(_picks("way/1", "way/2"), found, existing) == []


def test_duplicate_picks_are_kept_once():
    suggestions = build_suggestions(_picks("way/1", "way/1"), {"way/1": INARI}, [])

    assert len(suggestions) == 1


def test_names_and_descriptions_fit_the_form_limits():
    long_name = OsmPlace("node/3", "Very " * 20 + "Long Shrine", 35.0, 135.0, "x/y", "", "https://osm.org")
    picks = [{"id": "node/3", "description": "word " * 40}]

    (suggestion,) = build_suggestions(picks, {"node/3": long_name}, [])

    assert len(suggestion["name"]) <= service.NAME_MAX_LENGTH
    assert len(suggestion["description"]) <= service.DESCRIPTION_MAX_LENGTH
    assert suggestion["description"].endswith("…")


def test_prompt_lists_existing_places_and_wishes():
    prompt = build_prompt("Japan", ["Kyoto", "Nara"], "temples and food")

    assert "Japan" in prompt
    assert "- Kyoto" in prompt
    assert "temples and food" in prompt


def test_long_wishes_are_cut():
    client = _two_round_client()

    suggest_places("Japan", [], wishes="x" * 1000, client=client, search=_search_both())

    prompt = client.calls[0]["messages"][0]["content"]
    assert "x" * service.WISHES_MAX_LENGTH in prompt
    assert "x" * (service.WISHES_MAX_LENGTH + 1) not in prompt


# ---------------------------------------------------------------------------
# Service: cost
# ---------------------------------------------------------------------------


def test_cost_adds_the_token_counts():
    """Haiku: 10k input at $0.10 and 2k output at $0.50 per million."""
    response = _response(usage=_usage(input_tokens=10_000, output_tokens=2_000))

    assert response_cost(response, "claude-haiku-5-5") == pytest.approx(0.002)


def test_cost_includes_cache_writes_and_reads():
    """Cache writes cost 1.25 x input, cache reads the model's cache price."""
    response = _response(
        usage=_usage(input_tokens=0, output_tokens=0, cache_write=1_000_000, cache_read=1_000_000),
        model="claude-sonnet-5-5",
    )

    assert response_cost(response, "claude-sonnet-5-5") == pytest.approx(2.00 * 1.25 + 0.10)


def test_long_haiku_prompts_use_the_higher_price():
    response = _response(usage=_usage(input_tokens=200_000, output_tokens=0))

    assert response_cost(response, "claude-haiku-5-5") == pytest.approx(0.10)


def test_cost_uses_the_model_that_answered():
    """After a fallback, response.model names the model that was billed."""
    response = _response(usage=_usage(input_tokens=1_000_000, output_tokens=0), model="claude-opus-5-5")

    assert response_cost(response, "claude-sonnet-5-5") == pytest.approx(4.00)


def test_cost_sums_every_round():
    result = suggest_places("Japan", [], client=_two_round_client(), search=_search_both())

    assert result.cost_usd == pytest.approx(2 * 0.002)


def test_failed_request_reports_what_it_cost():
    client = FakeClient(_response(_find("t1", "A")), _response(_submit()))

    with pytest.raises(SuggestionsFailed) as failure:
        suggest_places("Japan", [], client=client, search=FakeSearch())

    assert failure.value.cost_usd == pytest.approx(2 * 0.002)


# ---------------------------------------------------------------------------
# Route: POST /place-to-visit/suggest-places/<countryId>
# ---------------------------------------------------------------------------


def _suggestion():
    return {"name": "Neuschwanstein Castle", "description": "Castle", "latitude": 47.55, "longitude": 10.74, "link": ""}


class _Calls(list):
    """The recorded calls; ``models`` holds the model of each call."""


@pytest.fixture
def fake_service(monkeypatch):
    """Replaces the service call in the route and records its arguments."""
    calls = _Calls()
    calls.models = []

    def fake(country_name, existing_places, wishes, model=None):
        calls.append((country_name, existing_places, wishes))
        calls.models.append(model)
        return SuggestionResult(suggestions=[_suggestion()], cost_usd=0.012, model="claude-haiku-5-5")

    monkeypatch.setattr(service, "suggest_places", fake)
    return calls


def test_route_returns_suggestions_cost_and_attribution(
    client, auth_header, route_graph_data, fake_service
):
    response = client.post(
        f"{ROUTE}/{route_graph_data['custom_country_id']}",
        json={"wishes": "castles"},
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 200
    assert response.get_json() == {
        "suggestions": [_suggestion()],
        "costUsd": 0.012,
        "model": "claude-haiku-5-5",
        "attribution": osm_search.ATTRIBUTION,
    }
    country_name, existing, wishes = fake_service[0]
    assert country_name == "Germany"
    assert [place["name"] for place in existing] == ["Brandenburg Gate"]
    assert {"latitude", "longitude"} <= existing[0].keys()
    assert wishes == "castles"


@pytest.mark.parametrize(
    ("chosen", "model"),
    [("claude-fable-5-2", "claude-fable-5-2"), ("claude-haiku-5-5", "claude-haiku-5-5"), (None, "claude-haiku-5-5")],
)
def test_route_uses_the_chosen_model(
    client, auth_header, route_graph_data, fake_service, monkeypatch, chosen, model
):
    """Without a model (older app versions) the configured one is used."""
    monkeypatch.delenv(service.MODEL_ENV_VAR, raising=False)
    body = {"model": chosen} if chosen else {}

    response = client.post(
        f"{ROUTE}/{route_graph_data['custom_country_id']}",
        json=body,
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 200
    assert fake_service.models == [model]


@pytest.mark.parametrize("chosen", ["gpt-5", "claude-sonnet-4-6", 42])
def test_route_rejects_a_model_that_is_not_offered(client, auth_header, route_graph_data, fake_service, chosen):
    response = client.post(
        f"{ROUTE}/{route_graph_data['custom_country_id']}",
        json={"model": chosen},
        headers=auth_header(route_graph_data["user_id"]),
    )

    assert response.status_code == 400
    assert fake_service == []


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
    def failing(*_args, **_kwargs):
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
