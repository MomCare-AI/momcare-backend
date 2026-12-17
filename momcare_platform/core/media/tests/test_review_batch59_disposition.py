"""Review batch 59: a file name outside Latin-1 keeps a valid Content-Disposition
(an ASCII fallback plus RFC 6266 ``filename*``); before, Django MIME-encoded the
whole header and ``inline`` and the name were lost."""

from datetime import timedelta
from urllib.parse import urlparse

import pytest
from django.test import RequestFactory
from django.utils import timezone

from momcare_platform.core.media import links
from momcare_platform.core.media.models import MediaAsset
from momcare_platform.core.media.services import store_generated

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("category", "disposition"),
    [(MediaAsset.CATEGORY_DATA_EXPORT, "attachment"), (MediaAsset.CATEGORY_OTHER, "inline")],
)
def test_an_urdu_file_name_keeps_a_valid_header(client, make_hospital, category, disposition):
    hospital = make_hospital("Disposition Hospital")
    asset = store_generated(
        b"{}",
        filename="رپورٹ.json",
        mime_type="application/json",
        extension="json",
        organization=None,
        created_by=hospital.admin,
        category=category,
        purpose=MediaAsset.PURPOSE_DATA_EXPORT,
        expires_at=timezone.now() + timedelta(hours=1),
    )
    MediaAsset.objects.filter(pk=asset.pk).update(original_filename="رپورٹ.json")
    asset.refresh_from_db()
    request = RequestFactory().get("/")
    request.user = hospital.admin
    link = links.mint_link(asset, request=request, audited=False)
    url = urlparse(link["url"])
    response = client.get(f"{url.path}?{url.query}")
    assert response.status_code == 200
    header = response["Content-Disposition"]
    assert header.startswith(f"{disposition};") and "=?utf-8?" not in header
    assert "filename*=utf-8''" in header
