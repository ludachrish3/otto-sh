"""``given_names`` reads the parser's own record of which flags were typed."""

from typing import Annotated

import pytest
import typer
from typer.testing import CliRunner

from otto.config._typer import get_current_context, given_names

_NAMES = ["level", "flag", "name"]


def _given_by(argv: list[str], env: dict[str, str]) -> frozenset[str]:
    app = typer.Typer()
    seen: list[frozenset[str]] = []

    @app.command()
    def cmd(
        level: int = 0,
        flag: bool = True,
        name: Annotated[str, typer.Option(envvar="OTTO_T_NAME")] = "n",
    ) -> None:
        seen.append(given_names(get_current_context(), _NAMES))

    result = CliRunner().invoke(app, argv, env=env)
    assert result.exit_code == 0, result.output
    return seen[0]


@pytest.mark.parametrize(
    ("argv", "env", "given"),
    [
        ([], {}, set()),
        (["--level", "0"], {}, {"level"}),  # typed, equal to the default
        (["--no-flag"], {}, {"flag"}),
        ([], {"OTTO_T_NAME": "x"}, {"name"}),
    ],
)
def test_the_parser_reports_what_was_given(argv, env, given):
    assert _given_by(argv, env) == frozenset(given)


def test_with_no_parser_context_everything_is_given():
    assert given_names(None, ["a", "b"]) == frozenset({"a", "b"})


def test_a_name_the_parser_does_not_know_is_given():
    app = typer.Typer()
    seen: list[frozenset[str]] = []

    @app.command()
    def cmd(level: int = 0) -> None:
        seen.append(given_names(get_current_context(), ["level", "unknown"]))

    assert CliRunner().invoke(app, []).exit_code == 0
    assert seen[0] == frozenset({"unknown"})


# --- context_param_name ----------------------------------------------------------------


def test_context_param_name_reads_typers_own_rule():
    from otto.config._typer import context_param_name

    def f(ctx: typer.Context, x: int = 0) -> None: ...

    assert context_param_name(f) == "ctx"
    assert context_param_name(lambda x=0: x) is None
    assert context_param_name(None) is None
    assert context_param_name(len) is None  # a signature that cannot be read


def test_with_two_context_parameters_the_name_is_the_one_typer_injects():
    """Typer hands the context to the LAST parameter annotated with it; the name is that one's."""
    from otto.config._typer import context_param_name
    from tests._fixtures.typer_internals import params_and_context_name

    def f(first: typer.Context, last: typer.Context, x: int = 0) -> None: ...

    assert params_and_context_name(f)[1] == "last"
    assert context_param_name(f) == "last"


def test_context_param_name_follows_wrapped():
    import functools

    from otto.config._typer import context_param_name

    def inner(click_ctx: typer.Context) -> None: ...

    @functools.wraps(inner)
    def outer(**kw): ...

    assert context_param_name(outer) == "click_ctx"


def test_it_agrees_with_the_parameter_typer_leaves_out():
    from otto.cli.expose import make_method_command
    from otto.config._typer import context_param_name
    from otto.host.host import BaseHost

    callback = make_method_command("exec", BaseHost.exec, cli_name="exec")
    name = context_param_name(callback)
    assert name == "ctx"
    sub = typer.Typer()
    sub.command("exec")(callback)
    built = typer.main.get_command(sub)
    assert name not in {p.name for p in built.params}
