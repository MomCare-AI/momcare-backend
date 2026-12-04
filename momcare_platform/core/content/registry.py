"""The content kinds the console can override, and how each is checked.

A kind is registered by the app that owns its code default: core registers the
email templates, consent texts and crisis helplines (``core_kinds.py``); the
pregnancy module registers tips, weekly content and danger-sign wording from
its apps' ``ready()`` -- core never imports modules, so it learns about them
only through this registry.

Each kind says which payload fields exist (and which are **locked**: named so
a request that tries to set one is refused with a reason, e.g. a danger sign's
severity), how a payload is validated, what its code default is for a key,
whether a key with no default may be created, and how a version is previewed.
"""

from __future__ import annotations

import re
from datetime import date

from django.utils import timezone

_URL = re.compile(r"^https://[^\s<>\"']{4,290}$")


class ContentInvalid(Exception):
    """A payload that cannot be saved; ``errors`` maps a field to messages (400)."""

    def __init__(self, errors: dict[str, list[str]]):
        super().__init__(str(errors))
        self.errors = errors


class KeyRefused(Exception):
    """A key that cannot carry a version: unknown, or locked (400)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class Checker:
    """Collects a payload's field errors; ``done()`` returns the clean payload
    or raises ``ContentInvalid`` with every problem at once."""

    def __init__(self, payload, allowed: tuple[str, ...], locked: tuple[str, ...] = ()):
        self.errors: dict[str, list[str]] = {}
        self.out: dict = {}
        if not isinstance(payload, dict):
            self.payload: dict = {}
            self.errors["payload"] = ["Send an object of the content's fields."]
            return
        self.payload = payload
        for name in payload:
            if name in locked:
                self.errors[name] = ["This field is locked and cannot be overridden (design X10)."]
            elif name not in allowed:
                self.errors[name] = ["Unknown field."]

    def error(self, name: str, message: str) -> None:
        self.errors.setdefault(name, []).append(message)

    def text(self, name: str, *, max_length: int, required: bool = True, single_line: bool = False) -> str:
        value = self.payload.get(name)
        if value is None:
            value = ""
        if not isinstance(value, str):
            self.error(name, "Must be text.")
            return ""
        value = value.strip()
        if required and not value:
            self.error(name, "This field is required.")
        if len(value) > max_length:
            self.error(name, f"At most {max_length} characters.")
        if single_line and ("\n" in value or "\r" in value):
            self.error(name, "One line only.")
        self.out[name] = value
        return value

    def url(self, name: str, *, required: bool = True) -> str:
        value = self.text(name, max_length=300, required=required, single_line=True)
        if value and not _URL.match(value):
            self.error(name, "An https:// address.")
        return value

    def integer(self, name: str, *, low: int, high: int, default: int | None = None) -> int | None:
        value = self.payload.get(name, default)
        if value is None:
            self.error(name, "This field is required.")
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            self.error(name, "Must be a whole number.")
            return None
        if not low <= value <= high:
            self.error(name, f"From {low} to {high}.")
        self.out[name] = value
        return value

    def boolean(self, name: str, *, default: bool) -> bool:
        value = self.payload.get(name, default)
        if not isinstance(value, bool):
            self.error(name, "Must be true or false.")
            return default
        self.out[name] = value
        return value

    def day(self, name: str, *, not_future: bool = True) -> str:
        value = self.payload.get(name)
        if not isinstance(value, str) or not value:
            self.error(name, "A date as YYYY-MM-DD.")
            return ""
        try:
            parsed = date.fromisoformat(value)
        except ValueError:
            self.error(name, "A date as YYYY-MM-DD.")
            return ""
        if not_future and parsed > timezone.localdate():
            self.error(name, "Cannot be in the future.")
        self.out[name] = parsed.isoformat()
        return value

    def done(self) -> dict:
        if self.errors:
            raise ContentInvalid(self.errors)
        return self.out


class ContentKind:
    """One kind of overridable content. Subclasses set the attributes and
    override the methods they need."""

    code: str = ""
    label: str = ""
    description: str = ""
    fields: tuple[str, ...] = ()
    # Fields that exist on the code default but are never overridable.
    locked_fields: tuple[str, ...] = ()
    languages: tuple[str, ...] = ("en", "ur")
    # Consent texts: every published version stays published.
    multiple_published: bool = False
    retirable: bool = True
    # May a key without a code default get a version (a new tip, a country's
    # helplines)? Otherwise only the default's keys are accepted.
    new_keys: bool = False
    # The payload field holding a ``MediaAsset`` id of an audio file (weekly
    # content's Urdu recording), uploaded through the console's audio endpoint.
    audio_field: str | None = None

    def keys(self) -> list[dict]:
        """The keys the console lists: ``[{key, label, has_default}]``."""
        return []

    def check_key(self, key: str) -> None:
        """Raise ``KeyRefused`` for a key that cannot carry a version."""
        if not self.new_keys and self.default(key) is None:
            raise KeyRefused("unknown_key", f"There is no {self.label.lower()} called '{key}'.")

    def default(self, key: str) -> dict | None:
        """The code default's payload for ``key`` (None: no default)."""
        return None

    def defaults(self) -> dict[str, dict]:
        """Every key's code default at once. Kinds whose defaults are a table
        override this to read it in one query (a read of a whole kind must
        not cost a query per key)."""
        found: dict[str, dict] = {}
        for row in self.keys():
            if row.get("has_default"):
                payload = self.default(row["key"])
                if payload is not None:
                    found[row["key"]] = payload
        return found

    def validate(self, payload, key: str, *, at_read: bool = False) -> dict:
        """The clean payload, or ``ContentInvalid``. ``at_read``: the runtime
        re-check of a published version (no database uniqueness checks)."""
        raise NotImplementedError

    def render_test(self, payload: dict, key: str) -> None:
        """Run at approval and publication: prove the version can be served."""
        self.validate(payload, key, at_read=True)

    def preview(self, payload: dict, key: str, *, language: str | None = None, request=None) -> dict:
        """How the version would be served."""
        return payload

    def label_of(self, payload: dict) -> str:
        """A consent text's version id (stored in ``ContentVersion.label``)."""
        return ""


REGISTRY: dict[str, ContentKind] = {}


def register(kind: ContentKind) -> None:
    REGISTRY[kind.code] = kind


def get(code: str) -> ContentKind | None:
    return REGISTRY.get(code)
