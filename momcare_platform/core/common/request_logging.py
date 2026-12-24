"""JSON log formatting and per-request correlation context.

Two ``ContextVar``s carry per-request identity into every log line emitted
anywhere in the call stack (views, services, Django internals) without
threading it through every function signature. Both are set/reset by
middleware in ``middleware.py`` — this module only defines the shape.
"""

from __future__ import annotations

import datetime
import re
from contextvars import ContextVar
from typing import Any

from pythonjsonlogger.json import JsonFormatter as BaseJsonFormatter

request_id_ctx: ContextVar[str | None] = ContextVar("request_id_ctx", default=None)
user_id_ctx: ContextVar[str | None] = ContextVar("user_id_ctx", default=None)

# Standard LogRecord attributes — anything NOT in this set that survives
# JsonFormatter's own field merging is a caller-supplied `extra={...}` kwarg.
_RECORD_ATTRS = frozenset(
    {
        "args",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "message",
        "module",
        "msecs",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "thread",
        "threadName",
        "taskName",
        "asctime",
    }
)


class JsonFormatter(BaseJsonFormatter):
    """Renders every log record as one JSON line with a fixed field order.

    Order: timestamp, level, request_id, user_id, message, logger, func,
    line, then any caller-supplied ``extra={...}`` fields, then
    exc_info/stack_info when present. ``request_id``/``user_id`` are omitted
    when no request is in flight (e.g. a management command) or the request
    is unauthenticated.

    Two things never reach a line, whoever logged it (a log line leaves the
    database's protections behind):

    - a ``request`` extra as it is. Django's own loggers pass the request
      object, whose text form is the full path with its query string. It is
      printed as ``method`` and ``path`` (the access log's field names), in
      the extra's place; anything else under that name -- the development
      server passes a socket -- prints nothing. A top-level ``path`` field
      never holds a query string, whoever wrote it.
    - what a Postgres error quotes below its first line: ``DETAIL`` (the
      row's values) and the lines printed around it (``LINE n:`` is an excerpt
      of the statement, its parameters written in as literals). Removed from
      the message, from ``exc_info`` and from extras that are text,
      exceptions, dicts or lists. A value in the error's first line stays,
      and so does an extra of any other type.
    """

    def add_fields(self, log_data, record, message_dict):
        super().add_fields(log_data, record, message_dict)

        extras: dict[str, Any] = {}
        for key, value in log_data.items():
            if key in _RECORD_ATTRS:
                continue
            if key == "request":
                # A field the caller named itself wins over the request's.
                for name, text in _request_fields(value).items():
                    extras.setdefault(name, text)
                continue
            if key == "path" and isinstance(value, str):
                value = _no_query(value)
            extras[key] = _without_detail(value)
        message = _without_detail(log_data.get("message", record.getMessage()))
        exc_info = _without_detail(log_data.get("exc_info"))
        stack_info = log_data.get("stack_info")

        log_data.clear()

        dt = datetime.datetime.fromtimestamp(record.created, tz=datetime.UTC)
        log_data["timestamp"] = dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"
        log_data["level"] = record.levelname

        request_id = request_id_ctx.get()
        if request_id is not None:
            log_data["request_id"] = request_id

        user_id = user_id_ctx.get()
        if user_id is not None:
            log_data["user_id"] = user_id

        log_data["message"] = message
        log_data["logger"] = record.name
        log_data["func"] = record.funcName
        log_data["line"] = record.lineno

        log_data.update(extras)

        if exc_info:
            log_data["exc_info"] = exc_info
        if stack_info:
            log_data["stack_info"] = stack_info


# Headers an error report may keep: they say what kind of client it was, never who.
_SAFE_HEADERS = frozenset({"content-type", "content-length", "user-agent", "x-client-type", "accept"})


def _redact_detail(text):
    """Postgres puts the offending values in DETAIL ("Key (national_id)=(...)
    already exists"); the first line names the constraint, which is enough."""
    if isinstance(text, str) and "DETAIL:" in text:
        return text.split("DETAIL:", 1)[0].rstrip() + " [detail removed]"
    return text


# Where a Postgres error starts to quote values, as libpq lays it out below the
# first line: LINE n: is an excerpt of the statement (Django writes the
# parameters into it as literals), then DETAIL, HINT, QUERY and CONTEXT. In a
# repr (Celery's message) the line break is a backslash and an "n".
_QUOTED_VALUES = re.compile(r"(?:\n|\\n)(?:LINE \d+:|DETAIL:|HINT:|QUERY:|CONTEXT:)|DETAIL:")

_TRACEBACK = "Traceback (most recent call last):\n"

# Where the next exception starts in a chained traceback: Python's own two
# sentences, in full, so that a quoted value is not taken for one (a failing
# row's fields are clipped to 64 bytes, shorter than either; only a unique key
# that holds a whole sentence would still end the cut early). Nothing in the
# pattern repeats: a looser one (\s*) took minutes on a long run of line
# breaks, inside the log handler's lock.
_NEXT_EXCEPTION = re.compile(
    r"(\n\n(?:The above exception was the direct cause of the following exception"
    r"|During handling of the above exception, another exception occurred):\n)"
)

