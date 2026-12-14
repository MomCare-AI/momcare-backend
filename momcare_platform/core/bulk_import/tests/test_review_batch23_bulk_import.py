"""Review batch 23: bulk onboarding's row numbers and header refusal.

Each test failed before its fix:
- a line break inside a quoted cell pushed every later row's number down
  (the report pointed the admin at the wrong person);
- a file saved without its header repeated its first row -- a woman's name,
  phone and national ID -- in the refusal.
"""

from __future__ import annotations

import pytest

from momcare_platform.core.bulk_import import services
from momcare_platform.core.bulk_import.services import ImportRefused

pytestmark = pytest.mark.django_db


def test_rows_are_numbered_as_the_spreadsheet_shows_them():
    text = 'email,first_name,last_name,role_code\r\na@x.test,"Line\r\nTwo",A,nurse\r\nb@x.test,B,B,nurse\r\n'
    rows = services.parse("staff", text)
    assert [line for line, _ in rows] == [2, 3]


def test_a_headerless_file_is_refused_without_repeating_its_cells():
    text = "Ayesha,Bibi,03001234567,3520212345671\r\nSana,Khan,03007654321,3520276543211\r\n"
    with pytest.raises(ImportRefused) as refused:
        services.parse("patients", text)
    message = str(refused.value)
    assert refused.value.code == "unknown_columns"
    for cell in ("ayesha", "Ayesha", "03001234567", "3520212345671"):
        assert cell not in message


def test_a_typo_in_a_real_header_is_still_named():
    with pytest.raises(ImportRefused) as refused:
        services.parse("staff", "email,frist_name\r\na@x.test,A\r\n")
    assert "frist_name" in str(refused.value)
