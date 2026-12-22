"""
AI review of a journey's route and schedule.

Claude gets the journey as JSON (stages in order with their dates, how the
traveller arrives at each stage, accommodations, activities and assigned
places) and returns a short summary plus findings: problems in the route or
the schedule and concrete suggestions to improve them. The answer is forced
into a JSON schema (structured outputs), so it can always be parsed.

The journey is not changed: the app shows the findings as a report and the
traveller decides what to change. Every result carries its cost in USD.

Reports are saved per journey (``save_analysis``), so the app can show them
again without a new, paid request. See ``app.services`` for the conventions:
saving only flushes, the caller commits.
"""

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime

import anthropic

from app.models import JourneyAnalysis
from app.services.claude_common import (
    PRICES,
    create_client,
    fallback_options,
    is_configured,
    model_from_env,
    response_cost,
)
from app.services.errors import ServiceError
from db import db

DEFAULT_MODEL = "claude-sonnet-5-5"
# Overrides the model without a code change, e.g. "claude-haiku-5-5".
MODEL_ENV_VAR = "JOURNEY_ANALYSIS_MODEL"
REQUEST_TIMEOUT_SECONDS = 180
MAX_TOKENS = 16000

MAX_FINDINGS = 10
# Older reports stay in the database, but the app only gets the latest ones.
MAX_SAVED_ANALYSES = 10
SUMMARY_MAX_LENGTH = 600
TITLE_MAX_LENGTH = 100
DETAILS_MAX_LENGTH = 600
SEVERITIES = ("problem", "suggestion")

ANALYSIS_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {
            "type": "string",
            "description": "Two to four sentences on how well the route and schedule work overall.",
        },
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "severity": {
                        "type": "string",
                        "enum": list(SEVERITIES),
                        "description": "problem: the plan does not work as it is. suggestion: it works, but could be better.",
                    },
                    "title": {"type": "string", "description": "One short line, at most 100 characters."},
                    "details": {
                        "type": "string",
                        "description": "What is wrong or could be better, what to change, and why. At most 600 characters.",
                    },
                    "stages": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Titles of the stages this finding is about, exactly as given.",
                    },
                },
                "required": ["severity", "title", "details", "stages"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["summary", "findings"],
    "additionalProperties": False,
}

SYSTEM_PROMPT = (
    "You review the route and schedule of a trip that a traveller planned in a "
    "travel planning app. Find what does not work and what could work better.\n\n"
    "How the app models a journey: stages follow each other in the given order. "
    "Consecutive stages share their travel day: a stage lasts from its arrival "
    "day to its departure day, which is the arrival day of the next stage. The "
    "transportations listed under a stage are how the traveller arrives there.\n\n"
    "Look only at route and schedule:\n"
    "- Order of the stages: backtracking, detours, an order that saves travel.\n"
    "- Days per stage: too few for the place or for the journey to get there, "
    "or more than the place needs.\n"
    "- Travel between stages: missing connections, very long or unrealistic "
    "legs, departure or arrival times that do not fit the stage dates.\n"
    "- Gaps or overlaps in the dates.\n"
    "Leave out budget and booking status, unless they break the schedule (for "
    "example an accommodation in another town than its stage).\n\n"
    "Stages that are already over cannot change. Mention them only where they "
    "affect what is still ahead.\n\n"
    "Be concrete: name the stages and dates, the change you suggest and the "
    "reason (distance, travel time, what there is to do). Use the stage titles "
    "exactly as given. If the plan is sound, say so and return few or no "
    f"findings; do not invent problems. Return at most {MAX_FINDINGS} findings, "
    "the most important first. Write in English."
)


class AnalysisUnavailable(ServiceError):
    """The feature is not configured on this server (no API key or unknown model)."""


class AnalysisFailed(ServiceError):
    """
    Claude could not be reached or returned no usable analysis.

    ``cost_usd`` is what the failed attempt still cost (0 if the API was
    never reached), so the app can show it as well.
    """

    def __init__(self, message: str, cost_usd: float = 0.0):
        super().__init__(message)
        self.cost_usd = cost_usd


