"""First load-test baseline for the API (Phase 2).

Simulates hospital staff working the portal: recording readings (the hot write
path that used to wait on AI), and reading the patient list, the alert list and
a pregnancy's readings.

Not a project dependency -- run it with uvx against a server you own (never
production; it writes readings):

    MOMCARE_EMAIL=loadtest-admin@example.test MOMCARE_PASSWORD=... \\
    MOMCARE_PREGNANCY_ID=<uuid> \\
    uvx locust -f loadtests/locustfile.py --host http://127.0.0.1:8000 \\
        --headless -u 10 -r 5 -t 60s

The account must be hospital staff at the hospital that owns the pregnancy.
Results and the setup used for the recorded baseline are in
docs/design/2026-12-01-phase-2-background-jobs-design.md ("Load-test baseline").
"""

import os
from datetime import UTC, datetime, timedelta
from random import randint

from locust import HttpUser, between, task

EMAIL = os.environ.get("MOMCARE_EMAIL", "")
PASSWORD = os.environ.get("MOMCARE_PASSWORD", "")
PREGNANCY_ID = os.environ.get("MOMCARE_PREGNANCY_ID", "")


class HospitalStaff(HttpUser):
    wait_time = between(0.5, 2)

    def on_start(self):
        response = self.client.post("/api/auth/login/", json={"email": EMAIL, "password": PASSWORD}, name="login")
        response.raise_for_status()
        self.client.headers["Authorization"] = f"Bearer {response.json()['access']}"

    @task(3)
    def record_reading(self):
        # Plausible, varied vitals; recorded a few minutes in the past so the
        # "not in the future" rule never trips on clock skew.
        recorded_at = datetime.now(UTC) - timedelta(minutes=randint(1, 30))  # noqa: S311
        self.client.post(
            f"/api/pregnancies/{PREGNANCY_ID}/readings/",
            json={
                "source": "manual",
                "recorded_at": recorded_at.isoformat(),
                "systolic_bp": str(randint(105, 160)),  # noqa: S311
                "diastolic_bp": str(randint(65, 100)),  # noqa: S311
                "heart_rate": str(randint(70, 110)),  # noqa: S311
                "body_temp_f": "98.6",
                "blood_glucose": str(randint(80, 140)),  # noqa: S311
                "hemoglobin": "11.5",
            },
            name="POST readings",
        )

    @task(2)
    def patient_list(self):
        self.client.get("/api/patients/", name="GET patients")

    @task(1)
    def alert_list(self):
        self.client.get("/api/alerts/", name="GET alerts")

    @task(1)
    def readings_list(self):
        self.client.get(f"/api/pregnancies/{PREGNANCY_ID}/readings/", name="GET readings")
