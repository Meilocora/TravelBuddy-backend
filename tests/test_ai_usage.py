"""
Tests for recording and adding up what the AI features cost.

``ai_usage_service`` stores one row per paid AI request. The place
suggestion route saves one after every request that reached Claude, and
``GET /user/ai-costs`` returns the totals for the profile stats.
"""

import pytest

from app.models import AiUsage, User
from app.services import ai_usage_service, place_suggestion_service
from app.services.place_suggestion_service import SuggestionResult, SuggestionsFailed
from db import db

SUGGEST_ROUTE = "/place-to-visit/suggest-places"
COSTS_ROUTE = "/user/ai-costs"


def _make_user(name):
    user = User(username=name, email=f"{name}@example.com", password="x")
    db.session.add(user)
    db.session.commit()
    return user.id


def _usages():
    return db.session.execute(db.select(AiUsage)).scalars().all()


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


def test_summary_without_usage_is_zero(app):
    user_id = _make_user("alice")

    assert ai_usage_service.summary(user_id) == {"totalUsd": 0, "requests": 0, "byFeature": {}}


def test_summary_adds_up_per_feature_and_ignores_other_users(app):
    alice = _make_user("alice")
    bob = _make_user("bob")
    ai_usage_service.record(alice, "place_suggestions", "claude-haiku-5-5", 0.004)
    ai_usage_service.record(alice, "place_suggestions", "claude-haiku-5-5", 0.006)
    ai_usage_service.record(alice, "journey_analysis", "claude-sonnet-5-5", 0.08)
    ai_usage_service.record(bob, "place_suggestions", "claude-haiku-5-5", 5.0)
    db.session.commit()

    summary = ai_usage_service.summary(alice)

    assert summary["requests"] == 3
    assert summary["totalUsd"] == pytest.approx(0.09)
    assert summary["byFeature"]["place_suggestions"] == {"totalUsd": pytest.approx(0.01), "requests": 2}
    assert summary["byFeature"]["journey_analysis"] == {"totalUsd": pytest.approx(0.08), "requests": 1}


def test_record_stores_feature_model_cost_and_time(app):
    user_id = _make_user("alice")

    usage = ai_usage_service.record(user_id, "place_suggestions", "claude-haiku-5-5", 0.01)

    assert usage.id is not None
    assert (usage.feature, usage.model, usage.cost_usd) == ("place_suggestions", "claude-haiku-5-5", 0.01)
    assert usage.created_at is not None


def test_deleting_a_user_deletes_their_usage(app):
    user_id = _make_user("alice")
    ai_usage_service.record(user_id, "place_suggestions", "claude-haiku-5-5", 0.01)
    db.session.commit()

    db.session.delete(db.session.get(User, user_id))
    db.session.commit()

    assert _usages() == []


# ---------------------------------------------------------------------------
# GET /user/ai-costs
# ---------------------------------------------------------------------------


def test_costs_route_returns_the_summary(client, auth_header, app):
    user_id = _make_user("alice")
    ai_usage_service.record(user_id, "place_suggestions", "claude-haiku-5-5", 0.02)
    db.session.commit()

    response = client.get(COSTS_ROUTE, headers=auth_header(user_id))

    assert response.status_code == 200
    data = response.get_json()
    assert data["requests"] == 1
    assert data["totalUsd"] == pytest.approx(0.02)


def test_costs_route_requires_login(client, app):
    assert client.get(COSTS_ROUTE).status_code == 401


# ---------------------------------------------------------------------------
# The suggestion route saves what each request cost
# ---------------------------------------------------------------------------


def _suggest(client, auth_header, data):
    return client.post(
        f"{SUGGEST_ROUTE}/{data['custom_country_id']}",
        headers=auth_header(data["user_id"]),
    )


def test_successful_suggestions_are_saved(client, auth_header, route_graph_data, monkeypatch):
    monkeypatch.setattr(
        place_suggestion_service,
        "suggest_places",
        lambda *_args, **_kwargs: SuggestionResult(suggestions=[], cost_usd=0.012, model="claude-haiku-5-5"),
    )

    response = _suggest(client, auth_header, route_graph_data)

    assert response.status_code == 200
    [usage] = _usages()
    assert usage.user_id == route_graph_data["user_id"]
    assert (usage.feature, usage.model, usage.cost_usd) == ("place_suggestions", "claude-haiku-5-5", 0.012)


@pytest.mark.parametrize(("cost", "saved"), [(0.03, 1), (0.0, 0)])
def test_failed_suggestions_are_saved_only_when_they_cost_something(
    client, auth_header, route_graph_data, monkeypatch, cost, saved
):
    # With cost 0 Claude was never reached (e.g. network error), so there
    # is nothing to count.
    def failing(*_args, **_kwargs):
        raise SuggestionsFailed("nope", cost)

    monkeypatch.setattr(place_suggestion_service, "suggest_places", failing)

    response = _suggest(client, auth_header, route_graph_data)

    assert response.status_code == 502
    assert len(_usages()) == saved


def test_a_failing_save_does_not_cost_the_answer(client, auth_header, route_graph_data, monkeypatch):
    monkeypatch.setattr(
        place_suggestion_service,
        "suggest_places",
        lambda *_args, **_kwargs: SuggestionResult(suggestions=[], cost_usd=0.012, model="claude-haiku-5-5"),
    )

    def broken_record(*_args):
        raise RuntimeError("database is gone")

    monkeypatch.setattr(ai_usage_service, "record", broken_record)

    response = _suggest(client, auth_header, route_graph_data)

    assert response.status_code == 200
    assert response.get_json()["costUsd"] == 0.012


def test_ai_models_lists_the_models_by_capability_with_costs(client, auth_header, route_graph_data, monkeypatch):
    monkeypatch.delenv("PLACE_SUGGESTIONS_MODEL", raising=False)
    monkeypatch.setenv("TRIP_PLANNER_MODEL", "claude-opus-5-5")

    response = client.get("/user/ai-models", headers=auth_header(route_graph_data["user_id"]))

    assert response.status_code == 200
    body = response.get_json()
    assert [model["id"] for model in body["models"]] == [
        "claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5",
    ]
    assert all(model["name"] and model["description"] for model in body["models"])
    features = body["features"]
    assert features["place_suggestions"]["default"] == "claude-haiku-5-5"
    assert features["trip_planner"]["default"] == "claude-opus-5-5"  # from the environment
    for feature in ("place_suggestions", "journey_analysis", "trip_planner"):
        costs = [features[feature]["estimatedCostUsd"][model["id"]] for model in body["models"]]
        # The more capable model never costs less
        assert costs == sorted(costs, reverse=True)
        assert all(cost > 0 for cost in costs)


def test_cost_estimates_match_the_known_ranges():
    """The estimates the app shows stay in line with the README."""
    from app.services import ai_models

    assert 0.005 <= ai_models.estimate_cost("place_suggestions", "claude-haiku-5-5") <= 0.02
    assert 0.03 <= ai_models.estimate_cost("journey_analysis", "claude-sonnet-5-5") <= 0.10
    assert 0.20 <= ai_models.estimate_cost("trip_planner", "claude-sonnet-5-5") <= 1.00
