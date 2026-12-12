# API change: stages replace major and minor stages

This document describes every API change from removing major stages. It is the
contract between backend and frontend: the frontend is adapted against it.

## Model in short

```
Journey ── Stage (title, country, position, dates, costs, accommodation,
                  transportations[], activities[], placesToVisit[], spendings)
```

- A journey has **one flat list of stages**, ordered by `position` (1..n across
  the whole journey). There is no grouping level anymore.
- Every stage has a **`country`**, which must be one of the journey's countries.
  The frontend can still group consecutive stages of the same country for
  display; that grouping is derived, not stored.
- Stage dates are **derived**: stages follow each other in `position` order,
  starting on the journey's start date. The backend recalculates them on
  every create, update, delete and swap.
- Consecutive stages **share their travel day**: a stage lasts from its
  arrival day to its departure day, and the departure day is the arrival day
  of the next stage. `duration_days` counts both days. Example: stage A
  (3 days) 01.–03.10., stage B (2 days) 03.–04.10. So n stages cover
  `sum(duration_days) - (n - 1)` days.
- A stage can have **several transportations**. A transportation is an arrival
  at the stage (departure within ±1 day of the stage start), e.g. a flight into
  the country followed by a train to the city. They are returned sorted by
  departure time.
- **Budgets:** stages keep their budget. All stage budgets of a journey together
  may not exceed the journey's budget, and the days all stages cover (see
  above) may not exceed the journey's duration. The journey's `spent_money` is always the sum
  of its stages' `spent_money` (transportations + accommodation + activities +
  spendings), calculated by the backend.
- `additional_info` no longer exists.

All dates are still strings: dates `dd.mm.yyyy`, date-times `dd.mm.yyyy HH:MM`.
Form payloads keep their shape `{ field: { value, errors, isValid } }`.

## Removed endpoints

| Removed | Replacement |
| ------- | ----------- |
| `POST /major_stage/create-major-stage/<journeyId>` | `POST /stage/create-stage/<journeyId>` |
| `POST /major_stage/update-major-stage/<journeyId>/<majorStageId>` | `POST /stage/update-stage/<journeyId>/<stageId>` |
| `DELETE /major_stage/delete-major-stage/<majorStageId>` | `DELETE /stage/delete-stage/<stageId>` |
| `POST /major_stage/swap-major-stages` | `POST /stage/swap-stages` |
| `POST /minor_stage/create-minor-stage/<majorStageId>` | `POST /stage/create-stage/<journeyId>` |
| `POST /minor_stage/update-minor-stage/<majorStageId>/<minorStageId>` | `POST /stage/update-stage/<journeyId>/<stageId>` |
| `DELETE /minor_stage/delete-minor-stage/<minorStageId>` | `DELETE /stage/delete-stage/<stageId>` |
| `POST /minor_stage/swap-minor-stages` | `POST /stage/swap-stages` |
| `POST /transportation/create-major-stage-transportation/<majorStageId>` | `POST /transportation/create-transportation/<stageId>` |
| `POST /transportation/create-minor-stage-transportation/<minorStageId>` | `POST /transportation/create-transportation/<stageId>` |
| `POST /transportation/update-major-stage-transportation/<majorStageId>/<transportationId>` | `POST /transportation/update-transportation/<stageId>/<transportationId>` |
| `POST /transportation/update-minor-stage-transportation/<minorStageId>/<transportationId>` | `POST /transportation/update-transportation/<stageId>/<transportationId>` |
| `DELETE /transportation/delete-major-stage-transportation/<majorStageId>` | `DELETE /transportation/delete-transportation/<transportationId>` |
| `DELETE /transportation/delete-minor-stage-transportation/<minorStageId>` | `DELETE /transportation/delete-transportation/<transportationId>` |
| `POST /place-to-visit/add-minor-stage-to-place/<placeId>/<minorStageId>` | `POST /place-to-visit/add-stage-to-place/<placeId>/<stageId>` |
| `POST /place-to-visit/remove-minor-stage-from-place/<placeId>/<minorStageId>` | `POST /place-to-visit/remove-stage-from-place/<placeId>/<stageId>` |

Endpoints that only had a minor stage id in the URL keep their path; the id is
now a stage id: `/activity/create-activity/<stageId>`,
`/activity/update-activity/<stageId>/<activityId>`,
`/spending/create-spending/<stageId>`,
`/spending/update-spending/<stageId>/<spendingId>`,
`/place-to-visit/get-available-places-by-country/<stageId>/<countryName>`.

## Stage object

Returned by `GET /journey/get-stages-data` (in `journeys[].stages`), by
create-stage and by update-stage, always in this shape:

```json
{
  "id": 10,
  "title": "Porto",
  "country": { "id": 3, "name": "Portugal", "currencies": ["EUR"], "...": "...", "placesToVisit": [] },
  "position": 1,
  "scheduled_start_time": "01.01.2027",
  "scheduled_end_time": "02.01.2027",
  "duration_days": 2,
  "costs": {
    "budget": 300,
    "spent_money": 235,
    "money_exceeded": false,
    "spendings": [{ "id": 1, "name": "Taxi", "amount": 30, "date": "01.01.2027", "category": "Transport" }]
  },
  "accommodation": { "place": "Hotel Porto", "costs": 100, "booked": false, "latitude": null, "longitude": null, "link": "" },
  "transportations": [ { "...": "transportation object, see below" } ],
  "activities": [{ "id": 1, "name": "Tram 28", "description": null, "costs": 5, "booked": false, "place": "Porto", "latitude": null, "longitude": null, "link": null }],
  "placesToVisit": [{ "countryId": 3, "id": 1, "name": "Ribeira", "description": null, "visited": false, "favorite": false, "latitude": null, "longitude": null, "link": null }]
}
```

