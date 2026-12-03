"""A run's output directory holds a ``command`` file: how the run was started (#1538).

A subprocess, like ``test_entry_tracebacks.py``: the file records the command
line ``entry()`` received, which no ``CliRunner`` reaches, and it must be on
disk however the process ends.
"""

import os
import shlex
import subprocess
import sys

import pytest

from otto.cli.invoke import CommandLevel, MaskedSpellings, command_line_text
from otto.config.env import is_otto_env_var
from tests._fixtures.labdata import write_lab_json
from tests._fixtures.project_scaffold import make_project

_ENTRY = [sys.executable, "-c", "from otto.cli.main import entry; entry()"]
_RUN_TIMEOUT = 120
"""Seconds one ``otto`` subprocess may take: a wedged exit fails the test, never the lane."""

_SECRET = "s3cret-value"

_INIT = """\
from typing import Annotated

import pydantic
import typer

import otto
from otto.cli.registry import cli_command


@otto.options(verbs=["show", "crash"])
class Tok:
    token: Annotated[
        pydantic.SecretStr, typer.Option("--token", "-t", help="A token.", envvar="OTTO_ACME_TOKEN")
    ] = pydantic.SecretStr("")


@cli_command(name="show")
async def show(label: str = "plain") -> None:
    pass


@cli_command(name="plain")
async def plain() -> None:
    pass


@cli_command(name="crash")
async def crash() -> None:
    raise RuntimeError("after the output directory exists")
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
            }
        ],
    )
    project = make_project(
        tmp_path / "sut",
        name="acme",
        extra=(
            'libs = ["lib"]\ninit = ["acme_cmd_init"]\n\n'
            '[[lab.sources]]\nbackend = "json"\npaths = ["../lab_data"]'
        ),
        files={"lib/acme_cmd_init.py": _INIT},
    )
    env = {k: v for k, v in os.environ.items() if not is_otto_env_var(k)}
    env["OTTOPATH"] = str(project)
    env["OTTO_HOME"] = str(tmp_path / "home")
    env["OTTO_XDIR"] = str(tmp_path / "xdir")
    return tmp_path, env


def _command_file(
    workspace, *argv: str, **extra_env: str
) -> "tuple[subprocess.CompletedProcess[str], str]":
    """Run ``otto <argv>``; return the process and its one run's ``command`` file."""
    tmp_path, env = workspace
    p = subprocess.run(
        [*_ENTRY, *argv],
        env={**env, **extra_env},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=_RUN_TIMEOUT,
    )
    files = sorted((tmp_path / "xdir").glob("*/*/command"))
    assert len(files) == 1, f"expected one command file, found {files}\n{p.stdout}\n{p.stderr}"
    return p, files[0].read_text(encoding="utf-8")


def _argv_of(text: str) -> "list[str]":
    """The arguments after the program name, with the ``NAME=value`` assignments dropped."""
    words = shlex.split(text)
    while words and "=" in words[0] and words[0].split("=", 1)[0].isidentifier():
        words.pop(0)
    return words[1:]


def test_the_command_file_holds_the_arguments_as_entered(workspace):
    argv = ["--lab", "test_lab", "-R", "show", "--label", "two words and a 'quote'"]
    p, text = _command_file(workspace, *argv)

    assert p.returncode == 0, p.stderr
    assert text.endswith("\n"), text
    assert text.count("\n") == 1, text
    assert _argv_of(text) == argv


def test_every_otto_variable_is_recorded_and_no_other(workspace):
    p, text = _command_file(
        workspace, "-R", "show", OTTO_LAB="test_lab", OTTO_LOG_DAYS="3", NOT_OTTOS="kept-out"
    )

    assert p.returncode == 0, p.stderr
    words = shlex.split(text)
    assert "OTTO_LAB=test_lab" in words
    assert "OTTO_LOG_DAYS=3" in words
    assert any(word.startswith("OTTOPATH=") for word in words)
    assert "NOT_OTTOS" not in text


def test_a_secret_option_value_never_reaches_the_file(workspace):
    p, text = _command_file(workspace, "--lab", "test_lab", "-R", "show", "--token", _SECRET)

    assert p.returncode == 0, p.stderr
    assert _SECRET not in text
    assert _argv_of(text) == ["--lab", "test_lab", "-R", "show", "--token", "<hidden>"]


def test_a_run_that_fails_after_its_directory_exists_keeps_the_file(workspace):
    p, text = _command_file(workspace, "--lab", "test_lab", "-R", "crash")

    assert p.returncode == 1, p.stderr
    assert _argv_of(text) == ["--lab", "test_lab", "-R", "crash"]