# How deep an extra is walked. Below that the JSON encoder gets the value as it
# is: the formatter must not raise into the code that logged, and an extra
# that holds itself would otherwise never end.
_MAX_DEPTH = 6


def _first_line_only(text: str) -> str:
    found = _QUOTED_VALUES.search(text)
    return text[: found.start()].rstrip() + " [detail removed]" if found else text


def _redact_details(text: str) -> str:
    """``_redact_detail`` for a log line. An error is cut from its first
    quoting line to its end, not to the end of that line: "Failing row
    contains (...)" quotes the row, and a note in it has line breaks of its
    own. Only a traceback is cut exception by exception, so that each one in
    the chain keeps its first line and its frames; any other text is cut to
    its end. Not removed: a value in the error's first line (invalid input
    syntax for type uuid: "...")."""
    parts = _NEXT_EXCEPTION.split(text) if text.startswith(_TRACEBACK) else [text]
    return "".join(_first_line_only(part) for part in parts)


def _without_detail(value, depth: int = 0):
    """A log value without what an error quotes. Celery's task-failure line
    carries the exception's text four times: in the message, in ``exc_info``
    and twice inside its ``data`` extra (``exc``, ``traceback``), so dicts and
    lists are walked."""
    if isinstance(value, str):
        return _redact_details(value)
    if isinstance(value, BaseException):
        # The text the JSON encoder would print for it.
        return _redact_details(f"{type(value).__name__}: {value}")
    if depth < _MAX_DEPTH:
        if isinstance(value, dict):
            return {key: _without_detail(item, depth + 1) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [_without_detail(item, depth + 1) for item in value]
    return value


def _no_query(text: str) -> str:
    return text.split("?", 1)[0]


def _request_fields(request) -> dict[str, str]:
    """What a log line may say about a ``request`` extra: its method and its
    path, never the object's own text (the query string: ``?search=`` carries
    names), its data, headers or cookies."""
    fields: dict[str, str] = {}
    for name in ("method", "path"):
        try:
            text = getattr(request, name, None)
        except Exception:  # noqa: BLE001 - someone else's object: the line must still print
            continue
        if isinstance(text, str):
            fields[name] = _no_query(text)
    return fields


def scrub_sentry_event(event, hint):  # noqa: ARG001 - Sentry's before_send signature
    """Remove everything from an error report that can carry patient data.

    An error report leaves our database for a third party. ``send_default_pii``
    is False (no cookies, no user e-mail, no SQL parameters), and this goes
    further (Phase 1, widened in Phase 13):

    - request: the query string (``?search=`` carries names), the **body**
      (form data, JSON, raw), cookies and every header outside a small
      allowlist (``Authorization`` and the refresh token never leave);
    - stack frames: their **local variables** (a serializer's ``validated_data``,
      a patient object, a reading -- also turned off at the source with
      ``include_local_variables=False``);
    - exception messages: Postgres' ``DETAIL`` line, which quotes the values;
    - breadcrumbs: their data (SQL breadcrumbs keep the statement shape only);
    - ``extra``: dropped; ``user``: the id only.
    """
    request = event.get("request")
    if isinstance(request, dict):
        for key in ("query_string", "data", "cookies", "env"):
            request.pop(key, None)
        if isinstance(request.get("url"), str):
            request["url"] = request["url"].split("?", 1)[0]
        headers = request.get("headers")
        if isinstance(headers, dict):
            request["headers"] = {k: v for k, v in headers.items() if k.lower() in _SAFE_HEADERS}
    for exception in (event.get("exception") or {}).get("values") or []:
        if not isinstance(exception, dict):
            continue
        exception["value"] = _redact_detail(exception.get("value"))
        for frame in (exception.get("stacktrace") or {}).get("frames") or []:
            if isinstance(frame, dict):
                frame.pop("vars", None)
    for thread in (event.get("threads") or {}).get("values") or []:
        for frame in ((thread or {}).get("stacktrace") or {}).get("frames") or []:
            if isinstance(frame, dict):
                frame.pop("vars", None)
    breadcrumbs = event.get("breadcrumbs")
    crumbs = breadcrumbs.get("values") if isinstance(breadcrumbs, dict) else breadcrumbs
    for crumb in crumbs or []:
        if isinstance(crumb, dict):
            crumb.pop("data", None)
            crumb["message"] = _redact_detail(crumb.get("message"))
    logentry = event.get("logentry")
    if isinstance(logentry, dict):
        logentry.pop("params", None)
        logentry["message"] = _redact_detail(logentry.get("message"))
    event.pop("extra", None)
    user = event.get("user")
    if isinstance(user, dict):
        event["user"] = {"id": user["id"]} if "id" in user else {}
    return event
