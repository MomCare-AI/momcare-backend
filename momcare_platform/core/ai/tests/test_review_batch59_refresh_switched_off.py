"""Review batch 59: a hospital with the AI summary switched off is skipped by
the refresh sweep, not counted as a failure on every run (the warning hid real
outages)."""

from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command

from momcare_platform.core.organization.models import ModuleRegistry
from momcare_platform.core.patients.services import onboard_patient

pytestmark = pytest.mark.django_db


def test_a_switched_off_hospital_is_skipped_not_failed(make_hospital, settings):
    settings.MOMCARE_AI_SUMMARY_REFRESH_HOURS = 4
    hospital = make_hospital("Refresh Off Hospital")
    ModuleRegistry.objects.create(organization=hospital.org, module_key="ai_summary", is_active=False)
    with patch("momcare_platform.core.ai.openrouter_client.generate", return_value=None):
        onboard_patient(organization=hospital.org, patient_data={"first_name": "Rabia", "last_name": "Noor"})

    out, err = StringIO(), StringIO()
    with patch("momcare_platform.core.ai.openrouter_client.generate") as mock_generate:
        call_command("refresh_ai_summaries", stdout=out, stderr=err)
    assert not mock_generate.called
    text = out.getvalue() + err.getvalue()
    assert "0 failed" in text and "1 skipped" in text
    assert err.getvalue() == ""
