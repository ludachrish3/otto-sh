"""Every refusal in every generated record has exactly one entry in the classification table.

Every record is read through ``_generate.collected``: the package's one generation per
scenario, shared with every other test that needs it.
"""

import ast
from pathlib import Path

import pytest

from tests._fixtures.paths import CHECKOUT_ROOT

from ._classify import (
    EARLIER_HISTORY,
    NOT_BUILT,
    RULED,
    TABLE,
    UNCLASSIFIED,
    Entry,
    Refusal,
    entry_for,
    find,
    key_of,
    problems_of,
    refusals_of,
)
from ._ledger import HarnessFault
from ._store import committed_records
from .scenarios import scenarios

UNCLASSIFIED_ENTRIES = 20
"""The ``unclassified`` entries today: it may only fall, and the pin is lowered with it."""


async def _refusals() -> list[Refusal]:
    """Every refusal of every scenario, from the committed record (faults are not judged
    here: the generation tests own that)."""
    found = []
    records = committed_records()
    for scenario_id, scenario in scenarios().items():
        found.extend(refusals_of(records[scenario_id], scenario.family))
    return found


def _refusal(message: str, *, family: str = "unix", type_: str = "ValueError") -> Refusal:
    return Refusal(scenario="s", family=family, row="r", run="live", type=type_, message=message)


@pytest.mark.asyncio
async def test_every_refusal_has_exactly_one_entry():
    found = await _refusals()
    assert found, "generation produced no refusal at all"
    for refusal in found:
        entry_for(refusal, TABLE)  # raises naming the refusal when it has none or two


@pytest.mark.asyncio
async def test_every_entry_matches_a_refusal():
    found = await _refusals()
    unused = [e for e in TABLE if not any(e.matches(r) for r in found)]
    assert unused == []


def test_a_refusal_with_no_entry_fails():
    assert find(_refusal("nobody wrote this"), TABLE) is None
    with pytest.raises(HarnessFault, match="no entry"):
        entry_for(_refusal("nobody wrote this"), TABLE)


def test_two_entries_that_match_one_refusal_fail():
    message = "box: refused"
    table = (
        Entry("ValueError", message, UNCLASSIFIED),
        Entry("ValueError", message, UNCLASSIFIED, family="unix"),
    )
    with pytest.raises(HarnessFault, match="2 entries"):
        entry_for(_refusal(message), table)


def test_a_family_entry_matches_only_its_family():
    entry = Entry("ValueError", "m", UNCLASSIFIED, family="local")
    assert entry.matches(_refusal("m", family="local"))
    assert not entry.matches(_refusal("m", family="unix"))


def test_a_dry_refusal_whose_live_call_is_not_refused_is_its_own_key():
    dry_only = Entry("ValueError", "m", UNCLASSIFIED, dry_only=True)
    plain = Entry("ValueError", "m", UNCLASSIFIED)
    found = Refusal(
        scenario="s",
        family="unix",
        row="r",
        run="dry",
        type="ValueError",
        message="m",
        dry_only=True,
    )
    assert dry_only.matches(found)
    assert not plain.matches(found)
    assert not dry_only.matches(_refusal("m"))


def test_the_key_symbolises_record_symbols_and_keeps_names():
    assert key_of("box: <R0> as 'bob' on <R12>") == "box: <R> as 'bob' on <R>"
    assert key_of("cs:4001 'alice'") == "cs:4001 'alice'"
    assert (
        key_of("unknown login 'erin'; creds define: carol, alice, bob [telnet]")
        == "unknown login 'erin'; creds define: <none for 'erin'>"
    )


def test_a_login_with_no_credential_and_one_scoped_elsewhere_get_different_keys():
    none = key_of("unknown login 'bob'; creds define: alice, carol")
    scoped = key_of("unknown login 'bob'; creds define: carol, bob [telnet], alice")
    assert none == "unknown login 'bob'; creds define: <none for 'bob'>"
    assert scoped == "unknown login 'bob'; creds define: <'bob' [telnet]>"
    assert key_of("unknown login 'bob'; creds define: bob [telnet], alice") == scoped
    assert key_of("unknown login 'bob'; creds define: bobby, alice") == none


def test_no_two_entries_share_a_key():
    keys = [(e.type, e.message, e.family) for e in TABLE]
    assert len(keys) == len(set(keys))
    overlapping = [
        (a.type, a.message)
        for i, a in enumerate(TABLE)
        for b in TABLE[i + 1 :]
        if (a.type, a.message) == (b.type, b.message) and None in (a.family, b.family)
    ]
    assert overlapping == []


def test_a_not_built_entry_without_an_issue_or_what_it_lacks_fails():
    assert problems_of(Entry("ValueError", "m", NOT_BUILT))
    assert problems_of(Entry("ValueError", "m", NOT_BUILT, issue=1))
    assert not problems_of(Entry("ValueError", "m", NOT_BUILT, issue=1, what="login here"))


def test_a_ruled_entry_without_its_citation_fails():
    assert problems_of(Entry("ValueError", "m", RULED))
    assert not problems_of(Entry("ValueError", "m", RULED, cite="spec, 2026-11-22"))


def test_an_unknown_class_fails():
    assert problems_of(Entry("ValueError", "m", "maybe"))


def test_every_entry_cites_what_its_class_requires():
    assert [(e.message, problems_of(e)) for e in TABLE if problems_of(e)] == []


def test_every_message_in_the_table_is_already_a_key():
    assert [e.message for e in TABLE if key_of(e.message) != e.message] == []


def test_the_unclassified_count_is_pinned():
    count = sum(1 for e in TABLE if e.cls == UNCLASSIFIED)
    assert count == UNCLASSIFIED_ENTRIES, (
        "the unclassified entries may only fall; lower the pin when they do"
    )


def _defines(path: Path, name: str) -> bool:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return any(
        isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == name
        for node in tree.body
    )


def test_every_earlier_history_refusal_names_a_test_that_exists():
    assert EARLIER_HISTORY
    missing = []
    for what, test in EARLIER_HISTORY:
        relative, _, name = test.partition("::")
        path = CHECKOUT_ROOT / relative
        if not path.is_file() or not _defines(path, name):
            missing.append((what, test))
    assert missing == []


def test_a_multi_protocol_scope_is_one_entry_of_the_credential_list():
    key = key_of("unknown login 'bob'; creds define: alice, bob [ssh, telnet], carol")
    assert key == "unknown login 'bob'; creds define: <'bob' [ssh, telnet]>"
