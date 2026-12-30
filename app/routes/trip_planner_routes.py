"""
Endpoints of the trip planning agent (``/trip-planner``).

A turn can take several minutes, because the agent researches the web. So
it runs in a background thread: sending a message answers right away with
``202`` and the plan, whose ``turn`` is ``running``. The app then polls
``GET /plans/<id>``, which shows the turn's steps as they happen, until the
turn is gone (the answer is in the chat) or ``failed``. A connection the app
loses meanwhile (screen off, app in the background) does not stop the turn.

A plan can also edit an existing journey: started with a ``journeyId``,
the agent writes the changed journey, the app shows the ``changes`` and
``POST /plans/<id>/apply`` writes them into the journey.

No database transaction stays open while Claude works.
"""

import threading

from flask import Blueprint, current_app, jsonify, request

from app.routes.db_util import save_ai_usage
from app.routes.resource_access import get_user_journey
from app.routes.route_protection import token_required
from app.services import ai_models, ai_usage_service, trip_planner_service
from app.services.errors import NotFoundError
from app.services.trip_edit_service import JourneyChanged
from app.services.trip_import_service import DraftRejected
from app.services.trip_planner_service import PlannerUnavailable, PlanningFailed
from db import db

trip_planner_bp = Blueprint('trip-planner', __name__)


def _read_turn_request():
    """The message and the model from the body; raises ``ValueError`` for invalid input."""
    body = request.get_json(silent=True) or {}
    message = trip_planner_service.clean_message(body.get('message'))
    model = ai_models.parse_model(body.get('model')) or trip_planner_service.configured_model()
    return message, model


def _start_in_background(work, *args):
    """Runs ``work(*args)`` in its own thread; the tests replace this to run it inline."""
    thread = threading.Thread(target=work, args=args, name='trip-planner-turn', daemon=True)
    thread.start()
    return thread


def _fail(user_id, plan_id, error, cost_usd):
    """Records a failed turn on the plan, if it still exists."""
    try:
        plan = trip_planner_service.get_plan(user_id, plan_id)
        trip_planner_service.fail_turn(plan, error, cost_usd)
        db.session.commit()
    except NotFoundError:
        db.session.rollback()
    except Exception:
        current_app.logger.exception("Could not record the failed trip planner turn")
        db.session.rollback()


def _work_on_turn(app, user_id, plan_id, messages, message, model, prompt, edit):
    """
    The background part of a turn: lets the agent work, then saves its answer.

    ``prompt`` is what Claude gets (the message, maybe with a note from the
    app), ``message`` what the chat shows. Runs in its own app context, so it
    has its own database session. A failed turn that reached Claude is still
    recorded as a cost.
    """
    with app.app_context():
        progress = trip_planner_service.TurnProgress(plan_id)
        try:
            result = trip_planner_service.run_turn(
                user_id, messages, prompt, model=model, progress=progress, edit=edit,
            )
        except (PlannerUnavailable, PlanningFailed) as error:
            current_app.logger.warning("Trip planner turn failed: %s", error, exc_info=True)
            cost = getattr(error, 'cost_usd', 0.0)
            if cost > 0:
                save_ai_usage(user_id, ai_usage_service.TRIP_PLANNER, model, cost)
            _fail(user_id, plan_id, str(error), cost)
            return
        except Exception:
            current_app.logger.exception("Unexpected error in a trip planner turn")
            db.session.rollback()
            if progress.total > 0:
                save_ai_usage(user_id, ai_usage_service.TRIP_PLANNER, model, progress.total)
            _fail(user_id, plan_id, 'Internal server error', progress.total)
            return

        save_ai_usage(user_id, ai_usage_service.TRIP_PLANNER, result.model, result.cost_usd)
        try:
            plan = trip_planner_service.get_plan(user_id, plan_id)
            trip_planner_service.add_turn(plan, message, result)
            db.session.commit()
        except NotFoundError:
            # Deleted while the agent worked
            db.session.rollback()
        except Exception:
            current_app.logger.exception("Could not save the trip plan turn")
            db.session.rollback()
            _fail(user_id, plan_id, 'Could not save the answer.', result.cost_usd)


def _begin(current_user, plan, messages, message, model, status, prompt=None):
    """Marks the turn as running, starts it and answers with the plan."""
    trip_planner_service.begin_turn(plan, message, model)
    db.session.commit()
    plan_id = plan.id
    edit = trip_planner_service.edit_target(plan)
    # Built before the thread starts, so the answer always shows the turn as running
    body = jsonify({'plan': trip_planner_service.plan_to_dict(plan)})
    # No connection is held while the agent works
    db.session.rollback()
    _start_in_background(
        _work_on_turn, current_app._get_current_object(), current_user, plan_id, messages, message, model,
        prompt or message, edit,
    )
    return body, status


