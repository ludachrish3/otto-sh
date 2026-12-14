"""The instrument that reads a ``login``'s terminal and ``session.log`` for otto's frame.

``tests/conformance/_login_capture.py`` judges what a child ``otto`` wrote,
against the ids ``tests/conformance/_login_child.py`` recorded for it, and
``tests/e2e/host/_pty_driver.py`` is what reads the child's terminal. These
pin each part with no host: a marker is found wherever and however it
arrives, the mint file is read safely while it is written, every byte read
reaches the capture, and the wrapper passes otto's exit code through.
"""

import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests._fixtures.paths import CHECKOUT_ROOT
from tests.conformance import _login_capture
from tests.conformance import test_frame_login_contract as _login_contract
from tests.conformance._frame_stimuli import NEVER_MINTED_ID
from tests.conformance._framing import (
    FIXED_TOKENS,
    Finding,
    add_child_findings,
    set_item_mark,
    take_child_findings,
)
from tests.conformance._login_capture import (
    SESSION_LOG,
    TERMINAL,
    LoginCapture,
    login_findings,
    read_mints,
    session_log_output,
)
from tests.conformance._mints import SIZING_ID, mint_mark
from tests.conformance._vocabulary import OTTO_SENTINEL_PREFIX
from tests.e2e._otto_subprocess import otto_subprocess_env, run_otto
from tests.e2e.host._pty_driver import InteractiveOttoSession

_ID = "a1b2c3d4e5f6"
_MARKER = f"{OTTO_SENTINEL_PREFIX}{_ID}_"
_BEGIN = f"{_MARKER}BEGIN__"


def _python(tmp_path: Path, script: str, chunks: "list[bytes]") -> InteractiveOttoSession:
    """A driver running *script* in Python on a pty, every chunk it reads appended to *chunks*."""
    return InteractiveOttoSession(
        [], xdir=tmp_path / "xdir", program=[sys.executable, "-c", script], tee=chunks.append
    )


def test_a_partly_written_last_line_is_not_an_id(tmp_path):
    mints = tmp_path / "mints"
    mints.write_text(f"{_ID}\n{SIZING_ID}\nb1b2b3")
    assert read_mints(mints) == [_ID]
    mints.write_text(f"{_ID}\n{SIZING_ID}\nb1b2b3b4b5b6\n")
    assert read_mints(mints) == [_ID, "b1b2b3b4b5b6"]


def test_a_mint_file_not_yet_written_holds_no_id(tmp_path):
    assert read_mints(tmp_path / "absent") == []


def test_a_marker_on_the_terminal_names_the_terminal():
    found = login_findings(f"$ echo\r\n{_BEGIN}\r\n".encode(), "", [_ID])
    assert [(f.place, f.marker) for f in found] == [(TERMINAL, _MARKER)]


def test_a_marker_in_the_session_log_names_the_session_log():
    found = login_findings(b"", f"line {_BEGIN}\n", [_ID])
    assert [(f.place, f.marker) for f in found] == [(SESSION_LOG, _MARKER)]


def test_a_marker_wrapped_in_colour_codes_is_found():
    coloured = f"\x1b[1;32m{OTTO_SENTINEL_PREFIX}\x1b[0m\x1b[31m{_ID}_BEGIN__\x1b[0m"
    found = login_findings(coloured.encode(), "", [_ID])
    assert [f.marker for f in found] == [_MARKER]


@pytest.mark.parametrize("wrap", [" \r", "\r\n", "\r\n  "], ids=["space cr", "crlf", "indent"])
def test_a_marker_the_terminal_wrapped_is_found(wrap):
    wrapped = f"$ {_BEGIN[:9]}{wrap}{_BEGIN[9:]}\r\n"
    found = login_findings(wrapped.encode(), "", [_ID])
    assert [(f.place, f.marker) for f in found] == [(TERMINAL, _MARKER)]


def test_a_marker_a_carriage_return_overwrote_is_still_found():
    found = login_findings(f"{_BEGIN}\r$ ".encode(), "", [_ID])
    assert [f.marker for f in found] == [_MARKER]


def test_text_built_from_an_id_never_minted_is_not_a_finding():
    lookalike = f"{OTTO_SENTINEL_PREFIX}{NEVER_MINTED_ID}_BEGIN__"
    assert login_findings(lookalike.encode(), lookalike, [_ID]) == []


def test_a_fixed_token_is_found_with_no_ids():
    token = FIXED_TOKENS[0]
    found = login_findings(f"{token}\r\n".encode(), f"{token}\n", [])
    assert [(f.place, f.marker) for f in found] == [(TERMINAL, token), (SESSION_LOG, token)]