@dataclass
class AnalysisResult:
    summary: str
    findings: list[dict]
    cost_usd: float
    model: str


def configured_model() -> str:
    """The model from the environment, or the default."""
    return model_from_env(MODEL_ENV_VAR, DEFAULT_MODEL)


def _create_client() -> anthropic.Anthropic:
    return create_client(REQUEST_TIMEOUT_SECONDS)


def _day(value: datetime | None) -> str | None:
    return value.date().isoformat() if value else None


def _time(value: datetime | None) -> str | None:
    return value.strftime("%Y-%m-%d %H:%M") if value else None


def _coordinates(latitude, longitude) -> list[float] | None:
    if latitude is None or longitude is None:
        return None
    return [round(latitude, 4), round(longitude, 4)]


def journey_overview(journey) -> dict:
    """
    The parts of a journey that matter for its route and schedule, as plain data.

    Costs are left out on purpose: the review is about route and schedule.
    """
    return {
        "name": journey.name,
        "description": journey.description or None,
        "start": _day(journey.scheduled_start_time),
        "end": _day(journey.scheduled_end_time),
        "days": journey.duration_days,
        "countries": [country.strip() for country in (journey.countries or "").split(",") if country.strip()],
        "stages": [
            {
                "title": stage.title,
                "country": stage.country,
                "arrival_day": _day(stage.scheduled_start_time),
                "departure_day": _day(stage.scheduled_end_time),
                "days": stage.duration_days,
                "arrives_by": [
                    {
                        "type": transportation.type,
                        "from": transportation.place_of_departure,
                        "to": transportation.place_of_arrival,
                        "departure": _time(transportation.start_time),
                        "arrival": _time(transportation.arrival_time),
                    }
                    for transportation in stage.transportations
                ],
                "accommodations": [
                    {
                        "place": accommodation.place,
                        "coordinates": _coordinates(accommodation.latitude, accommodation.longitude),
                    }
                    for accommodation in stage.accommodations
                ],
                "activities": [
                    {"name": activity.name, "place": activity.place}
                    for activity in stage.activities
                ],
                "places_to_visit": [place.name for place in stage.places_to_visit],
            }
            for stage in journey.stages
        ],
    }


def build_prompt(overview: dict, today: date) -> str:
    """The user message: today's date and the journey as JSON."""
    return (
        f"Today is {today.isoformat()}. Review the route and schedule of this journey.\n\n"
        + json.dumps(overview, ensure_ascii=False, indent=1)
    )


