"""
Trip drafts: a complete journey plan that is not saved yet.

A draft mirrors journey → stages → accommodation, transportations,
activities and places to visit. The trip planning agent writes drafts, for
a new journey or as the changed version of an existing one; then ``id``
links a part to the stage, accommodation ... it stands for (see
``trip_edit_service``). A new journey ignores the ids.

The schema only checks the structure and the types. The rules (lengths,
budgets, durations, unique titles ...) stay in the existing validators: the
``*_form`` functions convert a draft part into the form format those
validators and services expect (``{"value": ..., "errors": [], "isValid": True}``
per field), so a draft is checked exactly like the app's forms.

Dates and times are ISO 8601 in the draft (``2026-09-01``,
``2026-09-01T08:30``), which a language model writes more reliably than the
app's ``dd.mm.yyyy`` format.
"""

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

TransportationType = Literal['Bus', 'Car', 'Boat', 'Plane', 'Train', 'Other']

Latitude = Annotated[float | None, Field(ge=-90, le=90)]
Longitude = Annotated[float | None, Field(ge=-180, le=180)]


class _DraftPart(BaseModel):
    # Unknown keys are an error, so a misspelled field is not silently dropped
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class AccommodationDraft(_DraftPart):
    # Set when editing a journey: the part it stands for; none for a new part
    id: int | None = None
    place: str
    costs: float = 0
    booked: bool = False
    link: str = ''
    latitude: Latitude = None
    longitude: Longitude = None
    sources: list[str] = Field(default_factory=list)


class TransportationDraft(_DraftPart):
    """The arrival at the stage, like a transportation in the app."""

    # Set when editing a journey: the part it stands for; none for a new part
    id: int | None = None
    type: TransportationType
    start_time: datetime
    arrival_time: datetime
    place_of_departure: str
    departure_latitude: Latitude = None
    departure_longitude: Longitude = None
    place_of_arrival: str
    arrival_latitude: Latitude = None
    arrival_longitude: Longitude = None
    costs: float = 0
    link: str = ''
    sources: list[str] = Field(default_factory=list)


class ActivityDraft(_DraftPart):
    # Set when editing a journey: the part it stands for; none for a new part
    id: int | None = None
    name: str
    description: str = ''
    place: str = ''
    costs: float = 0
    booked: bool = False
    link: str = ''
    latitude: Latitude = None
    longitude: Longitude = None
    sources: list[str] = Field(default_factory=list)


# Longest link a place to visit can store (``PlaceValidation``)
PLACE_LINK_MAX_LENGTH = 200


class PlaceDraft(_DraftPart):
    """A place to visit in the stage's country; it is assigned to the stage."""

    # Set when editing a journey: the part it stands for; none for a new part
    id: int | None = None
    name: str
    description: str = ''
    link: str = ''
    latitude: Latitude = None
    longitude: Longitude = None
    sources: list[str] = Field(default_factory=list)

    def link_or_source(self) -> str:
        """
        The link to store: ``link``, or else the first source that fits.

        The planner often finds a place on a page without naming an official
        one; that page is still the best way back to what it read.
        """
        if self.link:
            return self.link
        for source in self.sources:
            if source.startswith(('https://', 'http://')) and len(source) <= PLACE_LINK_MAX_LENGTH:
                return source
        return ''


class StageDraft(_DraftPart):
    # Set when editing a journey: the part it stands for; none for a new part
    id: int | None = None
    title: str
    country: str
    duration_days: int
    budget: float
    accommodation: AccommodationDraft | None = None
    transportations: list[TransportationDraft] = Field(default_factory=list)
    activities: list[ActivityDraft] = Field(default_factory=list)
    places_to_visit: list[PlaceDraft] = Field(default_factory=list)


class TripDraft(_DraftPart):
    """A complete journey. The stages are in travel order."""

    name: str
    description: str = ''
    start_date: date
    duration_days: int
    budget: float
    countries: list[str] = Field(min_length=1)
    stages: list[StageDraft] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Adapter: draft parts → form format of the validators and services
# ---------------------------------------------------------------------------


def _field(value):
    return {'value': value, 'errors': [], 'isValid': True}


def _form(values):
    return {key: _field(value) for key, value in values.items()}


def _date(value):
    return value.strftime('%d.%m.%Y')


def _date_time(value):
    return value.strftime('%d.%m.%Y %H:%M')


def journey_form(draft):
    return _form({
        'name': draft.name,
        'description': draft.description,
        'scheduled_start_time': _date(draft.start_date),
        'scheduled_end_time': '',
        'duration_days': draft.duration_days,
        'countries': ', '.join(draft.countries),
        'budget': draft.budget,
    })


def stage_form(stage, position):
    accommodation = stage.accommodation or AccommodationDraft(place='')
    return _form({
        'title': stage.title,
        'country': stage.country,
        'duration_days': stage.duration_days,
        'budget': stage.budget,
        'position': position,
        'accommodation_place': accommodation.place,
        'accommodation_costs': accommodation.costs,
        'accommodation_booked': accommodation.booked,
        'accommodation_link': accommodation.link,
        'accommodation_latitude': accommodation.latitude,
        'accommodation_longitude': accommodation.longitude,
    })


def transportation_form(transportation):
    return _form({
        'type': transportation.type,
        'start_time': _date_time(transportation.start_time),
        'arrival_time': _date_time(transportation.arrival_time),
        'place_of_departure': transportation.place_of_departure,
        'departure_latitude': transportation.departure_latitude,
        'departure_longitude': transportation.departure_longitude,
        'place_of_arrival': transportation.place_of_arrival,
        'arrival_latitude': transportation.arrival_latitude,
        'arrival_longitude': transportation.arrival_longitude,
        'transportation_costs': transportation.costs,
        'link': transportation.link,
    })


def activity_form(activity):
    return _form({
        'name': activity.name,
        'description': activity.description,
        'place': activity.place,
        'costs': activity.costs,
        'booked': activity.booked,
        'link': activity.link,
        'latitude': activity.latitude,
        'longitude': activity.longitude,
    })


def place_form(place, country_id):
    return _form({
        'name': place.name,
        'description': place.description,
        'link': place.link_or_source(),
        'latitude': place.latitude,
        'longitude': place.longitude,
        'visited': False,
        'favorite': False,
        'countryId': country_id,
    })


# Form field → field in the draft, where the names differ
DRAFT_FIELD_NAMES = {
    'scheduled_start_time': 'start_date',
    'accommodation_place': 'accommodation.place',
    'accommodation_costs': 'accommodation.costs',
    'accommodation_booked': 'accommodation.booked',
    'accommodation_link': 'accommodation.link',
    'accommodation_latitude': 'accommodation.latitude',
    'accommodation_longitude': 'accommodation.longitude',
    'transportation_costs': 'costs',
    'countryId': 'name',
}
