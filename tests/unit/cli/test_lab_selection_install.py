"""A verb's positional ``LAB`` installs the root lab selection (spec #1982, items 10 and 11).

:func:`~otto.cli.invoke.install_lab_selection` is the positional's argument
callback. It runs while the leaf parses, before the invoke wrapper's preamble
reads the selection, and writes it where every reader looks: the root's parsed
``labs`` parameter (:func:`~otto.cli.invoke.scope_selection`) and the root
callback's record (:func:`~otto.cli.invoke.root_options`). These tests drive it
through a minimal leaf, ``lableaf``, registered under otto's real root group.
"""

from collections.abc import Generator
from typing import Annotated, Any

import pytest
import typer
from typer.testing import CliRunner

from otto.cli.invoke import (
    install_lab_selection,
    maybe_root_options,
    root_options,
    scope_selection,
)
from otto.cli.main import app
from tests._fixtures.bootstrap_seam import fake_bootstrap_result, install_composed
from tests._fixtures.fake_project import fake_project

runner = CliRunner()

NO_LAB = {"OTTO_LAB": ""}

RECORDED: "list[tuple[Any, Any]]" = []
"""``(root_options(ctx).labs, scope_selection(ctx).labs)`` from each ``lableaf`` body."""

COMPLETED: "list[tuple[Any, Any]]" = []
"""``(maybe_root_options(ctx), scope_selection(ctx).labs)`` from each TAB on ``WHAT``."""


def _what_completer(ctx: typer.Context, incomplete: str) -> "list[str]":
    COMPLETED.append((maybe_root_options(ctx), scope_selection(ctx).labs))
    return []


def lableaf(
    ctx: typer.Context,
    lab: Annotated[
        "str | None",
        typer.Argument(callback=install_lab_selection, metavar="[LAB[+LAB...]]"),
    ] = None,
    what: Annotated[
        "str | None", typer.Argument(autocompletion=_what_completer, help="Records a TAB.")
    ] = None,
) -> None:
    """Record the selection the body sees (test leaf)."""
    RECORDED.append((root_options(ctx).labs, scope_selection(ctx).labs))


@pytest.fixture
def leaf(monkeypatch) -> "Generator[None, None, None]":
    """``lableaf`` registered lab-free for the test, with one project discovered."""
    from otto.cli.registry import CLI_COMMANDS, register_cli_command

    install_composed(monkeypatch, fake_bootstrap_result([fake_project("x")]))
    RECORDED.clear()
    COMPLETED.clear()
    register_cli_command("lableaf", lableaf, lab_free=True)
    try:
        yield
    finally:
        CLI_COMMANDS.unregister(name="lableaf")
        RECORDED.clear()
        COMPLETED.clear()


def _recorded(argv: "list[str]", env: "dict[str, str]") -> "tuple[Any, Any]":
    result = runner.invoke(app, argv, env=env)
    assert result.exit_code == 0, result.output
    [pair] = RECORDED
    RECORDED.clear()
    return pair


def test_positional_and_dash_l_give_the_same_selection_and_scope(leaf):
    by_flag = _recorded(["-l", "a+b", "lableaf"], NO_LAB)
    by_positional = _recorded(["lableaf", "a+b"], NO_LAB)
    assert by_flag == by_positional == (["a", "b"], ("a", "b"))


def test_positional_overrides_otto_lab_env(leaf):
    assert _recorded(["lableaf", "a"], {"OTTO_LAB": "b"}) == (["a"], ("a",))


def test_positional_conflicting_with_command_line_dash_l_is_usage_error(leaf):
    result = runner.invoke(app, ["-l", "b", "lableaf", "a"], env=NO_LAB)
    assert result.exit_code == 2, result.output
    assert "'a'" in result.stderr
    assert "'b'" in result.stderr
    assert RECORDED == []


def test_equal_after_normalisation_is_not_a_conflict(leaf):
    assert _recorded(["-l", "a", "-l", "b", "lableaf", "a + b"], NO_LAB) == (["a", "b"], ("a", "b"))


def test_resilient_parse_with_positional_lab_needs_no_root_options(leaf):
    """A TAB after ``otto lableaf a``: the root callback records nothing on a completion parse."""
    env = {
        **NO_LAB,
        "_OTTO_COMPLETE": "complete_bash",
        "COMP_WORDS": "otto lableaf a ",
        "COMP_CWORD": "3",
    }
    result = runner.invoke(app, [], env=env, prog_name="otto")
    assert result.exit_code == 0, (result.output, result.exception)
    assert COMPLETED == [(None, ("a",))]


def test_no_lab_anywhere_message_points_to_otto_lab_list(monkeypatch):
    """A lab-needing leaf with neither ``-l``, ``OTTO_LAB`` nor ``LAB``."""
    from otto.cli.registry import CLI_COMMANDS, register_cli_command

    install_composed(monkeypatch, fake_bootstrap_result([fake_project("x")]))
    register_cli_command("lableaf", lableaf, accepts_options=False)
    try:
        result = runner.invoke(app, ["lableaf"], env=NO_LAB)
    finally:
        CLI_COMMANDS.unregister(name="lableaf")
        RECORDED.clear()
    assert result.exit_code == 2, result.output
    assert result.stderr == (
        "Error: no lab selected: give one with -l/--lab, OTTO_LAB, "
        "or as the command's LAB argument. See otto lab list.\n"
    )


def test_a_lab_positional_leaf_that_accepts_registered_options_fails_loudly(monkeypatch):
    """Its option offer is decided before the positional is installed, so it is refused."""
    from otto.cli.registry import CLI_COMMANDS, register_cli_command

    install_composed(monkeypatch, fake_bootstrap_result([fake_project("x")]))
    register_cli_command("lableaf", lableaf, lab_free=True, accepts_options=True)
    try:
        result = runner.invoke(app, ["lableaf", "a"], env={"OTTO_LAB": "b"})
    finally:
        CLI_COMMANDS.unregister(name="lableaf")
        RECORDED.clear()
    assert isinstance(result.exception, RuntimeError), result.output
    message = str(result.exception)
    assert "'lableaf'" in message
    assert "cannot accept registered options" in message
    assert "before the positional is installed" in message
    assert RECORDED == []
