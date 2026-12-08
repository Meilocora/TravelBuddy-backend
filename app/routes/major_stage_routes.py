from flask import Blueprint, jsonify, request

from app.models import Costs, Journey, MajorStage, MinorStage, Spendings, Transportation
from app.routes.db_util import recalculate_major_stage_dates
from app.routes.resource_access import get_user_major_stages_by_ids
from app.routes.route_protection import token_required
from app.routes.util import formatDateTimeToString, formatDateToString
from app.services import major_stage_service
from app.services.errors import NotFoundError, ValidationFailed
from db import db

major_stage_bp = Blueprint('major_stage', __name__)

@major_stage_bp.route('/create-major-stage/<int:journeyId>', methods=['POST'])
@token_required
def create_major_stage(current_user, journeyId):
    try:
        major_stage = request.get_json()
        new_major_stage = major_stage_service.create_major_stage(current_user, journeyId, major_stage)
        db.session.commit()
    except NotFoundError as error:
        db.session.rollback()
        return jsonify({'error': str(error)}), 404
    except ValidationFailed as error:
        db.session.rollback()
        return jsonify({'majorStageFormValues': error.form_values}), 400
    except Exception:
        db.session.rollback()
        return jsonify({
            "error": "Internal server error"
        }), 500

    # build response major stage object for the frontend
    costs = new_major_stage.costs
    response_major_stage = {'id': new_major_stage.id,
                            'title': new_major_stage.title,
                            'scheduled_start_time': formatDateToString(new_major_stage.scheduled_start_time),
                            'scheduled_end_time': formatDateToString(new_major_stage.scheduled_end_time),
                            'duration_days': new_major_stage.duration_days,
                            'additional_info': new_major_stage.additional_info,
                            'country': new_major_stage.country,
                            'position': new_major_stage.position,
                            'costs': {
                                'budget': costs.budget,
                                'spent_money': costs.spent_money,
                                'money_exceeded': costs.money_exceeded
                            },
                            'minorStagesIds': []}

    return jsonify({'majorStage': response_major_stage}), 201


@major_stage_bp.route('/update-major-stage/<int:journeyId>/<int:majorStageId>', methods=['POST'])
@token_required
def update_major_stage(current_user, journeyId, majorStageId):
    try:
        major_stage = request.get_json()
        updated_major_stage = major_stage_service.update_major_stage(current_user, journeyId, majorStageId, major_stage)
        db.session.commit()
    except NotFoundError as error:
        db.session.rollback()
        return jsonify({'error': str(error)}), 404
    except ValidationFailed as error:
        db.session.rollback()
        return jsonify({'majorStageFormValues': error.form_values}), 400
    except Exception:
        db.session.rollback()
        return jsonify({
            "error": "Internal server error"
        }), 500

    minorStagesIds = db.session.execute(
        db.select(MinorStage.id).filter_by(major_stage_id=majorStageId)
    ).scalars().all()
    major_stage_spendings = db.session.execute(db.select(Spendings).join(Costs).filter(Costs.major_stage_id == majorStageId)).scalars().all()
    transportation = db.session.execute(db.select(Transportation).filter_by(major_stage_id=majorStageId)).scalars().first()

    response_major_stage = {'id': majorStageId,
                            'title': major_stage['title']['value'],
                            'scheduled_start_time': formatDateToString(updated_major_stage.scheduled_start_time),
                            'scheduled_end_time': formatDateToString(updated_major_stage.scheduled_end_time),
                            'duration_days': int(major_stage['duration_days']['value']),
                            'additional_info': major_stage['additional_info']['value'],
                            'country': major_stage['country']['value'],
                            'position': major_stage['position']['value'],
                            'costs': {
                                'budget': major_stage['budget']['value'],
                                'spent_money': major_stage['spent_money']['value'],
                                'money_exceeded': updated_major_stage.costs.money_exceeded
                            },
                            'minorStagesIds': minorStagesIds}

    if major_stage_spendings:
        response_major_stage['costs']['spendings'] = [{'name': spending.name, 'amount': spending.amount, 'date': formatDateToString(spending.date), 'category': spending.category} for spending in major_stage_spendings]

    if transportation is not None:
        response_major_stage['transportation'] = {
            'type': transportation.type,
            'start_time': formatDateTimeToString(transportation.start_time),
            'arrival_time': formatDateTimeToString(transportation.arrival_time),
            'place_of_departure': transportation.place_of_departure,
            'place_of_arrival': transportation.place_of_arrival,
            'transportation_costs': transportation.transportation_costs,
            'link': transportation.link,
        }

    return jsonify({'majorStage': response_major_stage}), 200


@major_stage_bp.route('/delete-major-stage/<int:majorStageId>', methods=['DELETE'])
@token_required
def delete_major_stage(current_user, majorStageId):
    try:
        major_stage_service.delete_major_stage(current_user, majorStageId)
        db.session.commit()
        return '', 200
    except NotFoundError as error:
        db.session.rollback()
        return jsonify({'error': str(error)}), 404
    except Exception:
        db.session.rollback()
        return jsonify({
            "error": "Internal server error"
        }), 500


@major_stage_bp.route('/swap-major-stages', methods=['POST'])
@token_required
def swap_major_stages(current_user):
    
    data = request.get_json()
    positions = data.get('stagesPositionList', [])

    stage_ids = [
        int(item['id'])
        for item in positions
    ]

    owned_stages = get_user_major_stages_by_ids(
        current_user,
        stage_ids
    )

    owned_ids = {
        stage.id
        for stage in owned_stages
    }

    if owned_ids != set(stage_ids):
        return jsonify({
            'error': 'One or more stages not found'
        }), 404

    journey_ids = {
        stage.journey_id
        for stage in owned_stages
    }

    if len(journey_ids) != 1:
        return jsonify({
            'error': 'Stages belong to different journeys'
        }), 400

    for item in positions:
        db.session.execute(
            db.update(MajorStage)
            .where(MajorStage.id == int(item['id']))
            .values(position=item['position'])
        )

    db.session.flush()
        
    journey = db.session.execute(db.select(Journey).filter_by(id=owned_stages[0].journey_id)).scalars().first()
    recalculate_major_stage_dates(journey)
    db.session.commit()

    return '', 200