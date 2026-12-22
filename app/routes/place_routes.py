from flask import Blueprint, current_app, jsonify, request

from app.models import CustomCountry, PlaceToVisit
from app.routes.db_util import save_ai_usage
from app.routes.resource_access import (
    get_user_custom_country,
    get_user_place,
    get_user_stage,
)
from app.routes.route_protection import token_required
from app.services import (
    ai_models,
    ai_usage_service,
    osm_search,
    place_suggestion_service,
)
from app.services.place_suggestion_service import (
    SuggestionsFailed,
    SuggestionsUnavailable,
)
from app.validation.place_validation import PlaceValidation
from db import db

place_bp = Blueprint('place-to-visit', __name__)

@place_bp.route('/get-places', methods=['GET'])
@token_required
def get_places(current_user):
    try:
        # Get all the journeys from the database
        result = db.session.execute(db.select(PlaceToVisit).filter_by(user_id=current_user))
        places = result.scalars().all()
        
        places_list = []
        for place in places:
            # Append the whole place, that matches the model from frontend to the list
            places_list.append({
                'countryId': place.custom_country_id,
                'id': place.id,
                'name': place.name,
                'description': place.description,
                'visited': place.visited,
                'favorite': place.favorite,
                'latitude': place.latitude, 
                'longitude': place.longitude,
                'link': place.link,
                'stageIds': [stage.id for stage in place.stages]
            })    
        return jsonify({'places': places_list}), 200
    except Exception:
        current_app.logger.exception("Unexpected error in get_places")
        db.session.rollback()
        return jsonify({
            "error": "Internal server error"
        }), 500
    
    
@place_bp.route('/get-available-places-by-country/<int:stageId>/<string:countryName>', methods=['GET'])
@token_required
def get_places_by_country(current_user, stageId, countryName):
    try:        
        stage = get_user_stage(
                    current_user,
                    stageId,
                    journey_id=None,
                )
        
        if stage is None:
            return jsonify({'error': 'Stage not found'}), 404
            
        country = db.session.execute(db.select(CustomCountry).filter_by(user_id = current_user, name=countryName)).scalars().first()
        result = db.session.execute(db.select(PlaceToVisit).filter_by(user_id=current_user, custom_country_id=country.id))
        places = result.scalars().all()
                          
        places_list = []
        for place in places:
            stage_ids = [stage.id for stage in place.stages]
            # Append the whole place, that matches the model from frontend to the list
            places_list.append({
                'countryId': place.custom_country_id,
                'id': place.id,
                'name': place.name,
                'description': place.description,
                'visited': place.visited,
                'favorite': place.favorite,
                'latitude': place.latitude, 
                'longitude': place.longitude,
                'link': place.link,
                'stageIds': stage_ids,
            })    
                    
        return jsonify({'places': places_list, 'countryId': country.id}), 200
    except Exception:
        current_app.logger.exception("Unexpected error in get_places_by_country")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500
    
    
@place_bp.route('/create-place', methods=['POST'])
@token_required
def create_place(current_user):
    try:
        place = request.get_json()
        
        country_id = int(
            place["countryId"]["value"]
        )

        custom_country = get_user_custom_country(
            current_user,
            country_id,
        )

        if custom_country is None:
            return jsonify({
                "error": "Country not found"
            }), 404
    except Exception:
        current_app.logger.exception("Unexpected error in create_place")
        return jsonify({'error': 'Unknown error'}), 400 
        
    response, isValid = PlaceValidation.validate_place(place=place)
    if not isValid:
        return jsonify({'placeFormValues': response}), 400
    
    try:
        # Remove line breaks from the name
        clean_name = place['name']['value'].replace('\n', ' ').replace('\r', ' ')

        # Create a new place
        new_place = PlaceToVisit(
            custom_country_id=custom_country.id,
            name=clean_name,
            description=place['description']['value'],
            visited=place['visited']['value'],
            favorite=place['favorite']['value'],
            latitude=place['latitude']['value'],
            longitude=place['longitude']['value'],
            link=place['link']['value'],
            user_id=current_user
        )
        db.session.add(new_place)
        db.session.commit()
        
        response_place = {'id': new_place.id,
                'countryId': new_place.custom_country_id,
                'name': new_place.name,
                'description': new_place.description,
                'visited': new_place.visited,
                'favorite': new_place.favorite,
                'latitude': new_place.latitude,
                'longitude': new_place.longitude,
                'link': new_place.link,
                'stageIds': []
                }
        
        return jsonify({'place': response_place}), 201
    except Exception:
        current_app.logger.exception("Unexpected error in create_place")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500
    
    
