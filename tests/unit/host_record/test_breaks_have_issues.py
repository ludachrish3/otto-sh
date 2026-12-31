"""The record read against the guarantee: every break has a kind with a sentence and an issue.

The whole reading is over the package's one shared generation (``_generate.collected``), the
whole record of each scenario (a variant's rows included, not its stored delta); the reading
itself is tested on small hand-built records, one that breaks each part and one that meets it.
"""

import re
from collections.abc import Callable
from typing import Any

import pytest

from . import _classify
from ._guarantee import (
    AWAITING_AN_ENDING,
    BREAKS,
    CHANGE_KINDS,
    ENDINGS_AWAITING_A_RULING,
    ENDS,
    MISSING_MEANS,
    NEW_WORK_STEPS,
    NOTHING_CHECKED,
    OPENING_STEPS,
    STEP_TEXT,
    TEXT_RULES,
    UNSEEN_PARTS,
    Reading,
    _Reader,
    breaks_of,
    ends_of,
    first_unreached_refusal,
    history_steps,
    reading_of,
    unwinds,
)
from ._record import row_key
from ._store import committed_records

# It reads the committed host record, which is made on one Python.
pytestmark = pytest.mark.interpreter_agnostic

LOGIN_STEPS = frozenset({"ssh-connect", "ssh-refused", "line-login"})
"""The steps that log in as an account (the predicates' own reading)."""

PINNED_COUNTS: dict[str, int] = {
    "work-without-user-not-for-login": 30,
    "transfer-ignores-as-user": 152,
    "as-user-transfer-for-another-user-fails": 96,
    "switches-to-the-user-it-already-is": 99,
    "switch-typed-where-the-user-can-log-in": 227,
    "refused-login-does-not-end-the-call": 320,
    "transfer-goes-through-root-not-the-chain": 308,
    "no-credential-user-not-reached-through-root": 170,
    "as-user-password-not-used-by-every-operation": 66,
    "su-missing-blamed-on-a-password": 87,
    "sudo-right-missing-not-told-from-a-wrong-password": 51,
    "refused-credential-waits-for-the-timeout": 19,
    "declared-login-not-tried": 27,
    "user-option-fails-after-an-attempt": 9,
    "sudo-runs-part-of-the-command-unelevated": 44,
    "container-session-refuses-a-switch": 25,
    "login-ignores-as-user": 26,
    "login-user-refused-as-a-direct-login": 77,
    "login-replays-a-chain-without-its-password": 2,
    "relative-get-not-under-default-dest-dir": 54,
    "relative-get-resolves-against-the-device-root": 2,
    "ftp-refuses-a-named-user": 79,
    "console-transfer-refuses-another-user": 3,
    "verb-not-built-on-this-kind-of-host": 51,
    "undecided": 24,  # embedded put-mode@console: a failed mode= awaits a ruling
}
"""Each kind's row runs and the undecided row runs, pinned exactly: a fix that lowers one
lowers its pin in the same change, and a rise is a new finding, named where its pin is
raised. An exact pin catches a regression that a ceiling would let back up to it."""


async def _readings() -> dict[str, tuple[dict[str, Any], Reading]]:
    return {
        scenario_id: (record, reading_of(record, record["steps"]))
        for scenario_id, record in committed_records().items()
    }


@pytest.mark.asyncio
async def test_every_break_has_a_kind_and_every_kind_a_break() -> None:
    readings = await _readings()
    found = {b.kind for _, r in readings.values() for b in r.breaks}
    assert found - set(BREAKS) == set(), "a break of a kind with no entry"
    assert set(BREAKS) - found == set(), "an entry no call breaks"
    assert set(UNSEEN_PARTS) & set(BREAKS) == set()


def test_every_kind_has_an_issue() -> None:
    for kind, entry in BREAKS.items():
        assert entry.sentence.endswith("."), kind
        assert 1 <= entry.part <= 5, kind
        assert (entry.issue is None) == (kind == "verb-not-built-on-this-kind-of-host"), kind


@pytest.mark.asyncio
async def test_a_verb_not_built_carries_the_issues_of_the_not_built_entries() -> None:
    """Both ways: every not-built entry's issue shows on a row of the kind, and every row of the
    kind carries the issue of a not-built entry."""
    built = {e.issue for e in _classify.TABLE if e.cls == _classify.NOT_BUILT}
    shown = {
        b.issue
        for _, r in (await _readings()).values()
        for b in r.breaks
        if b.kind == "verb-not-built-on-this-kind-of-host"
    }
    assert shown == built
    for e in _classify.TABLE:
        if e.cls == _classify.NOT_BUILT:
            assert e.what in BREAKS["verb-not-built-on-this-kind-of-host"].sentence


@pytest.mark.asyncio
async def test_every_row_run_has_one_verdict_and_each_count_may_only_fall() -> None:
    readings = [r for _, r in (await _readings()).values()]
    for r in readings:
        seen = [(m.row, m.run) for m in r.met] + [(o.row, o.run) for o in r.open]
        seen += [(n.row, n.run) for n in r.not_applicable]
        seen += [(u.row, u.run) for u in r.undecided] + list({(b.row, b.run) for b in r.breaks})
        assert len(seen) == len(set(seen)) == r.read
    counts = dict.fromkeys(PINNED_COUNTS, 0)
    for r in readings:
        for b in r.breaks:
            counts[b.kind] += 1
        counts["undecided"] += len(r.undecided)
    assert set(counts) == set(PINNED_COUNTS) == set(BREAKS) | {"undecided"}
    moved = {k: (v, PINNED_COUNTS[k]) for k, v in counts.items() if v != PINNED_COUNTS[k]}
    assert moved == {}, "a count moved: lower the pin with the fix, or name the new finding"


@pytest.mark.asyncio
async def test_every_text_rule_matches_a_row() -> None:
    """A rule reading otto's words or a step's text that matches nothing was reworded: say which."""
    used = {rule for _, r in (await _readings()).values() for rule in r.rules}
    assert (set(TEXT_RULES) | set(STEP_TEXT)) - used == set()


def test_every_change_a_classified_refusal_quotes_has_one_kind() -> None:
    for entry in _classify.TABLE:
        if entry.change:
            assert len([k for words, k in CHANGE_KINDS if words in entry.change]) == 1, entry


# -- each kind's rows are what its sentence says ---------------------------------------------

Row = dict[str, Any]
Steps = list[dict[str, Any]]


def _facts(record: dict[str, Any], row: Row) -> dict[str, Any]:
    """The declared facts of the user the row is for: its own kind where the call names one,
    else that account's base kind."""
    kinds = record["scenario"]["kinds"]
    if row["kind"] is not None and row["for"]["named"] != "none":
        return next((k for k in kinds if k["kind"] == row["kind"]), {})
    account = row["for"]["user"]
    return next((k for k in kinds if k["account"] == account and k["variant"] == "base"), {})


