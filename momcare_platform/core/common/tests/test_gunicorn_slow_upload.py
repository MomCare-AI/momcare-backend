"""A photo that arrives slowly is received, and does not hold up everyone else.

With gunicorn's default sync worker a slow upload blocked a whole worker until
the timeout killed it (six meal photos on 22 Dec 2026). The real server is
started here with the real ``gunicorn.conf.py``; the same steps with a sync
worker must fail, which is what shows the test can.
"""

from __future__ import annotations

import os
import runpy
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
from django.conf import settings

CONFIG = Path(settings.BASE_DIR) / "gunicorn.conf.py"

APPLICATION = """
def app(environ, start_response):
    body = environ["wsgi.input"].read(int(environ.get("CONTENT_LENGTH") or 0))
    answer = b"received %d" % len(body)
    start_response("200 OK", [("Content-Length", str(len(answer)))])
    return [answer]
"""


def test_the_configured_workers_have_threads(monkeypatch):
    for name in ("GUNICORN_WORKER_CLASS", "GUNICORN_THREADS"):
        monkeypatch.delenv(name, raising=False)

    config = runpy.run_path(str(CONFIG))

    assert config["worker_class"] == "gthread"
    assert config["threads"] >= 2
    assert config["keepalive"] == 0


@pytest.mark.skipif(sys.platform == "win32", reason="gunicorn does not run on Windows; the CI job is Linux")
@pytest.mark.parametrize(("options", "received"), [([], True), (["--worker-class", "sync", "--threads", "1"], False)])
def test_an_upload_slower_than_the_timeout(options, received):
    # A short folder of its own: a Unix socket's path is limited to about 100 characters.
    folder = Path(tempfile.mkdtemp(prefix="mcu"))
    address = str(folder / "g.sock")
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GUNICORN_")}
    (folder / "reading_app.py").write_text(APPLICATION, encoding="utf-8")
    command = [sys.executable, "-m", "gunicorn", "--config", str(CONFIG), "--bind", f"unix:{address}"]
    command += ["--workers", "1", "--timeout", "2", "--chdir", str(folder), "--no-control-socket"]
    server = subprocess.Popen([*command, *options, "reading_app:app"], cwd=folder, env=environment)
    try:
        upload = _connect(address)
        with upload:
            upload.sendall(b"POST /photo HTTP/1.1\r\nHost: x\r\nContent-Length: 10\r\n\r\n01234")
            time.sleep(1)
            asked = time.monotonic()
            with _connect(address) as other:
                other.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
                assert b"received 0" in _answer(other)
            waited = time.monotonic() - asked
            # Past the timeout, with room for the arbiter's once-a-second look.
            time.sleep(4)
            try:
                upload.sendall(b"56789")
                answer = _answer(upload)
            except OSError:  # the killed worker's side is closed
                answer = b""
        assert (b"received 10" in answer) is received
        # The other request was answered while the photo was still arriving.
        assert (waited < 0.5) is received
    finally:
        server.terminate()
        try:
            server.wait(timeout=30)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=30)
        shutil.rmtree(folder, ignore_errors=True)


def _connect(address: str) -> socket.socket:
    if sys.platform == "win32":  # an if, not an assert: mypy follows it
        raise AssertionError("gunicorn does not run on Windows")
    deadline = time.monotonic() + 60
    while True:
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(30)
        try:
            client.connect(address)
        except FileNotFoundError, ConnectionRefusedError:
            client.close()
            assert time.monotonic() < deadline, "gunicorn did not start listening"
            time.sleep(0.1)
        else:
            return client


def _answer(client: socket.socket) -> bytes:
    answer = b""
    while chunk := client.recv(4096):
        answer += chunk
    return answer
