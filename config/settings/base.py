# ruff: noqa: ERA001, E501
"""Base settings to build other settings files upon."""

import ssl
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import environ
from celery.schedules import crontab
from corsheaders.defaults import default_headers

BASE_DIR = Path(__file__).resolve(strict=True).parent.parent.parent
# momcare_platform/
APPS_DIR = BASE_DIR / "momcare_platform"
env = environ.Env()

_env_file = BASE_DIR / ".env"
READ_DOT_ENV_FILE = env.bool("DJANGO_READ_DOT_ENV_FILE", default=_env_file.exists())
if READ_DOT_ENV_FILE:
    # OS environment variables take precedence over variables from .env
    env.read_env(str(_env_file))

# GENERAL
# ------------------------------------------------------------------------------
DEBUG = env.bool("DJANGO_DEBUG", False)
TIME_ZONE = "UTC"
LANGUAGE_CODE = "en-us"
USE_I18N = True
USE_TZ = True
LOCALE_PATHS = [str(BASE_DIR / "locale")]

# DATABASES
# ------------------------------------------------------------------------------
DATABASES = {"default": env.db("DATABASE_URL")}
DATABASES["default"]["ATOMIC_REQUESTS"] = True
# Phase 13: no JIT compilation. Postgres JIT-compiles any query whose estimated
# cost passes jit_above_cost (100,000) -- the patient list's page query does, and
# compiling it took ~110 ms of a ~190 ms query on every request (EXPLAIN
# ANALYZE, 84,000 readings), for a plan that runs in 60 ms without it. JIT pays
# off for long analytical scans, never for this API's short queries. A session
# setting, so the restricted role may set it; nothing else in the URL changes.
# DJANGO_DB_JIT_OFF=false drops it (e.g. behind a pooler such as PgBouncer that
# refuses the "options" startup parameter).
if env.bool("DJANGO_DB_JIT_OFF", default=True):
    DATABASES["default"].setdefault("OPTIONS", {})["options"] = "-c jit=off"

# URLS
# ------------------------------------------------------------------------------
ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

# APPS
# ------------------------------------------------------------------------------
DJANGO_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.admin",
    "django.contrib.postgres",
    "django.forms",
]
THIRD_PARTY_APPS = [
    "django_celery_beat",
    "rest_framework",
    "rest_framework.authtoken",
    "rest_framework_simplejwt.token_blacklist",
    "corsheaders",
    "drf_spectacular",
]

LOCAL_APPS = [
    # Foundational core apps (core/ is a namespace folder, not a single app).
    # NOTE: core.common is NOT listed here — it has no models needing migrations,
    # it's a shared library other apps import from directly, same as Neuro_RPM.
    # Reference data (countries, first/second-level admin areas) every address
    # points at -- decision D23. Not tenant data, so no RLS.
    "momcare_platform.core.geo",
    "momcare_platform.core.organization",
    "momcare_platform.core.users",
    "momcare_platform.core.locations",
    "momcare_platform.core.staff",
    "momcare_platform.core.patients",
    # Clinical contact logging -- MonitoringSession/MonitoringNote/ClinicalTag.
    # app_label is "clinical_notes", not "monitoring": that label already
    # belongs to modules.pregnancy.vitals (kept from its own former home in
    # core/), so this app -- which now holds what core/monitoring's *name*
    # implies -- needed a different one. See its own apps.py.
    "momcare_platform.core.monitoring",
    # Cross-cutting per-patient caches feeding the "Care Activity"-style
    # dashboard signals (Monitoring Follow-up, and later Unseen Readings /
    # Reading Reminder) -- kept as its own app, not folded into monitoring
    # or patients, matching Neuro_RPM's own separate core.analytics for the
    # identical reason: it aggregates data owned by multiple other apps.
    "momcare_platform.core.analytics",
    # AI Summary and related features (chatbot, nutrition/exercise plans to
    # follow) -- own app since it aggregates data owned by several other
    # apps, same reasoning as core.analytics above.
    "momcare_platform.core.ai",
    # The first feature module. Devices/readings/risk/alerts moved here from
    # core.monitoring/core.alerts on 2026-09-16 — core/monitoring never held
    # what its name implies (see CLAUDE.md's "structural divergence" section);
    # this frees that name for MonitoringSession/MonitoringNote. App labels
    # ("monitoring", "alerts") are unchanged from their former core/ home, so
    # this is a path move, not a schema migration — see each app's apps.py.
    "momcare_platform.modules.pregnancy.vitals",
    "momcare_platform.modules.pregnancy.alerts",
    # Monthly Care Plan -- nutrition/exercise generated per reading, medications
    # and notes written by staff. See docs/design/2026-10-05-care-plan-design.md.
    "momcare_platform.modules.pregnancy.care_plans",
    # Phase 6: uploaded documents (private storage, signed links) and the
    # EasyOCR extraction jobs that pre-fill forms. Core: patients onboarding and
    # her own profile attach documents too.
    "momcare_platform.core.media",
    # Phase 6: lab reviews (a clinician verifies what OCR read from a lab
    # report) and the verified lab results; verifying writes a VitalReading.
    "momcare_platform.modules.pregnancy.labs",
    # Phase 7: one notification feed for everyone (staff, patients, later NGO
    # users), the email outbox and per-user notification preferences. Core:
    # producers in core and in modules both call its notify().
    "momcare_platform.core.notifications",
    # Phase 8: clinical workflows -- danger-sign reports (symptom alerts, D19),
    # medicine schedules/doses and exercise logs, availability and appointments,
    # one-way instructions and weekly tips. The patient app's home
    # (modules/pregnancy/home) has no models and is not an app.
    "momcare_platform.modules.pregnancy.symptoms",
    "momcare_platform.modules.pregnancy.adherence",
    "momcare_platform.modules.pregnancy.appointments",
    "momcare_platform.modules.pregnancy.guidance",
    # Phase 9: the super-admin console. Installed now that it has a table of its
    # own (the platform admin's append-only audit trail); its API existed before
    # as plain views without one.
    "momcare_platform.core.platform_admin",
    # Phase 10A: the NGO tenant (its own RLS on app.current_ngo_id), its
    # application and documents, members and service areas -- and, as a
    # module, the band programme on top of it (inventory, loans, applications,
    # field tasks), which needs Device from modules/pregnancy/vitals.
    "momcare_platform.core.ngo",
    "momcare_platform.modules.pregnancy.bands",
    # Phase 10B: emergency transport (ambulances, cases, routing, the access
    # grant, coordination notes) and outreach (camps, programmes,
    # beneficiaries, reports).
    "momcare_platform.modules.pregnancy.emergencies",
    "momcare_platform.modules.pregnancy.outreach",
    # Phase 11: a patient moving from one hospital to another (D24). In
    # modules, not core: accepting a transfer moves rows of every pregnancy
    # app (readings' alerts, devices, labs, appointments...).
    "momcare_platform.modules.pregnancy.transfers",
    # Phase 12: the hospital's executive report and WHO ANC indicators
    # (computed on request), report exports and the clinician's daily
    # population insight. In modules: it reads every pregnancy app's tables.
    "momcare_platform.modules.pregnancy.reports",
    # Phase 13: her data export and account closure (data rights).
    "momcare_platform.modules.pregnancy.privacy",
    # Phase 14: her daily food log, food search, meal photos, Nutrition Score.
    "momcare_platform.modules.pregnancy.nutrition",
    # Phase 16: the structured antenatal visit and IOM weight gain. A visit's
    # vitals become an ordinary staff reading (one reading path).
    "momcare_platform.modules.pregnancy.visits",
    # Phase 17: clinical reminders (GDM screen, aspirin review, Td, IFA) and the
    # clinician's task inbox with SBAR shift handovers.
    "momcare_platform.modules.pregnancy.reminders",
    "momcare_platform.modules.pregnancy.clinical_tasks",
    # Phase 18: the birth, newborns and the end of the episode (delivery), and
    # EPDS / PHQ-9 screening with its follow-up (mental_health).
    "momcare_platform.modules.pregnancy.delivery",
    "momcare_platform.modules.pregnancy.mental_health",
    # Phase 19: her app's companions (baby-movement log, contraction sessions,
    # birth plan) and read-only family access.
    "momcare_platform.modules.pregnancy.companion",
    "momcare_platform.modules.pregnancy.family",
    # Phase 20: the content override layer with approval (tips, weekly
    # content, consent texts, email wording, danger-sign wording, crisis
    # helplines), and announcements + the support desk.
    "momcare_platform.core.content",
    "momcare_platform.core.support",
    # Phase 21: NGO field work -- the NGO's own register of the women it
    # serves, their NGO-side consent, home visits and screenings (offline
    # sync), and community referrals with a closed loop to a hospital.
    "momcare_platform.modules.pregnancy.community",
    # Phase 22: an NGO's supplies beyond bands (items and an append-only stock
    # ledger; stock on hand is derived). Ambulance positions, the crew rota and
    # training records live in emergencies; camp screening in community.
    "momcare_platform.modules.pregnancy.supplies",
    # Phase 23: plans, subscriptions and invoices (records only, never a gate on
    # clinical safety), and bulk onboarding by CSV through the existing services.
    "momcare_platform.core.billing",
    "momcare_platform.core.bulk_import",
    # 21 Dec 2026: safe two-way messages between her and her care team
    # (docs/design/2026-12-21-care-messaging-design.md).
    "momcare_platform.modules.pregnancy.messaging",
]
INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS

