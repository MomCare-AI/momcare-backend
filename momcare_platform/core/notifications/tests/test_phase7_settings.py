"""Phase 7 email settings, resolved in a fresh interpreter (as in
``core/common/tests/test_phase2_settings.py``): the live API must start with
alert emails OFF, and outside production they are ON only behind the
test-inbox redirect."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]

PROBE = """
import json, importlib, os
module = importlib.import_module(os.environ["PROBE_SETTINGS"])
print(json.dumps({
    "is_production": module.MOMCARE_IS_PRODUCTION,
    "alert_emails": module.MOMCARE_ALERT_EMAILS_ENABLED,
    "test_inbox": module.MOMCARE_TEST_INBOX,
    "presence_hours": module.MOMCARE_PRESENCE_LINK_HOURS,
}))
"""

PRODUCTION_ENV = {
    "DJANGO_SECRET_KEY": "test-secret-key-not-used-for-anything-real-0123456789",
    "DJANGO_ADMIN_URL": "test-admin/",
    "DJANGO_ALLOWED_HOSTS": "example.test",
    "DATABASE_URL": "postgres://u:p@localhost:5432/db",
    "DJANGO_EMAIL_HOST_USER": "resend",
    "DJANGO_EMAIL_HOST_PASSWORD": "re_not_a_real_key",
    "DJANGO_READ_DOT_ENV_FILE": "False",
}


def resolve(settings_module: str, **extra) -> dict:
    env = {k: v for k, v in os.environ.items() if k in {"PATH", "HOME", "SYSTEMROOT", "VIRTUAL_ENV"}}
    env.update(PRODUCTION_ENV)
    env.update(extra)
    env["PROBE_SETTINGS"] = settings_module
    out = subprocess.run(  # noqa: S603 - our own interpreter, fixed arguments
        [sys.executable, "-c", PROBE],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_production_starts_with_alert_emails_off():
    """Railway today sets nothing new: alert and family emails stay off, so the
    shared Resend quota cannot be spent by the live demo (commit da94b70)."""
    deployed = resolve("config.settings.production")
    assert deployed["is_production"] is True
    assert deployed["alert_emails"] is False
    assert deployed["test_inbox"] == ""


def test_production_can_turn_them_on_and_try_them_on_a_test_inbox():
    deployed = resolve(
        "config.settings.production",
        DJANGO_MOMCARE_ALERT_EMAILS_ENABLED="true",
        DJANGO_MOMCARE_TEST_INBOX="inbox@example.test",
    )
    assert deployed["alert_emails"] is True
    assert deployed["test_inbox"] == "inbox@example.test"


def test_outside_production_they_are_on_behind_the_redirect():
    local = resolve("config.settings.local", DATABASE_URL="postgres://u:p@localhost:5432/db")
    assert local["is_production"] is False
    assert local["alert_emails"] is True
    assert local["presence_hours"] == 24
