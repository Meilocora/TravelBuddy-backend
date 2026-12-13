from flask import Blueprint, current_app, jsonify, request

from app.models import Medium
from app.routes.db_util import fetch_media
from app.routes.resource_access import get_user_medium, get_user_place, get_user_stage
from app.routes.route_protection import token_required
from app.routes.util import parseDateTime
from db import db

medium_bp = Blueprint('medium', __name__)

@medium_bp.route('/get-media/<string:storage_type>', methods=['GET'])
@token_required
def get_media(current_user, storage_type):
    media_list = fetch_media(current_user=current_user, storage_type=storage_type)
        
    if not isinstance(media_list, Exception):   
        return jsonify({'media': media_list})
    else:
        return jsonify({'error': str(media_list)}), 500


@medium_bp.route('/add-medium', methods=['POST'])
@token_required
def add_media(current_user):
    try:
        mediumData = request.get_json()
        
        stage_id = (
            mediumData.get("stageId", {}).get("value")
        )
        
        stage = None

        if stage_id is not None:
            stage = get_user_stage(
                current_user,
                int(stage_id),
            )

            if stage is None:
                return jsonify({
                    "error": "Stage not found"
                }), 404
                
    except Exception:
        current_app.logger.exception("Unexpected error in add_media")
        return jsonify({'error': 'Internal server error'}), 400
    
    try:
        # Create a new medium
        new_medium = Medium(
            medium_type = mediumData['mediumType'],
            url = mediumData['url']['value'],
            thumbnail_url = mediumData.get('thumbnailUrl', None),
            favorite=mediumData['favorite']['value'],
            latitude=mediumData.get('latitude', {}).get('value', None),
            longitude=mediumData.get('longitude', {}).get('value', None),
            timestamp=parseDateTime(mediumData['timestamp']['value']),
            description=mediumData['description']['value'],
            duration=mediumData.get('duration', {}).get('value', None),
            user_id=current_user,
            stage_id=mediumData.get('stageId', {}).get('value', None),
            place_to_visit_id=mediumData.get('placeToVisitId', {}).get('value', None),
            storage_type=mediumData['storageType'],
            asset_id=mediumData.get('assetId', {}).get('value', None),
        )
         
        db.session.add(new_medium)
        db.session.commit()

        return '', 201
    except Exception:
        current_app.logger.exception("Unexpected error in add_media")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500
    

@medium_bp.route('/update-medium/<int:mediumId>', methods=['POST'])
@token_required
def update_medium(current_user, mediumId):
    try:
        mediumData = request.get_json()
        
        stage_id = (
            mediumData.get("stageId", {}).get("value")
        )
        
        stage = None

        if stage_id is not None:
            stage = get_user_stage(
                current_user,
                int(stage_id),
            )

            if stage is None:
                return jsonify({
                    "error": "Stage not found"
                }), 404

        place_id = (
            mediumData.get("placeToVisitId", {}).get("value")
        )
        
        place = None

        if place_id is not None:
            place = get_user_place(
                current_user,
                int(place_id),
            )

            if place is None:
                return jsonify({
                    "error": "Place not found"
                }), 404
        
        
        old_medium = get_user_medium(
            current_user,
            mediumId
        )

        if old_medium is None:
            return jsonify({'error': 'Medium not found'}), 404
        
    except Exception:
        current_app.logger.exception("Unexpected error in update_medium")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500

    try:
        # Update Medium
        db.session.execute(db.update(Medium).where(Medium.id == mediumId).values(
            medium_type = old_medium.medium_type,
            url = old_medium.url,
            thumbnail_url = old_medium.thumbnail_url,
            favorite=mediumData['favorite']['value'],
            latitude=mediumData.get('latitude', {}).get('value', None),
            longitude=mediumData.get('longitude', {}).get('value', None),
            timestamp=parseDateTime(mediumData['timestamp']['value']),
            description=mediumData['description']['value'],
            stage_id=stage_id,
            place_to_visit_id=place_id,
            duration=old_medium.duration,
            storage_type=old_medium.storage_type,
            asset_id=old_medium.asset_id,
        ))
        db.session.commit()
                
        return '', 200
    except Exception:
        current_app.logger.exception("Unexpected error in update_medium")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500
    
    
@medium_bp.route('/delete-medium/<int:mediumId>', methods=['DELETE'])
@token_required
def delete_medium(current_user, mediumId):
    try:        
        medium = get_user_medium(
                    current_user,
                    mediumId
                )
        
        if medium is None:
            return jsonify({'error': 'Medium not found'}), 404    
        # Delete the medium from the database
        db.session.delete(medium)
        db.session.commit()
        return '', 200
    except Exception:
        current_app.logger.exception("Unexpected error in delete_medium")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500
    

# @medium_bp.route('/delete-media', methods=['DELETE'])
# @token_required
# def delete_media(current_user):
#     try:
#         data = request.get_json()        
#         mediumIds = data if isinstance(data, list) else data.get('ids', [])
                
#         if not isinstance(mediumIds, list) or len(mediumIds) == 0:
#             return jsonify({'error': 'Invalid or empty ids list'}), 400
        
#         for mediumId in mediumIds:       
#             medium = db.session.query(Medium).filter(Medium.id == mediumId).first()
#             if not medium:
#                 return jsonify({'error': f'Medium with id {mediumId} not found'}), 404
#             db.session.delete(medium)
                    
#         db.session.commit()
                
        # return '', 200
#     except Exception:
#         db.session.rollback()
#         return jsonify({'error': str(e)}), 500

@medium_bp.route("/delete-media", methods=["DELETE"])
@token_required
def delete_media(current_user):
    try:
        data = request.get_json()

        medium_ids = (
            data
            if isinstance(data, list)
            else data.get("ids", [])
        )

        if (
            not isinstance(medium_ids, list)
            or not medium_ids
        ):
            return jsonify({
                "error": "Invalid or empty ids list"
            }), 400

        media = []

        # Validate ALL resources before deleting anything
        for medium_id in medium_ids:
            medium = get_user_medium(
                current_user,
                medium_id,
            )

            if medium is None:
                return jsonify({
                    "error": "Medium not found"
                }), 404

            media.append(medium)

        # Only delete after all IDs have been validated
        for medium in media:
            db.session.delete(medium)
        db.session.commit()

        return '', 200
    except Exception:
        current_app.logger.exception("Unexpected error in delete_media")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500
