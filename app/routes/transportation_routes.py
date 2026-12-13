from flask import Blueprint, current_app, jsonify, request

from app.models import Costs, Transportation
from app.routes.db_util import serialize_transportation
from app.routes.resource_access import get_user_stage, get_user_transportation
from app.routes.route_protection import token_required
from app.routes.util import calculate_journey_costs, parseDateTime
from app.validation.transportation_validation import TransportationValidation
from db import db

transportation_bp = Blueprint('transportation', __name__)


def _transportation_values(data):
    """Extracts the transportation columns from the form data."""
    return {
        'type': data['type']['value'],
        'start_time': parseDateTime(data['start_time']['value']),
        'arrival_time': parseDateTime(data['arrival_time']['value']),
        # Line breaks would break the single-line display in the app
        'place_of_departure': data['place_of_departure']['value'].replace('\n', ' ').replace('\r', ' '),
        'departure_latitude': data.get('departure_latitude', {}).get('value', None),
        'departure_longitude': data.get('departure_longitude', {}).get('value', None),
        'place_of_arrival': data['place_of_arrival']['value'].replace('\n', ' ').replace('\r', ' '),
        'arrival_latitude': data.get('arrival_latitude', {}).get('value', None),
        'arrival_longitude': data.get('arrival_longitude', {}).get('value', None),
        'transportation_costs': data['transportation_costs']['value'],
        'link': data['link']['value'],
    }


def _recalculate_journey_costs(journey_id):
    journey_costs = db.session.execute(db.select(Costs).filter_by(journey_id=journey_id)).scalars().first()
    calculate_journey_costs(journey_costs)


@transportation_bp.route('/create-transportation/<int:stageId>', methods=['POST'])
@token_required
def create_transportation(current_user, stageId):
    """Adds a transportation (an arrival at the stage); a stage can have several."""
    stage = get_user_stage(current_user, stageId)
    if stage is None:
        return jsonify({'error': 'Stage not found'}), 404

    try:
        transportation = request.get_json()
        form_values, is_valid = TransportationValidation.validate_transportation(transportation)
        if not is_valid:
            return jsonify({'transportationFormValues': form_values}), 400

        new_transportation = Transportation(stage_id=stageId, **_transportation_values(transportation))
        db.session.add(new_transportation)
        db.session.flush()

        _recalculate_journey_costs(stage.journey_id)
        db.session.commit()
        return jsonify({
            'transportation': serialize_transportation(new_transportation),
            'backendJourneyId': stage.journey_id,
        }), 201
    except Exception:
        current_app.logger.exception("Unexpected error in create_transportation")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500


@transportation_bp.route('/update-transportation/<int:stageId>/<int:transportationId>', methods=['POST'])
@token_required
def update_transportation(current_user, stageId, transportationId):
    old_transportation = get_user_transportation(current_user, transportationId, stage_id=stageId)
    if old_transportation is None:
        return jsonify({'error': 'Transportation not found'}), 404

    try:
        transportation = request.get_json()
        form_values, is_valid = TransportationValidation.validate_transportation(transportation)
        if not is_valid:
            return jsonify({'transportationFormValues': form_values}), 400

        for column, value in _transportation_values(transportation).items():
            setattr(old_transportation, column, value)
        db.session.flush()

        journey_id = old_transportation.stage.journey_id
        _recalculate_journey_costs(journey_id)
        db.session.commit()
        return jsonify({
            'transportation': serialize_transportation(old_transportation),
            'backendJourneyId': journey_id,
        }), 200
    except Exception:
        current_app.logger.exception("Unexpected error in update_transportation")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500


@transportation_bp.route('/delete-transportation/<int:transportationId>', methods=['DELETE'])
@token_required
def delete_transportation(current_user, transportationId):
    transportation = get_user_transportation(current_user, transportationId)
    if transportation is None:
        return jsonify({'error': 'Transportation not found'}), 404

    try:
        journey_id = transportation.stage.journey_id
        db.session.delete(transportation)
        db.session.flush()

        _recalculate_journey_costs(journey_id)
        db.session.commit()
        return jsonify({'backendJourneyId': journey_id}), 200
    except Exception:
        current_app.logger.exception("Unexpected error in delete_transportation")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500
