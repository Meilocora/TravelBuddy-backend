"""
Imports a trip draft (see ``app.services.trip_draft``) as a new journey.

Like every service it only flushes: the caller commits once at the end or
rolls back, so a draft is saved completely or not at all.

All parts of the draft are checked with the app's validators. Instead of
stopping at the first error, the import goes on and collects the errors of
every part, so whoever wrote the draft (later: the agent) can fix all of
them in one round. Errors have the form
``{"location": "stages[0].transportations[1].start_time", "messages": [...]}``.
"""

import pydantic

from app.models import Activity, PlaceToVisit, Transportation
from app.routes.util import calculate_journey_costs, parseDateTime
from app.services import country_service, journey_service, stage_service
from app.services.errors import ServiceError, ValidationFailed
from app.services.trip_draft import (
    DRAFT_FIELD_NAMES,
    TripDraft,
    activity_form,
    journey_form,
    place_form,
    stage_form,
    transportation_form,
)
from app.validation.activity_validation import ActivityValidation
from app.validation.place_validation import PlaceValidation
from app.validation.transportation_validation import TransportationValidation
from db import db


class DraftRejected(ServiceError):
    """The draft is malformed or did not pass validation; ``errors`` says where."""

    def __init__(self, errors):
        super().__init__("Draft rejected")
        self.errors = errors


def _location(path, name):
    return f'{path}.{name}' if path else name


def _schema_errors(error):
    """Converts Pydantic's errors into the import's error format."""
    errors = []
    for detail in error.errors():
        location = ''
        for part in detail['loc']:
            location = f'{location}[{part}]' if isinstance(part, int) else _location(location, part)
        errors.append({'location': location, 'messages': [detail['msg']]})
    return errors


def _form_errors(path, form_values):
    """Collects the fields a validator marked as invalid."""
    errors = []
    for key, value in form_values.items():
        messages = [message.lstrip(', ') for message in value.get('errors', [])]
        if messages:
            errors.append({
                'location': _location(path, DRAFT_FIELD_NAMES.get(key, key)),
                'messages': messages,
            })
    return errors


def custom_countries(user_id, names, errors):
    """
    Returns the user's custom countries for ``names`` by name.

    Countries the user does not have yet are added, as when they add them in
    the app; unknown country names are reported as errors.
    """
    countries = {}
    for index, name in enumerate(names):
        country = country_service.find_custom_country(user_id, name)
        if country is None:
            if not country_service.is_known_country(name):
                errors.append({'location': f'countries[{index}]', 'messages': ['Unknown country']})
                continue
            country = country_service.create_custom_country(user_id, name)
        countries[name] = country
    return countries


def transportation_columns(draft):
    """The ``Transportation`` columns for a draft transportation; times to the minute like the app's forms."""
    form = transportation_form(draft)
    return {
        'type': draft.type,
        'start_time': parseDateTime(form['start_time']['value']),
        'arrival_time': parseDateTime(form['arrival_time']['value']),
        'place_of_departure': draft.place_of_departure,
        'departure_latitude': draft.departure_latitude,
        'departure_longitude': draft.departure_longitude,
        'place_of_arrival': draft.place_of_arrival,
        'arrival_latitude': draft.arrival_latitude,
        'arrival_longitude': draft.arrival_longitude,
        'transportation_costs': draft.costs,
        'link': draft.link,
    }


def activity_columns(draft):
    """The ``Activity`` columns for a draft activity."""
    return {
        'name': draft.name,
        'description': draft.description,
        'place': draft.place,
        'costs': draft.costs,
        'booked': draft.booked,
        'latitude': draft.latitude,
        'longitude': draft.longitude,
        'link': draft.link,
    }


def _add_transportation(stage, draft, path, errors):
    form, is_valid = TransportationValidation.validate_transportation(transportation_form(draft))
    if not is_valid:
        errors.extend(_form_errors(path, form))
        return
    db.session.add(Transportation(stage_id=stage.id, **transportation_columns(draft)))


def _add_activity(stage, draft, path, errors):
    form, is_valid = ActivityValidation.validate_activity(activity_form(draft))
    if not is_valid:
        errors.extend(_form_errors(path, form))
        return
    db.session.add(Activity(stage_id=stage.id, **activity_columns(draft)))


def _find_place(user_id, country, name):
    return db.session.execute(
        db.select(PlaceToVisit).filter(
            PlaceToVisit.user_id == user_id,
            PlaceToVisit.custom_country_id == country.id,
            db.func.lower(PlaceToVisit.name) == name.lower(),
        )
    ).scalars().first()


def add_place(user_id, stage, country, draft, path, errors):
    """
    Assigns the place to the stage.

    A place the user already has in this country (same name, case ignored)
    is assigned instead of creating a duplicate; so is a place that an
    earlier stage of the same draft already created.
    """
    place = _find_place(user_id, country, draft.name)
    if place is None:
        form, is_valid = PlaceValidation.validate_place(place_form(draft, country.id))
        if not is_valid:
            errors.extend(_form_errors(path, form))
            return
        place = PlaceToVisit(
            user_id=user_id,
            custom_country_id=country.id,
            # Line breaks would break the single-line display in the app
            name=draft.name.replace('\n', ' ').replace('\r', ' '),
            description=draft.description,
            visited=False,
            favorite=False,
            latitude=draft.latitude,
            longitude=draft.longitude,
            link=draft.link_or_source(),
        )
        db.session.add(place)
    if stage not in place.stages:
        place.stages.append(stage)
    db.session.flush()


def parse_draft(payload):
    """Checks the structure of ``payload``; returns a ``TripDraft`` or raises ``DraftRejected``."""
    try:
        return TripDraft.model_validate(payload)
    except pydantic.ValidationError as error:
        raise DraftRejected(_schema_errors(error)) from None


def import_draft(user_id, payload):
    """
    Creates a journey with all its parts from the draft ``payload``.

    Stages get their positions from the order in the draft. Returns the new
    journey. Raises ``DraftRejected`` with all errors found; the caller must
    then roll back, because parts that were valid are already flushed.
    """
    draft = parse_draft(payload)

    errors = []
    countries = custom_countries(user_id, draft.countries, errors)
    if errors:
        raise DraftRejected(errors)

    try:
        journey = journey_service.create_journey(user_id, journey_form(draft))
    except ValidationFailed as error:
        # Without the journey the stages cannot be checked at all
        raise DraftRejected(_form_errors('', error.form_values)) from None

    for index, stage_draft in enumerate(draft.stages):
        path = f'stages[{index}]'
        try:
            stage = stage_service.create_stage(user_id, journey.id, stage_form(stage_draft, index + 1))
        except ValidationFailed as error:
            errors.extend(_form_errors(path, error.form_values))
            continue

        for number, transportation in enumerate(stage_draft.transportations):
            _add_transportation(stage, transportation, f'{path}.transportations[{number}]', errors)
        for number, activity in enumerate(stage_draft.activities):
            _add_activity(stage, activity, f'{path}.activities[{number}]', errors)
        for number, place in enumerate(stage_draft.places_to_visit):
            add_place(
                user_id, stage, countries[stage_draft.country], place,
                f'{path}.places_to_visit[{number}]', errors,
            )

    if errors:
        raise DraftRejected(errors)

    db.session.flush()
    calculate_journey_costs(journey.costs)
    db.session.flush()
    return journey
