# ruff: noqa: E501
import logging
import sys

from .base import *  # noqa: F403
from .base import DATABASES, REDIS_CONFIGURED, REDIS_SSL, REDIS_URL, REST_FRAMEWORK, _redis_db_url, env

# GENERAL
# ------------------------------------------------------------------------------
DEBUG = False  # never inherited: an env var or a stray .env must not be able to flip this
SECRET_KEY = env("DJANGO_SECRET_KEY")
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=["momcare.example"])

# DATABASES
# ------------------------------------------------------------------------------
# DATABASE_URL connects as the restricted `momcare_app` role (see DEPLOY.md,
# "Database roles") so RLS actually applies to real request traffic. The two
# commands that need to run DDL - migrate and createcachetable - can't work
# under that role, so they're detected here by name and pointed at
# MIGRATION_DATABASE_URL (the table-owning role) instead.
#
# Deliberately not a Procfile-level env override: this project's release
# phase depends on whatever process-type handling Railway's current builder
# gives a Procfile, which isn't something to bet a migration step on without
# testing it directly against this exact setup. Command-name detection here
# works the same regardless of platform or how the process was invoked.
if len(sys.argv) > 1 and sys.argv[1] in {"migrate", "createcachetable"}:
    migration_url = env("MIGRATION_DATABASE_URL", default=None)
    if migration_url:
        DATABASES["default"] = env.db_url_config(migration_url)

# Connections: either Django's built-in psycopg pool (opt-in) or persistent
# per-thread connections (CONN_MAX_AGE, the long-standing default). The two are
# mutually exclusive -- Django refuses a pool with CONN_MAX_AGE > 0 -- so turning
# the pool on forces CONN_MAX_AGE to 0. Each process (every Gunicorn worker,
# every Celery child) gets its own pool, so the database must allow
# processes x DJANGO_DB_POOL_MAX_SIZE connections. RLS is unaffected: the tenant
# is set with SET LOCAL, which dies with the transaction, before the connection
# goes back to the pool.
if env.bool("DJANGO_DB_POOL", default=False):
    DATABASES["default"]["CONN_MAX_AGE"] = 0
    DATABASES["default"].setdefault("OPTIONS", {})["pool"] = {
        "min_size": env.int("DJANGO_DB_POOL_MIN_SIZE", default=1),
        "max_size": env.int("DJANGO_DB_POOL_MAX_SIZE", default=4),
        # Seconds a request waits for a free connection before failing.
        "timeout": env.int("DJANGO_DB_POOL_TIMEOUT", default=10),
    }
else:
    DATABASES["default"]["CONN_MAX_AGE"] = env.int("CONN_MAX_AGE", default=60)
# A persistent connection the database dropped (a Postgres restart, an idle
# timeout on the proxy) is checked before reuse instead of failing one request.
DATABASES["default"]["CONN_HEALTH_CHECKS"] = True

# CACHES
# ------------------------------------------------------------------------------
# Shared across processes either way. Throttle counters live in the cache, and a
# per-process backend gives every Gunicorn worker its own copy -- silently
# multiplying every rate limit by the worker count. The worker and escalation
# heartbeats that /health/ reads live here too, so web must see what a worker
# wrote.
#
# Redis when it is configured (no database round trip per throttled request),
# on its own logical database (the broker's + 1) so clearing the cache can never flush the
# broker's queue on db 0. Otherwise the database, which needs
# `manage.py createcachetable` in the release step (still run, harmlessly, when
# Redis is in use).
if REDIS_CONFIGURED:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": _redis_db_url(REDIS_URL, 1),
            "OPTIONS": {"ssl_cert_reqs": None} if REDIS_SSL else {},
        },
    }
else:
    # Phase 13 (load test): the database cache's default MAX_ENTRIES is 300.
    # Past that, every set() culls a third of the keys *in key order* -- which
    # can take the escalation heartbeat with it (/health/ then says "never" and
    # check_heartbeats raises a false alarm), and concurrent culls deadlocked
    # under 500 simulated bands (one 500). One throttle key per active user
    # and band passes 300 quickly; expired rows are still removed when the
    # limit is reached. Redis is the real answer at band volume (DEPLOY.md).
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.db.DatabaseCache",
            "LOCATION": env("DJANGO_CACHE_TABLE", default="django_cache_table"),
            "OPTIONS": {"MAX_ENTRIES": env.int("DJANGO_CACHE_MAX_ENTRIES", default=100_000)},
        },
    }

