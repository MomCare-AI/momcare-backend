"""1,000 simulated bands uploading five-minute windows (Phase 5).

Each Locust user is one band on one patient's phone: it signs in, then
uploads one window at a time (the live path). Not a project dependency -- run
it with uvx against a server you own (never production; it writes readings):

    # one patient + paired band per simulated user, e.g. band-0001 ... band-1000
    MOMCARE_BAND_EMAIL_PATTERN='band-{n:04d}@loadtest.test' MOMCARE_PASSWORD=... \\
    uvx locust -f loadtests/band_locustfile.py --host http://127.0.0.1:8000 \\
        --headless -u 1000 -r 50 -t 5m

A real band sends one window every 300 s, so 1,000 bands are ~3.3 requests a
second. ``wait_time`` is shortened by ``MOMCARE_BAND_SPEEDUP`` (default 60x:
one window every 5 s per band, ~200 requests a second) to load the scorer
harder than production would. Windows go back in time from "now" (one fresh
window_start per request), so each band's custody of its band must start
earlier: create the accounts with ``manage.py simulate_band --setup-only
--windows 2016`` (one week of history) per patient.

Results and the in-process timing of the ingestion service are in
docs/design/2026-12-01-phase-5-device-ingestion-design.md ("Load check").
"""

import itertools
import os
import random
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from locust import HttpUser, constant, task

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from momcare_platform.modules.pregnancy.vitals import simulator  # noqa: E402

PATTERN = os.environ.get("MOMCARE_BAND_EMAIL_PATTERN", "band-{n:04d}@loadtest.test")
PASSWORD = os.environ.get("MOMCARE_PASSWORD", "")
SPEEDUP = float(os.environ.get("MOMCARE_BAND_SPEEDUP", "60"))
_numbers = itertools.count(1)


class Band(HttpUser):
    wait_time = constant(simulator.WINDOW_SECONDS / SPEEDUP)

    def on_start(self):
        self.number = next(_numbers)
        self.rng = random.Random(self.number)  # noqa: S311
        response = self.client.post(
            "/api/auth/login/",
            json={"email": PATTERN.format(n=self.number), "password": PASSWORD},
            headers={"X-Client-Type": "mobile"},
            name="login",
        )
        response.raise_for_status()
        self.client.headers["Authorization"] = f"Bearer {response.json()['access']}"
        # Walk backwards from the last whole five minutes: each request is a
        # window this band has not sent before.
        self.cursor = simulator.window_starts(1, end=datetime.now(UTC))[0]

    @task
    def upload_window(self):
        window = simulator.make_window(self.cursor, rng=self.rng, bp=(118, 76) if self.rng.random() < 0.15 else None)
        self.cursor -= timedelta(seconds=simulator.WINDOW_SECONDS)
        self.client.post("/api/my-device/windows/", json={"windows": [window]}, name="upload window")
