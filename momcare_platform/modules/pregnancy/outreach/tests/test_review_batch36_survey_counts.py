"""Review batch 36: a hidden survey count can no longer be worked out from the others.

Failed before the fix: 6 answers shown as yes 5, no "<5" (and answered 6) meant
no = 1, often one identifiable woman.
"""

from __future__ import annotations

from momcare_platform.modules.pregnancy.outreach.surveys import protected_counts


def _solvable(counts: dict, shown: dict) -> bool:
    """Whether some hidden cell has only one value consistent with what is shown."""
    hidden = [k for k, v in shown.items() if not isinstance(v, int)]
    total = sum(counts.values())
    known = sum(v for v in shown.values() if isinstance(v, int))
    return len(hidden) == 1 and total - known == counts[hidden[0]]


def test_one_hidden_cell_never_stands_beside_an_exact_total():
    assert protected_counts({"yes": 5, "no": 1}) == {"yes": "withheld", "no": "<5"}
    assert protected_counts({"yes": 2, "no": 4}) == {"yes": "<5", "no": "<5"}
    assert protected_counts({"a": 10, "b": 6, "c": 1, "d": 0}) == {"a": 10, "b": "withheld", "c": "<5", "d": 0}
    # Two small cells holding fewer than 5 people take the next one too.
    assert protected_counts({"a": 9, "b": 7, "c": 1, "d": 1}) == {"a": 9, "b": "withheld", "c": "<5", "d": "<5"}
    assert protected_counts({"a": 9, "b": 0}) == {"a": 9, "b": 0}


def test_no_small_cell_can_be_read_back_on_any_small_table():
    for a in range(0, 9):
        for b in range(0, 9):
            for c in range(0, 9):
                counts = {"a": a, "b": b, "c": c}
                if a + b + c < 5:
                    continue  # the total itself is shown as "<5": nothing to subtract from
                assert not _solvable(counts, protected_counts(counts)), counts
