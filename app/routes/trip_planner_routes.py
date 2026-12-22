"""
Endpoints of the trip planning agent (``/trip-planner``).

A turn can take a few minutes, because the agent researches the web. The
database transaction is closed while Claude works, so no connection is held.
"""

from flask import Blueprint, current_app, jsonify, request

from app.routes.db_util import save_ai_usage
from app.routes.route_protection import token_required
from app.services import ai_models, ai_usage_service, trip_planner_service
from app.services.errors import NotFoundError
from app.services.trip_import_service import DraftRejected
from app.services.trip_planner_service import PlannerUnavailable, PlanningFailed
from db import db

trip_planner_bp = Blueprint('trip-planner', __name__)


def _read_turn_request():
    """The message and the model from the body; raises ``ValueError`` for invalid input."""
    body = request.get_json(silent=True) or {}
    message = trip_planner_service.clean_message(body.get('message'))
    tier = ai_models.parse_tier(body.get('modelTier'))
    model = (
        ai_models.model_for(ai_usage_service.TRIP_PLANNER, tier)
        or trip_planner_service.configured_model()
    )
    return message, model


def _run_turn(current_user, messages, message, model):
    """
    Runs one agent turn; returns ``(result, None)`` or ``(None, error response)``.

    A failed turn that reached Claude is still recorded as a cost.
    """
    try:
        return trip_planner_service.run_turn(current_user, messages, message, model=model), None
    except PlannerUnavailable as error:
        return None, (jsonify({'error': str(error)}), 503)
    except PlanningFailed as error:
        current_app.logger.warning("Trip planner turn failed: %s", error, exc_info=True)
        if error.cost_usd > 0:
            save_ai_usage(current_user, ai_usage_service.TRIP_PLANNER, model, error.cost_usd)
        return None, (jsonify({'error': str(error), 'costUsd': error.cost_usd}), 502)
    except Exception:
        current_app.logger.exception("Unexpected error in a trip planner turn")
        db.session.rollback()
        return None, (jsonify({'error': 'Internal server error'}), 500)


def _turn_response(plan, result, status):
    return jsonify({
        'plan': trip_planner_service.plan_to_dict(plan),
        'reply': result.reply,
        'costUsd': result.cost_usd,
        'model': result.model,
    }), status


@trip_planner_bp.route('/plans', methods=['POST'])
@token_required
def create_plan(current_user):
    """
    Starts a chat with the planner. Body: ``{"message": "...", "modelTier": ...}``.

    The plan is saved only if the first turn succeeds.
    """
    try:
        message, model = _read_turn_request()
    except ValueError as error:
        return jsonify({'error': str(error)}), 400

    result, error_response = _run_turn(current_user, [], message, model)
    if error_response:
        return error_response

    save_ai_usage(current_user, ai_usage_service.TRIP_PLANNER, result.model, result.cost_usd)
    try:
        plan = trip_planner_service.create_plan(current_user, message, result)
        db.session.commit()
    except Exception:
        current_app.logger.exception("Could not save the trip plan")
        db.session.rollback()
        return jsonify({'error': 'Internal server error', 'costUsd': result.cost_usd}), 500
    return _turn_response(plan, result, 201)


@trip_planner_bp.route('/plans/<int:planId>/messages', methods=['POST'])
@token_required
def send_message(current_user, planId):
    """Continues the chat. Body: ``{"message": "...", "modelTier": ...}``."""
    try:
        message, model = _read_turn_request()
    except ValueError as error:
        return jsonify({'error': str(error)}), 400

    try:
        plan = trip_planner_service.get_plan(current_user, planId)
        if plan.status == trip_planner_service.IMPORTED:
            return jsonify({'error': 'This plan was already imported; start a new one.'}), 409
        messages = list(plan.messages)
        # No connection is held while the agent works
        db.session.rollback()
    except NotFoundError as error:
        return jsonify({'error': str(error)}), 404
    except Exception:
        current_app.logger.exception("Unexpected error in send_message")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500

    result, error_response = _run_turn(current_user, messages, message, model)
    if error_response:
        return error_response

    save_ai_usage(current_user, ai_usage_service.TRIP_PLANNER, result.model, result.cost_usd)
    try:
        plan = trip_planner_service.get_plan(current_user, planId)
        trip_planner_service.add_turn(plan, message, result)
        db.session.commit()
    except NotFoundError as error:
        # Deleted while the agent worked
        return jsonify({'error': str(error)}), 404
    except Exception:
        current_app.logger.exception("Could not save the trip plan turn")
        db.session.rollback()
        return jsonify({'error': 'Internal server error', 'costUsd': result.cost_usd}), 500
    return _turn_response(plan, result, 200)


@trip_planner_bp.route('/plans', methods=['GET'])
@token_required
def list_plans(current_user):
    """The user's plans without their chats, most recently changed first."""
    try:
        plans = trip_planner_service.list_plans(current_user)
        return jsonify({'plans': [trip_planner_service.plan_summary(plan) for plan in plans]}), 200
    except Exception:
        current_app.logger.exception("Unexpected error in list_plans")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500


@trip_planner_bp.route('/plans/<int:planId>', methods=['GET'])
@token_required
def get_plan(current_user, planId):
    """One plan with its chat and draft."""
    try:
        plan = trip_planner_service.get_plan(current_user, planId)
        return jsonify({'plan': trip_planner_service.plan_to_dict(plan)}), 200
    except NotFoundError as error:
        return jsonify({'error': str(error)}), 404
    except Exception:
        current_app.logger.exception("Unexpected error in get_plan")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500


@trip_planner_bp.route('/plans/<int:planId>/import', methods=['POST'])
@token_required
def import_plan(current_user, planId):
    """Creates the journey from the plan's draft, in one transaction."""
    try:
        plan = trip_planner_service.get_plan(current_user, planId)
        if plan.status == trip_planner_service.IMPORTED:
            return jsonify({'error': 'This plan was already imported.'}), 409
        journey = trip_planner_service.import_plan(current_user, plan)
        db.session.commit()
        return jsonify({'journeyId': journey.id}), 201
    except NotFoundError as error:
        return jsonify({'error': str(error)}), 404
    except DraftRejected as error:
        db.session.rollback()
        return jsonify({'errors': error.errors}), 400
    except Exception:
        current_app.logger.exception("Unexpected error in import_plan")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500


@trip_planner_bp.route('/plans/<int:planId>', methods=['DELETE'])
@token_required
def delete_plan(current_user, planId):
    """Deletes the chat; an imported journey stays."""
    try:
        plan = trip_planner_service.get_plan(current_user, planId)
        db.session.delete(plan)
        db.session.commit()
        return '', 204
    except NotFoundError as error:
        return jsonify({'error': str(error)}), 404
    except Exception:
        current_app.logger.exception("Unexpected error in delete_plan")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500
