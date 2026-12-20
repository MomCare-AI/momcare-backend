"""Review batch 59: the AI summary refresh after an accepted transfer runs after
the commit, when no hospital is set any more. Without a broker it ran as if in
the request: under the production role every read saw nothing, an empty record
went to the AI and the write failed. It now loads her by id under the bypass
(the worker path)."""

from __future__ import annotations

import pytest

from momcare_platform.core.ai import services as ai_services
from momcare_platform.modules.pregnancy.transfers.tests.conftest import post

pytestmark = pytest.mark.django_db


def test_the_refresh_after_an_accept_reads_under_the_bypass(
    client, world, requested, monkeypatch, django_capture_on_commit_callbacks
):
    calls = []

    def fake_summary(patient, **kwargs):
        calls.append((str(patient.pk), kwargs))
        return True

    monkeypatch.setattr(ai_services, "generate_patient_summary", fake_summary)
    with django_capture_on_commit_callbacks(execute=True):
        response = post(
            client,
            f"/api/patient-transfers/{requested['id']}/accept/",
            world.receiver_auth,
            {"location": str(world.r_branch.id), "mrn": "RCV-0042"},
        )
    assert response.status_code == 200, response.content
    assert calls, "no summary refresh was scheduled"
    assert all(kwargs.get("use_rls_bypass") is True for _, kwargs in calls), calls