# PROXIES
# ------------------------------------------------------------------------------
# Railway puts exactly one proxy in front of `web`. Without NUM_PROXIES DRF keys
# the per-IP throttles on the whole X-Forwarded-For string, which a client can
# forge to get a fresh bucket on every request (defeating the login limit). So
# production defaults to 1 even when the variable was never set; base/local keep
# None (no proxy in front of runserver or the test client).
REST_FRAMEWORK = {**REST_FRAMEWORK, "NUM_PROXIES": env.int("DJANGO_NUM_PROXIES", default=1)}

# SECURITY
# ------------------------------------------------------------------------------
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = env.bool("DJANGO_SECURE_SSL_REDIRECT", default=True)
SESSION_COOKIE_SECURE = True
SESSION_COOKIE_NAME = "__Secure-sessionid"
CSRF_COOKIE_SECURE = True
CSRF_COOKIE_NAME = "__Secure-csrftoken"
# One year. The template shipped 60 seconds with a note to raise it "once you
# prove the former works" - that proof is in: both momcare.solutions and
# api.momcare.solutions serve HTTPS with valid certificates and redirect plain
# HTTP. A one-minute max-age protects nobody; the browser has forgotten before
# the next visit, which is the attack HSTS exists to stop.
#
# Env-driven because this is a ratchet, not a switch. Every browser that sees
# this header refuses plain HTTP to the domain and its subdomains for a year,
# and lowering the number later does not release the ones already told. If a
# subdomain ever needs to serve HTTP, it must be excluded before this is sent,
# not after.
SECURE_HSTS_SECONDS = env.int("DJANGO_SECURE_HSTS_SECONDS", default=31536000)
SECURE_HSTS_INCLUDE_SUBDOMAINS = env.bool("DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS", default=True)
SECURE_HSTS_PRELOAD = env.bool("DJANGO_SECURE_HSTS_PRELOAD", default=True)
SECURE_CONTENT_TYPE_NOSNIFF = env.bool("DJANGO_SECURE_CONTENT_TYPE_NOSNIFF", default=True)

# STATIC & MEDIA
# ------------------------------------------------------------------------------
# Oracle Object Storage — S3-compatible API, so this uses the same django-storages
# S3 backend AWS S3 would use, just pointed at Oracle's endpoint instead (Oracle's
# Always Free tier already includes object storage; no separate AWS account needed).
# https://django-storages.readthedocs.io/en/latest/backends/amazon-S3.html#settings
AWS_ACCESS_KEY_ID = env("DJANGO_STORAGE_ACCESS_KEY_ID", default="")
AWS_SECRET_ACCESS_KEY = env("DJANGO_STORAGE_SECRET_ACCESS_KEY", default="")
AWS_STORAGE_BUCKET_NAME = env("DJANGO_STORAGE_BUCKET_NAME", default="")
AWS_S3_REGION_NAME = env("DJANGO_STORAGE_REGION_NAME", default="ap-singapore-1")
# Oracle's S3-compatible endpoint, e.g.:
# https://<namespace>.compat.objectstorage.ap-singapore-1.oraclecloud.com
AWS_S3_ENDPOINT_URL = env("DJANGO_STORAGE_ENDPOINT_URL", default="")
AWS_QUERYSTRING_AUTH = False
_STORAGE_EXPIRY = 60 * 60 * 24 * 7
AWS_S3_OBJECT_PARAMETERS = {
    "CacheControl": f"max-age={_STORAGE_EXPIRY}, s-maxage={_STORAGE_EXPIRY}, must-revalidate",
}

# Object storage is used when it is configured, and the app falls back to
# local disk when it is not. Without this the four settings above have no
# defaults, so the process refuses to start even on a deployment where nobody
# has uploaded a file yet — object storage becomes a prerequisite for booting
# rather than a feature. The fallback is loudly logged, because files written
# to a container filesystem do not survive a redeploy.
_OBJECT_STORAGE_CONFIGURED = all(
    [AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, AWS_STORAGE_BUCKET_NAME, AWS_S3_ENDPOINT_URL],
)

if _OBJECT_STORAGE_CONFIGURED:
    _default_storage = {
        "BACKEND": "storages.backends.s3.S3Storage",
        "OPTIONS": {"location": "media", "file_overwrite": False},
    }
    MEDIA_URL = f"{AWS_S3_ENDPOINT_URL}/{AWS_STORAGE_BUCKET_NAME}/media/"
else:
    _default_storage = {"BACKEND": "django.core.files.storage.FileSystemStorage"}

