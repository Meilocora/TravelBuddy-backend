from flask import Blueprint, current_app, jsonify, request

from app.routes.route_protection import token_required
from app.routes.util import calculate_time_zone_offset, get_local_currency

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