- `country` is the user's custom country object (as the major stage's
  `country` was), or `null` if the user has no custom country of that name.
- `accommodation` is `null` only for stages without one (should not occur for
  stages created through the API).
- `transportations` replaces the former single `transportation` and is always a
  list (possibly empty), sorted by departure.

## Journey object

`GET /journey/get-stages-data`: each journey has **`stages`** (list of stage
objects, sorted by position) instead of `majorStages`.

`POST /journey/create-journey` and `POST /journey/update-journey/<journeyId>`:
`stagesIds` replaces `majorStagesIds` (stage ids in position order).

Changed behavior of update-journey:

- Removing a country deletes **all stages in that country** (with their
  transportations, accommodation, activities, spendings); the remaining stages
  are renumbered 1..n and their dates recalculated.
- `costs.spent_money` in the response is the recalculated sum of the
  remaining stages, not the value sent in the form.
- `scheduled_end_time` in the response is a `dd.mm.yyyy` string (before: a
  date-time one day too late).
- Unchanged: invalid form values are answered with **status 200** and
  `journeyFormValues`.

## Stage endpoints (`/stage`)

### `POST /stage/create-stage/<journeyId>`

Form fields (all `{ value, errors, isValid }`):

| Field | Required | Notes |
| ----- | -------- | ----- |
| `title` | yes | 3–50 characters, unique across all journey names and stage titles of the user |
| `country` | yes | **new**; one of the journey's countries |
| `duration_days` | yes | ≥ 1; all stages together ≤ journey duration |
| `position` | yes | 1..n+1; later stages move back |
| `budget` | yes | all stage budgets together ≤ journey budget |
| `spent_money` | yes | ignored, recalculated by the backend |
| `accommodation_place`, `accommodation_costs`, `accommodation_booked`, `accommodation_link`, `accommodation_latitude`, `accommodation_longitude` | partly | as for minor stages before |
| `scheduled_start_time`, `scheduled_end_time` | no | ignored, derived from the order |

Responses:

- `201 { "stage": <stage object> }`
- `400 { "stageFormValues": { ... } }` (was `minorStageFormValues`)
- `404 { "error": "Journey not found" }`
- `500 { "error": "Internal server error" }`

### `POST /stage/update-stage/<journeyId>/<stageId>`

Same fields as create. The country of a stage can be changed freely within
the journey's countries (before, changing a major stage's country deleted its
minor stages).

- `200 { "stage": <stage object> }` (was `{ "minorStage": ... }` built from the
  form; now built from the saved data, incl. recalculated dates and costs)
- `400 { "stageFormValues": { ... } }`
- `404` if the stage does not exist, is not the user's or not in that journey

### `DELETE /stage/delete-stage/<stageId>`

Deletes the stage with everything attached; later stages move forward and
their dates are recalculated. `200` with empty body, `404`, `500`.

### `POST /stage/swap-stages`

Body unchanged: `{ "stagesPositionList": [{ "id": 10, "position": 2 }, ...] }`.
All stages must belong to the same journey (`400` otherwise, `404` if one is
not the user's). Dates are recalculated. `200` with empty body.

## Transportation endpoints (`/transportation`)

Form fields unchanged.

| Endpoint | Success response |
| -------- | ---------------- |
| `POST /transportation/create-transportation/<stageId>` | `201 { "transportation": <transportation>, "backendJourneyId": 1 }` |
| `POST /transportation/update-transportation/<stageId>/<transportationId>` | `200 { "transportation": <transportation>, "backendJourneyId": 1 }` (**was 201**) |
| `DELETE /transportation/delete-transportation/<transportationId>` | `200 { "backendJourneyId": 1 }` |

- Creating no longer replaces anything: each call adds one more arrival.
- Deleting takes the **transportation id** (before: the stage id).
- Errors: `400 { "transportationFormValues": ... }`, `404 { "error": "Stage not found" | "Transportation not found" }`, `500`.
- `backendMajorStageId` no longer exists; use `backendJourneyId` to refresh
  the journey's costs.

Transportation object (same in all responses, including time zone offsets;
offsets are `null` if the place has no coordinates):

```json
{
  "id": 1, "type": "Flight",
  "start_time": "31.12.2026 18:00", "start_time_offset": 1.0,
  "arrival_time": "31.12.2026 21:00", "arrival_time_offset": 0.0,
  "place_of_departure": "Berlin", "departure_latitude": 52.52, "departure_longitude": 13.4,
  "place_of_arrival": "Porto", "arrival_latitude": 41.15, "arrival_longitude": -8.61,
  "transportation_costs": 100, "link": ""
}
```

## Other renamed fields

| Where | Before | After |
| ----- | ------ | ----- |
| Medium form (`/medium/add-medium`, `/medium/update-medium/<id>`) | `minorStageId` | `stageId` |
| Medium objects (`/medium/get-media/...`) | `minorStageId` | `stageId` |
| Place objects (`/place-to-visit/...`) | `minorStageIds` | `stageIds` |
| `GET /place-to-visit/get-available-places-by-country/<stageId>/<country>` with an unknown stage | 500 | `404 { "error": "Stage not found" }` |

## Existing data

The database migration `0002` converts existing journeys; see the docstring of
`migrations/versions/0002_replace_major_and_minor_stages_with_stages.py`. In
short: every minor stage becomes a stage with the same id and its major stage's
country; days of a major stage not covered by minor stages (and major stages
without minor stages) become a stage titled like the major stage, with
budget 0 and an empty accommodation; a major stage's transportation becomes an
arrival of the first stage in that country.
