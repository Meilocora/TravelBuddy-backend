
from datetime import date

from flask import Blueprint, current_app, jsonify, request

from app.models import Costs, Spendings, Stage
from app.routes.db_util import fetch_journeys, save_ai_usage
from app.routes.resource_access import get_user_journey
from app.routes.route_protection import token_required
from app.routes.util import formatDateToString
from app.services import (
    ai_models,
    ai_usage_service,
    journey_analysis_service,
    journey_service,
    trip_import_service,
)
from app.services.errors import NotFoundError, ValidationFailed
from app.services.journey_analysis_service import AnalysisFailed, AnalysisUnavailable
from app.services.trip_import_service import DraftRejected
from db import db

journey_bp = Blueprint('journey', __name__)

@journey_bp.route('/get-stages-data', methods=['GET'])
@token_required
def get_stages_data(current_user):
    journeys_list = fetch_journeys(current_user=current_user)
        
    if not isinstance(journeys_list, Exception):   
        return jsonify({'journeys': journeys_list}), 200
    else:
        return jsonify({'error': str(journeys_list)}), 500
        
    
@journey_bp.route('/create-journey', methods=['POST'])
@token_required
def create_journey(current_user):
    try:
        journey = request.get_json()
    except Exception:
        current_app.logger.exception("Unexpected error in create_journey")
        return jsonify({'error': 'Unknown error'}), 400

    try:
        new_journey = journey_service.create_journey(current_user, journey)
        db.session.commit()
    except ValidationFailed as error:
        db.session.rollback()
        return jsonify({'journeyFormValues': error.form_values}), 400
    except Exception:
        current_app.logger.exception("Unexpected error in create_journey")
        db.session.rollback()
        return jsonify({
            "error": "Internal server error"
        }), 500

    # build response journey object for the frontend
    costs = new_journey.costs
    response_journey = {'id': new_journey.id,
            'name': new_journey.name,
            'description': new_journey.description,
            'costs': {
                'budget': costs.budget,
                'spent_money': costs.spent_money,
                'money_exceeded': costs.money_exceeded,
            },
            'scheduled_start_time': formatDateToString(new_journey.scheduled_start_time),
            'scheduled_end_time': formatDateToString(new_journey.scheduled_end_time),
            'duration_days': new_journey.duration_days,
            'countries': new_journey.countries,
            'stagesIds': []}
    
    return jsonify({'journey': response_journey}), 201
    
    
@journey_bp.route('/update-journey/<int:journeyId>', methods=['POST'])
@token_required
def update_journey(current_user, journeyId):
    try:
        journey = request.get_json()
        updated_journey = journey_service.update_journey(current_user, journeyId, journey)
        db.session.commit()
    except NotFoundError as error:
        db.session.rollback()
        return jsonify({'error': str(error)}), 404
    except ValidationFailed as error:
        db.session.rollback()
        # The frontend expects invalid form values with status 200 on update
        return jsonify({'journeyFormValues': error.form_values}), 200
    except Exception:
        current_app.logger.exception("Unexpected error in update_journey")
        db.session.rollback()
        return jsonify({
            "error": "Internal server error"
        }), 500

    duration_days = int(journey['duration_days']['value'])

    stages_ids = db.session.execute(
        db.select(Stage.id).filter_by(journey_id=journeyId).order_by(Stage.position)
    ).scalars().all()
    journey_spendings = db.session.execute(
        db.select(Spendings).join(Costs).filter(Costs.journey_id == journeyId)
    ).scalars().all()
        
    response_journey = {'id': journeyId,
            'name': journey['name']['value'],
            'description': journey['description']['value'],
            'costs': {
                'budget': journey['budget']['value'],
                'spent_money': updated_journey.costs.spent_money,
                'money_exceeded': updated_journey.costs.money_exceeded,
            },
            'scheduled_start_time': journey['scheduled_start_time']['value'],
            'scheduled_end_time': formatDateToString(updated_journey.scheduled_end_time),
            'duration_days': duration_days,
            'countries': journey['countries']['value'],
            'stagesIds': stages_ids}
    
    if journey_spendings:
        response_journey['costs']['spendings'] = [{'id': spending.id, 'name': spending.name, 'amount': spending.amount, 'date': formatDateToString(spending.date), 'category': spending.category} for spending in journey_spendings]
    
    return jsonify({'journey': response_journey}), 200
        
    
@journey_bp.route('/delete-journey/<int:journeyId>', methods=['DELETE'])
@token_required
def delete_journey(current_user, journeyId):
    try:
        journey_service.delete_journey(current_user, journeyId)
        db.session.commit()
        return '', 200
    except NotFoundError as error:
        db.session.rollback()
        return jsonify({'error': str(error)}), 404
    except Exception:
        current_app.logger.exception("Unexpected error in delete_journey")
        db.session.rollback()
        return jsonify({
            "error": "Internal server error"
        }), 500