def _gated(fifo: Path, first: str, second: str) -> str:
    """A script writing *first*, waiting until *fifo* is written to, then writing *second*."""
    return (
        "import os; "
        f"os.write(1, {first.encode()!r}); "
        f"open({str(fifo)!r}).read(); "
        f"os.write(1, {second.encode()!r})"
    )


def _release(fifo: Path) -> None:
    """Let a :func:`_gated` child write its second part."""
    with fifo.open("w") as gate:
        gate.write("go")


def test_a_marker_split_across_two_reads_is_found_in_the_whole_stream(tmp_path):
    fifo = tmp_path / "gate"
    os.mkfifo(fifo)
    first, second = _BEGIN[:9], _BEGIN[9:]
    chunks: "list[bytes]" = []
    with _python(tmp_path, _gated(fifo, first, second), chunks) as session:
        session.expect(first.encode(), timeout=10)
        assert b"".join(chunks) == first.encode()
        _release(fifo)
        session.read_to_eof(10)
        assert session.wait(10) == 0
    assert not any(_BEGIN.encode() in chunk for chunk in chunks), chunks
    found = login_findings(b"".join(chunks), "", [_ID])
    assert [f.marker for f in found] == [_MARKER]


def test_a_byte_read_by_drain_reaches_the_tee(tmp_path):
    fifo = tmp_path / "gate"
    os.mkfifo(fifo)
    chunks: "list[bytes]" = []
    with _python(tmp_path, _gated(fifo, "first ", "released"), chunks) as session:
        session.expect(b"first", timeout=10)
        seen = len(chunks)
        _release(fifo)
        assert b"released" in session.drain(10)
    assert b"released" in b"".join(chunks[seen:])


def test_output_after_the_last_expect_reaches_the_tee(tmp_path):
    chunks: "list[bytes]" = []
    script = "import os; os.write(1, b'ready\\n'); os.write(1, b'trailing words\\n')"
    with _python(tmp_path, script, chunks) as session:
        session.expect(b"ready", timeout=10)
        session.read_to_eof(10)
        assert session.wait(10) == 0
    assert b"trailing words" in b"".join(chunks)


def test_a_child_that_exits_early_with_an_error_is_reaped_with_its_code(tmp_path):
    chunks: "list[bytes]" = []
    with _python(tmp_path, "import sys; sys.exit(3)", chunks) as session:
        session.read_to_eof(10)
        assert session.wait(10) == 3


#: otto's argv that fails at once, before any host: an option otto does not have.
_BAD_ARGV = ["--no-such-option"]


def _child(tmp_path: Path, *argv: str) -> "subprocess.CompletedProcess[str]":
    """Run the login child wrapper with *argv* as a test-side subprocess."""
    return subprocess.run(
        [sys.executable, "-m", "tests.conformance._login_child", *argv],
        env=otto_subprocess_env(xdir=tmp_path / "xdir", roots=None),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        cwd=str(CHECKOUT_ROOT),
        timeout=60,
        check=False,
    )


def test_the_wrapper_exits_and_reports_as_the_otto_binary_does(tmp_path):
    real = run_otto(_BAD_ARGV, xdir=tmp_path / "real", roots=None)
    wrapped = _child(tmp_path, "--mints", str(tmp_path / "mints"), "cli", *_BAD_ARGV)
    assert real.returncode != 0, real
    assert (wrapped.returncode, wrapped.stderr) == (real.returncode, real.stderr)
    assert wrapped.stdout == real.stdout


def test_finish_returns_the_code_the_otto_binary_exits_with(tmp_path):
    real = run_otto(_BAD_ARGV, xdir=tmp_path / "real", roots=None)
    with LoginCapture(_BAD_ARGV, directory=tmp_path / "capture") as capture:
        code = capture.finish(60)
        pid = capture.pid
    assert code == real.returncode, capture.terminal
    assert b"no-such-option" in capture.terminal
    assert not Path(f"/proc/{pid}").exists(), "the child was not reaped"


def test_the_wrapper_plants_one_id_as_the_first_line(tmp_path):
    mints = tmp_path / "mints"
    result = _child(tmp_path, "--mints", str(mints), "--plant", "cli", "--version")
    assert result.returncode == 0, result.stderr
    assert "otto version" in result.stdout
    lines = mints.read_text().split("\n")
    assert re.fullmatch(r"[0-9a-f]{12}", lines[0]), lines
    assert read_mints(mints) == [lines[0]]


