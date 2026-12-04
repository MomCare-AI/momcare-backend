"""Fixtures for the Phase 20 content console tests."""

from __future__ import annotations

import pytest
from django.conf import settings

from momcare_platform.conftest import DEFAULT_PASSWORD
from momcare_platform.core.users.models import Role, User

CONSOLE = "/api/platform-admin/content"


def make_platform_admin(email: str) -> User:
    return User.objects.create_user(
        email=email,
        password=DEFAULT_PASSWORD,
        first_name="Root",
        last_name="Admin",
        role=Role.objects.get(code=settings.ROLE_PLATFORM_ADMIN),
        is_email_verified=True,
    )


@pytest.fixture
def root_user(db):
    return make_platform_admin("root@content.test")


@pytest.fixture
def root(root_user, auth):
    return auth(root_user.email)


@pytest.fixture
def second_root(db, auth):
    user = make_platform_admin("second@content.test")
    return user, auth(user.email)
