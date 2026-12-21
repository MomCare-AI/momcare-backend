"""Review batch 55: an expired export is "expired" and its file is not served,
even before cleanup_media (hourly) removes the bytes."""

from datetime import timedelta

import pytest
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.media.models import MediaAsset
from momcare_platform.modules.pregnancy.reports.models import ReportExport
from momcare_platform.modules.pregnancy.reports.tests.conftest import get, post

pytestmark = pytest.mark.django_db
URL = "/api/reports/exports/"


def test_an_expired_export_is_neither_linked_nor_served(client, hospital):
    body = post(client, URL, hospital.admin_auth, {"report": "patient_list", "format": "csv"}).json()
    assert body["status"] == "ready" and body["download"]
    link = body["download"]["url"].replace("http://testserver", "")
    with bypass_rls():
        asset_id = ReportExport.objects.get(pk=body["id"]).asset_id
        assert asset_id is not None
        MediaAsset.objects.filter(pk=asset_id).update(expires_at=timezone.now() - timedelta(minutes=1))
    later = get(client, f"{URL}{body['id']}/", hospital.admin_auth).json()
    assert later["download"] is None
    # A link minted before the expiry stops working at the expiry too.
    assert client.get(link).status_code == 404
