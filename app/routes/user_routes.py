from flask import Blueprint, current_app, jsonify, request

from app.routes.route_protection import token_required
from app.routes.util import calculate_time_zone_offset, get_local_currency
from app.services import ai_models, ai_usage_service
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
    """The Claude models behind the cheap and premium choice of every AI feature."""
    return jsonify({'models': ai_models.catalog()}), 200
