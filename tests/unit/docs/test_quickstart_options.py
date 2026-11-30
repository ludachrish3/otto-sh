"""Every quickstart offers each kind of options class on its own commands (#1391).

Each track's example project declares, in ``pylib/<pkg>/options.py``, the four
kinds the ``otto init`` scaffold shows: one class for every command
(``otto.EVERY_VERB``), one for ``otto test``, one for every instruction and
one for a single instruction. Its init module registers them by name, so a
command that offers none of their flags never imports that module, and it
defines two hostless instructions, ``<t>-greet`` and ``<t>-wave``, that read
them; ``tests/test_option_kinds.py`` reads the other two. Field and
instruction names carry the track's prefix, so two quickstarts share one
``OTTOPATH``.

Each test copies a quickstart to a scratch directory that ``OTTOPATH`` names
and runs otto over it through the console script's ``entry()``
(:func:`~tests._fixtures.entry_runner.otto_cli`), which imports the init
modules first; ``otto test`` and the import check run as child processes, a
pytest session and a fresh ``sys.modules`` being what each needs.
"""

import importlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

import otto
from otto.params import verbs_for
from scripts import refresh_docs_captures as rdc
from tests._fixtures import entry_runner
from tests._fixtures.entry_runner import CliRun
from tests._fixtures.example_project import copy_project, logged, option_flags
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.e2e._otto_subprocess import otto_subprocess_env, run_otto

Otto = Callable[..., CliRun]

# The console-script runner the CLI tests share (tests/unit/cli/conftest.py).
otto_cli = entry_runner.otto_cli

EXAMPLES = CHECKOUT_ROOT / "docs" / "examples"
QUICKSTARTS = {
    "quickstart-shell": "shell",
    "quickstart-kmod": "kmod",
    "quickstart-embedded": "embedded",
    "quickstart-docker": "docker",
}
CAPTURED_CLASSES = {"TestTools", "TestWordcount", "TestMathops", "TestMonitoring"}
"""The test classes the track pages capture runs of, none of which reads an options class."""

_LAB = ["--lab", "example_lab"]


def _package(project: str) -> str:
    return project.replace("-", "_")


