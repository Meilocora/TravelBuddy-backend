"""
AI suggestions for places to visit in a country.

Claude proposes places from its own knowledge and checks each one with the
``find_place`` tool, which this backend runs as a search in OpenStreetMap
(see ``osm_search``). Claude then submits its picks through the
``submit_place_suggestions`` tool, naming each place by the OpenStreetMap id
it found. Name, coordinates and link are taken from OpenStreetMap, never
from the model, so every suggestion is a real place at its real position.
Claude only chooses and writes the short descriptions.

Both tools use ``strict: true``, so their input always matches the schema.

Nothing is saved here. The app shows the suggestions as a checklist, and the
user saves the ones they want through the normal create-place endpoint.

Every result carries its cost in US dollars, computed from the token usage
the API reports and the price table below, so the app can show it. The
OpenStreetMap searches are free.
"""

import json
import os
from dataclasses import dataclass

import anthropic

from app.services import osm_search
from app.services.errors import ServiceError

DEFAULT_MODEL = "claude-haiku-5-5"
# Overrides the model without a code change, e.g. "claude-sonnet-5-5".
MODEL_ENV_VAR = "PLACE_SUGGESTIONS_MODEL"
SUGGESTION_COUNT = 8
# One round is one Claude response; each can ask for several searches.
MAX_ROUNDS = 12
# Nominatim allows one search per second, so this also bounds the wait.
MAX_SEARCHES = 20
REQUEST_TIMEOUT_SECONDS = 120

# A suggestion this close to a place the user already has is the same place.
SAME_PLACE_METERS = 150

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

# Limits from PlaceValidation, so every suggestion can be saved unchanged.
NAME_MIN_LENGTH = 3
NAME_MAX_LENGTH = 50
DESCRIPTION_MAX_LENGTH = 100
WISHES_MAX_LENGTH = 300
# How much of an address Claude sees per search result.
ADDRESS_MAX_LENGTH = 120

FIND_TOOL_NAME = "find_place"
SUBMIT_TOOL_NAME = "submit_place_suggestions"

FIND_TOOL = {
    "name": FIND_TOOL_NAME,
    "description": (
        "Look up one specific, named place in OpenStreetMap, limited to the "
        "traveller's country. Returns up to 5 matches, each with an id, name, "
        "OpenStreetMap category and address. Search for a name plus its town, "
        "e.g. 'Fushimi Inari Taisha, Kyoto'. It cannot list all places of a "
        "kind, so do not search for categories like 'temples in Kyoto'."
    ),
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Name of the place and its town."},
        },
        "required": ["query"],
        "additionalProperties": False,
    },
}

SUBMIT_TOOL = {
    "name": SUBMIT_TOOL_NAME,
    "description": (
        "Submit the final list of suggested places. Call this once, after "
        "checking every place with find_place."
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
                        "id": {
                            "type": "string",
                            "description": "The id of the matching find_place result, e.g. 'way/123456'.",
                        },
                        "description": {
                            "type": "string",
                            "description": "Why it is worth a visit, in English, at most 100 characters.",
                        },
                    },
                    "required": ["id", "description"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["places"],
        "additionalProperties": False,
    },
}

