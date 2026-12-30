# TravelBuddy Backend

**REST API for the TravelBuddy mobile travel planning application.**

This repository contains the Python backend for TravelBuddy. It provides the REST API, authentication, relational data model and business logic used by the React Native mobile client.

The backend is built with **Flask** and **SQLAlchemy** and supports complex multi-stage journeys including destinations, transportation, accommodation, activities, expenses, currencies and travel media.

**Frontend Repository:**  
[TravelBuddy Frontend](https://github.com/Meilocora/TravelBuddy-frontend)

---

## Architecture

The backend acts as the central API and persistence layer of TravelBuddy.

```mermaid
flowchart LR
    A["React Native / Expo<br/>Mobile Client"]
    B["Flask REST API"]
    C["SQLAlchemy ORM"]
    D["Relational Database"]
    E["External Services"]

    A -->|"REST / JSON<br/>JWT"| B
    B --> C
    C --> D
    B --> E
```

The mobile client communicates with the backend through JSON-based REST endpoints. Authentication is handled with JWT access and refresh tokens.

Creating, updating and deleting journeys and stages goes through a **service layer** (`app/services/`). Routes only parse the request, call a service and build the response. Services validate the data, check ownership and change the database, but never commit: the caller decides when a unit of work is complete. This allows several services to be combined into one transaction, e.g. to import a complete trip plan that is either created entirely or not at all.

---

## Tech Stack

| Area                | Technology                                            |
| ------------------- | ----------------------------------------------------- |
| **Language**        | Python 3.12                                           |
| **Web Framework**   | Flask                                                 |
| **ORM**             | SQLAlchemy 2 / Flask-SQLAlchemy                       |
| **API**             | REST / JSON                                           |
| **Authentication**  | JWT access & refresh tokens (PyJWT), bcrypt           |
| **Database**        | PostgreSQL (Neon in production, Docker locally, CI tests), SQLite (local tests) |
| **Geo & Currency**  | geopy, timezonefinder, countryinfo, CurrencyConverter |
| **AI**              | Claude API (`anthropic` SDK): Claude Haiku 5.5 for place suggestions (checked in OpenStreetMap / Nominatim), Claude Sonnet 5.5 for the journey analysis |
| **Testing**         | pytest, pytest-cov                                    |
| **Static Analysis** | Ruff                                                  |
| **CI**              | GitHub Actions                                        |
| **Deployment**      | Render (Gunicorn), Docker Compose locally             |
| **Configuration**   | python-dotenv                                         |

---

## Domain Model

TravelBuddy uses a relational model designed around multi-stage journeys. A
journey is a flat, ordered list of **stages** (e.g. the cities of a trip). Each
stage belongs to one of the journey's countries; stages follow each other in
the order of their `position`, and their dates are derived from that order and
the journey's start date. Consecutive stages share their travel day: a stage
lasts from its arrival day to its departure day, which is the arrival day of
the next stage.

Journey names and stage titles must not repeat among a user's own journeys
and stages (the validators check this; the database enforces unique journey
names per user). Different users can use the same names.

```mermaid
erDiagram
    USER ||--o{ JOURNEY : owns
    USER ||--o{ CUSTOM_COUNTRY : owns
    USER ||--o{ PLACE_TO_VISIT : owns
    USER ||--o{ MEDIUM : owns
    USER ||--o{ CURRENCY : owns
    USER ||--o{ AI_USAGE : "pays for"
    USER ||--o{ TRIP_PLAN : "plans with the agent"

    JOURNEY }o--o{ CUSTOM_COUNTRY : includes

    JOURNEY ||--o{ STAGE : contains

    STAGE ||--o{ TRANSPORTATION : "arrives by"
    STAGE ||--o{ ACTIVITY : contains
    STAGE ||--o{ ACCOMMODATION : contains

    CUSTOM_COUNTRY ||--o{ PLACE_TO_VISIT : contains
    STAGE }o--o{ PLACE_TO_VISIT : includes

    JOURNEY ||--o| COSTS : tracks
    JOURNEY ||--o{ JOURNEY_ANALYSIS : "reviewed in"
    JOURNEY |o--o{ TRIP_PLAN : "imported from"
    STAGE ||--o| COSTS : tracks

    COSTS ||--o{ SPENDING : contains

    STAGE ||--o{ MEDIUM : groups
    PLACE_TO_VISIT ||--o{ MEDIUM : associates
```

- A stage can have **several transportations**: each is an arrival at the stage
  (e.g. a flight into the country, then a train to the city), listed by
  departure time.
- **Costs:** every stage has a budget; all stage budgets together may not
  exceed the journey's budget, and the days all stages cover together
  (counting shared travel days once) not its duration. A stage's spent money is the sum of its transportations,
  accommodation, activities and spendings; the journey's spent money is the
  sum of its stages.
- Removing a country from a journey deletes the stages in that country.
- **AI usage:** every paid AI request is stored with its feature, model and
  cost in USD, so the app can show the total (see [AI costs](#ai-costs)).

The API of the stage model is described in [docs/api-stages.md](docs/api-stages.md).
Until December 2026 journeys had two levels, major stages (one per country)
and minor stages; migration `0002` converts existing data.

---

## API Structure

The API is separated into Flask blueprints based on domain responsibilities.

| Resource       | Base Route        |
| -------------- | ----------------- |
| Authentication | `/auth`           |
| Users          | `/user`           |
| Journeys       | `/journey`        |
| Stages         | `/stage`          |
| Countries      | `/country`        |
| Places         | `/place-to-visit` |
| Transportation | `/transportation` |
| Activities     | `/activity`       |
| Spendings      | `/spending`       |
| Media          | `/medium`         |
| Currencies     | `/currency`       |
| Trip planner   | `/trip-planner`   |

The individual routes provide CRUD operations as well as domain-specific actions such as stage reordering, resource linking and travel-related data processing.

### AI place suggestions

`POST /place-to-visit/suggest-places/<countryId>` returns 8 suggested places to
visit in one of the user's countries. The optional body `{"wishes": "...", "model": "claude-haiku-5-5"}`
steers the choice with wishes (at most 300 characters, e.g. "hiking and food
markets") and picks the model (see [AI model choice](#ai-model-choice)).
Nothing is saved: the app shows the suggestions as a checklist and saves the
chosen ones through `create-place`.

**How it works:** Claude (Claude Haiku 5.5 by default) proposes places from
its own knowledge and checks each one with a `find_place` tool. The backend
runs that tool as a search in [OpenStreetMap](https://www.openstreetmap.org)
through the public Nominatim API, limited to the country. Claude submits its
picks by OpenStreetMap id, and the backend takes **name, coordinates and link
from OpenStreetMap** (the place's website, else its Wikipedia article, else
its OpenStreetMap page). Claude only chooses and writes the descriptions, so
it cannot invent a place or a position. Places the country already has (same
name, or closer than 150 m) are left out. The code is in
`app/services/place_suggestion_service.py` and `app/services/osm_search.py`.

| Status | Meaning |
| ------ | ------- |
| 200 | `{"suggestions": [{name, description, latitude, longitude, link}], "costUsd": 0.01, "model": "claude-haiku-5-5", "attribution": "Data © OpenStreetMap contributors, ODbL 1.0. https://osm.org/copyright"}` |
| 404 | The country does not exist or belongs to another user |
| 502 | Claude could not be reached or returned no usable suggestions; `costUsd` says what the attempt still cost |
| 503 | `ANTHROPIC_API_KEY` is not set, or `PLACE_SUGGESTIONS_MODEL` names a model without known prices |

**OpenStreetMap rules:** the public Nominatim server allows at most one
request per second for the whole application and asks for an identifying
User-Agent and for caching
([usage policy](https://operations.osmfoundation.org/policies/nominatim/)).
`osm_search.py` spaces requests at least 1.1 s apart across all threads,
sends its own User-Agent, caches each query for a day, and stops a run after
20 searches. The data is licensed under the ODbL: wherever suggestions are
shown, the app credits "© OpenStreetMap contributors". Storing the chosen
places in the database is allowed under that license.

**Cost:** every response includes `costUsd`, computed from the token usage the
API reports and the list prices in `PRICES`; OpenStreetMap is free. The app
shows the cost after each search. With Claude Haiku 5.5 a search costs about
one cent. To try a stronger model without a code change, set
`PLACE_SUGGESTIONS_MODEL` to `claude-sonnet-5-5` (about $0.10 to $0.20) or
`claude-opus-5-5` (about $0.20 to $0.40); only models listed in `PRICES` are
accepted, so the cost can always be shown. When prices change, update
`PRICES` in `app/services/claude_common.py`.

A request usually takes 30 seconds to a minute, mostly for the spaced
OpenStreetMap searches and Claude's rounds.

### AI journey analysis

`POST /journey/analyze-journey/<journeyId>` asks Claude (Claude Sonnet 5.5 by
default) to review the **route and schedule** of a journey: the order of the
stages, the days per stage, the travel between stages and gaps or overlaps in
the dates. The optional body `{"model": "<model id>"}` picks the
model (see [AI model choice](#ai-model-choice)). Budget and bookings are left
out on purpose. The journey is not changed: the app shows the result as a report, and the traveller decides what
to change.

Every report is saved in the `journey_analyses` table and deleted together
with its journey. `GET /journey/get-analyses/<journeyId>` returns the latest
10 as `{"analyses": [...]}`, newest first and in the same format as below, so
the app can show them again without a new, paid request.

The backend sends the journey as JSON (stages in order with their dates, how
the traveller arrives at each stage, accommodations, activities and assigned
places, plus today's date so finished stages are not criticised). The answer
is forced into a JSON schema with
[structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs),
so it can always be parsed. The code is in
`app/services/journey_analysis_service.py`.

| Status | Meaning |
| ------ | ------- |
| 200 | `{"summary": "...", "findings": [{"severity": "problem" or "suggestion", "title", "details", "stages": ["Kyoto"], "stageIds": [12]}], "costUsd": 0.06, "model": "claude-sonnet-5-5", "id": 3, "createdAt": "2026-12-21T10:15:00Z"}`. `id` and `createdAt` are missing if the report could not be saved |
| 400 | The journey has no stages yet |
| 404 | The journey does not exist or belongs to another user |
| 502 | Claude could not be reached or returned no usable analysis; `costUsd` says what the attempt still cost |
| 503 | `ANTHROPIC_API_KEY` is not set, or `JOURNEY_ANALYSIS_MODEL` names a model without known prices |

`stages` only contains titles of the journey's stages. `stageIds` holds their
ids in the same order, so the app can open a stage from a report even after it
was renamed. An analysis takes about 20 seconds to a minute and costs roughly 3 to
10 cents with Claude Sonnet 5.5, depending on the size of the journey; set
`JOURNEY_ANALYSIS_MODEL=claude-haiku-5-5` for well under a cent, or
`claude-opus-5-5` for about twice the Sonnet price.

### AI costs

Every AI request that reached Claude is stored in the `ai_usages` table: the
feature (`place_suggestions`, `journey_analysis` or `trip_planner`), the model and the cost in USD. Failed attempts
are stored too if they cost anything. `GET /user/ai-costs` returns the totals,
which the app shows in the profile stats:

```json
{"totalUsd": 0.042, "requests": 5,
 "byFeature": {"place_suggestions": {"totalUsd": 0.042, "requests": 5}}}
```

The costs are computed from the list prices in the code (see above), not taken
from the Anthropic invoice, so small differences are possible. The exact
amounts are in the usage and cost pages of the Anthropic Console.

### AI model choice

Every AI request can name the Claude model it runs on: `"model": "<model id>"`
in its body. The app offers a model picker per feature. Requests without a
model (older app versions) use the feature's default, which
`PLACE_SUGGESTIONS_MODEL`, `JOURNEY_ANALYSIS_MODEL` or `TRIP_PLANNER_MODEL`
can override. A model that is not offered returns 400.

Rough cost of one typical request from list prices, most capable model first
(before any real requests exist, see below):

| Model | Place suggestions | Journey analysis | Trip planner (one planning turn) |
| ----- | ----------------- | ---------------- | -------------------------------- |
| `claude-fable-5-2` | ~64 ¢ | ~32 ¢ | ~$2.30 |
| `claude-opus-5-5` | ~32 ¢ | ~16 ¢ | ~$1.20 |
| `claude-sonnet-5-5` | ~16 ¢ | ~8 ¢ (default) | ~63 ¢ (default) |
| `claude-haiku-5-5` | ~1 ¢ (default) | under 1 ¢ | ~11 ¢ |

The estimates start from the list prices and a typical token use per feature
(`TYPICAL_USAGE` in `app/services/ai_models.py`); every answer reports its
real `costUsd`. The real costs then calibrate the estimates: the latest 100
paid requests of a feature (over all users, from `ai_usages`) are compared
with their list-price estimate, and the median ratio scales the estimate.
A model with at least 3 such requests uses its own ratio, the others the
feature's ratio; the ratio stays between 0.1 and 10, so a few odd requests
cannot make the estimate absurd. `estimateBasedOnRequests` says how many
real requests an estimate rests on (0: list prices only).

`GET /user/ai-models` returns the models with a short comment and these
estimates:

```json
{
  "models": [{"id": "claude-fable-5-2", "name": "Claude Fable 5.2", "description": "Most capable. ..."}, ...],
  "features": {
    "place_suggestions": {"default": "claude-haiku-5-5", "estimatedCostUsd": {"claude-fable-5-2": 0.64, ...}, "estimateBasedOnRequests": 12},
    ...
  }
}
```

To offer another model, add it to `MODELS` there and its prices to `PRICES`
in `app/services/claude_common.py`.

### Trip draft import

`POST /journey/import-draft` creates a complete journey from a **trip draft**:
the journey, its stages in travel order, and per stage an accommodation,
transportations (arrivals), activities and places to visit. It is the first
building block of the planned trip planning agent (see Roadmap), which will
write such drafts; until then they can be written by hand. No AI is involved.

```json
{
  "name": "Portugal Coast", "description": "", "start_date": "2027-05-01",
  "duration_days": 7, "budget": 2000, "countries": ["Portugal"],
  "stages": [{
    "title": "Lisbon", "country": "Portugal", "duration_days": 4, "budget": 800,
    "accommodation": {"place": "Hotel Lisboa", "costs": 300, "link": "", "sources": []},
    "transportations": [{"type": "Plane", "start_time": "2027-05-01T08:00",
      "arrival_time": "2027-05-01T11:30", "place_of_departure": "Frankfurt Airport",
      "departure_latitude": 50.03, "departure_longitude": 8.56,
      "place_of_arrival": "Lisbon Airport", "arrival_latitude": 38.77,
      "arrival_longitude": -9.13, "costs": 150}],
    "activities": [{"name": "Tram 28 ride", "place": "Lisbon", "costs": 3}],
    "places_to_visit": [{"name": "Belem Tower", "latitude": 38.69, "longitude": -9.22}]
  }]
}
```

- Dates and times are ISO 8601. Unknown keys are rejected, so a misspelled
  field is not silently dropped. `sources` (web pages a recommendation is based
  on) is accepted on every part but not saved yet. Only a place to visit
  without a `link` keeps one: its first `http(s)` source of at most 200
  characters becomes its link.
- Every part except the journey may carry an `id`. It is only used when the
  planner edits an existing journey; the import of a new journey ignores it.
- Every part is checked with the same validators as the app's forms, so a
  draft has to follow the same rules (title lengths, unique stage titles,
  stages within the journey's days and budget, coordinates for transportations).
- Countries the user does not have yet are added as custom countries. A place
  the user already has in that country (same name, case ignored) is assigned
  to the stage instead of being created twice.
- Everything is saved in one transaction: if one part is invalid, nothing is
  saved. `?dryRun=true` only checks the draft.

| Status | Meaning |
| ------ | ------- |
| 201 | `{"journeyId": 42}` |
| 200 | Dry run: `{"valid": true}`, nothing saved |
| 400 | `{"errors": [{"location": "stages[0].transportations[1].start_time", "messages": ["..."]}]}`: the errors of all parts at once. Parts of an invalid stage are checked once the stage itself is valid; an invalid journey stops the check |

### Trip planning agent

A chat in which Claude plans a journey with the user and writes it as a
trip draft (see above). The user reviews the draft in the app and imports it;
until then nothing in the journey tables changes. The planner can also
change an existing journey (see [Editing a journey](#editing-a-journey-with-the-planner)).

**How it works** (`app/services/trip_planner_service.py`): each message
starts an agent turn. Claude can use five tools:

| Tool | Runs on | Does |
| ---- | ------- | ---- |
| `web_search`, `web_fetch` | Anthropic's servers | Research routes, accommodations, connections and activities |
| `get_user_context` | this backend | Today's date, the user's journeys (dates, stage titles) and countries; when editing also `journey_to_edit` |
| `geocode` | this backend | Coordinates from OpenStreetMap (at most 40 searches per turn) |
| `save_draft` | this backend | Saves the draft and checks it with a dry run of the real import; the errors go back to Claude, which fixes them and saves again |

The system prompt asks for 3 to 6 places to visit per stage, when editing
per new stage (sights, viewpoints, neighbourhoods, markets ...), each with a short description,
coordinates and the page it was found on, which becomes the place's link
on import if it has no other.

No tool can change a journey, so text on a web page that tries to steer
Claude (prompt injection) can at most change the draft, which the user sees
before importing it. The turn ends when Claude answers the user, after at
most 30 responses. The conversation is stored in the `trip_plans` table in
the form the Claude API needs (tool calls and search results included), so
the next message continues where the last one stopped. Prompt caching makes
the repeated part of the conversation cheap.

**Turns run in the background with live progress**
(`app/routes/trip_planner_routes.py`): sending a message answers at once
with `202` and the plan, whose `turn` is `running`; a thread then lets the
agent work. Claude's responses are streamed, and each tool call is saved as
a step in `turn.steps` as soon as Claude has written it (`search` with the
query, `read` with the website, `analyze`, `context`, `geocode` with the
place, `save_draft`, and `draft_checked` with the number of `problems`),
together with the cost so far. The app polls `GET /trip-planner/plans/<id>`
every few seconds and shows the steps. When the turn is done, the answer is
in `chat` and `turn` is `null`; a failed turn stays as `turn` with `status:
"failed"`, the `error`, its cost and the user's message, so the app can offer
the message again. A connection the app loses meanwhile (screen off, app in
the background) does not stop the turn. A turn stops after 20 minutes; one
still marked as running after 30 minutes was interrupted (server restart or
deploy) and is shown as failed. On Render's free plan the service sleeps
after 15 minutes without requests: the polling app keeps it awake, but a
long turn whose app was closed for that long can be cut off.

| Endpoint | Does |
| -------- | ---- |
| `POST /trip-planner/plans` | Starts a chat: `{"message": "...", "model": "claude-sonnet-5-5"}` → 202 `{"plan"}`; the first turn runs in the background. With `"journeyId": 42` the chat edits that journey (404 if unknown, 409 if it is over) |
| `POST /trip-planner/plans/<id>/messages` | Continues the chat (same body and answer); 409 while a turn is running or after the import or apply |
| `GET /trip-planner/plans` | `{"plans": [{id, title, status, kind, turnStatus, hasDraft, journeyId, costUsd, createdAt, updatedAt}]}`, newest first; `kind` is `new` or `edit`, `status` `planning`, `imported` or `applied`, `turnStatus` `running`, `failed` or `null` |
| `GET /trip-planner/plans/<id>` | `{"plan": {..., "chat": [{role, text, createdAt}], "draft", "draftErrors", "changes", "turn": {status, message, model, startedAt, steps: [{kind, detail, at}], costUsd, error} or null}}`; `changes` only for edits |
| `POST /trip-planner/plans/<id>/import` | Creates the journey from the draft in one transaction → 201 `{"journeyId"}`; 400 with `errors` if the draft is missing or not valid (anymore), 409 if already imported, a turn is running or the plan is an edit |
| `POST /trip-planner/plans/<id>/apply` | Edits only: writes the changes into the journey in one transaction → 200 `{"journeyId"}`; 400 with `errors` if they cannot be applied, 409 if already applied, a turn is running, the plan is not an edit, or the journey was deleted, is over or was changed in the app since the planner read it |
| `DELETE /trip-planner/plans/<id>` | Deletes the chat; an imported journey stays. A running turn finishes without saving, its cost is still recorded |

A failed turn leaves the chat as it was and counts its cost; 503 means
`ANTHROPIC_API_KEY` is not set (then no plan is created). Messages are at
most 2,000 characters. **Duration and cost:** a turn with
research takes one to a few minutes. Web searches cost $0.01 each on top of
the tokens. A full planning turn with Claude Sonnet 5.5 costs very roughly
20 cents to a dollar, depending on the length of the trip and the research;
answers to a short question cost a few cents. These are estimates: every
answer carries its real `costUsd`, and the costs appear in the profile stats.

#### Editing a journey with the planner

A chat started with a `journeyId` changes that journey instead of planning a
new one (`app/services/trip_edit_service.py`, migration `0009` adds
`trip_plans.base_draft`):

1. The journey is exported as a trip draft in which every stage,
   accommodation, transportation, activity and place to visit carries its
   `id`. It is stored as the plan's `base_draft` and given to Claude as
   `journey_to_edit`; Claude gets its own system prompt for edits.
2. Claude saves the complete changed journey with `save_draft`: a part with
   an `id` is kept and changed, a part without one is new, and a part it
   leaves out is removed. A part cannot move to another stage with its id.
3. Every saved draft is checked: the ids must belong to the journey, and the
   changed journey must follow the rules of a new one. For that the check
   deletes the journey inside the transaction, imports the draft as if it
   were new (so its own name and stage titles do not count as taken, and the
   dates are only compared with the other journeys) and rolls everything back.
4. `GET /plans/<id>` returns the `changes`, in the order the app shows them:
   `[{action: "added" | "changed" | "removed", kind: "journey" | "stage" |
   "accommodation" | "transportation" | "activity" | "place", name, stage,
   fields: [{field, old, new}]}]` (`fields` only for changed parts; a stage
   that moved among the others has a `position` field).
5. `POST /plans/<id>/apply` changes the existing rows, so everything the
   draft does not describe stays: spendings, photos, analyses and the
   `visited` and `favorite` marks of places. Dates and costs are
   recalculated. Then the plan is `applied` and takes no more messages.

Safeguards:

- **Changes made in the app meanwhile are not overwritten:** applying first
  compares the journey with `base_draft`. If it differs, nothing is applied
  (409). The next message then continues from the current version: the
  draft written for the old one is dropped and Claude is told to read the
  journey again.
- **Nothing recorded is lost:** stages with spendings or photos cannot be
  removed by the planner. Places to visit are only assigned to stages or
  removed from one, never changed or deleted.
- **During the journey, what already happened stays.** A journey can be
  edited until its last day. Once it has begun, the context tells Claude
  `already_happened` (the stages that are over, the ones under way and the
  transportations that have already started), and the check enforces it:
  the start date stays; stages that are over stay first and unchanged (only
  their budget may change, e.g. to move what was left to a later stage);
  the stages under way follow, keep their ids and last at least until
  today; transportations that have started stay unchanged in their stage.
  New stages can only follow. The kept past transportations are left out of
  the check's import, because the app's rules do not allow a new
  transportation in the past. Journeys that are over get a 409.
- An empty accommodation (the app creates one with every stage) counts as
  none; removing the accommodation empties it instead of deleting the row.

---

## Authentication & Authorization

TravelBuddy uses JWT-based authentication with separate access and refresh tokens.

Protected routes determine the authenticated user from the token rather than accepting a user ID supplied by the client.

### Resource Ownership

Authorization is enforced at resource level.

Ownership checks ensure that authenticated users can only access or modify resources belonging to their own account.

This includes both directly owned resources and nested resources such as:

```text
User
└── Journey
    └── Stage
        ├── Activity
        ├── Accommodation
        └── Transportation
```

Related-resource validation also prevents a user from linking one of their own resources to an object owned by another account.

Ownership validation covers, among others:

- journeys
- stages
- activities
- transportation
- places and custom countries
- media
- currencies
- costs and spendings
- bulk operations
- reorder operations

Foreign resources are treated as unavailable rather than exposing whether an object belonging to another user exists.

---

## Testing

The backend uses **pytest** for automated testing. The suite exercises every
blueprint through Flask's test client, including success paths, validation
failures, missing resources and database errors.

Each test runs against its own **in-memory SQLite database**, so tests are
isolated from each other and never touch a development or production database.
Foreign keys are enforced (`PRAGMA foreign_keys=ON`), as in PostgreSQL, so
`ON DELETE CASCADE` and references to missing rows behave like in production.

SQLite still differs from PostgreSQL in other ways (it stores bytes in a text
column unchanged, and it needs no database driver), so the CI also runs the
whole suite on PostgreSQL 16. To do the same locally, point the tests to empty,
disposable databases; every test drops what it created:

```bash
TEST_DATABASE_URI=postgresql://user:pw@localhost:5432/tests \
MIGRATION_TEST_DATABASE_URI=postgresql://user:pw@localhost:5432/migrations \
python -m pytest -v
```

`MIGRATION_TEST_DATABASE_URI` needs a database of its own, because the
migration tests drop its whole `public` schema. On PostgreSQL, one test that
only SQLite needs is skipped, and the test for the production schema drift of
migration `0003` runs instead.

### Test structure

| File                                 | Purpose                                                    |
| ------------------------------------ | ---------------------------------------------------------- |
| `tests/conftest.py`                  | App, client and auth fixtures, plus shared test data       |
| `tests/helpers.py`                   | `field()`, `raise_error()` and `stub_validation()` helpers |
| `tests/test_<resource>_routes.py`    | Endpoint tests per blueprint, grouped by endpoint          |
| `tests/test_services.py`             | Transaction behavior and errors of the service layer       |
| `tests/test_trip_import.py`          | Importing hand-written trip drafts, including rollback     |
| `tests/test_trip_planner.py`         | The planning agent's loop with a fake Claude, and its endpoints |
| `tests/test_database_setup.py`       | Guards that the test database enforces foreign keys        |
| `tests/test_passwords.py`            | Password hashing, including passwords over 72 bytes        |
| `tests/test_server.py`               | Engine options and the PostgreSQL driver in database URLs  |
| `tests/test_migrations.py`           | Migrations match the models; `0002` converts old data, `0003` aligns the production schema |
| `tests/test_resource_access.py`      | Unit tests for the ownership-aware lookup helpers          |
| `tests/test_authorization.py`        | Ownership checks for delete endpoints                      |
| `tests/test_security_regressions.py` | Regression tests for cross-account access                  |

Two fixtures provide test data:

- `route_graph_data` – one user with a fully populated journey (stages, costs,
  country, place, activity, spending, transportation, medium, currency)
- `ownership_data` – two users with identical resource trees, used to verify
  that one user cannot access the other user's data

Validators are stubbed with `stub_validation()` where a test targets route
behavior rather than validation rules. Known bugs are documented with
`pytest.mark.xfail(strict=True)`, so the test starts failing as a reminder
once the bug is fixed.

### Authorization regression tests

A particular focus is placed on authorization and ownership boundaries.

Regression tests cover scenarios such as:

- accessing or deleting another user's resources
- modifying foreign nested resources
- reordering stages belonging to another user
- linking media to foreign resources
- creating places for foreign countries
- modifying child objects through unrelated parent resources
- preventing updates to one journey from affecting another journey

### Run all tests

```bash
python -m pytest -v
```

### Run tests with coverage

```bash
python -m pytest --cov=app --cov-report=term-missing
```

---

## Code Quality & Continuous Integration

**Ruff** is used for static code analysis and helps detect problems such as:

- undefined variables
- unused imports and variables
- unsafe exception handling
- common Python mistakes
- maintainability issues

Run Ruff locally:

```bash
ruff check .
```

GitHub Actions runs three jobs for every pull request and every push to `main`:
Ruff, the tests on SQLite, and the tests on PostgreSQL 16 (a service container,
see [Testing](#testing)).

Ruff's version is pinned in `requirements-dev.txt`, so that a new Ruff release
with additional rules cannot turn CI red without a code change. Upgrade it
deliberately and fix the new findings in the same change.

Routes catch unexpected errors and answer with a JSON error (usually 500). Each
of these handlers logs the error with its traceback
(`current_app.logger.exception`), so failures show up in the server log, e.g.
in Render's log view. Helpers whose fallback value is the intended result (an
unknown currency gets no exchange rate) are marked with `# noqa: BLE001` and a
reason instead.

This ensures that code quality checks and tests also pass in a clean environment independent of the local development setup.

---

## Project Structure

```text
TravelBuddy-backend/
├── app/
│   ├── routes/
│   │   ├── *_routes.py           # One Flask blueprint per resource
│   │   ├── resource_access.py    # Ownership-aware lookups (get_user_*)
│   │   ├── route_protection.py   # @token_required decorator (JWT check)
│   │   ├── db_util.py            # Shared queries, stage ordering and date recalculation
│   │   └── util.py               # Date parsing, cost calculation, geo and currency helpers
│   │
│   ├── services/
│   │   ├── *_service.py          # Business logic (journeys, stages, countries, draft import, AI features); no commit
│   │   ├── trip_draft.py         # Trip draft schema (Pydantic) and adapter to the form format
│   │   └── errors.py             # NotFoundError, ValidationFailed
│   │
│   ├── validation/               # Form validation per resource
│   └── models.py                 # SQLAlchemy models
│
├── tests/
│   ├── conftest.py               # Fixtures and shared test data
│   ├── helpers.py                # Test helpers
│   └── test_*.py
│
├── .github/
│   └── workflows/tests.yml       # Ruff + pytest CI
├── .env.example
├── docs/
│   └── api-stages.md             # API contract of the stage model (for the frontend)
│
├── migrations/
│   ├── versions/                 # One script per schema change (Alembic revisions)
│   └── env.py                    # Alembic setup, uses the app's database connection
│
├── db.py                         # SQLAlchemy and Flask-Migrate instances, constraint naming
├── server.py                     # App factory (create_app) and dev server
├── Dockerfile
├── docker-compose.yml
├── Procfile                      # Gunicorn start command for PaaS hosting
├── requirements.txt
├── requirements-dev.txt
└── LICENSE
```

---

## Getting Started

### Run locally with Docker Compose

Install Docker Desktop (with the Docker Compose plugin), then run these commands
from the repository root:

```bash
cp .env.example .env
```

In `.env`, replace `SECRET_KEY` with a long random value and set
`POSTGRES_PASSWORD` to an alphanumeric password. Set `GOOGLE_API_KEY` if you
use features that require it. Compose builds the database connection string
itself; `SQLALCHEMY_DATABASE_URI` in `.env` is used only when running Python
directly on your machine.

Start the API and database:

```bash
docker compose up --build -d
docker compose logs -f api
```

The API listens on http://localhost:5001. To stop the services, run
`docker compose down`. The named PostgreSQL volume preserves your data.
`docker compose down -v` also deletes that local database volume.
On every start, the `api` container first applies all pending
[database migrations](#database-migrations) and only then starts Gunicorn; if a
migration fails, the API does not start. This Compose setup uses a separate
local database; it does not copy data from an existing database.
The database is reachable by the API through the Compose hostname `db` and is
not exposed to the host machine.

For Expo running on a physical phone, configure the frontend API address to
your computer's LAN address instead of `localhost`.

### Run without Docker

#### Prerequisites

- Python 3.12+
- pip
- A database supported by SQLAlchemy (e.g. PostgreSQL, or SQLite for quick local tests)

#### Clone the repository

```bash
git clone https://github.com/Meilocora/TravelBuddy-backend.git
cd TravelBuddy-backend
```

#### Create a virtual environment

```bash
python -m venv venv
```

Windows:

```bash
venv\Scripts\activate
```

macOS / Linux:

```bash
source venv/bin/activate
```

#### Install dependencies

```bash
pip install -r requirements.txt
```

For development, testing and linting:

```bash
pip install -r requirements-dev.txt
```

#### Environment configuration

Create a local `.env` file based on the provided example:

```bash
cp .env.example .env
```

Configure the required environment variables:

```env
GOOGLE_API_KEY=your_google_api_key
ANTHROPIC_API_KEY=your_anthropic_api_key   # optional, for the AI features
PLACE_SUGGESTIONS_MODEL=claude-haiku-5-5   # optional, the default
JOURNEY_ANALYSIS_MODEL=claude-sonnet-5-5   # optional, the default
TRIP_PLANNER_MODEL=claude-sonnet-5-5       # optional, the default
HOST=127.0.0.1
SECRET_KEY=your_secure_secret_key
SQLALCHEMY_DATABASE_URI=your_database_connection_string
FLASK_DEBUG=false
PORT=5001
```

Secrets and credentials are intentionally excluded from version control.

#### Run the backend

Create or update the database schema, then start the server:

```bash
flask --app server:create_app db upgrade
python server.py
```

The API will then be available using the configured host and port.

For a production-like run, use Gunicorn (as in the `Dockerfile` and `Procfile`):

```bash
gunicorn --bind 0.0.0.0:5001 --threads 4 "server:create_app()"
```

`--threads 4` lets one worker serve several requests at once, so a slow
request (such as AI place suggestions) neither blocks the others nor runs
into Gunicorn's 30-second timeout for synchronous workers.

### Database migrations

The database schema is managed with [Alembic](https://alembic.sqlalchemy.org/)
through [Flask-Migrate](https://flask-migrate.readthedocs.io/). Every schema
change is a versioned script in `migrations/versions/`; the database records
the revision it is at in the table `alembic_version`. All commands below are run
from the repository root (with Docker Compose, prefix them with
`docker compose run --rm api`).

| Task | Command |
| ---- | ------- |
| Apply all pending migrations | `flask --app server:create_app db upgrade` |
| Show the database's revision | `flask --app server:create_app db current` |
| Create a migration after changing `app/models.py` | `flask --app server:create_app db migrate -m "short description"` |
| Check that models and database match | `flask --app server:create_app db check` |
| Revert the last migration | `flask --app server:create_app db downgrade` |

Review every generated migration before committing it: autogenerate detects
added and removed tables and columns, but data changes (copying or converting
existing rows) have to be written by hand.

**Existing databases created before migrations were introduced** (by
`db.create_all()`) already contain the tables of the first revision `0001`.
Mark them once as being at that revision instead of running it. Do this before
the first start of a version that contains migrations; otherwise the automatic
`db upgrade` tries to create the existing tables and the API does not start.

```bash
pg_dump ... > backup.sql                        # back up first
flask --app server:create_app db stamp 0001      # records the revision, changes no tables
flask --app server:create_app db upgrade         # applies later revisions, if any
flask --app server:create_app db check           # should report no differences
```

If `db check` reports differences, the database had drifted from the models
before; resolve them with a new migration. Migration `0003` does this for the
production database, whose `media` table had been changed by hand. Before
`0002` and `0003` have run, `db check` on production reports these differences.

---

## Deployment

Production runs on two free plans:

| Part | Service | Notes |
| ---- | ------- | ----- |
| API | [Render](https://render.com) web service, native Python runtime | Deploys `main`; free plan sleeps after 15 minutes without requests |
| Database | [Neon](https://neon.tech) PostgreSQL 16 | Direct connection (not the pooled one); suspends after 5 minutes without queries |

After a pause, the first request wakes up both services and can take up to
about a minute; later requests are fast. Choose the Neon region close to the
Render region, as every query crosses between the two.

**Render settings**

| Setting | Value |
| ------- | ----- |
| Build command | `pip install -r requirements.txt` |
| Start command | `flask --app server:create_app db upgrade && gunicorn --bind 0.0.0.0:$PORT --threads 4 "server:create_app()"` |
| Environment | `SQLALCHEMY_DATABASE_URI` (Neon connection string including `?sslmode=require`), `SECRET_KEY`, `GOOGLE_API_KEY`, optionally `ANTHROPIC_API_KEY` for the AI features, and `PLACE_SUGGESTIONS_MODEL` / `JOURNEY_ANALYSIS_MODEL` / `TRIP_PLANNER_MODEL` for requests that name no model |

`.python-version` sets the Python version on Render (a `PYTHON_VERSION`
environment variable would override it). To raise it, change `.python-version`,
the `Dockerfile` and the CI workflow together; Dependabot leaves it alone.

The connection string can be pasted as Neon shows it: `server.py` adds the
installed driver (`postgresql+psycopg2://`), because SQLAlchemy 2.1 would
otherwise look for psycopg 3.

The native runtime ignores the `Dockerfile` and `Procfile`, so the start
command applies pending [migrations](#database-migrations) itself before
Gunicorn starts. If a migration fails, Gunicorn does not start and the previous
deploy stays online; PostgreSQL rolls the failed migration back. A deploy
without new migrations logs `Context impl PostgresqlImpl` and no
`Running upgrade` line.

If Render's auto-deploy is set to wait for CI checks, a failing check (see
[Code Quality](#code-quality--continuous-integration)) holds back the deploy;
trigger it with *Manual Deploy* or set auto-deploy to *On Commit*.

**Idle database connections:** Neon closes the connections of a suspended
database. The app therefore tests every pooled connection before using it and
replaces connections older than five minutes (`pool_pre_ping` and
`pool_recycle` in `server.py`), so the first request after a pause does not
fail.

**Moving the data to another PostgreSQL database** (as done from Render
PostgreSQL to Neon in December 2026): stop changing data in the app, then dump
and restore with a PostgreSQL client of the server's major version, for example
through Docker:

```bash
docker run --rm -v "C:\backup:/backup" postgres:16 pg_dump -Fc --no-owner --no-acl -d "<old URL>" -f /backup/travelbuddy.dump
docker run --rm -v "C:\backup:/backup" postgres:16 pg_restore --no-owner --no-acl -d "<new URL>" /backup/travelbuddy.dump
```

`--no-owner --no-acl` leaves out the old provider's database roles. In Git Bash,
prefix both commands with `MSYS_NO_PATHCONV=1`; otherwise Git Bash rewrites
`/backup/...` into a Windows path. Compare the row counts and the revision in
`alembic_version` in both databases, then point `SQLALCHEMY_DATABASE_URI` to
the new database. Keep dumps outside the repository: they contain user data.

---

## Security Notes

- Secrets are loaded from environment variables and are not committed to the repository.
- Protected endpoints require valid authentication.
- Resource ownership is verified server-side.
- Client-provided foreign keys are validated before relationships are created or modified.
- Database transactions are rolled back when write operations fail.
- Authorization behavior is covered by automated regression tests.

---

## Project Status

TravelBuddy is a personal full-stack portfolio project focused on building and refining a realistic mobile application architecture.

The core API, relational data model, authentication, resource-level authorization and automated security tests are implemented.

Current development focuses primarily on:

- maintainability
- code quality
- testing
- documentation
- API consistency

The project is not currently operated as a production commercial service.

---

## Roadmap

### Planned: Offline Mode (frontend)

Viewing the journey plans without internet, e.g. on a plane. Read-only: changes
still need a connection, which avoids sync conflicts.

- [x] Cache the last successfully loaded journeys, stages, countries and places on the device
- [x] Show the cached data when offline, with a banner showing when it was loaded
- [x] Do not log the user out while offline, even if the access token has expired
- [ ] Cache photos stored in the cloud for offline viewing
- Limits: Google Maps needs a connection for map tiles and routes; offline it shows the markers without a map. Real offline maps would need a different map library.

### Planned: Place Suggestions

The app suggests places worth visiting in a country (sights, well-known
restaurants). The user only confirms the suggestions; confirmed places are
saved as places to visit and linked to the country automatically.

- **Suggestions are a draft:** nothing is saved until the user confirms; the user can accept single suggestions.
- **Facts from OpenStreetMap, not from the LLM:** Claude proposes places and checks them in OpenStreetMap; name, coordinates and link come from OpenStreetMap, Claude only chooses and describes. (Google Places was ruled out: its terms do not allow storing its coordinates for more than 30 days or copying place names into an own database.)
- **No duplicates:** suggestions that match an existing place of the country are left out.

- [x] Endpoint returning suggestions for a country, with name, description, coordinates and link (Claude + OpenStreetMap)
- [x] Chosen suggestions are saved one by one through `create-place`, like manually added places
- [x] Suggestion list with confirm buttons (frontend)
- [x] The cost of every request is stored and shown as a total in the profile stats

The places integration is shared with the Daily Travel Briefing below.

### Planned: Booking.com Integration

Accommodations (and possibly flights) are booked on Booking.com.

- [x] "Search on Booking.com" button on a stage: opens the Booking.com search prefilled with the stage's place and its arrival and departure day as check-in and check-out (shared travel days match Booking.com's dates exactly); needs no API access
- [ ] Optionally the same for flights between consecutive stages
- [ ] Later, if approved as an affiliate partner: search and show hotel offers in the app through Booking.com's partner API. The API is only available to approved partners; check the terms first.

### Planned: Daily Travel Briefing

An opt-in feature that generates a daily briefing for active journeys, so travelers can see at a glance what the next day holds: schedule, weather, restaurants, sights and news.

Design principles:

- **Deterministic pipeline instead of an autonomous agent:** fetch data → filter → summarize. Cheaper, faster and more predictable for a recurring, well-defined task.
- **Facts come from APIs, not from the LLM:** the model only selects and phrases; restaurants, sights and weather are taken from external data sources.
- **Pre-generated and available offline:** briefings are created ahead of time, since connectivity while traveling is often poor.

#### Settings

- [ ] User settings model: opt-in, delivery time, language, home country for news
- [ ] Selectable briefing modules (schedule, weather, restaurants, sights, destination news, home-country news)
- [ ] Endpoints to read and update briefing settings, including ownership checks and tests

#### Data sources

- [ ] Next-day schedule from existing journey data (stage, accommodation, transportation, activities)
- [ ] Weather integration (e.g. Open-Meteo)
- [ ] Places integration for restaurants and sights (Google Places, Foursquare or OpenStreetMap); check pricing and caching terms
- [ ] News integration for destination and home country (e.g. RSS feeds); check licensing terms

#### Generation & delivery

- [ ] Scheduler that generates the briefing the evening before, in the traveler's local timezone
- [ ] LLM summarization with structured output (Pydantic schema)
- [ ] Persist generated briefings and expose them via an endpoint for offline reading in the app
- [ ] Push notification when a new briefing is available (frontend / Expo)

#### Quality & cost

- [ ] Tests with mocked external APIs
- [ ] Evals for briefing quality (relevance, no invented places)
- [ ] Cost control: per-user limits and caching of API responses within the providers' terms

### Later: Briefing Follow-up Agent

- [ ] Chat agent for open follow-up questions on a briefing (e.g. "Rain tomorrow – what are the alternatives?", "Vegan restaurant near my accommodation") using tool calling or LangChain Deep Agents

### Planned: Trip Planning Agent

A chat agent that plans a trip together with the user: it asks about preferences, researches the web for routes, accommodations and sights, and builds a complete journey with stages, accommodations, activities, transportation and places to visit.

Design principles:

- **Draft first, commit on confirmation:** the agent never writes to the journey tables. It builds a trip draft that the app shows as a preview; only when the user confirms is the draft created in a single database transaction. A failed import leaves no partial journey behind, and content from web pages (prompt injection) can at most change the draft.
- **Existing validation as feedback:** drafts are checked with the same validators as the app's forms; validation errors are returned to the agent so it can correct the draft itself.
- **Facts from sources, coordinates from the backend:** recommendations keep their source URLs; coordinates are resolved by geocoding in the backend instead of being generated by the model.
- **User id from the token only:** every tool receives the user id from the JWT on the server; the agent can never choose it.

#### Foundation

- [x] Service layer for journeys and stages that routes and the draft import share (no commit inside services)
- [x] Enforce unique stage titles on create (previously only checked on update)
- [x] Replace major and minor stages with one level of stages
- [x] Adapter from the draft schema to the validators' form format

#### Draft & import

- [x] Trip draft schema (Pydantic) mirroring journey → stages → accommodation, activities, transportation, places to visit, with source URLs
- [x] `trip_plans` table (user, chat, draft as JSON, status), built together with the agent's chat sessions
- [x] Endpoint to import a confirmed draft in one transaction, testable with hand-written drafts before any LLM is involved (`POST /journey/import-draft`, with a dry run)

#### Agent

- [x] Agent with read and draft tools only (`get_user_context`, `geocode`, `save_draft`, which also validates); no tool that commits
- [x] Web research with web search and web fetch, including sources in the draft
- [x] Geocoding of places and accommodations in the backend
- [x] Chat UI with progress updates (frontend / Expo): turns run in the background, the app polls their steps
- [x] Editing existing journeys via chat, with the changes shown against the journey (backend)
- [ ] Editing existing journeys via chat in the app (frontend)

#### Quality & cost

- [ ] Per-user limits for sessions and web searches, token budget per session
- [ ] Evals: drafts pass validation, budget is respected, no invented places

The LLM client, per-user cost limits and the language setting are shared with the Daily Travel Briefing and should be built once for both features.

---

## Related Repository

The React Native / Expo mobile application is available here:

**[TravelBuddy Frontend](https://github.com/Meilocora/TravelBuddy-frontend)**

---

## License

This project is licensed under the [MIT License](LICENSE).