@journey_bp.route('/analyze-journey/<int:journeyId>', methods=['POST'])
@token_required
def analyze_journey(current_user, journeyId):
    """
    AI review of the journey's route and schedule.

    Returns a summary and findings (problems and suggestions) and saves them
    as a report (see ``get_analyses``). The journey itself is not changed; the
    response includes the cost in USD (``costUsd``), also on failure.
    Body (optional): ``{"modelTier": "cheap" | "premium"}``.
    """
    try:
        tier = ai_models.parse_tier((request.get_json(silent=True) or {}).get('modelTier'))
    except ai_models.InvalidTier as error:
        return jsonify({'error': str(error)}), 400
    model = (
        ai_models.model_for(ai_usage_service.JOURNEY_ANALYSIS, tier)
        or journey_analysis_service.configured_model()
    )

    try:
        journey = get_user_journey(current_user, journeyId)
        if journey is None:
            return jsonify({'error': 'Journey not found'}), 404
        if not journey.stages:
            return jsonify({'error': 'Add stages to the journey before analysing it.'}), 400

        overview = journey_analysis_service.journey_overview(journey)
        stage_ids = journey_analysis_service.stage_ids_by_title(journey)
        # End the read transaction so no database connection is held
        # while Claude works, which can take a minute.
        db.session.rollback()
    except Exception:
        current_app.logger.exception("Unexpected error in analyze_journey")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500

    try:
        result = journey_analysis_service.analyze_journey(overview, date.today(), model=model)
    except AnalysisUnavailable as error:
        return jsonify({'error': str(error)}), 503
    except AnalysisFailed as error:
        current_app.logger.warning("AI journey analysis failed: %s", error, exc_info=True)
        if error.cost_usd > 0:
            # A failed attempt that reached Claude was still paid for
            save_ai_usage(
                current_user,
                ai_usage_service.JOURNEY_ANALYSIS,
                model,
                error.cost_usd,
            )
        return jsonify({'error': str(error), 'costUsd': error.cost_usd}), 502
    except Exception:
        current_app.logger.exception("Unexpected error in analyze_journey")
        return jsonify({'error': 'Internal server error'}), 500

    save_ai_usage(current_user, ai_usage_service.JOURNEY_ANALYSIS, result.model, result.cost_usd)
    current_app.logger.info(
        "AI journey analysis: %d findings, %s, $%.4f",
        len(result.findings),
        result.model,
        result.cost_usd,
    )
    result.findings = journey_analysis_service.add_stage_ids(result.findings, stage_ids)

    try:
        analysis = journey_analysis_service.save_analysis(journeyId, result)
        db.session.commit()
        return jsonify(journey_analysis_service.analysis_to_dict(analysis)), 200
    except Exception:
        # The report is already paid for, so the user gets it even if it
        # could not be saved (e.g. the journey was deleted meanwhile).
        current_app.logger.exception("Could not save the journey analysis")
        db.session.rollback()
        return jsonify({
            'summary': result.summary,
            'findings': result.findings,
            'costUsd': result.cost_usd,
            'model': result.model,
        }), 200


@journey_bp.route('/get-analyses/<int:journeyId>', methods=['GET'])
@token_required
def get_analyses(current_user, journeyId):
    """The saved AI reports of a journey, newest first. Costs nothing."""
    try:
        if get_user_journey(current_user, journeyId) is None:
            return jsonify({'error': 'Journey not found'}), 404
        analyses = journey_analysis_service.saved_analyses(journeyId)
        return jsonify({
            'analyses': [journey_analysis_service.analysis_to_dict(analysis) for analysis in analyses],
        }), 200
    except Exception:
        current_app.logger.exception("Unexpected error in get_analyses")
        return jsonify({'error': 'Internal server error'}), 500


@journey_bp.route('/import-draft', methods=['POST'])
@token_required
def import_draft(current_user):
    """
    Creates a journey with all its parts from a trip draft, in one transaction.

    With ``?dryRun=true`` the draft is only checked and nothing is saved.
    Errors of all parts are returned together as ``errors``.
    """
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({'errors': [{'location': '', 'messages': ['Expected a JSON object']}]}), 400

    try:
        journey = trip_import_service.import_draft(current_user, payload)
        if request.args.get('dryRun') == 'true':
            db.session.rollback()
            return jsonify({'valid': True}), 200
        db.session.commit()
        return jsonify({'journeyId': journey.id}), 201
    except DraftRejected as error:
        db.session.rollback()
        return jsonify({'errors': error.errors}), 400
    except Exception:
        current_app.logger.exception("Unexpected error in import_draft")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500
