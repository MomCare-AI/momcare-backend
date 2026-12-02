"""
With these settings, tests run faster.
"""

from .base import *  # noqa: F403
from .base import BASE_DIR, TEMPLATES, env

# Read .env file for local development (no Docker)
# ------------------------------------------------------------------------------
env.read_env(str(BASE_DIR / ".env"))

# GENERAL
# ------------------------------------------------------------------------------
SECRET_KEY = env(
    "DJANGO_SECRET_KEY",
    default="!!!SET DJANGO_SECRET_KEY!!!",
)
TEST_RUNNER = "django.test.runner.DiscoverRunner"

# PASSWORDS
# ------------------------------------------------------------------------------
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

# EMAIL
# ------------------------------------------------------------------------------
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
# Phase 7: no redirect and no alert emails by default, so the many tests that
# read mail.outbox (OTPs, invitations) see only their own messages. The Phase 7
# tests switch both on; the real per-environment defaults are proven by the
# settings probe in core/notifications/tests/test_phase7_settings.py.
MOMCARE_TEST_INBOX = ""
MOMCARE_ALERT_EMAILS_ENABLED = False

# DEBUGGING FOR TEMPLATES
# ------------------------------------------------------------------------------
TEMPLATES[0]["OPTIONS"]["debug"] = True  # type: ignore[index]

# MEDIA
# ------------------------------------------------------------------------------
MEDIA_URL = "http://media.testserver/"
# Phase 6: documents on local disk (MEDIA_ROOT is a per-test tmpdir, see
# conftest.py) and the deterministic OCR engine -- the suite never needs torch.
MOMCARE_MEDIA_STORAGE = "local"
MOMCARE_OCR_ENGINE = "fake"

# Celery
# ------------------------------------------------------------------------------
# Every job runs inline, whatever REDIS_URL says: the suite must never need a
# Redis server. Tests of the queued path switch BACKGROUND_JOBS_ENABLED on and
# capture the on-commit callbacks themselves (see core/common/tests/test_tasks.py).
BACKGROUND_JOBS_ENABLED = False
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True
CELERY_BROKER_URL = "memory://"
CELERY_RESULT_BACKEND = "cache+memory://"

# NOTE: DATABASES is intentionally NOT overridden here — it stays whatever
# base.py resolved from DATABASE_URL (Postgres). Tests must run on the same
# database engine as production so Postgres-specific behavior (RLS policies,
# JSONField operators, select_for_update()) is actually exercised.

# Food search providers: never the network from the suite, whatever a
# developer's .env holds. Tests that need one set a fake key and mock httpx.
FATSECRET_CLIENT_ID = ""
FATSECRET_CLIENT_SECRET = ""
USDA_FDC_API_KEY = ""
# No guess by default in the suite, whatever key a developer's .env holds; the
# meal-recognition tests choose "fake" or "ai_vision" (with HTTP mocked).
OPENROUTER_API_KEY = ""
MOMCARE_MEAL_RECOGNITION_ENGINE = "none"
