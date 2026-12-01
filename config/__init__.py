# The Celery app must be loaded whenever Django is, so that every
# ``@shared_task`` binds to it (and to the broker in settings). Without this,
# a web process that never imported config.celery_app sent tasks through
# Celery's default app -- AMQP on localhost -- and every queued job fell back to
# running inline (found while proving the Phase 2 queue against a real Redis).
from .celery_app import app as celery_app

__all__ = ("celery_app",)
