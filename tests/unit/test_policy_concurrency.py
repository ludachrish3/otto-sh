"""Where the run's ``concurrency`` setting comes from: the flag, the variable, the settings key.

One function fills it for every preparer of a run
(``otto.config.project.fill_discovered``): the CLI root callback,
``open_context`` and the library ``run_tests``.
"""

import pytest
from typer.testing import CliRunner

import otto.config.project as config_project
from otto.cli.main import app
from otto.config.user_settings import clear_user_settings_memo, user_settings_path
from otto.invocation import RunPolicy, current_policy, install_policy, reset_binding

runner = CliRunner()


def _settings_say(text: str) -> None:
    """Write the user settings file; the root conftest removes it after the test."""
    path = user_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    clear_user_settings_memo()


class _Env:
    def __init__(self, concurrency: "bool | None") -> None:
        self.concurrency = concurrency
        self.teardown_deadline = 10.0


@pytest.fixture
def env_says(monkeypatch):
    """Make discovery's environment state ``OTTO_CONCURRENCY`` as the test says."""

    def say(concurrency: "bool | None") -> None:
        monkeypatch.setattr("otto.config.project.get_env", lambda: _Env(concurrency))

    say(None)
    return say


def test_nothing_stated_leaves_concurrency_on(env_says):
    policy = RunPolicy()
    config_project.fill_discovered(policy)
    assert policy.settled_concurrency() is True


def test_the_settings_key_turns_it_off(env_says):
    _settings_say("concurrency = false\n")
    policy = RunPolicy()
    config_project.fill_discovered(policy)
    assert policy.settled_concurrency() is False


def test_the_variable_beats_the_settings_key(env_says):
    _settings_say("concurrency = false\n")
    env_says(True)
    policy = RunPolicy()
    config_project.fill_discovered(policy)
    assert policy.settled_concurrency() is True


def test_the_explicit_choice_beats_the_variable_and_the_settings_key(env_says):
    _settings_say("concurrency = false\n")
    env_says(False)
    policy = RunPolicy()
    config_project.fill_discovered(policy, concurrency=True)
    assert policy.settled_concurrency() is True


def test_the_variable_is_read_through_the_env_settings(monkeypatch):
    from otto.models.settings import OttoEnvSettings

    monkeypatch.setenv("OTTO_CONCURRENCY", "0")
    assert OttoEnvSettings().concurrency is False
    monkeypatch.setenv("OTTO_CONCURRENCY", "")
    assert OttoEnvSettings().concurrency is None  # empty is unset


def test_a_failed_discovery_still_reads_the_settings_key(monkeypatch):
    def _boom():
        raise FileNotFoundError("no OTTOPATH")

    monkeypatch.setattr("otto.config.project.get_env", _boom)
    _settings_say("concurrency = false\n")
    policy = RunPolicy()
    config_project.fill_discovered(policy)
    assert policy.settled_concurrency() is False


def test_an_unreadable_settings_file_states_nothing(env_says):
    _settings_say("concurrency = \n")  # not TOML
    assert config_project.settings_concurrency() is None


def test_the_settings_file_is_read_by_the_first_fan_out_and_only_once(env_says, monkeypatch):
    asked: list[None] = []

    def key() -> bool:
        asked.append(None)
        return False

    monkeypatch.setattr(config_project, "settings_concurrency", key)
    policy = RunPolicy()
    config_project.fill_discovered(policy)
    assert asked == []  # a command that never fans out never opens the file
    assert policy.settled_concurrency() is False
    assert policy.settled_concurrency() is False
    assert len(asked) == 1


@pytest.mark.parametrize("stated", [True, False])
def test_a_stated_choice_leaves_the_settings_file_unread(env_says, monkeypatch, stated):
    monkeypatch.setattr(
        config_project, "settings_concurrency", lambda: pytest.fail("settings file read")
    )
    by_flag = RunPolicy()
    config_project.fill_discovered(by_flag, concurrency=stated)
    assert by_flag.settled_concurrency() is stated
    env_says(stated)
    by_variable = RunPolicy()
    config_project.fill_discovered(by_variable)
    assert by_variable.settled_concurrency() is stated


def test_the_settings_key_takes_a_boolean_only():
    from pydantic import ValidationError

    from otto.models.settings import UserSettingsModel

    assert UserSettingsModel.model_validate({"concurrency": False}).concurrency is False
    with pytest.raises(ValidationError, match="concurrency"):
        UserSettingsModel.model_validate({"concurrency": "no"})


def test_a_hand_built_context_inherits_the_ambient_setting():
    from otto.context import OttoContext
    from otto.labs.loader import Lab

    binding = install_policy(RunPolicy(concurrency=False))
    try:
        assert OttoContext(lab=Lab(name="rig")).policy.concurrency is False
    finally:
        reset_binding(binding)


def test_a_hand_built_context_inherits_a_setting_not_yet_asked_for():
    from otto.context import OttoContext
    from otto.labs.loader import Lab

    binding = install_policy(RunPolicy(concurrency_pending=lambda: False))
    try:
        assert OttoContext(lab=Lab(name="rig")).policy.settled_concurrency() is False
    finally:
        reset_binding(binding)


# ---- the CLI ----------------------------------------------------------------


@pytest.fixture
def seen(monkeypatch):
    """Record the installed policy's ``concurrency`` as a root listing runs."""
    found: list[bool] = []
    monkeypatch.setattr(
        "otto.cli.listing.show_listing",
        lambda ctx, seam: found.append(current_policy().settled_concurrency()),
    )
    return found


def _invoke(*args, env=None):
    base = {"OTTO_LAB": "", "OTTO_CONCURRENCY": ""}
    return runner.invoke(app, [*args, "--list-products"], env={**base, **(env or {})})


def test_the_cli_default_is_concurrency_on(seen):
    assert _invoke().exit_code == 0
    assert seen == [True]


def test_no_concurrency_turns_it_off(seen):
    assert _invoke("--no-concurrency").exit_code == 0
    assert seen == [False]


@pytest.mark.parametrize(("value", "expected"), [("0", False), ("false", False), ("1", True)])
def test_the_cli_reads_the_variable(seen, value, expected):
    assert _invoke(env={"OTTO_CONCURRENCY": value}).exit_code == 0
    assert seen == [expected]


def test_the_flag_beats_the_variable(seen):
    assert _invoke("--concurrency", env={"OTTO_CONCURRENCY": "0"}).exit_code == 0
    assert _invoke("--no-concurrency", env={"OTTO_CONCURRENCY": "1"}).exit_code == 0
    assert seen == [True, False]


def test_the_cli_reads_the_settings_key_when_nothing_else_is_given(seen):
    _settings_say("concurrency = false\n")
    assert _invoke().exit_code == 0
    assert _invoke("--concurrency").exit_code == 0
    assert seen == [False, True]


def test_there_is_no_sequential_flag():
    result = _invoke("--sequential")
    assert result.exit_code == 2