def test_a_second_capture_in_one_directory_refuses_to_start(tmp_path):
    (tmp_path / "mints").write_text("")
    with pytest.raises(RuntimeError, match="one login capture per directory"):
        LoginCapture(_BAD_ARGV, directory=tmp_path).__enter__()


def test_the_planted_id_is_never_none(tmp_path):
    with pytest.raises(RuntimeError, match="without plant"):
        _ = LoginCapture(_BAD_ARGV, directory=tmp_path).planted
    with pytest.raises(RuntimeError, match="not recorded"):
        _ = LoginCapture(_BAD_ARGV, directory=tmp_path, plant=True).planted


def test_a_child_finding_with_no_item_running_raises():
    set_item_mark(None)
    with pytest.raises(AssertionError, match="terminal: child"):
        add_child_findings([Finding(TERMINAL, _MARKER, "child frame")])
    add_child_findings([])


@pytest.fixture
def item_running():
    """This process as the frame capture holds it while a conformance item runs."""
    set_item_mark(mint_mark())
    try:
        yield
    finally:
        set_item_mark(None)


def _minting_child(tmp_path: Path, then: str) -> "list[str]":
    """A program recording :data:`_ID` as minted, printing its marker, then running *then*."""
    mints = tmp_path / "mints"
    script = (
        "import os, time; "
        f"open({str(mints)!r}, 'a').write({_ID + chr(10)!r}); "
        f"os.write(1, {(_BEGIN + chr(10)).encode()!r}); "
        f"{then}"
    )
    return [sys.executable, "-c", script]


def test_a_child_s_leak_is_handed_to_the_item_when_the_block_ends(tmp_path, item_running):
    with LoginCapture([], directory=tmp_path, _program=_minting_child(tmp_path, "pass")):
        pass
    found = take_child_findings()
    assert [(f.place, f.marker) for f in found] == [(TERMINAL, _MARKER)]


def _capture_until(
    tmp_path: Path, program: "list[str]", output: bytes, pids: "list[int]", *, then_raise: bool
) -> None:
    """Open a capture of *program*, wait for *output*, note its pid, and optionally raise."""
    with LoginCapture([], directory=tmp_path, _program=program) as capture:
        capture.expect(output, timeout=10)
        pids.append(capture.pid)
        if then_raise:
            raise RuntimeError("body broke")


def test_a_block_that_raised_kills_the_child_and_still_hands_its_leak_over(
    tmp_path, item_running, monkeypatch
):
    monkeypatch.setattr(_login_capture, "LOGIN_END_SECONDS", 0.5)
    monkeypatch.setattr(_login_capture, "_TERM_SECONDS", 0.5)
    program = _minting_child(tmp_path, "time.sleep(60)")
    pids: "list[int]" = []
    with pytest.raises(RuntimeError, match="body broke"):
        _capture_until(tmp_path, program, _BEGIN.encode(), pids, then_raise=True)
    (pid,) = pids
    assert not Path(f"/proc/{pid}").exists(), "the child was not reaped"
    assert [f.marker for f in take_child_findings()] == [_MARKER]


#: What a leaving child prints once its terminal is raw, so an escape typed after it is read.
_READY = b"raw and reading"

#: A child on a raw terminal, run with ``python -c <this> <directory> <mode>``. It
#: notes otto's escape in ``<directory>/escape`` and SIGTERM in ``<directory>/term``;
#: by *mode* it ends on the escape (``escape``), only on SIGTERM (``term``), or on
#: neither (``never``). SIGTERM reaches the loop through a wakeup pipe, and the loop
#: reads every byte already typed before it acts on the signal, so an escape typed
#: before SIGTERM is noted however late the child is scheduled to read it.
_LEAVING_CHILD = """
import os, select, signal, sys, tty
directory, mode = sys.argv[1], sys.argv[2]
def note(name):
    open(os.path.join(directory, name), "w").close()
wake_r, wake_w = os.pipe()
os.set_blocking(wake_w, False)
signal.set_wakeup_fd(wake_w)
signal.signal(signal.SIGTERM, lambda *_: None)
tty.setraw(0)
os.write(1, READY)
while True:
    readable, _, _ = select.select([0, wake_r], [], [])
    if 0 in readable and b"\\x1d" in os.read(0, 64):
        note("escape")
        if mode == "escape":
            sys.exit(0)
    if wake_r in readable:
        os.read(wake_r, 64)
        os.set_blocking(0, False)
        try:
            if b"\\x1d" in os.read(0, 64):
                note("escape")
        except BlockingIOError:
            pass
        os.set_blocking(0, True)
        if mode != "never":
            note("term")
            os._exit(0)
""".replace("READY", repr(_READY))


