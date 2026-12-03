"""What ``reads_frame_before_running = True`` promises, measured on a pipe in sh and bash."""

import subprocess

import pytest

from otto.host.command_frame import BashFrame, SessionMarkers
from tests._fixtures.interactive_shell import REQUIRED_SHELLS

SHELLS = list(REQUIRED_SHELLS.items())
M = SessionMarkers.for_session(session_id="1a2b3c4d5e6f")


@pytest.mark.parametrize(("name", "argv"), SHELLS, ids=[n for n, _ in SHELLS])
def test_the_shell_reads_the_whole_frame_before_the_launch_runs(name, argv):
    frame = BashFrame()
    typed = frame.frame(frame.quoted_body(cmd="read line; echo got:$line"), m=M)
    proc = subprocess.Popen(
        argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1
    )
    try:
        assert proc.stdin is not None
        assert proc.stdout is not None
        proc.stdin.write(typed)
        proc.stdin.flush()
        # BEGIN is printed before the launch runs: the app's first input is typed
        # only once the shell has the whole frame and has started the app. (A pipe
        # is not a terminal: dash would hand a launch started by the same write the
        # text it had already buffered, so the app's input waits for BEGIN.)
        assert proc.stdout.readline() == f"{M.begin}\n"
        proc.stdin.write("hello\n")
        proc.stdin.close()
        rest = proc.stdout.read()
        proc.wait(timeout=30)
    finally:
        proc.kill()
        proc.stdout.close()
    # The app's first input is the line after the frame, and END follows the app's end.
    assert rest == f"got:hello\n{M.end_prefix}0__\n"


@pytest.mark.parametrize(("name", "argv"), SHELLS, ids=[n for n, _ in SHELLS])
def test_a_launch_that_does_not_exist_ends_the_frame_with_127(name, argv):
    frame = BashFrame()
    typed = frame.frame(frame.quoted_body(cmd="otto-no-such-app"), m=M)
    out = subprocess.run(
        argv,
        input=typed,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=30,
        check=False,
    ).stdout
    assert out.startswith(f"{M.begin}\n")
    assert out.endswith(f"{M.end_prefix}127__\n")
    assert "not found" in out
