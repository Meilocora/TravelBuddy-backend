"""Business logic for stages. See ``app.services`` for the conventions."""

from app.models import Accommodation, Costs, Stage
from app.routes.db_util import adjust_stages_orders, recalculate_stage_dates
from app.routes.resource_access import get_user_journey, get_user_stage
from app.routes.util import calculate_journey_costs, get_users_stages_titles
from app.services.errors import NotFoundError, ValidationFailed
from app.validation.stage_validation import StageValidation
from db import db


def _costs_of_stages(stages):
    return [
        db.session.execute(db.select(Costs).filter_by(stage_id=stage.id)).scalars().first()
        for stage in stages
    ]


def _journey_costs(journey_id):
    return db.session.execute(db.select(Costs).filter_by(journey_id=journey_id)).scalars().first()


def _accommodation_values(data):
    """Extracts the accommodation columns from the form data."""
    return {
        # Line breaks would break the single-line display in the app
        'place': data['accommodation_place']['value'].replace('\n', ' ').replace('\r', ' '),
        'costs': data['accommodation_costs']['value'],
        'booked': data['accommodation_booked']['value'],
        'latitude': data.get('accommodation_latitude', {}).get('value', None),
        'longitude': data.get('accommodation_longitude', {}).get('value', None),
        'link': data['accommodation_link']['value'],
    }


def create_stage(user_id, journey_id, data):
    """
    Validates ``data`` and adds a stage with its accommodation and costs to the journey.

    Later stages move back one position if the new stage is inserted between
    them; dates and the journey's spent money are recalculated. Returns the
    new stage. Raises ``NotFoundError`` or ``ValidationFailed``.
    """
    journey = get_user_journey(user_id, journey_id)
    if journey is None:
        raise NotFoundError('Journey not found')

    existing_stages = db.session.execute(
        db.select(Stage).filter_by(journey_id=journey_id)
    ).scalars().all()

    form_values, is_valid = StageValidation.validate_stage(
        data,
        existing_stages,
        _costs_of_stages(existing_stages),
        _journey_costs(journey_id),
        get_users_stages_titles(user_id),
        journey,
    )
    if not is_valid:
        raise ValidationFailed(form_values)

    position = int(data['position']['value'])
    if position <= len(existing_stages):
        adjust_stages_orders(existing_stages, position)

    new_stage = Stage(
        title=data['title']['value'],
        duration_days=int(data['duration_days']['value']),
        position=position,
        country=data['country']['value'],
        journey_id=journey_id,
    )
    journey.stages.append(new_stage)
    db.session.add(new_stage)
    db.session.flush()

    recalculate_stage_dates(journey)

    db.session.add(Accommodation(stage_id=new_stage.id, **_accommodation_values(data)))
    db.session.add(Costs(
        stage_id=new_stage.id,
        budget=data['budget']['value'],
        spent_money=0,
        money_exceeded=False,
    ))
    db.session.flush()

    calculate_journey_costs(_journey_costs(journey_id))
    db.session.flush()
    return new_stage


def update_stage(user_id, journey_id, stage_id, data):
    """
    Validates ``data`` and updates the stage and its accommodation.

    Positions and dates of the journey's stages and the spent money are
    recalculated. Returns the updated stage. Raises ``NotFoundError`` or
    ``ValidationFailed``.
    """
    stage = get_user_stage(user_id, stage_id, journey_id=journey_id)
    if stage is None:
        raise NotFoundError('Stage not found')

    journey = stage.journey
    other_stages = db.session.execute(
        db.select(Stage).filter(Stage.id != stage_id, Stage.journey_id == journey_id)
    ).scalars().all()

    form_values, is_valid = StageValidation.validate_stage(
        data,
        other_stages,
        _costs_of_stages(other_stages),
        _journey_costs(journey_id),
        get_users_stages_titles(user_id),
        journey,
        stage,
    )
    if not is_valid:
        raise ValidationFailed(form_values)

    position = int(data['position']['value'])
    adjust_stages_orders(other_stages, position, stage.position)

    stage.title = data['title']['value']
    stage.duration_days = int(data['duration_days']['value'])
    stage.position = position
    stage.country = data['country']['value']
    db.session.flush()

    accommodation = db.session.execute(
        db.select(Accommodation).filter_by(stage_id=stage_id)
    ).scalars().first()
    if accommodation is None:
        db.session.add(Accommodation(stage_id=stage_id, **_accommodation_values(data)))
    else:
        for column, value in _accommodation_values(data).items():
            setattr(accommodation, column, value)

    recalculate_stage_dates(journey)

    stage_costs = db.session.execute(db.select(Costs).filter_by(stage_id=stage_id)).scalars().first()
    stage_costs.budget = data['budget']['value']

    # Also recalculates the stage's spent money and whether its budget is exceeded
    calculate_journey_costs(_journey_costs(journey_id))
    db.session.flush()
    return stage


def delete_stage(user_id, stage_id):
    """
    Deletes the stage with its accommodation, transportations, activities and costs.

    Later stages move forward one position; dates and the journey's spent
    money are recalculated. Raises ``NotFoundError``.
    """
    stage = get_user_stage(user_id, stage_id)
    if stage is None:
        raise NotFoundError('Stage not found')

    journey = stage.journey
    later_stages = [other for other in journey.stages if other.position > stage.position]
    adjust_stages_orders(later_stages, 999, stage.position)

    db.session.delete(stage)
    db.session.flush()

    recalculate_stage_dates(journey)
    calculate_journey_costs(_journey_costs(journey.id))
    db.session.flush()
