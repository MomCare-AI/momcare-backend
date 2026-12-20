"""Review batch 53: one key per tip and per week. An upper-case or dashless tip
id and a zero-padded week were stored as separate keys, so two overrides of
one tip were published at once."""

import pytest

from momcare_platform.core.content.tests.conftest import CONSOLE, root, root_user  # noqa: F401
from momcare_platform.modules.pregnancy.guidance.models import PregnancyTip

pytestmark = pytest.mark.django_db


def _draft(client, headers, kind, key):
    return client.post(
        f"{CONSOLE}/{kind}/{key}/versions/",
        data={"payload": {"title_en": "Override"}, "note": "x"},
        content_type="application/json",
        **headers,
    )


def test_a_tip_id_is_accepted_only_in_its_standard_spelling(client, root):  # noqa: F811 -- `root` is the imported fixture
    tip = PregnancyTip.objects.filter(is_active=True).order_by("week_from").first()
    assert tip is not None
    standard = str(tip.pk)
    assert _draft(client, root, "tip", standard).status_code == 201
    for variant in (standard.upper(), standard.replace("-", "")):
        response = _draft(client, root, "tip", variant)
        assert response.status_code == 400, (variant, response.content)


def test_a_week_is_accepted_only_without_a_leading_zero(client, root):  # noqa: F811 -- `root` is the imported fixture
    assert _draft(client, root, "weekly_content", "pregnancy-12").status_code == 201
    assert _draft(client, root, "weekly_content", "pregnancy-012").status_code == 400
