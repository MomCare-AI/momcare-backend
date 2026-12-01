"""Project-wide DRF exception handling.

Ensures bad input always surfaces as a 4xx client error, never a 500. DRF's
default handler does not understand Django's own ``ValidationError``. We
translate those into DRF validation errors so the response is a clean 400.

A database ``IntegrityError`` (a unique constraint the serializer's own check
did not catch first -- a race between two saves, or a constraint a check was
never written for) becomes a 409 with a plain message instead of a 500. The
serializer-level checks remain the main line: they name the field. This is the
net under them, and it says nothing about which row clashed, because the clash
may be with a record in another hospital.
"""

from __future__ import annotations

import logging

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError
from rest_framework import status
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.response import Response
from rest_framework.serializers import as_serializer_error
from rest_framework.views import exception_handler as drf_default_handler
from rest_framework.views import set_rollback

logger = logging.getLogger(__name__)

CONFLICT_DETAIL = "This conflicts with a record that already exists. Check the details and try again."


def drf_exception_handler(exc, context):
    if isinstance(exc, DjangoValidationError):
        exc = DRFValidationError(detail=as_serializer_error(exc))
    if isinstance(exc, IntegrityError):
        # The constraint name is logged for us, never returned: the message of
        # an IntegrityError can quote another tenant's value.
        logger.warning("IntegrityError mapped to 409", extra={"view": type(context.get("view")).__name__})
        # The transaction this happened in is now unusable; make sure
        # ATOMIC_REQUESTS rolls it back rather than trying to commit it.
        set_rollback()
        return Response({"detail": CONFLICT_DETAIL, "code": "conflict"}, status=status.HTTP_409_CONFLICT)
    return drf_default_handler(exc, context)
