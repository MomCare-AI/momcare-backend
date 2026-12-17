"""Review batch 61: an announcement's hospital list narrows only hospitals and
its NGO list only NGOs.

Failed before the fix: "every hospital and the Desk Foundation" (hospital and
ngo portals, ngo_ids=[that NGO]) reached no hospital, because a hospital
caller needed both lists empty; the mirror case hid it from every NGO.
"""

from __future__ import annotations

import pytest

from momcare_platform.core.common import email_templates
from momcare_platform.core.support.tests.test_phase20_support import announce, desk, titles  # noqa: F401

pytestmark = pytest.mark.django_db


def test_naming_ngos_does_not_hide_it_from_every_hospital(client, desk):  # noqa: F811
    announce(
        client,
        desk,
        title="Hospitals and one NGO",
        audience_portals=["hospital", "ngo"],
        ngo_ids=[str(desk.hope.ngo.pk)],
    )
    assert titles(client, desk.nurse_auth) == {"Hospitals and one NGO"}
    assert titles(client, desk.other_auth) == {"Hospitals and one NGO"}
    assert titles(client, desk.coordinator_auth) == {"Hospitals and one NGO"}


def test_naming_hospitals_does_not_hide_it_from_every_ngo(client, desk):  # noqa: F811
    announce(
        client,
        desk,
        title="One hospital and NGOs",
        audience_portals=["hospital", "ngo"],
        organization_ids=[str(desk.a.org.pk)],
    )
    assert titles(client, desk.nurse_auth) == {"One hospital and NGOs"}
    assert titles(client, desk.other_auth) == set()
    assert titles(client, desk.coordinator_auth) == {"One hospital and NGOs"}


def test_a_multi_line_placeholder_is_refused_in_a_subject():
    template = email_templates.TEMPLATES["hospital_rejected"]
    errors = email_templates.check(template, "Rejected: {note}", template.body)
    assert errors, errors
