"""Model fields with behaviour the database owns."""

from __future__ import annotations

from django.db import models


class DerivedTenantForeignKey(models.ForeignKey):
    """A tenant column the database derives, never the application (Phase 13).

    The hottest tables (readings, risk assessments, alerts, alert events) carry
    a copy of their hospital so the RLS policy compares one column instead of
    joining three or four tables per row. A copy can drift; this one cannot,
    because a ``BEFORE INSERT OR UPDATE`` trigger overwrites it on every write
    with the value derived from the row's own chain (pregnancy -> patient ->
    location -> organization), whatever the application sent. Writes from a
    stale in-memory instance (loaded before a transfer, saved after) therefore
    cannot put a row back in the old hospital's tenant.

    ``db_returning`` makes Django read the trigger's value back through
    ``INSERT ... RETURNING``, so a new instance holds the real value with no
    extra query. (Not on UPDATE: an instance saved with a wrong value keeps it in
    memory until ``refresh_from_db()``, but the row itself is right.)

    ``db_constraint=False`` in the models that use it: the value is always
    copied from a foreign-keyed column (``locations_location``), so a second
    foreign key on the hottest insert path would only add a lookup and a
    table-wide validation scan when the column is added.
    """

    db_returning = True
