"""Production settings for Phase 2, resolved in a fresh interpreter.

A subprocess, not an import: settings are read from the environment once, at
import time, and the test process has already imported base.py with the
developer's .env. Each case here starts clean with exactly the variables a
Railway service would have.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]

PROBE = """
import json
from config.settings import production as p
db = p.DATABASES["default"]
print(json.dumps({
    "num_proxies": p.REST_FRAMEWORK["NUM_PROXIES"],
    "cache_backend": p.CACHES["default"]["BACKEND"],
    "cache_location": p.CACHES["default"].get("LOCATION"),
    "broker": p.CELERY_BROKER_URL,
    "background": p.BACKGROUND_JOBS_ENABLED,
    "conn_max_age": db.get("CONN_MAX_AGE"),
    "health_checks": db.get("CONN_HEALTH_CHECKS"),
    "pool": db.get("OPTIONS", {}).get("pool"),
    "strict_onboarding": p.MOMCARE_STRICT_ONBOARDING,
}))
"""

BASE_ENV = {
    "DJANGO_SECRET_KEY": "test-secret-key-not-used-for-anything-real-0123456789",
    "DJANGO_ADMIN_URL": "test-admin/",
    "DJANGO_ALLOWED_HOSTS": "example.test",
    "DATABASE_URL": "postgres://u:p@localhost:5432/db",
    "DJANGO_EMAIL_HOST_USER": "resend",
    "DJANGO_EMAIL_HOST_PASSWORD": "re_not_a_real_key",
    "DJANGO_READ_DOT_ENV_FILE": "False",
}


def resolve(**extra) -> dict:
    env = {k: v for k, v in os.environ.items() if k in {"PATH", "HOME", "SYSTEMROOT", "VIRTUAL_ENV"}}
    env.update(BASE_ENV)
    env.update(extra)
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


@pytest.fixture(scope="module")
def as_deployed_today():
    """Railway now: no REDIS_URL, no DJANGO_NUM_PROXIES, no pool variable."""
    return resolve()


def test_num_proxies_defaults_to_one_behind_railway(as_deployed_today):
    assert as_deployed_today["num_proxies"] == 1


def test_num_proxies_can_still_be_set(as_deployed_today):
    assert resolve(DJANGO_NUM_PROXIES="2")["num_proxies"] == 2


def test_without_redis_everything_stays_as_today(as_deployed_today):
    assert as_deployed_today["background"] is False
    assert as_deployed_today["broker"] == "memory://"
    assert as_deployed_today["cache_backend"] == "django.core.cache.backends.db.DatabaseCache"
    assert as_deployed_today["conn_max_age"] == 60
    assert as_deployed_today["health_checks"] is True
    assert as_deployed_today["pool"] is None


def test_memory_url_is_not_a_broker():
    assert resolve(REDIS_URL="memory://localhost/")["background"] is False


def test_with_redis_jobs_queue_and_the_cache_moves_off_the_broker_db():
    got = resolve(REDIS_URL="redis://default:pw@redis.railway.internal:6379")
    assert got["background"] is True
    assert got["broker"] == "redis://default:pw@redis.railway.internal:6379/0"
    assert got["cache_backend"] == "django.core.cache.backends.redis.RedisCache"
    assert got["cache_location"] == "redis://default:pw@redis.railway.internal:6379/1"


def test_the_kill_switch_puts_jobs_back_inline_with_redis_present():
    got = resolve(REDIS_URL="redis://localhost:6379", DJANGO_BACKGROUND_JOBS="false")
    assert got["background"] is False


def test_the_pool_turns_persistent_connections_off():
    got = resolve(DJANGO_DB_POOL="true", CONN_MAX_AGE="60")
    assert got["conn_max_age"] == 0
    assert got["pool"] == {"min_size": 1, "max_size": 4, "timeout": 10}
    assert got["health_checks"] is True


def test_strict_onboarding_is_off_in_production_until_the_portal_sends_the_fields(as_deployed_today):
    # Phase 3 makes date_of_birth and first_visit_labs compulsory; the live portal's
    # onboarding form does not send them yet, so production keeps them optional.
    assert as_deployed_today["strict_onboarding"] is False
    assert resolve(DJANGO_MOMCARE_STRICT_ONBOARDING="true")["strict_onboarding"] is True