# AUTHENTICATION
# ------------------------------------------------------------------------------
AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
]
AUTH_USER_MODEL = "users.User"
# Platform role codes — the stable keys stored on ``users.Role.code`` and matched
# by the DRF permission classes in ``momcare_platform.core.common.permissions``.
# Two-tier: PLATFORM_ADMIN sees across hospitals; the rest belong to one hospital.
ROLE_PLATFORM_ADMIN = "platform_admin"
ROLE_HOSPITAL_ADMIN = "hospital_admin"
ROLE_PROVIDER = "provider"
ROLE_NURSE = "nurse"
ROLE_CARE_MANAGER = "care_manager"
ROLE_PATIENT = "patient"
# Phase 10A (decision D14): the NGO tenant's two roles. An NGO user belongs to
# one ``ngo.Ngo`` (``User.ngo``) and never to a hospital (``User.organization``
# stays null), so every hospital table is fail-closed for them.
ROLE_NGO_ADMIN = "ngo_admin"
ROLE_NGO_COORDINATOR = "ngo_coordinator"
# Phase 16 (design X4): two app-only roles, seeded now, used by later phases.
# A field worker (LHW/CHW, ambulance crew) belongs to an NGO (User.ngo) but is
# NOT one of NGO_ROLE_CODES, so the NGO portal stays closed to them; a family
# member belongs to no tenant (Phase 19 grants decide what they may read).
ROLE_NGO_FIELD_WORKER = "ngo_field_worker"
ROLE_FAMILY_MEMBER = "family_member"
# API-only backend: only the Django admin / Swagger use a browser login, and the
# admin ships its own login view. Point LOGIN_URL at it for any login_required.
LOGIN_URL = "admin:login"

# RISK MODEL
# ------------------------------------------------------------------------------
# Below this model confidence, a prediction is still recorded — never discarded —
# but flagged_for_review is set so a clinician reviews it. A hospital may raise
# or lower it for itself via Organization.confidence_threshold; this is the
# value used when it has not.
#
# Raised from 0.70 to 0.80 after running momcare_model.evaluate against the
# locked v1 model's test set: of the 81 true-High cases the model scores as
# Low (15.3% of all true High), 0.70 caught only 19 (23%) for review; 0.80
# catches 39 (48%), at the cost of flagging 17.5% of all predictions instead
# of 8.9%. Still an operational choice, not a regulatory standard — no
# regulator sets one, and this trades more review burden for catching more of
# a specific, real failure mode found in the trained model. Revisit whenever
# the model is retrained, against that version's own evaluate.py output.
MOMCARE_DEFAULT_CONFIDENCE_THRESHOLD = Decimal("0.800")
# Phase 10B (D15): minutes an emergency request waits for an NGO to accept
# before her hospital is told to arrange transport. A product number, not a
# clinical one; to be confirmed with the NGOs and an obstetrician.
MOMCARE_EMERGENCY_ACCEPT_MINUTES = env.int("DJANGO_MOMCARE_EMERGENCY_ACCEPT_MINUTES", default=10)
# Hard cap on the owning NGO's access to her location and callback number,
# even if the case is never closed (it normally ends at close / cancel).
MOMCARE_EMERGENCY_GRANT_MAX_HOURS = env.int("DJANGO_MOMCARE_EMERGENCY_GRANT_MAX_HOURS", default=12)
# Phase 22 (design N4 / X12): the ambulance ETA. Without a routing server the
# ETA is the straight-line distance times a road factor at an assumed average
# speed -- both builder's calls (roads are rarely straight; 30 km/h is a
# cautious ambulance average on mixed urban/rural roads), labelled
# ``estimate: true`` in every answer. A self-hosted OSRM server
# (``MOMCARE_ROUTING_OSRM_URL``) gives road routes instead; the public OSRM
# demo server is not for production use, so there is no default.
MOMCARE_ROUTING_OSRM_URL = env("DJANGO_MOMCARE_ROUTING_OSRM_URL", default="")
# Push notifications (22 Dec 2026, core/notifications/push.py): Firebase Cloud
# Messaging HTTP v1. The whole service-account JSON as one string (Firebase
# console -> Project settings -> Service accounts -> Generate new private key)
# and the project id (else the JSON's own project_id). Both empty = push off:
# nothing is sent, nothing fails. Never logged, never returned.
FCM_SERVICE_ACCOUNT_JSON = env("DJANGO_FCM_SERVICE_ACCOUNT_JSON", default="")
FCM_PROJECT_ID = env("DJANGO_FCM_PROJECT_ID", default="")
MOMCARE_ROUTING_ROAD_FACTOR = env.float("DJANGO_MOMCARE_ROUTING_ROAD_FACTOR", default=1.4)
MOMCARE_ROUTING_DEFAULT_SPEED_KMH = env.float("DJANGO_MOMCARE_ROUTING_DEFAULT_SPEED_KMH", default=30.0)
# A position older than this is shown as stale with its ETA (the crew's phone
# lost signal); the ETA is still given, from the last fix, saying how old it is.
MOMCARE_AMBULANCE_POSITION_STALE_MINUTES = env.int("DJANGO_MOMCARE_AMBULANCE_POSITION_STALE_MINUTES", default=5)
# Crew privacy (design N4): a finished case's GPS fixes are deleted after this
# many days by ``prune_ambulance_positions``, keeping its first and last point.
MOMCARE_AMBULANCE_POSITION_RETENTION_DAYS = env.int("DJANGO_MOMCARE_AMBULANCE_POSITION_RETENTION_DAYS", default=30)
# Phase 22 (design N7): a training certificate expiring within this many days
# shows as expiring and opens a ``certification_expiring`` NGO task.
MOMCARE_TRAINING_EXPIRY_WARNING_DAYS = env.int("DJANGO_MOMCARE_TRAINING_EXPIRY_WARNING_DAYS", default=30)

# PASSWORDS
# ------------------------------------------------------------------------------
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher",
    "django.contrib.auth.hashers.BCryptSHA256PasswordHasher",
]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# MIDDLEWARE
# ------------------------------------------------------------------------------
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    # CORS must run before CommonMiddleware so credentialed cross-origin
    # requests (the SPA + HttpOnly refresh cookie) get the right headers.
    "corsheaders.middleware.CorsMiddleware",
    "momcare_platform.core.common.middleware.AuditLogMiddleware",
    "momcare_platform.core.common.middleware.DisplayTimezoneMiddleware",
    "momcare_platform.core.common.middleware.RequestLoggingMiddleware",
    "momcare_platform.core.common.middleware.NoCacheAPIMiddleware",
    "momcare_platform.core.common.middleware.RefuseNulQueryMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # After AuthenticationMiddleware, since it needs request.user resolved.
    "momcare_platform.core.common.middleware.AdminRLSBypassMiddleware",
    # Phase 23: /admin/ only from the admin IP allow-list, while one is enforced.
    "momcare_platform.core.platform_admin.ip_rules.PlatformAdminIpMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

