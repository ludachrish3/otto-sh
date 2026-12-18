"""An init-free command in an interpreter that composes more than once.

``otto env`` composes only discovery and the dependency pass
(``CommandSpec.init_free``). In a process that does other work too (a program
driving ``otto.app``, a library caller of ``otto.open_context``), the stages
must not leak into each other:

- a reader that needs the registered world, after an init-free command, gets
  it: the init modules run then, and their registrations and failures count;
- an init-free command, after a full composition, is judged by the discovery
  and dependency errors only, as it is in a fresh process;
- a static command an embedder adds under an init-free name runs after a full
  composition, because the static command is what dispatches.

Each case runs in a fresh interpreter, so no earlier test's composition is in
play, over a project whose init module either registers a sentinel command or
fails to import.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from otto.config.env import is_otto_env_var
from tests._fixtures.labdata import write_lab_json
from tests._fixtures.project_scaffold import make_project

_RUN_TIMEOUT = 120
"""Seconds one interpreter may take: a wedged exit fails the test, never the lane."""

_HEALTHY_INIT = """\
from otto.cli.registry import register_cli_command


def probe() -> None:
    pass


register_cli_command("acme-probe", probe, lab_free=True)
"""
"""An init module whose registration is the sentinel: ``acme-probe`` exists only if it ran."""

_BROKEN_INIT = "import a_dependency_env_sync_installs\n"
"""An init module that fails to import, as before ``otto env sync`` installs its dependency."""

_PRELUDE = """
import asyncio, json, sys
import otto
from typer.testing import CliRunner

out = {}

def app(*words):
    result = CliRunner().invoke(otto.app, list(words))
    return [result.exit_code, result.output]

async def open_run():
    try:
        async with otto.open_context(lab="test_lab", skip_reservation_check=True):
            from otto.cli.registry import CLI_COMMANDS

            return ["opened", "acme-probe" in CLI_COMMANDS]
    except Exception as exc:
        return [type(exc).__name__, str(exc)]
"""


def _workspace(tmp_path: Path, init: str, backend: str = "json", extra: str = "") -> dict[str, str]:
    lab_data = tmp_path / "lab_data"
    lab_data.mkdir(parents=True)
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
        extra=(
            'libs = ["lib"]\ninit = ["acme_init"]\n\n'
            f'[[lab.sources]]\nbackend = "{backend}"\npaths = ["../lab_data"]\n{extra}'
        ),
        files={"lib/acme_init.py": init},
    )
    env = {k: v for k, v in os.environ.items() if not is_otto_env_var(k)}
    env["OTTOPATH"] = str(project)
    env["OTTO_HOME"] = str(tmp_path / "home")
    env["OTTO_XDIR"] = str(tmp_path / "xdir")
    env.pop("PYTEST_ADDOPTS", None)
    return env


def _fresh(
    tmp_path: Path, init: str, body: str, *, backend: str = "json", extra: str = ""
) -> "dict[str, object]":
    """Run the prelude then *body* in a new interpreter; return the ``out`` it prints."""
    p = subprocess.run(
        [sys.executable, "-c", _PRELUDE + body + "\nprint(json.dumps(out))\n"],
        env=_workspace(tmp_path, init, backend, extra),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=_RUN_TIMEOUT,
    )
    assert p.returncode == 0, p.stdout + p.stderr
    return json.loads(p.stdout.strip().splitlines()[-1])


# ── A registered-world reader after an init-free command resumes the composition ──


def test_open_context_after_otto_env_has_the_init_modules_registrations(tmp_path):
    out = _fresh(
        tmp_path,
        _HEALTHY_INIT,
        """
out["env"] = app("env", "show")[0]
out["before"] = "acme_init" in sys.modules
out["run"] = asyncio.run(open_run())
""",
    )
    assert out["env"] == 0
    assert out["before"] is False, "otto env imported the init module"
    assert out["run"] == ["opened", True]


def test_open_context_after_otto_env_refuses_a_broken_init_module(tmp_path):
    fresh = _fresh(tmp_path, _BROKEN_INIT, 'out["run"] = asyncio.run(open_run())')
    reused = _fresh(
        tmp_path / "reused",
        _BROKEN_INIT,
        """
