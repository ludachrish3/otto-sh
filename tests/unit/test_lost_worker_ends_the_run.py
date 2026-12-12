"""A run that loses an xdist worker ends, red, and names the test the worker died in.

pytest-xdist's default answer to a dead worker is to start a replacement and
hand the dead worker's work back out. Under ``--dist loadgroup`` (this tree's
``addopts``) that does not work: the scheduler puts the dead worker's WHOLE
workload back on its queue, finished units included. A live worker that is then
handed a finished unit is sent an empty list of tests. A worker holds its last
test back until it is sent more work or told to shut down, so it runs nothing,
reports nothing, and is never looked at again; the queue is not empty, so
nobody is told to shut down either. The run sits at 99 % until something
outside kills it (seen 2026-12-11: a hostless unit run lost ``gw5`` and was
ended an hour later by the time limit, with seven tests never run). The other
outcome of the same path is an ``INTERNALERROR`` (``KeyError`` on the
replacement worker) that reports nothing about the test the worker died in.

``--max-worker-restart=0`` is xdist's documented switch for this: no
replacement is started, the test the worker died in is failed by name, and
the session ends with a non-zero exit. It is decided in ``addopts`` and
nowhere else, so every lane and every ad-hoc run has it.
"""

import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from tests._fixtures.paths import CHECKOUT_ROOT

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover - 3.10 only, otto's floor
    import tomli as tomllib

pytestmark = pytest.mark.interpreter_agnostic

# One test ends its worker the way a segfault does: at once, with no report.
# The tests on both sides of it give the other workers finished units to hold
# and work still to do, which is the state the replacement path stalls in.
_SUITE = """\
import os

import pytest


@pytest.mark.parametrize("i", range(60))
def test_before(i):
    pass


def test_dies():
    os._exit(1)


@pytest.mark.parametrize("i", range(60))
def test_after(i):
    pass
"""


def xdist_scheduling_options(pyproject_text: str) -> "list[str]":
    """The ``addopts`` tokens that decide how xdist distributes work and treats a dead worker."""
    ini = tomllib.loads(pyproject_text)
    tokens = shlex.split(ini["tool"]["pytest"]["ini_options"]["addopts"])
    kept: "list[str]" = []
    for i, token in enumerate(tokens):
        if token in ("--dist", "--max-worker-restart") and i + 1 < len(tokens):
            kept += [token, tokens[i + 1]]
        elif token.startswith(("--dist=", "--max-worker-restart=")):
            kept.append(token)
    return kept


def test_addopts_starts_no_replacement_for_a_dead_worker() -> None:
    options = xdist_scheduling_options((CHECKOUT_ROOT / "pyproject.toml").read_text())
    restarts = [
        options[i + 1] if token == "--max-worker-restart" else token.partition("=")[2]
        for i, token in enumerate(options)
        if token.startswith("--max-worker-restart")
    ]
    assert restarts == ["0"], (
        f"addopts no longer carries --max-worker-restart=0 ({options}): under --dist "
        "loadgroup a run that loses a worker then hangs instead of failing"
    )


def test_a_run_that_loses_a_worker_fails_and_names_the_test(tmp_path: Path) -> None:
    """A child session with this tree's scheduling options ends when a worker dies."""
    (tmp_path / "test_suite.py").write_text(_SUITE)
    options = xdist_scheduling_options((CHECKOUT_ROOT / "pyproject.toml").read_text())
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "-p",
        "no:randomly",
        "-o",
        "addopts=",
        "--rootdir",
        str(tmp_path),
        "-n",
        "3",
        *options,
        str(tmp_path / "test_suite.py"),
    ]
    try:
        result = subprocess.run(
            command,
            env=dict(os.environ),
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except subprocess.TimeoutExpired as hung:
        pytest.fail(
            f"the run did not end after losing a worker (options {options}):\n{hung.stdout}",
            pytrace=False,
        )
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "crashed while running 'test_suite.py::test_dies'" in output, output
    assert "FAILED test_suite.py::test_dies" in output, output
    assert "INTERNALERROR" not in output, output


def test_the_reader_keeps_both_spellings_of_an_option() -> None:
    text = '[tool.pytest.ini_options]\naddopts = "-n auto --dist=load --max-worker-restart 2 -q"\n'
    assert xdist_scheduling_options(text) == ["--dist=load", "--max-worker-restart", "2"]
    text = '[tool.pytest.ini_options]\naddopts = "--dist load --max-worker-restart=0 tests"\n'
    assert xdist_scheduling_options(text) == ["--dist", "load", "--max-worker-restart=0"]
