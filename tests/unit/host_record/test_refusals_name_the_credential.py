"""A refused switch credential's message names the account whose credential was refused.

Read over every row of the committed record whose host refused a sudo or su
password and whose call raised: the account named by the clause of otto's
message that names a credential must be the account whose password was
refused (``su``'s target; for ``sudo``, the account the channel was at, whose
password sudo asks). The clauses are the product's own wordings, each pinned
to its raise site, so a reworded message fails here instead of reading as met.
A message that matches no known clause fails: never "unknown, so met".
"""

import re
from typing import Any

import pytest

from tests._fixtures.paths import CHECKOUT_ROOT

from ._guarantee import _Reader
from ._store import committed_records

SRC = CHECKOUT_ROOT / "src" / "otto" / "host"

CLAUSES: "tuple[tuple[str, str, re.Pattern[str]], ...]" = (
    ("privilege.py", "sudo refused {", re.compile(r"sudo refused '([^']*)'")),
    (
        "login_proxy.py",
        "becoming {hop_login!r} asked for a password and this cred",
        re.compile(r"becoming '([^']*)' asked for a password and this cred"),
    ),
    (
        "login_proxy.py",
        "{hop_login!r} asked for a password again after one was",
        re.compile(r"'([^']*)' asked for a password again after one was"),
    ),
    (
        "login_proxy.py",
        "after becoming {hop_login!r} the shell answered as",
        re.compile(r"after becoming '([^']*)' the shell answered as"),
    ),
    (
        "session.py",
        "password refused for {refused.expect.user",
        re.compile(r"password refused for (\S+) on "),
    ),
)
"""Each wording the product has for a refused switch credential: the source file, the
phrase its raise site holds, and the clause read from the message (the account it names)."""


def credential_named(message: str) -> str:
    """The account whose credential *message* names, by the first known clause it holds;
    a message with no known clause fails."""
    for _, _, clause in CLAUSES:
        found = clause.search(message)
        if found:
            return found.group(1)
    raise AssertionError(f"no known clause names a credential in: {message!r}")


def refused_account(reader: _Reader, seq: "list[dict[str, Any]]", at: int) -> str:
    """Whose password the refusal at *at* refused: su's target; for sudo, the account the
    channel was at."""
    step = seq[at]
    if step["step"] == "switch-refused":
        return step["to"]
    account = reader.left_as(seq[:at], step["channel"])
    assert account is not None, f"no account known on {step['channel']} before the sudo"
    return account


def assert_names_the_credential(reader: _Reader, seq: "list[dict[str, Any]]", message: str) -> None:
    """*message* names the account of the first password refusal in *seq*."""
    at = next(
        n
        for n, s in enumerate(seq)
        if s["step"] in ("sudo-refused", "switch-refused") and s.get("why") == "password"
    )
    want = refused_account(reader, seq, at)
    named = credential_named(message)
    assert named == want, f"the refusal names {named}'s credential, not {want}'s: {message!r}"