def _copy(project: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A scratch copy of *project*, the only one ``OTTOPATH`` names, as the cwd."""
    return copy_project(EXAMPLES / project, project, tmp_path, monkeypatch)


params = pytest.mark.parametrize(("project", "t"), QUICKSTARTS.items(), ids=QUICKSTARTS.values())


@params
def test_the_four_kinds_are_registered(
    project: str, t: str, otto_cli: Otto, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _copy(project, tmp_path, monkeypatch)
    ran = otto_cli(["--help"])
    assert ran.code == 0, ran.stdout + ran.stderr
    options = importlib.import_module(f"{_package(project)}.options")
    title = t.capitalize()
    assert [
        verbs_for(getattr(options, f"{title}{kind}Options"))
        for kind in ("", "Suite", "Run", "Greet")
    ] == [[otto.EVERY_VERB], ["test"], ["run"], [f"run {t}-greet"]]


@params
def test_each_command_offers_the_flags_of_its_kinds(
    project: str, t: str, otto_cli: Otto, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _copy(project, tmp_path, monkeypatch)
    expected = {
        ("test", "--help"): {f"--{t}-greeting", f"--{t}-rounds"},
        (*_LAB, "run", f"{t}-greet", "--help"): {f"--{t}-greeting", f"--{t}-loud", f"--{t}-name"},
        (*_LAB, "run", f"{t}-wave", "--help"): {f"--{t}-greeting", f"--{t}-loud"},
        ("cov", "get", "--help"): {f"--{t}-greeting"},
    }
    for argv, flags in expected.items():
        ran = otto_cli(list(argv))
        assert ran.code == 0, (argv, ran.stdout + ran.stderr)
        assert option_flags(ran.stdout, t) == flags, (argv, ran.stdout)

    ran = otto_cli([*_LAB, "run", f"{t}-wave", f"--{t}-name", "x"])
    assert ran.code == 2, ran.stdout + ran.stderr
    assert "No such option" in ran.text


@params
def test_the_option_kinds_test_and_both_instructions_run_hostless(
    project: str,
    t: str,
    otto_cli: Otto,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _copy(project, tmp_path, monkeypatch)
    ran = otto_cli([*_LAB, "run", f"{t}-greet", f"--{t}-name", "you", f"--{t}-loud"])
    assert ran.code == 0, ran.stdout + ran.stderr
    assert logged(ran.stdout, "HELLO, YOU") == 1, ran.stdout

    ran = otto_cli([*_LAB, "run", f"{t}-wave", f"--{t}-greeting", "hi", f"--{t}-loud"])
    assert ran.code == 0, ran.stdout + ran.stderr
    assert logged(ran.stdout, "HI") == 1, ran.stdout

    # otto test runs a pytest session, which cannot nest in this one.
    xdir = tmp_path / "test-xdir"
    xdir.mkdir()
    test = run_otto(
        ["test", "--no-cov", "TestOptionKinds", f"--{t}-greeting", "hey", f"--{t}-rounds", "2"],
        xdir=xdir,
        roots=root,
        lab="example_lab",
        cwd=root,
        timeout=180,
    )
    assert test.returncode == 0, test.stdout + test.stderr
    assert "1 passed" in test.stdout, test.stdout
    assert "hey, round 2" in test.stdout, test.stdout


def test_two_quickstarts_share_one_ottopath(
    otto_cli: Otto, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Instruction names are global, so the tracks' carry their prefix, as their flags do."""
    shell = _copy("quickstart-shell", tmp_path, monkeypatch)
    kmod = _copy("quickstart-kmod", tmp_path, monkeypatch)
    monkeypatch.setenv("OTTOPATH", os.pathsep.join([str(shell), str(kmod)]))
    monkeypatch.chdir(tmp_path)

    ran = otto_cli(["run", "--list-instructions"])
    assert ran.code == 0, ran.stdout + ran.stderr
    assert ": failed to load " not in ran.stderr, ran.stderr  # otto.config.scope.BootstrapError
    for name in ("shell-greet", "shell-wave", "kmod-greet", "kmod-wave"):
        assert name in ran.stdout, ran.stdout

    ran = otto_cli(["test", "--help"])
    assert ran.code == 0, ran.stdout + ran.stderr
    assert option_flags(ran.stdout, "shell") | option_flags(ran.stdout, "kmod") == {
        "--shell-greeting",
        "--shell-rounds",
        "--kmod-greeting",
        "--kmod-rounds",
    }

    ran = otto_cli(["run", "shell-greet", "--help"])
    assert ran.code == 0, ran.stdout + ran.stderr
    assert "--shell-name" in ran.stdout
    assert "--kmod-name" not in ran.stdout


_IMPORTS = """\
import json, sys
argv, package = json.loads(sys.argv[1]), sys.argv[2]
sys.argv = ["otto", *argv]
from otto.cli.main import entry
try:
    entry()
except SystemExit:
    pass
print("@@" + json.dumps(f"{package}.options" in sys.modules))
"""


def _imports_options(root: Path, package: str, *argv: str) -> bool:
    """Whether ``otto ARGV``, run in a fresh process over *root*, imported ``<package>.options``."""
    child = subprocess.run(
        [sys.executable, "-c", _IMPORTS, json.dumps(argv), package],
        env=otto_subprocess_env(xdir=root.parent / "xdir", roots=root),
        cwd=root,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    marks = [line for line in child.stdout.splitlines() if line.startswith("@@")]
    assert marks, child.stdout + child.stderr
    return json.loads(marks[-1][2:])


@params
def test_a_command_that_accepts_no_options_imports_no_options_module(
    project: str, t: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The init module registers the classes by name (§7 import cost).

    pydantic is not checked: otto's own settings models import it for every
    command.
    """
    root = _copy(project, tmp_path, monkeypatch)
    package = _package(project)
    assert not _imports_options(root, package, "schema", "--help")
    assert _imports_options(root, package, *_LAB, "run", f"{t}-greet", "--help")


def test_the_captured_test_classes_are_untouched() -> None:
    """The captured ``otto test`` runs select classes that read no options class."""
    selected = {
        cap.argv[-1]
        for cap in rdc.load_manifest(rdc.DEFAULT_MANIFEST)
        if cap.project in QUICKSTARTS and "test" in cap.argv and "{otto}" in cap.argv
    }
    assert selected == CAPTURED_CLASSES
    for project in QUICKSTARTS:
        for path in (EXAMPLES / project / "tests").glob("test_*.py"):
            source = path.read_text(encoding="utf-8")
            if not any(f"class {name}" in source for name in CAPTURED_CLASSES):
                continue
            assert "options" not in source, path


def test_each_quickstart_marks_its_kinds_and_registrations_once() -> None:
    for project in QUICKSTARTS:
        pylib = EXAMPLES / project / "pylib" / _package(project)
        marked = {"options.py": "option-kinds", "__init__.py": "option-registrations"}
        for file, name in marked.items():
            path = pylib / file
            source = path.read_text(encoding="utf-8")
            for marker in (f"# doc: begin {name}", f"# doc: end {name}"):
                assert len(re.findall(rf"^{re.escape(marker)}$", source, re.MULTILINE)) == 1, (
                    path,
                    marker,
                )


def test_shared_setup_includes_one_quickstarts_option_kinds() -> None:
    page = (CHECKOUT_ROOT / "docs" / "setup" / "shared-setup.md").read_text(encoding="utf-8")
    include = "```{literalinclude} ../examples/quickstart-shell/pylib/quickstart_shell/options.py\n"
    assert page.count(include) == 1
    block = page[page.index(include) : page.index("```\n", page.index(include) + len(include))]
    assert ':start-after: "# doc: begin option-kinds"' in block
    assert ':end-before: "# doc: end option-kinds"' in block
    assert "{doc}`options-classes`" in page
