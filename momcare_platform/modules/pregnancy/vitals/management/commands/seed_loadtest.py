"""Seed hospitals, mothers with paired bands, staff and history for load tests (Phase 13).

    uv run python manage.py seed_loadtest --hospitals 2 --patients 250 --staff 25 --history-days 7

Creates, per hospital ``Load Hospital N``: ``--patients`` mothers (app accounts
``band-0001@loadtest.test`` … numbered across hospitals) each with an active
pregnancy and a **paired band** handed over ``--history-days`` + 1 days ago (so
Locust can upload windows going back in time), and ``--staff`` staff accounts
``staff-0001@loadtest.test`` … (the first per hospital a hospital admin, the
rest providers/nurses on the patients' care teams). With ``--history-days``,
each pregnancy also gets one manual reading + risk assessment per
``--history-step-minutes`` (default 60) over that many days, written in bulk
*without* scoring (fast; enough volume for EXPLAIN), and one open alert for every
tenth mother. Every account's password is ``--password`` (hashed once).

DEBUG only: it writes thousands of rows, and records are never deleted -- run
it on a scratch or local database, never a shared one.
"""

from __future__ import annotations

import random
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.locations.models import Location
from momcare_platform.core.organization.models import Organization
from momcare_platform.core.patients.models import Patient, Pregnancy
from momcare_platform.core.staff.models import Staff
from momcare_platform.core.users.models import Role, User
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.vitals.models import Device, RiskAssessment, VitalReading

LEVELS = (RiskAssessment.LEVEL_LOW,) * 8 + (RiskAssessment.LEVEL_MEDIUM, RiskAssessment.LEVEL_HIGH)


class Command(BaseCommand):
    help = "Seed load-test hospitals, mothers with paired bands, staff and reading history (DEBUG only)."

    def add_arguments(self, parser):
        parser.add_argument("--hospitals", type=int, default=2)
        parser.add_argument("--patients", type=int, default=100, help="mothers per hospital")
        parser.add_argument("--staff", type=int, default=10, help="staff accounts per hospital")
        parser.add_argument("--history-days", type=int, default=0)
        parser.add_argument("--history-step-minutes", type=int, default=60)
        parser.add_argument("--password", default="LoadTest!2026")
        parser.add_argument("--seed", type=int, default=13)

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("seed_loadtest refuses to run with DEBUG off.")
        rng = random.Random(options["seed"])  # noqa: S311 - test data
        password = make_password(options["password"])
        roles = {code: Role.objects.get(code=code) for code in ("hospital_admin", "provider", "nurse", "patient")}
        now = timezone.now()
        handed_over = now - timedelta(days=options["history_days"] + 1)
        patient_no = User.objects.filter(email__startswith="band-", email__endswith="@loadtest.test").count()
        staff_no = User.objects.filter(email__startswith="staff-", email__endswith="@loadtest.test").count()
        hospital_no = Organization.objects.filter(name__startswith="Load Hospital ").count()
        totals = {"hospitals": 0, "patients": 0, "staff": 0, "readings": 0, "alerts": 0}
        with bypass_rls():
            for _ in range(options["hospitals"]):
                hospital_no += 1
                with transaction.atomic():
                    org = Organization.objects.create(
                        name=f"Load Hospital {hospital_no}",
                        country_code="PK",
                        status=Organization.STATUS_APPROVED,
                    )
                    location = Location.objects.create(organization=org, name="Main")
                    staff_users = []
                    for index in range(options["staff"]):
                        staff_no += 1
                        role = "hospital_admin" if index == 0 else ("provider" if index % 2 else "nurse")
                        user = User(
                            email=f"staff-{staff_no:04d}@loadtest.test",
                            password=password,
                            first_name="Load",
                            last_name=f"Staff {staff_no}",
                            role=roles[role],
                            organization=org,
                            is_email_verified=True,
                        )
                        user.save()
                        Staff.objects.create(user=user, employee_id=f"LOAD-{staff_no:05d}")
                        user.locations.add(location)
                        staff_users.append(user)
                    if org.owner_id is None and staff_users:
                        org.owner = staff_users[0]
                        org.save(update_fields=["owner", "updated_at"])
                    providers: list[Staff | None] = [u.staff for u in staff_users if u.role_code == "provider"] or [
                        None
                    ]
                    nurses: list[Staff | None] = [u.staff for u in staff_users if u.role_code == "nurse"] or [None]
                    for _ in range(options["patients"]):
                        patient_no += 1
                        mother = User.objects.create(
                            email=f"band-{patient_no:04d}@loadtest.test",
                            password=password,
                            first_name="Load",
                            last_name=f"Mother {patient_no}",
                            role=roles["patient"],
                            organization=org,
                            is_email_verified=True,
                        )
                        patient = Patient.objects.create(
                            location=location,
                            organization=org,
                            user=mother,
                            first_name="Load",
                            last_name=f"Mother {patient_no}",
                            date_of_birth=now.date() - timedelta(days=365 * rng.randint(19, 38)),
                            mrn=f"LOAD-{patient_no:05d}",
                        )
                        pregnancy = Pregnancy.objects.create(
                            patient=patient,
                            lmp=now.date() - timedelta(weeks=rng.randint(8, 36)),
                            provider=rng.choice(providers),
                            nurse=rng.choice(nurses),
                        )
                        Device.objects.create(
                            organization=org,
                            serial_number=f"LOAD-BAND-{patient_no:05d}",
                            status=Device.STATUS_ASSIGNED,
                            assigned_pregnancy=pregnancy,
                            assigned_at=handed_over,
                            paired_at=handed_over,
                        )
                        if options["history_days"]:
                            totals["readings"] += self._history(pregnancy, options, now, rng)
                        if patient_no % 10 == 0:
                            Alert.objects.create(pregnancy=pregnancy, level=RiskAssessment.LEVEL_HIGH)
                            totals["alerts"] += 1
                        totals["patients"] += 1
                    totals["staff"] += len(staff_users)
                    totals["hospitals"] += 1
                self.stdout.write(f"Load Hospital {hospital_no}: done")
        self.stdout.write(", ".join(f"{k}: {v}" for k, v in totals.items()))

    def _history(self, pregnancy, options, now, rng) -> int:
        step = timedelta(minutes=options["history_step_minutes"])
        count = int(timedelta(days=options["history_days"]) / step)
        readings = [
            VitalReading(
                pregnancy=pregnancy,
                source=VitalReading.SOURCE_MANUAL,
                recorded_at=now - step * (i + 1),
                systolic_bp=Decimal(rng.randint(100, 150)),
                diastolic_bp=Decimal(rng.randint(60, 95)),
                heart_rate=Decimal(rng.randint(65, 110)),
                body_temp_f=Decimal("98.4"),
            )
            for i in range(count)
        ]
        VitalReading.objects.bulk_create(readings, batch_size=2000)
        previous = None
        assessments = []
        for reading in reversed(readings):
            level = rng.choice(LEVELS)
            assessments.append(
                RiskAssessment(
                    pregnancy=pregnancy,
                    reading=reading,
                    risk_level=level,
                    final_risk_level=level,
                    model_level=level,
                    final_source="model",
                    level_changed=level != previous,
                    previous_risk_level=previous or "",
                )
            )
            previous = level
        RiskAssessment.objects.bulk_create(assessments, batch_size=2000)
        return count
