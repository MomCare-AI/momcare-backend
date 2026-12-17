"""Review batch 62: ISO 81060-2 criterion 1 is judged on the unrounded figures.

Failed before the fix: the mean difference rounded to 2 decimals first, so a
true 5.004 mmHg read 5.00 and the criterion counted as met.
"""

from __future__ import annotations

from momcare_platform.modules.pregnancy.vitals.agreement import agreement
from momcare_platform.modules.pregnancy.vitals.calibration import iso_81060_2_criterion_1


def test_a_bias_just_over_the_limit_is_not_rounded_into_a_pass():
    differences = [5.004 + (1 if i % 2 else -1) for i in range(300)]  # mean 5.004, SD ~1
    stats = agreement(differences)
    assert stats["bias"] == 5.0  # the rounded figure shown
    verdict = iso_81060_2_criterion_1(stats, pairs=300, subjects=100, differences=differences)
    assert verdict["met"] is False


def test_a_bias_inside_the_limit_still_passes():
    differences = [4.9 + (1 if i % 2 else -1) for i in range(300)]
    verdict = iso_81060_2_criterion_1(agreement(differences), pairs=300, subjects=100, differences=differences)
    assert verdict["met"] is True
