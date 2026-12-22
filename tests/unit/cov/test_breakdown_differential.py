"""Every breakdown switch combination builds the same report but for the breakdowns it drops.

The project (``tests/_fixtures/breakdown_differential.py``) runs every input the
switches could disturb through the real pipeline: a fresh run, a revoked and an
aging manual capture, a superseded one, an override, two exclusion rules,
overlapping products on one line, non-zero branches and a productless
tracefile. Against the both-on report, each combination must keep every line's
hits, branches, flags and revoked runs, and every file's exclusions and
functions; it differs only in ``run_hits`` (``contexts``) and in the products
``CoverageStore.product_hits`` reads (``products``).
"""

from typing import Any

import pytest
import pytest_asyncio

from otto.coverage.renderer.spa_data import build_index_payload
from otto.coverage.store.model import Breakdown, CoverageStore, RunCredit
from tests._fixtures.breakdown_differential import (
    ALL_BREAKDOWNS,
    BRANCH_EXCLUDED_LINE,
    BRANCH_LINE,
    EXCLUDED_LINE,
    OVERLAP_LINE,
    STALE_LINE,
    SUPERSEDED_LINE,
    TRACEFILE_LINE,
    ZERO_LINE,
    DifferentialProject,
    breakdown_id,
    build_project,
    line_without_breakdowns,
    report,
)


def _file_view(store: CoverageStore) -> dict[str, Any]:
    (record,) = store.files()
    d = record.to_dict(breakdown=store.breakdown)
    d["lines"] = {
        n: line_without_breakdowns(lr.to_dict(breakdown=Breakdown()))
        for n, lr in record.lines.items()
    }
    return d


def _products(store: CoverageStore, line: RunCredit) -> dict[str, dict[str, int]]:
    return {p: h.counts for p, h in store.product_hits(line).items()}


@pytest_asyncio.fixture
async def both_on(tmp_path) -> tuple[DifferentialProject, CoverageStore]:
    project = build_project(tmp_path)
    return project, await report(project, tmp_path / "out-both-on", Breakdown())


@pytest.mark.asyncio
async def test_the_both_on_report_holds_every_case(both_on):
    """Positive control: each case the switches must not disturb is really in the report."""
    _, store = both_on
    (record,) = store.files()
    lines = record.lines
    runs = {r.label: r for r in store.runs}
    assert sorted(runs) == ["bench-1/fw", "bench-9/bl", "r1/bl", "r1/fw", "trace"]
    # Revoked: no credit, the run kept as stale. Aging: credit kept.
    assert lines[STALE_LINE].state == "stale"
    assert lines[STALE_LINE].stale_runs == [runs["bench-1/fw"].id]
    assert (lines[STALE_LINE].run_hits, _products(store, lines[STALE_LINE])) == ({}, {})
    assert runs["bench-9/bl"].aging is True
    assert lines[SUPERSEDED_LINE].state == "aging"
    assert lines[SUPERSEDED_LINE].hits.for_tier("manual") == 0  # superseded never lands
    assert lines[SUPERSEDED_LINE].run_hits == {runs["bench-9/bl"].id: 1}
    assert _products(store, lines[SUPERSEDED_LINE]) == {"bl": {"field": 1}}
    # Overlapping products, and the productless tracefile folds into none.
    assert _products(store, lines[OVERLAP_LINE]) == {
        "fw": {"system": 3, "manual": 2},
        "bl": {"system": 2},
    }
    assert lines[TRACEFILE_LINE].run_hits == {runs["trace"].id: 6}
    assert _products(store, lines[TRACEFILE_LINE]) == {}
    # With run contexts on, no line keeps its own copy of its products.
    assert all(not line.product_hits for line in lines.values())
    # Branches, exclusions and the override.
    assert [b.hits.counts for b in lines[BRANCH_LINE].branches] == [{"system": 4}, {}, {}]
    assert EXCLUDED_LINE not in lines
    assert record.excluded_lines == {EXCLUDED_LINE}
    assert record.branch_excluded_lines == {BRANCH_EXCLUDED_LINE}
    assert lines[BRANCH_EXCLUDED_LINE].branches == []
    assert lines[8].asserted == {"bench": [0]}
    assert lines[8].run_hits == {}


