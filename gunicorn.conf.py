"""Gunicorn settings, loaded automatically from the working directory.

Here rather than on the Procfile/start-command line so that any way of starting
``web`` -- the Procfile, or a plain ``gunicorn config.wsgi:application`` typed
into a dashboard -- gets the same, PHI-safe settings. The one that matters most
is the access-log format: ``%(U)s`` is the path only. ``%(r)s`` (gunicorn's
default request line) includes the query string, and query strings here carry
patient searches (``?search=<name or national id>``), which must never reach a
log (Phase 1).

That format covers the access log only. gunicorn's error log is another logger,
and it names a request it failed on by its full address: ``PathOnly`` at the
bottom of this file cuts the query string there too (24 Dec 2026).

Standard library only, on purpose: this file runs in gunicorn's master process
before anything else, and an import that fails here stops ``web`` from starting.
"""

import logging
import os
import re

bind = f"0.0.0.0:{os.environ.get('PORT', '8000')}"
# Two workers on purpose: each holds a full copy of the app, and the hobby
# instance has ~0.5-1 GB (see DEPLOY.md, "What runs, and when").
workers = int(os.environ.get("WEB_CONCURRENCY", "2"))
timeout = int(os.environ.get("GUNICORN_TIMEOUT", "60"))
# Threads, so that a slow request holds one thread and not a whole worker. With
# the default sync worker a photo arriving slowly from a phone (1 to 9 kB/s was
# seen) blocked one of the two workers and was killed at the timeout: six meal
# photos were lost that way on 22 Dec 2026, and two at once stopped the API for
# 54 seconds. With gthread the timeout watches the worker's own loop and no
# longer ends a slow request; every outbound call must keep its own timeout.
# Each thread holds its own database connection: workers x threads in all.
worker_class = os.environ.get("GUNICORN_WORKER_CLASS", "gthread")
threads = int(os.environ.get("GUNICORN_THREADS", "4"))
# One request per connection, as the sync worker did: an idle connection closed
# here just as the proxy in front reuses it would be a lost request.
keepalive = 0
# Each worker is replaced after about this many requests, so memory a heavy
# request took (a PDF, an export, a photo check) is given back. Railway showed
# web holding ~500 MB for days after such requests (15 Dec 2026); ~220 MB is
# its resting size. The jitter keeps both workers from restarting together.
max_requests = int(os.environ.get("GUNICORN_MAX_REQUESTS", "1000"))
max_requests_jitter = int(os.environ.get("GUNICORN_MAX_REQUESTS_JITTER", "100"))
accesslog = "-"
errorlog = "-"
access_log_format = '%(h)s %(t)s "%(m)s %(U)s" %(s)s %(b)s %(M)sms'


# The error log
# ------------------------------------------------------------------------------
# When a request fails outside Django, gunicorn 26 logs it on "gunicorn.error"
# as "Error handling request GET /api/patients/?search=<name>" (workers/base.py,
# ``req.uri``): any error that escapes the WSGI application, or (sync workers
# only) a request aborted at ``timeout`` while it runs Python code. A request line
# gunicorn cannot parse is quoted whole in "Invalid request from ip=...".
# Neither line goes through ``access_log_format`` or through Django's LOGGING.

# A path and the query string after it, up to the next white space.
_ADDRESS_WITH_QUERY = re.compile(r"(/[^\s?]*)\?\S*")
_WITHHELD = "gunicorn error-log line withheld: it could not be checked for a query string"


def _path_only(value):
    """An argument that is a request address, cut at its ``?``; anything else
    as it is. gunicorn accepts an address only if it starts with a slash or
    holds ``://``. Done per argument, before the pattern above, because a query
    string may hold a tab and the pattern stops at white space."""
    if isinstance(value, str) and "?" in value and (value.startswith("/") or "://" in value):
        return value.split("?", 1)[0]
    return value


def _message(record):
    """The record's text with every address cut at its ``?``. If the arguments
    do not fit the template, the template alone: they are dropped rather than
    printed unchecked."""
    text = str(record.msg)
    args = record.args
    if isinstance(args, dict):
        args = {key: _path_only(value) for key, value in args.items()}
    elif args:
        args = tuple(_path_only(value) for value in args)
    if args:
        try:
            text = text % args
        except Exception:
            pass
    return _ADDRESS_WITH_QUERY.sub(r"\1", text)


class PathOnly(logging.Filter):
    """Every line of gunicorn's error log, with request addresses cut to the
    path. It never drops a line and never raises: a line it cannot check is
    replaced by a fixed sentence. The traceback under a line is not touched."""

    def filter(self, record):
        try:
            record.msg = _message(record)
        except Exception:
            record.msg = _WITHHELD
        record.args = None
        return True


# Attached when gunicorn loads this file, in the master, so every worker it
# forks has it. gunicorn's own logging setup replaces handlers, never filters,
# and Django's LOGGING does not name this logger. Loading the file again (a
# reload) replaces the filter instead of stacking a second one.
_error_log = logging.getLogger("gunicorn.error")
for _attached in [f for f in _error_log.filters if type(f).__name__ == "PathOnly"]:
    _error_log.removeFilter(_attached)
_error_log.addFilter(PathOnly())
