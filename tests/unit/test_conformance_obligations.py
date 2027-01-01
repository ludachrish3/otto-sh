"""What the conformance suite owes, held against what it collects.

The list is made without a collection, and the collections here are real ones in a
subprocess that open no host. Each comparison of ``account`` is shown to see its own
fault: a transfer dropped from under an answer key, an asked key nobody collects, and
evidence nobody owes.
"""

import ast
import collections
import dataclasses
import os
import subprocess
from pathlib import Path

import pytest

from otto.host.identity import ROOT_LOGIN
from otto.testing.route import whole_key
from tests._fixtures.conformance_child import VENUE_ENV_VARS
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.support_matrix import (
    FTP_JAIL,
    MAIN,
    SURFACES,
    collect_conformance_nodeids,
    row_of,
)
from tests.conformance import _answer, _entry, _obligations, _spaces
from tests.conformance._controls import positive_control_for
from tests.conformance._entry import APP_SHELL, PROXIED, Selection, crossed
from tests.conformance._obligations import (
    DOES_NOT_APPLY,
    MISSING,
    SAMPLED_AWAY,
    Account,
    Evidence,
    Gap,
    account,
    asked_items,
    every_variant,
    evidence_key,
    evidence_of,
    key_of,
    module_of,
    obligations,
    selection_for,
)
from tests.conformance._path_domain import path_domain
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import base_label, cell_label, kind_of_label
from tests.conformance._spaces import space_of
from tests.conformance._venue import BED, HERMETIC

# Its subject is the conformance suite's own plan and judges; the suite runs on one Python.
pytestmark = pytest.mark.interpreter_agnostic


def _evidence_in(nodeids: "list[str]") -> "list[Evidence]":
    return [found for found in map(evidence_key, nodeids) if found is not None]


@pytest.fixture(scope="module")
def bed_ids() -> "list[str]":
    """The whole bed selection's node ids."""
    return collect_conformance_nodeids(bed=True)


@pytest.fixture(scope="module")
def on_the_bed(bed_ids) -> "list[Evidence]":
    return _evidence_in(bed_ids)


@pytest.fixture(scope="module")
def hermetic_ids() -> "list[str]":
    return collect_conformance_nodeids(bed=False)


@pytest.fixture(scope="module")
def hermetic(hermetic_ids) -> "list[Evidence]":
    return _evidence_in(hermetic_ids)


# --- the list -------------------------------------------------------------------------------


def test_the_list_is_sorted_and_names_each_row_at_each_key_once():
    for venue in (BED, HERMETIC):
        named = [(one.behaviour, one.key) for one in obligations(venue)]
        assert named
        assert named == sorted(set(named))


def test_the_list_resolves_each_space_once(monkeypatch):
    """The bed's cells are built through otto's host factory, and many rows share a space."""
    asked = []

    def counted(venue, spaces):
        asked.append((venue, spaces))
        return space_of(venue, spaces)

    # The kept list first: made while the count is on, it would resolve the spaces too.
    expected = obligations(HERMETIC)
    monkeypatch.setattr(_obligations, "space_of", counted)
    assert obligations.__wrapped__(HERMETIC) == expected
    assert asked
    assert len(asked) == len(set(asked))


def test_every_row_is_asked_somewhere_on_the_bed():
    asked = {one.behaviour for one in obligations(BED) if one.asked}
    assert asked == {row.id for row in SURFACES}


def test_the_bed_owes_the_reconciled_totals():
    """A key, a route or an asked key lost from the list is seen here, whatever collection does."""
    owed = obligations(BED)
    assert {
        "routes": sum(len(one.routes) for one in owed),
        "keys": len(owed),
        "asked": sum(one.asked for one in owed),
        "evidence": sum(len(one.drawn) for one in owed),
    } == {"routes": 6039, "keys": 2980, "asked": 2343, "evidence": 2108}


def _every_asked_item():
    """Each item the suite can ask in either venue, drawn or not: its row, its module, its test's
    name and its cell."""
    for venue in (BED, HERMETIC):
        for row, resolved, _drawn in asked_items(venue):
            yield row, module_of(row.contract), row.contract.partition("::")[2], resolved


def _accounts(resolved: ResolvedCell) -> "set[str]":
    """Every account *resolved*'s item can name."""
    named = {resolved.login, resolved.setup_login, resolved.transfer_login, *resolved.hops}
    for one in resolved.targets:
        named |= {one.user, one.via}
    return {ROOT_LOGIN, *(name for name in named if name)}


