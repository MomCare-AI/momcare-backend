"""Review batch 39: an issued invoice keeps the name it was issued to.

Failed before the fix: issuing froze usage, lines and prices but not who was
billed, so after the hospital renamed itself the invoice (and its rebuilt PDF)
showed the new name on an invoice issued under the old one.
"""

from __future__ import annotations

import pypdfium2 as pdfium
import pytest

from momcare_platform.core.billing import services
from momcare_platform.core.billing.models import Invoice
from momcare_platform.core.billing.tests.conftest import post
from momcare_platform.core.billing.tests.test_phase23_billing import CONSOLE, _last_month_invoice, subscribe

pytestmark = pytest.mark.django_db


def _pdf_text(data: bytes) -> str:
    document = pdfium.PdfDocument(data)
    try:
        return "\n".join(document[i].get_textpage().get_text_range() for i in range(len(document)))
    finally:
        document.close()


def test_an_issued_invoice_keeps_the_name_it_was_issued_to(client, root, plan, make_hospital):
    hospital = make_hospital("City Hospital")
    subscribe(client, root, hospital.org)
    draft = _last_month_invoice(client, root, hospital.org)
    assert post(client, f"{CONSOLE}/invoices/{draft['id']}/issue/", root).status_code == 200

    hospital.org.name = "City Hospital Lahore"
    hospital.org.save()

    body = client.get(f"{CONSOLE}/invoices/{draft['id']}/", **root).json()
    assert body["organization_name"] == "City Hospital"
    text = _pdf_text(services.render_invoice_pdf(Invoice.objects.get(pk=draft["id"])))
    assert "Billed to: City Hospital" in text and "City Hospital Lahore" not in text


def test_a_draft_shows_the_hospitals_name_today(client, root, plan, make_hospital):
    hospital = make_hospital("Draft Hospital")
    subscribe(client, root, hospital.org)
    draft = _last_month_invoice(client, root, hospital.org)
    hospital.org.name = "Draft Hospital Renamed"
    hospital.org.save()
    assert client.get(f"{CONSOLE}/invoices/{draft['id']}/", **root).json()["organization_name"] == (
        "Draft Hospital Renamed"
    )