# STATIC
# ------------------------------------------------------------------------------
STATIC_ROOT = str(BASE_DIR / "staticfiles")
STATIC_URL = "/static/"
STATICFILES_FINDERS = [
    "django.contrib.staticfiles.finders.FileSystemFinder",
    "django.contrib.staticfiles.finders.AppDirectoriesFinder",
]

# MEDIA
# ------------------------------------------------------------------------------
MEDIA_ROOT = str(APPS_DIR / "media")
MEDIA_URL = "/media/"

# TEMPLATES
# ------------------------------------------------------------------------------
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.template.context_processors.i18n",
                "django.template.context_processors.media",
                "django.template.context_processors.static",
                "django.template.context_processors.tz",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

# FIXTURES
# ------------------------------------------------------------------------------
FIXTURE_DIRS = (str(APPS_DIR / "fixtures"),)

# SECURITY
# ------------------------------------------------------------------------------
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
X_FRAME_OPTIONS = "DENY"

# EMAIL
# ------------------------------------------------------------------------------
EMAIL_BACKEND = env("DJANGO_EMAIL_BACKEND", default="django.core.mail.backends.smtp.EmailBackend")
EMAIL_HOST = env("DJANGO_EMAIL_HOST", default="smtp.gmail.com")
EMAIL_PORT = env.int("DJANGO_EMAIL_PORT", default=587)
EMAIL_USE_TLS = env.bool("DJANGO_EMAIL_USE_TLS", default=True)
EMAIL_USE_SSL = env.bool("DJANGO_EMAIL_USE_SSL", default=False)
EMAIL_HOST_USER = env("DJANGO_EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("DJANGO_EMAIL_HOST_PASSWORD", default="")
# Used by the HTTPS email backend. Falls back to the SMTP password so a
# deployment already holding a Resend key switches transport without
# touching its secrets.
RESEND_API_KEY = env("DJANGO_RESEND_API_KEY", default=EMAIL_HOST_PASSWORD)
EMAIL_TIMEOUT = 5
DEFAULT_FROM_EMAIL = env("DJANGO_DEFAULT_FROM_EMAIL", default="MomCare <noreply@momcare.example>")
SERVER_EMAIL = env("DJANGO_SERVER_EMAIL", default=DEFAULT_FROM_EMAIL)

# ADMIN
# ------------------------------------------------------------------------------
ADMIN_URL = "admin/"
ADMINS = ['"MomCare" <admin@momcare.example>']
MANAGERS = ADMINS

# LOGGING
# ------------------------------------------------------------------------------
LOGGING = {
    "version": 1,
    # False: LOGGING is applied more than once (Django's setup, then the Celery
    # worker's setup_logging handler in config/celery_app.py). With True, the
    # second pass disabled every logger made in between -- our own modules'
    # included -- so a worker logged nothing from them.
    "disable_existing_loggers": False,
    "formatters": {
        "json": {
            "()": "momcare_platform.core.common.request_logging.JsonFormatter",
            "format": "%(message)s",
        },
    },
    "handlers": {
        "console": {
            "level": "DEBUG",
            "class": "logging.StreamHandler",
            "formatter": "json",
        },
    },
    "root": {"level": "INFO", "handlers": ["console"]},
    "loggers": {
        "django.db.backends": {"level": "ERROR", "handlers": ["console"], "propagate": False},
        "sentry_sdk": {"level": "ERROR", "handlers": ["console"], "propagate": False},
        "django.security.DisallowedHost": {"level": "ERROR", "handlers": ["console"], "propagate": False},
        "django.request": {"level": "ERROR", "handlers": ["console"], "propagate": False},
        "django": {"level": "INFO", "handlers": ["console"], "propagate": False},
        "django.server": {"level": "INFO", "handlers": ["console"], "propagate": False},
        # httpx prints every outbound call's full URL at INFO, and ours carry
        # patient data: the food she searched for (FatSecret's query string),
        # where she is (OSRM's coordinates in the path). httpcore is the layer
        # below it. Their warnings still show.
        "httpx": {"level": "WARNING", "handlers": ["console"], "propagate": False},
        "httpcore": {"level": "WARNING", "handlers": ["console"], "propagate": False},
    },
}

# Redis and background jobs
# ------------------------------------------------------------------------------
# Only a real redis:// or rediss:// URL counts as "configured". Production has no
# Redis yet (REDIS_URL unset) and local/CI use "memory://"; in both cases every
# job runs inline in the process that asked for it, exactly as before Phase 2.
# The old default ("redis://redis:6379/0", a docker-compose host this project
# never runs) made a missing variable look like a configured broker.
REDIS_URL = env("REDIS_URL", default="")
REDIS_CONFIGURED = REDIS_URL.startswith(("redis://", "rediss://"))
REDIS_SSL = REDIS_URL.startswith("rediss://")
# The single switch read by core/common/tasks.py::enqueue(). On whenever a real
# Redis is configured; DJANGO_BACKGROUND_JOBS=false is a kill switch that puts
# every job back inline (a broken worker, an incident) without removing Redis.
# It can never be on without Redis: a job queued to nowhere is a job lost.
BACKGROUND_JOBS_ENABLED = REDIS_CONFIGURED and env.bool("DJANGO_BACKGROUND_JOBS", default=True)


def _redis_db_url(url: str, offset: int) -> str:
    """The same server, on the URL's own logical database plus ``offset``.
    The broker uses the URL as given (offset 0; Railway's URL names no
    database, so db 0) and the cache the next one up, so a cache clear (Django's
    RedisCache.clear() is FLUSHDB) can never wipe the broker's queued jobs."""
    from urllib.parse import urlsplit, urlunsplit  # noqa: PLC0415

    parts = urlsplit(url)
    base = int(parts.path.strip("/") or 0)
    return urlunsplit((parts.scheme, parts.netloc, f"/{base + offset}", parts.query, parts.fragment))


# Celery
# ------------------------------------------------------------------------------
if USE_TZ:
    CELERY_TIMEZONE = TIME_ZONE
CELERY_BROKER_URL = _redis_db_url(REDIS_URL, 0) if REDIS_CONFIGURED else "memory://"
CELERY_BROKER_USE_SSL = {"ssl_cert_reqs": ssl.CERT_NONE} if REDIS_SSL else None
CELERY_RESULT_BACKEND = CELERY_BROKER_URL if REDIS_CONFIGURED else "cache+memory://"
CELERY_REDIS_BACKEND_USE_SSL = CELERY_BROKER_USE_SSL
# Nothing reads a task's return value, and a stored result (with RESULT_EXTENDED,
# its arguments too) would keep email bodies -- one-time codes, reset links -- in
# Redis for a day. Every task's outcome is in the worker log instead.
CELERY_TASK_IGNORE_RESULT = True
CELERY_RESULT_EXTENDED = False
CELERY_RESULT_BACKEND_ALWAYS_RETRY = True
CELERY_RESULT_BACKEND_MAX_RETRIES = 10
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
# The care plan (two live web searches, 10-20 s) is the longest per-item job;
# the sweeps set their own, longer limits on the task itself.
CELERY_TASK_TIME_LIMIT = 5 * 60
CELERY_TASK_SOFT_TIME_LIMIT = 2 * 60
# A job is acknowledged only after it finished, so a worker killed by a redeploy
# hands its job back instead of losing it. Every task here is idempotent.
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
# Three queues so a slow AI backlog never delays a sign-in code:
#   default -- escalation, heartbeats, token cleanup (fast, clinical-clock work)
#   ai      -- AI summaries, care plans and reading advice, the AI sweeps
#   email   -- every transactional email
CELERY_TASK_DEFAULT_QUEUE = "default"
CELERY_TASK_ROUTES = {
    "ai.*": {"queue": "ai"},
    "care_plans.*": {"queue": "ai"},
    "email.*": {"queue": "email"},
    # 22 Dec 2026: a push is a short HTTP call like an email; it shares that
    # worker rather than needing a new one.
    "push.*": {"queue": "email"},
    # Phase 6: EasyOCR holds ~1.4 GB per process and a page takes seconds, so
    # it gets its own queue and its own worker service (see DEPLOY.md).
    "ocr.*": {"queue": "ocr"},
}
# The schedule lives in code (one reviewed source), and beat keeps its own
# bookkeeping in a local file: no database tables, no grants for the restricted
# role, nothing to edit by hand in Django admin. The file is lost on every
# deploy, and an interval then counts afresh from beat's start. That is fine for
# the minute and hour jobs, but a 24-hour interval never comes due while beat is
# deployed more often than once a day (December 2026: no daily job ran for two
# days). So the daily jobs run at a clock time (crontab, read in CELERY_TIMEZONE
# = UTC), which a restart cannot move: 21:10 to 21:40 UTC, ten minutes apart,
# past 2 am in Pakistan. A night is missed only when no beat that started before
# that minute is running at it (a deploy across it); the job runs the next night.
CELERY_BEAT_SCHEDULER = env("CELERY_BEAT_SCHEDULER", default="celery.beat:PersistentScheduler")
CELERY_BEAT_SCHEDULE = {
    # The tightest escalation deadline is five minutes, so the clock must tick
    # every minute (Railway's cron could only manage every five).
    "escalate-alerts": {"task": "alerts.escalate_due_alerts", "schedule": 60.0},
    # Proves a worker on the default queue is consuming; read by /health/.
    "worker-heartbeat": {"task": "common.heartbeat", "schedule": 60.0},
    # The run_ai_sweeps logic: care plan sweep, then the AI summary refresh.
    "ai-sweeps": {"task": "care_plans.run_ai_sweeps", "schedule": 15 * 60.0},
    # simplejwt's blacklist grows with every rotation; daily is plenty.
    "flush-expired-tokens": {"task": "common.flush_expired_tokens", "schedule": crontab(hour=21, minute=10)},
    # Phase 5: a paired band silent for 4 hours tells her and the care team.
    # Every 15 minutes is ample for a 4-hour threshold.
    "check-device-offline": {"task": "monitoring.check_device_offline", "schedule": 15 * 60.0},
    # Phase 10A: NGO coordinator tasks (offline bands, low battery, returns due).
    "generate-ngo-tasks": {"task": "bands.generate_ngo_tasks", "schedule": 15 * 60.0},
    # Phase 10B: an emergency no NGO accepted within N minutes goes back to the
    # hospital to arrange transport (D15). Every minute, like alert escalation.
    "escalate-unaccepted-emergencies": {"task": "emergencies.escalate_unaccepted", "schedule": 60.0},
    # Phase 6: expired unattached uploads and soft-deleted blobs past their grace.
    "cleanup-media": {"task": "media.cleanup", "schedule": 60 * 60.0},
    # A reading killed at the OCR time limit, or never picked up, ends as failed.
    "expire-stuck-extractions": {"task": "media.expire_stuck_extractions", "schedule": 5 * 60.0},
    # Phase 8: the 24-hour appointment reminder (once per appointment) and the
    # "3 days of missed medicines" flag (each woman's own day, so hourly).
    "appointment-reminders": {"task": "appointments.send_reminders", "schedule": 15 * 60.0},
    "missed-medication": {"task": "adherence.sweep_missed_medication", "schedule": 60 * 60.0},
    # Phase 13: email the operator when escalation stops (cooldown inside), and
    # drop notifications read long ago (never audit or append-only tables).
    "check-heartbeats": {"task": "common.check_heartbeats", "schedule": 5 * 60.0},
    "prune-notifications": {"task": "notifications.prune", "schedule": crontab(hour=21, minute=20)},
    # Phase 16: sign-in events older than MOMCARE_AUTH_EVENT_RETENTION_DAYS.
    "prune-auth-events": {"task": "users.prune_auth_events", "schedule": crontab(hour=21, minute=30)},
    # Phase 22: a finished emergency's ambulance fixes past their retention
    # (first and last kept). Daily is plenty for a 30-day rule.
    "prune-ambulance-positions": {
        "task": "emergencies.prune_ambulance_positions",
        "schedule": crontab(hour=21, minute=40),
    },
}
# Phase 9: the OCR worker's own heartbeat (routed to the ocr queue by its name).
# Opt-in, because with a broker but no OCR worker each beat would wait in Redis
# for ever; set DJANGO_MOMCARE_OCR_HEARTBEAT=true where the OCR worker runs.
MOMCARE_OCR_HEARTBEAT = env.bool("DJANGO_MOMCARE_OCR_HEARTBEAT", default=False)
if MOMCARE_OCR_HEARTBEAT:
    CELERY_BEAT_SCHEDULE["ocr-worker-heartbeat"] = {
        "task": "ocr.heartbeat",
        "schedule": 60.0,
        "options": {"expires": 120},
    }
CELERY_WORKER_SEND_TASK_EVENTS = True
CELERY_TASK_SEND_SENT_EVENT = True
CELERY_WORKER_HIJACK_ROOT_LOGGER = False
# Kept for the window between this deploy and the worker: a broker connection
# failure while queuing falls back to running the job inline (see enqueue()),
# so it should fail fast rather than hang a request for Celery's default retries.
CELERY_BROKER_CONNECTION_TIMEOUT = 2
CELERY_BROKER_TRANSPORT_OPTIONS = {"max_retries": 1, "interval_start": 0, "interval_step": 0.5}

# How often a new reading may regenerate a patient's AI summary when her final
# risk level did not change (see core.ai.services.summary_due_after_reading).
MOMCARE_AI_SUMMARY_READING_REFRESH_HOURS = env.int("DJANGO_MOMCARE_AI_SUMMARY_READING_REFRESH_HOURS", default=24)
# How long a queued summary job collects further readings for the same patient
# before it runs, so a burst of readings costs one AI call, not one per reading.
MOMCARE_AI_SUMMARY_COALESCE_SECONDS = env.int("DJANGO_MOMCARE_AI_SUMMARY_COALESCE_SECONDS", default=60)

# django-rest-framework
# -------------------------------------------------------------------------------
REST_FRAMEWORK = {
    # DRF's defaults, with a JSON parser that answers 400 (not 500) for very
    # deep nesting and lone surrogates (core/common/parsers.py).
    "DEFAULT_PARSER_CLASSES": [
        "momcare_platform.core.common.parsers.SafeJSONParser",
        "momcare_platform.core.common.parsers.SafeFormParser",
        "momcare_platform.core.common.parsers.SafeMultiPartParser",
    ],
    "DEFAULT_AUTHENTICATION_CLASSES": [
        # JWT bearer tokens are the primary API auth. Session auth is kept for the
        # Django admin and the browsable API / Swagger docs only.
        "momcare_platform.core.common.jwt_auth.TenantAwareJWTAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    # How many proxies sit in front of the app. Without this DRF keys throttles
    # on the whole X-Forwarded-For string, which a client can forge to obtain a
    # fresh bucket on every request — defeating the login rate limit below.
    # 1 for a single platform load balancer; raise it if a CDN is added.
    "NUM_PROXIES": env.int("DJANGO_NUM_PROXIES", default=None),
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "anon": "100/day",
        "user": "5000/hour",
        # Per client IP. Applied (since Phase 1, via ScopedRateThrottle in
        # core/common/throttling.py) to register, OTP verify/resend and the
        # forgot/verify/reset password endpoints.
        "auth_sensitive": env("DJANGO_THROTTLE_AUTH_SENSITIVE", default="10/min"),
        # Per client IP on login. Higher than auth_sensitive because a whole
        # hospital can sign in from one NAT address; the per-email failure
        # limit below is what stops guessing at one account.
        "auth_login": env("DJANGO_THROTTLE_AUTH_LOGIN", default="30/min"),
        # Per client IP on token refresh. The web app refreshes once on every
        # page load, and a hospital's staff often share one address, so this is
        # far above auth_login; a refresh token is a signed secret, so the
        # limit only has to stop a flood, not guessing.
        "auth_refresh": env("DJANGO_THROTTLE_AUTH_REFRESH", default="300/min"),
        # Public reference data (/api/meta/): pickers search as the user types.
        "meta": env("DJANGO_THROTTLE_META", default="120/min"),
        # Per paired band (Phase 5). A phone sends a window every 5 minutes or
        # a batch of 12 an hour; 120 requests an hour drains a day's offline
        # backlog (288 windows = 24 requests) many times over.
        "device_upload": env("DJANGO_THROTTLE_DEVICE_UPLOAD", default="120/hour"),
        "device_status": env("DJANGO_THROTTLE_DEVICE_STATUS", default="60/hour"),
        # Per user (Phase 6): every document upload is stored and most start an
        # OCR job on a one-process worker, so a client stuck in a retry loop
        # must not fill the disk or the ocr queue. A busy clinic uploads a few
        # documents per patient, not hundreds an hour.
        "document_upload": env("DJANGO_THROTTLE_DOCUMENT_UPLOAD", default="60/hour"),
        # Per user (Phase 12): each export runs every report query and stores a
        # file; a few an hour is a busy administrator, hundreds is a loop.
        "report_export": env("DJANGO_THROTTLE_REPORT_EXPORT", default="30/hour"),
        # Per user (Phase 13): her data export gathers her whole record and
        # stores a file; one in flight at a time is enforced separately.
        "data_export": env("DJANGO_THROTTLE_DATA_EXPORT", default="5/day"),
        # Per account, her AI assistant: free questions a day, and with MomCare
        # Plus (owner, 26 Dec 2026: 3 and 30; it was 10 for everyone). Always
        # written N/day: billing/plus.py reads the number. A danger sign or
        # self-harm words are answered past any limit and never counted.
        "assistant": env("DJANGO_THROTTLE_ASSISTANT", default="3/day"),
        "assistant_plus": env("DJANGO_THROTTLE_ASSISTANT_PLUS", default="30/day"),
        "assistant_burst": env("DJANGO_THROTTLE_ASSISTANT_BURST", default="5/min"),
        # Per account (care messaging, 21 Dec 2026): her messages to her care
        # team, 20 a day (a rolling 24 hours) and 5 a minute. Only a stored
        # message counts (a refused, invalid or replayed one does not).
        "care_messages": env("DJANGO_THROTTLE_CARE_MESSAGES", default="20/day"),
        "care_messages_burst": env("DJANGO_THROTTLE_CARE_MESSAGES_BURST", default="5/min"),
        # Per account (push devices, 22 Dec 2026): the app registers its token
        # at sign-in and when Firebase rotates it; 30 an hour is a loop, not a phone.
        "push_devices": env("DJANGO_THROTTLE_PUSH_DEVICES", default="30/hour"),
    },
    "EXCEPTION_HANDLER": "momcare_platform.core.common.exceptions.drf_exception_handler",
    # Phase 13: hand-built APIViews documented as JSON objects, unique operation
    # ids, our JWT class known (core/common/schema.py).
    "DEFAULT_SCHEMA_CLASS": "momcare_platform.core.common.schema.MomCareAutoSchema",
    "DEFAULT_PAGINATION_CLASS": "momcare_platform.core.common.pagination.DefaultPagination",
}

# drf-spectacular
# -------------------------------------------------------------------------------
SPECTACULAR_SETTINGS = {
    "TITLE": "MomCare Backend API",
    "DESCRIPTION": "Modular maternal-health software suite",
    "VERSION": "1.0.0",
    # Restrict /api/docs/ to admin users
    "SERVE_PERMISSIONS": ["rest_framework.permissions.IsAdminUser"],
    # Phase 13: /api/v1/ is an alias of /api/; documenting both would list
    # every operation twice (and clash on operation ids). Swagger shows /api/.
    "PREPROCESSING_HOOKS": ["momcare_platform.core.common.schema.drop_versioned_alias"],
    "ENUM_NAME_OVERRIDES": {
        "AccountClosureStatusEnum": "momcare_platform.modules.pregnancy.privacy.models.AccountClosureRequest.STATUS_CHOICES",
        "DataExportStatusEnum": "momcare_platform.modules.pregnancy.privacy.api.views.DATA_EXPORT_STATUSES",
    },
}

# JWT authentication (djangorestframework-simplejwt)
# -------------------------------------------------------------------------------
# Access token rides in the Authorization header (app state only on the client).
# The refresh token is delivered in an HttpOnly cookie and never exposed to JS.
SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(hours=1),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=7),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "UPDATE_LAST_LOGIN": True,
}
REMEMBER_ME_DAYS = env.int("DJANGO_REMEMBER_ME_DAYS", default=30)

