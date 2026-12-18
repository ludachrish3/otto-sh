"""A command's bootstrap requirement: an init-free command imports no project init module.

``CommandSpec.init_free`` is the one declaration, and ``otto.cli.main.entry``
the one reader: it reads the command the console words dispatch
(:func:`otto.cli.main.dispatched_spec`) before it composes anything, and an
init-free command is dispatched over the discovered projects alone. The
subprocess tests run the real console entry, because that is where the
decision is made, and compare each init-free run with the same command run
after a full composition: the output is the same, and only the full one
imported the init module.
"""

import json
import os
import subprocess
import sys

import click
import pytest
import typer

from otto.cli.main import ROOT_ACTION_PARAMS, ROOT_LISTINGS, app, dispatched_spec
from otto.cli.registry import CLI_COMMANDS, register_cli_command
from otto.config.env import is_otto_env_var
from otto.registry import RegistrationRefused, registering_project
from tests._fixtures.project_scaffold import make_project

_ENTRY = "from otto.cli.main import entry; entry()"

_FULL_ENTRY = "import otto.cli.main as m; m.dispatched_spec = lambda argv: None; m.entry()"
"""The same entry with the requirement unread: every command composes everything."""

_RUN_TIMEOUT = 120
"""Seconds one ``otto`` subprocess may take: a wedged exit fails the test, never the lane."""


# ── Which command the words dispatch ─────────────────────────────────────────


@pytest.mark.parametrize(
    ("argv", "name"),
    [
        (["env", "show"], "env"),
        (["env", "--help"], "env"),
        (["-l", "unix", "-n", "env", "show"], "env"),
        (["--log-level", "debug", "env"], "env"),
        # A root option's value is never the command: -x takes "env" here.
        (["-x", "env", "host", "local", "exec", "true"], "host"),
        (["--lab=env", "run", "x"], "run"),
    ],
)
def test_the_dispatched_command_is_read_by_the_roots_own_grammar(argv, name):
    spec = dispatched_spec(argv)
    assert spec is not None
    assert spec.name == name


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--help"],
        ["-h", "env"],
        ["--list-products", "env", "show"],
        ["--list-tools", "env"],
        ["--no-such-flag", "env"],
        ["not-a-command"],
    ],
)
def test_no_command_is_named_when_none_is_dispatched_or_a_root_option_acts(argv):
    assert dispatched_spec(argv) is None


@pytest.mark.parametrize(
    ("argv", "opts"),
    [
        (["--lab", "x", "--no-such-flag", "env"], {"labs": ["x"]}),
        (["--no-such-flag", "env"], {}),
        (["env", "--lab"], {}),
        (["--lab"], {}),
    ],
)
def test_a_refused_word_ends_the_root_reading_without_raising(argv, opts):
    """The probe is resilient: the options before the refused word, no words from it on."""
    root = typer.main.get_command(app)
    words = root.root_words(argv, info_name=None)
    assert words.opts == opts
    assert words.rest == (["env", "--lab"] if argv[0] == "env" else [])


def test_the_acting_root_parameters_are_root_parameters():
    """Each name in ROOT_ACTION_PARAMS is a parameter of the root group, so the check can fire."""
    root = typer.main.get_command(app)
    names = {p.name for p in root.get_params(click.Context(root))}
    assert names >= ROOT_ACTION_PARAMS


def test_every_root_listing_option_acts_in_place_of_the_command():
    """A new ``--list-*`` root option is one of ROOT_LISTINGS, so the console composes for it."""
    root = typer.main.get_command(app)
    listings = {
        p.name
        for p in root.get_params(click.Context(root))
        if any(opt.startswith("--list-") for opt in getattr(p, "opts", ()))
    }
    assert listings == set(ROOT_LISTINGS)
    assert listings <= ROOT_ACTION_PARAMS


def test_env_is_init_free_and_lab_bound_commands_are_not():
    assert CLI_COMMANDS.get("env").init_free
    assert CLI_COMMANDS.get("skill").init_free
    for name in ("run", "test", "host", "lab", "cache", "init", "schema"):
        assert not CLI_COMMANDS.get(name).init_free, name


