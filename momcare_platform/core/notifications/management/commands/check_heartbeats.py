"""Email the operator if alert escalation has stopped (Phase 13).

Run every 5-15 minutes from a cron (Railway: a ``check-heartbeats`` service)
or let beat run ``common.check_heartbeats``. Exit code 1 when escalation is
stale, so a cron dashboard shows the failure too.
"""

from django.core.management.base import BaseCommand

from momcare_platform.core.notifications.ops import check_heartbeats


class Command(BaseCommand):
    help = "Check the escalation heartbeat; email MOMCARE_OPS_ALERT_EMAIL (with a cooldown) if it is stale."

    def handle(self, *args, **options):
        result = check_heartbeats()
        escalation = result["escalation"]
        self.stdout.write(
            f"escalation: {escalation['state']} (age {escalation['age_seconds']} s); "
            f"emailed: {result['emailed']} {result['outbox_status']}".rstrip()
        )
        if escalation["state"] != "ok":
            raise SystemExit(1)
