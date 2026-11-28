"""The pty streams runner finishes its child however it writes, and stops one that never ends."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.process_group import process_state
from tests._fixtures import pty_streams
from tests._fixtures.pty_streams import run_on_ptys


@pytest.mark.parametrize("pty_on", ["stdout", "stderr"])
def test_a_child_that_floods_its_other_stream_still_finishes(tmp_path: Path, pty_on: str) -> None:
    """A child with one stream on a pty finishes however much it writes to the other (#1438).

    200 KB is more than a pipe holds (64 KiB): a stream read only after the
    child exits would block it on a write nobody reads, and the run would
    never end.
    """
    other = "stderr" if pty_on == "stdout" else "stdout"
    flood = f"import sys; sys.{other}.write('x' * 200_000); sys.{other}.flush()"
    run = run_on_ptys(
        [sys.executable, "-c", flood],
        env=dict(os.environ),
        output=tmp_path / "output.txt",
        **{f"{pty_on}_pty": (80, 24)},
    )
    assert run == (0, "x" * 200_000)


def test_a_child_that_floods_its_pty_still_finishes(tmp_path: Path) -> None:
    """The ptys are read while the child runs, so it never blocks on a full one."""
    flood = "import sys; sys.stdout.write('x' * 200_000); sys.stdout.flush()"
    run = run_on_ptys(
        [sys.executable, "-c", flood],
        env=dict(os.environ),
        output=tmp_path / "output.txt",
        stdout_pty=(80, 24),
        stderr_pty=(80, 24),
    )
    assert run == (0, "")


def test_a_child_that_never_ends_is_killed_and_reaped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A child still running at the deadline is killed and reaped, and the run fails saying so."""
    monkeypatch.setattr(pty_streams, "RUN_TIMEOUT", 1.0)
    started: list[subprocess.Popen] = []
    popen = subprocess.Popen

    def recorded(*args, **kwargs) -> subprocess.Popen:
        started.append(popen(*args, **kwargs))
        return started[-1]

    monkeypatch.setattr(pty_streams.subprocess, "Popen", recorded)
    # `sleep` itself, no shell: nothing it must do before the deadline.
    with pytest.raises(AssertionError, match=r"still running after 1 s"):
        run_on_ptys(
            ["sleep", "60"], env=dict(os.environ), output=tmp_path / "out.txt", stdout_pty=(80, 24)
        )
    [proc] = started
    assert proc.returncode is not None, "the child was not reaped"
    assert process_state(proc.pid) is None, "the child outlived its kill"


def test_the_deadline_error_carries_what_the_child_wrote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The error for a child killed at the deadline shows what it wrote to the file."""
    # A shell's `echo` lands in milliseconds; 3 s keeps it inside the budget under load.
    monkeypatch.setattr(pty_streams, "RUN_TIMEOUT", 3.0)
    with pytest.raises(AssertionError, match=r"its output:\nstarted"):
        run_on_ptys(
            ["sh", "-c", "echo started >&2; exec sleep 60"],
            env=dict(os.environ),
            output=tmp_path / "out.txt",
            stdout_pty=(80, 24),
        )


def test_a_child_that_never_stops_writing_to_its_pty_still_meets_the_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A child that never stops writing to its pty is killed at the deadline.

    Whether the reader ever finds the pty empty depends on the machine; the
    per-probe read cap in :func:`run_on_ptys` keeps the deadline either way.
    """
    monkeypatch.setattr(pty_streams, "RUN_TIMEOUT", 1.0)
    with pytest.raises(AssertionError, match="still running after 1 s"):
        run_on_ptys(
            ["sh", "-c", "exec yes"],
            env=dict(os.environ),
            output=tmp_path / "output.txt",
            stdout_pty=(80, 24),
        )
