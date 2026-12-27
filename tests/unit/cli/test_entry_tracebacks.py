"""A failure that ends a command is documented in both log files, through the real ``entry()``.

A subprocess, like ``test_entry_cache_rebuild.py``, because the behaviour sits
where no ``CliRunner`` reaches: ``entry()``'s frames around ``app()``, its
crash print, and the exit of the process with the logging listener still
running. A run that leaves the traceback in the queue at exit fails here,
which an in-process test cannot show.

The project registers lab-bound commands from its init module. The marker values
live in module constants so that they reach a log file only through a frame's
LOCALS panel, never through the three lines of source Rich prints around each
frame.
"""

import os
import re
import subprocess
import sys

import pytest

from otto.config.env import is_otto_env_var
from tests._fixtures.labdata import write_lab_json
from tests._fixtures.project_scaffold import make_project
from tests.unit.cli.conftest import _flat

_ENTRY = [sys.executable, "-c", "from otto.cli.main import entry; entry()"]

_RUN_TIMEOUT = 120
"""Seconds one ``otto`` subprocess may take: a wedged exit fails the test, never the lane."""

_INIT = """\
import asyncio
import logging
import re

import typer

from otto.cli.registry import cli_command
from otto.errors import OttoError

MARKUP_MARKER = "[bold]kept[/bold] verbatim"
LIST_MARKER = [1, 2, 3]
DICT_MARKER = {"k": "[red]v[/red]"}
QUIET_MARKER = "a value no clean exit may write"


class Refused(OttoError, ValueError):
    pass


def explode_in_a_command(marker_local):
    raise RuntimeError("the crash message")


def refuse_in_a_command(marker_local):
    raise Refused("the refusal message")


def raise_and_log(marker_local):
    raise KeyError("the logged key")


def cancel_in_a_command(marker_local):
    raise asyncio.CancelledError("the leaked cancellation")


def exit_in_a_command(marker_local):
    raise typer.Exit(3)


def misuse_in_a_command(marker_local):
    raise typer.BadParameter("not a value this takes")


def select_only_local():
    from otto.fleet import all_hosts

    return list(all_hosts(pattern=re.compile("local"), allow_empty=False))


@cli_command(name="selectlocal")
async def selectlocal() -> None:
    select_only_local()


@cli_command(name="crash")
async def crash() -> None:
    explode_in_a_command(MARKUP_MARKER)


@cli_command(name="refuse")
async def refuse() -> None:
    refuse_in_a_command(LIST_MARKER)


@cli_command(name="nodash")
async def nodash() -> None:
    # A monitor server over a checkout where `make web` never ran: the
    # dashboard directory exists and holds no build.
    import os
    import pathlib

    import otto.monitor.server as server

    server._STATIC_DIR = pathlib.Path(os.environ["ACME_EMPTY_STATIC"])
    server._dist_index_path()


@cli_command(name="stagerefuse")
async def stagerefuse(case: str) -> None:
    # The staging refusals a lab's own values cause, each reached the way
    # an install reaches it.
    from pathlib import Path
    from types import SimpleNamespace

    from otto.host.product import resolve_stage_dir

    stage, default = {
        "no-home": (Path(), Path()),
        "relative-default": (Path(), Path("stage")),
        "relative-stage": (Path("stage"), Path()),
    }[case]
    await resolve_stage_dir(stage, SimpleNamespace(id="board1", default_dest_dir=default))


@cli_command(name="logexc")
async def logexc() -> None:
    try:
        raise_and_log(DICT_MARKER)
    except KeyError:
        logging.getLogger("acme").exception("caught and carried on")


@cli_command(name="cancel")
async def cancel() -> None:
    cancel_in_a_command(MARKUP_MARKER)


@cli_command(name="quit")
async def quit_() -> None:
    exit_in_a_command(QUIET_MARKER)


@cli_command(name="misuse")
async def misuse() -> None:
    misuse_in_a_command(QUIET_MARKER)
"""