def _leave(tmp_path: Path, mode: str) -> int:
    """Raise inside a capture of a :data:`_LEAVING_CHILD` in *mode*; the child's pid."""
    program = [sys.executable, "-c", _LEAVING_CHILD, str(tmp_path), mode]
    pids: "list[int]" = []
    with pytest.raises(RuntimeError, match="body broke"):
        _capture_until(tmp_path / "capture", program, _READY, pids, then_raise=True)
    assert (tmp_path / "escape").exists(), "the escape was never typed"
    return pids[0]


def test_a_raised_block_types_the_escape_and_a_child_that_leaves_on_it_is_not_signalled(
    tmp_path, item_running
):
    _leave(tmp_path, "escape")
    assert not (tmp_path / "term").exists(), "the child was sent SIGTERM after it had left"


def test_a_child_that_ignores_the_escape_ends_on_sigterm_before_any_kill(
    tmp_path, item_running, monkeypatch
):
    monkeypatch.setattr(_login_capture, "LOGIN_END_SECONDS", 0.5)
    _leave(tmp_path, "term")
    assert (tmp_path / "term").exists(), "the child was killed without SIGTERM first"


def test_a_child_that_ignores_the_escape_and_sigterm_is_killed_and_reaped(
    tmp_path, item_running, monkeypatch
):
    monkeypatch.setattr(_login_capture, "LOGIN_END_SECONDS", 0.5)
    monkeypatch.setattr(_login_capture, "_TERM_SECONDS", 0.5)
    pid = _leave(tmp_path, "never")
    assert not (tmp_path / "term").exists()
    assert not Path(f"/proc/{pid}").exists(), "the child was not reaped"


def test_a_child_that_does_not_end_fails_the_block_with_what_it_printed(
    tmp_path, item_running, monkeypatch
):
    monkeypatch.setattr(_login_capture, "_EXIT_SECONDS", 0.5)
    monkeypatch.setattr(_login_capture, "LOGIN_END_SECONDS", 0.5)
    monkeypatch.setattr(_login_capture, "_TERM_SECONDS", 0.5)
    program = _minting_child(tmp_path, "os.write(1, b'still here'); time.sleep(60)")
    pids: "list[int]" = []
    with pytest.raises(TimeoutError) as raised:
        _capture_until(tmp_path, program, b"still here", pids, then_raise=False)
    (pid,) = pids
    assert "still here" in str(raised.value)
    assert not Path(f"/proc/{pid}").exists(), "the child was not reaped"
    assert [f.marker for f in take_child_findings()] == [_MARKER]


def _log_line(prefix: str, body: str) -> str:
    """One ``session.log`` line as an interactive session's log file writes it."""
    return f"2026-12-12 10:00:00.123 [INFO ] {prefix}{body}\n"


def test_an_echoed_command_holding_the_answer_is_not_an_answer_line():
    from otto.logger.relay import host_command_prefix, host_output_prefix

    echo = "$ printf '%s\\n' tok123"
    transcript = _log_line(host_command_prefix("test1"), "login") + _log_line(
        host_output_prefix("test1"), echo
    )
    assert session_log_output(transcript) == [echo]
    assert "tok123" not in session_log_output(transcript)


def test_the_answer_line_counts():
    from otto.logger.relay import host_output_prefix

    prefix = host_output_prefix("test1/aux")
    transcript = _log_line(prefix, "$ printf '%s\\n' tok123") + _log_line(prefix, "tok123")
    assert "tok123" in session_log_output(transcript)


@pytest.mark.parametrize(
    ("label", "body"),
    [
        ("bb1350 qemu", "otto-cf-947f405f"),
        ("test1", "a > | b"),
        ("bb1350 qemu", "x > | y > | z"),
        ("test1/aux", ""),
    ],
)
def test_an_output_line_reads_whole_whatever_the_label_and_body(label, body):
    from otto.logger.relay import host_output_prefix

    transcript = _log_line(host_output_prefix(label), body)
    assert session_log_output(transcript) == [body]


def test_a_command_line_whose_body_looks_like_output_is_not_output():
    from otto.logger.relay import host_command_prefix

    transcript = _log_line(host_command_prefix("bb1350 qemu"), "echo a > | b")
    assert session_log_output(transcript) == []


def _unreadable(_self) -> str:
    raise PermissionError("session.log is unreadable")


