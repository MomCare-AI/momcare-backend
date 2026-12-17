"""Review batch 41: the OCR job's last save never brings back text from a file
removed while it was reading, and writes only the job's own fields."""

import pytest

from momcare_platform.core.media import services
from momcare_platform.core.media.models import DocumentExtraction, MediaAsset
from momcare_platform.core.media.ocr import engine as engine_module
from momcare_platform.core.media.ocr.engine import lines_from_text
from momcare_platform.core.media.tests.helpers import png_bytes, upload

pytestmark = pytest.mark.django_db

EXTRACT = "/api/document-extractions/"


def test_a_file_removed_mid_reading_leaves_no_text(client, world, monkeypatch):
    def read_then_removed(self, pages, *, hint):
        # While the engine reads, the Save without storage consent removes it.
        asset = MediaAsset.objects.get()
        services.soft_delete(asset, remove_now=True)
        return lines_from_text("Name: Ayesha Khan\nNational ID: 35202-1234567-1")

    monkeypatch.setattr(engine_module.FakeOCREngine, "read", read_then_removed)
    response = client.post(
        EXTRACT, data={"file": upload(png_bytes()), "purpose": "id_document"}, **world.provider_auth
    )
    assert response.status_code == 202, response.content

    extraction = DocumentExtraction.objects.get()
    assert extraction.lines == [] and extraction.fields == {}