def _account(record: dict[str, Any], row: Row) -> str | None:
    return row["for"]["user"]


def _in_block(row: Row) -> bool:
    return row["for"]["block"] is not None


def _named(row: Row) -> bool:
    """A user is named: on the call, a handle's switch, a class, or a block."""
    return row["for"]["named"] != "none" or _in_block(row)


def _login_account(record: dict[str, Any]) -> str | None:
    return next((k["account"] for k in record["scenario"]["kinds"] if k.get("login")), None)


def _error(o: dict[str, Any]) -> str:
    return o.get("error", {}).get("message", "")


def _term(record: dict[str, Any]) -> str | None:
    return record["scenario"].get("term")


def _accepted_own(record: dict[str, Any], row: Row) -> bool:
    f = _facts(record, row)
    return (
        _term(record) in f.get("creds", [])
        and not f.get("via")
        and bool(f.get("accepts", {}).get(_term(record)))
    )


def _refused_own(record: dict[str, Any], row: Row) -> bool:
    f = _facts(record, row)
    return _term(record) in f.get("creds", []) and f.get("accepts", {}).get(_term(record)) is False


def _su_target(s: dict[str, Any]) -> str | None:
    """The account a typed ``su - X`` (a bare ``su -``: root) switches to."""
    if s["step"] != "typed":
        return None
    m = re.match(STEP_TEXT["su-to"], str(s.get("line") or s.get("command") or ""))
    return (m.group(1) or "root") if m else None


def _switches(seq: Steps) -> list[tuple[str, str | None, str]]:
    """Each switch typed or made: (target, the account its channel was at, the step). A
    channel's account follows ``CHANNEL_ACCOUNT``, the meaning the reading follows too."""
    at: dict[str, str] = {}
    out = []
    for s in seq:
        target = None
        if s["step"] in ("switched", "switch-refused"):
            target = s["to"]
        elif s["step"] == "typed":
            target = _su_target(s)
        if target is not None:
            out.append((target, at.get(s["channel"]), s["step"]))
        after = s.get("to") if s["step"] in ("switched", "returned") else None
        if after or "as" in s:
            at[s["channel"]] = after or s["as"]
    return out


def _logins(seq: Steps, account: str | None) -> list[dict[str, Any]]:
    return [s for s in seq if s["step"] in LOGIN_STEPS and s.get("account") == account]


def _ran_as(o: dict[str, Any]) -> list[str]:
    return [c.get("ran_as") for c in o.get("commands", []) + o.get("lines", [])]


def _carried_as(seq: Steps) -> list[str | None]:
    """Who each step that states a ``carries`` ran as (its ``as``), staging paths left out."""
    return [s["as"] for s in seq if "carries" in s and "/otto-xfer-" not in s["carries"]["path"]]


def _switched_to(seq: Steps, account: str | None) -> bool:
    return any(s["step"] == "switched" and s["to"] == account for s in seq)


def _can_log_in(rec: dict[str, Any], row: Row, account: str) -> bool:
    """*account* has a credential of its own for the term, no chain, and the server accepts it
    (the row's own variant where it is the row's user)."""
    if account == _account(rec, row):
        return _accepted_own(rec, row)
    f = next(
        (k for k in rec["scenario"]["kinds"] if k["account"] == account and k["variant"] == "base"),
        {},
    )
    term = _term(rec)
    return term in f.get("creds", []) and not f.get("via") and bool(f.get("accepts", {}).get(term))


def _history_steps(rec: dict[str, Any], row: Row) -> list[Steps]:
    """The recorded steps of each earlier call in the row's history, found as the reader finds
    them."""
    return [steps for _, steps in history_steps(rec, rec["steps"], row)]


def _failed_switch(seq: Steps) -> str | None:
    """The target of the first ``su - X`` typed that never became ``switched`` on its channel."""
    for n, s in enumerate(seq):
        target = _su_target(s)
        if target is None:
            continue
        if not any(
            t["step"] == "switched" and t["to"] == target and t["channel"] == s["channel"]
            for t in seq[n + 1 :]
        ):
            return target
    return None


def _block_switch_took(seq: Steps, account: str | None) -> bool:
    """The block's opening ``su - account`` became ``switched`` on the channel it was typed on."""
    opening = next(
        (s["channel"] for s in seq if _su_target(s) == account),
        None,
    )
    return any(
        s["step"] == "switched" and s["to"] == account and s["channel"] == opening for s in seq
    )


def _unanswered_su(seq: Steps, account: str | None) -> bool:
    """A ``su - account`` typed with no answer on its channel before the next line typed there."""
    for n, s in enumerate(seq):
        if _su_target(s) != account:
            continue
        rest = [t for t in seq[n + 1 :] if t["channel"] == s["channel"]]
        stop = next((i for i, t in enumerate(rest) if t["step"] == "typed"), len(rest))
        if not any(t["step"] in ("prompt-answered", "switched") for t in rest[:stop]):
            return True
    return False


def _the_guarantees_refusal(rec: dict[str, Any], row: Row, o: dict[str, Any]) -> bool:
    """Refused today by a refusal the guarantee classes as its own (ruled, or cannot)."""
    if o["outcome"] != "refused":
        return False
    entry = _classify.entry_for(
        _classify.Refusal(
            rec["scenario"]["id"],
            rec["scenario"]["family"],
            row_key(row),
            "live",
            o["error"]["type"],
            _classify.key_of(o["error"]["message"]),
        ),
        _classify.TABLE,
    )
    return entry.cls in (_classify.RULED, _classify.CANNOT)


def _not_built(o: dict[str, Any]) -> bool:
    error = o.get("error", {})
    return any(
        e.cls == _classify.NOT_BUILT
        and e.type == error.get("type")
        and e.message == _classify.key_of(error.get("message", ""))
        for e in _classify.TABLE
    )


def _owners(o: dict[str, Any]) -> list[str]:
    return [f["owner"] for f in o.get("files", []) if f.get("owner")]


def _says_work(rec: dict[str, Any], row: Row, o: dict[str, Any], seq: Steps) -> bool:
    login = _login_account(rec)
    return not _named(row) and (
        any(a != login for a in _owners(o) + _carried_as(seq) + _ran_as(o))
        or any(" -u " in s.get("command", "") for s in seq if s["step"] == "docker-exec")
    )


