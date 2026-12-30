"""
Changes an existing journey with a trip draft written by the trip planner.

The journey is exported as a draft (``journey_to_draft``) in which every
stage, accommodation, transportation, activity and place to visit carries
its ``id``. The planner sends back the complete changed draft: a part with
an ``id`` is kept (and changed), a part without one is new, and a part of
the journey that the draft leaves out is removed.

The changes are applied to the existing rows, not by recreating the
journey, so everything the draft does not describe stays: spendings,
photos, analyses, the ``visited`` and ``favorite`` marks of places.

**Checking.** The changed journey must follow the same rules as a new one.
``check_edit`` therefore deletes the journey inside the transaction, imports
the draft as if it were new (so its own name and stage titles do not count
as taken and the dates are checked against the other journeys only) and
rolls everything back. On top of that it checks the ids.

**Applying.** ``apply_edit`` first compares the journey with the version the
planner read (``base``): if it was changed in the app since, nothing is
applied (``JourneyChanged``). Then it checks the draft and changes the rows
directly, without the per-part validators, because the complete result was
already checked. Dates and costs are recalculated at the end.

Places to visit belong to the user and may be assigned to several stages;
the planner only assigns them to stages or removes them from one, it never
changes or deletes a place.

**Journeys under way.** What already happened stays (``past_parts``): the
start date, the stages that are over (only their budget may change), the
stage the traveller is in, which keeps its place and lasts at least until
today, and the transportations that have already started. New stages and
transportations can only follow. The kept past transportations are left out
of the check's import, because the app's rules do not allow a new
transportation in the past.

Like every service, it only flushes: the caller commits or rolls back.
"""

from datetime import date, datetime, timedelta

from app.models import (
    Accommodation,
    Activity,
    Costs,
    Journey,
    JourneysCustomCountriesLink,
    Medium,
    PlaceToVisit,
    Stage,
    Transportation,
)
from app.routes.db_util import recalculate_stage_dates
from app.routes.util import calculate_journey_costs
from app.services import journey_service, trip_import_service
from app.services.errors import ServiceError
from app.services.trip_import_service import DraftRejected
from db import db

# The child lists of a stage in the draft, with the model they stand for
CHILD_LISTS = {
    'transportations': Transportation,
    'activities': Activity,
    'places_to_visit': PlaceToVisit,
}

# Draft keys that are not compared or shown as changes
IGNORED_KEYS = {'id', 'sources', 'stages', 'accommodation', *CHILD_LISTS}


class JourneyChanged(ServiceError):
    """The journey was changed in the app since the planner read it."""


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------


def _text(value) -> str:
    return (value or '').strip()


def _time(value) -> str:
    return value.isoformat()


def _accommodation(accommodation):
    # The app creates an empty accommodation with every stage; that is "none"
    if accommodation is None or not _text(accommodation.place):
        return None
    return {
        'id': accommodation.id,
        'place': _text(accommodation.place),
        'costs': accommodation.costs,
        'booked': accommodation.booked,
        'link': _text(accommodation.link),
        'latitude': accommodation.latitude,
        'longitude': accommodation.longitude,
        'sources': [],
    }


def _transportation(transportation):
    return {
        'id': transportation.id,
        'type': transportation.type,
        'start_time': _time(transportation.start_time),
        'arrival_time': _time(transportation.arrival_time),
        'place_of_departure': _text(transportation.place_of_departure),
        'departure_latitude': transportation.departure_latitude,
        'departure_longitude': transportation.departure_longitude,
        'place_of_arrival': _text(transportation.place_of_arrival),
        'arrival_latitude': transportation.arrival_latitude,
        'arrival_longitude': transportation.arrival_longitude,
        'costs': transportation.transportation_costs,
        'link': _text(transportation.link),
        'sources': [],
    }


def _activity(activity):
    return {
        'id': activity.id,
        'name': _text(activity.name),
        'description': _text(activity.description),
        'place': _text(activity.place),
        'costs': activity.costs,
        'booked': activity.booked,
        'link': _text(activity.link),
        'latitude': activity.latitude,
        'longitude': activity.longitude,
        'sources': [],
    }


