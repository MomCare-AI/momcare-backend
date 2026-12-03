"""Helpers for the Phase 18 delivery tests (the ``clinic`` fixture comes from
``modules/pregnancy/conftest.py``: two hospitals, a provider and a nurse, her
app account, a neighbour and a woman at the other hospital)."""

from __future__ import annotations

from datetime import timedelta

from django.utils import timezone

from momcare_platform.core.patients.models import Pregnancy


def at_weeks(pregnancy, weeks: int, days: int = 0) -> None:
    today = timezone.localdate()
    Pregnancy.objects.filter(pk=pregnancy.pk).update(edd=today + timedelta(days=280 - weeks * 7 - days), lmp=None)
    pregnancy.refresh_from_db()


def birth_url(pregnancy) -> str:
    return f"/api/pregnancies/{pregnancy.pk}/birth-record/"


def birth_body(*, hours_ago: float = 30, **extra) -> dict:
    body = {
        "delivered_at": (timezone.now() - timedelta(hours=hours_ago)).isoformat(),
        "place": "this_facility",
        "mode": "spontaneous_vaginal",
        "attended_by": "midwife",
        "estimated_blood_loss_ml": 300,
        "newborns": [
            {
                "order": 1,
                "outcome": "live_birth",
                "sex": "female",
                "birth_weight_g": 3100,
                "apgar_1": 8,
                "apgar_5": 9,
                "resuscitated": "no",
                "breastfed_within_1h": "yes",
                "birth_doses": {"bcg": "given", "opv0": "given", "hepb_birth": "given", "vitamin_k": "given"},
            }
        ],
    }
    body.update(extra)
    return body


def put(client, url, headers, body):
    return client.put(url, data=body, content_type="application/json", **headers)


def post(client, url, headers, body):
    return client.post(url, data=body, content_type="application/json", **headers)


def record_birth(client, clinic, *, hours_ago: float = 30, weeks: int = 39, **extra):
    at_weeks(clinic.pregnancy, weeks)
    response = put(client, birth_url(clinic.pregnancy), clinic.provider_auth, birth_body(hours_ago=hours_ago, **extra))
    assert response.status_code == 201, response.content
    clinic.pregnancy.refresh_from_db()
    return response.json()
