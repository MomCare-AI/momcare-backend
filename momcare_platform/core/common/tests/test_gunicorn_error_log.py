"""gunicorn's own error log never prints a query string (24 Dec 2026).

``gunicorn.conf.py`` gives the access log a format that prints the path only.
gunicorn's error log is another logger, with no format of ours: when a request
fails outside Django -- it passes the timeout and the worker is aborted inside
it, or an error escapes the WSGI application -- gunicorn 26 writes "Error
handling request GET <the full address>", and a request line it cannot parse is
quoted whole. Patient searches travel in the query string.

The first part runs everywhere. It loads the real ``gunicorn.conf.py`` the way
gunicorn loads it and sends gunicorn's own calls through the "gunicorn.error"
logger. The last part starts the real gunicorn with the real file and reads
what it printed (not on Windows: gunicorn does not run there). Beside it, the
same server without the filter prints the search words: that run is what shows
these tests can fail.

Not covered, and said in the file: the traceback under a line, and whatever
else a malformed request holds (gunicorn quotes a header line with no colon,
and what follows a raw space inside a request line).
"""

from __future__ import annotations

import importlib.util
import io
import logging
import logging.config
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.conf import settings

CONFIG = Path(settings.BASE_DIR) / "gunicorn.conf.py"
# gunicorn's own format for this logger (glogging.py, error_fmt).
ERROR_FORMAT = "%(asctime)s [%(process)d] [%(levelname)s] %(message)s"
MARKER = "zainabmarker7731"


