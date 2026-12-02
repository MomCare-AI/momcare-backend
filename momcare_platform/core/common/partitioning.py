"""Monthly partitioning: the plan, measured and generated from the catalogue (Phase 13).

Nothing here changes the database by itself. ``partition_plan`` (management
command) reports, per candidate table, its size, rows per month, and what
stands in the way of declarative partitioning; with ``--ddl`` it prints the
cut-over SQL. The design doc (``2026-12-01-phase-13-scale-ops-design.md``,
"Partitioning plan") records why no table is converted in Phase 13.

Postgres' rules that shape the plan:

- every PRIMARY KEY / UNIQUE constraint of a partitioned table must contain the
  partition key -> ``PRIMARY KEY (id, <time column>)``; a unique constraint
  without the time column cannot exist (it becomes per-partition);
- a FOREIGN KEY that *references* a partitioned table must reference a unique
  key of it, i.e. include the time column -> every inbound FK would need a new
  column (``reading_recorded_at`` beside ``reading_id``) and a rewrite of the
  referencing table. Tables with inbound FKs are therefore "blocked" here;
- RLS: queries through the parent use the parent's policies. A partition read
  *directly* uses its own -- so every partition gets RLS enabled and forced with
  **no** policy (direct access reads nothing), never a copy that could drift;
- the restricted role needs grants on the new parent (and default privileges
  cover the partitions only if the owner role created them).

The generated DDL is the "shadow and swap" cut-over: build ``<table>_p``
(partitioned, same columns, PK with the time column, the same indexes,
outbound FKs, triggers, RLS policy and grants), copy, rename. Fine for a small
table in one transaction (seconds for today's demo data); for a large one the
copy runs month by month before a short final lock, or the old table is
attached as one historical partition after adding a CHECK constraint on its
time range -- both described in the design doc.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from django.db import connection

# (table, time column). Readings and assessments are the volume (Phase 5:
# ~5.76 M rows/day per 10,000 patients); the rest grow with them or with use.
CANDIDATES: tuple[tuple[str, str], ...] = (
    ("monitoring_vitalreading", "recorded_at"),
    ("monitoring_riskassessment", "assessed_at"),
    ("alerts_alertevent", "created_at"),
    ("organization_auditlog", "timestamp"),
    ("platform_admin_platformauditlog", "created_at"),
    ("monitoring_deviceevent", "created_at"),
)


@dataclass
class TablePlan:
    table: str
    column: str
    total_bytes: int = 0
    row_estimate: int = 0
    rows_per_month: list[tuple[str, int]] = field(default_factory=list)
    inbound_fks: list[str] = field(default_factory=list)
    unique_without_key: list[str] = field(default_factory=list)
    triggers: list[str] = field(default_factory=list)
    has_policy: bool = False

    @property
    def blocked(self) -> bool:
        return bool(self.inbound_fks or self.unique_without_key)

    @property
    def verdict(self) -> str:
        if self.inbound_fks:
            return "blocked: referenced by " + ", ".join(self.inbound_fks)
        if self.unique_without_key:
            return "blocked: unique constraint without the time column: " + ", ".join(self.unique_without_key)
        return "can be partitioned (shadow-and-swap DDL with --ddl)"


def _month_start(day: date) -> date:
    return day.replace(day=1)


def _next_month(day: date) -> date:
    return date(day.year + (day.month // 12), day.month % 12 + 1, 1)


def inspect_table(table: str, column: str, *, exact_months: bool = True) -> TablePlan:
    plan = TablePlan(table=table, column=column)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_total_relation_size(%s::regclass), GREATEST(c.reltuples, 0)::bigint "
            "FROM pg_class c WHERE c.oid = %s::regclass",
            [table, table],
        )
        plan.total_bytes, plan.row_estimate = cursor.fetchone()
        cursor.execute(
            "SELECT conrelid::regclass::text || '.' || conname FROM pg_constraint "
            "WHERE contype = 'f' AND confrelid = %s::regclass AND conrelid <> confrelid ORDER BY 1",
            [table],
        )
        plan.inbound_fks = [row[0] for row in cursor.fetchall()]
        cursor.execute(
            "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conrelid = %s::regclass AND contype = 'u'",
            [table],
        )
        plan.unique_without_key = [name for name, definition in cursor.fetchall() if column not in definition]
        cursor.execute(
            "SELECT indexrelid::regclass::text, pg_get_indexdef(indexrelid) FROM pg_index "
            "WHERE indrelid = %s::regclass AND indisunique AND NOT indisprimary",
            [table],
        )
        plan.unique_without_key += [
            name
            for name, definition in cursor.fetchall()
            if column not in definition and name not in plan.unique_without_key
        ]
        cursor.execute(
            "SELECT tgname FROM pg_trigger WHERE tgrelid = %s::regclass AND NOT tgisinternal ORDER BY 1", [table]
        )
        plan.triggers = [row[0] for row in cursor.fetchall()]
        cursor.execute("SELECT count(*) FROM pg_policies WHERE tablename = %s", [table])
        plan.has_policy = cursor.fetchone()[0] > 0
        if exact_months:
            cursor.execute(
                f"SELECT to_char(date_trunc('month', {column}), 'YYYY-MM'), count(*) "  # noqa: S608 - known names
                f"FROM {table} GROUP BY 1 ORDER BY 1"
            )
            plan.rows_per_month = [(month, count) for month, count in cursor.fetchall()]
    return plan


def month_bounds(first: date, last: date) -> list[tuple[date, date]]:
    months = []
    current = _month_start(first)
    while current <= last:
        months.append((current, _next_month(current)))
        current = _next_month(current)
    return months


def generate_ddl(
    table: str, column: str, *, first_month: date, last_month: date, app_role: str = "momcare_app"
) -> list[str]:
    """The shadow-and-swap cut-over for one table, as SQL statements, built
    from the live catalogue (columns, indexes, outbound FKs, triggers, policy).
    Run inside one transaction. Refuses a blocked table."""
    plan = inspect_table(table, column, exact_months=False)
    if plan.blocked:
        raise ValueError(f"{table}: {plan.verdict}")
    shadow = f"{table}_p"
    statements = [
        f"CREATE TABLE {shadow} (LIKE {table} INCLUDING DEFAULTS INCLUDING CONSTRAINTS) PARTITION BY RANGE ({column});",
        f"ALTER TABLE {shadow} ADD PRIMARY KEY (id, {column});",
    ]
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT i.indexrelid::regclass::text, pg_get_indexdef(i.indexrelid) FROM pg_index i "
            "WHERE i.indrelid = %s::regclass AND NOT i.indisprimary ORDER BY 1",
            [table],
        )
        for name, definition in cursor.fetchall():
            # Same definition on the parent (cascades to every partition); a
            # new name, since index names are schema-wide.
            body = definition.split(" USING ", 1)[1]
            unique = "UNIQUE " if definition.startswith("CREATE UNIQUE") else ""
            statements.append(f"CREATE {unique}INDEX {name[:59]}_p ON {shadow} USING {body};")
        cursor.execute(
            "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conrelid = %s::regclass AND contype = 'f' ORDER BY 1",
            [table],
        )
        for name, definition in cursor.fetchall():
            statements.append(f"ALTER TABLE {shadow} ADD CONSTRAINT {name[:59]}_p {definition};")
        cursor.execute(
            "SELECT pg_get_triggerdef(oid) FROM pg_trigger WHERE tgrelid = %s::regclass AND NOT tgisinternal",
            [table],
        )
        for (definition,) in cursor.fetchall():
            statements.append(definition.replace(f" ON public.{table} ", f" ON {shadow} ", 1) + ";")
        cursor.execute(
            "SELECT policyname, cmd, qual, with_check FROM pg_policies WHERE tablename = %s ORDER BY policyname",
            [table],
        )
        policies = cursor.fetchall()
        cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [app_role])
        has_app_role = cursor.fetchone() is not None
    statements.append(f"CREATE TABLE {shadow}_default PARTITION OF {shadow} DEFAULT;")
    partitions = [f"{shadow}_default"]
    for start, end in month_bounds(first_month, last_month):
        name = f"{shadow}_{start:%Y_%m}"
        partitions.append(name)
        statements.append(f"CREATE TABLE {name} PARTITION OF {shadow} FOR VALUES FROM ('{start}') TO ('{end}');")
    statements += [
        f"ALTER TABLE {shadow} ENABLE ROW LEVEL SECURITY;",
        f"ALTER TABLE {shadow} FORCE ROW LEVEL SECURITY;",
    ]
    for name, cmd, qual, with_check in policies:
        # The policy text refers to the table by name in correlated subqueries.
        using = qual.replace(f"{table}.", f"{shadow}.") if qual else None
        check = with_check.replace(f"{table}.", f"{shadow}.") if with_check else None
        clause = f"CREATE POLICY {name} ON {shadow} FOR {cmd}"
        clause += f" USING ({using})" if using else ""
        clause += f" WITH CHECK ({check})" if check else ""
        statements.append(clause + ";")
    for partition in partitions:
        # Direct access to a partition bypasses the parent's policy; with RLS
        # forced and no policy of its own, it reads nothing.
        statements += [
            f"ALTER TABLE {partition} ENABLE ROW LEVEL SECURITY;",
            f"ALTER TABLE {partition} FORCE ROW LEVEL SECURITY;",
        ]
    if has_app_role:
        statements += [f"GRANT SELECT, INSERT, UPDATE, DELETE ON {t} TO {app_role};" for t in [shadow, *partitions]]
    statements += [
        f"INSERT INTO {shadow} SELECT * FROM {table};",
        f"ALTER TABLE {table} RENAME TO {table}_unpartitioned;",
        f"ALTER TABLE {shadow} RENAME TO {table};",
    ]
    return statements


def next_months_ddl(table: str, *, today: date, months_ahead: int) -> list[str]:
    """Monthly upkeep once a table is partitioned: create the coming months'
    partitions ahead of time (rows for a month without one land in DEFAULT,
    and a DEFAULT holding rows for a range blocks creating that partition)."""
    statements = []
    start = _month_start(today)
    for _ in range(months_ahead + 1):
        end = _next_month(start)
        name = f"{table}_p_{start:%Y_%m}"
        statements += [
            f"CREATE TABLE IF NOT EXISTS {name} PARTITION OF {table} FOR VALUES FROM ('{start}') TO ('{end}');",
            f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY;",
            f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY;",
        ]
        start = end
    return statements
