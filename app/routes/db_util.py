from datetime import timedelta

from flask import current_app

from app.models import (
    Accommodation,
    Activity,
    Costs,
    CustomCountry,
    Journey,
    JourneysCustomCountriesLink,
    Medium,
    PlaceToVisit,
    Spendings,
    Stage,
    Transportation,
)
from app.routes.resource_access import get_user_journey
from app.routes.util import (
    calculate_time_zone_offset,
    formatDateTimeToString,
    formatDateToString,
)
from app.services import ai_usage_service
from db import db


def fetch_journeys(current_user):
    try:    
        # Get all the journeys from the database
        result = db.session.execute(db.select(Journey).filter_by(user_id=current_user).order_by(Journey.scheduled_start_time))
        journeys = result.scalars().all()
                
        # Fetch costs and stages for each journey
        journeys_list = []
        for journey in journeys:
            costs_result = db.session.execute(db.select(Costs).filter_by(journey_id=journey.id))
            costs = costs_result.scalars().first()
            spendings = db.session.execute(db.select(Spendings).filter_by(costs_id=costs.id)).scalars().all()
            
            # Append the whole journey, that matches the model from frontend to the list
            journey_data = {
                'id': journey.id,
                'name': journey.name,
                'description': journey.description,
                'costs': {
                    'budget': costs.budget,
                    'spent_money': costs.spent_money,
                    'money_exceeded': costs.money_exceeded,
                    'spendings': [{'id': spending.id, 'name': spending.name, 'amount': spending.amount, 'date': formatDateToString(spending.date), 'category': spending.category} for spending in spendings]
                },
                'scheduled_start_time': formatDateToString(journey.scheduled_start_time),
                'scheduled_end_time': formatDateToString(journey.scheduled_end_time),
                'duration_days': journey.duration_days,
            }
            
            custom_countries = fetch_custom_countries(current_user=current_user, journeyId=journey.id)
            if not isinstance(custom_countries, Exception):
                journey_data['countries'] = custom_countries
            else:
                return custom_countries
            
            stages_list = fetch_stages(current_user, journey.id)
            if stages_list is None:
                return None
            journey_data['stages'] = stages_list
            
            journeys_list.append(journey_data)
        
        return journeys_list
    except Exception:
        current_app.logger.exception("Unexpected error in fetch_journeys")
        return None


def fetch_custom_countries(current_user, journeyId):
    try:        
        journey = get_user_journey(current_user, journeyId)

        if journey is None:
            return None

        links = db.session.execute(db.select(JourneysCustomCountriesLink).filter_by(journey_id=journeyId)).scalars().all()
        countryIds = [link.custom_country_id for link in links]
                
        custom_countries = []
                
        for countryId in countryIds:
            custom_country = CustomCountry.query.filter_by(id=countryId).order_by(CustomCountry.name).first()
            custom_countries.append(custom_country)
        
        response_custom_countries = []
        
        for custom_country in custom_countries:    
            places_to_visit = []   
            placesToVisit = PlaceToVisit.query.filter_by(custom_country_id=custom_country.id).all()
            if placesToVisit is not None: 
                places = [{'id': place.id, 'name': place.name, 'description': place.description, 'visited': place.visited, 'favorite': place.favorite, 'link': place.link} for place in placesToVisit]
                places_to_visit += places
            
            response_custom_countries.append({'id': custom_country.id,
                                              'name': custom_country.name,
                                              'currencies': custom_country.currencies.split(',') if custom_country.currencies else None,
                                              'languages': custom_country.languages.split(',') if custom_country.languages else None,
                                              'capital': custom_country.capital,
                                              'population': custom_country.population,
                                              'region': custom_country.region,
                                              'subregion': custom_country.subregion,
                                              'wiki_link': custom_country.wiki_link, 
                                              'visited': custom_country.visited,
                                              'visum_regulations': custom_country.visum_regulations,
                                                'best_time_to_visit': custom_country.best_time_to_visit,
                                                'general_information': custom_country.general_information,
                                                'placesToVisit': places_to_visit
                                              })
        
        return response_custom_countries
    except Exception:
        current_app.logger.exception("Unexpected error in fetch_custom_countries")
        return None


