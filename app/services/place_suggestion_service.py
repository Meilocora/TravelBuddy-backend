"""
AI suggestions for places to visit in a country.

Claude researches the country with the web search tool and hands its picks
back through the ``submit_place_suggestions`` tool. Its input is checked
against a strict JSON schema, so the result always has the expected shape.

Why a tool and not JSON output (``output_config.format``): web search always
attaches citations to Claude's text, and JSON output does not allow
citations. A tool's input is not text and carries no citations.

Nothing is saved here. The app shows the suggestions as a checklist, and the
user saves the ones they want through the normal create-place endpoint.

Every result carries its cost in US dollars, computed from the token usage
the API reports and the price table below, so the app can show it.
"""

import os
from dataclasses import dataclass

import anthropic

from app.services.errors import ServiceError

DEFAULT_MODEL = "claude-haiku-5-5"
# Overrides the model without a code change, e.g. "claude-sonnet-5-5".
MODEL_ENV_VAR = "PLACE_SUGGESTIONS_MODEL"
SUGGESTION_COUNT = 8
MAX_SEARCHES = 5
# A turn with server tools can pause; each resume continues it on the server.
MAX_RESUMES = 4
REQUEST_TIMEOUT_SECONDS = 240

# If a safety classifier declines, the API reruns the request on a fallback
# model chosen by refusal category instead of returning an empty answer.
# Claude Haiku 5.5 has no server-side fallback, so it is sent only for these.
FALLBACK_BETA = "server-side-fallback-2026-07-01"
MODELS_WITH_FALLBACK = {"claude-opus-5-5", "claude-sonnet-5-5"}


@dataclass(frozen=True)
class ModelPrice:
    """USD per million tokens. Cache writes (5 minutes) cost 1.25 x input."""

    input: float
    output: float
    cache_read: float


# Claude API list prices. Claude Haiku 5.5 costs more once a single request's
# prompt exceeds 100K tokens; its cache read price is assumed at 0.1 x input.
PRICES = {
    "claude-haiku-5-5": ModelPrice(input=0.10, output=0.50, cache_read=0.01),
    "claude-sonnet-5-5": ModelPrice(input=2.00, output=10.00, cache_read=0.10),
    "claude-opus-5-5": ModelPrice(input=4.00, output=20.00, cache_read=0.20),
}
LONG_PROMPT_TOKENS = 100_000
LONG_PROMPT_PRICES = {
    "claude-haiku-5-5": ModelPrice(input=0.50, output=2.50, cache_read=0.05),
}
CACHE_WRITE_FACTOR = 1.25
WEB_SEARCH_PRICE = 10.00 / 1000

# Limits from PlaceValidation, so every suggestion can be saved unchanged.
NAME_MIN_LENGTH = 3
NAME_MAX_LENGTH = 50
DESCRIPTION_MAX_LENGTH = 100
LINK_MAX_LENGTH = 200
WISHES_MAX_LENGTH = 300

SUBMIT_TOOL_NAME = "submit_place_suggestions"

SUBMIT_TOOL = {
    "name": SUBMIT_TOOL_NAME,
    "description": (
        "Submit the final list of suggested places to visit. Call this once, "
        "after your research, with all suggestions."
    ),
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "places": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "Common name of the place, 3 to 50 characters.",
                        },
                        "description": {
                            "type": "string",
                            "description": "Why it is worth a visit, at most 100 characters.",
                        },
                        "latitude": {"type": "number"},
                        "longitude": {"type": "number"},
                        "link": {
                            "type": "string",
                            "description": (
                                "URL of a page you found that describes the place "
                                "(official site or a reliable source), at most 200 "
                                "characters. Empty string if none."
                            ),
                        },
                    },
                    "required": ["name", "description", "latitude", "longitude", "link"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["places"],
        "additionalProperties": False,
    },
}

WEB_SEARCH_TOOL = {
    "type": "web_search_20260318",
    "name": "web_search",
    "max_uses": MAX_SEARCHES,
}

