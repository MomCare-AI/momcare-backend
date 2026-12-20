"""The periodic safety net for AI Summaries -- catches everything the
enrollment and risk-level-change triggers don't (new notes, care-team
changes, monitoring activity), on a shorter cadence than "once a day".

Run it on a schedule, same operational pattern as escalate_alerts:

    # Linux / macOS - crontab, every 4 hours
    0 */4 * * * cd /srv/momcare && uv run python manage.py refresh_ai_summaries

    # Windows - Task Scheduler, repeat every 4 hours
    schtasks /create /tn MomCareRefreshAISummaries /sc hourly /mo 4 ^
      /tr "cmd /c cd /d D:\\path\\to\\backend && uv run python manage.py refresh_ai_summaries"

Safe to run as often as you like: a summary generated moments ago is simply
skipped until it goes stale again.
"""

from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from momcare_platform.core.ai.services import generate_patient_summary
from momcare_platform.core.common.gating import feature_enabled
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.patients.models import Patient


class Command(BaseCommand):
    help = "Refresh any active patient's AI Summary that is missing or older than the configured staleness window."

    def handle(self, *args, **options):
        cutoff = timezone.now() - timedelta(hours=settings.MOMCARE_AI_SUMMARY_REFRESH_HOURS)

        # This command sweeps every hospital's active patients in one pass,
        # by design -- same sanctioned bypass escalate_alerts already uses.
        # The bypass scope is per-patient, not one covering the whole sweep:
        # generate_patient_summary() calls OpenRouter with no transaction
        # open, and a transaction spanning every patient's HTTP call in the
        # run would hold every one of their row locks for its entire
        # duration.
        with bypass_rls():
            patient_ids = list(
                Patient.objects.filter(is_active=True)
                .filter(Q(ai_summary__isnull=True) | Q(ai_summary__generated_at__lt=cutoff))
                .values_list("pk", flat=True),
            )

        if not patient_ids:
            self.stdout.write("No AI summary was due for a refresh.")
            return

        refreshed = 0
        failed = 0
        switched_off = 0
        for patient_id in patient_ids:
            with bypass_rls():
                patient = Patient.objects.get(pk=patient_id)
            # Review batch 59: a hospital with the AI summary switched off is not a
            # failure; counted as one on every run, the warning hid real outages.
            if not feature_enabled("ai_summary", patient.organization_id):
                switched_off += 1
                continue
            # generate_patient_summary() never raises; it reports whether a new
            # summary was actually written. Counting every attempt as a success
            # once hid a production outage (every call was rejected with 401
            # while this command still printed "Refreshed N").
            if generate_patient_summary(patient, use_rls_bypass=True):
                refreshed += 1
            else:
                failed += 1

        message = f"Refreshed {refreshed} AI summary(ies); {failed} failed."
        if switched_off:
            message += f" {switched_off} skipped (AI summary switched off for their hospital)."
        if failed:
            self.stderr.write(self.style.WARNING(message))
        else:
            self.stdout.write(self.style.SUCCESS(message))
