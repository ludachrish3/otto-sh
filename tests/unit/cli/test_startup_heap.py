"""The console script keeps the startup heap out of a command's full collections (#2006).

The process tests run ``otto`` in a subprocess against a generated project. The
subject is the garbage collector's state in a process the command owns, and
this worker's collector must stay as it is. The child registers its report as
the first ``atexit`` handler, so the report runs after every handler otto
registers and sees the collector as the interpreter's finalization will.
"""

import ast
import json
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from tests._fixtures.generated_project import generate_project
from tests._fixtures.import_walk import imported_members, package_of
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.warm_tab import TYPER_ENTRY, cli_env

_CHILD = """
import atexit, gc, json, os, sys

full = []


def watch(phase, info):
    if phase == "start" and info["generation"] == 2:
        full.append(gc.get_freeze_count())


gc.callbacks.append(watch)
settings = (gc.isenabled(), gc.get_threshold())


def report():
    with open(os.environ["HEAP_REPORT"], "w") as out:
        json.dump(
            {
                "full": full,
                "frozen_at_exit": gc.get_freeze_count(),
                "settings_kept": settings == (gc.isenabled(), gc.get_threshold()),
            },
            out,
        )


atexit.register(report)  # the first handler registered is the last to run
sys.argv = ["otto", *sys.argv[1:]]
"""

_CONSOLE_SCRIPT = _CHILD + "from otto._shim import main\nmain()\n"
"""The console script, with the report registered ahead of it."""

_EMBEDDED = _CHILD + TYPER_ENTRY.split("; ", 2)[2] + "\n"
"""``otto.cli.main.entry()`` called by a process that is not the console script."""

_INIT = '''
"""Init module of the generated project: a command that reports the collector's state."""

import gc
import json
import os

import otto
from otto.errors import OttoError

# A file a module holds open and never closes. The interpreter flushes it when
# it finalizes the module at exit, by collecting it.
LOG = open(os.environ["HEAP_LOG"], "w")


@otto.cli_command(name="heap", help="Report the collector's state, then end.", lab_free=True)
def heap() -> None:
    """Report the collector's state, then end as HEAP_ENDING says."""
    LOG.write("buffered, never flushed by the command")
    with open(os.environ["HEAP_COMMAND"], "w") as out:
        json.dump({"frozen": gc.get_freeze_count()}, out)
    ending = os.environ["HEAP_ENDING"]
    if ending == "exit":
        raise SystemExit(3)
    if ending == "otto-error":
        raise OttoError("refused on purpose")
    if ending == "crash":
        raise RuntimeError("crashed on purpose")
    if ending == "interrupt":
        raise KeyboardInterrupt


class Holder:
    pass


obj = Holder()


@otto.cli_command(name="lock-cycle", help="Collect an init object's cycle.", lab_free=True)
def lock_cycle() -> None:
    import atexit
    import fcntl

    global obj
    path = os.environ["HEAP_LOG"] + ".lock"
    exclusive = fcntl.LOCK_EX | fcntl.LOCK_NB
    observations = []

    def probe():
        with open(path) as other:
            try:
                fcntl.flock(other, exclusive)
            except BlockingIOError:
                observations.append("busy")
            else:
                observations.append("available")
        with open(os.environ["HEAP_COMMAND"], "w") as out:
            json.dump(observations, out)

    obj.self = obj
    obj.resource = open(path, "w")
    fcntl.flock(obj.resource, exclusive)
    del obj
    gc.collect()
    probe()
    atexit.register(probe)
'''

STARTUP_HEAP_FLOOR = 20_000
"""Fewer tracked objects than otto's startup builds, on every Python.

A frozen count above this floor means the CLI imports were set aside before
project initialization. Without a freeze the count is zero or, on some
interpreters, a few hundred objects the interpreter keeps frozen itself.
"""

FULL_COLLECTIONS_CEILING = 10
"""The full collections one hostless ``otto test`` of one test may make.

This guards against a collection loop. The count can vary with the
interpreter and its bytecode cache. The frozen count at each collection
shows how much of the heap it skips.
"""


