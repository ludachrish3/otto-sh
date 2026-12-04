"""Every quickstart offers each kind of options class on its own commands (#1391, #1506).

Each track's example project declares, in ``pylib/<pkg>/options.py``, the four
kinds the ``otto init`` scaffold shows: one class for every command
(``otto.EVERY_VERB``), one for ``otto test``, one for every instruction and
one for a single instruction. Its init module registers them by name, so a
command that offers none of their flags never imports that module. The
classes drive the track's own tools on its host: the every-command flag is a
timeout the track's tool helper reads (kmod: a line its product class passes
to ``insmod``), ``tests/test_option_kinds.py`` reads the ``otto test`` one, and
two instructions, A and B, read the every-instruction one; only A takes the
one-instruction flag. Field and instruction names carry the track's prefix,
so two quickstarts share one ``OTTOPATH``.

Each test copies a quickstart to a scratch directory that ``OTTOPATH`` names
and runs otto over it through the console script's ``entry()``
(:func:`~tests._fixtures.entry_runner.otto_cli`), which imports the init
modules first; the import check runs as a child process, a fresh
``sys.modules`` being what it needs. Nothing here reaches a host: the
instructions and the test run on the bed, in the track pages' captures.
"""

import importlib
import json
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

import otto
from otto.host import KmodProduct
from otto.host.host import DEFAULT_COMMAND_TIMEOUT
from otto.params import verbs_for
from otto.result import Result
from otto.utils import Status
from scripts import refresh_docs_captures as rdc
from tests._fixtures import entry_runner
from tests._fixtures.entry_runner import CliRun
from tests._fixtures.example_project import copy_project, logged, option_flags
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.e2e._otto_subprocess import otto_subprocess_env

Otto = Callable[..., CliRun]

# The console-script runner the CLI tests share (tests/unit/cli/conftest.py).
otto_cli = entry_runner.otto_cli

EXAMPLES = CHECKOUT_ROOT / "docs" / "examples"


@dataclass(frozen=True)
class Track:
    """One quickstart's names: its prefix, its every-command field, and its two instructions."""

    t: str
    """The prefix of every flag, field and instruction name."""
    every: str
    """The every-command field, after the prefix."""
    every_default: object
    one: str
    """The one-instruction class, between the prefix and ``Options``."""
    a: str
    """The instruction that takes the one-instruction flag."""
    a_field: str
    """The one-instruction field, after the prefix."""
    b: str
    """The other instruction: it takes the every-instruction flag only."""

    @property
    def title(self) -> str:
        return self.t.capitalize()

    def flag(self, field: str) -> str:
        return f"--{self.t}-{field}"


QUICKSTARTS = {
    "quickstart-shell": Track(
        "shell", "timeout", DEFAULT_COMMAND_TIMEOUT, "Count", "shell-count", "text", "shell-check"
    ),
    "quickstart-kmod": Track("kmod", "line", "", "Count", "kmod-count", "text", "kmod-words"),
    "quickstart-embedded": Track(
        "embedded",
        "timeout",
        DEFAULT_COMMAND_TIMEOUT,
        "Call",
        "embedded-call",
        "fn",
        "embedded-check",
    ),
    "quickstart-docker": Track(
        "docker",
        "timeout",
        DEFAULT_COMMAND_TIMEOUT,
        "Banner",
        "docker-banner",
        "text",
        "docker-check",
    ),
}
"""Every timeout defaults to exec's own, so the captured runs of the other tests are unchanged."""
CAPTURED_CLASSES = {"TestTools", "TestWordcount", "TestMathops", "TestMonitoring"}
"""The test classes the track pages capture runs of, besides ``TestOptionKinds``."""

_LAB = ["--lab", "example_lab"]


def _package(project: str) -> str:
    return project.replace("-", "_")


