"""Stream simulated band windows for one test patient, through the real ingestion path.

    uv run python manage.py simulate_band --email mother@apicheck.test --scenario gradual_hypertension
    uv run python manage.py simulate_band --email mother@apicheck.test --scenario out_of_order --windows 36

Registers the band at her hospital if it is not there yet, hands it to her
active pregnancy (backdated to just before the first window, as if the
hospital gave it to her that long ago), pairs it, then uploads the scenario's
windows in the order her phone would (``simulator.upload_plan``) through
``ingestion.ingest_windows`` -- the same function the API calls, so every
window is scored and alerts are raised exactly as for real uploads.

Scenarios: normal, gradual_hypertension, sensor_dropout, offline_buffering,
out_of_order. To drive the HTTP API instead, use ``scripts/band_simulator.py``
(run this command with ``--setup-only`` first so the band is hers).

Refuses with DEBUG off: it writes readings and alerts for a real patient.
"""

from datetime import datetime, timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.vitals import devices, ingestion, simulator
from momcare_platform.modules.pregnancy.vitals.models import Device, VitalReading
from momcare_platform.modules.pregnancy.vitals.services import MonitoringError, assign_device


class Command(BaseCommand):
    help = "Stream simulated five-minute band windows for a test patient (DEBUG only)."

    def add_arguments(self, parser):
        parser.add_argument("--email", required=True, help="The patient's login email.")
        parser.add_argument("--scenario", choices=simulator.SCENARIOS, default="normal")
        parser.add_argument("--windows", type=int, default=36, help="How many windows (default 36 = 3 hours).")
        parser.add_argument("--serial", default="", help="Band serial (default SIM-<first 8 of her pregnancy id>).")
        parser.add_argument("--seed", type=int, default=7)
        parser.add_argument(
            "--setup-only",
            action="store_true",
            help="Register, assign and pair the band, then stop (for scripts/band_simulator.py).",
        )

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("simulate_band refuses to run with DEBUG off.")
        count = options["windows"]
        if not 1 <= count <= 2016:
            raise CommandError("--windows must be between 1 and 2016 (one week).")
        with bypass_rls():
            self._run(options, count)

    def _run(self, options, count):
        pregnancy = (
            Pregnancy.objects.filter(patient__user__email__iexact=options["email"], status=Pregnancy.STATUS_ACTIVE)
            .select_related("patient__location", "patient__user")
            .first()
        )
        if pregnancy is None:
            raise CommandError("No active pregnancy for a patient with that login email.")
        patient = pregnancy.patient
        serial = options["serial"] or f"SIM-{str(pregnancy.pk)[:8].upper()}"
        windows = simulator.generate(options["scenario"], count, seed=options["seed"])
        first_start = datetime.fromisoformat(windows[0]["window_start"])

        device, _ = Device.objects.get_or_create(
            serial_number=serial,
            defaults={"organization_id": patient.location.organization_id, "notes": "Simulated band"},
        )
        hospital_id = patient.location.organization_id
        # An NGO band (Phase 10A) is simulated only once it is on her pregnancy.
        if device.organization_id != hospital_id and device.wearer_organization_id != hospital_id:
            raise CommandError(f"Band {serial} belongs to another hospital.")
        current = devices.device_for_pregnancy(pregnancy)
        if current is not None and current.pk != device.pk:
            raise CommandError(
                f"She already wears band {current.serial_number}; pass --serial {current.serial_number}."
            )
        if device.status != Device.STATUS_ASSIGNED:
            if device.status not in devices.PAIRABLE_STATUSES:
                device.status = Device.STATUS_IN_STOCK
                device.save(update_fields=["status", "updated_at"])
            try:
                assign_device(device=device, pregnancy=pregnancy)
            except MonitoringError as exc:
                raise CommandError(str(exc)) from exc
        # As if the hospital handed the band over just before the first window.
        handed_over = first_start - timedelta(minutes=1)
        if device.assigned_at is None or device.assigned_at > handed_over:
            Device.objects.filter(pk=device.pk).update(assigned_at=handed_over)
        device.refresh_from_db()
        devices.pair_device(pregnancy=pregnancy, serial_number=serial, actor=patient.user)
        device.refresh_from_db()
        self.stdout.write(f"Band {serial} paired with {patient.full_name}'s pregnancy {pregnancy.pk}.")
        if options["setup_only"]:
            return

        totals = {"created": 0, "duplicate": 0, "rejected": 0}
        levels: dict[str, int] = {}
        for batch in simulator.upload_plan(options["scenario"], windows, seed=options["seed"]):
            parsed = ingestion.parse_batch({"windows": batch})
            for result in ingestion.ingest_windows(device, parsed):
                totals[result["status"]] += 1
                if result["status"] == "created" and result["final_risk_level"]:
                    levels[result["final_risk_level"]] = levels.get(result["final_risk_level"], 0) + 1
            device.refresh_from_db()

        from momcare_platform.modules.pregnancy.alerts.models import Alert  # noqa: PLC0415

        alert = Alert.objects.filter(pregnancy=pregnancy, status__in=Alert.LIVE_STATUSES).first()
        quality = dict.fromkeys(dict(VitalReading.QUALITY_CHOICES), 0)
        for value in VitalReading.objects.filter(
            device=device, window_start__in=[w["window_start"] for w in windows]
        ).values_list("window_quality", flat=True):
            quality[value] = quality.get(value, 0) + 1
        self.stdout.write(
            f"Scenario {options['scenario']}: {totals['created']} created, {totals['duplicate']} duplicate, "
            f"{totals['rejected']} rejected.",
        )
        self.stdout.write(f"Window quality: {quality}. Risk levels of new windows: {levels}.")
        self.stdout.write(
            f"Live vitals alert: {alert.level} (tier {alert.tier})." if alert else "No live vitals alert.",
        )