out["env"] = app("env", "show")[0]
out["run"] = asyncio.run(open_run())
""",
    )
    assert fresh["run"][0] == "ProjectLoadError"
    assert reused["env"] == 0
    assert reused["run"][0] == "ProjectLoadError"
    assert "failed to load acme_init" in reused["run"][1]


def test_get_projects_after_otto_env_runs_the_init_modules(tmp_path):
    out = _fresh(
        tmp_path,
        _HEALTHY_INIT,
        """
app("env", "show")
from otto.bootstrap import get_projects
out["projects"] = [p.name for p in get_projects()]
from otto.cli.registry import CLI_COMMANDS
out["registered"] = "acme-probe" in CLI_COMMANDS
""",
    )
    assert out == {"projects": ["acme"], "registered": True}


def test_a_lab_bound_command_after_otto_env_fails_on_a_broken_init_module(tmp_path):
    out = _fresh(
        tmp_path,
        _BROKEN_INIT,
        """
out["env"] = app("env", "show")[0]
out["lab"] = app("lab", "list")
""",
    )
    assert out["env"] == 0
    exit_code, output = out["lab"]
    assert exit_code == 1
    assert "Cannot run commands while a project fails to load" in output


# ── An init-free command after a full composition is judged as in a fresh process ──


@pytest.mark.parametrize(
    "compose",
    [
        "from otto.bootstrap import bootstrap\nbootstrap()",
        "from otto.bootstrap import bootstrap, discover_only\ndiscover_only()\nbootstrap()",
    ],
    ids=["full", "discovered-then-full"],
)
def test_otto_env_after_a_full_composition_ignores_the_init_modules_failure(tmp_path, compose):
    out = _fresh(
        tmp_path,
        _BROKEN_INIT,
        f"""
{compose}
out["env"] = app("env", "show")
""",
    )
    exit_code, output = out["env"]
    assert exit_code == 0, output
    assert "no environment for this workspace" in output


_BAD_OPTIONS_INIT = """\
import dataclasses

from otto.params import register_options


@dataclasses.dataclass
class AcmeOptions:
    pass


register_options(AcmeOptions, verbs=["no-such-command"])
"""
"""An init module whose options entry names no command: a finding of the console's startup check."""


@pytest.mark.parametrize("reset", [True, False])
@pytest.mark.parametrize(
    "init",
    [
        _BROKEN_INIT,
        _BAD_OPTIONS_INIT,
        _BAD_OPTIONS_INIT.replace("no-such-command", "env nonexistent"),
    ],
    ids=["broken", "bad-options", "bad-group"],
)
def test_the_console_entry_after_a_full_composition_judges_otto_env_by_discovery(
    tmp_path, init, reset
):
    out = _fresh(
        tmp_path,
        init,
        """
import contextlib, io
from otto.bootstrap import bootstrap
from otto.cli import main

bootstrap()
"""
        + ("from otto.bootstrap import invalidate; invalidate()" if reset else "")
        + """
sys.argv = ["otto", "env", "show"]
err = io.StringIO()
with contextlib.redirect_stderr(err):
    try:
        main.entry()
        out["exit"] = 0
    except SystemExit as exc:
        out["exit"] = exc.code or 0
out["stderr"] = err.getvalue()
""",
    )
    assert out["exit"] == 0, out["stderr"]
    assert "acme_init" not in out["stderr"]
    assert "no-such-command" not in out["stderr"]
    assert "nonexistent" not in out["stderr"]


# ── A static command under an init-free name dispatches, after a full composition ──


def test_a_static_command_shadowing_an_init_free_name_runs_after_a_full_composition(tmp_path):
    out = _fresh(
        tmp_path,
        _HEALTHY_INIT,
        """
import otto.cli.main as main

@main.app.command("env")
def static_env() -> None:
    out["static"] = "acme_init" in sys.modules

out["spec"] = main.dispatched_spec(["env"]) is None
sys.argv = ["otto", "env"]
try:
    main.entry()
except SystemExit as exc:
    out["exit"] = exc.code
""",
    )
    assert out["spec"] is True, "dispatched_spec named the registry's env, not the static one"
    assert out["static"] is True, "the static env ran without the init modules"


