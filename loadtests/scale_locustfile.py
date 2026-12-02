"""Phase 13 load scenarios: bands, staff dashboards and an OCR burst.

Not a project dependency -- run with uvx against a server you own (never
production: it writes readings and documents). Seed the accounts first:

    uv run python manage.py seed_loadtest --hospitals 2 --patients 250 --staff 25 --history-days 7
    DJANGO_SETTINGS_MODULE=config.settings.loadtest uv run python manage.py createcachetable
    DJANGO_SETTINGS_MODULE=config.settings.loadtest WEB_CONCURRENCY=4 uv run gunicorn config.wsgi:application

    # one scenario at a time (the class name picks it):
    uvx --from locust==2.47.0 locust -f loadtests/scale_locustfile.py --host http://127.0.0.1:8000 \\
        --headless -u 500 -r 25 -t 3m Band
    ... -u 100 -r 10 -t 3m StaffDashboard
    ... -u 20 -r 20 -t 2m OcrBurst

Scenarios and the targets agreed in the design doc
(docs/design/2026-12-01-phase-13-scale-ops-design.md, "Load tests"):

- ``Band``: one user = one paired band (``band-0001@loadtest.test`` ...),
  uploading one five-minute window per request. A real band sends one every
  300 s; ``MOMCARE_BAND_SPEEDUP`` (default 60) shortens the wait, so N users
  stand for N x speedup real bands (500 users at 60x = the upload rate of
  30,000 bands; 10,000 bands = 33 windows/s).
- ``StaffDashboard``: one user = one open portal (``staff-0001@loadtest.test``
  ...), polling what the dashboard shows (KPIs, patient list, live alerts,
  unread notifications) every ``MOMCARE_DASHBOARD_POLL_SECONDS`` (default 30,
  the portal's interval).
- ``OcrBurst``: staff uploading an identity document for form pre-fill, then
  polling the extraction until it is done (server on the fake engine).
"""

import itertools
import os
import struct
import sys
import time
import zlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from random import Random

from locust import HttpUser, between, constant, task

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from momcare_platform.modules.pregnancy.vitals import simulator  # noqa: E402

PASSWORD = os.environ.get("MOMCARE_PASSWORD", "LoadTest!2026")
BAND_PATTERN = os.environ.get("MOMCARE_BAND_EMAIL_PATTERN", "band-{n:04d}@loadtest.test")
STAFF_PATTERN = os.environ.get("MOMCARE_STAFF_EMAIL_PATTERN", "staff-{n:04d}@loadtest.test")
BAND_SPEEDUP = float(os.environ.get("MOMCARE_BAND_SPEEDUP", "60"))
POLL_SECONDS = float(os.environ.get("MOMCARE_DASHBOARD_POLL_SECONDS", "30"))
# Every user waits until this many seconds after the test started before its
# first request, so the sign-in ramp (PBKDF2, by design ~0.2 s CPU each) is
# over before the measured traffic begins. 0 = start at once.
WARMUP_SECONDS = float(os.environ.get("MOMCARE_WARMUP_SECONDS", "0"))
_STARTED = time.monotonic()
_bands = itertools.count(1)
_staff = itertools.count(1)
_ocr_staff = itertools.count(int(os.environ.get("MOMCARE_OCR_FIRST_STAFF", "1")))


def _login(user, email: str, *, mobile: bool = False) -> None:
    headers = {"X-Client-Type": "mobile"} if mobile else {}
    response = user.client.post(
        "/api/auth/login/", json={"email": email, "password": PASSWORD}, headers=headers, name="login"
    )
    response.raise_for_status()
    user.client.headers["Authorization"] = f"Bearer {response.json()['access']}"


def _wait_for_warmup() -> None:
    remaining = WARMUP_SECONDS - (time.monotonic() - _STARTED)
    if remaining > 0:
        time.sleep(remaining)  # gevent-patched: yields to the other users


def _png(width: int = 64, height: int = 64) -> bytes:
    """A small valid PNG (grey), built without Pillow."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    raw = b"".join(b"\x00" + bytes([200]) * width for _ in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


class Band(HttpUser):
    wait_time = constant(simulator.WINDOW_SECONDS / BAND_SPEEDUP)

    def on_start(self):
        self.number = next(_bands)
        self.rng = Random(self.number)
        _login(self, BAND_PATTERN.format(n=self.number), mobile=True)
        # Walk back from the last whole five minutes: every request is a window
        # this band has not sent before (custody starts days earlier: seed).
        self.cursor = simulator.window_starts(1, end=datetime.now(UTC))[0]
        _wait_for_warmup()

    @task
    def upload_window(self):
        window = simulator.make_window(self.cursor, rng=self.rng, bp=(118, 76) if self.rng.random() < 0.15 else None)
        self.cursor -= timedelta(seconds=simulator.WINDOW_SECONDS)
        self.client.post("/api/my-device/windows/", json={"windows": [window]}, name="upload window")


class StaffDashboard(HttpUser):
    wait_time = between(POLL_SECONDS * 0.8, POLL_SECONDS * 1.2)

    def on_start(self):
        _login(self, STAFF_PATTERN.format(n=next(_staff)))
        _wait_for_warmup()

    @task
    def poll(self):
        # What one dashboard refresh asks for.
        self.client.get("/api/patients/dashboard-kpis/", name="dashboard kpis")
        self.client.get("/api/patients/?page=1", name="patient list")
        self.client.get("/api/alerts/?status=open", name="live alerts")
        self.client.get("/api/notifications/unread-count/", name="unread count")


class OcrBurst(HttpUser):
    wait_time = between(1, 3)

    def on_start(self):
        _login(self, STAFF_PATTERN.format(n=next(_ocr_staff)))
        self.image = _png()
        _wait_for_warmup()

    @task
    def prefill(self):
        response = self.client.post(
            "/api/document-extractions/",
            files={"file": ("cnic.png", self.image, "image/png")},
            data={"purpose": "id_document"},
            name="upload for OCR",
        )
        if response.status_code != 202:
            return
        extraction = response.json()["extraction"]["id"]
        started = time.monotonic()
        while extraction and time.monotonic() - started < 60:
            poll = self.client.get(f"/api/document-extractions/{extraction}/", name="poll extraction")
            if poll.status_code != 200 or poll.json().get("status") in ("ready", "failed"):
                break
            time.sleep(1)