# Refresh-token cookie
# -------------------------------------------------------------------------------
REFRESH_COOKIE_NAME = "refresh_token"
REFRESH_COOKIE_PATH = "/api/auth"
REFRESH_COOKIE_SAMESITE = env("DJANGO_REFRESH_COOKIE_SAMESITE", default="Lax")
REFRESH_COOKIE_SECURE = env.bool("DJANGO_REFRESH_COOKIE_SECURE", default=True)
REFRESH_COOKIE_DOMAIN = env("DJANGO_REFRESH_COOKIE_DOMAIN", default=None)

# Mobile token mode (Phase 4, proposal P6)
# -------------------------------------------------------------------------------
# A request carrying ``X-Client-Type: mobile`` gets its refresh token in the
# response body instead of a cookie (the Flutter app has no cookie jar it can
# trust). Mobile refresh tokens live longer than the web's 7 days because a
# phone app is expected to stay signed in; every refresh rotates the token and
# restarts this window, and a replayed (already rotated) token ends the whole
# session. See core/users/sessions.py.
MOBILE_REFRESH_TOKEN_LIFETIME = timedelta(days=env.int("DJANGO_MOBILE_REFRESH_TOKEN_DAYS", default=30))

# Where links in patient emails open. A patient has no web portal, so her
# password-reset and email-confirmation messages open the app: a custom scheme
# (``momcare://``) or a universal/app link (``https://momcare.solutions/app/``).
# Empty switches the app links off (web link only). Staff invitations always
# use FRONTEND_URL.
MOMCARE_MOBILE_APP_LINK_BASE = env("DJANGO_MOMCARE_MOBILE_APP_LINK_BASE", default="momcare://")