# ── An init-free command's failed parse looks the lab up over the discovered projects ──


@pytest.mark.parametrize("init", [_HEALTHY_INIT, _BROKEN_INIT], ids=["healthy", "broken"])
def test_an_unknown_lab_on_otto_envs_failed_parse_is_reported_without_the_init_modules(
    tmp_path, init
):
    """``otto --lab x env show --bogus``: the unknown lab is reported, no init module imported."""
    out = _fresh(
        tmp_path,
        init,
        """
unknown = CliRunner().invoke(otto.app, ["--lab", "no_such_lab", "env", "show", "--bogus"])
out["unknown"] = [unknown.exit_code, unknown.output, str(unknown.exception)]
out["known"] = app("--lab", "test_lab", "env", "show", "--bogus")
from otto.declared import published_stage
out["stage"] = published_stage()
""",
    )
    assert out["stage"] == "discovered", "the failed parse's lab lookup ran the init modules"
    # Raised to the boundary frame of otto.cli.main, which prints it as ``error: ...``.
    exit_code, output, raised = out["unknown"]
    assert exit_code == 1, output
    assert "no_such_lab" in raised
    assert "--bogus" not in output, "the unknown lab is reported in place of the parse error"
    exit_code, output = out["known"]
    assert exit_code == 2, output
    assert "No such option: --bogus" in output


# ── A static command an init module adds under an init-free name ──

_STATIC_ENV_INIT = """\
import otto


@otto.app.command("env")
def project_env() -> None:
    print("PROJECT-ENV")
"""
"""An init module that hangs a static ``env`` on ``otto.app``, past the registry's name rule."""


def test_a_static_command_an_init_module_adds_under_an_init_free_name_is_seen_only_after_it_ran(
    tmp_path,
):
    """Not supported, and documented so: only code that runs before the dispatch may shadow it.

    The console dispatches ``otto env`` without importing the init module, so
    otto's ``env`` runs; a program that composed everything first gets the
    module's static command. This pins the documented limit.
    """
    out = _fresh(
        tmp_path,
        _STATIC_ENV_INIT,
        """
import contextlib, io
from otto.cli import main

sys.argv = ["otto", "env", "show"]
stdout = io.StringIO()
with contextlib.redirect_stdout(stdout):
    try:
        main.entry()
    except SystemExit:
        pass
out["console"] = stdout.getvalue()
out["imported"] = "acme_init" in sys.modules

from otto.bootstrap import bootstrap
bootstrap()
out["composed"] = app("env")
""",
    )
    assert out["imported"] is False
    assert "PROJECT-ENV" not in out["console"]
    assert "no environment for this workspace" in out["console"]
    assert "PROJECT-ENV" in out["composed"][1]


_BACKEND_INIT = """\
from otto.labs import register_lab_repository
from otto.registry import Ref

register_lab_repository(
    "acme-json",
    config=Ref(target="otto.labs.json_repository:JsonLabSourceConfig"),
    factory=Ref(target="otto.labs.json_repository:_json_lab_source"),
)
"""
"""An init module that registers the source backend the project's only lab source names."""


def test_a_lab_only_an_init_registered_backend_reaches_leaves_otto_envs_parse_error(tmp_path):
    """Over the discovered projects the backend is unknown, so the lab check stands aside.

    The parse error stands (exit 2, ``No such option``), as for a lab that
    loads; the init module is not imported for it. A lab-bound command, which
    composes everything, finds the lab through the backend.
    """
    out = _fresh(
        tmp_path,
        _BACKEND_INIT,
        """
out["env"] = app("--lab", "test_lab", "env", "show", "--bogus")
unknown = CliRunner().invoke(otto.app, ["--lab", "no_such_lab", "env", "show", "--bogus"])
out["unknown"] = [unknown.exit_code, unknown.output, str(unknown.exception)]
from otto.declared import published_stage
out["stage"] = published_stage()
out["imported"] = "acme_init" in sys.modules
""",
        backend="acme-json",
    )
    assert out["stage"] == "discovered"
    assert out["imported"] is False
    exit_code, output = out["env"]
    assert exit_code == 2, output
    assert "No such option: --bogus" in output
    # The lab check cannot read the source, so an unknown lab is not told apart
    # from a known one here: the parse error stands for it too.
    exit_code, output, _ = out["unknown"]
    assert exit_code == 2, output
    assert "No such option: --bogus" in output