@trip_planner_bp.route('/plans', methods=['POST'])
@token_required
def create_plan(current_user):
    """
    Starts a chat with the planner. Body: ``{"message": "...", "model": ...,
    "journeyId": ...}``; with ``journeyId`` the planner edits that journey.

    Answers ``202`` with the new plan; its first turn runs in the background.
    ``409`` for a journey that has already started.
    """
    try:
        message, model = _read_turn_request()
        journey_id = (request.get_json(silent=True) or {}).get('journeyId')
        if journey_id is not None and (not isinstance(journey_id, int) or isinstance(journey_id, bool)):
            raise ValueError('journeyId must be a number.')
        trip_planner_service.ensure_available(model)
    except ValueError as error:
        return jsonify({'error': str(error)}), 400
    except PlannerUnavailable as error:
        return jsonify({'error': str(error)}), 503

    try:
        if journey_id is None:
            plan = trip_planner_service.create_plan(current_user, message)
        else:
            journey = get_user_journey(current_user, journey_id)
            if journey is None:
                return jsonify({'error': 'Journey not found'}), 404
            if trip_planner_service.has_started(journey):
                return jsonify({'error': 'Only journeys that have not started yet can be edited with the planner.'}), 409
            plan = trip_planner_service.create_edit_plan(current_user, journey, message)
        return _begin(current_user, plan, [], message, model, 202)
    except Exception:
        current_app.logger.exception("Could not start the trip plan")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500


@trip_planner_bp.route('/plans/<int:planId>/messages', methods=['POST'])
@token_required
def send_message(current_user, planId):
    """
    Continues the chat. Body: ``{"message": "...", "model": ...}``.

    Answers ``202`` with the plan; the turn runs in the background. ``409``
    while another turn is running or after the import.
    """
    try:
        message, model = _read_turn_request()
        trip_planner_service.ensure_available(model)
    except ValueError as error:
        return jsonify({'error': str(error)}), 400
    except PlannerUnavailable as error:
        return jsonify({'error': str(error)}), 503

    try:
        plan = trip_planner_service.get_plan(current_user, planId)
        if trip_planner_service.is_closed(plan):
            return jsonify({'error': 'This plan is already in your journey; start a new one.'}), 409
        if trip_planner_service.is_working(plan):
            return jsonify({'error': 'The planner is still working on your last message.'}), 409
        prompt = message
        if trip_planner_service.is_edit(plan) and trip_planner_service.refresh_base(plan):
            prompt = f"{message}\n\n{trip_planner_service.JOURNEY_CHANGED_NOTE}"
        return _begin(current_user, plan, list(plan.messages), message, model, 202, prompt)
    except NotFoundError as error:
        return jsonify({'error': str(error)}), 404
    except Exception:
        current_app.logger.exception("Unexpected error in send_message")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500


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
    """One plan with its chat, draft and the turn in progress; the app polls it during a turn."""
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
        if trip_planner_service.is_edit(plan):
            return jsonify({'error': 'This plan changes an existing journey; apply it instead.'}), 409
        if plan.status == trip_planner_service.IMPORTED:
            return jsonify({'error': 'This plan was already imported.'}), 409
        if trip_planner_service.is_working(plan):
            return jsonify({'error': 'Wait until the planner has finished.'}), 409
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


@trip_planner_bp.route('/plans/<int:planId>/apply', methods=['POST'])
@token_required
def apply_plan(current_user, planId):
    """
    Writes the changes of an edit plan into its journey, in one transaction.

    ``409`` if the plan is not an edit, is already applied, the planner is
    working, the journey has started, was deleted or was changed in the app
    since the planner read it (then a new message lets the planner read it
    again); ``400`` with ``errors`` if the changes cannot be applied.
    """
    try:
        plan = trip_planner_service.get_plan(current_user, planId)
        if not trip_planner_service.is_edit(plan):
            return jsonify({'error': 'This plan plans a new journey; import it instead.'}), 409
        if plan.status == trip_planner_service.APPLIED:
            return jsonify({'error': 'These changes are already in your journey.'}), 409
        if trip_planner_service.is_working(plan):
            return jsonify({'error': 'Wait until the planner has finished.'}), 409
        journey = get_user_journey(current_user, plan.journey_id) if plan.journey_id else None
        if journey is None:
            return jsonify({'error': 'The journey of this plan no longer exists.'}), 409
        if trip_planner_service.has_started(journey):
            return jsonify({'error': 'The journey has started; change it in the app.'}), 409
        journey = trip_planner_service.apply_plan(current_user, plan)
        db.session.commit()
        return jsonify({'journeyId': journey.id}), 200
    except NotFoundError as error:
        db.session.rollback()
        return jsonify({'error': str(error)}), 404
    except JourneyChanged:
        db.session.rollback()
        return jsonify({'error': (
            'The journey was changed in the app since the planner read it. '
            'Send the planner a message, it will read the journey again.'
        )}), 409
    except DraftRejected as error:
        db.session.rollback()
        return jsonify({'errors': error.errors}), 400
    except Exception:
        current_app.logger.exception("Unexpected error in apply_plan")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500


@trip_planner_bp.route('/plans/<int:planId>', methods=['DELETE'])
@token_required
def delete_plan(current_user, planId):
    """Deletes the chat; an imported journey stays. A running turn finishes without saving."""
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
