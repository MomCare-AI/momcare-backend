"""Field-level accuracy of OCR + the Phase 6 parsers on synthetic documents.

Three steps, because EasyOCR lives in its own environment (the `ocr`
dependency group, like the OCR worker) while the parsers need Django:

    # 1. draw the synthetic documents and their ground truth (main venv: Pillow)
    uv run python scripts/ocr_accuracy.py render  --out /tmp/ocr_acc
    # 2. OCR them with real EasyOCR (any env with easyocr + Pillow; no Django)
    <ocr-env>/bin/python scripts/ocr_accuracy.py ocr --out /tmp/ocr_acc [--models DIR]
    # 3. parse and score (main venv)
    uv run python scripts/ocr_accuracy.py score --out /tmp/ocr_acc

The documents are synthetic: made-up people and values drawn with ordinary
fonts, half of them degraded like a phone photo (slight rotation, blur, JPEG
artefacts, a grey background). Real scans -- creased cards, handwriting,
stamps, shadows -- are harder, so this is an upper bound for printed text, not
a promise. The design doc reports what it measured and says so.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from datetime import date, timedelta
from pathlib import Path

FONTS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
    "/usr/share/fonts/truetype/crosextra/Carlito-Regular.ttf",
]
FIRST = ["Ayesha", "Sana", "Fatima", "Mariam", "Zainab", "Hira", "Amina", "Rabia"]
LAST = ["Khan", "Ali", "Ahmed", "Malik", "Hussain", "Iqbal", "Raza", "Sheikh"]
GROUPS = ["A+", "B+", "O+", "AB+", "A-", "O-"]
GROUP_WORDS = {"+": "Positive", "-": "Negative"}


def _font(path: str, size: int):
    from PIL import ImageFont

    try:
        return ImageFont.truetype(path, size)
    except OSError:
        return ImageFont.load_default(size=size)


def _draw(rows: list[list[tuple[int, str]]], *, font_path: str, size: int, degrade: bool, seed: int):
    """rows: each a list of (x, text) cells drawn on one line."""
    from PIL import Image, ImageDraw, ImageFilter

    font = _font(font_path, size)
    height = 60 + int(size * 1.9) * len(rows)
    image = Image.new("RGB", (1300, height), "white")
    draw = ImageDraw.Draw(image)
    for i, cells in enumerate(rows):
        y = 30 + int(size * 1.9) * i
        for x, text in cells:
            draw.text((x, y), text, fill="black", font=font)
    if degrade:
        rng = random.Random(seed)
        image = image.rotate(rng.uniform(-1.5, 1.5), expand=True, fillcolor="white")
        image = image.filter(ImageFilter.GaussianBlur(0.8))
        grey = Image.new("RGB", image.size, (225, 222, 215))
        image = Image.blend(image, grey, 0.18)
    return image


def _dmy(d: date, style: int) -> str:
    return [d.strftime("%d/%m/%Y"), d.strftime("%d.%m.%Y"), d.strftime("%d-%b-%Y"), d.strftime("%d %B %Y")][style % 4]


def build(rng: random.Random, index: int):
    kind = ["id_document", "pregnancy_record", "lab_report"][index % 3]
    first, last = rng.choice(FIRST), rng.choice(LAST)
    style = rng.randrange(4)
    if kind == "id_document":
        dob = date(1985, 1, 1) + timedelta(days=rng.randrange(6000))
        cnic = f"{rng.randrange(10000, 99999)}-{rng.randrange(1000000, 9999999)}-{rng.randrange(10)}"
        phone = f"03{rng.randrange(10, 49)}-{rng.randrange(1000000, 9999999)}"
        if index % 2:
            rows = [
                [(40, "ISLAMIC REPUBLIC OF PAKISTAN")],
                [(40, "Name")],
                [(40, f"{first} {last}")],
                [(40, "Father Name")],
                [(40, f"{rng.choice(FIRST[:2])} {last}".replace("Ayesha", "Imran").replace("Sana", "Tariq"))],
                [(40, "Identity Number"), (520, "Date of Birth")],
                [(40, cnic), (520, _dmy(dob, 1))],
            ]
            truth = {"first_name": first, "last_name": last, "national_id": cnic, "date_of_birth": dob.isoformat()}
        else:
            rows = [
                [(40, "Registration Form")],
                [(40, f"Name: {first} {last}")],
                [(40, f"Date of Birth: {_dmy(dob, style)}")],
                [(40, f"CNIC: {cnic}")],
                [(40, f"Mobile: {phone}")],
            ]
            truth = {
                "first_name": first,
                "last_name": last,
                "national_id": cnic,
                "date_of_birth": dob.isoformat(),
                "phone": phone,
            }
    elif kind == "pregnancy_record":
        lmp = date(2026, 5, 1) + timedelta(days=rng.randrange(120))
        edd = lmp + timedelta(days=280 + rng.randrange(-5, 6))
        gravida = rng.randrange(1, 5)
        para = rng.randrange(0, gravida)
        group = rng.choice(GROUPS)
        hb = round(rng.uniform(8.5, 13.0), 1)
        usg = bool(index % 2)
        rows = [
            [(40, "OBSTETRIC ULTRASOUND REPORT" if usg else "Antenatal Card")],
            [(40, f"Name: {first} {last}")],
            [(40, f"G{gravida} P{para}"), (400, f"Blood Group: {group[:-1]} {GROUP_WORDS[group[-1]]}")],
            [(40, f"LMP: {_dmy(lmp, style)}")],
            [(40, f"EDD: {_dmy(edd, style)}")],
            [(40, "Hb"), (400, f"{hb}"), (600, "g/dL")],
        ]
        truth = {
            "pregnancy.lmp": lmp.isoformat(),
            "pregnancy.edd": edd.isoformat(),
            "pregnancy.gravida": gravida,
            "pregnancy.para": para,
            "blood_group": group,
            "first_visit_labs.hemoglobin": f"{hb}",
        }
        if usg:
            truth["pregnancy.edd_source"] = "ultrasound"
    else:
        collected = date(2026, 11, 1) + timedelta(days=rng.randrange(25))
        hb = round(rng.uniform(8.0, 13.5), 1)
        glucose_mmol = round(rng.uniform(3.8, 7.5), 1)
        ferritin = rng.randrange(6, 120)
        platelets = rng.randrange(150, 420)
        rows = [
            [(40, "City Diagnostic Laboratory")],
            [(40, f"Patient Name: {first} {last}")],
            [(40, f"Sample Collected: {_dmy(collected, style)}")],
            [(40, "Test"), (520, "Result"), (720, "Unit"), (920, "Reference")],
            [(40, "Haemoglobin"), (520, f"{hb}"), (720, "g/dL"), (920, "11.5 - 15.5")],
            [(40, "Fasting Blood Sugar"), (520, f"{glucose_mmol}"), (720, "mmol/L"), (920, "3.9 - 5.5")],
            [(40, "Serum Ferritin"), (520, f"{ferritin}"), (720, "ng/mL"), (920, "13 - 150")],
            [(40, "Platelet Count"), (520, f"{platelets}"), (720, "x10^9/L"), (920, "150 - 400")],
        ]
        from decimal import ROUND_HALF_UP, Decimal

        glucose = (Decimal(str(glucose_mmol)) * Decimal("18.016")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        truth = {
            "collected_on": collected.isoformat(),
            "lab.hemoglobin": f"{hb}",
            "lab.fasting_glucose": format(glucose.normalize(), "f"),
            "lab.ferritin": f"{ferritin}",
            "lab.platelets": f"{platelets}",
        }
    return kind, rows, truth


def render(out: Path, count: int, seed: int) -> None:
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    manifest = []
    for index in range(count):
        kind, rows, truth = build(rng, index)
        degrade = index % 2 == 1 if index % 6 < 3 else index % 2 == 0
        image = _draw(
            rows, font_path=FONTS[index % len(FONTS)], size=rng.choice([24, 26, 28, 30]), degrade=degrade, seed=index
        )
        name = f"doc{index:02d}_{kind}.jpg"
        image.save(out / name, format="JPEG", quality=60 if degrade else 90)
        manifest.append({"file": name, "kind": kind, "degraded": degrade, "truth": truth})
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2))
    print(f"{count} documents in {out}")


def ocr(out: Path, models: str | None) -> None:
    import time

    import easyocr
    import numpy as np
    from PIL import Image

    kwargs = {"gpu": False, "verbose": False}
    if models:
        kwargs["model_storage_directory"] = models
    started = time.monotonic()
    reader = easyocr.Reader(["en"], **kwargs)
    print(f"reader ready in {time.monotonic() - started:.1f}s")
    manifest = json.loads((out / "manifest.json").read_text())
    for item in manifest:
        image = Image.open(out / item["file"]).convert("RGB")
        t0 = time.monotonic()
        results = reader.readtext(np.asarray(image))
        item["ocr_seconds"] = round(time.monotonic() - t0, 2)
        item["lines"] = [
            {
                "text": text,
                "confidence": float(conf),
                "page": 1,
                "box": [
                    min(p[0] for p in box),
                    min(p[1] for p in box),
                    max(p[0] for p in box),
                    max(p[1] for p in box),
                ],
            }
            for box, text, conf in results
        ]
        item["lines"] = [{**ln, "box": [float(v) for v in ln["box"]]} for ln in item["lines"]]
        print(f"{item['file']}: {len(item['lines'])} segments in {item['ocr_seconds']}s")
    (out / "ocr.json").write_text(json.dumps(manifest, indent=2))


def _same(got, expected) -> bool:
    """Equal as text, or as numbers ("13" is "13.0")."""
    from decimal import Decimal, InvalidOperation

    if str(got) == str(expected):
        return True
    try:
        return Decimal(str(got)) == Decimal(str(expected))
    except InvalidOperation:
        return False


def score(out: Path) -> int:
    import os

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.test")
    import django

    django.setup()
    from momcare_platform.core.media.ocr.engine import OCRLine
    from momcare_platform.core.media.ocr.parsers import PARSERS

    items = json.loads((out / "ocr.json").read_text())
    totals: dict[str, dict[str, int]] = {}
    wrong_rows = []
    for item in items:
        lines = [OCRLine(**ln) for ln in item["lines"]]
        fields = PARSERS[item["kind"]](lines)
        flat = {k: v for k, v in fields.items() if isinstance(v, dict) and "value" in v}
        for result in fields.get("results", []):
            flat[f"lab.{result['analyte']}"] = result
        bucket = totals.setdefault(
            item["kind"],
            {"fields": 0, "correct": 0, "wrong": 0, "missing": 0, "wrong_flagged": 0, "correct_flagged": 0},
        )
        for key, expected in item["truth"].items():
            bucket["fields"] += 1
            got = flat.get(key)
            if got is None:
                bucket["missing"] += 1
                wrong_rows.append((item["file"], key, expected, None))
            elif _same(got["value"], expected):
                bucket["correct"] += 1
                bucket["correct_flagged"] += bool(got["needs_attention"])
            else:
                bucket["wrong"] += 1
                bucket["wrong_flagged"] += bool(got["needs_attention"])
                wrong_rows.append((item["file"], key, expected, got["value"]))
    print("| Document type | Fields | Correct | Wrong (flagged) | Missing | Correct but flagged |")
    print("|---|---|---|---|---|---|")
    grand = {"fields": 0, "correct": 0, "wrong": 0, "missing": 0, "wrong_flagged": 0, "correct_flagged": 0}
    for kind, b in totals.items():
        for k in grand:
            grand[k] += b[k]
        print(
            f"| {kind} | {b['fields']} | {b['correct']} ({100 * b['correct'] / b['fields']:.0f}%) | "
            f"{b['wrong']} ({b['wrong_flagged']}) | {b['missing']} | {b['correct_flagged']} |"
        )
    g = grand
    print(
        f"| **all** | {g['fields']} | {g['correct']} ({100 * g['correct'] / g['fields']:.0f}%) | "
        f"{g['wrong']} ({g['wrong_flagged']}) | {g['missing']} | {g['correct_flagged']} |"
    )
    seconds = [i.get("ocr_seconds", 0) for i in items]
    print(f"\nOCR seconds per page: median {sorted(seconds)[len(seconds) // 2]}, max {max(seconds)}")
    print("\nMisses:")
    for row in wrong_rows:
        print("  ", row)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("step", choices=["render", "ocr", "score"])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--count", type=int, default=24)
    # 20261201 was the tuning set (parser fixes were made looking at it); report
    # accuracy on a different seed, never looked at before scoring.
    parser.add_argument("--seed", type=int, default=20261201)
    parser.add_argument("--models", default=None, help="EasyOCR model directory (ocr step)")
    args = parser.parse_args()
    if args.step == "render":
        render(args.out, args.count, args.seed)
    elif args.step == "ocr":
        ocr(args.out, args.models)
    else:
        return score(args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