@pytest.mark.parametrize(
    "words",
    [
        ["-I", "acme", "probe", "--count", "2"],
        ["-l", "test_lab", "probe"],
        ["-I", "acme", "probe", "--help"],
    ],
)
def test_init_free_local_flags_with_selection(tmp_path, words):
    out = _fresh(
        tmp_path,
        _HEALTHY_INIT,
        """
from otto.cli.registry import register_cli_command
from dataclasses import dataclass
from otto.cli.invoke import prepare_command_target
@dataclass
class Knobs:
    count: int = 1

async def probe(knobs: Knobs):
    from otto.cli.invoke import offered_scope
    from otto.config._typer import get_current_context
    offered_scope(get_current_context())
    print(knobs.count)
register_cli_command("probe", prepare_command_target(probe, Knobs), lab_free=True, init_free=True)
out["run"] = app(*"""
        + repr(words)
        + """)
out["imported"] = "acme_init" in sys.modules
""",
    )
    assert out["run"][0] == 0, out
    assert not out["imported"]


@pytest.mark.parametrize("seam", ["products", "dev_tools"])
def test_host_after_env_resumes_custom_kind_registration(tmp_path, seam):
    out = _fresh(
        tmp_path,
        """
from otto.host.product import ShellProduct, register_product_kind
from otto.host.dev_tool import ShellTool, register_dev_tool_kind
register_product_kind("acme", ShellProduct.from_entry)
register_dev_tool_kind("acme", ShellTool.from_entry)
""",
        """
from otto.host.factory import create_host_from_dict
from otto.host.element import Element
out["env"] = app("env", "show")[0]
out["before"] = "acme_init" in sys.modules
host = create_host_from_dict({"ip":"10.0.0.1"}, element=Element(name="board"), lab_name="test_lab")
out["names"] = [item.name for item in host."""
        + seam
        + """]
""",
        extra=(
            f'[project]\nlab_patterns = [".*"]\n[[{seam}]]\n'
            'name = "demo"\nkind = "acme"\nartifact = "demo"'
        ),
    )
    assert out == {"env": 0, "before": False, "names": ["demo"]}


@pytest.mark.parametrize("warm", [False, True])
@pytest.mark.parametrize("lazy", [False, True])
def test_init_free_group_refuses_a_leaf_requiring_registered_options(tmp_path, warm, lazy):
    out = _fresh(
        tmp_path,
        _HEALTHY_INIT,
        """
import typer
from otto.bootstrap import bootstrap
from otto.cli.registry import register_cli_command
from typer.core import TyperGroup
lazy = """
        + repr(lazy)
        + """
class ProbeGroup(TyperGroup):
    def get_command(self, ctx, name):
        if lazy and name == "child":
            return typer.main.get_command(children)
        return super().get_command(ctx, name)
group = typer.Typer(cls=ProbeGroup)
children = typer.Typer() if lazy else group

@group.callback()
def root():
    pass

@children.command()
def child():
    pass

child.__cli_accepts_options__ = True
register_cli_command("probe", group, lab_free=True, init_free=True)
"""
        + ("bootstrap()" if warm else "")
        + """
result = CliRunner().invoke(otto.app, ["probe", "child"])
out["error"] = str(result.exception)
out["before"] = "acme_init" in sys.modules
""",
    )
    assert "init-free" in out["error"], out
    assert out["before"] is warm


@pytest.mark.parametrize(
    "reader", ["create_host_from_dict", "host_context", "host_identity", "validate_host_dict"]
)
def test_host_after_env_resumes_before_profile_resolution(tmp_path, reader):
    out = _fresh(
        tmp_path,
        """
from otto.host.os_profile import register_os_profile
register_os_profile("acme", "unix")
""",
        """
from otto.host import factory
from otto.host.element import Element
out["env"] = app("env", "show")[0]
out["before"] = "acme_init" in sys.modules
read = getattr(factory, """
        + repr(reader)
        + """)
host = read(host_data={"ip":"10.0.0.1", "os_type":"acme"}, element=Element(name="board"))
out["after"] = "acme_init" in sys.modules
if read is factory.create_host_from_dict:
    out["id"] = host.id
""",
    )
    assert out["env"] == 0
    assert out["before"] is False
    assert out["after"] is True
    if reader == "create_host_from_dict":
        assert out["id"] == "board"