# Served by GET /api/app/config/ (public). The app compares its own version with
# these on launch: below the minimum it must update; below the latest it may.
MOMCARE_APP_MIN_SUPPORTED_VERSION = env("DJANGO_MOMCARE_APP_MIN_SUPPORTED_VERSION", default="1.0.0")
MOMCARE_APP_LATEST_VERSION = env("DJANGO_MOMCARE_APP_LATEST_VERSION", default="1.0.0")
# Feature switches the app reads. Every key is listed (off unless named in the
# env list) so the app never has to guess what a missing key means. A feature
# is switched on here only once its backend phase has shipped.
MOMCARE_APP_FEATURE_KEYS = [
    "band_pairing",
    "sos",
    "ngo_band_application",
    "documents",
    "family_alerts",
    "symptom_reports",
    # Phase 18: her own EPDS/PHQ-9 in the app (the hospital switch is
    # ``mental_health_screening``; this is the global rollout).
    "mental_health_self_screening",
    # Phase 19: the patient-app companions, family access and teleconsult (the
    # hospital switches have the same keys; these are the global rollout).
    "fetal_movements",
    "contraction_timer",
    "birth_plan",
    "family_access",
    "teleconsult",
    # Phase 20: the weekly pregnancy content (the hospital switch has the same key).
    "weekly_content",
    # Phase 21: linking her app to an NGO's community record (my-community) and
    # answering NGOs' feedback surveys in the app. NGO features, so there is no
    # hospital switch: these are the only rollout switches.
    "community_link",
    "surveys",
    # Her AI assistant (21 Dec 2026): the global rollout switch; once she is
    # enrolled her hospital's ``ai_assistant`` switch applies as well.
    "ai_assistant",
    # Care messaging (21 Dec 2026): the global rollout of the app's Messages
    # screen; her hospital's ``care_messages`` switch decides the endpoints.
    "care_messages",
]
MOMCARE_APP_FEATURES_ENABLED = env.list("DJANGO_MOMCARE_APP_FEATURES_ENABLED", default=[])