def serialize_transportation(transportation):
    """Transportation as the frontend expects it, including the time zone offsets of both places."""
    def offset(latitude, longitude):
        if latitude is None or longitude is None:
            return None
        return calculate_time_zone_offset(latitude, longitude)

    return {
        'id': transportation.id,
        'type': transportation.type,
        'start_time': formatDateTimeToString(transportation.start_time),
        'start_time_offset': offset(transportation.departure_latitude, transportation.departure_longitude),
        'arrival_time': formatDateTimeToString(transportation.arrival_time),
        'arrival_time_offset': offset(transportation.arrival_latitude, transportation.arrival_longitude),
        'place_of_departure': transportation.place_of_departure,
        'departure_latitude': transportation.departure_latitude,
        'departure_longitude': transportation.departure_longitude,
        'place_of_arrival': transportation.place_of_arrival,
        'arrival_latitude': transportation.arrival_latitude,
        'arrival_longitude': transportation.arrival_longitude,
        'transportation_costs': transportation.transportation_costs,
        'link': transportation.link,
    }


def serialize_stage(current_user, stage):
    """A stage with everything that belongs to it, as the frontend expects it."""
    costs = db.session.execute(db.select(Costs).filter_by(stage_id=stage.id)).scalars().first()
    spendings = db.session.execute(
        db.select(Spendings).filter_by(costs_id=costs.id).order_by(Spendings.date)
    ).scalars().all()
    transportations = db.session.execute(
        db.select(Transportation).filter_by(stage_id=stage.id).order_by(Transportation.start_time)
    ).scalars().all()
    accommodation = db.session.execute(db.select(Accommodation).filter_by(stage_id=stage.id)).scalars().first()
    activities = db.session.execute(db.select(Activity).filter_by(stage_id=stage.id)).scalars().all()

    return {
        'id': stage.id,
        'title': stage.title,
        'country': fetch_custom_country(current_user=current_user, countryName=stage.country),
        'position': stage.position,
        'scheduled_start_time': formatDateToString(stage.scheduled_start_time),
        'scheduled_end_time': formatDateToString(stage.scheduled_end_time),
        'duration_days': stage.duration_days,
        'costs': {
            'budget': costs.budget,
            'spent_money': costs.spent_money,
            'money_exceeded': costs.money_exceeded,
            'spendings': [{'id': spending.id, 'name': spending.name, 'amount': spending.amount, 'date': formatDateToString(spending.date), 'category': spending.category} for spending in spendings],
        },
        'accommodation': {
            'place': accommodation.place,
            'costs': accommodation.costs,
            'booked': accommodation.booked,
            'latitude': accommodation.latitude if accommodation.latitude else None,
            'longitude': accommodation.longitude if accommodation.longitude else None,
            'link': accommodation.link,
        } if accommodation is not None else None,
        'transportations': [serialize_transportation(transportation) for transportation in transportations],
        'activities': [{'id': activity.id, 'name': activity.name, 'description': activity.description, 'costs': activity.costs, 'booked': activity.booked, 'place': activity.place, 'latitude': activity.latitude, 'longitude': activity.longitude, 'link': activity.link} for activity in activities],
        'placesToVisit': [{'countryId': place_to_visit.custom_country_id, 'id': place_to_visit.id, 'name': place_to_visit.name, 'description': place_to_visit.description, 'visited': place_to_visit.visited, 'favorite': place_to_visit.favorite, 'latitude': place_to_visit.latitude, 'longitude': place_to_visit.longitude, 'link': place_to_visit.link} for place_to_visit in stage.places_to_visit],
    }


def fetch_stages(current_user, journeyId):
    """All stages of the journey in their order, with everything that belongs to them."""
    try:
        journey = get_user_journey(current_user, journeyId)
        if journey is None:
            return None

        stages = db.session.execute(
            db.select(Stage).filter_by(journey_id=journeyId).order_by(Stage.position)
        ).scalars().all()
        return [serialize_stage(current_user, stage) for stage in stages]
    except Exception:
        current_app.logger.exception("Unexpected error in fetch_stages")
        return None