@pytest.mark.parametrize("entry", ["env show", "env nonexistent", "skill x"])
def test_init_free_entries_judged_at_registration(tmp_path, entry):
    out = _fresh(
        tmp_path,
        _BAD_OPTIONS_INIT.replace("no-such-command", entry),
        """
from otto.bootstrap import bootstrap
from otto.cli.registry import check_option_entries
result = bootstrap()
check_option_entries(result)
check_option_entries(result)
out["errors"] = list(map(str, result.errors))
out["env"] = app("env", "show")
""",
    )
    assert sum(entry in error for error in out["errors"]) == 1, out
    assert out["env"][0] == 0, out


def test_other_group_help_preserves_discovery(tmp_path):
    out = _fresh(
        tmp_path,
        _BAD_OPTIONS_INIT.replace("no-such-command", "cache nonexistent"),
        """
from otto.bootstrap import bootstrap, invalidate
from otto.declared import published_result
bootstrap()
invalidate()
out["first"] = app("env", "show")
discovery = published_result()
out["help"] = app("cache", "--help")
out["errors"] = list(map(str, discovery.errors))
out["registered"] = list(map(str, published_result().errors))
out["last"] = app("env", "show")
""",
    )
    assert out["first"][0] == out["help"][0] == out["last"][0] == 0, out
    assert out["errors"] == [], out
    assert sum("nonexistent" in e for e in out["registered"]) == 1, out
    assert "nonexistent" not in out["last"][1]


@pytest.mark.parametrize("console", [False, True])
def test_env_then_project_dispatch(tmp_path, console):
    out = _fresh(
        tmp_path,
        _HEALTHY_INIT,
        """
out["env"] = app("env", "show")
assert "acme_init" not in sys.modules
"""
        + (
            """
from otto.cli import main
sys.argv = ["otto", "acme-probe"]
try:
    main.entry()
    out["exit"] = 0
except SystemExit as exc:
    out["exit"] = exc.code or 0
"""
            if console
            else 'out["exit"] = app("acme-probe")[0]'
        ),
    )
    assert out["env"][0] == out["exit"] == 0, out


def test_cold_help_warns_once_for_init_free_group_entry(tmp_path):
    out = _fresh(
        tmp_path,
        _BAD_OPTIONS_INIT.replace("no-such-command", "env show"),
        """
import contextlib, io
from otto.cli import main
sys.argv = ["otto", "--help"]
err = io.StringIO()
with contextlib.redirect_stderr(err):
    try:
        main.entry()
        out["exit"] = 0
    except SystemExit as exc:
        out["exit"] = exc.code or 0
out["stderr"] = err.getvalue()
""",
    )
    assert out["exit"] == 0, out
    assert out["stderr"].count("does not accept registered options") == 1, out


@pytest.mark.parametrize("intervening", [False, True])
def test_direct_dispatch_judges_registration_after_discovery(tmp_path, intervening):
    out = _fresh(
        tmp_path,
        _HEALTHY_INIT + _BAD_OPTIONS_INIT.replace("no-such-command", "env show"),
        """
from otto.declared import published_result
out["first"] = app("env", "show")
if """
        + repr(intervening)
        + """:
    from otto.declared import get_projects
    get_projects()
out["probe"] = app("acme-probe")
out["errors"] = list(map(str, published_result().errors))
out["last"] = app("env", "show")
""",
    )
    assert out["first"][0] == out["last"][0] == 0, out
    assert sum("env show" in error for error in out["errors"]) == 1, out


def test_cold_direct_dispatch_judges_registered_options(tmp_path):
    out = _fresh(
        tmp_path,
        _BAD_OPTIONS_INIT,
        """
from otto.declared import published_result
out["lab"] = app("lab", "list")
out["errors"] = list(map(str, published_result().errors))
""",
    )
    assert sum("no-such-command" in error for error in out["errors"]) == 1, out
    assert out["lab"][0] == 1, out
