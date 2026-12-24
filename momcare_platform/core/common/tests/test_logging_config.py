"""LOGGING may be applied twice (Django's setup, then the Celery worker's
setup_logging handler); the second pass must not silence our own loggers."""

import logging
import logging.config

from django.conf import settings


def test_reapplying_logging_keeps_existing_app_loggers_enabled():
    logger = logging.getLogger("momcare_platform.core.notifications.push")
    was_disabled = logger.disabled
    try:
        logging.config.dictConfig(settings.LOGGING)
        assert logger.disabled is False
    finally:
        logger.disabled = was_disabled