def _copy(project: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A scratch copy of *project*, the only one ``OTTOPATH`` names, as the cwd."""
    return copy_project(EXAMPLES / project, project, tmp_path, monkeypatch)


params = pytest.mark.parametrize(
    ("project", "track"), QUICKSTARTS.items(), ids=[k.t for k in QUICKSTARTS.values()]
)


@params
def test_the_four_kinds_are_registered(
    project: str, track: Track, otto_cli: Otto, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _copy(project, tmp_path, monkeypatch)
    ran = otto_cli(["--help"])
    assert ran.code == 0, ran.stdout + ran.stderr
    options = importlib.import_module(f"{_package(project)}.options")
    title = track.title
    assert [
        verbs_for(getattr(options, f"{title}{kind}Options"))
        for kind in ("", "Suite", "Run", track.one)
    ] == [[otto.EVERY_VERB], ["test"], ["run"], [f"run {track.a}"]]
    every = getattr(options, f"{title}Options")()
    assert getattr(every, f"{track.t}_{track.every}") == track.every_default


@params
def test_each_command_offers_the_flags_of_its_kinds(
    project: str, track: Track, otto_cli: Otto, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _copy(project, tmp_path, monkeypatch)
    every, rounds, json_, a_flag = (
        track.flag(track.every),
        track.flag("rounds"),
        track.flag("json"),
        track.flag(track.a_field),
    )
    expected = {
        ("test", "--help"): {every, rounds},
        (*_LAB, "run", track.a, "--help"): {every, json_, a_flag},
        (*_LAB, "run", track.b, "--help"): {every, json_},
        ("cov", "get", "--help"): {every},
    }
    for argv, flags in expected.items():
        ran = otto_cli(list(argv))
        assert ran.code == 0, (argv, ran.stdout + ran.stderr)
        assert option_flags(ran.stdout, track.t) == flags, (argv, ran.stdout)

    ran = otto_cli([*_LAB, "run", track.b, a_flag, "x"])
    assert ran.code == 2, ran.stdout + ran.stderr
    assert "No such option" in ran.text


@params
def test_a_dry_run_of_instruction_a_shows_its_flags_values(
    project: str, track: Track, otto_cli: Otto, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``-n`` runs no body and contacts no host, so it needs no bed."""
    _copy(project, tmp_path, monkeypatch)
    ran = otto_cli(
        [*_LAB, "-n", "run", track.a, track.flag(track.a_field), "x", track.flag("json")]
    )
    assert ran.code == 0, ran.stdout + ran.stderr
    t, title = track.t, track.title
    assert f"{title}{track.one}Options: {t}_{track.a_field}='x'" in ran.stdout, ran.stdout
    assert f"{title}RunOptions: {t}_json=True" in ran.stdout, ran.stdout


async def _tool(name: str, args: str) -> str:
    """A stand-in for the shell and docker ``run_tool``: each tool's answer, with no host."""
    line = " ".join(shlex.split(args))
    words = len(line.split())
    return {"wordcount": str(words), "shout": line.upper(), "banner": f"[{words}] {line}"}[name]


async def _count_words(line: str) -> int:
    return len(line.split())


async def _last_count() -> int:
    return 3


async def _call_fn(_product: str, fn: str) -> str:
    printed = {
        "op_clamp_lo": "op_clamp_lo=0",
        "op_clamp_in": "op_clamp_in=7",
        "op_div_ok": "op_div_ok=0,5",
        "op_div_zero": "op_div_zero=-1,0",
    }
    return f"{printed[fn]}\n"


@dataclass(frozen=True)
class Logged:
    """What instructions A and B log for one input, in prose and under ``--<t>-json``."""

    stand_ins: "dict[str, Callable[..., object]]"
    """``module:attribute`` of each tool helper the instructions reach, and its stand-in."""
    a_input: str
    a_text: str
    a_json: str
    b_text: str
    b_json: str


LOGGED = {
    "quickstart-shell": Logged(
        {"quickstart_shell.tools:run_tool": _tool},
        "one two three",
        "'one two three' holds 3 word(s)",
        '{"text": "one two three", "words": 3}',
        "wordcount and shout gave their known answers",
        '{"wordcount": "3", "shout": "HEY"}',
    ),
    "quickstart-kmod": Logged(
        {
            "quickstart_kmod.wordcount:count_words": _count_words,
            "quickstart_kmod.wordcount:last_count": _last_count,
        },
        "one two",
        "'one two' holds 2 word(s)",
        '{"text": "one two", "words": 2}',
        "qs_wordcount last counted 3 word(s)",
        '{"words": 3}',
    ),
    "quickstart-embedded": Logged(
        {"quickstart_embedded:call_fn": _call_fn},
        "op_div_zero",
        "op_div_zero printed 'op_div_zero=-1,0'",
        '{"fn": "op_div_zero", "printed": "op_div_zero=-1,0"}',
        "all 4 functions printed their results",
        '{"checked": ["op_clamp_lo", "op_clamp_in", "op_div_ok", "op_div_zero"]}',
    ),
    "quickstart-docker": Logged(
        {"quickstart_docker.tools:run_tool": _tool},
        "hello docker",
        "[2] hello docker",
        '{"text": "hello docker", "printed": "[2] hello docker"}',
        "wordcount, shout and banner gave their known answers",
        '{"wordcount": "3", "shout": "HEY", "banner": "[2] one two"}',
    ),
}


@params
def test_both_instructions_log_their_result_in_prose_or_as_json(
    project: str, track: Track, otto_cli: Otto, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each instruction reads the every-instruction flag; A also reads its own input.

    The tool helpers are stand-ins, so the instructions run with no host: the
    bed captures show the real ones.
    """
    _copy(project, tmp_path, monkeypatch)
    ran = otto_cli(["--help"])  # imports the init module, so the helpers can be replaced
    assert ran.code == 0, ran.stdout + ran.stderr
    expected = LOGGED[project]
    for target, stand_in in expected.stand_ins.items():
        module, attribute = target.split(":")
        monkeypatch.setattr(importlib.import_module(module), attribute, stand_in)
    a = [*_LAB, "run", track.a, track.flag(track.a_field), expected.a_input]
    b = [*_LAB, "run", track.b]
    for argv, message in [
        (a, expected.a_text),
        ([*a, track.flag("json")], expected.a_json),
        (b, expected.b_text),
        ([*b, track.flag("json")], expected.b_json),
    ]:
        ran = otto_cli(argv)
        assert ran.code == 0, (argv, ran.stdout + ran.stderr)
        assert logged(ran.stdout, message) == 1, (argv, ran.stdout)


def _one_line(output: str) -> str:
    """*output* with each run of whitespace one space: a wrapped plan line reads whole."""
    return " ".join(output.split())


def test_the_kmod_line_reaches_the_planned_insmod_beside_cov_dir(
    otto_cli: Otto, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The product class folds ``--kmod-line`` into insmod's parameters, before ``cov_dir=``."""
    _copy("quickstart-kmod", tmp_path, monkeypatch)
    insmod = "sudo insmod /tmp/qs_wordcount.ko"

    ran = otto_cli([*_LAB, "-n", "run", "install"])
    assert ran.code == 0, ran.stdout + ran.stderr
    assert f"{insmod} cov_dir=/tmp/qs_wordcount" in _one_line(ran.stdout), ran.stdout

    ran = otto_cli([*_LAB, "-n", "run", "install", "--kmod-line", "one two"])
    assert ran.code == 0, ran.stdout + ran.stderr
    flagged = f"{insmod} 'line=\"one two\"' cov_dir=/tmp/qs_wordcount"
    assert flagged in _one_line(ran.stdout), ran.stdout
    # install and plan are overridden together, so the plan notes no replaced hook.
    assert "QsWordcount.install" not in ran.stdout, ran.stdout


def test_a_kmod_line_with_a_double_quote_is_refused_before_anything_runs(
    otto_cli: Otto, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _copy("quickstart-kmod", tmp_path, monkeypatch)
    ran = otto_cli([*_LAB, "-n", "run", "install", "--kmod-line", 'say "hi"'])
    assert ran.code == 2, ran.stdout + ran.stderr
    # The usage error names the field: "Invalid value: kmod_line: String should match pattern ...".
    assert "kmod_line" in ran.text, ran.text
    assert "pattern" in ran.text, ran.text
    assert "insmod /tmp/qs_wordcount.ko" not in ran.stdout, ran.stdout


@pytest.mark.asyncio
async def test_the_kmod_install_loads_a_copy_with_the_line_and_leaves_the_product(
    otto_cli: Otto, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Copy-and-call: the kind's install gets a copy, which keeps what ingest set on the product."""
    _copy("quickstart-kmod", tmp_path, monkeypatch)
    ran = otto_cli(["--help"])
    assert ran.code == 0, ran.stdout + ran.stderr
    products = importlib.import_module("quickstart_kmod.products")
    options = importlib.import_module("quickstart_kmod.options")
    product = products.QsWordcount(
        artifact=Path("module/qs_wordcount.ko"), name="qs_wordcount", params="debug=1"
    )
    product.origin = "declared"  # set at ingest, and not a dataclass field
    loaded: list[KmodProduct] = []

    async def kind_install(self: KmodProduct, _host: object) -> Result:
        loaded.append(self)
        return Result(status=Status.Success)

    monkeypatch.setattr(KmodProduct, "install", kind_install)
    assert (await product.install(object())).is_ok
    with otto.use_options(options.KmodOptions(kmod_line="one two")):
        assert (await product.install(object())).is_ok
    unflagged, flagged = loaded
    assert unflagged is product
    assert flagged is not product
    assert flagged.params == "debug=1 'line=\"one two\"'"
    assert flagged.origin == "declared"
    assert product.params == "debug=1"


TIMEOUT_HELPERS = {
    "quickstart-shell": "quickstart_shell.tools",
    "quickstart-embedded": "quickstart_embedded",
    "quickstart-docker": "quickstart_docker.tools",
}
"""The module of each track whose tool helper reads the every-command timeout."""


@pytest.mark.parametrize(("project", "module"), TIMEOUT_HELPERS.items())
def test_the_tool_helper_reads_the_every_command_timeout(
    project: str, module: str, otto_cli: Otto, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _copy(project, tmp_path, monkeypatch)
    ran = otto_cli(["--help"])
    assert ran.code == 0, ran.stdout + ran.stderr
    track = QUICKSTARTS[project]
    every = getattr(
        importlib.import_module(f"{_package(project)}.options"), f"{track.title}Options"
    )
    helper = importlib.import_module(module)
    assert helper._timeout() == DEFAULT_COMMAND_TIMEOUT
    with otto.use_options(every(**{f"{track.t}_timeout": 7.5})):
        assert helper._timeout() == 7.5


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
    for name in ("shell-count", "shell-check", "kmod-count", "kmod-words"):
        assert name in ran.stdout, ran.stdout

    ran = otto_cli(["test", "--help"])
    assert ran.code == 0, ran.stdout + ran.stderr
    assert option_flags(ran.stdout, "shell") | option_flags(ran.stdout, "kmod") == {
        "--shell-timeout",
        "--shell-rounds",
        "--kmod-line",
        "--kmod-rounds",
    }

    ran = otto_cli(["run", "shell-count", "--help"])
    assert ran.code == 0, ran.stdout + ran.stderr
    assert "--shell-text" in ran.stdout
    assert "--kmod-text" not in ran.stdout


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
    project: str, track: Track, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The init module registers the classes by name (§7 import cost).

    pydantic is not checked: otto's own settings models import it for every
    command.
    """
    root = _copy(project, tmp_path, monkeypatch)
    package = _package(project)
    assert not _imports_options(root, package, "schema", "--help")
    assert _imports_options(root, package, *_LAB, "run", track.a, "--help")


def test_of_the_captured_test_classes_only_the_option_kinds_test_imports_options() -> None:
    """The captured ``otto test`` runs select the track's classes and ``TestOptionKinds``.

    Only ``TestOptionKinds`` imports an options class. The other captured
    classes may read one through their helper (``run_tool``'s timeout, the
    kmod product's line); under their captures nothing gives it a value, so
    they run on its default (test_the_four_kinds_are_registered pins it).
    """
    selected = {
        cap.argv[-1]
        for cap in rdc.load_manifest(rdc.DEFAULT_MANIFEST)
        if cap.project in QUICKSTARTS and "test" in cap.argv and "{otto}" in cap.argv
    }
    assert selected == CAPTURED_CLASSES | {"TestOptionKinds"}
    for project in QUICKSTARTS:
        for path in (EXAMPLES / project / "tests").glob("test_*.py"):
            imports = f"{_package(project)}.options import" in path.read_text(encoding="utf-8")
            assert imports == (path.name == "test_option_kinds.py"), path


OPTIONS_CAPTURES = {
    "quickstart-shell": ("qs-shell-monitor", "qs-shell-cleanup"),
    "quickstart-kmod": ("qs-kmod-monitor", "qs-kmod-cleanup"),
    "quickstart-embedded": ("qs-embedded-report", "qs-embedded-cleanup"),
    "quickstart-docker": ("qs-docker-report", "qs-docker-down"),
}
"""Each set's Options captures sit between its last coverage or monitor step and its teardown."""


@pytest.mark.parametrize(("project", "between"), OPTIONS_CAPTURES.items())
def test_each_set_runs_its_options_captures_after_coverage_and_before_teardown(
    project: str, between: "tuple[str, str]"
) -> None:
    """The Options runs change no coverage tier, and the teardown removes what they leave."""
    ids = [c.id for c in rdc.load_manifest(rdc.DEFAULT_MANIFEST) if c.project == project]
    after, before = between
    t = QUICKSTARTS[project].t
    options = [i for i in ids if i.startswith(f"qs-{t}-options-")]
    assert options, project
    assert ids[ids.index(after) + 1 : ids.index(before)] == options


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
