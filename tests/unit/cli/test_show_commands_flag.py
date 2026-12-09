"""``--show-commands`` and ``OTTO_SHOW_COMMANDS`` bring host command I/O back to the console.

Without either, the run's default for a command no layer sets a mode for is
``QUIET`` (:func:`otto.host.host.run_default_log_mode`); with one, ``NORMAL``.
"""

import pytest
from typer.testing import CliRunner

from otto.cli.main import app
from otto.invocation import current_policy
from otto.logger.mode import LogMode

runner = CliRunner()


@pytest.fixture
def seen(monkeypatch):
    """Record the run's policy and default mode as the listing runs, after the root callback."""
    from otto.host.host import run_default_log_mode

    seen: list[tuple[bool, LogMode]] = []
    monkeypatch.setattr(
        "otto.cli.listing.show_listing",
        lambda ctx, seam: seen.append(
            (current_policy().log_command_output, run_default_log_mode())
        ),
    )
    return seen


def _invoke(*args, env=None):
    base = {"OTTO_LAB": "", "OTTO_SHOW_COMMANDS": ""}
    return runner.invoke(app, [*args, "--list-products"], env={**base, **(env or {})})


def test_command_output_is_quiet_by_default(seen):
    assert _invoke().exit_code == 0
    assert seen == [(False, LogMode.QUIET)]


def test_the_flag_shows_command_output(seen):
    assert _invoke("--show-commands").exit_code == 0
    assert seen == [(True, LogMode.NORMAL)]


def test_the_env_var_shows_command_output(seen):
    assert _invoke(env={"OTTO_SHOW_COMMANDS": "1"}).exit_code == 0
    assert seen == [(True, LogMode.NORMAL)]


def test_the_root_options_carry_the_show_commands_bit(monkeypatch):
    from otto.cli.invoke import root_options

    bits: list[bool] = []
    monkeypatch.setattr(
        "otto.cli.listing.show_listing",
        lambda ctx, seam: bits.append(root_options(ctx).show_commands),
    )
    assert _invoke("--show-commands").exit_code == 0
    assert _invoke().exit_code == 0
    assert bits == [True, False]


def test_a_dry_run_announces_its_declined_commands_by_default():
    from otto.host.host import run_default_log_mode
    from otto.invocation import RunPolicy, install_policy, reset_binding

    binding = install_policy(RunPolicy(dry_run=True))
    try:
        assert run_default_log_mode() is LogMode.NORMAL
    finally:
        reset_binding(binding)
