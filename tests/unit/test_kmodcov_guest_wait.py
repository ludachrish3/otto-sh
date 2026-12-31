"""The boot wait of a kmodcov guest, run as the script test1 runs, against local listeners."""

import contextlib
import socket
import subprocess
import sys
import threading
import time

import pytest

from tests.e2e.cov import _kmodcov_guests as guests

# It runs this project's own scripts, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic


@contextlib.contextmanager
def _listener(greeting: bytes, *, after: float = 0.0):
    """A port that refuses until *after* seconds from now, then greets every caller.

    The socket is bound from the start and listens only later: a bound socket
    that does not listen refuses, and no other process can take the port meanwhile.
    """
    stop = threading.Event()
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        port = srv.getsockname()[1]

        def serve() -> None:
            if stop.wait(after):
                return
            srv.listen()
            srv.settimeout(0.1)
            while not stop.is_set():
                try:
                    conn, _ = srv.accept()
                except OSError:
                    continue
                with conn:
                    conn.sendall(greeting)

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            yield port
        finally:
            stop.set()
            thread.join()


@pytest.fixture
def active_unit(tmp_path, monkeypatch):
    """A ``systemctl`` on PATH that calls every unit active."""
    fake = tmp_path / "bin" / "systemctl"
    fake.parent.mkdir()
    fake.write_text("#!/bin/sh\necho active\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}:/usr/bin:/bin")


def _wait(budget: float, telnet: int, ssh: int) -> "list[str]":
    argv = [sys.executable, "-c", guests._WAIT_FOR_LOGIN, "127.0.0.1", "u"]
    argv += [str(budget), str(telnet), str(ssh)]
    out = subprocess.run(argv, capture_output=True, text=True, check=True, timeout=budget + 20)
    return out.stdout.split()


def test_a_guest_without_ssh_is_up_at_its_telnet_login(active_unit):
    with _listener(b"kg login: ") as telnet:
        assert _wait(10, telnet, 0)[0] == "LOGIN"


def test_a_guest_with_ssh_is_up_only_when_its_ssh_port_accepts(active_unit):
    start = time.monotonic()
    with _listener(b"kg login: ") as telnet, _listener(b"", after=5) as ssh:
        verdict = _wait(20, telnet, ssh)
        waited = time.monotonic() - start
    assert verdict[0] == "LOGIN"
    assert float(verdict[1]) < 4 < waited, "the login time is the telnet prompt's, not the wait's"


def test_an_ssh_port_that_never_accepts_is_named(active_unit):
    with _listener(b"kg login: ") as telnet, _listener(b"", after=60) as ssh:
        assert _wait(4, telnet, ssh)[0] == "NOSSH"


def test_the_session_asks_for_ssh_only_where_the_lab_entry_lists_it(monkeypatch):
    assert guests.ssh_port_of("kg617-64") == 22
    monkeypatch.setattr(guests, "host_data", lambda _g: {"valid_terms": ["telnet", "console"]})
    assert guests.ssh_port_of("kg617-64") == 0
