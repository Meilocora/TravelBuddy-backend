from datetime import datetime
from typing import ClassVar

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from db import BaseModel


class User(BaseModel):
    __tablename__ = 'users'
    __table_args__: ClassVar[dict] = {'extend_existing': True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    email: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    password: Mapped[str] = mapped_column(String, nullable=False)

    # Define relationships to children
    journeys: Mapped[list['Journey']] = relationship('Journey', back_populates='user', cascade='all, delete-orphan')
    custom_countries: Mapped[list['CustomCountry']] = relationship('CustomCountry', back_populates='user', cascade='all, delete-orphan')
    places_to_visit: Mapped[list['PlaceToVisit']] = relationship('PlaceToVisit', back_populates='user', cascade='all, delete-orphan')
    media: Mapped[list['Medium']] = relationship('Medium',back_populates='user',cascade='all, delete-orphan')
    currencies: Mapped[list['Currency']] = relationship('Currency', back_populates='user', cascade='all, delete-orphan')
    ai_usages: Mapped[list['AiUsage']] = relationship('AiUsage', back_populates='user', cascade='all, delete-orphan')
    trip_plans: Mapped[list['TripPlan']] = relationship('TripPlan', back_populates='user', cascade='all, delete-orphan')

class Journey(BaseModel):
    __tablename__ = 'journeys'
    # A name is unique per user only; two users may both have a "Japan 2027"
    __table_args__: ClassVar[tuple] = (
        UniqueConstraint('user_id', 'name', name='journeys_user_id_name_key'),
        {'extend_existing': True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str] = mapped_column(String, nullable=True)
    scheduled_start_time: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    scheduled_end_time: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    duration_days: Mapped[int] = mapped_column(Integer, nullable=False)
    countries: Mapped[str] = mapped_column(String, nullable=False)

    # Define relationships to children
    stages: Mapped[list['Stage']] = relationship('Stage', back_populates='journey', cascade='all, delete-orphan', order_by='Stage.position')
    costs: Mapped['Costs'] = relationship('Costs', back_populates='journey', uselist=False, cascade='all, delete-orphan')
    analyses: Mapped[list['JourneyAnalysis']] = relationship('JourneyAnalysis', back_populates='journey', cascade='all, delete-orphan')
    
    # Foreign keys to the parent
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    
    # Define the relationship to the parent
    user: Mapped['User'] = relationship('User', back_populates='journeys')
    
    # Many-to-Many relationship with CustomCountry
    custom_countries: Mapped[list['CustomCountry']] = relationship(
        'CustomCountry',
        secondary='journeys_custom_countries',
        back_populates='journeys'
    )

class CustomCountry(BaseModel):
    __tablename__ = 'custom_countries'
    __table_args__: ClassVar[dict] = {'extend_existing': True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    currencies: Mapped[str] = mapped_column(String, nullable=True)
    languages: Mapped[str] = mapped_column(String, nullable=True)
    capital: Mapped[str] = mapped_column(String, nullable=True)
    population: Mapped[int] = mapped_column(Integer, nullable=True)
    region: Mapped[str] = mapped_column(String, nullable=True)
    subregion: Mapped[str] = mapped_column(String, nullable=True)
    wiki_link: Mapped[str] = mapped_column(String, nullable=True)
    visited: Mapped[bool] = mapped_column(Boolean, nullable=True)
    visum_regulations: Mapped[str] = mapped_column(String, nullable=True)
    best_time_to_visit: Mapped[str] = mapped_column(String, nullable=True)
    general_information: Mapped[str] = mapped_column(String, nullable=True)
    
    # Define relationships to children
    places_to_visit: Mapped[list['PlaceToVisit']] = relationship('PlaceToVisit', back_populates='custom_country', cascade='all, delete-orphan')

    # Foreign keys to the parent
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    
    # Define the relationship to the parent
    user: Mapped['User'] = relationship('User', back_populates='custom_countries')
    
    # Many-to-Many relationship with Journey
    journeys: Mapped[list['Journey']] = relationship(
        'Journey',
        secondary='journeys_custom_countries',
        back_populates='custom_countries'
    )

# join table for many-to-many relationship between journeys and custom_countries
class JourneysCustomCountriesLink(BaseModel):
    __tablename__ = 'journeys_custom_countries'
    __table_args__: ClassVar[dict] = {'extend_existing': True}

    journey_id: Mapped[int] = mapped_column(Integer, ForeignKey('journeys.id'), primary_key=True)
    custom_country_id: Mapped[int] = mapped_column(Integer, ForeignKey('custom_countries.id'), primary_key=True)


class Stage(BaseModel):
    """
    One stop of a journey, e.g. a city. Stages follow each other in the order
    of ``position``; their dates are derived from that order and the journey's
    start date. ``country`` is one of the journey's countries.
    """
    __tablename__ = 'stages'
    __table_args__: ClassVar[dict] = {'extend_existing': True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(50), nullable=False)
    scheduled_start_time: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    scheduled_end_time: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    duration_days: Mapped[int] = mapped_column(Integer, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    country: Mapped[str] = mapped_column(String, nullable=False)

    # Define relationships to children
    costs: Mapped['Costs'] = relationship('Costs', back_populates='stage', uselist=False, cascade='all, delete-orphan')
    # Arrivals at this stage, e.g. a flight into the country and a train to the city
    transportations: Mapped[list['Transportation']] = relationship('Transportation', back_populates='stage', cascade='all, delete-orphan', order_by='Transportation.start_time')
    accommodations: Mapped[list['Accommodation']] = relationship('Accommodation', back_populates='stage', cascade='all, delete-orphan')
    activities: Mapped[list['Activity']] = relationship('Activity', back_populates='stage', cascade='all, delete-orphan')
    media: Mapped[list['Medium']] = relationship('Medium', back_populates='stage')

    places_to_visit: Mapped[list['PlaceToVisit']] = relationship(
        'PlaceToVisit',
        secondary='stages_places_to_visit',
        back_populates='stages'
    )

    # Foreign keys to the parent
    journey_id: Mapped[int] = mapped_column(Integer, ForeignKey('journeys.id', ondelete='CASCADE'), nullable=False)

    # Define the relationship to the parent
    journey: Mapped['Journey'] = relationship('Journey', back_populates='stages')


class Costs(BaseModel):
    __tablename__ = 'costs'
    __table_args__: ClassVar[dict] = {'extend_existing': True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    budget: Mapped[float] = mapped_column(Float, nullable=False)
    spent_money: Mapped[float] = mapped_column(Float, nullable=False)
    money_exceeded: Mapped[bool] = mapped_column(Boolean, nullable=False)

    # Foreign keys to the parents
    journey_id: Mapped[int] = mapped_column(Integer, ForeignKey('journeys.id', ondelete='CASCADE'), nullable=True)
    stage_id: Mapped[int] = mapped_column(Integer, ForeignKey('stages.id', ondelete='CASCADE'), nullable=True)

    # Define the relationships to the parents
    journey: Mapped['Journey'] = relationship('Journey', back_populates='costs')
    stage: Mapped['Stage'] = relationship('Stage', back_populates='costs')
    
    # Define relationships to children
    spendings: Mapped[list['Spendings']] = relationship('Spendings', back_populates='costs', cascade='all, delete-orphan')
    

class Spendings(BaseModel):
    __tablename__ = 'spendings'
    __table_args__: ClassVar[dict] = {'extend_existing': True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    date: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    category: Mapped[str] = mapped_column(String, nullable=False)

    # Foreign keys to the parents
    costs_id: Mapped[int] = mapped_column(Integer, ForeignKey('costs.id', ondelete='CASCADE'), nullable=True)

    # Define the relationships to the parents
    costs: Mapped['Costs'] = relationship('Costs', back_populates='spendings')
    

class Transportation(BaseModel):
    __tablename__ = 'transportations'
    __table_args__: ClassVar[dict] = {'extend_existing': True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    type: Mapped[str] = mapped_column(String, nullable=False)
    start_time: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    arrival_time: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    place_of_departure: Mapped[str] = mapped_column(String, nullable=False)
    departure_latitude: Mapped[float] = mapped_column(Float, nullable=True)
    departure_longitude: Mapped[float] = mapped_column(Float, nullable=True)
    place_of_arrival: Mapped[str] = mapped_column(String, nullable=False)
    arrival_latitude: Mapped[float] = mapped_column(Float, nullable=True)
    arrival_longitude: Mapped[float] = mapped_column(Float, nullable=True)
    transportation_costs: Mapped[float] = mapped_column(Float, nullable=False)
    link: Mapped[str] = mapped_column(String, nullable=True)

    # Foreign keys to the parents
    stage_id: Mapped[int] = mapped_column(Integer, ForeignKey('stages.id', ondelete='CASCADE'), nullable=False)

    # Define the relationships to the parents
    stage: Mapped['Stage'] = relationship('Stage', back_populates='transportations')

class Accommodation(BaseModel):
    __tablename__ = 'accommodations'
    __table_args__: ClassVar[dict] = {'extend_existing': True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    latitude: Mapped[float] = mapped_column(Float, nullable=True)
    longitude: Mapped[float] = mapped_column(Float, nullable=True)
    place: Mapped[str] = mapped_column(String, nullable=False)
    costs: Mapped[float] = mapped_column(Float, nullable=False)
    booked: Mapped[bool] = mapped_column(Boolean, nullable=False)
    link: Mapped[str] = mapped_column(String, nullable=True)

    # Foreign keys to the parents
    stage_id: Mapped[int] = mapped_column(Integer, ForeignKey('stages.id', ondelete='CASCADE'), nullable=True)

    # Define the relationships to the parents
    stage: Mapped['Stage'] = relationship('Stage', back_populates='accommodations')

class Activity(BaseModel):
    __tablename__ = 'activities'
    __table_args__: ClassVar[dict] = {'extend_existing': True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str] = mapped_column(String, nullable=True)
    costs: Mapped[float] = mapped_column(Float, nullable=False)
    booked: Mapped[bool] = mapped_column(Boolean, nullable=False)
    place: Mapped[str] = mapped_column(String, nullable=False)
    latitude: Mapped[float] = mapped_column(Float, nullable=True)
    longitude: Mapped[float] = mapped_column(Float, nullable=True)
    link: Mapped[str] = mapped_column(String, nullable=True)

    # Foreign keys to the parents
    stage_id: Mapped[int] = mapped_column(Integer, ForeignKey('stages.id', ondelete='CASCADE'), nullable=True)

    # Define the relationships to the parents
    stage: Mapped['Stage'] = relationship('Stage', back_populates='activities')

class PlaceToVisit(BaseModel):
    __tablename__ = 'places_to_visit'
    __table_args__: ClassVar[dict] = {'extend_existing': True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str] = mapped_column(String, nullable=True)
    visited: Mapped[bool] = mapped_column(Boolean, nullable=False)
    favorite: Mapped[bool] = mapped_column(Boolean, nullable=False)
    latitude: Mapped[float] = mapped_column(Float, nullable=True)
    longitude: Mapped[float] = mapped_column(Float, nullable=True)
    link: Mapped[str] = mapped_column(String, nullable=True)

    # Foreign keys to the parents
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    custom_country_id: Mapped[int] = mapped_column(Integer, ForeignKey('custom_countries.id', ondelete='CASCADE'), nullable=True)

    # Define the relationships to the parents
    user: Mapped['User'] = relationship('User', back_populates='places_to_visit')
    custom_country: Mapped['CustomCountry'] = relationship('CustomCountry', back_populates='places_to_visit')
    
    stages: Mapped[list['Stage']] = relationship(
        'Stage',
        secondary='stages_places_to_visit',
        back_populates='places_to_visit'
    )
    
    # Define relationships to children
    media: Mapped[list['Medium']] = relationship('Medium',back_populates='place_to_visit')
    
class StagesPlacesToVisitLink(BaseModel):
    __tablename__ = 'stages_places_to_visit'
    __table_args__: ClassVar[dict] = {'extend_existing': True}

    stage_id: Mapped[int] = mapped_column(Integer, ForeignKey('stages.id', ondelete='CASCADE'), primary_key=True)
    place_to_visit_id: Mapped[int] = mapped_column(Integer, ForeignKey('places_to_visit.id', ondelete='CASCADE'), primary_key=True)
    
class Medium(BaseModel):
    __tablename__ = 'media'
    __table_args__: ClassVar[dict] = {'extend_existing': True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    medium_type: Mapped[str] = mapped_column(String, nullable=False)
    url: Mapped[str] = mapped_column(String, nullable=False)
    thumbnail_url: Mapped[str] = mapped_column(String, nullable=True)
    favorite: Mapped[bool] = mapped_column(Boolean, nullable=False)
    latitude: Mapped[float] = mapped_column(Float, nullable=True)
    longitude: Mapped[float] = mapped_column(Float, nullable=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    description: Mapped[str] = mapped_column(String, nullable=True)
    duration: Mapped[int] = mapped_column(Integer, nullable=True)
    storage_type: Mapped[str] = mapped_column(String, nullable=False)
    asset_id: Mapped[str] = mapped_column(String, nullable=True)

    # Foreign keys to the parents
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    stage_id: Mapped[int] = mapped_column(Integer, ForeignKey('stages.id', ondelete='SET NULL'), nullable=True)
    place_to_visit_id: Mapped[int] = mapped_column(Integer, ForeignKey('places_to_visit.id', ondelete='SET NULL'), nullable=True)

    # Define the relationships to the parents
    user: Mapped['User'] = relationship('User', back_populates='media')
    stage: Mapped['Stage'] = relationship('Stage', back_populates='media')
    place_to_visit: Mapped['PlaceToVisit'] = relationship('PlaceToVisit', back_populates='media')

class Currency(BaseModel):
    __tablename__ = 'currencies'
    __table_args__: ClassVar[dict] = {'extend_existing': True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String, nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)
    symbol: Mapped[str] = mapped_column(String, nullable=False)
    conversion_rate: Mapped[float] = mapped_column(Float, nullable=False)

    # Foreign keys to the parent
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey('users.id', ondelete='CASCADE'), nullable=False)

    # Define the relationship to the parent
    user: Mapped['User'] = relationship('User', back_populates='currencies')

class AiUsage(BaseModel):
    """
    One paid AI request (e.g. place suggestions): what it was for, which
    model answered and what it cost, so the app can show the total.
    """
    __tablename__ = 'ai_usages'
    __table_args__: ClassVar[dict] = {'extend_existing': True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    feature: Mapped[str] = mapped_column(String(40), nullable=False)
    model: Mapped[str] = mapped_column(String(60), nullable=False)
    cost_usd: Mapped[float] = mapped_column(Float, nullable=False)
    # UTC, without time zone like the other timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    # Foreign key to the parent
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)

    # Define the relationship to the parent
    user: Mapped['User'] = relationship('User', back_populates='ai_usages')


class JourneyAnalysis(BaseModel):
    """
    A saved AI report on a journey's route and schedule, so it can be opened
    again without paying for a new one.
    """
    __tablename__ = 'journey_analyses'
    __table_args__: ClassVar[dict] = {'extend_existing': True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    # [{severity, title, details, stages: [title], stageIds: [id]}], as the
    # app shows them. Always read and written as a whole, hence no own table.
    findings: Mapped[list] = mapped_column(JSON, nullable=False)
    model: Mapped[str] = mapped_column(String(60), nullable=False)
    cost_usd: Mapped[float] = mapped_column(Float, nullable=False)
    # UTC, without time zone like the other timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    # Foreign key to the parent
    journey_id: Mapped[int] = mapped_column(Integer, ForeignKey('journeys.id', ondelete='CASCADE'), nullable=False, index=True)

    # Define the relationship to the parent
    journey: Mapped['Journey'] = relationship('Journey', back_populates='analyses')


class TripPlan(BaseModel):
    """
    A chat with the trip planning agent and the trip draft it wrote.

    The draft becomes a journey only when the user imports it; until then
    nothing in the journey tables changes. A plan that edits an existing
    journey (``base_draft`` set) changes that journey when the user applies
    the draft.
    """
    __tablename__ = 'trip_plans'
    __table_args__: ClassVar[dict] = {'extend_existing': True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(100), nullable=False)
    # 'planning' while the chat goes on, 'imported' once the journey exists,
    # 'applied' once the changes of an edit are in the journey
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    # The conversation as the Claude API needs it again (tool calls, search
    # results ...), read and written as a whole
    messages: Mapped[list] = mapped_column(JSON, nullable=False)
    # What the app shows: [{role: 'user' | 'assistant', text, createdAt}]
    chat: Mapped[list] = mapped_column(JSON, nullable=False)
    # The latest trip draft (see app.services.trip_draft) and its errors
    draft: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    draft_errors: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # Only when editing a journey: the journey as the planner read it (see
    # app.services.trip_edit_service), to show and apply the changes against
    base_draft: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # The turn the agent is working on, or the last one that failed:
    # {status, message, model, startedAt, steps, costUsd, error}; None when idle
    turn: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # Sum of all turns, in USD
    cost_usd: Mapped[float] = mapped_column(Float, nullable=False)
    # UTC, without time zone like the other timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    # Foreign keys to the parents
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    # The imported or edited journey; deleting the journey keeps the chat
    journey_id: Mapped[int | None] = mapped_column(Integer, ForeignKey('journeys.id', ondelete='SET NULL'), nullable=True)

    # Define the relationship to the parent
    user: Mapped['User'] = relationship('User', back_populates='trip_plans')
