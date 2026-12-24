"""What the project's logging never prints (24 Dec 2026).

A log line leaves the database's protections behind: it is shipped to the
platform's log viewer and kept for weeks. Three things reached it that the
"path only" rule did not cover, each through a logger that is not ours:

- httpx prints every outbound call's full URL (FatSecret's search words are in
  the query string, OSRM's coordinates in the path);
- Django's own loggers pass the request object as an extra, and its text form
  is the full path with the query string;
- an error's text carries what Postgres quotes below its first line --
  ``DETAIL`` (the row's values), ``LINE n:`` (an excerpt of the statement, its
  parameters written in as literals): in the message, in the traceback and, on
  a Celery failure line, in its ``data`` extra as well.

Every test reads the lines the real LOGGING setting writes: its loggers, their
levels, the console handler and the JSON formatter.
"""

from __future__ import annotations

import io
import json
import logging
import logging.config
import socket
import time
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from django.conf import settings
from django.db import IntegrityError, ProgrammingError, connection, transaction
from django.http import HttpResponseForbidden
from django.test import Client, RequestFactory
from django.urls import reverse
from django.utils.log import log_response

from momcare_platform.core.common import heartbeat
from momcare_platform.core.common.tasks import heartbeat_task
from momcare_platform.core.users.models import User

MARKER = "zainabmarker7731"
ADDRESS = f"{MARKER}@example.test"


@pytest.fixture
def printed():
    """LOGGING applied as a process applies it, with the console handler
    writing to a buffer; call the fixture to read the lines so far."""
    logging.config.dictConfig(settings.LOGGING)
    console = logging.getLogger("django").handlers[0]
    assert isinstance(console, logging.StreamHandler)
    assert logging.getLogger().handlers == [console]
    buffer = io.StringIO()
    stream = console.stream
    console.setStream(buffer)
    try:
        yield lambda: [json.loads(line) for line in buffer.getvalue().splitlines()]
    finally:
        console.setStream(stream)


# -- outbound URLs ----------------------------------------------------------


def test_an_outbound_call_prints_no_url(printed):
    """The same client code ``httpx.get`` runs: it logs "HTTP Request: GET
    <full URL>" at INFO once the answer is in."""
    seen = []

    def answer(request):
        seen.append(str(request.url))
        return httpx.Response(200, json={})

    with httpx.Client(transport=httpx.MockTransport(answer)) as client:
        client.get("https://food.example.test/server.api", params={"search_expression": MARKER})
        client.get(f"https://route.example.test/route/v1/driving/{MARKER};74.35,31.52", params={"overview": "false"})
    logging.getLogger("httpx").warning("still shown")

    assert len(seen) == 2 and all(MARKER in url for url in seen)
    lines = printed()
    assert MARKER not in json.dumps(lines)
    # A warning from the library is not hidden, so the buffer does see httpx.
    assert [line["message"] for line in lines if line["logger"] == "httpx"] == ["still shown"]


@pytest.mark.parametrize("name", ["httpx", "httpcore.connection", "httpcore.http11"])
def test_the_http_libraries_print_nothing_at_info(printed, name):
    logging.getLogger(name).info("HTTP Request: GET https://food.example.test/?search_expression=%s", MARKER)
    logging.getLogger(name).warning("pool timeout")

    assert [line["message"] for line in printed()] == ["pool timeout"]


# -- the request extra ------------------------------------------------------


def test_a_request_extra_prints_the_path_without_its_query_string(printed):
    """Django's own call: ``log_response`` passes ``request`` and
    ``status_code`` as extras (CSRF refusals, 5xx, suspicious operations)."""
    request = RequestFactory().post(
        f"/api/patients/?search={MARKER}",
        data={"first_name": MARKER},
        HTTP_AUTHORIZATION=f"Bearer {MARKER}",
    )
    request.COOKIES["momcare_refresh"] = MARKER

    log_response(
        "Forbidden (%s): %s",
        "CSRF cookie not set.",
        request.path,
        response=HttpResponseForbidden(),
        request=request,
        logger=logging.getLogger("django.security.csrf"),
    )

    [line] = [line for line in printed() if line["logger"] == "django.security.csrf"]
    text = json.dumps(line)
    assert MARKER not in text
    assert "?" not in text
    assert "request" not in line
    assert (line["method"], line["path"], line["status_code"]) == ("POST", "/api/patients/", 403)
    # The contract of the formatter's field order still holds.
    assert list(line)[:2] == ["timestamp", "level"]
    assert list(line).index("message") < list(line).index("status_code")