SYSTEM_PROMPT = (
    "You help a traveller plan a trip in a travel planning app. You suggest "
    "places to visit in one country: sights, nature, towns, viewpoints, "
    "museums and other spots a visitor would put on a map.\n\n"
    "Think of good places from your own knowledge, then check each one with "
    f"{FIND_TOOL_NAME}. Search for several places at once when you can. "
    "Only suggest places that a search found, and pick the result that is "
    "really the place you mean (check its category and address). If a search "
    "finds nothing, try the local or official name once; otherwise choose "
    "another place.\n\n"
    "Prefer a mix of well-known highlights and lesser-known places, spread "
    "over the country unless the traveller asks otherwise. Leave out places "
    "the traveller already has. Descriptions are in English and say in at "
    "most 100 characters why the place is worth a visit.\n\n"
    f"When you are done, call {SUBMIT_TOOL_NAME} exactly once with "
    f"{SUGGESTION_COUNT} places, using the ids from {FIND_TOOL_NAME}. "
    "Do not answer in plain text."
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

    served_by = getattr(response, "model", None)
    model = served_by if served_by in PRICES else model
    price = PRICES[model]
    if input_tokens + cache_write + cache_read > LONG_PROMPT_TOKENS:
        price = LONG_PROMPT_PRICES.get(model, price)

    return (
        input_tokens * price.input
        + cache_write * price.input * CACHE_WRITE_FACTOR
        + cache_read * price.cache_read
        + output_tokens * price.output
    ) / 1_000_000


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


def _shorten(text: str, max_length: int) -> str:
    """Cuts text to ``max_length`` characters at a word boundary."""
    text = " ".join(text.split())
    if len(text) <= max_length:
        return text
    cut = text[: max_length - 1].rsplit(" ", 1)[0]
    return cut.rstrip(",;:.- ") + "…"


class _CostTracker:
    """Adds up the cost of every response of one suggestion run."""

    def __init__(self, model: str):
        self.model = model
        self.total = 0.0

    def add(self, response) -> None:
        self.total += response_cost(response, self.model)


class _PlaceFinder:
    """
    Runs Claude's ``find_place`` calls and remembers every place found.

    Only places in ``found`` can be suggested, so Claude cannot invent one.
    """

    def __init__(self, search, country_code: str | None):
        self._search = search
        self._country_code = country_code
        self.found: dict[str, osm_search.OsmPlace] = {}
        self.searches = 0

    def run(self, block) -> dict:
        """The ``tool_result`` for one ``tool_use`` block."""
        if block.name != FIND_TOOL_NAME:
            return self._error(block, f"Unknown tool {block.name}.")
        if self.searches >= MAX_SEARCHES:
            return self._error(
                block,
                f"Search limit reached. Call {SUBMIT_TOOL_NAME} now with the places you found.",
            )

        self.searches += 1
        query = str(block.input.get("query", "")).strip()
        try:
            places = self._search(query, self._country_code)
        except osm_search.OsmSearchError as error:
            return self._error(block, str(error))

        for place in places:
            self.found[place.osm_id] = place
        if not places:
            content = "No matches. Try the local or official name, or another place."
        else:
            content = json.dumps(
                [
                    {
                        "id": place.osm_id,
                        "name": place.name,
                        "category": place.category,
                        "address": _shorten(place.address, ADDRESS_MAX_LENGTH),
                    }
                    for place in places
                ],
                ensure_ascii=False,
            )
        return {"type": "tool_result", "tool_use_id": block.id, "content": content}

    @staticmethod
    def _error(block, message: str) -> dict:
        return {"type": "tool_result", "tool_use_id": block.id, "content": message, "is_error": True}


def _run_conversation(client, prompt: str, model: str, finder: _PlaceFinder, costs: _CostTracker) -> dict:
    """
    Lets Claude search until it submits its picks; returns the submitted input.

    Each response is appended unchanged, and all results of one response go
    back in a single user message, as the tool use protocol expects.
    """
    messages = [{"role": "user", "content": prompt}]
    extra = {"betas": [FALLBACK_BETA], "fallbacks": "default"} if model in MODELS_WITH_FALLBACK else {}

    for _ in range(MAX_ROUNDS):
        response = client.beta.messages.create(
            model=model,
            max_tokens=16000,
            system=SYSTEM_PROMPT,
            tools=[FIND_TOOL, SUBMIT_TOOL],
            tool_choice={"type": "auto"},
            output_config={"effort": "medium"},
            messages=messages,
            **extra,
        )
        costs.add(response)

        if response.stop_reason == "refusal":
            raise SuggestionsFailed("The AI declined this request.", costs.total)
        if response.stop_reason == "max_tokens":
            # A tool input may be cut off, so it is not used.
            raise SuggestionsFailed("The AI answer was too long and got cut off.", costs.total)

        tool_uses = [block for block in response.content if block.type == "tool_use"]
        submitted = next((block for block in tool_uses if block.name == SUBMIT_TOOL_NAME), None)
        if submitted is not None:
            return submitted.input
        if not tool_uses:
            raise SuggestionsFailed("The AI did not return any suggestions.", costs.total)

        messages.append({"role": "assistant", "content": response.content})
        messages.append({"role": "user", "content": [finder.run(block) for block in tool_uses]})

    raise SuggestionsFailed("The AI did not finish its research in time.", costs.total)


def build_suggestions(
    submitted: list[dict],
    found: dict[str, osm_search.OsmPlace],
    existing_places: list[dict],
) -> list[dict]:
    """
    Turns Claude's picks into suggestions with OpenStreetMap's data.

    Drops ids no search returned, duplicates, and places the user already
    has: same name (case-insensitive) or closer than ``SAME_PLACE_METERS``.
    Names and descriptions are fitted to the place form limits.
    """
    taken_names = {str(place.get("name", "")).strip().casefold() for place in existing_places}
    taken_positions = [
        (place["latitude"], place["longitude"])
        for place in existing_places
        if place.get("latitude") is not None and place.get("longitude") is not None
    ]
    used_ids = set()
    suggestions = []

    for pick in submitted:
        place = found.get(str(pick.get("id", "")))
        if place is None or place.osm_id in used_ids:
            continue

        name = _shorten(place.name, NAME_MAX_LENGTH)
        if len(name) < NAME_MIN_LENGTH or name.casefold() in taken_names:
            continue
        if any(
            osm_search.distance_meters(place.latitude, place.longitude, lat, lng) < SAME_PLACE_METERS
            for lat, lng in taken_positions
        ):
            continue

        suggestions.append({
            "name": name,
            "description": _shorten(str(pick.get("description", "")), DESCRIPTION_MAX_LENGTH),
            "latitude": place.latitude,
            "longitude": place.longitude,
            "link": place.link,
        })
        used_ids.add(place.osm_id)
        taken_names.add(name.casefold())
        taken_positions.append((place.latitude, place.longitude))

    return suggestions


def suggest_places(
    country_name: str,
    existing_places: list[dict],
    wishes: str | None = None,
    client: anthropic.Anthropic | None = None,
    search=osm_search.search,
) -> SuggestionResult:
    """
    Asks Claude for places to visit in ``country_name``.

    ``existing_places`` are the country's places as ``{name, latitude,
    longitude}``; they are not suggested again. Returns the suggestions
    (``{name, description, latitude, longitude, link}``) with their cost.
    Raises ``SuggestionsUnavailable`` without an API key or for a model
    without known prices, and ``SuggestionsFailed`` if Claude cannot deliver
    usable suggestions.
    """
    model = configured_model()
    if model not in PRICES:
        raise SuggestionsUnavailable(f"Unknown model for AI suggestions: {model}")
    if client is None:
        if not is_configured():
            raise SuggestionsUnavailable("AI suggestions are not configured on this server.")
        client = _create_client()

    wishes = (wishes or "").strip()[:WISHES_MAX_LENGTH] or None
    prompt = build_prompt(country_name, [place["name"] for place in existing_places], wishes)
    costs = _CostTracker(model)
    finder = _PlaceFinder(search, osm_search.country_code_for(country_name))

    try:
        submitted = _run_conversation(client, prompt, model, finder, costs)
    except anthropic.APIConnectionError as error:
        raise SuggestionsFailed("Could not reach the AI service.", costs.total) from error
    except anthropic.APIStatusError as error:
        raise SuggestionsFailed(
            f"The AI service returned an error ({error.status_code}).", costs.total
        ) from error

    suggestions = build_suggestions(submitted.get("places", []), finder.found, existing_places)
    if not suggestions:
        raise SuggestionsFailed("The AI did not find new places for this country.", costs.total)
    return SuggestionResult(suggestions=suggestions, cost_usd=costs.total, model=model)