@pytest.fixture
def workspace(tmp_path):
    lab_data = tmp_path / "lab_data"
    lab_data.mkdir()
    write_lab_json(
        lab_data / "lab.json",
        [
            {
                "ip": "10.0.0.1",
                "element": "host1",
                "labs": ["test_lab"],
                "creds": [{"login": "admin", "password": "pass"}],
            },
            # Nothing listens on port 1 of the loopback address: a host verb
            # on this host is refused at once, a failure otto renders as one line.
            {
                "ip": "127.0.0.1",
                "element": "closed",
                "labs": ["test_lab"],
                "creds": [{"login": "admin", "password": "pass"}],
                "ssh_options": {"port": 1, "connect_timeout": 5.0},
            },
        ],
    )
    project = make_project(
        tmp_path / "sut",
        name="acme",
        extra=(
            'libs = ["lib"]\ninit = ["acme_tb_init"]\n\n'
            '[[lab.sources]]\nbackend = "json"\npaths = ["../lab_data"]'
        ),
        files={"lib/acme_tb_init.py": _INIT},
    )
    env = {k: v for k, v in os.environ.items() if not is_otto_env_var(k)}
    env["OTTOPATH"] = str(project)
    env["OTTO_HOME"] = str(tmp_path / "home")
    env["OTTO_XDIR"] = str(tmp_path / "xdir")
    return tmp_path, env


def _run(workspace, *argv: str) -> "tuple[subprocess.CompletedProcess[str], list[dict[str, str]]]":
    """Run ``otto --lab test_lab -R <argv>``; return the process and every run's two log files."""
    tmp_path, env = workspace
    p = subprocess.run(
        [*_ENTRY, "--lab", "test_lab", "-R", *argv],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=_RUN_TIMEOUT,
    )
    runs = [
        {name: (log.parent / name).read_text() for name in ("console.log", "verbose.log")}
        for log in sorted((tmp_path / "xdir").glob("*/*/console.log"))
    ]
    return p, runs


def _otto(workspace, *argv: str) -> "tuple[subprocess.CompletedProcess[str], dict[str, str]]":
    """Like :func:`_run`, for a command that is expected to create exactly one run directory."""
    p, runs = _run(workspace, *argv)
    assert len(runs) == 1, f"expected one run directory, found {len(runs)}\n{p.stdout}\n{p.stderr}"
    return p, runs[0]


_LOG_PREFIX = re.compile(r"^\S+ \S+ \[\w+ *\] ", re.MULTILINE)
"""What a log file writes before each line of a record: the date, the time and the level."""


def _assert_traceback(files: dict[str, str], *, headline: str, frame: str, local: str) -> None:
    for name, text in files.items():
        assert text.count(headline) == 1, f"{name} should carry {headline!r} once:\n{text}"
        unwrapped = _flat(_LOG_PREFIX.sub("", text))
        assert f"in {frame}" in unwrapped, f"{name}: the frame {frame!r} is not named:\n{text}"
        assert re.search(rf"marker_local\s*=\s*{re.escape(local)}", text), (
            f"{name} has no locals panel for {frame!r}:\n{text}"
        )
        assert "\x1b" not in text, f"{name} carries ANSI without --rich-log-file"


def _assert_no_traceback(files: dict[str, str]) -> None:
    for name, text in files.items():
        assert "Traceback" not in text, f"{name} carries a traceback:\n{text}"
        assert "a value no clean exit may write" not in text, f"{name} carries a local:\n{text}"


def test_a_crash_writes_its_traceback_to_both_log_files(workspace):
    p, files = _otto(workspace, "crash")

    assert p.returncode == 1, p.stderr
    _assert_traceback(
        files,
        headline="RuntimeError: the crash message",
        frame="explode_in_a_command",
        local="'[bold]kept[/bold] verbatim'",
    )
    for name, text in files.items():
        assert "uncaught RuntimeError ended the command" in text, name
    # The terminal: otto's own crash print (``render_crash``), once, on stderr,
    # with the locals the files keep; Typer's pretty traceback is off.
    assert p.stderr.count("RuntimeError: the crash message") == 1, p.stderr
    assert p.stderr.count("Traceback") == 1, p.stderr
    assert re.search(r"marker_local\s*=\s*'\[bold\]kept\[/bold\] verbatim'", p.stderr), p.stderr
    assert "the crash message" not in p.stdout