def _replace_env(route: str) -> None:
    if route == "unregister-then-register":
        CLI_COMMANDS.unregister(name="env")
        register_cli_command("env", lambda: None, lab_free=True)
    else:
        register_cli_command("env", lambda: None, lab_free=True, overwrite=True)


@pytest.mark.parametrize("route", ["overwrite", "unregister-then-register"])
def test_a_project_cannot_take_an_init_free_name_by_either_route(route):
    """``otto env`` would never import the init module, so its registration is refused."""
    with (
        registering_project("acme"),
        pytest.raises(RegistrationRefused, match="otto env is init-free"),
    ):
        _replace_env(route)
    if route == "overwrite":
        assert CLI_COMMANDS.origin(name="env") == "otto.cli.builtin_commands"


@pytest.mark.parametrize("route", ["overwrite", "unregister-then-register"])
def test_code_outside_a_project_may_replace_an_init_free_command_by_either_route(route):
    """An embedder's registration runs before the dispatch reads it, so it is what dispatches."""
    _replace_env(route)
    assert not CLI_COMMANDS.get("env").init_free
    assert dispatched_spec(["env"]) is CLI_COMMANDS.get("env")


def test_a_project_cannot_unregister_an_init_free_command():
    """``otto env`` still runs on the console, so an init module's removal of it is refused."""
    with registering_project("acme"), pytest.raises(RegistrationRefused, match="removal"):
        CLI_COMMANDS.unregister(name="env")
    assert CLI_COMMANDS.get("env").init_free


def test_a_name_whose_init_free_command_was_replaced_is_free_for_a_project():
    """Judged by the stored command: once it is not init-free, a project may take the name."""
    register_cli_command("env", lambda: None, lab_free=True, overwrite=True)

    with registering_project("acme"):
        register_cli_command("env", lambda: None, lab_free=True, overwrite=True)
        CLI_COMMANDS.unregister(name="env")

    assert "env" not in CLI_COMMANDS


def test_an_init_free_name_leaves_nothing_behind_once_its_command_is_gone():
    """No record outlives the command: its name is free once it is unregistered."""
    register_cli_command("acme-free", lambda: None, lab_free=True, init_free=True)
    CLI_COMMANDS.unregister(name="acme-free")

    with registering_project("acme"):
        register_cli_command("acme-free", lambda: None, lab_free=True)

    assert CLI_COMMANDS.project(name="acme-free") == "acme"


@pytest.mark.parametrize(
    "kwargs", [{"lab_free": False}, {"lab_free": True, "accepts_options": True}]
)
def test_init_free_requires_no_lab_or_registered_options(kwargs):
    with pytest.raises(RegistrationRefused, match="init-free"):
        register_cli_command("acme-free", lambda: None, init_free=True, **kwargs)


def test_a_project_cannot_declare_its_own_command_init_free():
    with registering_project("acme"):
        with pytest.raises(RegistrationRefused, match="init-free"):
            register_cli_command("acme-free", lambda: None, lab_free=True, init_free=True)
        register_cli_command("acme-free", lambda: None, lab_free=True)
        register_cli_command("acme-free", lambda: None, lab_free=True, overwrite=True)
        CLI_COMMANDS.unregister(name="acme-free")


# ── The real entry: output unchanged, the init module never imported ─────────


@pytest.fixture
def workspace(tmp_path):
    """A project whose init module writes a sentinel file when it is imported."""
    sentinel = tmp_path / "init-imported"
    project = make_project(
        tmp_path / "sut",
        name="acme",
        extra='libs = ["lib"]\ninit = ["acme_init"]\n',
        files={
            "lib/acme_init.py": (
                f"import pathlib\npathlib.Path({str(sentinel)!r}).write_text('x')\n"
            )
        },
    )
    env = {k: v for k, v in os.environ.items() if not is_otto_env_var(k)}
    env["OTTOPATH"] = str(project)
    env["OTTO_HOME"] = str(tmp_path / "home")
    env["OTTO_XDIR"] = str(tmp_path / "xdir")
    env["COLUMNS"] = "120"
    return tmp_path, env, sentinel


