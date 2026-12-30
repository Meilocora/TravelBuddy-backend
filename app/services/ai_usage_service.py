"""
Records what the AI features cost and adds it up per user.

Every paid request to Claude is stored as an ``AiUsage`` row. See
``app.services`` for the conventions: these functions only flush, the
caller commits.
"""

from datetime import UTC, datetime

from sqlalchemy import func

from app.models import AiUsage
from db import db

# Values of ``AiUsage.feature``
PLACE_SUGGESTIONS = "place_suggestions"
JOURNEY_ANALYSIS = "journey_analysis"
TRIP_PLANNER = "trip_planner"


def record(user_id: int, feature: str, model: str, cost_usd: float) -> AiUsage:
    """Adds one AI request to the user's usage and returns it."""
    usage = AiUsage(
        user_id=user_id,
        feature=feature,
        model=model,
        cost_usd=cost_usd,
        created_at=datetime.now(UTC).replace(tzinfo=None),
    )
    db.session.add(usage)
    db.session.flush()
    return usage


def summary(user_id: int) -> dict:
    """
    Totals of the user's AI requests: overall and per feature.

    ``{"totalUsd": 0.42, "requests": 12,
       "byFeature": {"place_suggestions": {"totalUsd": 0.42, "requests": 12}}}``
    """
    rows = db.session.execute(
        db.select(AiUsage.feature, func.count(AiUsage.id), func.sum(AiUsage.cost_usd))
        .where(AiUsage.user_id == user_id)
        .group_by(AiUsage.feature)
    ).all()

    by_feature = {
        feature: {"totalUsd": round(total or 0.0, 6), "requests": count}
        for feature, count, total in rows
    }
    return {
        "totalUsd": round(sum(item["totalUsd"] for item in by_feature.values()), 6),
        "requests": sum(item["requests"] for item in by_feature.values()),
        "byFeature": by_feature,
    }


def recent_costs(feature: str, limit: int) -> list[tuple[str, float]]:
    """
    ``(model, cost_usd)`` of the latest ``limit`` paid requests of ``feature``,
    newest first, over all users. Used to calibrate the cost estimates.
    """
    rows = db.session.execute(
        db.select(AiUsage.model, AiUsage.cost_usd)
        .where(AiUsage.feature == feature, AiUsage.cost_usd > 0)
        .order_by(AiUsage.created_at.desc(), AiUsage.id.desc())
        .limit(limit)
    ).all()
    return [(model, cost) for model, cost in rows]