SAYS: dict[str, Callable[[dict[str, Any], Row, dict[str, Any], Steps], bool]] = {
    "work-without-user-not-for-login": _says_work,
    "transfer-ignores-as-user": lambda rec, row, o, seq: (
        _in_block(row) and any(a != _account(rec, row) for a in _owners(o) + _carried_as(seq))
    ),
    "as-user-transfer-for-another-user-fails": lambda rec, row, o, seq: (
        _in_block(row)
        and row["for"]["named"] == "call"
        and row["for"]["user"] != row["for"]["block"]
        and o.get("error", {}).get("type") == "StagingRefusedError"
    ),
    "switches-to-the-user-it-already-is": lambda rec, row, o, seq: (
        any(target == was for target, was, _ in _switches(seq))
        or (_account(rec, row) == _login_account(rec) and "cannot reach root" in _error(o))
    ),
    "switch-typed-where-the-user-can-log-in": lambda rec, row, o, seq: (
        row["verb"] in ("run", "exec", "app_shell", "put", "get", "login")
        and any(
            w not in (None, t) and step != "switch-refused" and _can_log_in(rec, row, t)
            for steps in [seq, *_history_steps(rec, row)]
            for t, w, step in _switches(steps)
        )
    ),
    "refused-login-does-not-end-the-call": lambda rec, row, o, seq: (
        _refused_own(rec, row)
        and (
            o["outcome"] == "completed"
            or any(
                s["step"] in ("ssh-connect", "elevated", "switched")
                for s in seq[next(i for i, s in enumerate(seq) if s["step"] == "ssh-refused") + 1 :]
            )
        )
    ),
    "declared-login-not-tried": lambda rec, row, o, seq: (
        _refused_own(rec, row)
        and not _logins(seq, _account(rec, row))
        and o["outcome"] != "completed"
        and any(t == _account(rec, row) for t, _, _ in _switches(seq))
    ),
    "transfer-goes-through-root-not-the-chain": lambda rec, row, o, seq: (
        bool(_facts(rec, row).get("via"))
        and row["verb"] in ("put", "get")
        and (
            any(t == _account(rec, row) and w == "root" for t, w, _ in _switches(seq))
            or "cannot reach root" in _error(o)
        )
    ),
    "no-credential-user-not-reached-through-root": lambda rec, row, o, seq: (
        (_term(rec) not in _facts(rec, row).get("creds", []) or _account(rec, row) == "root")
        and ("asked for a password" in _error(o) or "cannot reach root" in _error(o))
        and rec["scenario"]["reaches_root"]["can"]
    ),
    "as-user-password-not-used-by-every-operation": lambda rec, row, o, seq: (
        _in_block(row)
        and row["for"]["supplied"] is not None
        and _block_switch_took(seq, _account(rec, row))
        and _unanswered_su(seq, _account(rec, row))
        and (
            "asked for a password" in _error(o)
            or o.get("error", {}).get("type") == "UnsupportedOnUserlandError"
            or (o["outcome"] == "failed" and "error" not in o)
        )
    ),
    "su-missing-blamed-on-a-password": lambda rec, row, o, seq: (
        "su" not in rec["scenario"].get("elevation", ["su"])
        and "rejected password" in _error(o)
        and (target := _failed_switch(seq)) is not None
        and (
            not _can_log_in(rec, row, target)
            or "on a handle" in row["varied"].split("+")
            or row["verb"] == "handle"
        )
    ),
    "sudo-right-missing-not-told-from-a-wrong-password": lambda rec, row, o, seq: (
        any(s["step"] == "sudo-refused" and s.get("why") in MISSING_MEANS for s in seq)
        and o["outcome"] in ("failed", "failed-after-attempt")
    ),
    "refused-credential-waits-for-the-timeout": lambda rec, row, o, seq: (
        (at := first_unreached_refusal(_Reader(rec, rec["steps"]), seq, _password_refusal))
        is not None
        and (
            bool(o.get("timed_out"))
            or any(
                s["step"] in NEW_WORK_STEPS or (s["step"] == "typed" and not unwinds(seq[at:], n))
                for n, s in enumerate(seq[at:])
            )
        )
    ),
    "sudo-runs-part-of-the-command-unelevated": lambda rec, row, o, seq: (
        "sudo" in row["varied"]
        and any(a != "root" for a in _ran_as(o))
        and any(s["step"] == "ran" and s.get("as") == "root" for s in seq)
    ),
    "container-session-refuses-a-switch": lambda rec, row, o, seq: (
        rec["scenario"]["family"] == "container" and "user is fixed" in _error(o)
    ),
    "login-ignores-as-user": lambda rec, row, o, seq: (
        row["verb"] == "login" and _in_block(row) and _ran_as(o)[:1] != [_account(rec, row)]
    ),
    "login-user-refused-as-a-direct-login": lambda rec, row, o, seq: (
        row["verb"] == "login"
        and row["kind"] is not None
        and o["outcome"] == "refused"
        and not seq
        and not _logins(seq, _account(rec, row))
        and not _the_guarantees_refusal(rec, row, o)
    ),
    "login-replays-a-chain-without-its-password": lambda rec, row, o, seq: (
        row["verb"] == "login"
        and bool(_facts(rec, row).get("via"))
        and "whom sudo asks" in _error(o)
    ),
    "relative-get-not-under-default-dest-dir": lambda rec, row, o, seq: (
        row["verb"] == "get"
        and {"relative path", "default_dest_dir"} <= set(row["varied"].split("+"))
        and o["outcome"] == "completed"
        and any(
            re.match(STEP_TEXT["fetched-elsewhere"], str(f.get("check", "")))
            for f in o.get("files", [])
        )
    ),
    "relative-get-resolves-against-the-device-root": lambda rec, row, o, seq: (
        rec["scenario"]["family"] == "embedded"
        and row["verb"] == "get"
        and any(
            re.match(STEP_TEXT["bare-name"], s["command"])
            for s in seq
            if s["step"] == "device-fs-read"
        )
    ),
    "ftp-refuses-a-named-user": lambda rec, row, o, seq: (
        row.get("backend") == "ftp" and "over ftp" in _error(o)
    ),
    "console-transfer-refuses-another-user": lambda rec, row, o, seq: (
        _term(rec) == "console"
        and row["verb"] in ("put", "get")
        and o["outcome"] == "refused"
        and "console is single-client" in _error(o)
    ),
    "verb-not-built-on-this-kind-of-host": lambda rec, row, o, seq: (
        o["outcome"] in ("refused", "failed-after-attempt") and _not_built(o)
    ),
    "user-option-fails-after-an-attempt": lambda rec, row, o, seq: (
        rec["scenario"]["family"] == "embedded"
        and row["verb"] in ("app_shell", "handle")
        and o["outcome"] == "failed-after-attempt"
        and "is not supported on this host's sessions" in _error(o)
    ),
}
"""Each kind's sentence, said again over the record's own fields and its evidence (who each
step ran as, why sudo refused, the chain, the switch from root, the way reached after a
refusal): every row of the kind must show it, so a wrong row fails the test."""


