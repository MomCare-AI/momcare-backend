"""Signals core.media sends (10 Dec 2026).

``extraction_finished`` -- a ``DocumentExtraction`` has finished (ready or
failed) and is saved. Sent by ``services.run_extraction`` wherever it ran: the
request (no broker) or the OCR worker (under ``bypass_rls()``). Core cannot
import the modules that care (dependency direction ``modules -> core``), so they
listen here: labs checks a report's photo and name (``labs.checks``).
Receivers must never raise into the OCR job; ``run_extraction`` logs and
swallows anything they do.
"""

from django.dispatch import Signal

extraction_finished = Signal()  # sender=DocumentExtraction, extraction=<instance>