def _place(place):
    return {
        'id': place.id,
        'name': _text(place.name),
        'description': _text(place.description),
        'link': _text(place.link),
        'latitude': place.latitude,
        'longitude': place.longitude,
        'sources': [],
    }


def _first_accommodation(stage):
    return min(stage.accommodations, key=lambda item: item.id, default=None)


def journey_to_draft(journey: Journey) -> dict:
    """The journey in the draft format, with the ids of all its parts."""
    return {
        'name': _text(journey.name),
        'description': _text(journey.description),
        'start_date': journey.scheduled_start_time.date().isoformat(),
        'duration_days': journey.duration_days,
        'budget': journey.costs.budget if journey.costs else 0,
        'countries': journey.countries.split(', '),
        'stages': [
            {
                'id': stage.id,
                'title': _text(stage.title),
                'country': stage.country,
                'duration_days': stage.duration_days,
                'budget': stage.costs.budget if stage.costs else 0,
                'accommodation': _accommodation(_first_accommodation(stage)),
                'transportations': [
                    _transportation(item)
                    for item in sorted(stage.transportations, key=lambda item: (item.start_time, item.id))
                ],
                'activities': [_activity(item) for item in sorted(stage.activities, key=lambda item: item.id)],
                'places_to_visit': [_place(item) for item in sorted(stage.places_to_visit, key=lambda item: item.id)],
            }
            for stage in journey.stages
        ],
    }


# ---------------------------------------------------------------------------
# Journeys under way
# ---------------------------------------------------------------------------


def _stage_days(start: date, durations: list[int]) -> list[tuple[date, date]]:
    """
    ``(first day, last day)`` of each stage. Consecutive stages share a day,
    as in ``recalculate_stage_dates``.
    """
    days, current = [], start
    for duration in durations:
        last = current + timedelta(days=duration - 1)
        days.append((current, last))
        current = last
    return days


def past_parts(base: dict, today: date | None = None, now: datetime | None = None) -> dict | None:
    """
    The parts of the journey ``base`` that already happened, or ``None`` if
    nothing did:

    - ``ended_stage_ids``: stages whose last day is before today,
    - ``ongoing_stage_ids``: stages that began before today and end today or later,
    - ``transportation_ids``: transportations that started before ``now``.
    """
    today = today or date.today()
    now = now or datetime.now()
    start = date.fromisoformat(base['start_date'])
    days = _stage_days(start, [stage['duration_days'] for stage in base['stages']])
    ended, ongoing = [], []
    for stage, (first, last) in zip(base['stages'], days, strict=True):
        if last < today:
            ended.append(stage['id'])
        elif first < today:
            ongoing.append(stage['id'])
    transportations = [
        item['id']
        for stage in base['stages']
        for item in stage['transportations']
        if datetime.fromisoformat(item['start_time']) < now
    ]
    if start >= today and not transportations:
        return None
    return {
        'ended_stage_ids': ended,
        'ongoing_stage_ids': ongoing,
        'transportation_ids': transportations,
    }


def has_ended(journey: Journey, today: date | None = None) -> bool:
    """A journey that is over cannot be changed with the planner any more."""
    end = journey.scheduled_end_time or journey.scheduled_start_time + timedelta(days=journey.duration_days - 1)
    return end.date() < (today or date.today())


def _started_stage_errors(base: dict, data: dict, past: dict, today: date) -> list:
    """The stages that have begun stay first, in their order; those that are over stay as they are."""
    started = past['ended_stage_ids'] + past['ongoing_stage_ids']
    if not started:
        return []
    base_stages = {stage['id']: stage for stage in base['stages']}
    new_stages = data['stages']
    if [stage.get('id') for stage in new_stages[:len(started)]] != started:
        titles = ', '.join(f"'{base_stages[stage_id]['title']}' (id {stage_id})" for stage_id in started)
        return [{'location': 'stages', 'messages': [
            (f"The journey is under way: the stages that have begun ({titles}) stay first, "
             "in this order, with their ids. New stages can only follow them.")
        ]}]

    errors = []
    days = _stage_days(date.fromisoformat(data['start_date']), [stage['duration_days'] for stage in new_stages])
    for index, stage_id in enumerate(started):
        old, new, path = base_stages[stage_id], new_stages[index], f'stages[{index}]'
        if stage_id in past['ended_stage_ids']:
            # Only the budget may change, e.g. to move what was left to a later stage
            fields = [field for field in _fields(old, new) if field['field'] != 'budget']
            if fields or _child_changes(old, new, old['title']):
                errors.append({'location': path, 'messages': [
                    f"The stage '{old['title']}' is over and stays as it is; only its budget can change."
                ]})
        elif days[index][1] < today:
            errors.append({'location': f'{path}.duration_days', 'messages': [
                f"The traveller is in this stage; it must last at least until today ({today.isoformat()})."
            ]})
    return errors


