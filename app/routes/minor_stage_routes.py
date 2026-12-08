from flask import Blueprint, jsonify, request

from app.models import (
    Activity,
    Costs,
    MajorStage,
    MinorStage,
    Spendings,
    Transportation,
)
from app.routes.db_util import recalculate_minor_stage_dates
from app.routes.resource_access import get_user_minor_stages_by_ids
from app.routes.route_protection import token_required
from app.routes.util import formatDateTimeToString, formatDateToString
from app.services import minor_stage_service
from app.services.errors import NotFoundError, ValidationFailed
from db import db

minor_stage_bp = Blueprint('minor_stage', __name__)


@minor_stage_bp.route('/create-minor-stage/<int:majorStageId>', methods=['POST'])
@token_required
def create_minor_stage(current_user, majorStageId):
    try:
        minor_stage = request.get_json()
        new_minor_stage = minor_stage_service.create_minor_stage(current_user, majorStageId, minor_stage)
        db.session.commit()
    except NotFoundError as error:
        db.session.rollback()
        return jsonify({'error': str(error)}), 404
    except ValidationFailed as error:
        db.session.rollback()
        return jsonify({'minorStageFormValues': error.form_values}), 400
    except Exception:
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500

    # build response minor stage object for the frontend
    costs = new_minor_stage.costs
    accommodation = new_minor_stage.accommodations[0]
    response_minor_stage = {'id': new_minor_stage.id,
                            'title': new_minor_stage.title,
                            'scheduled_start_time': formatDateToString(new_minor_stage.scheduled_start_time),
                            'scheduled_end_time': formatDateToString(new_minor_stage.scheduled_end_time),
                            'duration_days': new_minor_stage.duration_days,
                            'position': new_minor_stage.position,
                            'costs': {
                                'budget': costs.budget,
                                'spent_money': costs.spent_money,
                                'money_exceeded': costs.money_exceeded
                            },
                            'accommodation': {
                                'place': accommodation.place,
                                'costs': accommodation.costs,
                                'booked': accommodation.booked,
                                'latitude': accommodation.latitude if accommodation.latitude else None,
                                'longitude': accommodation.longitude if accommodation.longitude else None,
                                'link': accommodation.link,
                            }
    }

    return jsonify({'minorStage': response_minor_stage}), 201