# Phase 6 documents: the bucket when there is one; otherwise Postgres, not the
# container disk -- the OCR worker is a separate service and cannot read the
# web container's disk, and a redeploy would lose every document.
MOMCARE_MEDIA_STORAGE = env(
    "DJANGO_MOMCARE_MEDIA_STORAGE", default="default" if _OBJECT_STORAGE_CONFIGURED else "database"
)

# Loud only when uploads would really land on the container's disk. Every file
# field stores in Postgres (DatabaseStorage) or in MOMCARE_MEDIA_STORAGE, so
# without a bucket nothing is lost unless that was set to a disk on purpose
# (11 Dec 2026: the old warning fired on every boot and said files WOULD be
# lost while every document was safely in the database).
if not _OBJECT_STORAGE_CONFIGURED and MOMCARE_MEDIA_STORAGE not in ("database",):
    logging.getLogger(__name__).warning(
        "DJANGO_MOMCARE_MEDIA_STORAGE=%s without object storage (DJANGO_STORAGE_*): uploaded "
        "documents are written to the container's disk and WILL BE LOST on the next deploy.",
        MOMCARE_MEDIA_STORAGE,
    )

STORAGES = {
    "default": _default_storage,
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}

# EMAIL
# ------------------------------------------------------------------------------
DEFAULT_FROM_EMAIL = env("DJANGO_DEFAULT_FROM_EMAIL", default="MomCare <noreply@momcare.example>")
SERVER_EMAIL = env("DJANGO_SERVER_EMAIL", default=DEFAULT_FROM_EMAIL)
EMAIL_SUBJECT_PREFIX = env("DJANGO_EMAIL_SUBJECT_PREFIX", default="[MomCare] ")

# ADMIN
# ------------------------------------------------------------------------------
ADMIN_URL = env("DJANGO_ADMIN_URL")

# SMTP
# ------------------------------------------------------------------------------
# Env-driven, not hardcoded. Managed hosts often block outbound SMTP, and the
# symptom is a connection that times out rather than an error naming the
# cause - so the transport has to be switchable without a code change.
EMAIL_BACKEND = env(
    "DJANGO_EMAIL_BACKEND",
    default="django.core.mail.backends.smtp.EmailBackend",
)
EMAIL_HOST = env("DJANGO_EMAIL_HOST", default="smtp.gmail.com")
EMAIL_PORT = env.int("DJANGO_EMAIL_PORT", default=587)
EMAIL_USE_TLS = env.bool("DJANGO_EMAIL_USE_TLS", default=True)
EMAIL_HOST_USER = env("DJANGO_EMAIL_HOST_USER")
EMAIL_HOST_PASSWORD = env("DJANGO_EMAIL_HOST_PASSWORD")

# Sentry
# ------------------------------------------------------------------------------
# Optional: only initialized when a DSN is provided. Leave SENTRY_DSN unset to
# disable error reporting entirely. PHI/PII must never leave the system via
# error telemetry — send_default_pii stays False.
SENTRY_DSN = env("SENTRY_DSN", default="")
if SENTRY_DSN:
    import sentry_sdk

    from momcare_platform.core.common.observability import sentry_options

    sentry_sdk.init(
        dsn=SENTRY_DSN,
        **sentry_options(
            environment=env("SENTRY_ENVIRONMENT", default="production"),
            traces_sample_rate=env.float("SENTRY_TRACES_SAMPLE_RATE", default=0.0),
            log_level=env.int("DJANGO_SENTRY_LOG_LEVEL", logging.INFO),
        ),
    )

# Off in production until the portal's onboarding form sends date_of_birth and
# first_visit_labs (Phase 3); set DJANGO_MOMCARE_STRICT_ONBOARDING=true on Railway
# once it does. See base.py and docs/design/2026-12-01-phase-3-safety-net-design.md.
MOMCARE_STRICT_ONBOARDING = env.bool("DJANGO_MOMCARE_STRICT_ONBOARDING", default=False)

# Phase 7 (P1): alert and family emails stay off on the live API until the user
# turns them on (DJANGO_MOMCARE_ALERT_EMAILS_ENABLED=true): one Resend quota is
# shared by every hospital (see commit da94b70). The outbox records a
# "skipped_disabled" row meanwhile. DJANGO_MOMCARE_TEST_INBOX, if set here,
# redirects every email to that one address (a safe way to try it first).
MOMCARE_IS_PRODUCTION = True
MOMCARE_ALERT_EMAILS_ENABLED = env.bool("DJANGO_MOMCARE_ALERT_EMAILS_ENABLED", default=False)
