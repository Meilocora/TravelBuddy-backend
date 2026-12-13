from flask import Blueprint, current_app, jsonify, request

from app.models import Journey, Stage
from app.routes.db_util import recalculate_stage_dates, serialize_stage
from app.routes.resource_access import get_user_stages_by_ids
from app.routes.route_protection import token_required
from app.services import stage_service
from app.services.errors import NotFoundError, ValidationFailed
from db import db

stage_bp = Blueprint('stage', __name__)


@stage_bp.route('/create-stage/<int:journeyId>', methods=['POST'])
@token_required
def create_stage(current_user, journeyId):
    try:
        stage = request.get_json()
        new_stage = stage_service.create_stage(current_user, journeyId, stage)
        db.session.commit()
        return jsonify({'stage': serialize_stage(current_user, new_stage)}), 201
    except NotFoundError as error:
        db.session.rollback()
        return jsonify({'error': str(error)}), 404
    except ValidationFailed as error:
        db.session.rollback()
        return jsonify({'stageFormValues': error.form_values}), 400
    except Exception:
        current_app.logger.exception("Unexpected error in create_stage")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500


@stage_bp.route('/update-stage/<int:journeyId>/<int:stageId>', methods=['POST'])
@token_required
def update_stage(current_user, journeyId, stageId):
    try:
        stage = request.get_json()
        updated_stage = stage_service.update_stage(current_user, journeyId, stageId, stage)
        db.session.commit()
        return jsonify({'stage': serialize_stage(current_user, updated_stage)}), 200
    except NotFoundError as error:
        db.session.rollback()
        return jsonify({'error': str(error)}), 404
    except ValidationFailed as error:
        db.session.rollback()
        return jsonify({'stageFormValues': error.form_values}), 400
    except Exception:
        current_app.logger.exception("Unexpected error in update_stage")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500


@stage_bp.route('/delete-stage/<int:stageId>', methods=['DELETE'])
@token_required
def delete_stage(current_user, stageId):
    try:
        stage_service.delete_stage(current_user, stageId)
        db.session.commit()
        return '', 200
    except NotFoundError as error:
        db.session.rollback()
        return jsonify({'error': str(error)}), 404
    except Exception:
        current_app.logger.exception("Unexpected error in delete_stage")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500


@stage_bp.route('/swap-stages', methods=['POST'])
@token_required
def swap_stages(current_user):
    data = request.get_json()
    positions = data.get('stagesPositionList', [])

    stage_ids = [int(item['id']) for item in positions]
    owned_stages = get_user_stages_by_ids(current_user, stage_ids)

    if {stage.id for stage in owned_stages} != set(stage_ids):
        return jsonify({'error': 'One or more stages not found'}), 404

    journey_ids = {stage.journey_id for stage in owned_stages}
    if len(journey_ids) != 1:
        return jsonify({'error': 'Stages belong to different journeys'}), 400

    try:
        for item in positions:
            db.session.execute(
                db.update(Stage)
                .where(Stage.id == int(item['id']))
                .values(position=item['position'])
            )
        db.session.flush()

        journey = db.session.get(Journey, journey_ids.pop())
        recalculate_stage_dates(journey)
        db.session.commit()
        return '', 200
    except Exception:
        current_app.logger.exception("Unexpected error in swap_stages")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500