def _past_transportation_errors(base: dict, data: dict, past: dict) -> list:
    """Transportations that have started stay unchanged, in their stage, with their ids."""
    locked = set(past['transportation_ids'])
    old = {
        item['id']: (stage['id'], item)
        for stage in base['stages']
        for item in stage['transportations']
        if item['id'] in locked
    }
    new = {
        item.get('id'): (stage.get('id'), item, f'stages[{index}].transportations[{number}]')
        for index, stage in enumerate(data['stages'])
        for number, item in enumerate(stage['transportations'])
        if item.get('id') in locked
    }
    errors = []
    for item_id, (stage_id, item) in old.items():
        message = (f"The transportation '{_label('transportations', item)}' (id {item_id}) has already "
                   "started; keep it unchanged with its id.")
        if item_id not in new:
            errors.append({'location': 'stages', 'messages': [message]})
            continue
        new_stage_id, new_item, path = new[item_id]
        if new_stage_id != stage_id or _fields(item, new_item):
            errors.append({'location': path, 'messages': [message]})
    return errors


def _past_errors(base: dict, data: dict, past: dict | None, today: date) -> list:
    if past is None:
        return []
    errors = []
    if date.fromisoformat(base['start_date']) < today and data['start_date'] != base['start_date']:
        errors.append({'location': 'start_date', 'messages': [
            f"The journey has started; its start date stays {base['start_date']}."
        ]})
    else:
        errors.extend(_started_stage_errors(base, data, past, today))
    errors.extend(_past_transportation_errors(base, data, past))
    return errors


def _without_transportations(data: dict, ids: set) -> dict:
    """A copy of the draft without the transportations ``ids``."""
    return {**data, 'stages': [
        {**stage, 'transportations': [item for item in stage['transportations'] if item.get('id') not in ids]}
        for stage in data['stages']
    ]}


# ---------------------------------------------------------------------------
# Checking
# ---------------------------------------------------------------------------


def _child_owners(base: dict) -> dict:
    """
    ``(list name, id) -> [stage, ...]`` for every child part of the base
    version, accommodations too. Only a place can belong to several stages.
    """
    owners = {}
    for stage in base['stages']:
        if stage['accommodation']:
            owners.setdefault(('accommodation', stage['accommodation']['id']), []).append(stage)
        for name in CHILD_LISTS:
            for item in stage[name]:
                owners.setdefault((name, item['id']), []).append(stage)
    return owners


def _check_child_id(name, item_id, stage_id, owners, path, errors, seen):
    if item_id is None:
        return
    # A place may be assigned to several stages, but only once to each
    key = (name, item_id, stage_id if name == 'places_to_visit' else None)
    if key in seen:
        errors.append({'location': f'{path}.id', 'messages': ['This id is used twice.']})
        return
    seen.add(key)
    stages = owners.get((name, item_id))
    if stages is None:
        errors.append({'location': f'{path}.id', 'messages': ['Unknown id. Leave the id out for a new part.']})
    elif stage_id not in {stage['id'] for stage in stages}:
        errors.append({'location': f'{path}.id', 'messages': [
            (f"Belongs to the stage '{stages[0]['title']}'. To move it, leave it out there "
             "and add it here without id.")
        ]})


def _stage_has_records(stage_id: int) -> bool:
    """True if spendings or photos would be lost with the stage."""
    stage = db.session.get(Stage, stage_id)
    if stage is None:
        return False
    if stage.costs is not None and stage.costs.spendings:
        return True
    media = db.session.execute(
        db.select(Medium.id).filter_by(stage_id=stage_id).limit(1)
    ).first()
    return media is not None