def _text(value, max_length: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= max_length:
        return text
    return text[: max_length - 1].rstrip() + "…"


def clean_findings(raw_findings: list, stage_titles: list[str]) -> list[dict]:
    """
    Keeps well-formed findings, cut to the display limits.

    Stage names Claude got wrong are dropped, so the app can rely on every
    name being a stage of the journey.
    """
    known_titles = set(stage_titles)
    findings = []
    for raw in raw_findings:
        if not isinstance(raw, dict):
            continue
        title = _text(raw.get("title"), TITLE_MAX_LENGTH)
        details = _text(raw.get("details"), DETAILS_MAX_LENGTH)
        if not title or not details:
            continue
        severity = raw.get("severity") if raw.get("severity") in SEVERITIES else "suggestion"
        stages = [name for name in raw.get("stages") or [] if name in known_titles]
        findings.append({
            "severity": severity,
            "title": title,
            "details": details,
            "stages": list(dict.fromkeys(stages)),
        })
        if len(findings) == MAX_FINDINGS:
            break
    return findings


def analyze_journey(
    overview: dict,
    today: date,
    client: anthropic.Anthropic | None = None,
    model: str | None = None,
) -> AnalysisResult:
    """
    Asks Claude to review the route and schedule of a journey.

    ``overview`` comes from ``journey_overview``. Returns a summary and the
    findings (``{severity, title, details, stages}``) with their cost.
    Raises ``AnalysisUnavailable`` without an API key or for a model without
    known prices, and ``AnalysisFailed`` if Claude cannot deliver a usable
    analysis. ``model`` defaults to the configured model.
    """
    model = model or configured_model()
    if model not in PRICES:
        raise AnalysisUnavailable(f"Unknown model for the journey analysis: {model}")
    if client is None:
        if not is_configured():
            raise AnalysisUnavailable("The AI analysis is not configured on this server.")
        client = _create_client()

    try:
        response = client.beta.messages.create(
            model=model,
            max_tokens=MAX_TOKENS,
            system=SYSTEM_PROMPT,
            output_config={
                "effort": "medium",
                "format": {"type": "json_schema", "schema": ANALYSIS_SCHEMA},
            },
            messages=[{"role": "user", "content": build_prompt(overview, today)}],
            **fallback_options(model),
        )
    except anthropic.APIConnectionError as error:
        raise AnalysisFailed("Could not reach the AI service.") from error
    except anthropic.APIStatusError as error:
        raise AnalysisFailed(f"The AI service returned an error ({error.status_code}).") from error

    cost = response_cost(response, model)
    if response.stop_reason == "refusal":
        raise AnalysisFailed("The AI declined this request.", cost)
    if response.stop_reason == "max_tokens":
        raise AnalysisFailed("The AI answer was too long and got cut off.", cost)

    text = next((block.text for block in response.content if block.type == "text"), "")
    try:
        data = json.loads(text)
    except ValueError as error:
        raise AnalysisFailed("The AI did not return a readable analysis.", cost) from error
    if not isinstance(data, dict):
        raise AnalysisFailed("The AI did not return a readable analysis.", cost)

    summary = _text(data.get("summary"), SUMMARY_MAX_LENGTH)
    stage_titles = [stage["title"] for stage in overview.get("stages", [])]
    findings = clean_findings(data.get("findings") or [], stage_titles)
    if not summary and not findings:
        raise AnalysisFailed("The AI did not return a usable analysis.", cost)

    return AnalysisResult(summary=summary, findings=findings, cost_usd=cost, model=model)


def stage_ids_by_title(journey) -> dict[str, int]:
    """Stage title -> id. If a title occurs twice, the first stage wins."""
    ids: dict[str, int] = {}
    for stage in journey.stages:
        ids.setdefault(stage.title, stage.id)
    return ids


def add_stage_ids(findings: list[dict], stage_ids: dict[str, int]) -> list[dict]:
    """
    Adds ``stageIds`` in the order of ``stages`` to every finding.

    Claude only knows titles. The ids let the app open a stage from a saved
    report even after the stage was renamed.
    """
    return [
        {**finding, "stageIds": [stage_ids.get(title) for title in finding["stages"]]}
        for finding in findings
    ]


def save_analysis(journey_id: int, result: AnalysisResult) -> JourneyAnalysis:
    """Adds a report to the journey and returns it."""
    analysis = JourneyAnalysis(
        journey_id=journey_id,
        summary=result.summary,
        findings=result.findings,
        model=result.model,
        cost_usd=result.cost_usd,
        created_at=datetime.now(UTC).replace(tzinfo=None),
    )
    db.session.add(analysis)
    db.session.flush()
    return analysis


def saved_analyses(journey_id: int) -> list[JourneyAnalysis]:
    """The latest reports of a journey, newest first."""
    return list(
        db.session.execute(
            db.select(JourneyAnalysis)
            .where(JourneyAnalysis.journey_id == journey_id)
            .order_by(JourneyAnalysis.created_at.desc(), JourneyAnalysis.id.desc())
            .limit(MAX_SAVED_ANALYSES)
        ).scalars()
    )


def analysis_to_dict(analysis: JourneyAnalysis) -> dict:
    """A saved report as the app gets it; ``createdAt`` is marked as UTC."""
    return {
        "id": analysis.id,
        "summary": analysis.summary,
        "findings": analysis.findings,
        "costUsd": analysis.cost_usd,
        "model": analysis.model,
        "createdAt": analysis.created_at.isoformat(timespec="seconds") + "Z",
    }
