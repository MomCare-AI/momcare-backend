"""Schema changes that are safe on a live, busy table (Phase 13).

Used by migrations, so keep these functions stable: an old migration calls
them exactly as they were when it was written.

- ``touch_in_batches``: re-writes rows in short transactions of
  ``batch_size`` rows, walking the primary key, so no single statement holds
  row locks on the whole table or builds one huge WAL burst. A ``BEFORE
  UPDATE`` trigger does the real work (it derives the column); the UPDATE only
  makes it fire.
- ``not_null_steps``: ``SET NOT NULL`` normally scans the whole table under
  an ACCESS EXCLUSIVE lock. Postgres 12+ skips that scan when a *validated*
  ``CHECK (col IS NOT NULL)`` already proves it, and ``VALIDATE CONSTRAINT``
  only takes SHARE UPDATE EXCLUSIVE (reads and writes continue). So: add the
  check NOT VALID (instant), validate it (scan without blocking writes), set
  NOT NULL (instant), drop the check.
"""

from __future__ import annotations

from django.db import transaction

ZERO_UUID = "00000000-0000-0000-0000-000000000000"


def touch_in_batches(connection, table: str, column: str, *, batch_size: int = 5000) -> int:
    """Fire ``table``'s BEFORE UPDATE trigger on every row whose ``column`` is NULL.

    Runs each batch in its own transaction with the RLS bypass on (a migration
    is a cross-tenant maintenance job, like ``escalate_alerts``). Returns the
    number of rows touched. A row the trigger still leaves NULL is skipped
    (the walk is by primary key, never "the next NULL rows"), so it cannot loop;
    the NOT NULL step then reports it.
    """
    last = ZERO_UUID
    touched = 0
    while True:
        with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
            cursor.execute("SET LOCAL app.rls_bypass = 'on'")
            cursor.execute(
                f"SELECT id FROM {table} WHERE id > %s AND {column} IS NULL ORDER BY id LIMIT %s",  # noqa: S608
                [last, batch_size],
            )
            ids = [row[0] for row in cursor.fetchall()]
            if not ids:
                return touched
            cursor.execute(f"UPDATE {table} SET {column} = {column} WHERE id = ANY(%s)", [ids])  # noqa: S608
            touched += cursor.rowcount
            last = ids[-1]


def not_null_steps(table: str, column: str) -> list[str]:
    check = f"{table}_{column}_not_null"[:63]
    return [
        f"ALTER TABLE {table} ADD CONSTRAINT {check} CHECK ({column} IS NOT NULL) NOT VALID;",
        f"ALTER TABLE {table} VALIDATE CONSTRAINT {check};",
    ]


def drop_not_null_check(table: str, column: str) -> str:
    check = f"{table}_{column}_not_null"[:63]
    return f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {check};"