def _id_errors(base: dict, draft) -> list:
    """Ids that do not belong to the journey's version, and stages that must stay."""
    errors = []
    base_stages = {stage['id']: stage for stage in base['stages']}
    owners = _child_owners(base)
    seen_stages, seen_children = set(), set()

    for index, stage in enumerate(draft.stages):
        path = f'stages[{index}]'
        if stage.id is not None:
            if stage.id in seen_stages:
                errors.append({'location': f'{path}.id', 'messages': ['This id is used twice.']})
            elif stage.id not in base_stages:
                errors.append({'location': f'{path}.id', 'messages': [
                    'Unknown stage id. Leave the id out for a new stage.'
                ]})
            seen_stages.add(stage.id)
        if stage.accommodation is not None:
            _check_child_id(
                'accommodation', stage.accommodation.id, stage.id, owners,
                f'{path}.accommodation', errors, seen_children,
            )
        for name in CHILD_LISTS:
            for number, item in enumerate(getattr(stage, name)):
                _check_child_id(name, item.id, stage.id, owners, f'{path}.{name}[{number}]', errors, seen_children)

    for stage_id, stage in base_stages.items():
        if stage_id not in seen_stages and _stage_has_records(stage_id):
            errors.append({'location': 'stages', 'messages': [
                (f"The stage '{stage['title']}' (id {stage_id}) has spendings or photos and "
                "cannot be removed by the planner. Keep it with its id.")
            ]})
    return errors


def check_edit(
    user_id: int, journey_id: int, base: dict, payload,
    today: date | None = None, now: datetime | None = None,
) -> tuple[dict, list]:
    """
    Checks the changed draft ``payload`` against the journey's version ``base``.

    Returns the draft as JSON and the errors (empty if it can be applied).
    Raises ``DraftRejected`` for a malformed draft. Always rolls back: the
    check changes nothing.
    """
    today = today or date.today()
    draft = trip_import_service.parse_draft(payload)
    data = draft.model_dump(mode='json')
    past = past_parts(base, today, now)
    try:
        errors = _id_errors(base, draft)
        errors.extend(_past_errors(base, data, past, today))
        # Past transportations were checked above: they stay as they are
        checked = _without_transportations(data, set(past['transportation_ids'])) if past else data
        # The changed journey as if it were new, without the journey it replaces
        journey_service.delete_journey(user_id, journey_id)
        try:
            trip_import_service.import_draft(user_id, checked)
        except DraftRejected as error:
            errors.extend(error.errors)
    finally:
        db.session.rollback()
    return data, errors


# ---------------------------------------------------------------------------
# Applying
# ---------------------------------------------------------------------------


def _set(row, columns):
    for column, value in columns.items():
        setattr(row, column, value)


def _accommodation_columns(draft):
    if draft is None:
        # Emptied, not deleted: the app expects one accommodation per stage
        return {'place': '', 'costs': 0, 'booked': False, 'link': '', 'latitude': None, 'longitude': None}
    return {
        # Line breaks would break the single-line display in the app
        'place': draft.place.replace('\n', ' ').replace('\r', ' '),
        'costs': draft.costs,
        'booked': draft.booked,
        'link': draft.link,
        'latitude': draft.latitude,
        'longitude': draft.longitude,
    }


def _apply_accommodation(stage, draft):
    accommodation = _first_accommodation(stage)
    if accommodation is None:
        if draft is not None:
            db.session.add(Accommodation(stage_id=stage.id, **_accommodation_columns(draft)))
        return
    # A new accommodation replaces the one the app keeps per stage
    _set(accommodation, _accommodation_columns(draft))


def _apply_children(stage, base_stage, name, drafts, columns):
    """Updates, adds and removes the stage's ``transportations`` or ``activities``."""
    model = CHILD_LISTS[name]
    kept = {item.id for item in drafts if item.id is not None}
    for row in list(getattr(stage, name)):
        # Only parts of the version the planner read; nothing else is removed
        if base_stage is not None and row.id in base_stage['ids'] and row.id not in kept:
            db.session.delete(row)
    for item in drafts:
        if item.id is None:
            db.session.add(model(stage_id=stage.id, **columns(item)))
        else:
            _set(db.session.get(model, item.id), columns(item))