# Consent texts (Phase 4, D22). Per purpose, the text versions the app or the
# portal may say it showed; the LAST one is the current text. A new wording is
# a new version appended here, so every recorded consent still names the exact
# words she agreed to.
MOMCARE_CONSENT_TEXT_VERSIONS = {
    "family_alerts": ["2026-12-01"],
    "ngo_band_programme": ["2026-12-01"],
    "emergency_location": ["2026-12-01"],
    "document_storage": ["2026-12-01"],
    "ai_meal_recognition": ["2026-12-02"],
    # Phase 19 (design X5): letting the family members she invites read the
    # five fixed views of her pregnancy.
    "family_access": ["2026-12-03"],
    # Her AI assistant (21 Dec 2026): her typed questions go to an AI model.
    "ai_assistant": ["2026-12-21"],
}

# Phase 21 (design X5): the NGO-side consent store's text versions, kept apart
# from MOMCARE_CONSENT_TEXT_VERSIONS on purpose -- those are her hospital
# record's purposes (my-consents, the content console), and a community member
# may have no app account and no hospital. ``community_outreach``: the NGO may
# keep her details and record its home visits; ``home_location``: it may keep
# her home's coordinates; ``community_referral``: the text of her per-referral
# acknowledgement that the summary goes to the named hospital. The last entry
# of each list is current; the wording is held in the field app and her app.
MOMCARE_COMMUNITY_CONSENT_TEXT_VERSIONS = {
    "community_outreach": ["2026-12-04"],
    "home_location": ["2026-12-04"],
    "community_referral": ["2026-12-04"],
}
# How long a six-digit "link my app" code a field worker shows her stays
# usable (minutes). Short on purpose: six digits are guessable at scale, so a
# code lives minutes, is single-use and the endpoint is throttled.
MOMCARE_COMMUNITY_LINK_CODE_MINUTES = env.int("DJANGO_MOMCARE_COMMUNITY_LINK_CODE_MINUTES", default=15)

# Frontend origin — used to build links that are opened in the SPA, not the API
# (invitation acceptance, password reset). Must not be derived from the request:
# an attacker-supplied Host header would otherwise end up inside an email.
# -------------------------------------------------------------------------------
FRONTEND_URL = env("DJANGO_FRONTEND_URL", default="http://localhost:3000")

# How long a password-reset link stays valid. Django's default is three days,
# which is a long time for a credential sitting in an inbox. One hour is enough
# to walk to a computer and short enough that a forwarded or leaked email is
# usually already useless.
PASSWORD_RESET_TIMEOUT = 60 * 60

# How long a staff invitation link stays valid. Separate from the reset link:
# an invitation is often opened a day or two later (a weekend, a night shift),
# and the email says "72 hours" because this says 72 hours.
STAFF_INVITE_TIMEOUT = env.int("DJANGO_STAFF_INVITE_TIMEOUT_HOURS", default=72) * 60 * 60

# Failed sign-ins allowed per email address within the window, whatever IP they
# come from. Counts failures only -- see core/common/throttling.py.
LOGIN_FAILURE_LIMIT = env.int("DJANGO_LOGIN_FAILURE_LIMIT", default=5)
LOGIN_FAILURE_WINDOW_SECONDS = env.int("DJANGO_LOGIN_FAILURE_WINDOW_SECONDS", default=15 * 60)

# How long a hospital's status is cached between the per-request checks that
# lock a suspended hospital out. Suspending through the model clears it at once;
# this bounds how stale another worker's copy can be.
ORG_STATUS_CACHE_SECONDS = env.int("DJANGO_ORG_STATUS_CACHE_SECONDS", default=30)

# How long a signed private-file link (staff photo, licence image) works.
# Links are minted fresh in every API response that shows the file, so this
# only needs to outlive the page load that uses it.
SIGNED_FILE_URL_MAX_AGE = env.int("DJANGO_SIGNED_FILE_URL_MAX_AGE_SECONDS", default=15 * 60)

