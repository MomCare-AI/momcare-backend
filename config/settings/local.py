import importlib.util

from .base import *  # noqa: F403
from .base import BACKGROUND_JOBS_ENABLED, BASE_DIR, INSTALLED_APPS, MIDDLEWARE, env

# Read .env file for local development (no Docker)
# ------------------------------------------------------------------------------
env.read_env(str(BASE_DIR / ".env"))

# GENERAL
# ------------------------------------------------------------------------------
DEBUG = True
SECRET_KEY = env(
    "DJANGO_SECRET_KEY",
    default="!!!SET DJANGO_SECRET_KEY!!!",
)
# 10.0.2.2 is the host as the Android emulator sees it; a phone on the same Wi-Fi
# adds the laptop's address through DJANGO_ALLOWED_HOSTS (local only).
ALLOWED_HOSTS = env.list(
    "DJANGO_ALLOWED_HOSTS",
    default=["localhost", "0.0.0.0", "127.0.0.1", "10.0.2.2"],  # noqa: S104
)

# CACHES
# ------------------------------------------------------------------------------
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "",
    },
}

# WhiteNoise
# ------------------------------------------------------------------------------
INSTALLED_APPS = ["whitenoise.runserver_nostatic", *INSTALLED_APPS]

# django-debug-toolbar
# ------------------------------------------------------------------------------
# Dev-only dependency: enable it only when the package is actually installed, so
# local.py still runs for anyone who installed without the dev group.
if env.bool("USE_DEBUG_TOOLBAR", default=True) and importlib.util.find_spec("debug_toolbar"):
    INSTALLED_APPS += ["debug_toolbar"]
    MIDDLEWARE += ["debug_toolbar.middleware.DebugToolbarMiddleware"]
    DEBUG_TOOLBAR_CONFIG = {
        "DISABLE_PANELS": [
            "debug_toolbar.panels.redirects.RedirectsPanel",
            "debug_toolbar.panels.profiling.ProfilingPanel",
        ],
        "SHOW_TEMPLATE_CONTEXT": True,
    }
    # DISABLE_PANELS only unchecks a panel — its enabled state is remembered per
    # browser, so RedirectsPanel can still switch itself back on and hold every
    # admin-action redirect on an interstitial page. Drop it from the panel list
    # entirely: redirects should just follow through.
    DEBUG_TOOLBAR_PANELS = [
        "debug_toolbar.panels.history.HistoryPanel",
        "debug_toolbar.panels.versions.VersionsPanel",
        "debug_toolbar.panels.timer.TimerPanel",
        "debug_toolbar.panels.settings.SettingsPanel",
        "debug_toolbar.panels.headers.HeadersPanel",
        "debug_toolbar.panels.request.RequestPanel",
        "debug_toolbar.panels.sql.SQLPanel",
        "debug_toolbar.panels.staticfiles.StaticFilesPanel",
        "debug_toolbar.panels.templates.TemplatesPanel",
        "debug_toolbar.panels.alerts.AlertsPanel",
        "debug_toolbar.panels.cache.CachePanel",
        "debug_toolbar.panels.signals.SignalsPanel",
    ]
    INTERNAL_IPS = ["127.0.0.1", "10.0.2.2"]

# django-extensions
# ------------------------------------------------------------------------------
if importlib.util.find_spec("django_extensions"):
    INSTALLED_APPS += ["django_extensions"]

# Celery
# ------------------------------------------------------------------------------
# Without a real Redis (the .env default is memory://) every job runs inline, as
# in production today. With REDIS_URL=redis://localhost:6379/0 jobs really queue
# and need `celery -A config.celery_app worker -Q default,ai,email`.
CELERY_TASK_ALWAYS_EAGER = not BACKGROUND_JOBS_ENABLED
CELERY_TASK_EAGER_PROPAGATES = True

# Phase 6: development uses the fake OCR engine unless the ocr group is
# installed and DJANGO_MOMCARE_OCR_ENGINE=easyocr is set.
MOMCARE_OCR_ENGINE = env("DJANGO_MOMCARE_OCR_ENGINE", default="fake")