SYSTEM_PROMPT = (
    "You help a traveller plan a trip in a travel planning app. You suggest "
    "places to visit in one country: sights, nature, towns, viewpoints, "
    "museums and other spots a visitor would put on a map.\n\n"
    "Use web search to check that each place exists, is open to visitors and "
    "where exactly it is. Give coordinates of the place itself (for a large "
    "area, its main entrance or centre) with at least four decimal places.\n\n"
    "Write names and descriptions in English. Prefer a mix of well-known "
    "highlights and lesser-known places, spread over the country unless the "
    "traveller asks otherwise. Leave out places the traveller already has.\n\n"
    f"When you are done, call {SUBMIT_TOOL_NAME} exactly once with "
    f"{SUGGESTION_COUNT} places. Do not answer in plain text."
)


class SuggestionsUnavailable(ServiceError):
    """The feature is not configured on this server (no API key or unknown model)."""


class SuggestionsFailed(ServiceError):
    """
    Claude could not be reached or returned no usable suggestions.

    ``cost_usd`` is what the failed attempt still cost (0 if the API
    was never reached), so the app can show it as well.
    """

    def __init__(self, message: str, cost_usd: float = 0.0):
        super().__init__(message)
        self.cost_usd = cost_usd


@dataclass
class SuggestionResult:
    suggestions: list[dict]
    cost_usd: float
    model: str


def configured_model() -> str:
    """The model from the environment, or the default."""
    return os.getenv(MODEL_ENV_VAR, "").strip() or DEFAULT_MODEL


def response_cost(response, model: str) -> float:
    """
    USD cost of one API response, from its reported usage.

    If a fallback model answered, ``response.model`` names it and its
    prices are used. Unknown models are priced like the requested one.
    """
    usage = getattr(response, "usage", None)
    if usage is None:
        return 0.0

    input_tokens = getattr(usage, "input_tokens", 0) or 0
    output_tokens = getattr(usage, "output_tokens", 0) or 0
    cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
    cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
    server_tools = getattr(usage, "server_tool_use", None)
    searches = getattr(server_tools, "web_search_requests", 0) or 0

    served_by = getattr(response, "model", None)
    model = served_by if served_by in PRICES else model
    price = PRICES[model]
    if input_tokens + cache_write + cache_read > LONG_PROMPT_TOKENS:
        price = LONG_PROMPT_PRICES.get(model, price)

    tokens_cost = (
        input_tokens * price.input
        + cache_write * price.input * CACHE_WRITE_FACTOR
        + cache_read * price.cache_read
        + output_tokens * price.output
    ) / 1_000_000
    return tokens_cost + searches * WEB_SEARCH_PRICE


def is_configured() -> bool:
    """True if an Anthropic API key is set for this server."""
    return bool(os.getenv("ANTHROPIC_API_KEY"))


def _create_client() -> anthropic.Anthropic:
    # The client reads ANTHROPIC_API_KEY from the environment.
    return anthropic.Anthropic(timeout=REQUEST_TIMEOUT_SECONDS, max_retries=1)


def build_prompt(country_name: str, existing_place_names: list[str], wishes: str | None) -> str:
    """The user message: the country, the places to skip and optional wishes."""
    lines = [f"Suggest {SUGGESTION_COUNT} places to visit in {country_name}."]

    if existing_place_names:
        lines.append("")
        lines.append("I already have these places, so do not suggest them again:")
        lines.extend(f"- {name}" for name in existing_place_names)

    if wishes:
        lines.append("")
        lines.append("My wishes for this trip:")
        lines.append(wishes)

    return "\n".join(lines)


class _CostTracker:
    """Adds up the cost of every response, including paused ones."""

    def __init__(self, model: str):
        self.model = model
        self.total = 0.0

    def add(self, response) -> None:
        self.total += response_cost(response, self.model)


def _request_suggestions(client: anthropic.Anthropic, prompt: str, model: str, costs: _CostTracker):
    """
    Runs the request until Claude has finished its turn.

    With server tools the API may stop a long turn with ``pause_turn``. The
    paused response is sent back unchanged as an assistant message and the
    server continues where it stopped. The web search tool runs its result
    filtering in a code execution container, whose id is passed on so the
    resumed turn uses the same container.
    """
    messages = [{"role": "user", "content": prompt}]
    container_id = None

    extra = {}
    if model in MODELS_WITH_FALLBACK:
        extra = {"betas": [FALLBACK_BETA], "fallbacks": "default"}

    for _ in range(MAX_RESUMES + 1):
        if container_id:
            extra["container"] = container_id
        response = client.beta.messages.create(
            model=model,
            max_tokens=16000,
            system=SYSTEM_PROMPT,
            tools=[WEB_SEARCH_TOOL, SUBMIT_TOOL],
            tool_choice={"type": "auto"},
            output_config={"effort": "medium"},
            messages=messages,
            **extra,
        )
        costs.add(response)

        container = getattr(response, "container", None)
        if container is not None:
            container_id = container.id

        if response.stop_reason != "pause_turn":
            return response

        messages.append({"role": "assistant", "content": response.content})

    raise SuggestionsFailed("Claude did not finish its research in time.", costs.total)