def load_config(path: Path = CONFIG):
    """As gunicorn loads its config file (app/base.py, get_config_from_filename)."""
    spec = importlib.util.spec_from_file_location("__config__", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def error_log():
    """The real config file loaded, and the "gunicorn.error" logger printing to
    a buffer in gunicorn's format. The logger is put back as it was."""
    logger = logging.getLogger("gunicorn.error")
    before = (list(logger.filters), list(logger.handlers), logger.propagate, logger.level)
    config = load_config()
    buffer = io.StringIO()
    handler = logging.StreamHandler(buffer)
    handler.setFormatter(logging.Formatter(ERROR_FORMAT))
    logger.handlers[:] = [handler]
    logger.propagate = False  # as gunicorn sets it
    logger.setLevel(logging.INFO)
    try:
        yield SimpleNamespace(logger=logger, config=config, text=buffer.getvalue)
    finally:
        logger.filters[:] = before[0]
        logger.handlers[:] = before[1]
        logger.propagate = before[2]
        logger.setLevel(before[3])


def fail(logger: logging.Logger, template: str, *args: object) -> None:
    """gunicorn's own call in ``handle_error``, inside the abort it follows: a
    worker that passed the timeout gets ``sys.exit(1)`` in the request's frame."""
    try:
        raise SystemExit(1)
    except SystemExit:
        logger.exception(template, *args)


# ── the access log ───────────────────────────────────────────────────────────


def test_the_access_log_prints_the_path_and_nothing_that_can_hold_a_query_string():
    """``%(r)s`` is the request line, ``%(q)s`` the query string, ``%(f)s`` the
    referer (an address of the portal, with its own query string), and
    ``%({name}i)s`` any request header."""
    config = load_config()

    atoms = set(re.findall(r"%\((.+?)\)s", config.access_log_format))

    assert "U" in atoms
    assert atoms <= {"h", "t", "m", "U", "s", "b", "M"}
    assert config.accesslog == "-"
    assert config.errorlog == "-"


# ── the error log: gunicorn's own lines ──────────────────────────────────────

ADDRESSES = [
    (f"/api/patients/?search={MARKER}", "/api/patients/"),
    (f"/api/patients/?search={MARKER}&page=2", "/api/patients/"),
    (f"/api/patients/?page=2&search={MARKER}", "/api/patients/"),
    # An apostrophe and a double quote are legal in a query string.
    (f"/api/patients/?search=O'{MARKER}", "/api/patients/"),
    (f'/api/patients/?search="{MARKER}"', "/api/patients/"),
    # gunicorn splits the request line on spaces only: a tab stays in the address.
    (f"/api/patients/?search=a\t{MARKER}", "/api/patients/"),
    (f"/api/patients/?search=a%20{MARKER}", "/api/patients/"),
    (f"/api/patients/?next=/api/staff/?search={MARKER}", "/api/patients/"),
    (f"/api/patients/?{MARKER}", "/api/patients/"),
    (f"/api/patients/?search=a#{MARKER}", "/api/patients/"),
    (f"/?{MARKER}", "/"),
    # absolute form, which gunicorn accepts as well
    (f"http://api.example.test/api/patients/?search={MARKER}", "http://api.example.test/api/patients/"),
    (f"http://api.example.test/api/patients/?search=a\t{MARKER}", "http://api.example.test/api/patients/"),
]


@pytest.mark.parametrize(("address", "path"), ADDRESSES)
def test_a_request_gunicorn_failed_on_is_named_by_its_path(error_log, address, path):
    fail(error_log.logger, "Error handling request %s %s", "GET", address)

    text = error_log.text()
    first_line = text.splitlines()[0]
    assert first_line.endswith(f"[ERROR] Error handling request GET {path}")
    assert MARKER not in text
    # The traceback gunicorn prints under the line is kept.
    assert "SystemExit: 1" in text


def test_the_older_line_without_the_method_is_covered_too(error_log):
    fail(error_log.logger, "Error handling request %s", f"/api/patients/?search={MARKER}")

    text = error_log.text()
    assert text.splitlines()[0].endswith("[ERROR] Error handling request /api/patients/")
    assert MARKER not in text


@pytest.mark.parametrize(
    "request_line",
    [
        # no HTTP version: gunicorn refuses the line and quotes all of it
        f"GET /api/patients/?search={MARKER}",
        f"GET /api/patients/?search={MARKER}&page=2",
        # the words in a later pair: the cut runs to the end of the address, not to the first "&"
        f"GET /api/patients/?page=2&search={MARKER}",
        f"GET /api/patients/?page=2;search={MARKER}",
        f"GET  /api/patients/?search={MARKER} HTTP/1.1",
        # an apostrophe in the query string: the pattern must not stop at a quote
        f"GET /api/patients/?search=O'{MARKER}",
        f'GET /api/patients/?search="{MARKER}"',
        # the address alone (gunicorn raises this one with ``self.uri``)
        f"/api/patients/?search={MARKER}",
    ],
)
def test_a_request_line_gunicorn_refuses_is_quoted_without_its_query_string(error_log, request_line):
    """gunicorn builds this line itself and passes no arguments (workers/base.py:
    ``msg.format(ip=..., error=str(exc))``), so the whole text is searched."""
    error = f"Invalid HTTP request line: {request_line!r}"  # gunicorn's own wording (http/errors.py)

    error_log.logger.warning(f"Invalid request from ip=203.0.113.9: {error}")

    text = error_log.text()
    assert "[WARNING] Invalid request from ip=203.0.113.9: Invalid HTTP request line: " in text
    assert "/api/patients/" in text
    assert MARKER not in text
    assert "search" not in text


def test_arguments_given_by_name_are_checked_as_well(error_log):
    error_log.logger.error(
        "Error handling request %(method)s %(address)s",
        {"method": "GET", "address": f"/api/patients/?search=a\t{MARKER}"},
    )

    text = error_log.text()
    assert text.rstrip().endswith("[ERROR] Error handling request GET /api/patients/")
    assert MARKER not in text


# ── the error log: every other line is left alone ────────────────────────────


@pytest.mark.parametrize(
    ("template", "args", "printed"),
    [
        ("Starting gunicorn %s", ("26.2.0",), "Starting gunicorn 26.2.0"),
        ("Listening at: %s (%s)", ("http://0.0.0.0:8000", 7), "Listening at: http://0.0.0.0:8000 (7)"),
        ("Booting worker with pid: %s", (41,), "Booting worker with pid: 41"),
        ("WORKER TIMEOUT (pid:%s)", (41,), "WORKER TIMEOUT (pid:41)"),
        (
            "Worker (pid:%s) was sent %s! Perhaps out of memory?",
            (41, "SIGKILL"),
            "Worker (pid:41) was sent SIGKILL! Perhaps out of memory?",
        ),
        ("Worker exiting (pid: %s)", (41,), "Worker exiting (pid: 41)"),
        # no arguments: a per-cent sign in the text is not a placeholder
        ("Memory at 100% of the limit?", (), "Memory at 100% of the limit?"),
        ("Why did %s stop?", ("the worker",), "Why did the worker stop?"),
        # a path with no query string is printed whole
        (
            "Error handling request %s %s",
            ("GET", "/api/patients/3f2a/"),
            "Error handling request GET /api/patients/3f2a/",
        ),
    ],
)
def test_a_line_with_no_query_string_is_printed_as_gunicorn_wrote_it(error_log, template, args, printed):
    error_log.logger.info(template, *args)

    assert error_log.text().rstrip().endswith(f"[INFO] {printed}")


def test_a_line_whose_arguments_do_not_fit_is_printed_without_them(error_log, capsys):
    """Left to ``logging``, such a record prints "--- Logging error ---" with
    the arguments, the address among them, on stderr."""
    error_log.logger.error("Error handling request %s", "GET", f"/api/patients/?search={MARKER}")

    text = error_log.text()
    assert text.rstrip().endswith("[ERROR] Error handling request %s")
    assert MARKER not in text
    captured = capsys.readouterr()
    assert MARKER not in captured.err
    assert "Logging error" not in captured.err


def test_a_record_the_filter_cannot_read_is_replaced_never_dropped_and_never_raises(error_log):
    class Unreadable:
        def __str__(self) -> str:
            raise ValueError(f"/api/patients/?search={MARKER}")

    error_log.logger.error(Unreadable())

    text = error_log.text()
    assert text.rstrip().endswith(
        "[ERROR] gunicorn error-log line withheld: it could not be checked for a query string"
    )
    assert MARKER not in text


# ── the filter is where gunicorn's lines pass ────────────────────────────────


def _path_only_filters(logger: logging.Logger) -> list:
    return [f for f in logger.filters if type(f).__name__ == "PathOnly"]


def test_loading_the_config_file_attaches_the_filter_once_however_often_it_is_loaded(error_log):
    assert len(_path_only_filters(error_log.logger)) == 1

    load_config()
    load_config()

    assert len(_path_only_filters(error_log.logger)) == 1


def test_the_filter_stays_when_django_applies_its_logging(error_log):
    """A worker applies LOGGING after gunicorn forked it. gunicorn's own setup
    is exercised by the real server below."""
    logging.config.dictConfig(settings.LOGGING)

    assert len(_path_only_filters(logging.getLogger("gunicorn.error"))) == 1
    fail(error_log.logger, "Error handling request %s %s", "GET", f"/api/patients/?search={MARKER}")
    assert MARKER not in error_log.text()


# ── the real gunicorn ────────────────────────────────────────────────────────

APPLICATION = """
import time


def app(environ, start_response):
    if environ["PATH_INFO"] == "/api/fine/":
        start_response("200 OK", [("Content-Length", "0")])
        return []
    if environ["PATH_INFO"].startswith("/api/slow/"):
        time.sleep(300)  # past the timeout: gunicorn aborts the worker inside this request
    raise RuntimeError("an error that escapes the application")
"""

# The same log settings as the real file, without the filter.
UNFILTERED = """
accesslog = "-"
errorlog = "-"
access_log_format = '%(h)s %(t)s "%(m)s %(U)s" %(s)s %(b)s %(M)sms'
"""

TIMEOUT_SECONDS = 5

needs_gunicorn = pytest.mark.skipif(
    sys.platform == "win32", reason="gunicorn does not run on Windows; the CI job is Linux"
)


def printed_by_gunicorn(config: Path | None, requests: list[bytes], *options: str) -> str:
    """Start gunicorn with ``config`` (None: the settings above, no filter),
    send each raw request to it over a Unix socket and wait for its answer, stop
    it, and return everything it printed: access log and error log."""
    if sys.platform == "win32":  # an if, not an assert: mypy follows it
        raise AssertionError("gunicorn does not run on Windows")
    # A short folder of its own: a Unix socket's path is limited to about 100 characters.
    folder = Path(tempfile.mkdtemp(prefix="mcg"))
    try:
        (folder / "failing_app.py").write_text(APPLICATION, encoding="utf-8")
        if config is None:
            config = folder / "unfiltered.conf.py"
            config.write_text(UNFILTERED, encoding="utf-8")
        address = folder / "g.sock"
        printed = folder / "printed.log"
        environment = {key: value for key, value in os.environ.items() if key != "GUNICORN_CMD_ARGS"}
        with printed.open("wb") as sink:
            server = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "gunicorn",
                    "--config",
                    str(config),
                    "--bind",
                    f"unix:{address}",
                    "--workers",
                    "1",
                    "--timeout",
                    str(TIMEOUT_SECONDS),
                    "--chdir",
                    str(folder),
                    # gunicorn's control socket would otherwise be made in the home folder
                    "--no-control-socket",
                    *options,
                    "failing_app:app",
                ],
                stdout=sink,
                stderr=subprocess.STDOUT,
                env=environment,
                cwd=folder,
            )
            try:
                for raw in requests:
                    _exchange(server, address, raw, printed)
            finally:
                server.terminate()
                try:
                    server.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=30)
        return printed.read_text(encoding="utf-8", errors="replace")
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _exchange(server: subprocess.Popen, address: Path, raw: bytes, printed: Path) -> bytes:
    """Send one request and read the answer to its end. Waits for the server to
    be listening first: the socket's file appears a moment before it accepts."""
    if sys.platform == "win32":  # an if, not an assert: mypy follows it
        raise AssertionError("gunicorn does not run on Windows")
    deadline = time.monotonic() + 60
    while True:
        assert server.poll() is None, "gunicorn stopped: " + printed.read_text(encoding="utf-8", errors="replace")
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            client.settimeout(60)
            client.connect(str(address))
        except FileNotFoundError, ConnectionRefusedError:
            client.close()
            assert time.monotonic() < deadline, "gunicorn did not start listening"
            time.sleep(0.1)
            continue
        with client:
            client.sendall(raw)
            answer = b""
            while chunk := client.recv(4096):
                answer += chunk
            return answer


