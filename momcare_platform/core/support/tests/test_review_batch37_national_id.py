"""Review batch 37: the support desk refuses a national ID whatever dash joins it.

Failed before the fix: only "-", a space or "." were matched between the
5-7-1 groups, so the en/em dash a phone or Word inserts, a slash or an
underscore let a national ID into a ticket (the only check for NGO requesters).
"""

from __future__ import annotations

import pytest

from momcare_platform.core.support import phi


@pytest.mark.parametrize(
    "text",
    [
        "member 35202–1234567–1 can't be found",  # en dash
        "member 35202—1234567—1 can't be found",  # em dash
        "member 35202−1234567−1 can't be found",  # minus sign
        "member 35202/1234567/1 can't be found",
        "member 35202_1234567_1 can't be found",
        "member 35202-1234567-1 can't be found",  # as before
        "member 3520212345671 can't be found",  # as before
    ],
)
def test_a_national_id_is_refused_whatever_joins_its_groups(text):
    with pytest.raises(phi.PatientDetailsFound) as found:
        phi.screen([text])
    assert "national_id_number" in found.value.kinds


def test_an_ordinary_ticket_still_passes():
    phi.screen(["The reports page shows 2026-12-15 twice since version 3.2.1"])
