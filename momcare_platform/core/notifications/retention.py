"""Old-data retention for notifications (Phase 13).

A notification is a short "something needs your attention" for one person
(``models.Notification``): not a compliance record. Once read, and older than
``MOMCARE_NOTIFICATION_RETENTION_DAYS`` (180), it is removed. Unread ones are
kept whatever their age (somebody has not seen them yet).

Never pruned, by design: append-only and audit tables (``AuditLog``,
``PlatformAuditLog``, ``AlertEvent``, ``OrganizationDecision``, consent events,
band/emergency/transfer events), the email outbox (it is each alert's delivery
record) and everything clinical. Those are the record; this is an inbox.
"""

from __future__ import annotations

from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from momcare_platform.core.common.retention import effective as effective_retention
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.notifications.models import Notification

BATCH = 5000


def prune_read_notifications(*, days: int | None = None, now=None, dry_run: bool = False) -> int:
    """Delete read notifications older than ``days``, in batches of 5,000 (short
    transactions on a table every feed reads). Returns how many (would) go."""
    days = effective_retention("notifications_read") if days is None else days
    cutoff = (now or timezone.now()) - timedelta(days=days)
    # read_at is the clock; rows read before read_at existed fall back to updated_at.
    old = Q(is_read=True) & (Q(read_at__lt=cutoff) | Q(read_at__isnull=True, updated_at__lt=cutoff))
    with bypass_rls():
        if dry_run:
            return Notification.objects.filter(old).count()
    removed = 0
    while True:
        with transaction.atomic(), bypass_rls():
            ids = list(Notification.objects.filter(old).values_list("pk", flat=True)[:BATCH])
            if not ids:
                return removed
            removed += Notification.objects.filter(pk__in=ids).delete()[0]