def _otto(workspace, script: str, *argv: str) -> "subprocess.CompletedProcess[str]":
    tmp_path, env, _ = workspace
    return subprocess.run(
        [sys.executable, "-c", script, *argv],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=_RUN_TIMEOUT,
    )


@pytest.mark.parametrize("argv", [["env", "show"], ["env", "--help"], ["-n", "env", "show"]])
def test_an_init_free_command_prints_what_a_full_composition_prints(workspace, argv):
    _, _, sentinel = workspace

    full = _otto(workspace, _FULL_ENTRY, *argv)
    assert sentinel.exists(), "the full composition never imported the init module"
    sentinel.unlink()

    init_free = _otto(workspace, _ENTRY, *argv)

    assert not sentinel.exists(), "otto env imported the project's init module"
    assert (init_free.returncode, init_free.stdout, init_free.stderr) == (
        full.returncode,
        full.stdout,
        full.stderr,
    )


def test_a_command_that_needs_the_registered_world_still_imports_it(workspace):
    _, _, sentinel = workspace

    p = _otto(workspace, _ENTRY, "cache", "info")

    assert p.returncode == 0, p.stderr
    assert sentinel.exists()


def test_a_root_listing_before_an_init_free_command_imports_it(workspace):
    """``--list-products`` acts in place of the command and reads the registered providers."""
    _, _, sentinel = workspace

    _otto(workspace, _ENTRY, "--list-products", "env", "show")

    assert sentinel.exists()


def test_a_broken_init_module_does_not_stop_otto_env(tmp_path):
    """The environment is what makes an init module importable, so env runs without it."""
    project = make_project(
        tmp_path / "sut",
        name="acme",
        extra='libs = ["lib"]\ninit = ["acme_init"]\n',
        files={"lib/acme_init.py": "import a_dependency_env_sync_installs\n"},
    )
    env = {k: v for k, v in os.environ.items() if not is_otto_env_var(k)}
    env["OTTOPATH"] = str(project)
    env["OTTO_HOME"] = str(tmp_path / "home")
    p = _otto((tmp_path, env, None), _ENTRY, "env", "show")

    assert p.returncode == 0, p.stdout + p.stderr
    assert "failed to load" not in p.stderr
    assert "no environment for this workspace" in p.stdout


# ── A program that drives otto.app directly, never through entry() ──────────

_APP = """
import json
import sys

import otto
from typer.testing import CliRunner

result = CliRunner().invoke(otto.app, sys.argv[1:])
print(json.dumps([result.exit_code, repr(result.exception), result.output]))
"""
"""Drive the public ``otto.app`` with the given words in a fresh interpreter.

No ``entry()``, so nothing composes before the command: the preamble's gates
are the only ask (``otto.cli.invoke.composition_for``), and a fresh
interpreter has not loaded the composition root for them."""


def test_otto_app_runs_an_init_free_command_without_its_init_modules(workspace):
    _, _, sentinel = workspace

    p = _otto(workspace, _APP, "env", "show")

    assert p.returncode == 0, p.stderr
    exit_code, exception, output = json.loads(p.stdout.strip().splitlines()[-1])
    assert [exit_code, exception] == [0, "None"]
    assert "no environment for this workspace" in output
    assert not sentinel.exists(), "otto.app's env show imported the project's init module"


def test_otto_app_composes_everything_for_a_command_that_needs_it(workspace):
    _, _, sentinel = workspace

    p = _otto(workspace, _APP, "lab", "list")

    assert p.returncode == 0, p.stderr
    exit_code, exception, _ = json.loads(p.stdout.strip().splitlines()[-1])
    assert [exit_code, exception] == [0, "None"]
    assert sentinel.exists()


# ── What otto env does not judge: the init modules' world and the checks over it ──

