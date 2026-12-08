"""Business logic for minor stages. See ``app.services`` for the conventions."""

from app.models import Accommodation, Costs, MinorStage
from app.routes.db_util import adjust_stages_orders, recalculate_minor_stage_dates
from app.routes.resource_access import get_user_major_stage, get_user_minor_stage
from app.routes.util import calculate_journey_costs, get_users_stages_titles
from app.services.errors import NotFoundError, ValidationFailed
from app.validation.minor_stage_validation import MinorStageValidation
from db import db


def _costs_of_minor_stages(minor_stages):
    return [
        db.session.execute(db.select(Costs).filter_by(minor_stage_id=stage.id)).scalars().first()
        for stage in minor_stages
    ]


def _major_stage_costs(major_stage_id):
    return db.session.execute(db.select(Costs).filter_by(major_stage_id=major_stage_id)).scalars().first()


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


def create_minor_stage(user_id, major_stage_id, data):
    """
    Validates ``data`` and adds a minor stage with its accommodation and
    costs to the major stage.

    Later stages move back one position if the new stage is inserted between
    them; dates and the journey's spent money are recalculated. Returns the
    new minor stage. Raises ``NotFoundError`` or ``ValidationFailed``.
    """
    major_stage = get_user_major_stage(user_id, major_stage_id)
    if major_stage is None:
        raise NotFoundError('Major stage not found')

    existing_minor_stages = db.session.execute(
        db.select(MinorStage).filter_by(major_stage_id=major_stage_id)
    ).scalars().all()
    assigned_titles = get_users_stages_titles(user_id)

    form_values, is_valid = MinorStageValidation.validate_minor_stage(
        data,
        existing_minor_stages,
        _costs_of_minor_stages(existing_minor_stages),
        _major_stage_costs(major_stage_id),
        assigned_titles,
        major_stage,
    )
    if not is_valid:
        raise ValidationFailed(form_values)

    position = int(data['position']['value'])
    if position <= len(existing_minor_stages):
        adjust_stages_orders(existing_minor_stages, position)

    new_minor_stage = MinorStage(
        title=data['title']['value'],
        duration_days=int(data['duration_days']['value']),
        position=data['position']['value'],
        major_stage_id=major_stage_id,
    )
    major_stage.minor_stages.append(new_minor_stage)
    db.session.add(new_minor_stage)

    recalculate_minor_stage_dates(major_stage)
    db.session.flush()

    db.session.add(Accommodation(minor_stage_id=new_minor_stage.id, **_accommodation_values(data)))
    db.session.add(Costs(
        minor_stage_id=new_minor_stage.id,
        budget=data['budget']['value'],
        spent_money=0,
        money_exceeded=False,
    ))

    calculate_journey_costs(_journey_costs(major_stage.journey_id))
    db.session.flush()
    return new_minor_stage


def update_minor_stage(user_id, major_stage_id, minor_stage_id, data):
    """
    Validates ``data`` and updates the minor stage and its accommodation.

    Positions and dates of the stages in the major stage and the journey's
    spent money are recalculated. Returns the updated minor stage. Raises
    ``NotFoundError`` or ``ValidationFailed``.
    """
    minor_stage = get_user_minor_stage(user_id, minor_stage_id, major_stage_id=major_stage_id)
    if minor_stage is None:
        raise NotFoundError('Minor stage not found')

    major_stage = minor_stage.major_stage
    other_minor_stages = db.session.execute(
        db.select(MinorStage).filter(MinorStage.id != minor_stage_id, MinorStage.major_stage_id == major_stage_id)
    ).scalars().all()
    assigned_titles = get_users_stages_titles(user_id)

    form_values, is_valid = MinorStageValidation.validate_minor_stage(
        data,
        other_minor_stages,
        _costs_of_minor_stages(other_minor_stages),
        _major_stage_costs(major_stage_id),
        assigned_titles,
        major_stage,
        minor_stage,
    )
    if not is_valid:
        raise ValidationFailed(form_values)

    money_exceeded = float(form_values['budget']['value']) < float(form_values['spent_money']['value'])

    adjust_stages_orders(other_minor_stages, data['position']['value'], minor_stage.position)

    minor_stage.title = data['title']['value']
    minor_stage.duration_days = int(data['duration_days']['value'])
    minor_stage.position = data['position']['value']
    db.session.flush()

    accommodation = db.session.execute(
        db.select(Accommodation).filter_by(minor_stage_id=minor_stage_id)
    ).scalars().first()
    if accommodation is None:
        db.session.add(Accommodation(minor_stage_id=minor_stage_id))

    db.session.execute(db.update(Accommodation).where(Accommodation.minor_stage_id == minor_stage_id).values(
        minor_stage_id=minor_stage_id,
        **_accommodation_values(data),
    ))

    recalculate_minor_stage_dates(major_stage)

    db.session.execute(db.update(Costs).where(Costs.minor_stage_id == minor_stage_id).values(
        budget=data['budget']['value'],
        spent_money=data['spent_money']['value'],
        money_exceeded=money_exceeded,
    ))

    calculate_journey_costs(_journey_costs(major_stage.journey_id))
    db.session.flush()
    return minor_stage


def delete_minor_stage(user_id, minor_stage_id):
    """
    Deletes the minor stage with its accommodation, activities and costs.

    Later stages move forward one position; dates and the journey's spent
    money are recalculated. Raises ``NotFoundError``.
    """
    minor_stage = get_user_minor_stage(user_id, minor_stage_id)
    if minor_stage is None:
        raise NotFoundError('Minor stage not found')

    major_stage = minor_stage.major_stage
    journey_costs = _journey_costs(major_stage.journey_id)

    if minor_stage.position < len(major_stage.minor_stages):
        later_minor_stages = [
            other for other in major_stage.minor_stages if other.position > minor_stage.position
        ]
        adjust_stages_orders(later_minor_stages, 999, minor_stage.position)

    db.session.delete(minor_stage)
    db.session.flush()

    recalculate_minor_stage_dates(major_stage)
    calculate_journey_costs(journey_costs)
    db.session.flush()
