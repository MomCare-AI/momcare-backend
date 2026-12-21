"""Review batch 56: the last-admin check takes one lock per hospital.

Two admins deactivating (or demoting) each other at the same moment each saw the
other still active, and both succeeded: the hospital was left with no admin. The
check now holds a per-hospital advisory lock to the end of the request's
transaction; here a second connection proves the lock is held."""

import psycopg
import pytest
from django.conf import settings
from django.db import connection

from momcare_platform.core.staff import services as staff_services

pytestmark = pytest.mark.django_db


def _lock_is_free_elsewhere(key: str) -> bool:
    params = connection.get_connection_params()
    params.pop("cursor_factory", None)
    params.pop("context", None)
    with psycopg.connect(
        **{k: v for k, v in params.items() if k in ("dbname", "user", "password", "host", "port")}
    ) as other:
        row = other.execute("SELECT pg_try_advisory_xact_lock(hashtext(%s))", [key]).fetchone()
        assert row is not None
        free = row[0]
        other.rollback()
    return free


def test_the_check_holds_the_hospitals_lock_until_the_transaction_ends(make_hospital, make_staff):
    hospital = make_hospital("Lock Admin Hospital")
    second = make_staff(hospital.org, settings.ROLE_HOSPITAL_ADMIN, "second@lockadmin.test")
    key = staff_services.last_admin_lock_key(hospital.org.pk)
    assert _lock_is_free_elsewhere(key)
    assert staff_services.is_last_hospital_admin(second.staff) is False  # the founder is still active
    # A concurrent deactivation of the founder now waits for this transaction.
    assert not _lock_is_free_elsewhere(key)
    # Another hospital is not held up.
    assert _lock_is_free_elsewhere(staff_services.last_admin_lock_key(make_hospital("Other Lock Hospital").org.pk))