@pytest.mark.asyncio
async def test_every_row_of_a_kind_is_what_its_sentence_says() -> None:
    assert set(SAYS) == set(BREAKS)
    for record, reading in (await _readings()).values():
        rows = {row_key(r): r for r in record["calls"]}
        for b in reading.breaks:
            row = rows[b.row]
            part = row[b.run]
            o = record["outcomes"][part["outcome"]]
            seq = [record["steps"][i] for i in record["sequences"].get(part.get("outside"), [])]
            assert SAYS[b.kind](record, row, o, seq), (b.kind, record["scenario"]["id"], b.row)


# -- how each kind ends once fixed ------------------------------------------------------------


def _onto_another_as_non_root(rec: dict[str, Any], row: Row) -> bool:
    return "onto-other" in row["varied"].split("+") and _account(rec, row) != "root"


def _missing_means(rec: dict[str, Any], row: Row, o: dict[str, Any], seq: Steps) -> bool:
    """The row shows a means that does not exist: sudo said a right is missing, the host has
    no su for a switch otto tried, a host with no users was given one, or the user has no
    credential, no chain and no elevation to be reached by."""
    about = rec["scenario"]
    return (
        any(s["step"] == "sudo-refused" and s.get("why") in MISSING_MEANS for s in seq)
        or ("su" not in about.get("elevation", ["su"]) and _failed_switch(seq) is not None)
        or _refused_by_the_facts(rec, row) is not None
        or _sudo_missing(rec, row)
        or (not about.get("users", True) and _named(row))
        or _no_means(rec, row)
    )


def _no_means(rec: dict[str, Any], row: Row) -> bool:
    """No means to the row's user exists on its setup: the user has stated facts, has no
    accepted login of its own, no chain or password of its own for ``su`` where the host
    has ``su``, no password supplied with the call, and the host's login cannot reach
    root."""
    facts, term = _facts(rec, row), _term(rec)
    fact = rec["scenario"].get("reaches_root")
    if "creds" not in facts or fact is None:
        return False
    own = term in facts["creds"] and facts.get("accepts", {}).get(term)
    supplied = row["for"]["supplied"] is not None
    has_su = "su" in rec["scenario"].get("elevation", ["su"])
    su = has_su and (facts.get("via") or facts.get("accepts", {}).get("su"))
    return not (own or supplied or su or fact["can"])


def _carrier(rec: dict[str, Any], row: Row) -> str | None:
    """Who ``scp``/``sftp`` gets in as for the row's user: the user where its own login is
    accepted, else the first hop of its chain, else of the login's, else the login."""
    facts = _facts(rec, row)
    if _term(rec) in facts.get("creds", []) and facts.get("accepts", {}).get(_term(rec)):
        return _account(rec, row)
    login = next(k for k in rec["scenario"]["kinds"] if k.get("login"))
    return (facts.get("via") or login.get("via") or [login["account"]])[0]


def _sudo_missing(rec: dict[str, Any], row: Row) -> bool:
    """A ``sudo`` row whose elevating user (the named user, else the login) has no sudoers
    right: the host has no elevation, or the user is not the login, the one account the
    world's sudoers names, and sudo asks a password the login has none of for it."""
    if "sudo" not in row["varied"].split("+") or "elevation" not in rec["scenario"]:
        return False
    elevating = _account(rec, row) if row["for"]["named"] != "none" else _login_account(rec)
    about = rec["scenario"]
    elevation = about.get("elevation") or []
    if not elevation or elevating != _login_account(rec):
        return True
    asks_none = "sudo-no-password" in elevation
    login_password = any(
        p.get("owner") == elevating and p.get("source") == "credential" and p["accepts"].get("sudo")
        for p in about.get("passwords", {}).values()
    )
    return not (asks_none or ("sudo" in elevation and login_password))


def _password_refusal(step: dict[str, Any]) -> bool:
    return step["step"] in ("sudo-refused", "switch-refused") and step.get("why") == "password"


def _password_refused_today(seq: Steps) -> bool:
    return any(_password_refusal(s) for s in seq)


def _on_a_handle(row: Row) -> bool:
    return row["verb"] == "handle" or "on a handle" in row["varied"].split("+")


def _refused_by_the_facts(rec: dict[str, Any], row: Row) -> str | None:
    """Why the row run's facts alone say it ends refused once fixed, read here without the
    reader: no means to a named user; a native ``put`` for another account than the login
    where nobody can make the hand-over; ``sudo`` on a host with no elevation."""
    about = rec["scenario"]
    if about.get("users", True) and row["for"]["named"] != "none" and _no_means(rec, row):
        return "no means to the user"
    if (
        row["verb"] == "put"
        and row.get("backend") in ("scp", "sftp")
        and _carrier(rec, row) != _account(rec, row)
        and not about["reaches_root"]["can"]
    ):
        return "a hand-over nobody can make"
    if "sudo" in row["varied"].split("+") and about.get("elevation") == []:
        return "sudo with no elevation"
    return None


TODAY_DIFFERS = {
    "works": lambda rec, row, o, seq: (
        o["outcome"] != "completed"
        and not _refused_own(rec, row)
        and not _onto_another_as_non_root(rec, row)
    ),
    "refused": lambda rec, row, o, seq: (
        not _the_guarantees_refusal(rec, row, o) and _missing_means(rec, row, o, seq)
    ),
    "fails at the login": lambda rec, row, o, seq: (
        _refused_own(rec, row)
        and (
            o["outcome"] in ("completed", "refused")
            or not any(s["step"] == "ssh-refused" for s in seq)
            or any(
                s["step"] in ("ssh-connect", "elevated", "switched")
                for s in seq[next(i for i, s in enumerate(seq) if s["step"] == "ssh-refused") :]
            )
        )
    ),
    "fails at the write": lambda rec, row, o, seq: _onto_another_as_non_root(rec, row),
    "different result": lambda rec, row, o, seq: o["outcome"] == "completed",
    "same result": lambda rec, row, o, seq: (
        o["outcome"] == "completed" or _password_refused_today(seq)
    ),
}
"""For each ending, the reason today's row run shows for it: a call that will work fails
today for none of the reasons that would make it fail once fixed; a refusal is owed where a
means is missing and today's refusal is not the guarantee's own; a refused own login is not
where today's call ended; a put onto another account's file as a user other than root; and
a call whose result (or only its route) changes completed today."""