@pytest.mark.asyncio
async def test_the_both_on_report_credits_branches_as_it_credits_lines(both_on):
    """Each branch is credited to the runs and products that took it, as its line is."""
    _, store = both_on
    (record,) = store.files()
    lines = record.lines
    runs = {r.label: r for r in store.runs}

    def branch(n: int):
        (b,) = lines[n].branches
        return b

    # The manual run credits its product and tier; the overlapping system runs hold no branch.
    assert branch(OVERLAP_LINE).run_hits == {runs["bench-1/fw"].id: 2}
    assert _products(store, branch(OVERLAP_LINE)) == {"fw": {"manual": 2}}
    # Only the aging capture's branch lands: the superseded one never registered a run.
    assert branch(SUPERSEDED_LINE).run_hits == {runs["bench-9/bl"].id: 1}
    assert _products(store, branch(SUPERSEDED_LINE)) == {"bl": {"field": 1}}
    assert branch(SUPERSEDED_LINE).hits.counts == {"field": 1}
    # The revoked capture's branch sits on an unmapped line and is dropped with it.
    assert lines[STALE_LINE].branches == []
    # The productless tracefile credits its run and no product.
    assert branch(TRACEFILE_LINE).run_hits == {runs["trace"].id: 6}
    assert _products(store, branch(TRACEFILE_LINE)) == {}
    assert branch(TRACEFILE_LINE).hits.counts == {"trace": 6}
    # An override asserts lines only: the branch keeps its own reachability and hits, no credit.
    assert lines[ZERO_LINE].asserted == {"bench": [0]}
    assert branch(ZERO_LINE).reachable == {"system": True}
    assert branch(ZERO_LINE).hits.counts == {}
    assert (branch(ZERO_LINE).run_hits, _products(store, branch(ZERO_LINE))) == ({}, {})
    # With run contexts on, no branch keeps its own copy of its products.
    assert all(not b.product_hits for line in lines.values() for b in line.branches)


@pytest.mark.asyncio
async def test_every_line_folds_the_products_its_run_map_names(both_on):
    """On every line, each product's tiers are the tiers of its runs that hit it.

    That is how the report derived a line's products from ``run_hits`` before
    ``CoverageStore.product_hits`` existed: ``{run.product: {run.tier}}`` over
    the runs with a positive count that name a product.
    """
    _, store = both_on
    (record,) = store.files()
    for n, line in record.lines.items():
        derived: dict[str, set[str]] = {}
        for run_id, count in line.run_hits.items():
            run = store.runs[run_id]
            if count > 0 and run.product:
                derived.setdefault(run.product, set()).add(run.tier)
        folded = {p: set(h.counts) for p, h in store.product_hits(line).items()}
        assert folded == derived, f"line {n}"


@pytest.mark.asyncio
@pytest.mark.parametrize("breakdown", ALL_BREAKDOWNS, ids=breakdown_id)
async def test_each_combination_keeps_everything_but_its_breakdowns(both_on, breakdown, tmp_path):
    project, reference = both_on
    store = await report(project, tmp_path / "out", breakdown)

    assert _file_view(store) == _file_view(reference)
    assert [r.to_dict() for r in store.runs] == [r.to_dict() for r in reference.runs]
    assert store.tier_order == reference.tier_order
    (record,), (ref_record,) = store.files(), reference.files()
    for n, line in record.lines.items():
        ref = ref_record.lines[n]
        assert line.run_hits == (ref.run_hits if breakdown.contexts else {})
        assert _products(store, line) == (_products(reference, ref) if breakdown.products else {})
        # Only a store without run contexts keeps a line's products on the line.
        if not breakdown.line_products:
            assert line.product_hits == {}
        assert [b.branch_id for b in line.branches] == [b.branch_id for b in ref.branches]
        for b, ref_b in zip(line.branches, ref.branches, strict=True):
            assert b.run_hits == (ref_b.run_hits if breakdown.contexts else {})
            assert _products(store, b) == (
                _products(reference, ref_b) if breakdown.products else {}
            )
            if not breakdown.line_products:
                assert b.product_hits == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("breakdown", ALL_BREAKDOWNS, ids=breakdown_id)
async def test_store_json_round_trips_every_line_and_the_tree_stats(breakdown, tmp_path):
    """A saved store loads back to the same lines and the same tree.

    With run contexts on, ``store.json`` keeps no per-line product map: the
    loaded store reads its products from the run maps, so the product tree
    stats (``product_tier_sets``, ``product_lines``) come out unchanged.
    """
    project = build_project(tmp_path)
    store = await report(project, tmp_path / "out", breakdown)
    store.save(path=tmp_path / "store.json")
    loaded = CoverageStore.load(path=tmp_path / "store.json")

    (record,), (loaded_record,) = store.files(), loaded.files()
    assert loaded_record.lines.keys() == record.lines.keys()
    for n, line in record.lines.items():
        assert loaded_record.lines[n].run_hits == line.run_hits, f"line {n}"
        assert loaded_record.lines[n].product_hits == line.product_hits, f"line {n}"
        assert _products(loaded, loaded_record.lines[n]) == _products(store, line), f"line {n}"
        for b, loaded_b in zip(line.branches, loaded_record.lines[n].branches, strict=True):
            assert loaded_b.run_hits == b.run_hits, f"line {n} branch {b.branch_id}"
            assert loaded_b.product_hits == b.product_hits, f"line {n} branch {b.branch_id}"
            assert _products(loaded, loaded_b) == _products(store, b), f"line {n} {b.branch_id}"
    assert any(_products(store, line) for line in record.lines.values()) == breakdown.products

    def tree(s: CoverageStore) -> dict[str, Any]:
        return build_index_payload(s, report_title="P", prefix=project.root, stamp="S")["tree"]

    assert tree(loaded) == tree(store)
