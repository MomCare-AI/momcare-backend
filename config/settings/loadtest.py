"""Settings for running a load test locally (Phase 13): ``local`` without the
debug machinery that would dominate the numbers (DEBUG keeps every SQL query
in memory; the debug toolbar instruments every request), the fake OCR engine,
and a shared database cache so throttles and heartbeats behave as across
production's processes.

    DJANGO_SETTINGS_MODULE=config.settings.loadtest uv run python manage.py createcachetable
    DJANGO_SETTINGS_MODULE=config.settings.loadtest WEB_CONCURRENCY=4 uv run gunicorn config.wsgi:application

Never for a deployed server.
"""

from .local import *  # noqa: F403
from .local import INSTALLED_APPS, MIDDLEWARE

DEBUG = False
INSTALLED_APPS = [app for app in INSTALLED_APPS if app != "debug_toolbar"]
MIDDLEWARE = [m for m in MIDDLEWARE if "debug_toolbar" not in m]
# As production without Redis (config/settings/production.py), MAX_ENTRIES included.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "django_cache",
        "OPTIONS": {"MAX_ENTRIES": 100_000},
    }
}
MOMCARE_OCR_ENGINE = "fake"
# Every simulated phone and portal signs in from 127.0.0.1; the per-IP limits on
# anonymous requests and sign-in (100/day, 30/min) are for a real fleet spread
# over many addresses. Every other throttle (per band, per user) stays as deployed.
REST_FRAMEWORK = {
    **REST_FRAMEWORK,  # noqa: F405
    "DEFAULT_THROTTLE_RATES": {
        **REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"],  # noqa: F405
        "anon": "1000000/day",
        "auth_login": "1000000/min",
    },
}