@pytest.mark.django_db
def test_a_refused_probe_prints_no_query_string(printed):
    """The line seen in production: a scanner's POST with no CSRF cookie,
    refused by Django's middleware and logged by ``django.security.csrf``."""
    login = reverse("admin:login")
    response = Client(enforce_csrf_checks=True).post(f"{login}?next={MARKER}", data={"username": MARKER})

    assert response.status_code == 403
    lines = printed()
    [refusal] = [line for line in lines if line["logger"] == "django.security.csrf"]
    assert MARKER not in json.dumps(lines)
    assert "?" not in json.dumps(refusal)
    assert (refusal["method"], refusal["path"], refusal["status_code"]) == ("POST", login, 403)


@pytest.mark.parametrize("request_first", [True, False])
def test_a_callers_own_path_field_is_kept(printed, request_first):
    """The access log names ``method`` and ``path`` itself; a request passed
    beside them never replaces what the caller wrote, in either order."""
    request = RequestFactory().get(f"/api/patients/?search={MARKER}")
    own = {"path": "/api/v1/patients/", "status_code": 200}
    extra = {"request": request, **own} if request_first else {**own, "request": request}

    logging.getLogger("momcare_platform.core.common.middleware").info("access", extra=extra)

    [line] = printed()
    assert line["path"] == "/api/v1/patients/"
    assert line["method"] == "GET"
    assert MARKER not in json.dumps(line)


def test_a_path_that_holds_a_query_string_is_cut(printed):
    """Not a Django request: some other object that calls its whole address
    ``path``. The rule is the field's, whatever the object."""
    other = SimpleNamespace(method="GET", path=f"/api/patients/?search={MARKER}", GET={"search": MARKER})

    logging.getLogger("momcare_platform.core.common.middleware").info("line", extra={"request": other})

    [line] = printed()
    assert (line["method"], line["path"]) == ("GET", "/api/patients/")
    assert MARKER not in json.dumps(line)


def test_the_development_servers_socket_prints_nothing(printed):
    """``django.server`` passes its socket under the same name; its text form
    holds the caller's address."""
    with socket.socket() as connection:
        logging.getLogger("django.server").info(
            '"GET /health/ HTTP/1.1" 200 2', extra={"request": connection, "status_code": 200}
        )

    [line] = printed()
    assert "request" not in line
    assert "socket.socket" not in json.dumps(line) and "fd=" not in json.dumps(line)
    assert line["status_code"] == 200
    assert "method" not in line and "path" not in line


def test_a_path_field_never_holds_a_query_string(printed):
    """The access log passes ``request.path``, but the rule is the field's:
    it does not rest on what the caller chose to pass."""
    logging.getLogger("momcare_platform.core.common.middleware").info(
        "access", extra={"method": "GET", "path": f"/api/patients/?search={MARKER}", "status": 200}
    )

    [line] = printed()
    assert (line["method"], line["path"], line["status"]) == ("GET", "/api/patients/", 200)
    assert MARKER not in json.dumps(line)


def test_a_request_that_cannot_be_read_still_prints_the_line(printed):
    """Someone else's object under that name: a failure inside the formatter
    would lose the whole line."""

    class Broken:
        method = "GET"

        @property
        def path(self):
            raise RuntimeError("not read yet")

    logging.getLogger("momcare_platform.core.common.middleware").info(
        "line", extra={"request": Broken(), "status_code": 500}
    )

    [line] = printed()
    assert (line["message"], line["method"], line["status_code"]) == ("line", "GET", 500)
    assert "path" not in line and "request" not in line


@pytest.mark.parametrize("value", [None, f"/api/patients/?search={MARKER}", {"GET": {"search": MARKER}}])
def test_anything_else_called_request_is_dropped(printed, value):
    logging.getLogger("momcare_platform.core.common.middleware").info("line", extra={"request": value})

    [line] = printed()
    assert "request" not in line
    assert MARKER not in json.dumps(line)


# -- Postgres DETAIL ----------------------------------------------------------


