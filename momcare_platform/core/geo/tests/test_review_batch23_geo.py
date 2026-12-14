"""Review batch 23: the GeoNames loader links districts already there.

Failed before the fix: a GeoNames district matching a seeded one (Lahore under
Punjab) was added as a second row, so the picker showed it twice.
"""

from __future__ import annotations

import pytest

from momcare_platform.core.geo.loaders import load_geonames
from momcare_platform.core.geo.models import AdminArea, Country

pytestmark = pytest.mark.django_db


def test_a_seeded_district_is_linked_not_duplicated():
    load_geonames(
        Country,
        AdminArea,
        admin1_text="PK.04\tPunjab\tPunjab\t1\n",
        admin2_text="PK.04.9\tLahore District\tLahore District\t9\nPK.04.10\tKasur\tKasur\t10\n",
    )
    lahore = AdminArea.objects.filter(parent__code="PK-PB", level=2, name__iexact="Lahore")
    assert lahore.count() == 1 and lahore.get().geonames_code == "PK.04.9"
    assert not AdminArea.objects.filter(name="Lahore District").exists()
    # A district nobody had is still added.
    assert AdminArea.objects.filter(geonames_code="PK.04.10", parent__code="PK-PB").exists()