def test_a_part_is_named_by_role_and_never_by_an_account_and_no_item_has_a_name_twice():
    """One expected result then holds on every route of a behaviour, whatever its accounts are.
    ``put-placement`` has a part per login it is asked as, ``root`` among them."""
    wrong = []
    for row, module, name, resolved in _every_asked_item():
        parts = module.asked_parts(resolved, name) if hasattr(module, "asked_parts") else []
        twice = {part for part in parts if parts.count(part) > 1}
        accounts = _accounts(resolved) - ({ROOT_LOGIN} if row.id == "put-placement" else set())
        by_account = {part for part in parts if accounts & set(part.split("/"))}
        if twice or by_account:
            wrong.append((row.id, cell_label(resolved), twice | by_account))
    assert not wrong


def test_an_obligation_not_asked_says_why():
    for venue in (BED, HERMETIC):
        for one in obligations(venue):
            assert bool(one.reason) != one.asked, one
            assert not one.asked or one.routes
            if not one.asked:
                assert not one.drawn, one
                words = one.reason.removeprefix("asked only on: ")
                assert words, one
                assert words != "The drawn cells this contract is about.", one


def test_a_row_about_a_container_does_not_apply_to_a_device():
    owed = [one for one in obligations(BED) if one.behaviour == "failure-container-stop"]
    assert list(DOES_NOT_APPLY) == ["failure-container-stop"]
    asked = {route.specimen.partition("/")[0] for one in owed if one.asked for route in one.routes}
    assert asked == {"centos7-on-test1", "alpine320-on-test3"}
    assert {one.reason for one in owed if not one.asked} == {"the device runs no container"}


def test_a_structural_reason_is_never_given_where_the_row_is_collected():
    """``DOES_NOT_APPLY`` and the module's own rule say the same of every cell."""
    for row_id, cannot in DOES_NOT_APPLY.items():
        row = row_of(row_id)
        module = module_of(row.contract)
        cells = crossed(space_of(BED, row.domain.spaces), Selection(row.domain.entries, ()))
        for cell in cells:
            assert (cannot(cell) is None) == module.applicable_cell(cell), cell_label(cell)


def test_a_key_holds_every_transfer_and_draws_the_one_collection_keeps():
    """A command's key is one answer over all the transfers its cell can be about."""
    owed = [
        one
        for one in obligations(BED)
        if one.behaviour == "exec-exit-code"
        and all(
            word in one.key
            for word in ("specimen=test2/", "connection=ssh", "landing=bash;", "entry=run")
        )
    ]
    (one,) = owed
    assert {route.transfer.partition("+")[0] for route in one.routes} == {
        "scp",
        "sftp",
        "ftp",
        "nc",
    }
    assert len(one.drawn) == 1


# --- evidence ------------------------------------------------------------------------------


def test_an_extra_space_is_collected_and_accounted_from_one_table(monkeypatch):
    """A space added for collection is in the list of what is owed with no second entry."""
    monkeypatch.setenv("OTTO_CONFORMANCE_BED", "1")
    added = space_of(HERMETIC, (MAIN,))[:1]
    monkeypatch.setitem(_spaces.EXTRA_CELLS, "NEW_CELLS", (lambda _venue=None: added, "new-space"))
    assert _spaces.venue_space(("NEW_CELLS",))[-1:] == added
    for venue in (BED, HERMETIC):
        assert space_of(venue, (MAIN, "new-space"))[-1:] == added
        assert added[0] not in space_of(venue, (MAIN,))[1:]


def test_evidence_on_a_new_extra_space_is_found_by_its_label(monkeypatch):
    """A record of a space only the one table names has a route, so it can be accounted."""
    known = space_of(HERMETIC, (MAIN,))[0]
    added = dataclasses.replace(
        known, cell=dataclasses.replace(known.cell, element="a-host-of-the-new-space")
    )
    monkeypatch.setitem(
        _spaces.EXTRA_CELLS, "NEW_CELLS", (lambda _venue=None: [added], "new-space")
    )
    contract = row_of("transfer-roundtrip").contract
    _obligations._routes_by_label.cache_clear()
    try:
        found = evidence_key(f"{contract}[{cell_label(added)}]")
    finally:
        _obligations._routes_by_label.cache_clear()
    assert found is not None
    assert found == evidence_of(contract, added)


def test_a_label_names_one_route():
    routes = collections.defaultdict(set)
    for venue in (BED, HERMETIC):
        for cell in every_variant(space_of(venue, _spaces.every_space())):
            routes[cell_label(cell)].add(whole_key(_obligations.route_taken(cell)))
    assert routes
    assert {label: found for label, found in routes.items() if len(found) > 1} == {}


