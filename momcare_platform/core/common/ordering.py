"""Shared orderings.

``NEWEST_FIRST`` is "her latest reading": the newest in clinical time (``recorded_at``), and among
readings stamped the same moment the one saved last. Ties are real: a verified lab report is stamped
09:00 on its collection date, so two reports collected the same day share ``recorded_at`` exactly.
Without ``-created_at`` Postgres returned either one (lists broke the tie on the random UUID), and on
10 Dec 2026 her summary and the portal's snapshot called the older report's values "latest".
"""

NEWEST_FIRST = ("-recorded_at", "-created_at")
