"""
Service layer for TravelBuddy.

Services contain the business logic for creating, updating and deleting
journeys and their stages. They are independent of Flask: they take the
user id and plain data, and know nothing about requests or HTTP status codes.

Conventions:

- Services never commit. They only ``flush()``, so the caller decides when a
  unit of work is complete. A route commits after one service call; a future
  bulk import (e.g. a trip plan created by an agent) can call several
  services and commit once, so a failure rolls back everything.
- Services report expected failures by raising the exceptions from
  ``app.services.errors``. The caller maps them to a response.
"""