def test_every_variant_of_a_cell_has_a_label_and_a_route_of_its_own():
    """The terminal, the entry and the leg: none hides another.

    One walk has two names: an application shell that switches from the login to the account a
    leg logs in as is on that leg's own route. No row asks for both.
    """
    contract = row_of("exec-framing").contract
    space = [cell for cell in space_of(BED, (MAIN,)) if cell.cell.element == "test1"]
    variants = every_variant(space)
    assert {cell.terminal for cell in variants} == {None, True, False}
    assert {cell.entry for cell in variants} == {"", *_entry.DECLARABLE_ENTRIES}
    assert {cell.leg for cell in variants} == {"", *_entry.ALL_LEGS}
    assert len({cell_label(cell) for cell in variants}) == len(variants)
    by_route = collections.defaultdict(list)
    for cell in variants:
        by_route[whole_key(_obligations.route_taken(cell))].append(cell)
    for named, *others in by_route.values():
        for leg in others:
            assert (named.entry, named.leg, named.asked_login) == (APP_SHELL, "", leg.login)
            assert (leg.entry, leg.leg, leg.asked_login) == (APP_SHELL, PROXIED, None)
    for cell in variants:
        assert evidence_key(f"{contract}[{cell_label(cell)}]") == evidence_of(contract, cell)
        assert kind_of_label(cell_label(cell)) == cell.kind
        assert base_label(cell) in {cell_label(base) for base in space}


@pytest.mark.parametrize("venue", [BED, HERMETIC])
@pytest.mark.parametrize("entries", [("run", "session"), ()])
def test_a_modules_draw_chooses_the_cells_and_each_is_asked_in_every_variant(
    venue, entries, monkeypatch
):
    """Collection, the draw and the list of what is owed expand the same cells alike.

    With entries the draw narrows the space itself; without, every cell reaches the module's
    rule, which keeps the same ones and lets the others be written down.
    """
    row = row_of("answer-follow-up")
    asked = Selection(entries, ("proxied",), ("on", "off"))
    monkeypatch.setattr(_entry, "selection_of", lambda _contract: asked)
    module, space = module_of(row.contract), space_of(venue, (MAIN,))
    offered = _entry.space_for(row.contract, space, venue=venue)
    monkeypatch.setattr(_answer, "_venue_domain", lambda draw: draw(space, venue))
    collected = [cell for cell in offered if _answer.in_answer_domain(cell)]
    assert collected == offered if entries else offered == crossed(space, asked)
    kept = module.drawn(space, venue)
    assert {base_label(cell) for cell in collected} == kept
    assert _obligations._drawn_labels(row.contract, space, venue, asked) == {
        cell_label(cell) for cell in collected
    }
    assert {cell.entry for cell in collected} == set(entries or ("",))


def test_a_control_and_a_witness_have_no_evidence_and_every_row_item_has(bed_ids):
    rows = {row.contract for row in SURFACES}
    without = [nodeid for nodeid in bed_ids if evidence_key(nodeid) is None]
    assert any("::test_control_" in nodeid for nodeid in without)
    assert any("test_nc_rung_contract.py" in nodeid for nodeid in without)
    assert {nodeid.partition("[")[0] for nodeid in without}.isdisjoint(rows)
    assert len({evidence_key(nodeid) for nodeid in bed_ids} - {None}) == len(bed_ids) - len(without)


def test_a_row_on_a_cell_no_venue_has_is_refused_by_name():
    with pytest.raises(ValueError, match=r"no venue has a cell 'bed-unix\[gone:ssh:scp\]'"):
        evidence_key(f"{row_of('transfer-roundtrip').contract}[bed-unix[gone:ssh:scp]]")


# --- what is owed against what is collected -------------------------------------------------


def test_the_bed_collects_exactly_what_it_owes(on_the_bed):
    """Nothing asked is missing but what the path draw leaves out on purpose, each by name.

    The draw is the one ``test_the_path_draw_is_what_it_was`` pins; the keys are read off
    the cells here, not off the list under test.
    """
    left_out = set()
    for row in SURFACES:
        if not row.id.startswith("transfer-path-"):
            continue
        space = space_of(BED, row.domain.spaces)
        kept, module = path_domain(space), module_of(row.contract)
        left_out |= {
            Gap(row.id, key_of(row.contract, cell), route="", why=SAMPLED_AWAY)
            for cell in crossed(space, selection_for(row))
            if module.applies(cell) and base_label(cell) not in kept
        }
    assert len(left_out) == 237
    found = account(obligations(BED), on_the_bed)
    assert set(found.not_collected) == left_out
    assert len(found.not_collected) == 237
    assert found.unowed == ()


