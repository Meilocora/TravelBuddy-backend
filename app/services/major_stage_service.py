"""Business logic for major stages. See ``app.services`` for the conventions."""

from app.models import Costs, MajorStage, MinorStage
from app.routes.db_util import adjust_stages_orders, recalculate_major_stage_dates
from app.routes.resource_access import get_user_journey, get_user_major_stage
from app.routes.util import calculate_journey_costs, get_users_stages_titles
from app.services.errors import NotFoundError, ValidationFailed
from app.validation.major_stage_validation import MajorStageValidation
from db import db


def _costs_of_major_stages(major_stages):
    return [
        db.session.execute(db.select(Costs).filter_by(major_stage_id=stage.id)).scalars().first()
        for stage in major_stages
    ]


def _journey_costs(journey_id):
    return db.session.execute(db.select(Costs).filter_by(journey_id=journey_id)).scalars().first()


def create_major_stage(user_id, journey_id, data):
    """
    Validates ``data`` and adds a major stage with its costs to the journey.

    Later stages move back one position if the new stage is inserted between
    them, and the dates of all stages are recalculated. Returns the new major
    stage. Raises ``NotFoundError`` or ``ValidationFailed``.
    """
    journey = get_user_journey(user_id, journey_id)
    if journey is None:
        raise NotFoundError('Journey not found')

    existing_major_stages = db.session.execute(
        db.select(MajorStage).filter_by(journey_id=journey_id)
    ).scalars().all()
    assigned_titles = get_users_stages_titles(user_id)

    form_values, is_valid = MajorStageValidation.validate_major_stage(
        data,
        existing_major_stages,
        _costs_of_major_stages(existing_major_stages),
        _journey_costs(journey_id),
        assigned_titles,
        journey,
    )
    if not is_valid:
        raise ValidationFailed(form_values)

    position = int(data['position']['value'])
    if position <= len(existing_major_stages):
        adjust_stages_orders(existing_major_stages, position)

    new_major_stage = MajorStage(
        title=data['title']['value'],
        duration_days=int(data['duration_days']['value']),
        additional_info=data['additional_info']['value'],
        country=data['country']['value'],
        position=data['position']['value'],
        journey_id=journey_id,
    )
    journey.major_stages.append(new_major_stage)
    db.session.add(new_major_stage)

    recalculate_major_stage_dates(journey)
    db.session.flush()

    db.session.add(Costs(
        major_stage_id=new_major_stage.id,
        budget=data['budget']['value'],
        spent_money=0,
        money_exceeded=False,
    ))
    db.session.flush()
    return new_major_stage


def update_major_stage(user_id, journey_id, major_stage_id, data):
    """
    Validates ``data`` and updates the major stage.

    If the country changes, the stage's minor stages are deleted, because
    they belong to the old country. Positions and dates of all stages in the
    journey are recalculated. Returns the updated major stage. Raises
    ``NotFoundError`` or ``ValidationFailed``.
    """
    major_stage = get_user_major_stage(user_id, major_stage_id, journey_id=journey_id)
    if major_stage is None:
        raise NotFoundError('Major stage not found')

    journey = major_stage.journey
    minor_stages = db.session.execute(
        db.select(MinorStage).filter_by(major_stage_id=major_stage_id)
    ).scalars().all()
    other_major_stages = db.session.execute(
        db.select(MajorStage).filter(MajorStage.id != major_stage_id, MajorStage.journey_id == journey_id)
    ).scalars().all()
    assigned_titles = get_users_stages_titles(user_id)

    form_values, is_valid = MajorStageValidation.validate_major_stage_update(
        data,
        other_major_stages,
        _costs_of_major_stages(other_major_stages),
        _journey_costs(journey_id),
        minor_stages,
        assigned_titles,
        major_stage,
        journey,
    )
    if not is_valid:
        raise ValidationFailed(form_values)

    if form_values['country']['value'] != major_stage.country:
        for minor_stage in major_stage.minor_stages:
            db.session.delete(minor_stage)

    money_exceeded = float(form_values['budget']['value']) < float(form_values['spent_money']['value'])

    adjust_stages_orders(other_major_stages, data['position']['value'], major_stage.position)

    major_stage.title = data['title']['value']
    major_stage.duration_days = int(data['duration_days']['value'])
    major_stage.additional_info = data['additional_info']['value']
    major_stage.country = data['country']['value']
    major_stage.position = data['position']['value']
    db.session.flush()

    recalculate_major_stage_dates(journey)

    db.session.execute(db.update(Costs).where(Costs.major_stage_id == major_stage_id).values(
        budget=data['budget']['value'],
        spent_money=data['spent_money']['value'],
        money_exceeded=money_exceeded,
    ))
    db.session.flush()
    return major_stage


def delete_major_stage(user_id, major_stage_id):
    """
    Deletes the major stage with its minor stages.

    Later stages move forward one position, and the dates and spent money of
    the journey are recalculated. Raises ``NotFoundError``.
    """
    major_stage = get_user_major_stage(user_id, major_stage_id)
    if major_stage is None:
        raise NotFoundError('Major stage not found')

    journey = major_stage.journey
    journey_costs = _journey_costs(journey.id)

    if major_stage.position < len(journey.major_stages):
        later_major_stages = [
            other for other in journey.major_stages if other.position > major_stage.position
        ]
        adjust_stages_orders(later_major_stages, 999, major_stage.position)

    db.session.delete(major_stage)
    db.session.flush()

    recalculate_major_stage_dates(journey)
    calculate_journey_costs(journey_costs)
    db.session.flush()