MISNAMED_TODAY: "dict[int, frozenset[tuple[str, str]]]" = {
    2193: frozenset(
        {
            ("local", "handle-as-user-login-password"),
            ("unix-ssh", "handle-as-user-login-password"),
            ("unix-ssh-custom-proxy", "handle-as-user-login-password"),
            ("unix-ssh-login-without-password", "handle-as-user-login-password"),
            ("unix-ssh-setup-hook", "handle-as-user-login-password"),
            ("unix-ssh-su-only", "handle-as-user-login-password"),
            ("unix-ssh-sudo-asks-probed", "handle-as-user-login-password"),
            ("unix-ssh-sudo-asks-shell", "handle-as-user-login-password"),
            ("unix-ssh-sudo-asks-validate", "handle-as-user-login-password"),
            ("unix-ssh-sudo-silent", "handle-as-user-login-password"),
            ("unix-ssh-transfer-credential-first", "handle-as-user-login-password"),
            ("unix-telnet", "handle-as-user-login-password"),
        }
    ),
    2194: frozenset(
        {
            ("unix-ssh-login-without-password", "get-user-root-credential-refused@nc"),
            ("unix-ssh-login-without-password", "get-user-root-credential-refused@scp"),
            ("unix-ssh-login-without-password", "get-user-root-credential-refused@sftp"),
            ("unix-ssh-login-without-password", "get-user-root-credential-refused@shell"),
            ("unix-ssh-login-without-password", "put-user-root-credential-refused-onto-other@nc"),
            ("unix-ssh-login-without-password", "put-user-root-credential-refused-onto-other@scp"),
            ("unix-ssh-login-without-password", "put-user-root-credential-refused-onto-other@sftp"),
            (
                "unix-ssh-login-without-password",
                "put-user-root-credential-refused-onto-other@shell",
            ),
            ("unix-ssh-login-without-password", "put-user-root-credential-refused@nc"),
            ("unix-ssh-login-without-password", "put-user-root-credential-refused@scp"),
            ("unix-ssh-login-without-password", "put-user-root-credential-refused@sftp"),
            ("unix-ssh-login-without-password", "put-user-root-credential-refused@shell"),
            ("unix-ssh-proxied-login", "get-user-root-credential-refused@nc"),
            ("unix-ssh-proxied-login", "get-user-root-credential-refused@scp"),
            ("unix-ssh-proxied-login", "get-user-root-credential-refused@sftp"),
            ("unix-ssh-proxied-login", "get-user-root-credential-refused@shell"),
            ("unix-ssh-proxied-login", "put-user-root-credential-refused-onto-other@nc"),
            ("unix-ssh-proxied-login", "put-user-root-credential-refused-onto-other@scp"),
            ("unix-ssh-proxied-login", "put-user-root-credential-refused-onto-other@sftp"),
            ("unix-ssh-proxied-login", "put-user-root-credential-refused-onto-other@shell"),
            ("unix-ssh-proxied-login", "put-user-root-credential-refused@nc"),
            ("unix-ssh-proxied-login", "put-user-root-credential-refused@scp"),
            ("unix-ssh-proxied-login", "put-user-root-credential-refused@sftp"),
            ("unix-ssh-proxied-login", "put-user-root-credential-refused@shell"),
            ("unix-ssh-su-only", "get-user-root-credential-refused@nc"),
            ("unix-ssh-su-only", "get-user-root-credential-refused@scp"),
            ("unix-ssh-su-only", "get-user-root-credential-refused@sftp"),
            ("unix-ssh-su-only", "get-user-root-credential-refused@shell"),
            ("unix-ssh-su-only", "put-user-root-credential-refused-onto-other@nc"),
            ("unix-ssh-su-only", "put-user-root-credential-refused-onto-other@scp"),
            ("unix-ssh-su-only", "put-user-root-credential-refused-onto-other@sftp"),
            ("unix-ssh-su-only", "put-user-root-credential-refused-onto-other@shell"),
            ("unix-ssh-su-only", "put-user-root-credential-refused@nc"),
            ("unix-ssh-su-only", "put-user-root-credential-refused@scp"),
            ("unix-ssh-su-only", "put-user-root-credential-refused@sftp"),
            ("unix-ssh-su-only", "put-user-root-credential-refused@shell"),
        }
    ),
}
"""The recorded rows (scenario, row) whose refusal names no refused credential today, by
the issue that fixes them: a switch to the account the session already is, whose undo then
ends the session (#2193); a refused root credential reported as an unsupported userland,
naming no credential (#2194). Each fix removes its rows."""

WORDING = {
    2193: ("login_proxy.py", "login-proxy undo failed leaving {hop.login!r} via proxy"),
    2194: ("elevated_transfer.py", "cannot reach root to transfer as another user"),
}
"""The product's message under each issue, as its raise site holds it: a misnamed row is
filed under the issue whose wording its message carries."""


def filed_under(message: str) -> "int | None":
    """The issue whose wording *message* carries, or ``None``."""
    for issue, (_, phrase) in WORDING.items():
        if phrase.split("{")[0] in message:
            return issue
    return None


def _names_the_credential(reader: _Reader, seq: "list[dict[str, Any]]", message: str) -> bool:
    try:
        assert_names_the_credential(reader, seq, message)
    except AssertionError:
        return False
    return True


def misnamed(rows) -> "dict[int | None, frozenset[tuple[str, str]]]":
    """The rows whose refusal does not name the refused credential, by the issue whose
    wording their message carries (``None``: no known issue's)."""
    found: dict[int | None, set[tuple[str, str]]] = {}
    for sid, key, reader, seq, message in rows:
        if not _names_the_credential(reader, seq, message):
            found.setdefault(filed_under(message), set()).add((sid, key))
    return {issue: frozenset(keys) for issue, keys in found.items()}