@pytest.mark.parametrize("venue", ["bed_ids", "hermetic_ids"])
def test_each_item_of_a_contract_is_collected_beside_one_of_its_control(venue, request):
    """A control that runs on fewer cells, or twice on one, vouches for less than it says."""
    asked = collections.Counter(
        nodeid.partition("[")[::2] for nodeid in request.getfixturevalue(venue)
    )
    for row in SURFACES:
        items, controls = (
            {cell: count for (test, cell), count in asked.items() if test == name}
            for name in (row.contract, positive_control_for(row.id))
        )
        assert controls == items, row.id


def test_the_hermetic_venue_collects_exactly_what_it_owes(hermetic):
    found = account(obligations(HERMETIC), hermetic)
    assert found == Account((), ())


def test_dropping_one_of_two_transfers_under_an_answer_key_is_seen(on_the_bed):
    """The key keeps its other transfer, so a comparison by key alone would pass."""
    by_key = collections.defaultdict(list)
    for one in on_the_bed:
        if one.behaviour == "answer-first-expect":
            by_key[one.key].append(one)
    pairs = [found for found in by_key.values() if len(found) == 2]
    assert len(pairs) == 2, "premise: two keys are asked over two transfers"
    dropped = pairs[0][0]
    found = account(obligations(BED), [one for one in on_the_bed if one != dropped])
    missing = [gap for gap in found.not_collected if gap.why == MISSING]
    assert missing == [Gap(*dropped, why=MISSING)]


def test_an_asked_key_nobody_collects_is_missing(on_the_bed):
    gone = next(one for one in on_the_bed if one.behaviour == "exec-exit-code")
    left = [one for one in on_the_bed if (one.behaviour, one.key) != (gone.behaviour, gone.key)]
    missing = [gap for gap in account(obligations(BED), left).not_collected if gap.why == MISSING]
    assert missing == [Gap(*gone, why=MISSING)]


def test_a_key_the_draw_leaves_out_and_a_run_collects_is_no_gap(on_the_bed):
    """The draw kept more than it says: the key has its answer, whatever the draw meant."""
    row = row_of("transfer-path-checksum")
    cell = next(
        cell for cell in space_of(BED, (MAIN,)) if cell_label(cell) == "bed-unix[test1:ssh:sftp]"
    )
    extra = evidence_of(row.contract, cell)
    assert extra is not None
    gap = Gap(row.id, extra.key, route="", why=SAMPLED_AWAY)
    before = account(obligations(BED), on_the_bed)
    assert gap in before.not_collected
    after = account(obligations(BED), [*on_the_bed, extra])
    assert set(before.not_collected) - set(after.not_collected) == {gap}
    assert after.unowed == ()


def test_a_marker_lost_from_a_module_is_evidence_missing(on_the_bed, monkeypatch):
    """The list does not shrink with the collection: the row still says the entry is asked.

    The marker is gone before either side is worked out, so a list made from the markers
    would lose the entry too and miss nothing.
    """
    row, declared = row_of("exec-framing"), obligations(BED)
    marked = _entry.selection_of
    monkeypatch.setattr(
        _entry,
        "selection_of",
        lambda contract: (
            dataclasses.replace(marked(contract), entries=("run",))
            if contract == row.contract
            else marked(contract)
        ),
    )
    owed = obligations.__wrapped__(BED)
    assert owed == declared
    others = [one for one in on_the_bed if one.behaviour != row.id]
    cells = _entry.space_for(row.contract, space_of(BED, row.domain.spaces))
    still = [found for found in (evidence_of(row.contract, cell) for cell in cells) if found]
    missing = [gap for gap in account(owed, [*others, *still]).not_collected if gap.why == MISSING]
    assert still
    assert {gap.behaviour for gap in missing} == {row.id}
    assert [gap.key for gap in missing] == [
        one.key for one in owed if one.behaviour == row.id and "entry=exec" in one.key
    ]
    assert len(missing) == 28


