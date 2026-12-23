"""
Which Claude models the user can choose for the AI features.

The app sends ``"model": "<model id>"`` with an AI request, picked from
``MODELS``. Requests without a model (older app versions) use the feature's
configured model: its default, which an environment variable can override.

``GET /user/ai-models`` lists the models, most capable first, with a short
comment and a rough cost estimate per feature, so the app can show what a
request will roughly cost before it is sent.
"""

from dataclasses import dataclass

from app.services import ai_usage_service
from app.services.claude_common import PRICES, WEB_SEARCH_PRICE

FABLE = "claude-fable-5-2"
OPUS = "claude-opus-5-5"
SONNET = "claude-sonnet-5-5"
HAIKU = "claude-haiku-5-5"


@dataclass(frozen=True)
class ModelInfo:
    id: str
    name: str
    description: str


# Most capable (and most expensive) first
MODELS = (
    ModelInfo(FABLE, "Claude Fable 5.2", "Most capable. For the hardest tasks; by far the most expensive."),
    ModelInfo(OPUS, "Claude Opus 5.5", "Very capable and thorough. About twice the price of Sonnet."),
    ModelInfo(SONNET, "Claude Sonnet 5.5", "Strong and quick. The best balance of quality and price."),
    ModelInfo(HAIKU, "Claude Haiku 5.5", "Fastest and cheapest. Good for simple requests."),
)
MODEL_IDS = tuple(model.id for model in MODELS)

# Every model offered must have known prices, so each result carries its cost
assert all(model_id in PRICES for model_id in MODEL_IDS)


@dataclass(frozen=True)
class TypicalUsage:
    """Rough token use of one request of a feature, for the cost estimate."""

    input_tokens: int
    output_tokens: int
    web_searches: int = 0


# Rough values for a typical request; the real cost comes with every answer
TYPICAL_USAGE = {
    ai_usage_service.PLACE_SUGGESTIONS: TypicalUsage(input_tokens=40_000, output_tokens=8_000),
    ai_usage_service.JOURNEY_ANALYSIS: TypicalUsage(input_tokens=15_000, output_tokens=5_000),
    # One planning turn with research; a short follow-up costs much less
    ai_usage_service.TRIP_PLANNER: TypicalUsage(input_tokens=150_000, output_tokens=25_000, web_searches=8),
}


class InvalidModel(ValueError):
    """The request named a model that cannot be chosen."""


def parse_model(value) -> str | None:
    """``None`` if no model was sent; raises ``InvalidModel`` for one not offered."""
    if value is None:
        return None
    if value not in MODEL_IDS:
        raise InvalidModel(f"model must be one of: {', '.join(MODEL_IDS)}")
    return value


def estimate_cost(feature: str, model_id: str) -> float:
    """Rough USD cost of one typical request of ``feature`` with ``model_id``."""
    usage = TYPICAL_USAGE[feature]
    price = PRICES[model_id]
    tokens = usage.input_tokens * price.input + usage.output_tokens * price.output
    return round(tokens / 1_000_000 + usage.web_searches * WEB_SEARCH_PRICE, 4)


def catalog(default_models: dict[str, str]) -> dict:
    """
    The models for the app's model picker.

    ``default_models`` maps each feature to the model it uses when the
    request names none.
    """
    return {
        "models": [
            {"id": model.id, "name": model.name, "description": model.description}
            for model in MODELS
        ],
        "features": {
            feature: {
                "default": default_models[feature],
                "estimatedCostUsd": {
                    model_id: estimate_cost(feature, model_id) for model_id in MODEL_IDS
                },
            }
            for feature in TYPICAL_USAGE
        },
    }