def fetch_custom_country(current_user, countryName):
    try:        
        custom_country = db.session.execute(db.select(CustomCountry).filter_by(user_id=current_user, name=countryName)).scalars().first()
        
        places_to_visit = []   
        placesToVisit = PlaceToVisit.query.filter_by(custom_country_id=custom_country.id).all()
        if placesToVisit is not None: 
            places = [{'id': place.id, 'name': place.name, 'description': place.description, 'visited': place.visited, 'favorite': place.favorite, 'link': place.link} for place in placesToVisit]
            places_to_visit += places
            
        response_custom_country = {'id': custom_country.id,
                                            'name': custom_country.name,
                                            'currencies': custom_country.currencies.split(',') if custom_country.currencies else None,
                                            'languages': custom_country.languages.split(',') if custom_country.languages else None,
                                            'capital': custom_country.capital,
                                            'population': custom_country.population,
                                            'region': custom_country.region,
                                            'subregion': custom_country.subregion,
                                            'wiki_link': custom_country.wiki_link, 
                                            'visited': custom_country.visited,
                                            'visum_regulations': custom_country.visum_regulations,
                                            'best_time_to_visit': custom_country.best_time_to_visit,
                                            'general_information': custom_country.general_information,
                                            'placesToVisit': places_to_visit
                                            }
        
        return response_custom_country
    except Exception:
        current_app.logger.exception("Unexpected error in fetch_custom_country")
        return None
      
      
def adjust_stages_orders(other_stages, new_order, old_order=None):    
    for stage in other_stages:
        if old_order is None:   
            if stage.position >= new_order:
                stage.position = stage.position + 1
        elif old_order < new_order:
            if stage.position > old_order and stage.position <= new_order:
                stage.position = stage.position - 1
        elif old_order > new_order and new_order <= stage.position < old_order:
            stage.position = stage.position + 1
      
def recalculate_stage_dates(journey):
    """
    Sets the dates of all stages of the journey: they follow each other in the
    order of their position, starting on the journey's start date. A stage
    lasts from its arrival day to its departure day, and the departure day is
    the arrival day of the next stage, so consecutive stages share that day.
    Does not commit.
    """
    stages = db.session.execute(
        db.select(Stage)
        .where(Stage.journey_id == journey.id)
        .order_by(Stage.position)
    ).scalars().all()

    current_start = journey.scheduled_start_time

    for stage in stages:
        duration = int(stage.duration_days)

        stage.scheduled_start_time = current_start
        stage.scheduled_end_time = current_start + timedelta(days=duration - 1)

        current_start = stage.scheduled_end_time


def fetch_media(current_user, storage_type):
    if storage_type != 'local' and storage_type != 'firebase':
        return None
    try:    
        # Get all the media from the database
        result = db.session.execute(db.select(Medium).filter_by(user_id=current_user, storage_type=storage_type).order_by(Medium.timestamp))
        media = result.scalars().all()
                
        media_list = []
        for medium in media:
            
            # Append the whole journey, that matches the model from frontend to the list
            medium_data = {
                'id': medium.id,
                'mediumType': medium.medium_type,
                'url': medium.url,
                'thumbnailUrl': medium.thumbnail_url,
                'favorite': medium.favorite,
                'latitude': medium.latitude,
                'longitude': medium.longitude,
                'timestamp': formatDateTimeToString(medium.timestamp),
                'stageId': medium.stage_id,
                'placeToVisitId': medium.place_to_visit_id,
                'description': medium.description,
                'duration': medium.duration,
                'storageType': medium.storage_type,
                'assetId': medium.asset_id
            }
            
            media_list.append(medium_data)
        
        return media_list
    except Exception:
        current_app.logger.exception("Unexpected error in fetch_media")
        return None


def save_ai_usage(user_id, feature, model, cost_usd):
    """
    Stores what an AI request cost and commits it.

    The AI answer has already been paid for at this point, so a database
    error must not cost the user the answer: it is logged and the request
    goes on. The cost is then missing from the total.
    """
    try:
        ai_usage_service.record(user_id, feature, model, cost_usd)
        db.session.commit()
    except Exception:
        current_app.logger.exception("Could not save the AI usage")
        db.session.rollback()