# ── Documents and OCR (Phase 6) ──────────────────────────────────────────────
# Where uploaded documents live: "default" = STORAGES["default"] (the S3 bucket
# in production when DJANGO_STORAGE_* is set, else local disk), "database" =
# Postgres via DatabaseStorage (survives a redeploy and is readable by a
# separate OCR worker), "local" = this container's MEDIA_ROOT. production.py
# picks "default" with a bucket and "database" without one.
MOMCARE_MEDIA_STORAGE = env("DJANGO_MOMCARE_MEDIA_STORAGE", default="local")
# "local" documents live here: outside MEDIA_ROOT, never served as static files.
MOMCARE_PRIVATE_MEDIA_ROOT = env("DJANGO_MOMCARE_PRIVATE_MEDIA_ROOT", default=str(BASE_DIR / "private_media"))
# A document link is minted after a scope check and works this long (roadmap: ~5 minutes).
MOMCARE_MEDIA_LINK_MAX_AGE = env.int("DJANGO_MOMCARE_MEDIA_LINK_MAX_AGE_SECONDS", default=5 * 60)
# An upload that was never attached by a Save (a pre-fill nobody saved) is removed after this.
MOMCARE_MEDIA_UNATTACHED_HOURS = env.int("DJANGO_MOMCARE_MEDIA_UNATTACHED_HOURS", default=24)
# A soft-deleted document's bytes are kept this long (an undo window), then removed.
MOMCARE_MEDIA_DELETE_GRACE_DAYS = env.int("DJANGO_MOMCARE_MEDIA_DELETE_GRACE_DAYS", default=30)
# Phase 12: a report export (CSV/PDF) can be downloaded for this long, then
# cleanup_media removes its bytes (the export row stays, marked expired).
MOMCARE_REPORT_EXPORT_HOURS = env.int("DJANGO_MOMCARE_REPORT_EXPORT_HOURS", default=24)
# Phase 12: a pending population insight older than this is started again
# (its worker job was lost).
MOMCARE_POPULATION_INSIGHT_RETRY_MINUTES = env.int("DJANGO_MOMCARE_POPULATION_INSIGHT_RETRY_MINUTES", default=15)
# Phase 13: her own data export (JSON) can be downloaded for this long, then
# cleanup_media removes its bytes (the export row stays, marked expired).
MOMCARE_DATA_EXPORT_HOURS = env.int("DJANGO_MOMCARE_DATA_EXPORT_HOURS", default=24)
# Phase 18 (design C9): a printable antenatal card or discharge summary can be
# downloaded for this long, then cleanup_media removes its bytes.
MOMCARE_PRINTOUT_HOURS = env.int("DJANGO_MOMCARE_PRINTOUT_HOURS", default=24)
# Phase 13: prune_notifications removes notifications that were read more than
# this many days ago (unread ones are kept whatever their age).
MOMCARE_NOTIFICATION_RETENTION_DAYS = env.int("DJANGO_MOMCARE_NOTIFICATION_RETENTION_DAYS", default=180)
# Phase 16 (design A6): sign-in events (AuthEvent) are kept this many days,
# then deleted by prune_auth_events (beat daily; a cron where there is no beat).
MOMCARE_AUTH_EVENT_RETENTION_DAYS = env.int("DJANGO_MOMCARE_AUTH_EVENT_RETENTION_DAYS", default=90)
# Phase 13: where check_heartbeats sends "escalation has stopped" (empty = log
# only), how stale the escalation heartbeat may get, and how long to wait
# before telling again while it stays stale.
MOMCARE_OPS_ALERT_EMAIL = env("DJANGO_MOMCARE_OPS_ALERT_EMAIL", default="")
MOMCARE_HEARTBEAT_STALE_MINUTES = env.int("DJANGO_MOMCARE_HEARTBEAT_STALE_MINUTES", default=10)
MOMCARE_HEARTBEAT_ALERT_COOLDOWN_MINUTES = env.int("DJANGO_MOMCARE_HEARTBEAT_ALERT_COOLDOWN_MINUTES", default=60)
# Phase 13: a request slower than this is logged (method, path and time only,
# never the query string or body). 0 turns the log off.
MOMCARE_SLOW_REQUEST_MS = env.int("DJANGO_MOMCARE_SLOW_REQUEST_MS", default=1000)
MOMCARE_MEDIA_MAX_IMAGE_BYTES = 10 * 1024 * 1024
MOMCARE_MEDIA_MAX_PDF_BYTES = 20 * 1024 * 1024
MOMCARE_MEDIA_MAX_PDF_PAGES = 10
# "easyocr" (the real engine, needs the `ocr` dependency group) or "fake" (a
# deterministic stand-in for tests and development; its output is labelled
# engine="fake" so it can never pass for a real reading).
MOMCARE_OCR_ENGINE = env("DJANGO_MOMCARE_OCR_ENGINE", default="easyocr")
# Where the EasyOCR weights are; empty = EasyOCR's own default (~/.EasyOCR).
MOMCARE_OCR_MODEL_DIR = env("DJANGO_MOMCARE_OCR_MODEL_DIR", default="")
# Download missing weights from GitHub at start-up. Off in production: the
# worker's build step downloads them once (DEPLOY.md).
MOMCARE_OCR_DOWNLOAD_MODELS = env.bool("DJANGO_MOMCARE_OCR_DOWNLOAD_MODELS", default=False)
# A field whose confidence (OCR x parsing certainty) is below this is flagged
# needs_attention for the person checking the form.
MOMCARE_OCR_ATTENTION_THRESHOLD = env.float("DJANGO_MOMCARE_OCR_ATTENTION_THRESHOLD", default=0.75)
# Test/dev only: text the fake engine "reads" (one line per row) instead of its
# built-in sample for the purpose.
MOMCARE_FAKE_OCR_TEXT: str | None = None
# Lab report photos (10 Dec 2026, core/media/quality.py): an upload below any of
# these is refused at once with "take it again". Calibrated on synthetic pages
# only; tune here once real phone photos have been measured.
MOMCARE_REPORT_PHOTO_MIN_SIDE_PX = env.int("DJANGO_MOMCARE_REPORT_PHOTO_MIN_SIDE_PX", default=400)
MOMCARE_REPORT_PHOTO_MIN_BRIGHTNESS = env.float("DJANGO_MOMCARE_REPORT_PHOTO_MIN_BRIGHTNESS", default=40.0)
MOMCARE_REPORT_PHOTO_MIN_SPREAD = env.float("DJANGO_MOMCARE_REPORT_PHOTO_MIN_SPREAD", default=25.0)
MOMCARE_REPORT_PHOTO_MIN_SHARPNESS = env.float("DJANGO_MOMCARE_REPORT_PHOTO_MIN_SHARPNESS", default=20.0)
# After OCR (modules/pregnancy/labs/checks.py): a report whose patient name was
# read with at least this confidence and shares no word with hers is closed and
# a new upload asked for. A less certain name is only flagged for the clinician.
MOMCARE_REPORT_NAME_CHECK_MIN_CONFIDENCE = env.float("DJANGO_MOMCARE_REPORT_NAME_CHECK_MIN_CONFIDENCE", default=0.75)

# ── Nutrition daily log (Phase 14) ───────────────────────────────────────────
# FatSecret Platform API (OAuth 2.0 client credentials). Both empty = food
# search uses the local USDA SR28 table and says so (provider "local"). The
# secret is never logged or returned.
FATSECRET_CLIENT_ID = env("DJANGO_FATSECRET_CLIENT_ID", default="")
FATSECRET_CLIENT_SECRET = env("DJANGO_FATSECRET_CLIENT_SECRET", default="")
# USDA FoodData Central API v1 (a free api.data.gov key). Empty = not asked:
# no DEMO_KEY fallback, its shared per-IP limit (about 30 requests an hour)
# would refuse most searches and only add latency before the local table
# answers. Asked after FatSecret, before the local table. Never logged or
# returned; sent in the X-Api-Key header.
USDA_FDC_API_KEY = env("DJANGO_USDA_FDC_API_KEY", default="")
# Meal-photo recognition engine: see MOMCARE_MEAL_RECOGNITION_ENGINE below the
# OpenRouter key (its default depends on whether a key is set).
# Test/dev only: the local food codes the fake engine "recognises".
MOMCARE_FAKE_MEAL_GUESSES: list[str] | None = None

# Printed in every transactional email as the address to contact for help, so
# it has to be one somebody actually reads. Configurable because the right
# answer differs between a laptop, a demo deployment and a real one.
SUPPORT_EMAIL = env("DJANGO_SUPPORT_EMAIL", default="support@momcare.solutions")

# CORS / CSRF — required for the SPA to send the credentialed refresh cookie.
# -------------------------------------------------------------------------------
CORS_ALLOW_CREDENTIALS = True
CORS_ALLOWED_ORIGINS = env.list(
    "DJANGO_CORS_ALLOWED_ORIGINS",
    default=["http://localhost:3000", "http://127.0.0.1:3000"],
)
# The app's own headers (Phase 4 token mode, its version, a gzip upload) must pass a
# browser's preflight too, or a Flutter web build on an allowed origin cannot use
# mobile token mode. Headers only: no origin is added here (11 Dec 2026).
CORS_ALLOW_HEADERS = [
    *default_headers,
    "ngrok-skip-browser-warning",
    "x-client-type",
    "x-app-version",
    "content-encoding",
]
CSRF_TRUSTED_ORIGINS = env.list(
    "DJANGO_CSRF_TRUSTED_ORIGINS",
    default=CORS_ALLOWED_ORIGINS,
)

# Password Reset
# ------------------------------------------------------------------------------
PASSWORD_RESET_TIMEOUT = 3600
# NOTE: the reset link uses FRONTEND_URL, defined once above. It was redefined
# here with a stale :5173 default, which silently won and sent every invitation
# email to a port nothing runs on. Define it in one place only.

# AI SUMMARY
# ------------------------------------------------------------------------------
# OpenRouter is a single OpenAI-compatible gateway to many underlying models --
# see docs/design/2026-09-27-ai-summary-design.md for the full reasoning. The
# API key is a deploy-time secret; the *model choice* and *instructions* are
# runtime-editable via AIProviderConfig (core.ai.models), not read from here
# again after the config row's first creation.
OPENROUTER_API_KEY = env("DJANGO_OPENROUTER_API_KEY", default="")
# Seed values only -- used the first time AIProviderConfig's row is created.
# google/gemini-2.5-flash was retired by OpenRouter (404 "no provider serves this
# model", checked from production 2 Dec 2026); the live config row already runs
# gemini-2.5-flash-lite, so a fresh database seeds the same working id.
MOMCARE_AI_SUMMARY_DEFAULT_MODEL = env(
    "DJANGO_MOMCARE_AI_SUMMARY_DEFAULT_MODEL", default="google/gemini-2.5-flash-lite"
)
MOMCARE_AI_SUMMARY_DEFAULT_MAX_WORDS = env.int("DJANGO_MOMCARE_AI_SUMMARY_DEFAULT_MAX_WORDS", default=130)
# How stale an AISummary must be before the periodic refresh command touches
# it. Low-stakes, easy to tune once real cost data exists.
MOMCARE_AI_SUMMARY_REFRESH_HOURS = env.int("DJANGO_MOMCARE_AI_SUMMARY_REFRESH_HOURS", default=4)

