"""Reading POST latency probe (Phase 2). Not part of the suite (the file name
does not match test_*.py); run it explicitly, with a local Redis for the second
case:

    uv run pytest momcare_platform/core/common/tests/latency_probe.py -s -p no:cacheprovider

Posts 55 readings through the Django test client (the first 5 are warm-up) and
prints median / p95 / max. "Inline" is the no-broker path with the AI provider
mocked to answer instantly, so it understates real inline cost (a care plan is
10-20 s of live AI). "Queued" sends every job to a real Redis (db 13) through
the same routing as production and reports what landed on each queue.
"""

import json
import statistics
import time
from datetime import timedelta

import pytest
from django.utils import timezone

from momcare_platform.core.patients.services import onboard_patient

pytestmark = pytest.mark.django_db
VITALS = {
    "systolic_bp": "150",
    "diastolic_bp": "95",
    "heart_rate": "96",
    "body_temp_f": "99.1",
    "blood_glucose": "130",
    "hemoglobin": "10.5",
}


def run(client, auth, make_hospital, name, capture):
    h = make_hospital(name)
    p = onboard_patient(
        organization=h.org,
        patient_data={"first_name": "Lat", "last_name": "Bibi"},
        pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=24)},
    )
    hd = auth(h.admin.email)
    url = f"/api/pregnancies/{p.current_pregnancy.id}/readings/"
    times = []
    for i in range(55):
        body = {"source": "manual", "recorded_at": (timezone.now() - timedelta(minutes=60 - i)).isoformat(), **VITALS}
        t = time.perf_counter()
        with capture(execute=True):
            r = client.post(url, data=json.dumps(body), content_type="application/json", **hd)
        times.append((time.perf_counter() - t) * 1000)
        assert r.status_code == 201, r.content
    times = sorted(times[5:])
    p95 = times[int(len(times) * 0.95) - 1]
    print(
        f"LATENCY {name}: n={len(times)} median={statistics.median(times):.1f}ms p95={p95:.1f}ms max={max(times):.1f}ms"
    )


def test_inline(client, auth, make_hospital, settings, django_capture_on_commit_callbacks):
    settings.BACKGROUND_JOBS_ENABLED = False
    run(client, auth, make_hospital, "Inline Latency", django_capture_on_commit_callbacks)


def test_queued_real_redis(client, auth, make_hospital, settings, django_capture_on_commit_callbacks):
    from unittest.mock import patch

    import redis
    from celery import Celery
    from celery.app.task import Task

    rapp = Celery("lat", broker="redis://localhost:6379/13")
    rapp.conf.task_routes = settings.CELERY_TASK_ROUTES
    rapp.conf.task_default_queue = "default"

    def send(self, args=None, kwargs=None, **options):
        rapp.send_task(self.name, args=args, kwargs=kwargs, **options)

    settings.BACKGROUND_JOBS_ENABLED = True
    with patch.object(Task, "apply_async", send):
        run(client, auth, make_hospital, "Queued Latency", django_capture_on_commit_callbacks)
    print("QUEUED_IN_REDIS", {q: redis.Redis(db=13).llen(q) for q in ("ai", "default", "email")})
