"""Run otto's root app in-process over a real project on disk, as a user would from its directory.

The docs' example projects and the projects ``otto init`` scaffolds are held
to what the CLI prints for them. :func:`copy_project` puts a copy of one where
``OTTOPATH`` names it and makes it the cwd; :func:`invoke_app` runs one
``otto`` command through the root app over a fresh composition root.
:func:`option_flags` and :func:`logged` read what such a command printed.
"""

import re
from pathlib import Path

import pytest
import typer
from click.testing import Result
from typer.testing import CliRunner

from tests._fixtures.entry_runner import in_shell_order
from tests._fixtures.project_scaffold import copy_sample_project

_runner = CliRunner()


def copy_project(project: Path, name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Copy *project* to ``tmp_path/name``, the only project ``OTTOPATH`` names, as the cwd."""
    root = copy_sample_project(project, tmp_path / name)
    monkeypatch.setenv("OTTOPATH", str(root))
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.delenv("OTTO_LAB", raising=False)
    monkeypatch.chdir(root)
    return root


def invoke_app(*args: str) -> Result:
    """Run ``otto ARGS`` through the root app over a fresh composition root; return the result.

    The root app alone, not the console script: a labless command run this
    way (``otto test --help``, ``otto cov get --help``) never imports the
    projects' init modules, so the flags of the options classes they register
    are missing. The console script's ``entry()`` bootstraps first and imports
    them; a test that needs them runs through
    :func:`tests._fixtures.entry_runner.otto_cli`. The root conftest
    snapshot-restores bootstrap's caches around each test, so the reset here
    touches only this test's state. The capture reads as a terminal would
    (:func:`tests._fixtures.entry_runner.in_shell_order`).
    """
    from otto import bootstrap
    from otto.cli.main import app

    bootstrap._reset()
    command = typer.main.get_command(app)
    # The name the runner would give the app itself, so usage lines read the same.
    prog_name = _runner.get_default_prog_name(command)
    wrapper = typer.Typer()

    @wrapper.command()
    def otto_app() -> None:
        with pytest.MonkeyPatch.context() as patch:
            in_shell_order(patch, lambda: command.main(args=list(args), prog_name=prog_name))

    return _runner.invoke(wrapper, [])


def option_flags(output: str, prefix: str) -> set[str]:
    """The ``--<prefix>-*`` flags a help screen's option rows show."""
    return set(re.findall(rf"^│ (--{prefix}-[a-z]+) ", output, re.MULTILINE))


def logged(output: str, message: str) -> int:
    """How many of a run's console log lines say exactly *message*.

    A console log line is a level word followed by the message
    (``INFO     HELLO, YOU``); only the message is compared.
    """
    return sum(line.strip().split(maxsplit=1)[1:] == [message] for line in output.splitlines())
