"""Review batch 56: closing her account also removes her data-export file."""

from __future__ import annotations

import pytest

from momcare_platform.core.media.models import MediaAsset
from momcare_platform.modules.pregnancy.privacy.models import AccountClosureRequest, PatientDataExport
from momcare_platform.modules.pregnancy.privacy.tests.test_data_rights import (  # noqa: F401
    CLOSURE,
    CLOSURES,
    EXPORT,
    people,
    post,
)


@pytest.mark.django_db
def test_closing_her_account_removes_her_data_export_file(client, people):  # noqa: F811
    assert post(client, EXPORT, people.mother_auth).json()["status"] == "ready"
    asset = MediaAsset.objects.get(category=MediaAsset.CATEGORY_DATA_EXPORT, uploaded_by=people.mother.user)
    assert post(client, CLOSURE, people.mother_auth, {"confirm": True}).status_code in (200, 201)
    closure = AccountClosureRequest.objects.get(user=people.mother.user)
    response = post(client, f"{CLOSURES}{closure.pk}/complete/", people.admin_auth)
    assert response.status_code == 200, response.content
    asset.refresh_from_db()
    assert asset.is_deleted and asset.blob_removed_at is not None
    assert response.json()["summary"]["own_files_removed"] >= 1


@pytest.mark.django_db
def test_an_export_still_queued_at_closure_is_never_built(client, people):  # noqa: F811
    from momcare_platform.modules.pregnancy.privacy.tasks import build_data_export_task  # noqa: PLC0415

    export = PatientDataExport.objects.create(user=people.mother.user, organization=people.a.org)
    assert post(client, CLOSURE, people.mother_auth, {"confirm": True}).status_code in (200, 201)
    closure = AccountClosureRequest.objects.get(user=people.mother.user)
    assert post(client, f"{CLOSURES}{closure.pk}/complete/", people.admin_auth).status_code == 200
    export.refresh_from_db()
    assert export.status == PatientDataExport.STATUS_FAILED
    # A worker that picks it up anyway (redelivered, or queued before the update) builds nothing.
    PatientDataExport.objects.filter(pk=export.pk).update(status=PatientDataExport.STATUS_QUEUED)
    build_data_export_task(str(export.pk))
    export.refresh_from_db()
    assert export.status == PatientDataExport.STATUS_FAILED and export.asset_id is None
    assert not MediaAsset.objects.filter(category=MediaAsset.CATEGORY_DATA_EXPORT, is_deleted=False).exists()
