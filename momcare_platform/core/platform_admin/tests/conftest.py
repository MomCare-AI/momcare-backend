"""Shared fixtures for the Phase 9 console tests."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from django.conf import settings
from django.core import mail

from momcare_platform.conftest import DEFAULT_PASSWORD
from momcare_platform.core.users.models import Role, User

CONSOLE = "/api/platform-admin"


@pytest.fixture
def platform_admin(db):
    return User.objects.create_user(
        email="root@momcare.test",
        password=DEFAULT_PASSWORD,
        first_name="Root",
        last_name="Admin",
        role=Role.objects.get(code=settings.ROLE_PLATFORM_ADMIN),
        is_email_verified=True,
    )


@pytest.fixture
def root(platform_admin, auth):
    """Authorization headers for the platform admin, signed in through the real login."""
    return auth(platform_admin.email)


@pytest.fixture
def two_hospitals(make_hospital, make_staff):
    """A pending applicant and an approved, staffed hospital."""
    pending = make_hospital("Pending Maternity", status="pending")
    live = make_hospital("Live Maternity")
    provider = make_staff(live.org, settings.ROLE_PROVIDER, "provider@live.test")
    nurse = make_staff(live.org, settings.ROLE_NURSE, "nurse@live.test")
    care_manager = make_staff(live.org, settings.ROLE_CARE_MANAGER, "cm@live.test")
    mail.outbox.clear()
    return SimpleNamespace(
        pending=pending,
        live=live,
        provider=provider,
        nurse=nurse,
        care_manager=care_manager,
    )


def post(client, url, headers, body=None):
    return client.post(url, data=body or {}, content_type="application/json", **headers)
