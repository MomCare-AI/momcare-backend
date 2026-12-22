"""A document that is not a lab report ends quickly, and no reading stays
"processing" for ever (owner's report, 22 Dec 2026)."""

from datetime import timedelta

import pytest
from django.utils import timezone
from PIL import Image

from momcare_platform.core.media import services
from momcare_platform.core.media.models import DocumentExtraction
from momcare_platform.core.media.ocr import engine as engine_module
from momcare_platform.core.media.ocr.parsers import looks_like_lab_report
from momcare_platform.core.media.tests.helpers import png_bytes, upload

EXTRACT = "/api/document-extractions/"


@pytest.mark.parametrize(
    "lines",
    [
        ["City Diagnostic Laboratory", "Patient: Ayesha"],
        ["Haemoglobin 11.8 g/dL 11.0 - 15.0"],
        ["Test", "Result", "Reference range"],
        ["Fasting glucose", "104"],
    ],
)
def test_a_lab_report_is_recognised(lines):
    assert looks_like_lab_report(lines)


@pytest.mark.parametrize(
    "lines",
    [
        ["Electricity bill", "Amount due Rs 4,250", "Due date 30 Dec"],
        ["Dear Sir", "I am writing to apply for leave"],
        ["Hello"],
    ],
)
def test_other_documents_are_not(lines):
    assert not looks_like_lab_report(lines)


class _Reader:
    """Stands in for EasyOCR: every page reads as the same words."""

    def __init__(self, words):
        self.words = words
        self.pages_read = 0

    def readtext(self, _array):
        self.pages_read += 1
        return [([[0, 0], [10, 0], [10, 10], [0, 10]], word, 0.95) for word in self.words]


def _read(monkeypatch, words, *, hint, pages=3):
    reader = _Reader(words)
    monkeypatch.setattr(engine_module.EasyOCREngine, "_get_reader", classmethod(lambda cls: reader))
    images = [Image.new("RGB", (40, 40), "white") for _ in range(pages)]
    lines = engine_module.EasyOCREngine().read(images, hint=hint)
    return reader.pages_read, lines


def test_a_document_that_is_not_a_lab_report_stops_after_its_first_page(monkeypatch):
    pages_read, lines = _read(monkeypatch, ["Electricity bill", "Amount due"], hint="lab_report")
    assert pages_read == 1
    assert [line.page for line in lines] == [1, 1]


def test_a_lab_report_is_read_to_the_end(monkeypatch):
    pages_read, _ = _read(monkeypatch, ["Haemoglobin 11.8 g/dL"], hint="lab_report")
    assert pages_read == 3


def test_other_purposes_are_always_read_in_full(monkeypatch):
    pages_read, _ = _read(monkeypatch, ["Electricity bill"], hint="id_document")
    assert pages_read == 3


@pytest.mark.django_db
def test_a_reading_that_ran_out_of_time_ends_as_failed(client, world):
    for _ in range(2):
        response = client.post(
            EXTRACT, data={"file": upload(png_bytes()), "purpose": "id_document"}, **world.provider_auth
        )
        assert response.status_code == 202, response.content
    old, recent = DocumentExtraction.objects.order_by("created_at")
    now = timezone.now()
    DocumentExtraction.objects.filter(pk=old.pk).update(
        status=DocumentExtraction.STATUS_RUNNING, started_at=now - timedelta(minutes=20), finished_at=None
    )
    DocumentExtraction.objects.filter(pk=recent.pk).update(
        status=DocumentExtraction.STATUS_RUNNING, started_at=now - timedelta(minutes=1), finished_at=None
    )

    assert services.expire_stuck_extractions(now=now) == 1

    old.refresh_from_db()
    recent.refresh_from_db()
    assert old.status == DocumentExtraction.STATUS_FAILED and old.error_code == "ocr_timeout"
    assert old.finished_at is not None
    assert recent.status == DocumentExtraction.STATUS_RUNNING
