"""The channel seam: producers call ``notify()``, channels deliver (Phase 7).

A producer (an alert being raised, a lab report verified, a band going quiet)
says *who* should hear *what*, and through which channels. It never knows how a
channel works, so adding Firebase push or SMS later is a new class registered
here, not a change to any producer (roadmap Phase 7 item 7, decision D12).

Registered today:

- ``in_app`` -- a ``Notification`` row per recipient; always on.
- ``email`` -- one email per recipient through the ``EmailOutbox``
  (``notifications.outbox``), with the P1 safeguards: switched off unless
  configured, redirected to the test inbox outside production, at most one
  email per target per recipient, non-critical email mutable by preference.

- ``push`` (22 Dec 2026) -- Firebase Cloud Messaging to the recipient's
  registered phones (``notifications.push``), for the allow-listed types only
  (``push.PUSH_TYPES``), with fixed words, never the notification's text. It
  needs the ``in_app`` rows (their ids ride in the push), so a producer asks
  for ``(IN_APP, PUSH)``. Without Firebase credentials it sends nothing.

``sms`` exists as a class so the seam is visible, but is not registered:
asking for it raises ``ChannelNotAvailable`` rather than quietly dropping a
message somebody thinks was sent.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.notifications.models import Notification

logger = logging.getLogger(__name__)

IN_APP = "in_app"
EMAIL = "email"
PUSH = "push"
SMS = "sms"


class ChannelNotAvailable(Exception):
    """A producer asked for a channel this deployment does not have."""


@dataclass(frozen=True)
class EmailContent:
    """What the email channel sends, per recipient. ``subject``/``body`` are
    callables of the recipient so a body can greet them by name; ``dedupe_key``
    is called with the recipient to build "one email per target per person"."""

    subject: object  # Callable[[User], str]
    body: object  # Callable[[User], str]
    target_kind: str
    target_id: UUID | str
    organization_id: object
    reason: str = ""
    critical: bool = True
    audience: str = "staff"


@dataclass
class Message:
    """One thing to tell a set of people."""

    recipients: Sequence
    notification_type: str
    text: str
    target_kind: str = ""
    target_id: UUID | str | None = None
    email: EmailContent | None = None
    results: dict = field(default_factory=dict)


class Channel(Protocol):
    name: str

    def deliver(self, message: Message) -> object: ...


class InAppChannel:
    """One ``Notification`` row per recipient, in their own organization."""

    name = IN_APP

    def deliver(self, message: Message) -> list[Notification]:
        recipients = _unique(message.recipients)
        if message.notification_type in Notification.MUTABLE_IN_APP_TYPES:
            recipients = _not_muted(recipients, message.notification_type)
        rows = [
            Notification(
                organization_id=recipient.organization_id,
                # Phase 10B: an NGO member's row is their NGO's (RLS on
                # app.current_ngo_id); a hospital user's stays on the org.
                ngo_id=getattr(recipient, "ngo_id", None),
                recipient=recipient,
                notification_type=message.notification_type,
                message=message.text[:255],
                target_kind=message.target_kind,
                related_object_id=message.target_id,
            )
            for recipient in recipients
        ]
        if not rows:
            return []
        # Written under the bypass on purpose: a producer may run in one
        # hospital's request (a reading posted by staff) while a recipient has no
        # hospital yet (her, before enrolment), and RLS checks an INSERT against
        # the policy too. This writes rows it built itself; it reads nothing.
        with bypass_rls():
            return Notification.objects.bulk_create(rows)


class EmailChannel:
    """Through the outbox; see ``notifications.outbox.send_staff_email``."""

    name = EMAIL

    def deliver(self, message: Message) -> list:
        if message.email is None:
            return []
        from momcare_platform.core.notifications import outbox  # noqa: PLC0415

        content = message.email
        return [
            outbox.send_staff_email(
                recipient,
                organization_id=content.organization_id,
                target_kind=content.target_kind,
                target_id=content.target_id,
                subject=content.subject(recipient),  # type: ignore[operator]
                body=content.body(recipient),  # type: ignore[operator]
                reason=content.reason,
                critical=content.critical,
                audience=content.audience,
            )
            for recipient in _unique(message.recipients)
        ]


class PushChannel:
    """Firebase push (22 Dec 2026). One job per in-app row whose recipient has
    an active device, through ``enqueue()`` (queue ``email``: no new worker;
    inline without a broker). A type outside ``push.PUSH_TYPES`` never pushes,
    whoever asks. Never raises: a push is a courtesy, the in-app row is the
    record."""

    name = PUSH

    def deliver(self, message: Message) -> list:
        from momcare_platform.core.notifications import push  # noqa: PLC0415

        if not push.pushes(message.notification_type):
            return []
        rows = message.results.get(IN_APP) or []
        if not rows or not push.enabled():
            return []
        from momcare_platform.core.common.tasks import enqueue  # noqa: PLC0415
        from momcare_platform.core.notifications.models import PushDevice  # noqa: PLC0415
        from momcare_platform.core.notifications.tasks import send_push_task  # noqa: PLC0415

        with_devices = set(
            PushDevice.objects.filter(user_id__in=[row.recipient_id for row in rows], is_active=True).values_list(
                "user_id", flat=True
            )
        )
        queued = []
        for row in rows:
            if row.recipient_id not in with_devices:
                continue
            try:
                enqueue(send_push_task, str(row.pk), inline=functools.partial(push.send_notification_push, row.pk))
            except Exception:  # noqa: BLE001 - never break the producer
                logger.exception("Push: could not start the push job.")
                continue
            queued.append(row.pk)
        return queued


class SmsChannel:
    """SMS: not built (D12)."""

    name = SMS

    def deliver(self, message: Message) -> object:
        raise NotImplementedError("SMS notifications are not built yet (decision D12).")


# Only what really works is registered. SMS is added here when built.
REGISTRY: dict[str, Channel] = {
    IN_APP: InAppChannel(),
    EMAIL: EmailChannel(),
    PUSH: PushChannel(),
}


def _not_muted(recipients: list, notification_type: str) -> list:
    """Drop the people who muted this (mutable) in-app type. Preferences are
    not tenant data (no RLS); one query for the whole list."""
    from momcare_platform.core.notifications.models import NotificationPreference  # noqa: PLC0415

    muted = {
        user_id
        for user_id, types in NotificationPreference.objects.filter(
            user_id__in=[r.pk for r in recipients]
        ).values_list("user_id", "muted_in_app_types")
        if notification_type in (types or [])
    }
    return [r for r in recipients if r.pk not in muted]


def _unique(recipients: Iterable) -> list:
    seen: set = set()
    result = []
    for user in recipients:
        if user is None or user.pk in seen:
            continue
        seen.add(user.pk)
        result.append(user)
    return result


def notify(
    recipients: Iterable,
    *,
    notification_type: str,
    text: str,
    target_kind: str = "",
    target_id=None,
    channels: Sequence[str] = (IN_APP,),
    email: EmailContent | None = None,
) -> Message:
    """Tell ``recipients`` (users) about one event on each of ``channels``.

    Returns the ``Message`` with ``results[channel]`` filled in. An unknown or
    unregistered channel raises before anything is delivered, so a producer
    never half-notifies.
    """
    missing = [name for name in channels if name not in REGISTRY]
    if missing:
        raise ChannelNotAvailable(f"Notification channel(s) not available: {', '.join(missing)}")
    message = Message(
        recipients=_unique(recipients),
        notification_type=notification_type,
        text=text,
        target_kind=target_kind,
        target_id=target_id,
        email=email,
    )
    for name in channels:
        message.results[name] = REGISTRY[name].deliver(message)
    return message