@place_bp.route('/update-place/<int:placeId>', methods=['POST'])
@token_required
def update_place(current_user, placeId):
    try:
        old_place = get_user_place(
                current_user,
                placeId
            )
        
        if old_place is None:
            return jsonify({'error': 'Place not found'}), 404
        
        place = request.get_json()
    except Exception:
        current_app.logger.exception("Unexpected error in update_place")
        return jsonify({'error': 'Unknown error'}), 400
    
    response, isValid = PlaceValidation.validate_place(place=place)
    
    if not isValid:
        return jsonify({'placeFormValues': response}), 400
        
    try:
         # Remove line breaks from the name
        clean_name = place['name']['value'].replace('\n', ' ').replace('\r', ' ')
        
        # Update the place
        db.session.execute(db.update(PlaceToVisit).where(PlaceToVisit.id == placeId).values(
            name=clean_name,
            description=place['description']['value'],
            visited=place['visited']['value'],
            favorite=place['favorite']['value'],
            latitude=place['latitude']['value'],
            longitude=place['longitude']['value'],
            link=place['link']['value'],
        ))
        db.session.commit()
        
        response_place = {'id': old_place.id,
                'countryId': old_place.custom_country_id,
                'name': place['name']['value'],
                'description': place['description']['value'],
                'visited': place['visited']['value'],
                'favorite': place['favorite']['value'],
                'latitude': place['latitude']['value'],
                'longitude': place['longitude']['value'],
                'link': place['link']['value'],
                'stageIds': [stage.id for stage in old_place.stages]
                }
        
        
        return jsonify({'place': response_place}), 200
    except Exception:
        current_app.logger.exception("Unexpected error in update_place")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500
        
    
@place_bp.route('/toggle-favorite-place/<int:placeId>', methods=['POST'])
@token_required
def toggle_favorite_place(current_user, placeId):
    try:
        old_place = get_user_place(
            current_user,
            placeId
        )

        if old_place is None:
            return jsonify({'error': 'Place not found'}), 404
        
        # Update the place
        db.session.execute(db.update(PlaceToVisit).where(PlaceToVisit.id == placeId).values(
            favorite = not old_place.favorite
        ))
        db.session.commit()

        return '', 200
    except Exception:
        current_app.logger.exception("Unexpected error in toggle_favorite_place")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500
    
    
@place_bp.route('/toggle-visited-place/<int:placeId>', methods=['POST'])
@token_required
def toggle_visited_place(current_user, placeId):
    try:
        old_place = get_user_place(
            current_user,
            placeId
        )

        if old_place is None:
            return jsonify({'error': 'Place not found'}), 404


        new_visited_status = not old_place.visited
        
        # Update the place
        db.session.execute(db.update(PlaceToVisit).where(PlaceToVisit.id == placeId).values(
            visited = new_visited_status
        ))
        
        custom_country = db.get_or_404(CustomCountry, old_place.custom_country_id)
        if new_visited_status:
                # Country also visited
                custom_country.visited = True
        else:
                # Wenn Place unvisited => check if there is any place left, that is visited
                other_places = db.session.execute(
                    db.select(PlaceToVisit).filter_by(
                        custom_country_id=old_place.custom_country_id,
                        user_id=current_user
                    ).filter(PlaceToVisit.id != placeId)
                ).scalars().all()
                
                # Only set country unvisited if NO other places are visited
                if not any(place.visited for place in other_places):
                    custom_country.visited = False
        db.session.commit()
        
        
        return '', 200
    except Exception:
        current_app.logger.exception("Unexpected error in toggle_visited_place")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500

    
@place_bp.route('/delete-place/<int:placeId>', methods=['DELETE'])
@token_required
def delete_place(current_user, placeId):
    try:
        place_to_visit = get_user_place(
            current_user,
            placeId
        )

        if place_to_visit is None:
            return jsonify({'error': 'Place not found'}), 404
        
        custom_country_id = place_to_visit.custom_country_id
        
        other_places = db.session.execute(
            db.select(PlaceToVisit).filter_by(
                custom_country_id=custom_country_id,
                user_id=current_user
            ).filter(PlaceToVisit.id != placeId)  
        ).scalars().all()
        
        # Delete the place - Link-Table is handled automcatically
        db.session.delete(place_to_visit)
        
        # Country unvisited, when no visited places are left
        custom_country = db.get_or_404(CustomCountry, custom_country_id)
        if not any(place.visited for place in other_places):
            custom_country.visited = False
        
        db.session.commit()
        return '', 200
    except Exception:
        current_app.logger.exception("Unexpected error in delete_place")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500
    
    