def test_a_leaked_cancellation_is_recorded_as_a_crash(workspace):
    """``CancelledError`` is a BaseException, and one that leaves the command is a failure."""
    p, files = _otto(workspace, "cancel")

    assert p.returncode == 1, p.stderr
    assert p.stderr.count("CancelledError: the leaked cancellation") == 1, p.stderr
    _assert_traceback(
        files,
        headline="CancelledError: the leaked cancellation",
        frame="cancel_in_a_command",
        local="'[bold]kept[/bold] verbatim'",
    )


def test_an_otto_error_writes_its_traceback_to_both_log_files(workspace):
    p, files = _otto(workspace, "refuse")

    assert p.returncode == 1, p.stderr
    _assert_traceback(
        files,
        headline="Refused: the refusal message",
        frame="refuse_in_a_command",
        local="[1, 2, 3]",
    )
    for name, text in files.items():
        assert "error: the refusal message" in text, name
    # The terminal is unchanged: the clean error line, and no traceback below DEBUG.
    assert "error: the refusal message" in p.stdout + p.stderr
    assert "Traceback" not in p.stdout + p.stderr


def test_a_missing_dashboard_build_is_one_error_line_not_a_crash(workspace):
    """No built dashboard is a refusal with a remedy, not a traceback (#1439).

    The traceback with locals once ran to 64 KB on stderr, enough to fill a
    pipe and wedge a parent reading it.
    """
    tmp_path, env = workspace
    empty = tmp_path / "static"
    empty.mkdir()
    env["ACME_EMPTY_STATIC"] = str(empty)
    p, _ = _otto(workspace, "nodash")

    out = p.stdout + p.stderr
    assert p.returncode == 1, out
    assert "Traceback" not in out, out
    lines = [line for line in out.splitlines() if "React dashboard build not found" in line]
    assert len(lines) == 1, out
    assert lines[0].startswith("error: "), out
    assert "make web" in _flat(out), out


@pytest.mark.parametrize(
    ("case", "says"),
    [
        ("no-home", "no login home to fall back on"),
        ("relative-default", "'default_dest_dir' is 'stage', which is not absolute"),
        ("relative-stage", "'stage_dir' must be an absolute path"),
    ],
)
def test_a_staging_refusal_from_the_lab_is_one_error_line_not_a_crash(workspace, case, says):
    """The lab's staging values are the user's to edit: a refusal, not a crash (#1280)."""
    p, _ = _otto(workspace, "stagerefuse", case)

    out = p.stdout + p.stderr
    assert p.returncode == 1, out
    assert "Traceback" not in out, out
    assert "error: " in out, out
    assert says in " ".join(out.split()), out


def test_a_host_verb_that_cannot_reach_its_host_keeps_its_frames_in_both_log_files(workspace):
    """A host verb's one-line failure demotes its frames; the log files keep them (#1537)."""
    p, files = _otto(workspace, "host", "closed", "exec", "true")

    assert p.returncode == 1, p.stderr
    assert "host 'closed' exec:" in p.stdout + p.stderr
    assert "Traceback" not in p.stderr, p.stderr
    for name, text in files.items():
        assert "Traceback" in text, f"{name} lost the demoted frames:\n{text}"
        assert "host 'closed' exec:" in text, f"{name} lacks the line the console printed:\n{text}"


def test_an_otto_error_writes_its_traceback_even_at_log_level_critical(workspace):
    """``--log-level CRITICAL`` admits no ERROR record, and the failure is still recorded."""
    p, files = _otto(workspace, "--log-level", "CRITICAL", "refuse")

    assert p.returncode == 1, p.stderr
    _assert_traceback(
        files,
        headline="Refused: the refusal message",
        frame="refuse_in_a_command",
        local="[1, 2, 3]",
    )
    assert "Traceback" not in p.stdout + p.stderr


