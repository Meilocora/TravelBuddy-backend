from flask import Blueprint, current_app, jsonify, request

from app.routes.route_protection import token_required
from app.routes.util import calculate_time_zone_offset, get_local_currency
from app.services import (
    ai_models,
    ai_usage_service,
    journey_analysis_service,
    place_suggestion_service,
    trip_planner_service,
)
from db import db

user_bp = Blueprint('user', __name__)

@user_bp.route('/get-user-data', methods=['GET'])
@token_required
def get_user_data(current_user):
    latitude = request.args.get('latitude', type=float)
    longitude = request.args.get('longitude', type=float)

    currencyInfo = {'code': 'EUR', 'name': 'Euro', 'symbol': '€', 'conversion_rate': 1.0}
    user_time_zone_offset = 0
    
    if latitude is None or longitude is None:
        user_time_zone_offset = 0
    else:
        try:
            user_time_zone_offset =  calculate_time_zone_offset(latitude, longitude)
            currencyInfo = get_local_currency(latitude, longitude)
        except Exception:
            current_app.logger.exception("Unexpected error in get_user_data")
            # Failed to determine user location data, returning default values
            # return jsonify({'error': 'Failed to determine user location data'}), 500
            return jsonify({'userId' : current_user, 'offset': user_time_zone_offset, 'localCurrency': currencyInfo}), 200
    return jsonify({'userId' : current_user, 'offset': user_time_zone_offset, 'localCurrency': currencyInfo}), 200


@user_bp.route('/ai-costs', methods=['GET'])
@token_required
def get_ai_costs(current_user):
    """What the user's AI requests have cost: in total and per feature (USD)."""
    try:
        return jsonify(ai_usage_service.summary(current_user)), 200
    except Exception:
        current_app.logger.exception("Unexpected error in get_ai_costs")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500


@user_bp.route('/ai-models', methods=['GET'])
@token_required
def get_ai_models(current_user):
    """The Claude models the user can choose, with rough costs per AI feature."""
    defaults = {
        ai_usage_service.PLACE_SUGGESTIONS: place_suggestion_service.configured_model(),
        ai_usage_service.JOURNEY_ANALYSIS: journey_analysis_service.configured_model(),
        ai_usage_service.TRIP_PLANNER: trip_planner_service.configured_model(),
    }
    recent_costs = {
        feature: ai_usage_service.recent_costs(feature, ai_models.CALIBRATION_REQUESTS)
        for feature in defaults
    }
    return jsonify(ai_models.catalog(defaults, recent_costs)), 200
