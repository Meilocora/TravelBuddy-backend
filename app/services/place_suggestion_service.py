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
"""

import os

import anthropic

from app.services.errors import ServiceError

MODEL = "claude-opus-5-5"
SUGGESTION_COUNT = 8
MAX_SEARCHES = 5
# A turn with server tools can pause; each resume continues it on the server.
MAX_RESUMES = 4
REQUEST_TIMEOUT_SECONDS = 240

# If a safety classifier declines, the API reruns the request on a fallback
# model chosen by refusal category instead of returning an empty answer.
FALLBACK_BETA = "server-side-fallback-2026-07-01"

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
    """The feature is not configured on this server (no API key)."""


class SuggestionsFailed(ServiceError):
    """Claude could not be reached or returned no usable suggestions."""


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


def _request_suggestions(client: anthropic.Anthropic, prompt: str):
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

    for _ in range(MAX_RESUMES + 1):
        extra = {"container": container_id} if container_id else {}
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            betas=[FALLBACK_BETA],
            fallbacks="default",
            system=SYSTEM_PROMPT,
            tools=[WEB_SEARCH_TOOL, SUBMIT_TOOL],
            tool_choice={"type": "auto"},
            output_config={"effort": "medium"},
            messages=messages,
            **extra,
        )

        container = getattr(response, "container", None)
        if container is not None:
            container_id = container.id

        if response.stop_reason != "pause_turn":
            return response

        messages.append({"role": "assistant", "content": response.content})

    raise SuggestionsFailed("Claude did not finish its research in time.")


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
) -> list[dict]:
    """
    Asks Claude for places to visit in ``country_name``.

    Returns a list of ``{name, description, latitude, longitude, link}``.
    Raises ``SuggestionsUnavailable`` without an API key and
    ``SuggestionsFailed`` if Claude cannot deliver usable suggestions.
    """
    if client is None:
        if not is_configured():
            raise SuggestionsUnavailable("AI suggestions are not configured on this server.")
        client = _create_client()

    wishes = (wishes or "").strip()[:WISHES_MAX_LENGTH] or None
    prompt = build_prompt(country_name, existing_place_names, wishes)

    try:
        response = _request_suggestions(client, prompt)
    except anthropic.APIConnectionError as error:
        raise SuggestionsFailed("Could not reach the AI service.") from error
    except anthropic.APIStatusError as error:
        raise SuggestionsFailed(f"The AI service returned an error ({error.status_code}).") from error

    if response.stop_reason == "refusal":
        raise SuggestionsFailed("The AI declined this request.")
    if response.stop_reason == "max_tokens":
        # The tool input may be cut off, so it is not used.
        raise SuggestionsFailed("The AI answer was too long and got cut off.")

    submitted = next(
        (
            block.input
            for block in response.content
            if block.type == "tool_use" and block.name == SUBMIT_TOOL_NAME
        ),
        None,
    )
    if submitted is None:
        raise SuggestionsFailed("The AI did not return any suggestions.")

    suggestions = clean_suggestions(submitted.get("places", []), existing_place_names)
    if not suggestions:
        raise SuggestionsFailed("The AI did not find new places for this country.")
    return suggestions
