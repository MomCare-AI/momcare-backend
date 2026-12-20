"""Review batch 61: a printout or her data export past its expiry reads
"expired" at once, not only after cleanup_media removed the bytes.

Failed before the fix: between the expiry and the hourly cleanup both said
"ready" and minted (and audited) a download link that answered 404.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from momcare_platform.core.media.models import MediaAsset
from momcare_platform.modules.pregnancy.delivery.tests.conftest import post
from momcare_platform.modules.pregnancy.privacy.models import PatientDataExport
from momcare_platform.modules.pregnancy.privacy.tests.test_data_rights import EXPORT, people  # noqa: F401
from momcare_platform.modules.pregnancy.privacy.tests.test_data_rights import post as export_post
from momcare_platform.modules.pregnancy.reports.models import PatientPrintout
from momcare_platform.modules.pregnancy.reports.tests.test_phase18_printouts import printouts_url

pytestmark = pytest.mark.django_db


def _expire(asset_id):
    MediaAsset.objects.filter(pk=asset_id).update(expires_at=timezone.now() - timedelta(minutes=5))


def test_a_printout_past_its_expiry_is_expired_before_the_cleanup(client, clinic):
    body = post(client, printouts_url(clinic.pregnancy), clinic.provider_auth, {"kind": "antenatal_card"}).json()
    _expire(PatientPrintout.objects.get(pk=body["id"]).asset_id)
    again = client.get(f"/api/printouts/{body['id']}/", **clinic.provider_auth).json()
    assert again["status"] == "expired" and again["download"] is None


def test_her_export_past_its_expiry_is_expired_before_the_cleanup(client, people):  # noqa: F811
    export_post(client, EXPORT, people.mother_auth)
    _expire(PatientDataExport.objects.get().asset_id)
    again = client.get(EXPORT, **people.mother_auth).json()
    assert again["status"] == "expired" and again["download"] is None