def _shorten(text: str, max_length: int) -> str:
    """Cuts text to ``max_length`` characters at a word boundary."""
    text = " ".join(text.split())
    if len(text) <= max_length:
        return text
    cut = text[: max_length - 1].rsplit(" ", 1)[0]
    return cut.rstrip(",;:.- ") + "…"


def clean_suggestions(raw_places: list[dict], existing_place_names: list[str]) -> list[dict]:
    """
    Makes the suggestions safe to show and to save.

    Drops places with an unusable name or coordinates and places the user
    already has (case-insensitive), removes duplicates, shortens long
    descriptions and empties links that are too long or not http(s).
    """
    taken = {name.strip().casefold() for name in existing_place_names}
    cleaned = []

    for place in raw_places:
        name = " ".join(str(place.get("name", "")).split())
        if not NAME_MIN_LENGTH <= len(name) <= NAME_MAX_LENGTH:
            continue
        if name.casefold() in taken:
            continue

        try:
            latitude = float(place["latitude"])
            longitude = float(place["longitude"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
            continue
        if latitude == 0 and longitude == 0:
            continue

        link = str(place.get("link", "")).strip()
        if len(link) > LINK_MAX_LENGTH or not link.startswith(("https://", "http://")):
            link = ""

        cleaned.append({
            "name": name,
            "description": _shorten(str(place.get("description", "")), DESCRIPTION_MAX_LENGTH),
            "latitude": latitude,
            "longitude": longitude,
            "link": link,
        })
        taken.add(name.casefold())

    return cleaned


def suggest_places(
    country_name: str,
    existing_place_names: list[str],
    wishes: str | None = None,
    client: anthropic.Anthropic | None = None,
) -> SuggestionResult:
    """
    Asks Claude for places to visit in ``country_name``.

    Returns the suggestions (``{name, description, latitude, longitude,
    link}``) with their cost. Raises ``SuggestionsUnavailable`` without an
    API key or for a model without known prices, and ``SuggestionsFailed``
    if Claude cannot deliver usable suggestions.
    """
    model = configured_model()
    if model not in PRICES:
        raise SuggestionsUnavailable(f"Unknown model for AI suggestions: {model}")
    if client is None:
        if not is_configured():
            raise SuggestionsUnavailable("AI suggestions are not configured on this server.")
        client = _create_client()

    wishes = (wishes or "").strip()[:WISHES_MAX_LENGTH] or None
    prompt = build_prompt(country_name, existing_place_names, wishes)
    costs = _CostTracker(model)

    try:
        response = _request_suggestions(client, prompt, model, costs)
    except anthropic.APIConnectionError as error:
        raise SuggestionsFailed("Could not reach the AI service.", costs.total) from error
    except anthropic.APIStatusError as error:
        raise SuggestionsFailed(
            f"The AI service returned an error ({error.status_code}).", costs.total
        ) from error

    if response.stop_reason == "refusal":
        raise SuggestionsFailed("The AI declined this request.", costs.total)
    if response.stop_reason == "max_tokens":
        # The tool input may be cut off, so it is not used.
        raise SuggestionsFailed("The AI answer was too long and got cut off.", costs.total)

    submitted = next(
        (
            block.input
            for block in response.content
            if block.type == "tool_use" and block.name == SUBMIT_TOOL_NAME
        ),
        None,
    )
    if submitted is None:
        raise SuggestionsFailed("The AI did not return any suggestions.", costs.total)

    suggestions = clean_suggestions(submitted.get("places", []), existing_place_names)
    if not suggestions:
        raise SuggestionsFailed("The AI did not find new places for this country.", costs.total)
    return SuggestionResult(suggestions=suggestions, cost_usd=costs.total, model=model)