@pytest.mark.parametrize("why", ["not asked there", "outside the domain"])
def test_evidence_nobody_owes_is_named(on_the_bed, why):
    if why == "not asked there":
        no_disk = next(
            one for one in obligations(BED) if one.behaviour == "transfer-mode" and one.reason
        )
        stray = Evidence("transfer-mode", no_disk.key, whole_key(no_disk.routes[0]))
    else:
        (jail,) = [cell for cell in space_of(BED, (MAIN, FTP_JAIL)) if cell.kind == "bed-ftp-jail"]
        found = evidence_of(row_of("transfer-mode").contract, jail)
        assert found is not None
        stray = found
    assert stray not in on_the_bed
    assert account(obligations(BED), [*on_the_bed, stray]).unowed == (stray,)


# --- the children that collect ---------------------------------------------------------------


def test_an_inherited_bed_never_reaches_a_child(monkeypatch):
    """A shell or a lane that exported the bed would have the child run real bed commands."""
    for name in VENUE_ENV_VARS:
        monkeypatch.setenv(name, "1")
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k nothing")
    seen: "list[dict[str, str]]" = []

    def run(*_args, env, **_kwargs):
        seen.append(env)
        return subprocess.CompletedProcess([], 0, "tests/conformance/test_x.py::test_a\n", "")

    monkeypatch.setattr(subprocess, "run", run)
    collect_conformance_nodeids(bed=False)
    collect_conformance_nodeids(bed=True, part="unix")
    hermetic_child, bed_child = seen
    assert not set(VENUE_ENV_VARS) & set(hermetic_child)
    assert hermetic_child["PYTEST_ADDOPTS"] == ""
    assert hermetic_child["PATH"] == os.environ["PATH"]
    told = {name: bed_child.get(name) for name in VENUE_ENV_VARS}
    assert told == dict(zip(VENUE_ENV_VARS, ("1", "unix", None, None, None), strict=True))


def _child_sessions(path: Path) -> "dict[str, str]":
    """The source of each function of *path* that starts a pytest child, by file and name."""
    text = path.read_text(encoding="utf-8")
    if '"pytest"' not in text or "subprocess.run(" not in text:
        return {}
    sessions = {}
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            words = {leaf.value for leaf in ast.walk(node) if isinstance(leaf, ast.Constant)}
            if not {"-m", "pytest"} <= words:
                continue
            source = ast.get_source_segment(text, node) or ""
            if "subprocess.run(" in source:
                sessions[f"{path.name}::{node.name}"] = source
    return sessions


def test_every_test_that_collects_this_suite_in_a_child_takes_one_environment():
    """A child that names the suite, or collects path-less trees that hold it, cannot take the
    outer run's venue: :func:`~tests._fixtures.conformance_child.conformance_child_env`.

    Read from the source, so a call that merges ``os.environ`` back over the helper's answer is
    not seen; none does."""
    holds_none_of_it = {
        "test_bed_module_guests.py",  # a file it writes
        "test_changed_repeat_lanes.py",  # the file it is given
        "test_child_pytest_temproot.py",  # a file it writes
        "test_conftest_doctest_collection.py",  # two directories of tests/unit
        "test_coverage_schema_preinit.py",  # one unit test
        "test_doctest_lane_hermeticity.py",  # doctests
        "test_env_hermeticity.py",  # the unit, integration and e2e trees
        "test_guest_lease.py",  # one probe test of its own file
        "test_retry_semantics.py",  # a file it writes
        "test_unit_repeat_shards.py",  # tests/unit/docs
    }
    trees = (CHECKOUT_ROOT / "tests" / "unit", CHECKOUT_ROOT / "tests" / "_fixtures")
    sessions = {
        name: source
        for tree in trees
        for path in sorted(tree.rglob("*.py"))
        if path != Path(__file__)
        for name, source in _child_sessions(path).items()
    }
    without = {name for name, source in sessions.items() if "conformance_child_env(" not in source}
    assert len(sessions) - len(without) == 9, "a child of this suite came or went: count it here"
    strays = {name for name in without if name.partition("::")[0] not in holds_none_of_it}
    assert not strays, (
        f"{sorted(strays)} start a pytest child with an environment of their own: take "
        f"conformance_child_env, or say here why the child holds none of tests/conformance"
    )


def test_a_collection_that_fails_is_no_smaller_selection(monkeypatch):
    """Ids printed beside an error are those of the modules that did collect."""
    printed = "tests/conformance/test_x.py::test_a\n"
    monkeypatch.setattr(
        subprocess, "run", lambda *_a, **_k: subprocess.CompletedProcess([], 2, printed, "boom")
    )
    with pytest.raises(RuntimeError, match=r"exited 2(?s:.*)boom"):
        collect_conformance_nodeids(bed=False)