def _requests(marker: str) -> list[bytes]:
    return [
        # answered normally: its access line has the path (gunicorn writes "None"
        # there for a request that failed outside the application)
        f"GET /api/fine/?search={marker} HTTP/1.1\r\nHost: api.example.test\r\n\r\n".encode(),
        # an error that escapes the application
        f"GET /api/patients/?search={marker}&page=2 HTTP/1.1\r\nHost: api.example.test\r\n\r\n".encode(),
        # a request line gunicorn refuses (no HTTP version)
        f"GET /api/staff/?search={marker}\r\n\r\n".encode(),
    ]


@needs_gunicorn
def test_the_real_gunicorn_prints_no_query_string_in_either_log():
    slow = f"GET /api/slow/?search={MARKER} HTTP/1.1\r\nHost: api.example.test\r\n\r\n".encode()

    # Only a sync worker is aborted inside a request (gunicorn runs "sync" as gthread unless threads is 1).
    printed = printed_by_gunicorn(CONFIG, [*_requests(MARKER), slow], "--worker-class", "sync", "--threads", "1")

    # Each failure was logged, by its path.
    assert "[ERROR] Error handling request GET /api/patients/\n" in printed
    assert "RuntimeError: an error that escapes the application" in printed
    assert "[WARNING] Invalid request from ip=" in printed
    assert "Invalid HTTP request line: " in printed
    # The third request really passed the timeout and was aborted inside the application.
    assert "WORKER TIMEOUT" in printed
    assert "[ERROR] Error handling request GET /api/slow/\n" in printed
    assert "SystemExit: 1" in printed
    # The access log has the path-only lines too.
    assert '"GET /api/fine/" 200' in printed
    assert MARKER not in printed
    assert "search" not in printed


@needs_gunicorn
def test_the_configured_worker_prints_no_query_string_either():
    printed = printed_by_gunicorn(CONFIG, _requests(MARKER))

    assert "Using worker: gthread" in printed
    assert "[ERROR] Error handling request GET /api/patients/\n" in printed
    assert "Invalid HTTP request line: " in printed
    assert MARKER not in printed


@needs_gunicorn
def test_without_the_filter_the_real_gunicorn_prints_the_search_words():
    """The control: the same server and requests with the same access-log
    format and no filter. If this stops failing the way it does, gunicorn has
    changed what it prints and the test above proves nothing: read its new
    lines (workers/base.py, ``handle_error``)."""
    lines = printed_by_gunicorn(None, _requests(MARKER)).splitlines()

    assert any("Error handling request" in line and f"/api/patients/?search={MARKER}" in line for line in lines)
    assert any("Invalid request from ip=" in line and f"/api/staff/?search={MARKER}" in line for line in lines)
    # Only the error log: the access log's format already prints the path alone.
    access = [line for line in lines if '"GET /api/fine/' in line]
    assert access
    assert not any(MARKER in line for line in access)
