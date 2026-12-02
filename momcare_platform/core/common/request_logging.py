"""JSON log formatting and per-request correlation context.

Two ``ContextVar``s carry per-request identity into every log line emitted
anywhere in the call stack (views, services, Django internals) without
threading it through every function signature. Both are set/reset by
middleware in ``middleware.py`` — this module only defines the shape.
"""

from __future__ import annotations

import datetime
from contextvars import ContextVar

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
    """

    def add_fields(self, log_data, record, message_dict):
        super().add_fields(log_data, record, message_dict)

        extras = {k: v for k, v in log_data.items() if k not in _RECORD_ATTRS}
        message = log_data.get("message", record.getMessage())
        exc_info = log_data.get("exc_info")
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