def _run(child: str, env: "dict[str, str]", tmp_path: Path, *argv: str) -> "dict[str, object]":
    """Run ``otto <argv>`` as *child* does; return its report and its command's, when one ran."""
    report = tmp_path / "report.json"
    command = tmp_path / "command.json"
    env = {
        **env,
        "HEAP_REPORT": str(report),
        "HEAP_COMMAND": str(command),
        "HEAP_LOG": str(tmp_path / "held-open.log"),
        "OTTO_XDIR": str(tmp_path / "xdir"),
    }
    done = subprocess.run(
        [sys.executable, "-c", child, *argv], env=env, capture_output=True, text=True, check=False
    )
    assert report.exists(), f"the child ended without running atexit handlers:\n{done.stderr}"
    result = json.loads(report.read_text())
    result["returncode"] = done.returncode
    result["output"] = done.stdout + done.stderr
    if command.exists():
        result["command"] = json.loads(command.read_text())
    return result


@pytest.fixture
def heap_project(tmp_path):
    """A generated project whose init module registers the ``heap`` command; its environment."""
    project = generate_project(tmp_path, files=2, dirs=1)
    (project / "pylib" / "genproject_instructions.py").write_text(_INIT)
    return cli_env(project, tmp_path / "home")


_ENDINGS = {
    "return": 0,
    "exit": 3,
    "otto-error": 1,
    "crash": 1,
    # Python's own status for an uncaught KeyboardInterrupt (128 + SIGINT).
    "interrupt": 130,
}


@pytest.mark.parametrize("ending", list(_ENDINGS))
def test_the_startup_heap_is_set_aside_for_the_command_and_given_back_at_exit(
    heap_project, tmp_path, ending
):
    """However the command ends, it ran with the startup heap frozen, and exit finds none frozen.

    An init module can leave a file open and rely on interpreter shutdown
    to flush the command's buffered write.
    """
    result = _run(_CONSOLE_SCRIPT, {**heap_project, "HEAP_ENDING": ending}, tmp_path, "heap")

    assert result["returncode"] == _ENDINGS[ending], result["output"]
    assert result["command"]["frozen"] > STARTUP_HEAP_FLOOR
    assert result["frozen_at_exit"] < STARTUP_HEAP_FLOOR
    assert result["settings_kept"], "the collector's enabled state or thresholds were changed"
    held_open = (tmp_path / "held-open.log").read_text()
    assert held_open == "buffered, never flushed by the command"


_INTERRUPT_AFTER_FREEZE = """
import linecache, os, signal, sys

# A startup module holds this file even when the freeze precedes project init.
sys.path.insert(0, os.path.dirname(os.environ["HEAP_LOG"]))
import startup_log


def interrupt(frame, event, arg):
    if frame.f_code.co_name != "_set_startup_heap_aside":
        return None
    if event == "line":
        statement = linecache.getline(frame.f_code.co_filename, frame.f_lineno).strip()
        if statement == "gc.freeze()":
            return after_freeze
    return interrupt


def after_freeze(frame, event, arg):
    # The next statement, or the return if freeze is the last statement.
    if event in ("line", "return"):
        sys.settrace(None)
        signal.raise_signal(signal.SIGINT)
    return after_freeze


sys.settrace(interrupt)
"""


def test_interrupt_immediately_after_freeze_preserves_buffered_data(heap_project, tmp_path):
    """Even a Ctrl-C at the first opportunity after freezing leaves cleanup armed."""
    (tmp_path / "startup_log.py").write_text(
        "import os\n"
        'LOG = open(os.environ["HEAP_LOG"] + ".startup", "w")\n'
        'LOG.write("startup|")\n'
        "def log(message): LOG.write(message)\n"
    )
    result = _run(_INTERRUPT_AFTER_FREEZE + _CONSOLE_SCRIPT, heap_project, tmp_path, "heap")

    assert result["returncode"] == -signal.SIGINT, result["output"]
    assert (tmp_path / "held-open.log.startup").read_text() == "startup|"
    assert result["frozen_at_exit"] < STARTUP_HEAP_FLOOR