def _apply_places(user_id, stage, base_stage, drafts, country):
    """Assigns new places to the stage and removes left-out ones from it; places stay."""
    kept = {item.id for item in drafts if item.id is not None}
    for place in list(stage.places_to_visit):
        if base_stage is not None and place.id in base_stage['place_ids'] and place.id not in kept:
            stage.places_to_visit.remove(place)
    for number, item in enumerate(drafts):
        if item.id is None:
            # Finds the user's place by name or creates it, like the import
            trip_import_service.add_place(user_id, stage, country, item, f'places_to_visit[{number}]', [])
    db.session.flush()


def _base_index(base: dict) -> dict:
    return {
        stage['id']: {
            'ids': {item['id'] for name in ('transportations', 'activities') for item in stage[name]},
            'place_ids': {item['id'] for item in stage['places_to_visit']},
        }
        for stage in base['stages']
    }


def apply_edit(
    user_id: int, journey: Journey, base: dict, payload,
    today: date | None = None, now: datetime | None = None,
) -> Journey:
    """
    Changes ``journey`` to the draft ``payload``.

    Raises ``JourneyChanged`` if the journey no longer matches ``base`` and
    ``DraftRejected`` with all errors if the draft cannot be applied; the
    caller must then roll back.
    """
    if journey_to_draft(journey) != base:
        raise JourneyChanged('The journey was changed in the app since the planner read it.')
    journey_id = journey.id

    _, errors = check_edit(user_id, journey_id, base, payload, today, now)
    if errors:
        raise DraftRejected(errors)

    # The check rolled back; work on freshly loaded rows
    session = db.session
    journey = session.get(Journey, journey_id)
    draft = trip_import_service.parse_draft(payload)
    countries = trip_import_service.custom_countries(user_id, draft.countries, errors)
    if errors:
        raise DraftRejected(errors)

    journey.name = draft.name
    journey.description = draft.description
    journey.scheduled_start_time = journey.scheduled_start_time.replace(
        year=draft.start_date.year, month=draft.start_date.month, day=draft.start_date.day,
    )
    journey.duration_days = draft.duration_days
    journey.scheduled_end_time = journey.scheduled_start_time + timedelta(days=draft.duration_days - 1)
    journey.countries = ', '.join(draft.countries)
    journey.costs.budget = draft.budget

    session.execute(db.delete(JourneysCustomCountriesLink).where(
        JourneysCustomCountriesLink.journey_id == journey_id
    ))
    for country in countries.values():
        session.add(JourneysCustomCountriesLink(journey_id=journey_id, custom_country_id=country.id))

    base_stages = _base_index(base)
    kept_stages = {stage.id for stage in draft.stages if stage.id is not None}
    for stage in list(journey.stages):
        if stage.id in base_stages and stage.id not in kept_stages:
            session.delete(stage)
    session.flush()
    session.expire(journey, ['stages'])

    for index, stage_draft in enumerate(draft.stages):
        if stage_draft.id is None:
            stage = Stage(journey_id=journey_id, title='', duration_days=1, position=0, country='')
            stage.costs = Costs(budget=0, spent_money=0, money_exceeded=False)
            journey.stages.append(stage)
            session.flush()
        else:
            stage = session.get(Stage, stage_draft.id)
        stage.title = stage_draft.title
        stage.duration_days = stage_draft.duration_days
        stage.country = stage_draft.country
        stage.position = index + 1
        stage.costs.budget = stage_draft.budget

        base_stage = base_stages.get(stage_draft.id)
        _apply_accommodation(stage, stage_draft.accommodation)
        _apply_children(
            stage, base_stage, 'transportations', stage_draft.transportations,
            trip_import_service.transportation_columns,
        )
        _apply_children(stage, base_stage, 'activities', stage_draft.activities, trip_import_service.activity_columns)
        _apply_places(user_id, stage, base_stage, stage_draft.places_to_visit, countries[stage_draft.country])

    session.flush()
    session.expire(journey, ['stages'])
    recalculate_stage_dates(journey)
    calculate_journey_costs(journey.costs)
    session.flush()
    return journey


# ---------------------------------------------------------------------------
# What changes, for the app
# ---------------------------------------------------------------------------


