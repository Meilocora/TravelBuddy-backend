"""
Which Claude model each AI feature uses: a cheap and a premium choice.

The app sends ``"modelTier": "cheap"`` or ``"premium"`` with every AI
request. The cheap model is the one the feature used before the choice
existed; premium is the next, more capable and more expensive one. Requests
without a tier (older app versions) keep using the feature's configured
model, which its environment variable can still override.
"""

from app.services import ai_usage_service
from app.services.claude_common import PRICES

CHEAP = "cheap"
PREMIUM = "premium"
TIERS = (CHEAP, PREMIUM)

HAIKU = "claude-haiku-5-5"
SONNET = "claude-sonnet-5-5"
OPUS = "claude-opus-5-5"

FEATURE_MODELS = {
    ai_usage_service.PLACE_SUGGESTIONS: {CHEAP: HAIKU, PREMIUM: SONNET},
    ai_usage_service.JOURNEY_ANALYSIS: {CHEAP: SONNET, PREMIUM: OPUS},
    ai_usage_service.TRIP_PLANNER: {CHEAP: SONNET, PREMIUM: OPUS},
}

# Every model offered must have known prices, so each result carries its cost
assert all(model in PRICES for models in FEATURE_MODELS.values() for model in models.values())


class InvalidTier(ValueError):
    """The request named a tier that does not exist."""


def parse_tier(value) -> str | None:
    """``None`` if no tier was sent; raises ``InvalidTier`` for an unknown one."""
    if value is None:
        return None
    if value not in TIERS:
        raise InvalidTier(f"modelTier must be one of: {', '.join(TIERS)}")
    return value


def model_for(feature: str, tier: str | None) -> str | None:
    """The feature's model for ``tier``; ``None`` without a tier (use the configured model)."""
    if tier is None:
        return None
    return FEATURE_MODELS[feature][tier]


def catalog() -> dict:
    """The models per feature and tier, for the app's model switch."""
    return {
        feature: {tier: models[tier] for tier in TIERS}
        for feature, models in FEATURE_MODELS.items()
    }
