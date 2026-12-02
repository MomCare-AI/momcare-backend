"""Error reporting and slow-request logging (Phase 13).

``sentry_options`` is what ``config/settings/production.py`` passes to
``sentry_sdk.init``. It lives here, not inline in settings, so a test can call
``sentry_sdk.init`` with exactly these options: the locked SDK is 3.x, which
**refuses** the 2.x option ``send_default_pii`` with a ``TypeError`` -- the
settings used to pass it, so setting ``SENTRY_DSN`` would have stopped the
production server from starting (found in Phase 13; Sentry was never turned on).
SDK 3 replaces it with ``data_collection``.
"""

from __future__ import annotations

import logging


def sentry_options(*, environment: str, traces_sample_rate: float = 0.0, log_level: int = logging.INFO) -> dict:
    from sentry_sdk.integrations.celery import CeleryIntegration  # noqa: PLC0415
    from sentry_sdk.integrations.django import DjangoIntegration  # noqa: PLC0415
    from sentry_sdk.integrations.logging import LoggingIntegration  # noqa: PLC0415
    from sentry_sdk.integrations.redis import RedisIntegration  # noqa: PLC0415

    from momcare_platform.core.common.request_logging import scrub_sentry_event  # noqa: PLC0415

    return {
        "integrations": [
            LoggingIntegration(level=log_level, event_level=logging.ERROR),
            DjangoIntegration(),
            CeleryIntegration(),
            RedisIntegration(),
        ],
        "environment": environment,
        "traces_sample_rate": traces_sample_rate,
        # Collect less at the source, before before_send even runs: no user
        # identity, no request bodies, no frame locals (they hold
        # validated_data and patient objects), no SQL parameters.
        "max_request_body_size": "never",
        "data_collection": {
            "user_info": False,
            "http_bodies": [],
            "stack_frame_variables": False,
            "database_query_data": False,
        },
        "before_send": scrub_sentry_event,
    }