@minor_stage_bp.route('/update-minor-stage/<int:majorStageId>/<int:minorStageId>', methods=['POST'])
@token_required
def update_minor_stage(current_user, majorStageId, minorStageId):
    try:
        minor_stage = request.get_json()
        updated_minor_stage = minor_stage_service.update_minor_stage(current_user, majorStageId, minorStageId, minor_stage)
        db.session.commit()
    except NotFoundError as error:
        db.session.rollback()
        return jsonify({'error': str(error)}), 404
    except ValidationFailed as error:
        db.session.rollback()
        return jsonify({'minorStageFormValues': error.form_values}), 400
    except Exception:
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500

    spendings = db.session.execute(db.select(Spendings).join(Costs).filter(Costs.minor_stage_id == minorStageId)).scalars().all()
    transportation = db.session.execute(db.select(Transportation).filter_by(minor_stage_id=minorStageId)).scalars().first()
    places_to_visit = updated_minor_stage.places_to_visit
    activities = db.session.execute(db.select(Activity).filter_by(minor_stage_id=minorStageId)).scalars().all()

    # build response minor stage object for the frontend
    response_minor_stage = {'id': minorStageId,
                            'title': minor_stage['title']['value'],
                            'scheduled_start_time': formatDateToString(updated_minor_stage.scheduled_start_time),
                            'scheduled_end_time': formatDateToString(updated_minor_stage.scheduled_end_time),
                            'duration_days': int(minor_stage['duration_days']['value']),
                            'position': minor_stage['position']['value'],
                            'costs': {
                                'budget': minor_stage['budget']['value'],
                                'spent_money': minor_stage['spent_money']['value'],
                                'money_exceeded': updated_minor_stage.costs.money_exceeded
                            },
                            'accommodation': {
                                'place': minor_stage['accommodation_place']['value'],
                                'costs': minor_stage['accommodation_costs']['value'],
                                'booked': minor_stage['accommodation_booked']['value'],
                                'latitude': minor_stage.get('accommodation_latitude', {}).get('value', None),
                                'longitude': minor_stage.get('accommodation_longitude', {}).get('value', None),
                                'link': minor_stage['accommodation_link']['value'],
                            }
    }


    if transportation is not None:
        response_minor_stage['transportation'] = {
              'type': transportation.type,
                'start_time': formatDateTimeToString(transportation.start_time),
                'arrival_time': formatDateTimeToString(transportation.arrival_time),
                'place_of_departure': transportation.place_of_departure,
                'departure_latitude': transportation.departure_latitude if transportation.departure_latitude else None,
                'departure_longitude': transportation.departure_longitude if transportation.departure_longitude else None,
                'place_of_arrival': transportation.place_of_arrival,
                'arrival_latitude': transportation.arrival_latitude if transportation.arrival_latitude else None,
                'arrival_longitude': transportation.arrival_longitude if transportation.arrival_longitude else None,
                'transportation_costs': transportation.transportation_costs,
                'link': transportation.link,
            }

    if spendings is not None:
        response_minor_stage['costs']['spendings'] = [{'name': spending.name, 'amount': spending.amount, 'date': formatDateToString(spending.date), 'category': spending.category} for spending in spendings]

    if activities is not None:
        response_minor_stage['activities'] = [{'id': activity.id, 'name': activity.name, 'description': activity.description, 'costs': activity.costs, 'booked': activity.booked, 'place': activity.place, 'latitude': activity.latitude, 'longitude': activity.longitude ,'link': activity.link} for activity in activities]

    if places_to_visit is not None:
            response_minor_stage['placesToVisit'] = [{'countryId': place_to_visit.custom_country_id ,'id': place_to_visit.id, 'name': place_to_visit.name, 'description': place_to_visit.description, 'visited': place_to_visit.visited, 'favorite': place_to_visit.favorite, 'latitude': place_to_visit.latitude, 'longitude': place_to_visit.longitude, 'link': place_to_visit.link} for place_to_visit in places_to_visit]

    return jsonify({'minorStage': response_minor_stage}), 200


@minor_stage_bp.route('/delete-minor-stage/<int:minorStageId>', methods=['DELETE'])
@token_required
def delete_minor_stage(current_user, minorStageId):
    try:
        minor_stage_service.delete_minor_stage(current_user, minorStageId)
        db.session.commit()
        return '', 200
    except NotFoundError as error:
        db.session.rollback()
        return jsonify({'error': str(error)}), 404
    except Exception:
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500


@minor_stage_bp.route("/swap-minor-stages", methods=["POST"])
@token_required
def swap_minor_stages(current_user):
    data = request.get_json()
    positions = data.get("stagesPositionList", [])

    stage_ids = [
        int(item["id"])
        for item in positions
    ]

    owned_stages = get_user_minor_stages_by_ids(
        current_user,
        stage_ids,
    )

    owned_ids = {
        stage.id
        for stage in owned_stages
    }

    if owned_ids != set(stage_ids):
        return jsonify({
            "error": "One or more stages not found"
        }), 404

    # All reordered stages should belong
    # to the same MajorStage.
    major_stage_ids = {
        stage.major_stage_id
        for stage in owned_stages
    }

    if len(major_stage_ids) != 1:
        return jsonify({
            "error": "Stages belong to different major stages"
        }), 400

    try:
        for item in positions:
            db.session.execute(
                db.update(MinorStage)
                .where(
                    MinorStage.id == int(item["id"])
                )
                .values(
                    position=item["position"]
                )
            )
        
        db.session.flush()

        major_stage = db.session.execute(db.select(MajorStage).filter_by(id=owned_stages[0].major_stage_id)).scalars().first()
        recalculate_minor_stage_dates(major_stage)
        db.session.commit()

        return '', 200

    except Exception:
        db.session.rollback()
        return jsonify({
            "error": "Internal server error"
        }), 500