@pytest.mark.asyncio
async def test_every_break_states_how_it_ends_once_fixed() -> None:
    assert set(TODAY_DIFFERS) == set(ENDS)
    awaiting: set[tuple[str, str, str]] = set()
    for record, reading in (await _readings()).values():
        rows = {row_key(r): r for r in record["calls"]}
        endings: dict[tuple[str, str], set[str]] = {}
        for b in reading.breaks:
            ends = ends_of(b)
            endings.setdefault((b.row, b.run), set()).add(ends)
            if ends == AWAITING_AN_ENDING:
                awaiting.add((record["scenario"]["id"], b.row, b.run))
                continue
            assert ends in ENDS
            row = rows[b.row]
            why = _refused_by_the_facts(record, row)
            refused_login = _refused_own(record, row) and not _on_a_handle(row)
            assert (
                why is None or ends == "refused" or (ends == "fails at the login" and refused_login)
            ), (why, ends, b.row, b.run)
            assert not (_on_a_handle(row) and ends == "fails at the login"), (b.row, b.run)
            assert not (
                "elevation" not in record["scenario"]
                and "sudo" in row["varied"].split("+")
                and ends == "refused"
            ), ("a host that states no elevation is never refused for want of it", b.row, b.run)
            assert not (ends == "works" and _onto_another_as_non_root(record, rows[b.row]))
            assert not (
                ends in ("works", "same result", "different result")
                and _named(rows[b.row])
                and _no_means(record, rows[b.row])
            ), ("a user with no means on this setup cannot end with a result", b.row, b.run)
            # a dry run contacts nothing: its ending is its live twin's, read against the live run
            part = rows[b.row].get("live") or rows[b.row][b.run]
            o = record["outcomes"][part["outcome"]]
            seq = [record["steps"][i] for i in record["sequences"].get(part.get("outside"), [])]
            assert TODAY_DIFFERS[ends](record, rows[b.row], o, seq), (
                b.kind,
                ends,
                record["scenario"]["id"],
                b.row,
            )
        assert all(len(e) == 1 for e in endings.values()), "one ending per row run"
    assert awaiting == ENDINGS_AWAITING_A_RULING, (
        sorted(awaiting - ENDINGS_AWAITING_A_RULING),
        sorted(ENDINGS_AWAITING_A_RULING - awaiting),
    )


@pytest.mark.asyncio
async def test_every_step_that_first_names_a_channel_opens_it() -> None:
    """A channel this call names first is opened by an opening step, unless a history call
    opened it (a pooled session); the user's own terminal is not a channel of the host."""
    for record, _ in (await _readings()).values():
        reused = {
            r["live"]["outside"] for r in record["calls"] if (r.get("live") or {}).get("history")
        }
        outside = {
            r["live"]["outside"] for r in record["calls"] if "outside" in (r.get("live") or {})
        }
        for q in outside - reused:
            seen: set[str] = set()
            for i in record["sequences"][q]:
                s = record["steps"][i]
                channel = s.get("channel")
                if channel in (None, "terminal") or channel in seen:
                    continue
                if channel.split(".")[0] not in seen:
                    assert s["step"] in OPENING_STEPS, (record["scenario"]["id"], q, s)
                seen.add(channel)


# -- the reading on hand-built records ------------------------------------------------------

_SSH_KINDS = [
    {
        "kind": "login",
        "account": "alice",
        "creds": ["ssh"],
        "accepts": {"ssh": True},
        "login": True,
    },
    {"kind": "own-credential", "account": "bob", "creds": ["ssh"], "accepts": {"ssh": True}},
    {
        "kind": "chain",
        "account": "carol",
        "creds": ["ssh"],
        "accepts": {"su": True},
        "via": ["alice"],
    },
    {"kind": "root-refused", "account": "root", "creds": ["ssh"], "accepts": {"ssh": False}},
]