def test_a_process_that_only_calls_entry_keeps_its_collector(heap_project, tmp_path):
    """``entry()`` driven by another program's process freezes nothing.

    Only the console script says the process is otto's to tune
    (``owns_process``); an embedding's heap, and its collector, are its own.
    """
    result = _run(_EMBEDDED, {**heap_project, "HEAP_ENDING": "return"}, tmp_path, "heap")

    assert result["returncode"] == 0, result["output"]
    assert result["command"]["frozen"] < STARTUP_HEAP_FLOOR
    assert result["frozen_at_exit"] < STARTUP_HEAP_FLOOR
    assert result["settings_kept"]


@pytest.mark.parametrize("child", [_EMBEDDED, _CONSOLE_SCRIPT], ids=["embedded", "console"])
def test_collect_releases_a_lock_in_a_project_init_cycle(child, heap_project, tmp_path):
    """An init object can acquire a resource later and release it before command exit."""
    result = _run(child, heap_project, tmp_path, "lock-cycle")

    assert result["returncode"] == 0, result["output"]
    assert result["command"] == ["available", "available"]


def test_a_test_runs_full_collections_skip_the_startup_heap(tmp_path):
    """The full collections of a hostless ``otto test`` stay within budget and skip startup's heap.

    pytest collects fully twice as a session ends, so that a test's garbage
    is finalized inside the session. Those two skip the CLI imports made
    before project initialization. Each entry of the child's ``full`` is the
    frozen count one full collection started with.
    """
    project = generate_project(tmp_path, files=2, dirs=1, realistic=True)
    env = {**cli_env(project, tmp_path / "home"), "OTTO_LAB": "unix"}

    result = _run(_CONSOLE_SCRIPT, env, tmp_path, "test", "TestTop0")

    assert result["returncode"] == 0, result["output"]
    full = result["full"]
    assert len(full) <= FULL_COLLECTIONS_CEILING, full
    # The session's own two, which every Python makes: both skip the startup heap.
    assert len(full) >= 2, full
    assert min(full[-2:]) > STARTUP_HEAP_FLOOR, full
    assert result["frozen_at_exit"] < STARTUP_HEAP_FLOOR


_COLLECTOR_SETTERS = {"freeze", "unfreeze", "disable", "enable", "set_threshold", "set_debug"}
"""The ``gc`` functions that change the collector for the whole process."""


def _collector_changes(source: str, package: str) -> "list[tuple[str, str]]":
    """Each enclosing function and collector setter referenced in *source*."""
    if "gc" not in source:
        return []
    tree = ast.parse(source)
    bindings = imported_members(tree, package, "gc", _COLLECTOR_SETTERS)
    found: list[tuple[str, str]] = []

    def visit(node: ast.AST, scope: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scope = node.name
        if (
            isinstance(node, (ast.Name, ast.Attribute))
            and isinstance(node.ctx, ast.Load)
            and (setter := bindings.get(ast.unparse(node)))
        ):
            found.append((scope, setter))
        for child in ast.iter_child_nodes(node):
            visit(child, scope)

    if bindings:
        visit(tree, "<module>")
    return found


@pytest.mark.parametrize(
    ("source", "setter"),
    [
        ("from gc import disable\ndisable()", "disable"),
        ("import gc as collector\ncollector.freeze()", "freeze"),
        ("from gc import set_debug as debug\ndebug(0)", "set_debug"),
    ],
)
def test_collector_guard_resolves_imports(source, setter):
    assert _collector_changes(source, "otto.cli") == [("<module>", setter)]


def test_only_the_console_scripts_one_function_changes_the_collector():
    """Library code never changes the host process's collector: one function does, for the CLI.

    A second site would be a second answer to when the heap is frozen and
    when it is given back, and one that an embedding could reach.
    """
    src = CHECKOUT_ROOT / "src" / "otto"
    changes = {
        str(path.relative_to(src)): found
        for path in sorted(src.rglob("*.py"))
        if (found := _collector_changes(path.read_text(encoding="utf-8"), package_of(path)))
    }

    assert changes == {
        "cli/main.py": [
            ("_set_startup_heap_aside", "unfreeze"),
            ("_set_startup_heap_aside", "freeze"),
        ]
    }
