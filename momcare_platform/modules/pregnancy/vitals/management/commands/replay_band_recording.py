"""Replay a raw per-second band recording through the server's window rule (Phase 15).

    uv run python manage.py replay_band_recording recording.csv
    uv run python manage.py replay_band_recording recording.json --align first --json --per-window
    uv run python manage.py replay_band_recording --write-simulated /tmp/sim.csv --scenario sensor_dropout

Reports, per vital, how many 5-minute windows give a value (>= 150 of 300
usable seconds), the distribution of usable seconds, how many would pass at
other thresholds and -- when the file has ``ref_<vital>`` columns -- the error
of the window median (and mean) against the reference. Format and meaning:
``vitals/window_replay.py`` and ``docs/band-hardware-runbook.md``.

Reads a file and prints; touches no database, so it is safe anywhere.
``--write-simulated`` writes a recording from the band *simulator* (Phase 5) to
try the tool end to end; it is synthetic data and proves nothing about a band.
"""

from __future__ import annotations

import csv
import json
from datetime import datetime, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from momcare_platform.modules.pregnancy.vitals import simulator, window_replay


class Command(BaseCommand):
    help = "Measure the 5-minute window rule on a raw per-second band recording (no database)."

    def add_arguments(self, parser):
        parser.add_argument("path", nargs="?", help="The recording (.csv or .json).")
        parser.add_argument("--format", choices=["csv", "json"], help="Default: from the file extension.")
        parser.add_argument(
            "--align",
            choices=[window_replay.ALIGN_CLOCK, window_replay.ALIGN_FIRST],
            default=window_replay.ALIGN_CLOCK,
            help="clock: windows on 5-minute boundaries (default); first: from the first second.",
        )
        parser.add_argument("--json", action="store_true", help="Print the full report as JSON.")
        parser.add_argument("--per-window", action="store_true", help="Include every window in the JSON.")
        parser.add_argument("--write-simulated", metavar="PATH", help="Write a simulator recording and stop.")
        parser.add_argument("--scenario", choices=simulator.SCENARIOS, default="sensor_dropout")
        parser.add_argument("--windows", type=int, default=12, help="Simulated windows to write (default 12).")
        parser.add_argument("--seed", type=int, default=7)

    def handle(self, *args, **options):
        if options["write_simulated"]:
            return self._write_simulated(options)
        if not options["path"]:
            raise CommandError("Give the recording's path (or --write-simulated PATH).")
        try:
            recording = window_replay.load(options["path"], options["format"])
        except (OSError, window_replay.RecordingError) as exc:
            raise CommandError(str(exc)) from exc
        report = window_replay.replay(recording, align=options["align"], per_window=options["per_window"])
        if options["json"]:
            self.stdout.write(json.dumps(report, indent=2))
            return None
        self._print_summary(report)
        return None

    def _write_simulated(self, options) -> None:
        windows = simulator.generate(
            options["scenario"], max(1, options["windows"]), end=timezone.now(), seed=options["seed"]
        )
        vitals = window_replay.VITALS
        with open(options["write_simulated"], "w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["timestamp", *vitals])
            for window in windows:
                start = datetime.fromisoformat(window["window_start"])
                samples = window.get("samples") or {}
                for i in range(300):
                    row = [(start + timedelta(seconds=i)).isoformat()]
                    for name in vitals:
                        values = samples.get(name) or []
                        value = values[i] if i < len(values) else None
                        row.append("" if value is None else value)
                    writer.writerow(row)
        self.stdout.write(
            f"Wrote {len(windows) * 300} simulated seconds ({options['scenario']}) to {options['write_simulated']}. "
            "Synthetic data: it exercises the tool, it measures nothing about a band."
        )

    def _print_summary(self, report: dict) -> None:
        rec = report["recording"]
        rule = report["rule"]
        self.stdout.write(
            f"Recording: {rec['rows']} rows, {rec['first']} to {rec['last']} "
            f"({rec['duplicate_seconds']} duplicate seconds, {rec['unparseable_values']} unreadable values)"
        )
        if rec["ignored_columns"]:
            self.stdout.write(f"Ignored columns: {', '.join(rec['ignored_columns'])}")
        windows = report["windows"]
        self.stdout.write(
            f"Rule: {rule['window_seconds']} s windows, median of usable seconds, at least "
            f"{rule['min_usable_seconds']} usable. Windows: {windows['full']} full "
            f"({windows['edge_excluded']} partial at the edges, not counted); alignment {report['alignment']}."
        )
        self.stdout.write(f"Window quality: {report['window_quality']}")
        for name, vital in report["vitals"].items():
            usable = vital["usable_seconds"]
            self.stdout.write(
                f"  {name:<17} {vital['passing']}/{vital['windows']} windows pass ({vital['coverage_pct']}%); "
                f"usable seconds min {usable['min']} p10 {usable['p10']} median {usable['median']}; "
                f"at 100/150/200/250: {'/'.join(str(v) for v in vital['threshold_sweep'].values())}"
            )
            ref = vital.get("reference")
            if ref:
                med = ref["window_median_minus_reference"]
                mean = ref["window_mean_minus_reference"]
                self.stdout.write(
                    f"  {'':<17} vs reference ({ref['windows_compared']} windows, {vital['unit']}): "
                    f"median bias {med['bias']} SD {med['sd']} LoA [{med['loa_lower']}, {med['loa_upper']}]; "
                    f"mean bias {mean['bias']} SD {mean['sd']}"
                )