def test_an_unreadable_session_log_still_delivers_the_terminal_and_keeps_the_body_error(
    tmp_path, item_running, monkeypatch
):
    monkeypatch.setattr(LoginCapture, "session_log", _unreadable)
    with (
        pytest.raises(RuntimeError, match="body broke"),
        LoginCapture([], directory=tmp_path, _program=_minting_child(tmp_path, "pass")),
    ):
        raise RuntimeError("body broke")
    assert [(f.place, f.marker) for f in take_child_findings()] == [(TERMINAL, _MARKER)]


def test_an_unreadable_session_log_with_no_body_error_is_an_error(
    tmp_path, item_running, monkeypatch
):
    monkeypatch.setattr(LoginCapture, "session_log", _unreadable)
    with (
        pytest.raises(RuntimeError, match="could not read"),
        LoginCapture([], directory=tmp_path, _program=_minting_child(tmp_path, "pass")),
    ):
        pass
    assert [(f.place, f.marker) for f in take_child_findings()] == [(TERMINAL, _MARKER)]


def test_a_child_left_unfinished_by_a_passing_block_is_offered_the_escape_and_sigterm(
    tmp_path, item_running, monkeypatch
):
    monkeypatch.setattr(_login_capture, "_EXIT_SECONDS", 0.5)
    monkeypatch.setattr(_login_capture, "LOGIN_END_SECONDS", 0.5)
    program = [sys.executable, "-c", _LEAVING_CHILD, str(tmp_path), "term"]
    with (
        pytest.raises(TimeoutError),
        LoginCapture([], directory=tmp_path / "capture", _program=program) as capture,
    ):
        capture.expect(_READY, timeout=10)
    assert (tmp_path / "escape").exists(), "the escape was never typed"
    assert (tmp_path / "term").exists(), "the child was killed without SIGTERM first"


def test_closing_with_a_final_read_hands_unread_bytes_to_the_tee(tmp_path):
    """Bytes the child wrote that no read took yet reach the tee before the PTY closes."""
    from otto.utils import wait_for

    written = tmp_path / "written"
    script = (
        "import os, time; os.write(1, b'late bytes'); "
        f"open({str(written)!r}, 'w').close(); time.sleep(60)"
    )
    chunks: "list[bytes]" = []
    session = _python(tmp_path, script, chunks)
    session.__enter__()
    try:
        wait_for(written.exists, 10, interval=0.01, on_timeout=lambda: "the child never wrote")
    finally:
        session.close(final_read_s=2.0)
    assert b"late bytes" in b"".join(chunks)


class _ChunkedTerminal:
    """A capture whose terminal arrives in fixed reads: ``drain`` takes the next one.

    ``expect`` searches only the bytes no read has taken yet, as the real
    driver's does, so a helper that leaned on it after a drain would wait out
    its deadline here.
    """

    def __init__(self, first: bytes, *reads: bytes) -> None:
        self.terminal = b""
        self._pending = first
        self._reads = list(reads)

    def expect(self, pattern: "re.Pattern[bytes]", *, timeout: float) -> bytes:
        if not pattern.search(self._pending):
            raise TimeoutError(f"{pattern.pattern!r} not in the unread bytes")
        self.terminal += self._pending
        taken, self._pending = self._pending, b""
        return taken

    def drain(self, duration: float) -> bytes:
        fresh = self._reads.pop(0) if self._reads else b""
        self.terminal += fresh
        return fresh


def test_a_read_ending_inside_the_escape_after_a_prompt_still_settles():
    """``~ # ESC[6`` then ``n``: the prompt is judged on everything shown, not the last read."""
    capture = _ChunkedTerminal(b"motd\r\n~ # ", b"\x1b[6", b"n")
    _login_contract._prompt_settled(capture, time.monotonic() + 5)  # type: ignore[arg-type]
    assert capture.terminal == b"motd\r\n~ # \x1b[6n"


def test_no_other_test_spells_the_id_the_stimuli_keep_as_never_minted() -> None:
    """Only the stimuli module states the never-minted id.

    A test that builds a session with that id records it as minted on its
    worker, and every lookalike a frame contract then prints is judged a leak.
    """
    stated = sorted(
        str(path.relative_to(CHECKOUT_ROOT))
        for path in (CHECKOUT_ROOT / "tests").rglob("*.py")
        if NEVER_MINTED_ID in path.read_text(encoding="utf-8")
    )
    assert stated == ["tests/conformance/_frame_stimuli.py"], (
        f"{NEVER_MINTED_ID} is spelled outside the stimuli module: {stated}"
    )