# Meal-photo recognition (Phase 14, MC-020): "ai_vision" (her photo -- only with
# her ai_meal_recognition consent -- goes to an OpenRouter vision model, which
# names the foods and estimates portions; nutrients always come from the food
# tables), "none" (no guess: she says what she ate) or "fake" (tests/dev,
# labelled). Defaults to ai_vision only when an OpenRouter key exists.
MOMCARE_MEAL_RECOGNITION_ENGINE = env(
    "DJANGO_MOMCARE_MEAL_RECOGNITION_ENGINE", default="ai_vision" if OPENROUTER_API_KEY else "none"
)
# Its own model setting, not AIProviderConfig.current_model: that one is the
# platform admin's choice for text summaries and need not accept images.
# Default checked live on 2 Dec 2026 (a biryani photo was named and weighed);
# the previous default, gemini-2.5-flash, had been retired by OpenRouter.
MOMCARE_MEAL_VISION_MODEL = env("DJANGO_MOMCARE_MEAL_VISION_MODEL", default="google/gemini-3.8-flash")

# Meal photos the AI looks at in 24 hours: free, and with MomCare Plus (owner,
# 26 Dec 2026). A scan that failed is not counted; typing food has no limit.
MOMCARE_MEAL_SCANS_FREE = env.int("DJANGO_MOMCARE_MEAL_SCANS_FREE", default=1)
MOMCARE_MEAL_SCANS_PLUS = env.int("DJANGO_MOMCARE_MEAL_SCANS_PLUS", default=10)

# Her AI assistant (21 Dec 2026, docs/design/2026-12-21-patient-ai-assistant-design.md):
# general pregnancy questions, answered through OpenRouter only with her
# ai_assistant consent. Its own setting (default: the platform's summary
# default), so the admin's summary model choice never changes what she reads.
MOMCARE_ASSISTANT_MODEL = env("DJANGO_MOMCARE_ASSISTANT_MODEL", default=MOMCARE_AI_SUMMARY_DEFAULT_MODEL)

# Phase 3 (D20): staff onboarding requires the date of birth and, with a pregnancy,
# first-visit hemoglobin + glucose -- they are the risk engine's carried-forward
# inputs. On by default; production.py turns it off until the portal's onboarding
# form sends those fields, so the live portal keeps working (missing inputs are then
# recorded as completeness=partial, never assumed normal).
MOMCARE_STRICT_ONBOARDING = env.bool("DJANGO_MOMCARE_STRICT_ONBOARDING", default=True)

# NOTIFICATIONS AND ALERT EMAIL (Phase 7, decision D12, proposal P1)
# ------------------------------------------------------------------------------
# True only in config/settings/production.py. Decides whether the test-inbox
# redirect below is compulsory (outside production) or opt-in (production).
MOMCARE_IS_PRODUCTION = False
# Where every email goes outside production (P1). Outside production, when this
# is empty and the mail backend really delivers (SMTP/Resend), alert and family
# emails are not sent at all (outbox row "skipped_disabled"); other emails keep
# their recipient. In production it is opt-in: set it to try alert emails on the
# live API without reaching real clinicians or families.
MOMCARE_TEST_INBOX = env("DJANGO_MOMCARE_TEST_INBOX", default="")
# Alert and family emails. On outside production (where the redirect above
# applies); production.py defaults it to False, because one Resend quota is
# shared by every hospital (commit da94b70). With it off the outbox still records
# a "skipped_disabled" row per recipient, so the portal shows why no email went.
# In-app notifications do not depend on it.
MOMCARE_ALERT_EMAILS_ENABLED = env.bool("DJANGO_MOMCARE_ALERT_EMAILS_ENABLED", default=True)
# How long the family "I am with her" link stays usable.
MOMCARE_PRESENCE_LINK_HOURS = env.int("DJANGO_MOMCARE_PRESENCE_LINK_HOURS", default=24)
# Most emergency contacts one patient may have (MC-003 asks for "several").
MOMCARE_MAX_EMERGENCY_CONTACTS = 5

# PATIENT-APP COMPANIONS, FAMILY ACCESS AND TELECONSULT (Phase 19)
# ------------------------------------------------------------------------------
# How long a family invitation link works (its own token type, like a staff
# invitation: single use, dead once accepted or re-sent).
MOMCARE_FAMILY_INVITE_HOURS = env.int("DJANGO_MOMCARE_FAMILY_INVITE_HOURS", default=72)
# Most family members (invited or active) one woman may have at a time.
MOMCARE_FAMILY_MAX_GRANTS = env.int("DJANGO_MOMCARE_FAMILY_MAX_GRANTS", default=5)
# Video rooms for teleconsult appointments (design X12, appointments/video.py).
# "jitsi" (default): a random room on MOMCARE_VIDEO_JITSI_BASE_URL -- the public
# meet.jit.si is a third-party server where anyone holding the link can join and
# calls are not end-to-end encrypted by default: demos only. Point the base URL
# at a self-hosted Jitsi (or a contracted provider) before real use. "none": no
# link at all (the clinician phones her).
MOMCARE_VIDEO_PROVIDER = env("DJANGO_MOMCARE_VIDEO_PROVIDER", default="jitsi")
MOMCARE_VIDEO_JITSI_BASE_URL = env("DJANGO_MOMCARE_VIDEO_JITSI_BASE_URL", default="https://meet.jit.si")
# The video-call terms she acknowledges per booking (the wording lives in the
# app; the LAST version is the current one, as for consent texts).
MOMCARE_VIDEO_TERMS_VERSIONS = ["2026-12-03"]

# PLATFORM ADMIN CONSOLE (Phase 9)
# ------------------------------------------------------------------------------
# Two-factor sign-in (TOTP) for platform admins. Once an account has confirmed
# an authenticator, every sign-in of that account needs a code, whatever this
# says. When this is on, a platform admin who has NOT enrolled is refused by
# every platform-admin endpoint (403, code "mfa_required") until they enrol and
# sign in with a code; the enrolment endpoints stay open to them. Off by
# default -- in production too -- so a deploy cannot lock out the live demo's
# platform admin, who has no authenticator yet. See DEPLOY.md before turning on.
MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED = env.bool("DJANGO_MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED", default=False)
# Phase 23 (design A6): break-glass for the admin IP allow-list. True switches
# enforcement off whatever rules the console holds (a Railway variable, so a
# locked-out admin needs no database access to get back in).
MOMCARE_PLATFORM_ADMIN_IP_ALLOWLIST_DISABLED = env.bool(
    "DJANGO_MOMCARE_PLATFORM_ADMIN_IP_ALLOWLIST_DISABLED", default=False
)
# The name an authenticator app shows beside the code.
MOMCARE_MFA_ISSUER = env("DJANGO_MOMCARE_MFA_ISSUER", default="MomCare")
# How long the password step's mfa_token stays usable.
MOMCARE_MFA_LOGIN_TOKEN_SECONDS = 5 * 60

# CONTENT, ANNOUNCEMENTS AND SUPPORT (Phase 20)
# ------------------------------------------------------------------------------
# Content versions (tips, weekly content, consent texts, email wording,
# danger-sign wording, crisis helplines) are approved before they are
# published. When this is on, the approver must be a different platform admin
# from the version's author and submitter. Off by default while the live system
# has a single platform admin (design D26/§9 q7); turn it on before real use.
MOMCARE_CONTENT_SECOND_APPROVER_REQUIRED = env.bool("DJANGO_MOMCARE_CONTENT_SECOND_APPROVER_REQUIRED", default=False)
# The Urdu audio of the weekly content (console upload only): MP3, M4A or OGG,
# checked on the bytes, at most this size.
MOMCARE_CONTENT_AUDIO_MAX_BYTES = env.int("DJANGO_MOMCARE_CONTENT_AUDIO_MAX_BYTES", default=10 * 1024 * 1024)
