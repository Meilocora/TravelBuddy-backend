
from flask import Blueprint, current_app, jsonify, request

from app.models import Costs, Spendings, Stage
from app.routes.db_util import fetch_journeys
from app.routes.route_protection import token_required
from app.routes.util import formatDateToString
from app.services import journey_service
from app.services.errors import NotFoundError, ValidationFailed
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