def _record(
    rows: list[tuple[Row, dict[str, Any], list[dict[str, Any]]]],
    *,
    kinds: list[dict[str, Any]] | None = None,
    family: str = "unix",
    term: str | None = "ssh",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """A record of *rows* (row fields, live outcome, live steps) and its steps table."""
    steps: dict[str, Any] = {}
    record: dict[str, Any] = {
        "scenario": {
            "id": "made",
            "family": family,
            "backends": [],
            "term": term,
            "users": True,
            "elevation": ["sudo", "su"],
            "reaches_root": {"can": True, "by": ["sudo"]},
            "passwords": {
                "alice": {"owner": "alice", "source": "credential", "accepts": {"sudo": True}}
            },
            "kinds": [{"variant": "base", **k} for k in (kinds or _SSH_KINDS)],
        },
        "sequences": {},
        "outcomes": {},
        "calls": [],
    }
    for n, (fields, outcome, seq) in enumerate(rows):
        ids = []
        for m, step in enumerate(seq):
            steps[f"s{n}.{m}"] = step
            ids.append(f"s{n}.{m}")
        record["sequences"][f"q{n}"] = ids
        record["outcomes"][f"o{n}"] = outcome
        record["calls"].append({**fields, "live": {"outcome": f"o{n}", "outside": f"q{n}"}})
    return record, steps


def _kinds(record_and_steps: tuple[dict[str, Any], dict[str, Any]]) -> set[str]:
    return {b.kind for b in breaks_of(*record_and_steps)}


def _command(ran_as: str) -> dict[str, Any]:
    return {"outcome": "completed", "commands": [{"ran_as": ran_as}]}


def _put(owner: str, check: str = "agrees") -> dict[str, Any]:
    return {
        "outcome": "completed",
        "files": [{"path": "/tmp/f", "owner": owner, "now": "as asked", "check": check}],
    }


def _row(
    id_: str,
    verb: str,
    kind: str | None,
    varied: str,
    backend: str | None = None,
    *,
    block: str | None = None,
    supplied: str | None = None,
    user: str | None = None,
) -> Row:
    """A hand-built row; whom it is for follows its kind (else the login, alice) and *block*."""
    account = next((k["account"] for k in _SSH_KINDS if k["kind"] == kind), None)
    about = {
        "user": user or account or block or "alice",
        "named": "call" if kind is not None else "none",
        "block": block,
        "supplied": supplied,
    }
    row: Row = {"id": id_, "verb": verb, "kind": kind, "varied": varied, "for": about}
    if backend is not None:
        row["backend"] = backend
    return row


def test_part_1_no_user_named_is_the_login() -> None:
    row = _row("put", "put", None, "baseline", "scp")
    assert "work-without-user-not-for-login" in _kinds(_record([(row, _put("bob"), [])]))
    assert _kinds(_record([(row, _put("alice"), [])])) == set()


def test_part_2_a_user_the_server_accepts_is_logged_in_as() -> None:
    row = _row("run-user-own-credential", "run", "own-credential", "user")
    switched = [
        {"step": "ssh-connect", "channel": "c1", "account": "alice"},
        {"step": "handshake", "channel": "c1.ch1", "as": "alice"},
        {"step": "switched", "channel": "c1.ch1", "to": "bob"},
    ]
    logged_in = [{"step": "ssh-connect", "channel": "c1", "account": "bob"}]
    assert "switch-typed-where-the-user-can-log-in" in _kinds(
        _record([(row, _command("bob"), switched)])
    )
    assert _kinds(_record([(row, _command("bob"), logged_in)])) == set()


def test_part_2_the_user_already_there_is_not_switched_to() -> None:
    row = _row("run-user-login", "run", "login", "user")
    again = [
        {"step": "ssh-connect", "channel": "c1", "account": "alice"},
        {"step": "handshake", "channel": "c1.ch1", "as": "alice"},
        {"step": "typed", "channel": "c1.ch1", "as": "alice", "line": "su - alice"},
    ]
    assert "switches-to-the-user-it-already-is" in _kinds(
        _record([(row, _command("alice"), again)])
    )
    assert _kinds(_record([(row, _command("alice"), again[:2])])) == set()


def test_part_2_a_refused_login_ends_the_call() -> None:
    row = _row("put-user-root-refused", "put", "root-refused", "user", "scp")
    refused = {"step": "ssh-refused", "channel": "c1", "account": "root"}
    fallback = [refused, {"step": "ssh-connect", "channel": "c2", "account": "alice"}]
    failed = {
        "outcome": "failed-after-attempt",
        "error": {"type": "PermissionDenied", "message": "x"},
    }
    assert "refused-login-does-not-end-the-call" in _kinds(_record([(row, _put("root"), fallback)]))
    reading = reading_of(*_record([(row, failed, [refused])]))
    assert reading.breaks == []
    assert [m.why for m in reading.met] == [
        "the host refused a declared credential and the call ended there"
    ]


_SU_REFUSED = [
    {"step": "ssh-connect", "channel": "c1", "account": "alice"},
    {"step": "typed", "channel": "c1.ch1", "as": "alice", "line": "su - root"},
    {"step": "switch-refused", "channel": "c1.ch1", "to": "root", "why": "password"},
    {"step": "resync", "channel": "c1.ch1", "as": "alice"},
]
_REFUSED_AT_ONCE = {
    "outcome": "failed-after-attempt",
    "error": {
        "type": "LoginProxyError",
        "message": "box: after becoming 'root' the shell answered as 'alice', not 'root'",
    },
}


def _waits(outcome: dict[str, Any], seq: Steps) -> bool:
    row = _row("run-sudo", "run", None, "sudo")
    return "refused-credential-waits-for-the-timeout" in _kinds(_record([(row, outcome, seq)]))


def test_the_wait_after_a_refusal_is_a_break_and_a_direct_refusal_is_not() -> None:
    timed_out = {"outcome": "failed", "status": "Error", "timed_out": True}
    assert _waits(timed_out, _SU_REFUSED)
    assert not _waits(_REFUSED_AT_ONCE, _SU_REFUSED)


def test_new_work_after_a_refusal_is_a_break_on_its_own() -> None:
    probed = [
        *_SU_REFUSED,
        {"step": "channel-open", "channel": "c1.ch2"},
        {"step": "userland-probed", "channel": "c1.ch2", "as": "alice"},
    ]
    assert _waits(_REFUSED_AT_ONCE, probed)
    unwound = [
        *_SU_REFUSED,
        {"step": "typed", "channel": "c1.ch1", "as": "alice", "line": "exit"},
        {"step": "returned", "channel": "c1.ch1", "to": "alice"},
    ]
    assert not _waits(_REFUSED_AT_ONCE, unwound)


def test_a_refusal_the_call_got_past_is_not_this_break() -> None:
    """The account was reached another way after the refusal: other kinds read that."""
    reached = [*_SU_REFUSED, {"step": "switched", "channel": "c1.ch1", "to": "root"}]
    assert not _waits({"outcome": "failed", "status": "Error", "timed_out": True}, reached)


def test_reaching_another_account_after_the_refusal_does_not_hide_the_wait() -> None:
    elsewhere = [*_SU_REFUSED, {"step": "ssh-connect", "channel": "c2", "account": "bob"}]
    assert _waits({"outcome": "failed", "status": "Error", "timed_out": True}, elsewhere)


def test_a_second_switch_typed_after_the_refusal_is_new_work() -> None:
    again = [
        *_SU_REFUSED,
        {"step": "typed", "channel": "c1.ch1", "as": "alice", "line": "su - root"},
    ]
    assert _waits(_REFUSED_AT_ONCE, again)


def test_a_refused_user_password_ends_as_today() -> None:
    """A ``user=`` row whose password is refused, timing out: its ending holds by today's run."""
    row = _row("run-user-own-credential", "run", "own-credential", "user")
    seq = [
        {"step": "ssh-connect", "channel": "c1", "account": "alice"},
        {"step": "typed", "channel": "c1.ch1", "as": "alice", "line": "su - bob"},
        {"step": "switch-refused", "channel": "c1.ch1", "to": "bob", "why": "password"},
    ]
    timed_out = {"outcome": "failed", "status": "Error", "timed_out": True}
    record = _record([(row, timed_out, seq)])
    (b,) = [b for b in breaks_of(*record) if b.kind == "refused-credential-waits-for-the-timeout"]
    ends = ends_of(b)
    assert ends in ENDS
    assert TODAY_DIFFERS[ends](record[0], row, timed_out, seq), ends


def test_a_refusal_of_an_account_the_plan_does_not_name_is_not_this_break() -> None:
    other = [
        *_SU_REFUSED[:2],
        {"step": "switch-refused", "channel": "c1.ch1", "to": "bob", "why": "password"},
    ]
    assert not _waits({"outcome": "failed", "status": "Error", "timed_out": True}, other)


def test_part_2_a_missing_means_is_not_a_refused_credential() -> None:
    row = _row("exec-sudo-user-own-credential", "exec", "own-credential", "sudo+user")
    not_sudoer = [
        {"step": "ssh-connect", "channel": "c1", "account": "bob"},
        {"step": "sudo-refused", "channel": "c1.ch1", "why": "not in sudoers"},
    ]
    error = {
        "outcome": "failed-after-attempt",
        "error": {
            "type": "PasswordRefusedError",
            "message": "otto gave the password once and sudo turned it down",
        },
    }
    assert "sudo-right-missing-not-told-from-a-wrong-password" in _kinds(
        _record([(row, error, not_sudoer)])
    )
    asked = [{**not_sudoer[0]}, {"step": "sudo-refused", "channel": "c1.ch1", "why": "password"}]
    assert _kinds(_record([(row, error, asked)])) == set()


def test_part_3_sudo_runs_the_whole_command_as_root() -> None:
    row = _row("exec-sudo", "exec", None, "sudo")
    assert "sudo-runs-part-of-the-command-unelevated" in _kinds(
        _record([(row, _command("alice"), [])])
    )
    assert _kinds(_record([(row, _command("root"), [])])) == set()


def test_part_4_a_relative_get_reads_under_default_dest_dir() -> None:
    get = _row(
        "get-relative-default-dest-dir", "get", None, "relative path+default_dest_dir", "scp"
    )
    home = {
        "outcome": "completed",
        "files": [
            {
                "path": "/tmp/f",
                "check": "fetched, but not the file asked for: the one at /home/alice/f",
            }
        ],
    }
    there = {"outcome": "completed", "files": [{"path": "/tmp/f", "check": "agrees"}]}
    assert _kinds(_record([(get, home, [])])) == {"relative-get-not-under-default-dest-dir"}
    assert _kinds(_record([(get, there, [])])) == set()


def _refused(entry: "_classify.Entry") -> dict[str, Any]:
    return {"outcome": "refused", "error": {"type": entry.type, "message": entry.message}}


def test_part_5_a_change_is_a_break_and_a_ruling_is_not() -> None:
    plain = [e for e in _classify.TABLE if "<" not in e.message and e.family is None]
    change = next(e for e in plain if "ftp" in e.change and not e.dry_only)
    ruled = next(e for e in plain if e.cls == _classify.RULED and not e.dry_only)
    row = _row("put-user-own-credential", "put", "own-credential", "user", "ftp")
    assert _kinds(_record([(row, _refused(change), [])])) == {"ftp-refuses-a-named-user"}
    assert _kinds(_record([(row, _refused(ruled), [])])) == set()


@pytest.mark.parametrize(
    "carrier",
    ["scp", "sftp-put", "ftp-data", "nc-connect", "shell-put-chunk"],
)
def test_part_5_a_refusal_after_the_payload_is_carried_is_a_break(carrier: str) -> None:
    plain = [e for e in _classify.TABLE if "<" not in e.message and e.family is None]
    ruled = next(e for e in plain if e.cls == _classify.RULED and not e.dry_only)
    row = _row("put", "put", None, "baseline", "scp")
    carried = [
        {
            "step": carrier,
            "channel": "c1.ch1",
            "as": "alice",
            "carries": {"direction": "put", "path": "/tmp/f"},
        }
    ]
    assert "refused-after-the-payload-was-carried" in _kinds(
        _record([(row, _refused(ruled), carried)])
    )
    assert _kinds(_record([(row, _refused(ruled), [])])) == set()


def test_root_onto_a_file_that_exists_is_open_not_a_break() -> None:
    row = _row("put-onto-other", "put", None, "onto-other", "shell", user="root")
    onto = {
        "outcome": "completed",
        "files": [{"path": "/tmp/f", "owner": "root", "now": "changed, differs in owner"}],
    }
    root_login = [{"kind": "login", "account": "root", "creds": ["ssh"], "login": True}]
    reading = reading_of(*_record([(row, onto, [])], kinds=root_login))
    assert reading.breaks == []
    assert len(reading.open) == 1
    row = _row("put-onto-other", "put", None, "onto-other", "shell")
    reading = reading_of(*_record([(row, onto, [])]))
    assert reading.open == []
    assert [b.kind for b in reading.breaks] == ["put-not-written-as-user"]


def test_a_container_with_no_user_named_passes_no_u() -> None:
    row = _row("exec", "exec", None, "baseline")
    row["for"]["user"] = None  # a container that names no user: the image decides
    kinds = [{"kind": "none", "account": None}]
    plain = [
        {"step": "docker-exec", "channel": "d1", "as": "alice", "command": "docker exec -i X sh"}
    ]
    with_u = [{**plain[0], "command": "docker exec -i -u root X sh"}]
    reading = reading_of(*_record([(row, _command("app"), plain)], kinds=kinds, family="container"))
    assert reading.breaks == []
    assert len(reading.met) == 1
    assert _kinds(_record([(row, _command("app"), with_u)], kinds=kinds, family="container")) == {
        "work-without-user-not-for-login"
    }


def _verdicts(record_and_steps: tuple[dict[str, Any], dict[str, Any]]) -> Reading:
    return reading_of(*record_and_steps)


@pytest.mark.parametrize("check", ["differs in mode", "differs in bytes", "the file is not there"])
def test_a_completed_put_whose_check_disagrees_is_never_met(check: str) -> None:
    row = _row("put-mode", "put", None, "mode", "scp")
    reading = _verdicts(_record([(row, _put("alice", check), [])]))
    assert reading.met == []
    assert [u.reason for u in reading.undecided] == [
        f"completed, but the record's check says: /tmp/f: {check}"
    ]
    agreed = _verdicts(_record([(row, _put("alice"), [])]))
    assert [m.why for m in agreed.met] == ["completed, and the record's checks agree"]


def test_a_completed_command_that_ran_as_another_account_is_never_met() -> None:
    row = _row("run-user-own-credential", "run", "own-credential", "user")
    reading = _verdicts(_record([(row, _command("alice"), [])]))
    assert reading.met == []
    assert reading.breaks or reading.undecided


def test_a_dry_run_that_declined_is_not_applicable() -> None:
    row = _row("run", "run", None, "baseline")
    reading = _verdicts(_record([(row, {"outcome": "declined"}, [])]))
    assert [n.reason for n in reading.not_applicable] == ["a dry run declined, contacting nothing"]
    assert reading.met == []


def test_reader_text_code_formats_every_identifier() -> None:
    """The sentences, what is not built and the endings are reader text a docs page shows:
    an identifier (a name with ``_`` or ``()``) appears only inside backticks."""
    texts = [e.sentence for e in BREAKS.values()] + list(ENDS.values())
    texts += [e.what for e in _classify.TABLE if e.what]
    bare = [
        (text, word)
        for text in texts
        for word in re.sub(r"`[^`]*`", " ", text).split()
        if "_" in word or "()" in word
    ]
    assert bare == []


@pytest.mark.parametrize(
    "carrier",
    [
        {"step": "scp", "channel": "c2.ch1", "as": "bob", "command": "scp -t /tmp"},
        {"step": "sftp-put", "channel": "c2.ch1", "as": "bob", "path": "/tmp/f"},
        {"step": "ftp-data", "channel": "f1.d1", "as": "bob"},
        {"step": "nc-connect", "channel": "nc1", "as": "bob"},
        {"step": "shell-put-chunk", "channel": "c1.ch1", "as": "bob", "command": "printf"},
    ],
    ids=["scp", "sftp", "ftp", "nc", "shell"],
)
def test_a_put_carried_as_another_account_is_caught_on_every_backend(
    carrier: dict[str, Any],
) -> None:
    row = _row("put", "put", None, "baseline", carrier["step"])
    seq = [
        {"step": "ftp", "channel": "f1", "account": "bob", "command": "PASS"},
        {**carrier, "carries": {"direction": "put", "path": "/tmp/f"}},
    ]
    assert "work-without-user-not-for-login" in _kinds(_record([(row, _put("alice"), seq)]))
    alice = [{**seq[0], "account": "alice"}, {**seq[1]}]
    if "as" in carrier:
        alice[1]["as"] = "alice"
    assert _kinds(_record([(row, _put("alice"), alice)])) == set()


_CONSOLE_KINDS = [
    {
        "kind": "login",
        "account": "alice",
        "creds": ["console"],
        "accepts": {"console": True},
        "login": True,
    },
    {
        "kind": "own-credential",
        "account": "bob",
        "creds": ["console"],
        "accepts": {"console": True},
    },
]


def _undecided(reading: Reading) -> list[str]:
    return [u.reason for u in reading.undecided]


def test_a_console_put_whose_bytes_differ_is_not_met() -> None:
    row = _row("put-user-own-credential", "put", "own-credential", "user", "shell")
    reading = _verdicts(
        _record([(row, _put("bob", "differs in bytes"), [])], kinds=_CONSOLE_KINDS, term="console")
    )
    assert reading.met == []
    assert _undecided(reading) == [
        "completed, but the record's check says: /tmp/f: differs in bytes"
    ]


def test_a_console_put_inside_a_block_whose_bytes_differ_is_not_met() -> None:
    row = _row(
        "put-in-as-user-own-credential", "put", None, "as_user:own-credential", "shell", block="bob"
    )
    reading = _verdicts(
        _record([(row, _put("bob", "differs in bytes"), [])], kinds=_CONSOLE_KINDS, term="console")
    )
    assert reading.met == []
    assert len(reading.undecided) == 1


def test_a_console_exec_whose_output_differs_is_not_met() -> None:
    row = _row("exec-user-own-credential", "exec", "own-credential", "user")
    outcome = {"outcome": "completed", "commands": [{"ran_as": "bob", "output": "differs"}]}
    reading = _verdicts(_record([(row, outcome, [])], kinds=_CONSOLE_KINDS, term="console"))
    assert reading.met == []
    assert len(reading.undecided) == 1


@pytest.mark.parametrize("field_", ["output", "status"])
def test_a_container_run_whose_output_or_status_differs_is_not_met(field_: str) -> None:
    row = _row("run", "run", None, "baseline")
    row["for"]["user"] = None
    kinds = [{"kind": "none", "account": None}]
    plain = [{"step": "docker-exec", "channel": "d1", "as": "app", "command": "docker exec X sh"}]
    outcome = {"outcome": "completed", "commands": [{"ran_as": "app", field_: "differs"}]}
    reading = _verdicts(_record([(row, outcome, plain)], kinds=kinds, family="container"))
    assert reading.met == []
    assert len(reading.undecided) == 1


def test_a_completed_put_with_no_file_check_is_undecided() -> None:
    row = _row("put", "put", None, "baseline", "scp")
    reading = _verdicts(_record([(row, {"outcome": "completed"}, [])]))
    assert reading.met == []
    assert _undecided(reading) == [NOTHING_CHECKED]


@pytest.mark.parametrize("can", [True, False])
def test_cannot_reach_root_is_judged_on_the_hosts_fact(can: bool) -> None:
    row = _row("run-user-no-credential", "run", "no-credential", "user")
    kinds = [*_SSH_KINDS, {"kind": "no-credential", "account": "erin", "creds": []}]
    outcome = {
        "outcome": "failed-after-attempt",
        "error": {
            "type": "LoginProxyError",
            "message": "box: 'alice' cannot reach root to transfer as another user",
        },
    }
    record, steps = _record([(row, outcome, [])], kinds=kinds)
    record["scenario"]["reaches_root"] = {"can": can, "by": ["sudo"] if can else []}
    reading = reading_of(record, steps)
    if can:
        assert [b.kind for b in reading.breaks] == ["no-credential-user-not-reached-through-root"]
    else:
        assert reading.breaks == []
        assert len(reading.met) == 1


def test_the_sentence_check_needs_a_timeout_or_new_work_and_no_reach_past_the_refusal() -> None:
    says = SAYS["refused-credential-waits-for-the-timeout"]
    row = _row("run-sudo", "run", None, "sudo")
    timed_out = {"outcome": "failed", "status": "Error", "timed_out": True}
    reached = [*_SU_REFUSED, {"step": "switched", "channel": "c1.ch1", "to": "root"}]
    record, steps = _record([(row, timed_out, _SU_REFUSED)])
    rec = {**record, "steps": steps}
    assert says(rec, row, timed_out, _SU_REFUSED)
    assert not says(rec, row, _REFUSED_AT_ONCE, _SU_REFUSED), "an error alone is no wait"
    assert not says(rec, row, timed_out, reached), "the refused account was reached after"


def _replayed(
    scenario: str,
    row_id: str,
    backend: "str | None" = None,
    *,
    timed_out: bool = False,
    typed: "dict[str, Any] | None" = None,
) -> "dict[str, str]":
    """The kinds read on one committed row, each with its evidence, replayed with its call
    timing out or with a typed step planted at the end of its steps."""
    import copy

    record = copy.deepcopy(committed_records()[scenario])
    row = next(r for r in record["calls"] if r["id"] == row_id and r.get("backend") == backend)
    if timed_out:
        record["outcomes"]["planted"] = {"outcome": "failed", "status": "Error", "timed_out": True}
        row["live"]["outcome"] = "planted"
    if typed is not None:
        record["steps"]["typed.planted"] = {**typed, "step": "typed"}
        seq = record["sequences"][row["live"]["outside"]]
        record["sequences"]["planted"] = [*seq, "typed.planted"]
        row["live"]["outside"] = "planted"
    key = f"{row_id}@{backend}" if backend else row_id
    return {b.kind: b.evidence for b in reading_of(record, record["steps"]).breaks if b.row == key}


def test_a_refused_switch_credential_is_read_beside_another_finding() -> None:
    kind = "refused-credential-waits-for-the-timeout"
    row = ("unix-telnet", "exec-sudo-user-own-credential")
    assert kind not in _replayed(*row)
    assert kind in _replayed(*row, typed={"as": "bob", "channel": "t2", "line": "su - carol"})


def test_an_earlier_refused_login_does_not_hide_a_later_refused_switch() -> None:
    kind = "refused-credential-waits-for-the-timeout"
    row = ("unix-ssh-proxied-login", "put-user-root-credential-refused", "scp")
    evidence = _replayed(*row, timed_out=True).get(kind, "")
    assert evidence.startswith("switch-refused (password) on c2.ch2;"), evidence
