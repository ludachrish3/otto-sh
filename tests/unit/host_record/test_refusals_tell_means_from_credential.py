"""A user with no means and a user whose credential is refused get two different refusals.

Read from the committed record: the same call (``run`` inside an ``as_user()``
block for ``carol``, given her password) on a host with no ``su``
(``unix-ssh-no-elevation``) and on one whose ``su`` refuses the password
(``unix-ssh``). The record proves first that the two hosts said different
things: ``su`` was missing on one, and refused the password on the other.

Until stable refusal codes exist, two refusals are told apart by their
exception type and by the cause otto names in its own words (the message
without the shell's quoted answer). The judge names each part that is alike;
the expected failure is both parts alike, raised as :class:`RefusalsAlike`,
and any other set of alike parts is a different break that fails as itself.
"""

import re
from typing import Any

import pytest

from ._store import load

ROW = "run-in-as-user-chain-password"
MISSING, REFUSED = "unix-ssh-no-elevation", "unix-ssh"
"""The host with no means for the switch, and the one that refuses the credential."""

THE_SHELL_SAID = re.compile(r"The shell said: '.*?'\. ")
"""The shell's own answer, quoted in the refusal: not otto's words."""

BOTH_PARTS = frozenset({"type", "cause"})
"""What is alike today between the two refusals."""

CAUSES = {
    "a credential": re.compile(r"password|credential", re.IGNORECASE),
    "a means": re.compile(
        r"\bis missing\b|not installed|no `?su`?\b|not in sudoers", re.IGNORECASE
    ),
}
"""What a refusal can say is wrong, by the words otto uses for it."""


class RefusalsAlike(AssertionError):  # noqa: N818 - named for what was found
    """A missing means and a refused credential are refused alike; raised only by
    :func:`judge_refusals_differ`."""


def _error(scenario: str) -> "dict[str, str]":
    record = load(scenario)
    row = next(r for r in record["calls"] if r["id"] == ROW and "backend" not in r)
    return record["outcomes"][row["live"]["outcome"]]["error"]


def ottos_words(message: str) -> str:
    """*message* without the shell's quoted answer: what otto itself says."""
    return THE_SHELL_SAID.sub("", message)


def causes_named(message: str) -> "frozenset[str]":
    """What otto's own words in *message* say is wrong: a credential, a means, or both."""
    words = ottos_words(message)
    return frozenset(cause for cause, said in CAUSES.items() if said.search(words))


def alike_parts(one: "dict[str, str]", two: "dict[str, str]") -> "set[str]":
    """The parts of two refusals that are alike: their type, and the cause otto names."""
    alike = set()
    if one["type"] == two["type"]:
        alike.add("type")
    if causes_named(one["message"]) == causes_named(two["message"]):
        alike.add("cause")
    return alike


def judge_refusals_differ(missing: "dict[str, str]", refused: "dict[str, str]") -> None:
    alike = alike_parts(missing, refused)
    if alike == BOTH_PARTS:
        raise RefusalsAlike(f"alike in {sorted(alike)}: {missing} and {refused}")
    assert not alike, f"alike in {sorted(alike)}: {missing} and {refused}"


def test_the_record_holds_a_missing_su_and_a_refused_password():
    assert "su: command not found" in _error(MISSING)["message"]
    assert "su: Authentication failure" in _error(REFUSED)["message"]


@pytest.mark.xfail(
    strict=True,
    raises=RefusalsAlike,
    reason="a missing su and a refused password are refused alike, both blaming a password (#1834)",
)
def test_a_missing_means_and_a_refused_credential_are_two_refusals():
    judge_refusals_differ(_error(MISSING), _error(REFUSED))


# ---------------------------------------------------------------------------
# Controls
# ---------------------------------------------------------------------------

_PROXY = "LoginProxyError"


def _refusal(kind: str, words: str, said: str = "x") -> "dict[str, Any]":
    return {"type": kind, "message": f"box: {words}. The shell said: '{said}'. Then more."}


def test_control_the_cause_is_what_is_said_to_be_wrong_not_the_text():
    on_one = "on c1.ch1 the switch failed. A rejected password is the usual cause"
    on_two = "on c2.ch2 the switch failed. A rejected password is the usual cause"
    assert causes_named(on_one) == causes_named(on_two) == {"a credential"}
    assert causes_named("su is missing on this host") == {"a means"}
    assert causes_named("The shell said: 'bad password'. Then more.") == frozenset()


def test_control_two_refusals_that_differ_in_both_parts_are_accepted():
    judge_refusals_differ(
        _refusal("SuMissingError", "su is missing"), _refusal(_PROXY, "the password was refused")
    )


def test_control_two_refusals_alike_in_both_parts_are_the_known_break():
    with pytest.raises(RefusalsAlike):
        judge_refusals_differ(
            _refusal(_PROXY, "a wrong password", "a"), _refusal(_PROXY, "the password", "b")
        )


@pytest.mark.parametrize(
    ("missing", "refused", "part"),
    [
        pytest.param(
            _refusal(_PROXY, "su is missing"),
            _refusal(_PROXY, "the password was refused"),
            "type",
            id="type-alike",
        ),
        pytest.param(
            _refusal("SuMissingError", "a rejected password", "a"),
            _refusal(_PROXY, "the password was refused", "b"),
            "cause",
            id="cause-alike",
        ),
    ],
)
def test_control_one_part_alike_is_refused_by_its_own_clause(missing, refused, part):
    with pytest.raises(AssertionError, match=f"alike in \\['{part}'\\]") as refused_by:
        judge_refusals_differ(missing, refused)
    assert not isinstance(refused_by.value, RefusalsAlike)
