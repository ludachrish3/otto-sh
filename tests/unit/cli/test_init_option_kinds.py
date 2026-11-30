"""A project ``otto init`` scaffolds offers each kind of options class on its own commands.

The init module declares four classes: one for every command, one for
``otto test``, one for every instruction and one for a single instruction.
Each test scaffolds real projects with what ``otto init --all`` writes, names
them on ``OTTOPATH`` and runs otto over them through the console script's
``entry()`` (:func:`~tests._fixtures.entry_runner.otto_cli`), so what is
checked is what a user of a new project sees. The field and instruction
names carry the project's prefix, which is what lets two scaffolded projects
share one ``OTTOPATH``.
"""

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from otto.init import InitConfig
from otto.init.scaffolder import scaffold, scaffold_candidates
from tests._fixtures.entry_runner import CliRun
from tests._fixtures.example_project import logged, option_flags

Otto = Callable[..., CliRun]


def _init(parent: Path, name: str, *, inline_hosts: bool = False) -> Path:
    """Scaffold into ``parent/name`` what ``otto init --all --name NAME`` writes; return it.

    The library's call, which the command makes: one in-process ``otto init``
    would compose the run's projects before ``OTTOPATH`` names the new one,
    and every later ``entry()`` in the test would read that composition.
    """
    root = parent / name
    root.mkdir()
    areas = scaffold_candidates(root, all_areas=True, inline_hosts=inline_hosts)
    scaffold(InitConfig.for_project(root, name=name, inline_hosts=inline_hosts), areas=areas)
    return root


@pytest.fixture
def widget(otto_cli: Otto, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project scaffolded as ``widget``, the only one ``OTTOPATH`` names, as the cwd.

    It takes ``otto_cli`` first, which clears every otto variable this sets.
    """
    root = _init(tmp_path, "widget")
    monkeypatch.setenv("OTTOPATH", str(root))
    monkeypatch.chdir(root)
    return root


@pytest.mark.parametrize(
    ("argv", "flags"),
    [
        (["test", "--help"], {"--widget-message", "--widget-note"}),
        (
            ["--lab", "example_lab", "run", "widget-smoke", "--help"],
            {"--widget-message", "--widget-loud", "--widget-times"},
        ),
        (
            ["--lab", "example_lab", "run", "widget-wave", "--help"],
            {"--widget-message", "--widget-loud"},
        ),
        (["--lab", "example_lab", "host", "local", "exec", "--help"], {"--widget-message"}),
        (["cov", "get", "--help"], {"--widget-message"}),
    ],
    ids=["test", "run-smoke", "run-wave", "host-exec", "cov-get"],
)
def test_each_command_offers_the_flags_of_its_kinds(
    widget: Path, otto_cli: Otto, argv: "list[str]", flags: "set[str]"
) -> None:
    ran = otto_cli(argv)
    assert ran.code == 0, ran.stdout + ran.stderr
    assert option_flags(ran.stdout, "widget") == flags, ran.stdout


def test_one_instructions_flag_is_refused_on_another(widget: Path, otto_cli: Otto) -> None:
    ran = otto_cli(["--lab", "example_lab", "run", "widget-wave", "--widget-times", "2"])
    assert ran.code == 2, ran.stdout + ran.stderr
    assert "No such option" in ran.text


def test_the_scaffolded_instructions_run_hostless(widget: Path, otto_cli: Otto) -> None:
    """``widget-smoke`` reads all three of its classes.

    ``otto test`` over the scaffold, which reads the two classes the tests
    import, runs in ``tests/e2e/test_init_e2e.py``: its pytest session cannot
    nest in this one.
    """
    ran = otto_cli(
        ["--lab", "example_lab", "run", "widget-smoke", "--widget-times", "2", "--widget-loud"]
    )
    assert ran.code == 0, ran.stdout + ran.stderr
    assert logged(ran.stdout, "HELLO FROM WIDGET") == 2, ran.stdout


def test_two_scaffolded_projects_share_one_ottopath(
    otto_cli: Otto, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``alpha`` and ``beta`` both take part, and their flags and instructions never collide.

    Both keep their hosts inline: two three-file projects declare two
    different ``[inventory]`` tables, and a process has one inventory.
    """
    alpha = _init(tmp_path, "alpha", inline_hosts=True)
    beta = _init(tmp_path, "beta", inline_hosts=True)
    monkeypatch.setenv("OTTOPATH", os.pathsep.join([str(alpha), str(beta)]))
    monkeypatch.chdir(tmp_path)

    ran = otto_cli(["run", "--list-instructions"])
    assert ran.code == 0, ran.stdout + ran.stderr
    for name in ("alpha-smoke", "alpha-wave", "beta-smoke", "beta-wave"):
        assert name in ran.stdout, ran.stdout
    assert ": failed to load " not in ran.stderr, ran.stderr  # otto.config.scope.BootstrapError

    ran = otto_cli(["test", "--help"])
    assert ran.code == 0, ran.stdout + ran.stderr
    assert option_flags(ran.stdout, "alpha") | option_flags(ran.stdout, "beta") == {
        "--alpha-message",
        "--alpha-note",
        "--beta-message",
        "--beta-note",
    }

    ran = otto_cli(
        ["--lab", "example_lab", "run", "alpha-smoke", "--alpha-times", "2", "--alpha-loud"]
    )
    assert ran.code == 0, ran.stdout + ran.stderr
    assert logged(ran.stdout, "HELLO FROM ALPHA") == 2, ran.stdout

    ran = otto_cli(["--lab", "example_lab", "run", "beta-wave", "--alpha-times", "2"])
    assert ran.code == 2, ran.stdout + ran.stderr
    assert "No such option" in ran.text