def test_a_secret_given_through_its_variable_is_hidden_too(workspace):
    p, text = _command_file(workspace, "--lab", "test_lab", "-R", "show", OTTO_ACME_TOKEN=_SECRET)

    assert p.returncode == 0, p.stderr
    assert _SECRET not in text
    assert "OTTO_ACME_TOKEN=<hidden>" in shlex.split(text)


def test_a_variable_otto_cannot_vouch_for_has_its_value_hidden(workspace):
    """``plain`` offers no option that reads the token: otto cannot tell it is not a secret."""
    p, text = _command_file(
        workspace, "--lab", "test_lab", "-R", "plain", OTTO_ACME_TOKEN=_SECRET, OTTO_WHATEVER="x"
    )

    assert p.returncode == 0, p.stderr
    assert _SECRET not in text
    words = shlex.split(text)
    assert "OTTO_ACME_TOKEN=<hidden>" in words
    assert "OTTO_WHATEVER=<hidden>" in words
    # otto's own settings keep their values.
    assert any(word.startswith("OTTO_XDIR=/") for word in words), words


_ROOT = CommandLevel(
    valued_short=frozenset({"-l", "-x"}), valued_long=frozenset({"--lab", "--xdir"})
)
"""otto's root as these tests model it: ``-l``/``--lab`` and ``-x``/``--xdir`` take a value."""

_MASKED = MaskedSpellings(
    levels=(
        _ROOT,
        CommandLevel(
            name="show", masked=frozenset({"--token", "-t"}), valued_short=frozenset({"-d"})
        ),
    ),
    shown=frozenset({"OTTO_LAB"}),
)


@pytest.mark.parametrize(
    ("argv", "kept"),
    [
        pytest.param(["--token", _SECRET], ["--token", "<hidden>"], id="separate"),
        pytest.param([f"--token={_SECRET}"], ["--token=<hidden>"], id="joined-long"),
        pytest.param([f"-t{_SECRET}"], ["-t<hidden>"], id="joined-short"),
        pytest.param(["-t", "3", "--days", "3"], ["-t", "<hidden>", "--days", "3"], id="same-text"),
        pytest.param(["--", "--token", "x"], ["--", "--token", "x"], id="after-double-dash"),
        pytest.param(["-Rt", _SECRET], ["-Rt", "<hidden>"], id="bundled-short"),
        pytest.param([f"-Rt{_SECRET}"], ["-Rt<hidden>"], id="bundled-joined"),
        pytest.param(["-R", "-v"], ["-R", "-v"], id="unmasked-short"),
        pytest.param([f"-xt{_SECRET}"], ["-xt<hidden>"], id="bundled-after-a-leaf-boolean"),
        pytest.param(["-dtx"], ["-dtx"], id="a-leaf-value-ends-the-bundle"),
    ],
)
def test_only_the_value_after_a_masked_flag_is_hidden(argv, kept):
    """The rule ``--dry-run``'s line applies: the flag stays, its value is hidden.

    The leaf's ``-x`` is a boolean here, though the root's ``-x`` takes a
    value: a word is judged by its own level's spellings.
    """
    env = {"OTTO_LAB": "3", "OTTO_T": "3", "HOME": "/h"}
    text = command_line_text(["/usr/bin/otto", "show", *argv], env, _MASKED)

    assert shlex.split(text) == ["OTTO_LAB=3", "OTTO_T=<hidden>", "otto", "show", *kept]


@pytest.mark.parametrize(
    ("argv", "kept"),
    [
        pytest.param(["-Rt", "show"], ["-Rt", "show"], id="the-root-s-own-t-is-no-secret"),
        pytest.param(["-ltest_lab", "show"], ["-ltest_lab", "show"], id="root-joined-value"),
        pytest.param(
            ["--lab", "show", "show", "-t", "x"],
            ["--lab", "show", "show", "-t", "<hidden>"],
            id="a-value-named-like-the-leaf-is-a-value",
        ),
        pytest.param(
            ["-l", "show", "show", f"-t{_SECRET}"],
            ["-l", "show", "show", "-t<hidden>"],
            id="a-short-value-named-like-the-leaf",
        ),
    ],
)
def test_the_leaf_s_masked_flags_apply_only_after_its_name(argv, kept):
    text = command_line_text(["/usr/bin/otto", *argv], {}, _MASKED)

    assert shlex.split(text) == ["otto", *kept]


def test_a_hidden_variable_is_quoted_so_the_line_pastes_into_a_shell():
    text = command_line_text(["/usr/bin/otto", "show"], {"OTTO_T": "x"}, _MASKED)

    assert text == "OTTO_T='<hidden>' otto show\n"


def test_python_dash_m_otto_is_recorded_as_such():
    text = command_line_text(["/site-packages/otto/__main__.py", "show"], {}, MaskedSpellings())
    assert text == "python -m otto show\n"