_LIBS_PROBE = """
import os
import sys
from otto.cli.main import entry

try:
    entry()
finally:
    print("LIBS-ON-PATH", os.environ["ACME_LIB"] in sys.path, file=sys.stderr)
"""
"""The real entry, then whether a project's ``libs`` directory was put on ``sys.path``."""

_SKIPPED = {
    "os-profiles-meaning": (
        '[os_profiles.broken]\nbase = "windows"\n',
        {},
        "[os_profiles.broken] in project 'acme'",
    ),
    "unscoped-provider": (
        '\n[[products]]\nname = "pin-entry"\nkind = "noop"\n',
        {},
        "lab_patterns",
    ),
    "empty-host-patterns": (
        (
            '[project]\nlab_patterns = [".*"]\nhost_patterns = []\n\n'
            '[[products]]\nname = "pin-entry"\nkind = "noop"\n'
        ),
        {},
        "empty [project] host_patterns in\n.otto/settings.toml",
    ),
    "options-entry": (
        'libs = ["lib"]\ninit = ["acme_init"]\n',
        {
            "lib/acme_init.py": (
                "import dataclasses\nfrom otto.params import register_options\n\n\n"
                "@dataclasses.dataclass\nclass AcmeOptions:\n    pass\n\n\n"
                'register_options(AcmeOptions, verbs=["no-such-command"])\n'
            )
        },
        "otto has no command 'no-such-command'",
    ),
}


@pytest.mark.parametrize("case", list(_SKIPPED))
def test_otto_env_skips_what_only_the_registered_world_finds(tmp_path, case):
    """Each finding a full composition reports is absent under ``otto env``, which still runs."""
    extra, files, finding = _SKIPPED[case]
    project = make_project(tmp_path / "sut", name="acme", extra=extra, files=files)
    env = {k: v for k, v in os.environ.items() if not is_otto_env_var(k)}
    env["OTTOPATH"] = str(project)
    env["OTTO_HOME"] = str(tmp_path / "home")
    env["COLUMNS"] = "200"
    workspace = (tmp_path, env, None)

    full = _otto(workspace, _ENTRY, "cache", "info")
    init_free = _otto(workspace, _ENTRY, "env", "show")

    assert finding in full.stdout + full.stderr, full.stdout + full.stderr
    assert init_free.returncode == 0, init_free.stdout + init_free.stderr
    assert finding not in init_free.stdout + init_free.stderr
    assert "no environment for this workspace" in init_free.stdout


def test_otto_env_does_not_put_a_projects_libs_on_sys_path(tmp_path):
    project = make_project(tmp_path / "sut", name="acme", extra='libs = ["lib"]\n')
    (project / "lib").mkdir()
    env = {k: v for k, v in os.environ.items() if not is_otto_env_var(k)}
    env["OTTOPATH"] = str(project)
    env["ACME_LIB"] = str(project / "lib")
    env["OTTO_HOME"] = str(tmp_path / "home")
    workspace = (tmp_path, env, None)

    full = _otto(workspace, _LIBS_PROBE, "cache", "info")
    init_free = _otto(workspace, _LIBS_PROBE, "env", "show")

    assert "LIBS-ON-PATH True" in full.stderr, full.stderr
    assert "LIBS-ON-PATH False" in init_free.stderr, init_free.stderr


# ── The patch seam: a stand-in for otto.bootstrap.bootstrap is the composition ──


@pytest.mark.parametrize("argv", [["env", "show"], ["cache", "info"]])
def test_a_zero_argument_bootstrap_stand_in_answers_every_command(monkeypatch, tmp_path, argv):
    """``bootstrap`` is the documented seam: its stand-in answers an init-free command too."""
    from typer.testing import CliRunner

    from tests._fixtures.bootstrap_seam import patch_bootstrap

    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    patch_bootstrap(monkeypatch, [])
    discovered = []
    monkeypatch.setattr("otto.bootstrap._discover", lambda: discovered.append(1))

    result = CliRunner().invoke(app, argv)

    assert result.exception is None or isinstance(result.exception, SystemExit), repr(
        result.exception
    )
    assert result.exit_code == 0, result.output
    assert discovered == [], "the real discovery ran beside the stand-in"