def _refused_rows() -> "list[tuple[str, str, _Reader, list[dict[str, Any]], str]]":
    rows = []
    for sid, record in committed_records().items():
        reader = _Reader(record, record["steps"])
        for row in record["calls"]:
            part = row.get("live")
            if not part:
                continue
            outcome = record["outcomes"][part["outcome"]]
            seq = [record["steps"][i] for i in record["sequences"].get(part.get("outside"), [])]
            refused = any(
                s["step"] in ("sudo-refused", "switch-refused") and s.get("why") == "password"
                for s in seq
            )
            if refused and "error" in outcome:
                key = f"{row['id']}@{row['backend']}" if row.get("backend") else row["id"]
                rows.append((sid, key, reader, seq, outcome["error"]["message"]))
    return rows


def test_every_refused_switch_names_the_refused_credential():
    """Every recorded refusal names the refused credential, but for the rows each issue
    files today: none more, none fewer, none under the other issue's wording."""
    rows = _refused_rows()
    assert rows
    assert misnamed(rows) == MISNAMED_TODAY


@pytest.mark.parametrize("issue", sorted(WORDING))
def test_each_issue_wording_is_the_products_own(issue):
    source, phrase = WORDING[issue]
    assert phrase in (SRC / source).read_text(encoding="utf-8"), f"{source} no longer says it"


@pytest.mark.parametrize(("source", "phrase"), [(c[0], c[1]) for c in CLAUSES])
def test_each_clause_is_the_products_own_wording(source, phrase):
    assert phrase in (SRC / source).read_text(encoding="utf-8"), (
        f"{source} no longer says {phrase!r}"
    )


# ---------------------------------------------------------------------------
# Controls
# ---------------------------------------------------------------------------

_SUDO_AS_BOB = [
    {"step": "ssh-connect", "channel": "c1", "account": "bob"},
    {"step": "channel-open", "channel": "c1.ch1"},
    {"step": "handshake", "channel": "c1.ch1", "as": "bob"},
    {"step": "sudo-refused", "channel": "c1.ch1", "why": "password"},
]


def _reader() -> _Reader:
    return _Reader({"scenario": {"id": "made", "family": "unix", "kinds": []}, "calls": []}, {})


def test_control_a_bob_refusal_naming_root_is_refused():
    with pytest.raises(AssertionError, match="names root's credential, not bob's"):
        assert_names_the_credential(_reader(), _SUDO_AS_BOB, "box: sudo refused 'root'. otto")


def _row(message: str, sid: str = "made", key: str = "row"):
    return (sid, key, _reader(), _SUDO_AS_BOB, message)


def test_control_the_misnamed_rows_are_filed_by_their_wording():
    undo = "box: login-proxy undo failed leaving 'alice' via proxy 'su': gone"
    reach = "box: 'alice' cannot reach root to transfer as another user: x"
    got = misnamed([_row(undo, key="a"), _row(reach, key="b"), _row("other", key="c")])
    assert got == {
        2193: frozenset({("made", "a")}),
        2194: frozenset({("made", "b")}),
        None: frozenset({("made", "c")}),
    }
    assert misnamed([_row("box: sudo refused 'bob'. x")]) == {}


def test_control_a_row_moved_added_or_fixed_is_a_difference():
    table = {2193: frozenset({("made", "a")})}
    undo = "box: login-proxy undo failed leaving 'alice' via proxy 'su': gone"
    reach = "box: 'alice' cannot reach root to transfer as another user: x"
    assert misnamed([_row(undo, key="a")]) == table
    assert misnamed([]) != table, "a fixed row is no longer in the table"
    assert misnamed([_row(undo, key="a"), _row(undo, key="b")]) != table, "a new row"
    assert misnamed([_row(reach, key="a")]) != table, "under the other issue's wording"


def test_control_an_unknown_wording_is_refused():
    with pytest.raises(AssertionError, match="no known clause"):
        assert_names_the_credential(_reader(), _SUDO_AS_BOB, "bob's password was not right")


@pytest.mark.parametrize(
    "message",
    [
        "box: sudo refused 'bob'. otto gave the password once",
        "box: becoming 'bob' asked for a password and this cred has none.",
        "box: 'bob' asked for a password again after one was sent",
        "box: after becoming 'bob' the shell answered as 'alice', not 'bob'",
        "password refused for bob on box",
    ],
)
def test_control_each_wording_naming_the_refused_account_passes(message):
    assert_names_the_credential(_reader(), _SUDO_AS_BOB, message)