def _duplicate_address():
    """A real unique violation: Postgres quotes the address in its DETAIL."""
    with transaction.atomic():
        User.objects.create_user(email=ADDRESS, password="Str0ng!Passw0rd")
        User.objects.create_user(email=ADDRESS, password="Str0ng!Passw0rd")


def _statement_with_a_literal():
    """A real error with a position in the statement: what a worker older than
    the schema gets. Django writes the parameters into the statement, so the
    excerpt Postgres prints (``LINE 1: ...``) quotes them."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("UPDATE users_user SET first_name = %s, no_such_column = %s WHERE id IS NULL", [MARKER, 1])


@pytest.mark.django_db
def test_a_real_unique_violation_is_logged_without_its_values(printed):
    with pytest.raises(IntegrityError) as raised:
        _duplicate_address()
    # The premise: the database did quote the address.
    assert "DETAIL:" in str(raised.value) and ADDRESS in str(raised.value)

    logging.getLogger("momcare_platform.core.common.tasks").error(
        "Could not save the account: %s", raised.value, exc_info=raised.value
    )

    [line] = printed()
    assert MARKER not in line["message"]
    assert MARKER not in line["exc_info"]
    # Still enough to find the fault: the constraint, both exceptions of the
    # chain (the driver's, then Django's) and the frames of each.
    assert "violates unique constraint" in line["message"]
    assert line["message"].endswith("[detail removed]")
    assert line["exc_info"].count("violates unique constraint") == 2
    assert line["exc_info"].count("[detail removed]") == 2
    assert "The above exception was the direct cause of the following exception" in line["exc_info"]
    assert "UniqueViolation" in line["exc_info"]
    assert line["exc_info"].rstrip().endswith("[detail removed]")
    assert "django.db.utils.IntegrityError" in line["exc_info"]
    assert line["exc_info"].count("Traceback (most recent call last):") == 2
    assert "in _duplicate_address" in line["exc_info"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("fail", "first_line", "error"),
    [
        (_duplicate_address, "violates unique constraint", "IntegrityError"),
        (
            _statement_with_a_literal,
            'column "no_such_column" of relation "users_user" does not exist',
            "ProgrammingError",
        ),
    ],
)
def test_a_failed_task_prints_no_row_values(printed, fail, first_line, error):
    """Celery's own failure line (``celery.app.trace``): the exception's text
    is in the message as a repr, in ``exc_info``, and twice more inside the
    ``data`` extra (``exc`` and ``traceback``)."""
    with patch.object(heartbeat, "beat", side_effect=lambda *_: fail()):
        heartbeat_task.apply(throw=False)

    [line] = [line for line in printed() if line["logger"] == "celery.app.trace"]
    assert line["level"] == "ERROR"
    assert line["message"].startswith("Task common.heartbeat[")
    assert MARKER not in line["message"]
    assert MARKER not in line["exc_info"]
    assert MARKER not in line["data"]["exc"]
    assert MARKER not in line["data"]["traceback"]
    assert MARKER not in json.dumps(line)
    for text in (line["message"], line["exc_info"], line["data"]["exc"], line["data"]["traceback"]):
        assert first_line in text
        assert "[detail removed]" in text
    # The frames after the first cut are still there.
    assert f"django.db.utils.{error}" in line["data"]["traceback"]
    assert line["data"]["name"] == "common.heartbeat"


def test_a_detail_that_runs_over_several_lines_is_removed_whole(printed):
    """ "Failing row contains (...)" quotes the whole row, and a note in it has
    line breaks of its own: cutting at the end of the DETAIL line would print
    the rest of the note."""
    error = (
        'new row for relation "clinical_notes_monitoringnote" violates check constraint "note_not_blank"\n'
        "DETAIL:  Failing row contains (4f0c1f8e, Seen at home.\n"
        f"{MARKER} said she had a headache.\n"
        "Review on Friday., 2026-12-24)."
    )
    traceback_text = (
        "Traceback (most recent call last):\n"
        '  File "services.py", line 10, in save_note\n'
        "    cursor.execute(sql, params)\n"
        f"psycopg.errors.CheckViolation: {error}\n"
        "\n"
        "The above exception was the direct cause of the following exception:\n"
        "\n"
        "Traceback (most recent call last):\n"
        '  File "views.py", line 20, in post\n'
        "    save_note(note)\n"
        f"django.db.utils.IntegrityError: {error}\n"
    )

    logging.getLogger("momcare_platform.core.common.tasks").error(
        "Could not save the note: %s", error, extra={"failure": {"reason": IntegrityError(error), "steps": [error]}}
    )
    logging.getLogger("momcare_platform.core.common.tasks").error("Could not save", extra={"trace": traceback_text})

    first, second = printed()
    assert MARKER not in json.dumps([first, second])
    assert "headache" not in json.dumps([first, second]) and "Friday" not in json.dumps([first, second])
    assert first["message"] == (
        'Could not save the note: new row for relation "clinical_notes_monitoringnote" '
        'violates check constraint "note_not_blank" [detail removed]'
    )
    assert first["failure"]["reason"].startswith("IntegrityError: new row for relation")
    assert first["failure"]["steps"][0].endswith('"note_not_blank" [detail removed]')
    # Each exception of the chain keeps its first line and its frames.
    assert second["trace"].count('violates check constraint "note_not_blank" [detail removed]') == 2
    assert "in save_note" in second["trace"] and "in post" in second["trace"]
    assert "The above exception was the direct cause of the following exception:" in second["trace"]


# -- the rest of a Postgres error ---------------------------------------------


@pytest.mark.django_db
def test_a_statement_excerpt_is_logged_without_its_values(printed):
    with pytest.raises(ProgrammingError) as raised:
        _statement_with_a_literal()
    # The premise: no DETAIL at all, and the excerpt did quote the value.
    text = str(raised.value)
    assert "\nLINE 1:" in text and MARKER in text and "DETAIL:" not in text

    log = logging.getLogger("momcare_platform.core.common.tasks")
    log.error("Could not save: %s", raised.value, exc_info=raised.value)
    # Celery's failure line prints the exception as a repr: the line break is
    # a backslash and an "n" there.
    log.error("Task failed: %r", raised.value)

    plain, as_repr = printed()
    assert MARKER not in json.dumps([plain, as_repr])
    first_line = 'column "no_such_column" of relation "users_user" does not exist [detail removed]'
    assert plain["message"] == f"Could not save: {first_line}"
    assert plain["exc_info"].count(first_line) == 2
    assert plain["exc_info"].count("Traceback (most recent call last):") == 2
    assert "UndefinedColumn" in plain["exc_info"]
    assert "django.db.utils.ProgrammingError" in plain["exc_info"]
    assert "in _statement_with_a_literal" in plain["exc_info"]
    assert "\\nLINE 1:" in repr(raised.value)
    assert as_repr["message"].startswith("Task failed: ProgrammingError(")
    assert as_repr["message"].endswith(first_line)


@pytest.mark.parametrize("line_break", ["\n", "\\n"])
@pytest.mark.parametrize("label", ["LINE 3:", "DETAIL: ", "HINT: ", "QUERY: ", "CONTEXT: "])
def test_nothing_below_an_errors_first_line_is_printed(printed, label, line_break):
    """libpq's layout: the first line, then LINE n:, DETAIL, HINT, QUERY and
    CONTEXT, and each can quote a value without a DETAIL before it (COPY's
    CONTEXT names the row's field)."""
    error = f'invalid input value for enum status{line_break}{label} COPY patients, column name: "{MARKER}"'

    logging.getLogger("momcare_platform.core.common.tasks").error(
        "Import failed: %s", error, extra={"data": {"exc": error}}
    )

    [line] = printed()
    assert MARKER not in json.dumps(line)
    assert line["message"] == "Import failed: invalid input value for enum status [detail removed]"
    assert line["data"]["exc"] == "invalid input value for enum status [detail removed]"


@pytest.mark.parametrize(
    "pasted",
    [
        'Traceback (most recent call last):\n  File "app.py", line 1, in save',
        "\n\nDuring handling of the above exception, another exception occurred:\n",
        "\n\nThe above exception was the direct cause of the following exception:\n",
    ],
)
def test_a_value_that_reads_like_a_traceback_does_not_end_the_cut(printed, pasted):
    """The quoted value can itself hold what Python prints between two
    exceptions (an error pasted into a note). A text that is not a traceback
    is cut to its end, whatever it holds."""
    error = (
        'duplicate key value violates unique constraint "support_note_key"\n'
        f"DETAIL:  Key (note)=(my error was: {pasted}\n{MARKER} 0300-1234567) already exists."
    )

    logging.getLogger("momcare_platform.core.common.tasks").error(
        "Could not save: %s", error, extra={"data": {"exc": error}}
    )

    [line] = printed()
    assert MARKER not in json.dumps(line)
    assert line["message"] == (
        'Could not save: duplicate key value violates unique constraint "support_note_key" [detail removed]'
    )
    assert line["data"]["exc"].endswith('"support_note_key" [detail removed]')


def test_a_traceback_pasted_into_a_row_does_not_end_the_cut_inside_a_traceback(printed):
    """Inside a traceback only Python's own sentence between two exceptions
    starts the next one: a "Traceback (most recent call last):" line in the
    quoted row does not."""
    error = (
        'new row for relation "support_supportmessage" violates check constraint "body_len"\n'
        "DETAIL:  Failing row contains (4f0c1f8e, I got this error:\n"
        "Traceback (most recent call last):\n"
        f'  File "app.py", line 1, in save {MARKER}, 2026-12-24).'
    )
    trace = (
        "Traceback (most recent call last):\n"
        '  File "services.py", line 10, in save_message\n'
        "    cursor.execute(sql, params)\n"
        f"psycopg.errors.CheckViolation: {error}\n"
        "\n"
        "The above exception was the direct cause of the following exception:\n"
        "\n"
        "Traceback (most recent call last):\n"
        '  File "views.py", line 20, in post\n'
        "    save_message(message)\n"
        f"django.db.utils.IntegrityError: {error}\n"
    )

    logging.getLogger("momcare_platform.core.common.tasks").error("Could not save", extra={"trace": trace})

    [line] = printed()
    assert MARKER not in line["trace"]
    assert line["trace"].count('violates check constraint "body_len" [detail removed]') == 2
    assert "in save_message" in line["trace"] and "in post" in line["trace"]
    assert "django.db.utils.IntegrityError" in line["trace"]


def test_a_long_run_of_line_breaks_does_not_hold_the_log(printed):
    """The pattern that finds the next exception once began with a run of any
    white space: on two runs of 20,000 line breaks it searched for many
    seconds, inside the handler's lock, where every other log call of the
    process waits. It now takes milliseconds."""
    breaks = "\n" * 20_000
    trace = f"Traceback (most recent call last):\nx: failed\nDETAIL:  Key (note)=(a{breaks}b{breaks}c)."

    started = time.perf_counter()
    logging.getLogger("momcare_platform.core.common.tasks").error("Could not save", extra={"trace": trace})
    spent = time.perf_counter() - started

    [line] = printed()
    assert line["trace"] == "Traceback (most recent call last):\nx: failed [detail removed]"
    assert spent < 2, f"{spent:.1f} s to format one line"


def test_an_extra_too_deep_to_walk_does_not_fail_the_code_that_logged(printed):
    """A RecursionError inside the formatter is the one error the handler lets
    through to the caller, so the walk stops at a fixed depth."""
    deep: list = []
    inner = deep
    for _ in range(1500):
        inner.append([])
        inner = inner[0]
    itself: dict = {}
    itself["again"] = itself
    log = logging.getLogger("momcare_platform.core.common.tasks")

    log.info("deep", extra={"levels": deep})
    # The JSON encoder refuses this one, as it always did; logging then drops
    # the line and (unless told not to) reports that on stderr.
    with patch.object(logging, "raiseExceptions", new=False):
        log.info("holds itself", extra={"again": itself})
    log.info("after")

    assert [line["message"] for line in printed() if line["message"] != "holds itself"] == ["deep", "after"]


def test_a_line_without_a_detail_is_printed_as_it_was(printed):
    logging.getLogger("momcare_platform.core.common.tasks").warning(
        "IntegrityError mapped to 409",
        extra={
            "view": "PatientViewSet",
            "counts": {"rows": 3},
            "ids": (1, 2),
            # The labels start a cut only at the start of a line.
            "note": "No HINT: or CONTEXT: here, and LINE 3: is in the middle of a line",
        },
    )

    [line] = printed()
    assert line["message"] == "IntegrityError mapped to 409"
    assert (line["view"], line["counts"], line["ids"]) == ("PatientViewSet", {"rows": 3}, [1, 2])
    assert line["note"] == "No HINT: or CONTEXT: here, and LINE 3: is in the middle of a line"
