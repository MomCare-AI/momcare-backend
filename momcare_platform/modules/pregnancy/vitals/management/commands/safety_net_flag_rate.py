"""Measure the safety net's flag rate on a CSV of real readings.

    uv run python manage.py safety_net_flag_rate --csv momcare_model/data/momcare_test_final.csv
    uv run python manage.py safety_net_flag_rate --csv "Maternal Health Risk Data Set.csv" --json

Reads only the file; touches no database. See ``momcare_model.flag_rate`` for
the two layouts it understands. Run it on the model's own test and train sets
before switching the net on (roadmap Phase 3, item 11): the September rules
engine was rejected for flagging about 85% of readings.
"""

from __future__ import annotations

import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from momcare_model.flag_rate import flag_rate, read_rows
from momcare_model.safety_net import GLUCOSE_CONTEXTS


class Command(BaseCommand):
    help = "Report the share of Low / Medium / High the guideline safety net gives a CSV of readings."

    def add_arguments(self, parser):
        parser.add_argument("--csv", required=True, help="Path to the CSV file.")
        parser.add_argument(
            "--glucose-context",
            default="unknown",
            choices=GLUCOSE_CONTEXTS,
            help="When the glucose samples were taken (default: unknown, scored with the random bands).",
        )
        parser.add_argument(
            "--gestational-weeks",
            type=int,
            default=None,
            help="Gestational age for the hemoglobin trimester rule (default: unknown, the 11.0 line).",
        )
        parser.add_argument("--json", action="store_true", help="Print the full result as JSON.")

    def handle(self, *args, **options):
        path = Path(options["csv"])
        if not path.is_file():
            raise CommandError(f"No such file: {path}")
        layout, rows = read_rows(path)
        result = flag_rate(
            rows,
            glucose_context=options["glucose_context"],
            gestational_weeks=options["gestational_weeks"],
        )
        result["layout"] = layout
        result["file"] = path.name
        if options["json"]:
            self.stdout.write(json.dumps(result, indent=2))
            return
        self.stdout.write(f"{path.name} ({layout} layout): {result['rows']} rows")
        for level, percent in result["percent"].items():
            self.stdout.write(f"  {level:<13} {result['counts'][level]:>6}  {percent:5.1f}%")
        self.stdout.write(f"  flagged (Medium or High): {result['flagged_percent']}%")
        self.stdout.write("  drivers of non-Low rows (metric:band -> rows):")
        for driver, count in result["drivers"].items():
            self.stdout.write(f"    {driver:<32} {count}")
        if result["by_label"]:
            self.stdout.write("  net level by the file's own risk label:")
            for label, counts in sorted(result["by_label"].items()):
                self.stdout.write(f"    {label:<8} {counts}")