def test_a_logged_exception_reaches_both_files_and_the_console_without_locals(workspace):
    p, files = _otto(workspace, "logexc")

    assert p.returncode == 0, p.stderr
    _assert_traceback(
        files,
        headline="KeyError: 'the logged key'",
        frame="raise_and_log",
        local="{'k': '[red]v[/red]'}",
    )
    # The console shows a Rich traceback, without the locals the files keep.
    assert "in raise_and_log" in _flat(p.stdout), p.stdout
    assert "KeyError" in p.stdout, p.stdout
    assert "[red]v[/red]" not in p.stdout, f"the console printed a locals panel:\n{p.stdout}"


def test_typer_exit_writes_no_traceback(workspace):
    p, files = _otto(workspace, "quit")

    assert p.returncode == 3, p.stderr
    _assert_no_traceback(files)


def test_a_usage_error_from_a_command_body_writes_no_traceback(workspace):
    p, files = _otto(workspace, "misuse")

    assert p.returncode == 2, p.stderr
    assert "not a value this takes" in p.stderr
    _assert_no_traceback(files)


@pytest.mark.parametrize(
    "argv", [["crash", "--no-such-flag"], ["crash", "--help"]], ids=["parse-error", "help"]
)
def test_a_parse_error_or_help_writes_no_traceback(workspace, argv):
    """Both end inside click's parser, before the command could create its run directory."""
    p, runs = _run(workspace, *argv)

    assert p.returncode in (0, 2), p.stderr
    for files in runs:
        _assert_no_traceback(files)
    assert "Traceback" not in p.stdout + p.stderr


@pytest.fixture
def local_only_coverage(tmp_path):
    """A workspace whose ``[coverage] hosts`` fullmatches only the built-in ``local`` host."""
    lab_data = tmp_path / "lab_data"
    lab_data.mkdir()
    write_lab_json(
        lab_data / "lab.json",
        [
            {
                "ip": "10.0.0.1",
                "element": "host1",
                "labs": ["test_lab"],
                "creds": [{"login": "admin", "password": "pass"}],
            }
        ],
    )
    project = make_project(
        tmp_path / "sut",
        name="acme",
        tests=["tests"],
        extra=(
            '[[lab.sources]]\nbackend = "json"\npaths = ["../lab_data"]\n\n'
            '[coverage]\nhosts = "local"\n'
        ),
        files={"tests/test_x.py": "def test_x():\n    pass\n"},
    )
    env = {k: v for k, v in os.environ.items() if not is_otto_env_var(k)}
    env["OTTOPATH"] = str(project)
    env["OTTO_HOME"] = str(tmp_path / "home")
    env["OTTO_XDIR"] = str(tmp_path / "xdir")
    return tmp_path, env


def test_a_forced_cov_over_a_local_only_selection_names_no_python_keyword(local_only_coverage):
    """``otto test --cov`` reaches the boundary frame with an empty selection.

    Every coverage walk leaves ``include_local`` off, and no CLI flag sets it,
    so the boundary prints the CLI wording — never "pass include_local=True".
    """
    p, files = _otto(local_only_coverage, "test", "--cov", "test_x")

    out = " ".join((p.stdout + p.stderr).split())
    assert p.returncode == 1, out
    assert "error: otto test --cov: pattern 'local' fullmatches 1 of the" in out
    assert "coverage does not walk the built-in 'local' host" in out
    assert "name a lab host in the pattern instead" in out
    assert "include_local" not in out
    for name, text in files.items():
        assert "coverage does not walk the built-in 'local' host" in " ".join(text.split()), name


def test_a_library_calls_empty_selection_keeps_its_keyword_advice(workspace):
    """A command's own ``all_hosts`` call is a library call: its author CAN pass the flag.

    The command asks for the refusal (``allow_empty=False``); without it the
    walk is simply empty.

    The boundary frame prints such an error as raised — only coverage paths,
    which take no membership flag, reword it for the command line.
    """
    p, _files = _otto(workspace, "selectlocal")

    out = " ".join((p.stdout + p.stderr).split())
    assert p.returncode == 1, out
    assert "error: pattern 'local' fullmatches 1 of the" in out
    assert "pass include_local=True" in out
    assert "does not walk" not in out
