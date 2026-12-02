"""Measure the time-series tables and print the partitioning cut-over (Phase 13).

    uv run python manage.py partition_plan                 # sizes, rows/month, blockers
    uv run python manage.py partition_plan --ddl organization_auditlog [--months-ahead 3]
    uv run python manage.py partition_plan --upkeep organization_auditlog  # next months' partitions

Read-only: it never runs the DDL. Counting rows per month scans each table;
``--estimate`` skips that on a large database. See core/common/partitioning.py.
"""

from datetime import datetime

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from momcare_platform.core.common import partitioning
from momcare_platform.core.common.rls import bypass_rls


def _size(n: int) -> str:
    size = float(n)
    for unit in ("B", "kB", "MB", "GB", "TB"):
        if size < 1024:
            return f"{size:.0f} {unit}"
        size /= 1024
    return f"{size:.0f} PB"


class Command(BaseCommand):
    help = "Report time-series table sizes and partitioning blockers; print cut-over DDL (never runs it)."

    def add_arguments(self, parser):
        parser.add_argument("--ddl", metavar="TABLE", help="print the shadow-and-swap cut-over SQL for TABLE")
        parser.add_argument("--upkeep", metavar="TABLE", help="print next months' partitions for a partitioned TABLE")
        parser.add_argument("--months-ahead", type=int, default=3)
        parser.add_argument("--estimate", action="store_true", help="skip the exact rows-per-month count")

    def handle(self, *args, **options):
        columns = dict(partitioning.CANDIDATES)
        today = timezone.localdate()
        if options["upkeep"]:
            for statement in partitioning.next_months_ddl(
                options["upkeep"], today=today, months_ahead=options["months_ahead"]
            ):
                self.stdout.write(statement)
            return
        with bypass_rls():
            if options["ddl"]:
                table = options["ddl"]
                if table not in columns:
                    raise CommandError(f"{table} is not a candidate: {', '.join(columns)}")
                plan = partitioning.inspect_table(table, columns[table])
                first = datetime.strptime(plan.rows_per_month[0][0], "%Y-%m").date() if plan.rows_per_month else today
                months = today.month + options["months_ahead"] - 1
                last = today.replace(year=today.year + months // 12, month=months % 12 + 1, day=1)
                try:
                    statements = partitioning.generate_ddl(table, columns[table], first_month=first, last_month=last)
                except ValueError as exc:
                    raise CommandError(str(exc)) from exc
                self.stdout.write("BEGIN;")
                for statement in statements:
                    self.stdout.write(statement)
                self.stdout.write("COMMIT;")
                return
            for table, column in partitioning.CANDIDATES:
                plan = partitioning.inspect_table(table, column, exact_months=not options["estimate"])
                self.stdout.write(
                    f"{table} ({column}): {_size(plan.total_bytes)}, ~{plan.row_estimate} rows, "
                    f"RLS policy: {'yes' if plan.has_policy else 'no'}, triggers: {', '.join(plan.triggers) or '-'}"
                )
                for month, count in plan.rows_per_month:
                    self.stdout.write(f"    {month}: {count}")
                self.stdout.write(f"    -> {plan.verdict}")
