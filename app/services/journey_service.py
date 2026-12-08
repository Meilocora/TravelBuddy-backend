"""Business logic for journeys. See ``app.services`` for the conventions."""

from datetime import timedelta

from app.models import (
    Costs,
    CustomCountry,
    Journey,
    JourneysCustomCountriesLink,
    MajorStage,
)
from app.routes.db_util import recalculate_major_stage_dates
from app.routes.resource_access import get_user_journey
from app.routes.util import get_users_stages_titles, parseDate
from app.services.errors import NotFoundError, ValidationFailed
from app.validation.journey_validation import JourneyValidation
from db import db


def _find_custom_country(user_id, name):
    return db.session.execute(
        db.select(CustomCountry).filter_by(name=name, user_id=user_id)
    ).scalars().first()


def create_journey(user_id, data):
    """
    Validates ``data`` and creates a journey with its costs.

    Countries that the user already has as custom countries are linked to the
    journey. Returns the new journey. Raises ``ValidationFailed``.
    """
    existing_journeys = db.session.execute(
        db.select(Journey).filter_by(user_id=user_id)
    ).scalars().all()
    assigned_titles = get_users_stages_titles(user_id)

    form_values, is_valid = JourneyValidation.validate_journey(data, existing_journeys, assigned_titles)
    if not is_valid:
        raise ValidationFailed(form_values)

    duration_days = int(data['duration_days']['value'])
    start_time = parseDate(data['scheduled_start_time']['value'])

    new_journey = Journey(
        name=data['name']['value'],
        description=data['description']['value'],
        scheduled_start_time=start_time,
        scheduled_end_time=start_time + timedelta(days=duration_days) - timedelta(days=1),
        duration_days=duration_days,
        countries=data['countries']['value'],
        user_id=user_id,
    )
    db.session.add(new_journey)
    db.session.flush()

    db.session.add(Costs(
        journey_id=new_journey.id,
        budget=data['budget']['value'],
        spent_money=0,
        money_exceeded=False,
    ))

    for country in data['countries']['value'].split(', '):
        custom_country = _find_custom_country(user_id, country)
        if custom_country:
            db.session.add(JourneysCustomCountriesLink(
                journey_id=new_journey.id,
                custom_country_id=custom_country.id,
            ))

    db.session.flush()
    return new_journey


def update_journey(user_id, journey_id, data):
    """
    Validates ``data`` and updates the journey.

    Major stages in countries that were removed from the journey are deleted,
    the country links are updated and the dates of all stages are recalculated.
    Returns the updated journey. Raises ``NotFoundError`` or ``ValidationFailed``.
    """
    journey = get_user_journey(user_id, journey_id)
    if journey is None:
        raise NotFoundError('Journey not found')

    other_journeys = db.session.execute(
        db.select(Journey).filter(Journey.id != journey_id, Journey.user_id == user_id)
    ).scalars().all()
    major_stages = db.session.execute(
        db.select(MajorStage).filter_by(journey_id=journey_id)
    ).scalars().all()
    assigned_titles = get_users_stages_titles(user_id)

    form_values, is_valid = JourneyValidation.validate_journey_update(
        data, other_journeys, major_stages, assigned_titles, journey
    )
    if not is_valid:
        raise ValidationFailed(form_values)

    duration_days = int(data['duration_days']['value'])
    money_exceeded = float(form_values['budget']['value']) < float(form_values['spent_money']['value'])

    # Remove major stages and country links of countries that are no longer part of the journey
    current_countries = set(data['countries']['value'].split(', '))
    former_countries = set(journey.countries.split(', '))

    removed_countries = former_countries - current_countries

    # Deleted through the session (not a bulk DELETE) so the ORM cascades remove
    # minor stages, costs, accommodations etc. even if the database does not
    # enforce foreign keys (SQLite).
    remaining_major_stages = []
    for major_stage in sorted(major_stages, key=lambda stage: stage.position):
        if major_stage.country in removed_countries:
            db.session.delete(major_stage)
        else:
            remaining_major_stages.append(major_stage)

    # Close the gaps the deleted stages leave, so positions stay 1..n
    for position, major_stage in enumerate(remaining_major_stages, start=1):
        major_stage.position = position

    for removed_country in removed_countries:
        # A link only exists if the user has the country as custom country
        custom_country = _find_custom_country(user_id, removed_country)
        if custom_country:
            db.session.execute(db.delete(JourneysCustomCountriesLink).where(
                JourneysCustomCountriesLink.journey_id == journey.id,
                JourneysCustomCountriesLink.custom_country_id == custom_country.id,
            ))

    # Link countries that were added to the journey
    for added_country in current_countries - former_countries:
        custom_country = _find_custom_country(user_id, added_country)
        if custom_country:
            db.session.add(JourneysCustomCountriesLink(
                journey_id=journey_id,
                custom_country_id=custom_country.id,
            ))

    start_time = parseDate(data['scheduled_start_time']['value'])
    journey.name = data['name']['value']
    journey.description = data['description']['value']
    journey.scheduled_start_time = start_time
    journey.scheduled_end_time = start_time + timedelta(days=duration_days) - timedelta(days=1)
    journey.duration_days = duration_days
    journey.countries = data['countries']['value']
    db.session.flush()

    recalculate_major_stage_dates(journey)

    db.session.execute(db.update(Costs).where(Costs.journey_id == journey_id).values(
        budget=data['budget']['value'],
        spent_money=data['spent_money']['value'],
        money_exceeded=money_exceeded,
    ))
    db.session.flush()
    return journey


def delete_journey(user_id, journey_id):
    """Deletes the journey with all its stages. Raises ``NotFoundError``."""
    journey = get_user_journey(user_id, journey_id)
    if journey is None:
        raise NotFoundError('Journey not found')

    db.session.execute(db.delete(JourneysCustomCountriesLink).where(
        JourneysCustomCountriesLink.journey_id == journey_id
    ))
    db.session.delete(journey)
    db.session.flush()
