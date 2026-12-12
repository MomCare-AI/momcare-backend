"""The JSON parser every view uses (``DEFAULT_PARSER_CLASSES``).

DRF's own parser let these through, each a 500 on any JSON endpoint, public
sign-in included:

- 100,000 nested ``[`` raise ``RecursionError``, which it does not catch;
- a NUL (``"\\u0000"``) reaches Postgres, which refuses it in text and jsonb;
- a top-level list or number reached views that call ``request.data.get``;
- a lone surrogate escape (``"\\ud800"``) parses into a string that cannot be
  encoded as UTF-8, so it failed later, writing it to Postgres or rendering it
  back in an error message.

Each is now the ordinary 400 for a malformed body.
"""

from __future__ import annotations

from rest_framework import serializers
from rest_framework.exceptions import ParseError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser


class SafeJSONParser(JSONParser):
    def parse(self, stream, media_type=None, parser_context=None):
        try:
            data = super().parse(stream, media_type, parser_context)
        except RecursionError:
            raise ParseError("JSON parse error - nested too deeply.") from None
        if not isinstance(data, dict):
            # Every endpoint takes an object; views call request.data.get(...),
            # so a top-level list or number was a 500 wherever that happened.
            raise ParseError("JSON parse error - send a JSON object.")
        try:
            _check_text(data)
        except RecursionError:
            raise ParseError("JSON parse error - nested too deeply.") from None
        return data


def _check_text(value) -> None:
    """Every string (keys too) must be storable: no lone surrogate (not UTF-8)
    and no NUL (Postgres text and jsonb refuse it; a JSONField or DictField
    has no per-character check, so a survey question with "\\u0000" was a 500)."""
    if isinstance(value, str):
        if "\x00" in value:
            raise ParseError("JSON parse error - the text holds a NUL character.")
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise ParseError("JSON parse error - the text is not valid Unicode.") from None
    elif isinstance(value, dict):
        for key, item in value.items():
            _check_text(key)
            _check_text(item)
    elif isinstance(value, list):
        for item in value:
            _check_text(item)


def _check_form(data) -> None:
    """A NUL in a form or multipart field (or its name) reached Postgres from
    views that read ``request.data`` directly: public sign-in with
    ``email=a%00b`` was a 500 (12 Dec 2026)."""
    for key in data:
        if "\x00" in key:
            raise ParseError("Form parse error - a field name holds a NUL character.")
        for value in data.getlist(key):
            if isinstance(value, str) and "\x00" in value:
                raise ParseError("Form parse error - the text holds a NUL character.")


class SafeFormParser(FormParser):
    def parse(self, stream, media_type=None, parser_context=None):
        data = super().parse(stream, media_type, parser_context)
        _check_form(data)
        return data


class SafeMultiPartParser(MultiPartParser):
    def parse(self, stream, media_type=None, parser_context=None):
        result = super().parse(stream, media_type, parser_context)
        _check_form(result.data)
        for upload in result.files.values():
            if "\x00" in (getattr(upload, "name", "") or ""):
                raise ParseError("Form parse error - a file name holds a NUL character.")
        return result


class SafeJSONField(serializers.JSONField):
    """DRF's JSONField parses a form/multipart value with json.loads itself:
    100,000 nested ``[`` raised RecursionError (a 500 on the public NGO
    application) and a NUL reached Postgres. Same checks as SafeJSONParser."""

    def to_internal_value(self, data):
        try:
            value = super().to_internal_value(data)
            _check_text(value)
        except RecursionError:
            raise serializers.ValidationError("Nested too deeply.") from None
        except ParseError as exc:
            raise serializers.ValidationError(str(exc.detail)) from None
        return value