@place_bp.route('/add-stage-to-place/<int:placeId>/<int:stageId>', methods=['POST'])
@token_required
def add_stage_to_place(current_user, placeId, stageId):
    try:
        place = get_user_place(current_user, placeId)
        stage = get_user_stage(
            current_user,
            stageId
        )

        if place is None or stage is None:
            return jsonify({'error': 'Resource not found'}), 404

        
        # Prüfe ob Zuordnung bereits existiert
        if stage not in place.stages:
            place.stages.append(stage)
            db.session.commit()

        return '', 200
    except Exception:
        current_app.logger.exception("Unexpected error in add_stage_to_place")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500
    
@place_bp.route('/remove-stage-from-place/<int:placeId>/<int:stageId>', methods=['POST'])
@token_required
def remove_stage_from_place(current_user, placeId, stageId):
    try:
        place = get_user_place(current_user, placeId)
        stage = get_user_stage(
            current_user,
            stageId
        )

        if place is None or stage is None:
            return jsonify({'error': 'Resource not found'}), 404

        
        if stage in place.stages:
            place.stages.remove(stage)
            db.session.commit()

        return '', 200
    except Exception:
        current_app.logger.exception("Unexpected error in remove_stage_from_place")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500


@place_bp.route('/suggest-places/<int:countryId>', methods=['POST'])
@token_required
def suggest_places(current_user, countryId):
    """
    Asks Claude for places to visit in one of the user's countries.

    Body (optional): ``{"wishes": "...", "modelTier": "cheap" | "premium"}``,
    e.g. wishes "hiking and food markets".
    Nothing is saved; the app saves the chosen places via create-place.
    The response includes the cost in USD (``costUsd``), also on failure.
    """
    try:
        country = get_user_custom_country(current_user, countryId)
        if country is None:
            return jsonify({'error': 'Country not found'}), 404

        body = request.get_json(silent=True) or {}
        wishes = body.get('wishes')
        if not isinstance(wishes, str):
            wishes = None
        try:
            tier = ai_models.parse_tier(body.get('modelTier'))
        except ai_models.InvalidTier as error:
            return jsonify({'error': str(error)}), 400
        model = (
            ai_models.model_for(ai_usage_service.PLACE_SUGGESTIONS, tier)
            or place_suggestion_service.configured_model()
        )

        country_name = country.name
        # With coordinates, so a place saved under another spelling is
        # recognized too.
        existing_places = [
            {'name': place.name, 'latitude': place.latitude, 'longitude': place.longitude}
            for place in country.places_to_visit
        ]
        # End the read transaction so no database connection is held
        # while Claude looks up places, which can take a minute.
        db.session.rollback()
    except Exception:
        current_app.logger.exception("Unexpected error in suggest_places")
        db.session.rollback()
        return jsonify({'error': 'Internal server error'}), 500

    try:
        result = place_suggestion_service.suggest_places(
            country_name,
            existing_places,
            wishes,
            model=model,
        )
    except SuggestionsUnavailable as error:
        return jsonify({'error': str(error)}), 503
    except SuggestionsFailed as error:
        current_app.logger.warning("AI place suggestions failed: %s", error, exc_info=True)
        if error.cost_usd > 0:
            # A failed attempt that reached Claude was still paid for
            save_ai_usage(
                current_user,
                ai_usage_service.PLACE_SUGGESTIONS,
                model,
                error.cost_usd,
            )
        return jsonify({'error': str(error), 'costUsd': error.cost_usd}), 502
    except Exception:
        current_app.logger.exception("Unexpected error in suggest_places")
        return jsonify({'error': 'Internal server error'}), 500

    save_ai_usage(current_user, ai_usage_service.PLACE_SUGGESTIONS, result.model, result.cost_usd)
    current_app.logger.info(
        "AI place suggestions: %d places, %s, $%.4f",
        len(result.suggestions),
        result.model,
        result.cost_usd,
    )
    return jsonify({
        'suggestions': result.suggestions,
        'costUsd': result.cost_usd,
        'model': result.model,
        # OpenStreetMap's license asks for this credit wherever its data is shown
        'attribution': osm_search.ATTRIBUTION,
    }), 200
