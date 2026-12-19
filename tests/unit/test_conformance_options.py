"""``exec-options``' comparison on hand-built outcomes: a refusal, by name and by what it typed."""

from otto.host.errors import PasswordRefusedError, UnsupportedOptionError
from tests.conformance._options import (
    REFUSED_USER,
    Answer,
    Denied,
    OptionArm,
    Outcome,
    arm_mismatch,
)

_ARM = OptionArm(
    "sudo+user",
    {"sudo": True, "user": REFUSED_USER},
    "printf '%s\\n' otto-cf-token",
    UnsupportedOptionError,
    refused_options=["sudo", "user"],
    token="otto-cf-token",
)


def _refused(option: str, *, recorded: "list[str] | None" = None) -> Outcome:
    return Outcome(
        value=None,
        raised=UnsupportedOptionError(option=option, host="h", reason="r"),
        logged=[],
        typed_nothing=True,
        recorded=recorded or [],
    )


def test_a_refusal_naming_one_of_the_arm_s_refused_options_is_accepted():
    assert arm_mismatch(_ARM, _refused("user")) is None
    assert arm_mismatch(_ARM, _refused("sudo")) is None


def test_a_refusal_naming_another_option_is_caught():
    why = arm_mismatch(_ARM, _refused("expects"))
    assert why is not None
    assert "refused expects=" in why


def test_a_refusal_that_typed_its_command_is_caught_though_the_next_command_agrees():
    """A refusal that first ran the command: the next answer agrees, a record does not."""
    typed = ["otto.host DEBUG: 'framed write cmd=otto-cf-token'"]
    why = arm_mismatch(_ARM, _refused("sudo", recorded=typed))
    assert why is not None
    assert "the command was typed" in why


_DENIED_ON_EXEC = OptionArm(
    "sudo+user",
    {"sudo": True, "user": "test"},
    "id -un",
    Denied("test", raises=PasswordRefusedError),
)


def _raised(error: BaseException) -> Outcome:
    return Outcome(value=None, raised=error, logged=[], typed_nothing=True)


def test_a_sudo_refusal_owed_as_an_error_is_accepted_only_as_that_error():
    """On ``exec`` a refused sudo owes PasswordRefusedError naming the account, never an answer.

    Both of otto's wordings name it (``otto.host.privilege``, ``otto.host.session``).
    """
    for words in (
        "h: sudo refused 'test'. otto gave the password once",
        "password refused for test on h",
    ):
        assert arm_mismatch(_DENIED_ON_EXEC, _raised(PasswordRefusedError(words))) is None
    for words in (
        "refused",
        "h: sudo refused 'tester'.",
        f"password refused for {REFUSED_USER} on h",
        # The right account, in the wrong place: the host's id, not the sentence's.
        "password refused for alice on test",
        "test: sudo refused 'alice'.",
        "test: password refused for alice on h",
    ):
        why = arm_mismatch(_DENIED_ON_EXEC, _raised(PasswordRefusedError(words)))
        assert why is not None, words
        assert "sudo refused 'test'." in why
    answered = Outcome(value="root", raised=None, logged=[], typed_nothing=True, succeeded=True)
    why = arm_mismatch(_DENIED_ON_EXEC, answered)
    assert why is not None
    assert "expected PasswordRefusedError" in why


_DENIED_ON_RUN = OptionArm("sudo+user", {"sudo": True, "user": "test"}, "id -un", Denied("test"))
_PROMPT = "otto-sudo-AbCdEfGh12345678:"


def _answered(retcode: int, *, timed_out: bool = False) -> Outcome:
    return Outcome(
        value=f"{_PROMPT}\ntest is not in the sudoers file.",
        raised=None,
        logged=[],
        typed_nothing=True,
        retcode=retcode,
        timed_out=timed_out,
    )


def test_a_sudo_refusal_owed_as_a_value_is_judged_on_the_call_s_own_status():
    """On ``run`` the refusal is sudo's words with status 1: status 2, -1 or a timeout is not."""
    assert arm_mismatch(_DENIED_ON_RUN, _answered(1)) is None
    for outcome in (_answered(2), _answered(-1), _answered(1, timed_out=True)):
        assert arm_mismatch(_DENIED_ON_RUN, outcome) is not None, outcome


_SUDO_ARM = OptionArm("sudo", {"sudo": True}, "id -un", Answer("root", sudo_prompted=False))


def test_a_success_that_timed_out_is_not_the_owed_answer():
    """Status 0 and exactly the word, from a call that ran out of time, is not an answer."""
    done = Outcome(
        value="root", raised=None, logged=[], typed_nothing=True, succeeded=True, retcode=0
    )
    assert arm_mismatch(_SUDO_ARM, done) is None
    lost = Outcome(
        value="root",
        raised=None,
        logged=[],
        typed_nothing=True,
        succeeded=True,
        retcode=0,
        timed_out=True,
    )
    assert arm_mismatch(_SUDO_ARM, lost) is not None