def _label(kind: str, item: dict) -> str:
    if kind == 'accommodation':
        return item.get('place', '')
    if kind == 'transportations':
        return f"{item.get('type', '')}: {item.get('place_of_departure', '')} → {item.get('place_of_arrival', '')}"
    if kind == 'stage':
        return item.get('title', '')
    return item.get('name', '')


# Kinds as the app names them
KIND_NAMES = {
    'stage': 'stage',
    'accommodation': 'accommodation',
    'transportations': 'transportation',
    'activities': 'activity',
    'places_to_visit': 'place',
}


def _fields(old: dict, new: dict) -> list:
    return [
        {'field': key, 'old': old.get(key), 'new': new.get(key)}
        for key in new
        if key not in IGNORED_KEYS and old.get(key) != new.get(key)
    ]


def _change(action, kind, item, stage_title, fields=None):
    change = {'action': action, 'kind': KIND_NAMES.get(kind, kind), 'name': _label(kind, item), 'stage': stage_title}
    if fields is not None:
        change['fields'] = fields
    return change


def _child_changes(old_stage, new_stage, stage_title):
    changes = []
    old_accommodation = old_stage['accommodation'] if old_stage else None
    new_accommodation = new_stage.get('accommodation')
    if old_accommodation and not new_accommodation:
        changes.append(_change('removed', 'accommodation', old_accommodation, stage_title))
    elif new_accommodation and (not old_accommodation or new_accommodation.get('id') != old_accommodation['id']):
        if old_accommodation:
            changes.append(_change('removed', 'accommodation', old_accommodation, stage_title))
        changes.append(_change('added', 'accommodation', new_accommodation, stage_title))
    elif new_accommodation and (fields := _fields(old_accommodation, new_accommodation)):
        changes.append(_change('changed', 'accommodation', new_accommodation, stage_title, fields))

    for name in CHILD_LISTS:
        old_items = {item['id']: item for item in (old_stage[name] if old_stage else [])}
        new_items = new_stage.get(name) or []
        kept = {item.get('id') for item in new_items}
        for item in new_items:
            old = old_items.get(item.get('id'))
            if old is None:
                changes.append(_change('added', name, item, stage_title))
            # A kept place stays as it is, whatever the draft says about it
            elif name != 'places_to_visit' and (fields := _fields(old, item)):
                changes.append(_change('changed', name, item, stage_title, fields))
        for item_id, item in old_items.items():
            if item_id not in kept:
                changes.append(_change('removed', name, item, stage_title))
    return changes


def describe_changes(base: dict, draft: dict) -> list:
    """
    What applying ``draft`` changes in the journey ``base``, in the order the
    app shows it: the journey, then stage by stage. Each change is
    ``{action: added|changed|removed, kind, name, stage, fields?}``; ``fields``
    lists ``{field, old, new}`` for a changed part.
    """
    changes = []
    if fields := _fields(base, draft):
        changes.append({'action': 'changed', 'kind': 'journey', 'name': draft.get('name', ''),
                        'stage': None, 'fields': fields})

    old_stages = {stage['id']: stage for stage in base['stages']}
    new_stages = draft.get('stages') or []
    old_order = [stage['id'] for stage in base['stages'] if stage['id'] in {s.get('id') for s in new_stages}]
    new_order = [stage.get('id') for stage in new_stages if stage.get('id') in old_stages]

    for stage in new_stages:
        title = stage.get('title', '')
        old = old_stages.get(stage.get('id'))
        if old is None:
            changes.append(_change('added', 'stage', stage, title))
        else:
            fields = _fields(old, stage)
            # Reported only if the stage moved among the kept stages, not
            # because a stage was added or removed before it
            if old_order.index(old['id']) != new_order.index(old['id']):
                fields.append({'field': 'position', 'old': old_order.index(old['id']) + 1,
                               'new': new_order.index(old['id']) + 1})
            if fields:
                changes.append(_change('changed', 'stage', stage, title, fields))
        changes.extend(_child_changes(old, stage, title))

    kept = {stage.get('id') for stage in new_stages}
    for stage_id, stage in old_stages.items():
        if stage_id not in kept:
            changes.append(_change('removed', 'stage', stage, stage['title']))
    return changes
