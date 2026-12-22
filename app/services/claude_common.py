"""
What the AI features share: prices, cost calculation and the API client.

Used by ``place_suggestion_service`` and ``journey_analysis_service``. Only
models listed in ``PRICES`` are accepted, so every result can carry its cost.
"""

import os
from dataclasses import dataclass

import anthropic

# If a safety classifier declines, the API reruns the request on a fallback
# model chosen by refusal category instead of returning an empty answer.
# Claude Haiku 5.5 has no server-side fallback, so it is sent only for these.
FALLBACK_BETA = "server-side-fallback-2026-07-01"
MODELS_WITH_FALLBACK = {"claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5"}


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
    "claude-fable-5-2": ModelPrice(input=8.00, output=40.00, cache_read=0.20),
}
LONG_PROMPT_TOKENS = 100_000
LONG_PROMPT_PRICES = {
    "claude-haiku-5-5": ModelPrice(input=0.50, output=2.50, cache_read=0.05),
}
CACHE_WRITE_FACTOR = 1.25
# Web search costs $10 per 1,000 searches on top of the tokens; web fetch is free.
WEB_SEARCH_PRICE = 0.01


def model_from_env(env_var: str, default: str) -> str:
    """The model named in ``env_var``, or ``default``."""
    return os.getenv(env_var, "").strip() or default


def fallback_options(model: str) -> dict:
    """Request arguments that turn on the server-side fallback, if the model has one."""
    if model in MODELS_WITH_FALLBACK:
        return {"betas": [FALLBACK_BETA], "fallbacks": "default"}
    return {}


def response_cost(response, model: str) -> float:
    """
    USD cost of one API response, from its reported usage.

    If a fallback model answered, ``response.model`` names it and its
    prices are used. Unknown models are priced like the requested one.
    Web searches the response ran are added.
    """
    usage = getattr(response, "usage", None)
    if usage is None:
        return 0.0

    input_tokens = getattr(usage, "input_tokens", 0) or 0
    output_tokens = getattr(usage, "output_tokens", 0) or 0
    cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
    cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
    server_tools = getattr(usage, "server_tool_use", None)
    web_searches = getattr(server_tools, "web_search_requests", 0) or 0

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
    ) / 1_000_000 + web_searches * WEB_SEARCH_PRICE


def is_configured() -> bool:
    """True if an Anthropic API key is set for this server."""
    return bool(os.getenv("ANTHROPIC_API_KEY"))


def create_client(timeout_seconds: float) -> anthropic.Anthropic:
    """A client that reads ANTHROPIC_API_KEY from the environment."""
    return anthropic.Anthropic(timeout=timeout_seconds, max_retries=1)
