"""run_section_request is documented as "never raises": a model answer of an
odd shape (official_pages: 7) made finalize_section raise TypeError, which
escaped and 500'd the allergies PATCH (12 Dec 2026)."""

from types import SimpleNamespace
from unittest.mock import patch

from momcare_platform.modules.pregnancy.care_plans import services


def test_an_unreadable_answer_falls_back_to_the_safe_baseline():
    request = services.SectionRequest(section="nutrition", prompt="p", model="m", risk="Low", excluded=[])
    answer = SimpleNamespace(text="{}", citations=[])
    with (
        patch.object(services.openrouter_client, "generate_researched", return_value=answer),
        patch.object(services, "finalize_section", side_effect=TypeError("'int' object is not iterable")),
    ):
        content, removed, _model, is_fallback = services.run_section_request(request)

    assert is_fallback is True and removed == []
    assert content == services.safe_fallback("nutrition", "Low", [])
