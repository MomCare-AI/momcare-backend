"""The one seam between "do this now" and "do this on a worker".

Every job that can leave the request path -- AI summaries, care plans and
reading advice, emails -- is started through :func:`enqueue`, never through
``task.delay()`` directly. One function decides, from one setting, whether a
broker exists:

- **No broker** (``REDIS_URL`` unset or ``memory://``: local, CI, tests): the
  job runs inline, immediately, in the caller's transaction and tenant context
  -- exactly the behaviour before Phase 2.
- **Broker** (``REDIS_URL`` is a real ``redis://``: production): the job is sent to its queue
  (``default``, ``ai`` or ``email``; see ``CELERY_TASK_ROUTES``) **after the
  surrounding transaction commits**, so a worker never picks up a job for a row
  that was rolled back or is not yet visible to it. If the broker refuses the
  job at that moment, the worker form runs right there instead: a slow request
  beats a patient with no care plan or an invitation that never leaves.

Callers pass the inline form separately (``inline=``) when the in-request
version differs from the worker version -- the worker has no request, so it
loads rows by id under ``bypass_rls()``, while the inline path must keep using
the objects (and the RLS tenant) it already has.

Also home to the small platform tasks beat schedules: the worker heartbeat and
the daily JWT blacklist cleanup.
"""

from __future__ import annotations

import contextvars
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from celery import Task, shared_task
from django.conf import settings
from django.core.management import call_command
from django.db import transaction

from momcare_platform.core.common import heartbeat

logger = logging.getLogger(__name__)

QUEUED = "queued"
RAN_INLINE = "inline"


_ai_deferred: contextvars.ContextVar[bool] = contextvars.ContextVar("momcare_ai_deferred", default=False)


@contextmanager
def ai_work_deferred() -> Iterator[None]:
    """Phase 23 (bulk onboarding): inside this block, a new reading's AI work
    -- the patient summary and the weekly care plan / reading advice -- is
    **not** started here; the ``ai-sweeps`` cron writes each one that is
    missing (within its 15 minutes). Without a broker that work runs inline,
    and a file of 200 women must not make hundreds of AI calls inside one
    request. Nothing clinical is deferred: the reading, its risk assessment,
    the safety net and any alert happen at once, as always."""
    token = _ai_deferred.set(True)
    try:
        yield
    finally:
        _ai_deferred.reset(token)


def ai_deferred() -> bool:
    return _ai_deferred.get()


def background_jobs_enabled() -> bool:
    """True only when a real broker is configured (and not switched off)."""
    return bool(getattr(settings, "BACKGROUND_JOBS_ENABLED", False))


def enqueue(
    task,
    *args: Any,
    inline: Callable[[], Any] | None = None,
    countdown: int | None = None,
    on_commit: bool = True,
) -> str:
    """Run ``task(*args)`` on a worker if a broker exists, else inline.

    Returns ``"queued"`` or ``"inline"`` so a caller can report honestly what
    happened (an email "queued" has not been delivered yet). ``inline`` replaces
    ``task(*args)`` on the no-broker path. ``countdown`` delays the queued job
    (used to coalesce bursts). ``on_commit=False`` sends at once -- only for a
    caller with no transaction worth waiting for.
    """
    if not background_jobs_enabled():
        if inline is not None:
            inline()
        else:
            task(*args)
        return RAN_INLINE

    def _send() -> None:
        try:
            task.apply_async(args=list(args), countdown=countdown)
        except Exception:
            # The broker is unreachable right now. Better slow than lost.
            # The worker form, not ``inline``: this runs after the commit, when
            # the request's tenant (a SET LOCAL) is gone, so only the form that
            # loads its rows by id the way a worker does can still see them.
            logger.exception("Could not queue %s; running it inline instead.", task.name)
            try:
                task(*args)
            except Exception:
                logger.exception("Inline fallback for %s failed.", task.name)

    if on_commit:
        transaction.on_commit(_send)
    else:
        _send()
    return QUEUED


REDACTED = "(redacted)"


class RedactedArgsTask(Task):
    """A task whose arguments never reach a log line or a monitoring event.

    Celery copies ``argsrepr``/``kwargsrepr`` (by default the arguments
    themselves) into the worker's "Task received" record, its failure record
    and every task event, and the JSON log formatter prints that record's data
    in full. For ``email.send`` the arguments are the whole message: a sign-up
    code, a password-reset or invitation link (valid for days), the address.
    They were in the Railway logs until 13 Dec 2026. Overriding ``apply_async``
    covers every way the task is sent -- :func:`enqueue`, a direct call and
    Celery's own retries, which re-send through it. The worker still receives
    the real arguments; only their printed form is replaced."""

    def apply_async(
        self, args=None, kwargs=None, task_id=None, producer=None, link=None, link_error=None, shadow=None, **options
    ):
        options["argsrepr"] = REDACTED
        options["kwargsrepr"] = REDACTED
        return super().apply_async(
            args,
            kwargs,
            task_id=task_id,
            producer=producer,
            link=link,
            link_error=link_error,
            shadow=shadow,
            **options,
        )


@shared_task(
    base=RedactedArgsTask,
    name="email.send",
    autoretry_for=(Exception,),
    retry_backoff=30,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=4,
)
def send_email_task(subject: str, body: str, to: str) -> None:
    """Deliver one rendered transactional email (see core/common/mail.py).
    Raises so Celery retries a mail server that is briefly down; after the last
    retry the failure is in the worker log."""
    from momcare_platform.core.common.mail import deliver_now  # noqa: PLC0415

    deliver_now(subject, body, to)


@shared_task(name="common.heartbeat")
def heartbeat_task() -> None:
    """Scheduled by beat every minute on the default queue. Its timestamp proves,
    to /health/, that beat is sending and a worker is consuming."""
    heartbeat.beat(heartbeat.WORKER)


@shared_task(name="common.flush_expired_tokens")
def flush_expired_tokens_task() -> None:
    """simplejwt's outstanding/blacklisted token tables grow with every refresh
    rotation; its own command removes the rows whose token has expired."""
    call_command("flushexpiredtokens")
