"""Gunicorn settings, loaded automatically from the working directory.

Here rather than on the Procfile/start-command line so that any way of starting
``web`` -- the Procfile, or a plain ``gunicorn config.wsgi:application`` typed
into a dashboard -- gets the same, PHI-safe settings. The one that matters most
is the access-log format: ``%(U)s`` is the path only. ``%(r)s`` (gunicorn's
default request line) includes the query string, and query strings here carry
patient searches (``?search=<name or national id>``), which must never reach a
log (Phase 1).
"""

import os

bind = f"0.0.0.0:{os.environ.get('PORT', '8000')}"
# Two workers on purpose: each holds a full copy of the app, and the hobby
# instance has ~0.5-1 GB (see DEPLOY.md, "What runs, and when").
workers = int(os.environ.get("WEB_CONCURRENCY", "2"))
timeout = int(os.environ.get("GUNICORN_TIMEOUT", "60"))
# Each worker is replaced after about this many requests, so memory a heavy
# request took (a PDF, an export, a photo check) is given back. Railway showed
# web holding ~500 MB for days after such requests (15 Dec 2026); ~220 MB is
# its resting size. The jitter keeps both workers from restarting together.
max_requests = int(os.environ.get("GUNICORN_MAX_REQUESTS", "1000"))
max_requests_jitter = int(os.environ.get("GUNICORN_MAX_REQUESTS_JITTER", "100"))
accesslog = "-"
errorlog = "-"
access_log_format = '%(h)s %(t)s "%(m)s %(U)s" %(s)s %(b)s %(M)sms'
