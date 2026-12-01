"""Check the OCR engine on this machine, and optionally download its weights.

    uv run python manage.py ocr_check              # read a generated sample with the configured engine
    uv run python manage.py ocr_check --download   # fetch EasyOCR's weights into DJANGO_MOMCARE_OCR_MODEL_DIR first

Used in the OCR worker's build step (``--download``, so the worker never
fetches from GitHub at runtime) and after a deploy to see that the worker can
really read: it prints each text segment with its confidence and the timings.
The sample is synthetic (made-up name and values).
"""

import time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Run the configured OCR engine on a generated sample (and optionally download EasyOCR weights)."

    def add_arguments(self, parser):
        parser.add_argument("--download", action="store_true", help="Allow EasyOCR to download missing weights.")

    def handle(self, *args, **options):
        from PIL import Image, ImageDraw, ImageFont

        from momcare_platform.core.media.ocr.engine import EasyOCREngine, EngineUnavailable, get_engine

        if options["download"]:
            settings.MOMCARE_OCR_DOWNLOAD_MODELS = True
        engine = get_engine()
        lines = ["Sample Diagnostic Lab", "Name: Test Patient", "Haemoglobin 10.2 g/dL", "Blood Glucose (F) 94 mg/dL"]
        font: ImageFont.FreeTypeFont | ImageFont.ImageFont
        try:
            font = ImageFont.truetype("DejaVuSans.ttf", 28)
        except OSError:
            font = ImageFont.load_default(size=28)
        image = Image.new("RGB", (900, 60 + 50 * len(lines)), "white")
        draw = ImageDraw.Draw(image)
        for i, text in enumerate(lines):
            draw.text((30, 30 + 50 * i), text, fill="black", font=font)
        started = time.monotonic()
        try:
            if isinstance(engine, EasyOCREngine):
                engine._get_reader()
            ready = time.monotonic()
            found = engine.read([image], hint="lab_report")
        except EngineUnavailable as exc:
            raise CommandError(str(exc)) from exc
        done = time.monotonic()
        for line in found:
            self.stdout.write(f"{line.confidence:.3f}  {line.text}")
        self.stdout.write(
            f"engine={engine.name} languages={','.join(engine.languages)} "
            f"load={ready - started:.1f}s read={done - ready:.1f}s segments={len(found)}"
        )
