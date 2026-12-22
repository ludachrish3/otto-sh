"""The store credits a line through ``CoverageStore.credit_run``, each breakdown only when on.

``contexts`` keeps the per-run map (``LineRecord.run_hits``). ``products`` gives
each line its products' per-tier counts, read through
``CoverageStore.product_hits``: folded from the run map with run contexts on,
and kept on the line itself (``LineRecord.product_hits``) only with them off.
Both loaders credit through the one helper, and the store keeps each line's
breakdowns across save and load.
"""

import json
import re
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from otto.coverage.capture.gitio import blob_sha, head_commit
from otto.coverage.capture.model import Capture, CaptureFileCov
from otto.coverage.merge.tracefile import TracefileLoader
from otto.coverage.store.model import (
    BranchHits,
    Breakdown,
    CoverageStore,
    FileRecord,
    LineHits,
    LineRecord,
    RunCredit,
)
from otto.coverage.validity import (
    apply_manual_capture,
    load_capture_into_store,
    register_capture_run,
)
from tests._fixtures.breakdown_differential import (
    ALL_BREAKDOWNS,
    breakdown_id,
    line_without_breakdowns,
)
from tests._fixtures.gitrepo import git_env
from tests._fixtures.paths import TESTS_ROOT

SAMPLE_STORE = TESTS_ROOT / "_fixtures/formats/coverage-store/11.json"


def _store(breakdown: Breakdown | None = None, *, product: str = "fw") -> CoverageStore:
    store = CoverageStore(tier_order=["e2e"])
    store.breakdown = breakdown or Breakdown()
    store.add_run(tier="e2e", source="run", board="h1", host="h1", product=product)
    return store


@pytest.fixture(params=["line", "branch"])
def new_record(request) -> Callable[..., RunCredit]:
    """A maker of a credited record: a line, then a branch (both carry credit alike).

    Keyword arguments set the record's credit fields.
    """
    if request.param == "line":
        return lambda **credit: LineRecord(line_number=1, **credit)
    return lambda **credit: BranchHits(block=0, branch=0, **credit)


def _counts(record: RunCredit) -> dict[str, dict[str, int]]:
    return {product: hits.counts for product, hits in record.product_hits.items()}


def _products(store: CoverageStore, record: RunCredit) -> dict[str, dict[str, int]]:
    return {product: hits.counts for product, hits in store.product_hits(record).items()}


class TestCreditRun:
    def test_credit_run_both_on(self, new_record):
        """With run contexts on, the run map is the record's only copy of its products."""
        store, record = _store(), new_record()
        store.credit_run(record, 0, 3)
        assert record.run_hits == {0: 3}
        assert record.product_hits == {}
        assert _products(store, record) == {"fw": {"e2e": 3}}

    def test_credit_run_contexts_off(self, new_record):
        store, record = _store(Breakdown(contexts=False)), new_record()
        store.credit_run(record, 0, 3)
        assert record.run_hits == {}
        assert _counts(record) == {"fw": {"e2e": 3}}
        assert store.product_hits(record) is record.product_hits

    def test_credit_run_products_off(self, new_record):
        store, record = _store(Breakdown(products=False)), new_record()
        store.credit_run(record, 0, 3)
        assert record.run_hits == {0: 3}
        assert record.product_hits == {}
        assert store.product_hits(record) == {}  # the run map is not read as products

    def test_credit_run_unnamed_product(self, new_record):
        """A ``--tier`` tracefile's run names no product, so it folds into none."""
        store, record = _store(product=""), new_record()
        store.credit_run(record, 0, 3)
        assert record.run_hits == {0: 3}
        assert record.product_hits == {}

    @pytest.mark.parametrize(("run_id", "count"), [(0, 0), (None, 3)])
    def test_credit_run_ignores_zero_and_none(self, new_record, run_id, count):
        store, record = _store(), new_record()
        store.credit_run(record, run_id, count)
        assert (record.run_hits, record.product_hits) == ({}, {})

    @pytest.mark.parametrize("run_id", [-1, 1])
    def test_credit_run_refuses_a_run_id_the_table_lacks(self, new_record, run_id):
        """A negative id would silently pick the last run; an id past the end has no run."""
        store, record = _store(), new_record()
        with pytest.raises(
            ValueError, match=rf"run id {run_id} is not in the run table \(1 runs\)"
        ):
            store.credit_run(record, run_id, 3)
        assert (record.run_hits, record.product_hits) == ({}, {})

    def test_credits_add_up(self, new_record):
        store, record = _store(), new_record()
        store.credit_run(record, 0, 3)
        store.credit_run(record, 0, 2)
        assert record.run_hits == {0: 5}
        assert _products(store, record) == {"fw": {"e2e": 5}}


class TestProductHits:
    """``CoverageStore.product_hits``: the one read of a record's products."""

    def test_folds_each_run_of_a_product_under_its_tier(self, new_record):
        store = CoverageStore(tier_order=["e2e", "unit"])
        store.add_run(tier="e2e", source="run", host="h1", product="fw")
        store.add_run(tier="unit", source="unit", product="fw")
        store.add_run(tier="e2e", source="run", host="h2", product="bl")
        store.add_run(tier="e2e", source="tracefile")
        record = new_record()
        record.run_hits = {0: 2, 1: 4, 2: 1, 3: 9}
        assert _products(store, record) == {"fw": {"e2e": 2, "unit": 4}, "bl": {"e2e": 1}}
        assert record.product_hits == {}  # a read, not a write

    def test_a_zero_count_and_an_unknown_run_fold_into_nothing(self, new_record):
        store, record = _store(), new_record()
        record.run_hits = {0: 0, 5: 3, -1: 2}
        assert store.product_hits(record) == {}

    def test_products_off_reads_no_products(self, new_record):
        store, record = _store(Breakdown(products=False)), new_record()
        record.run_hits = {0: 3}
        assert store.product_hits(record) == {}


class TestMergeCredit:
    def test_merge_adds_run_and_product_hits(self, new_record):
        a, b = new_record(), new_record()
        a.run_hits = {0: 1}
        b.run_hits = {0: 2, 1: 5}
        a.product_hits = {"fw": LineHits(counts={"e2e": 2})}
        b.product_hits = {"fw": LineHits(counts={"e2e": 1}), "bl": LineHits(counts={"unit": 4})}
        a.merge(b)
        assert a.run_hits == {0: 3, 1: 5}
        assert _counts(a) == {"fw": {"e2e": 3}, "bl": {"unit": 4}}
        assert b.product_hits["fw"].counts == {"e2e": 1}  # the merged-in record is left alone
        assert b.run_hits == {0: 2, 1: 5}

    def test_merge_does_not_share_product_hits_with_the_merged_in_record(self, new_record):
        a, b = new_record(), new_record()
        b.product_hits = {"bl": LineHits(counts={"unit": 4})}
        a.merge(b)
        a.product_hits["bl"].add("unit", 1)
        assert b.product_hits["bl"].counts == {"unit": 4}

    @pytest.mark.parametrize("matched", [True, False])
    def test_a_line_merge_keeps_a_branchs_credit_matched_or_not(self, matched):
        """An unmatched branch is merged in through ``BranchHits.merge``, so no field is missed."""
        mine = LineRecord(line_number=1)
        if matched:
            mine.branches.append(BranchHits(block=0, branch=0))
        theirs = LineRecord(line_number=1)
        theirs_branch = theirs.get_or_create_branches([(0, 0)])[0]
        theirs_branch.hits.add("e2e", 2)
        theirs_branch.set_reachable("e2e", True)
        theirs_branch.run_hits = {0: 2}
        theirs_branch.product_hits = {"fw": LineHits(counts={"e2e": 2})}
        mine.merge(theirs)
        (merged,) = mine.branches
        assert merged is not theirs_branch
        assert (merged.hits.counts, merged.reachable) == ({"e2e": 2}, {"e2e": True})
        assert merged.run_hits == {0: 2}
        assert _counts(merged) == {"fw": {"e2e": 2}}
        # The merged record shares no dict with its source.
        merged.run_hits[0] = 9
        merged.product_hits["fw"].add("e2e", 1)
        merged.hits.add("e2e", 1)
        merged.reachable["unit"] = True
        assert theirs_branch.run_hits == {0: 2}
        assert theirs_branch.product_hits["fw"].counts == {"e2e": 2}
        assert theirs_branch.hits.counts == {"e2e": 2}
        assert theirs_branch.reachable == {"e2e": True}


class TestGetOrCreateBranches:
    def test_finds_existing_creates_missing_and_returns_in_order(self):
        line = LineRecord(line_number=1)
        (first,) = line.get_or_create_branches([(0, 1)])
        got = line.get_or_create_branches([(1, 1), (0, 1), (0, 0)])
        assert [b.branch_id for b in got] == [(1, 1), (0, 1), (0, 0)]
        assert got[1] is first
        assert [b.branch_id for b in line.branches] == [(0, 1), (1, 1), (0, 0)]

    def test_an_id_repeated_in_one_batch_is_one_record(self):
        line = LineRecord(line_number=1)
        a, b, c = line.get_or_create_branches([(0, 0), (0, 1), (0, 0)])
        assert a is c
        assert a is not b
        assert len(line.branches) == 2

    def test_a_reassigned_branch_list_is_read_afresh(self):
        line = LineRecord(line_number=1)
        line.get_or_create_branches([(0, 0)])
        kept = BranchHits(block=2, branch=2)
        line.branches = [kept]
        assert line.get_or_create_branches([(2, 2)]) == [kept]
        assert line.get_or_create_branches([(2, 2)])[0] is kept

    def test_add_branch_hits_folds_a_repeated_branch_into_one_record(self):
        store = _store()
        line = LineRecord(line_number=1)
        store.add_branch_hits(line, "e2e", [(0, 0, 2), (0, 1, None), (0, 0, 3)], run_id=0)
        first, second = line.branches
        assert (first.hits.counts, first.run_hits) == ({"e2e": 5}, {0: 5})
        assert (second.reachable, second.hits.counts) == ({"e2e": False}, {})

    def test_add_branch_hits_takes_a_one_shot_iterable(self):
        store = _store()
        line = LineRecord(line_number=1)
        store.add_branch_hits(line, "e2e", iter([(0, 0, 1)]), run_id=0)
        assert [b.run_hits for b in line.branches] == [{0: 1}]


class TestMergeFile:
    """A store merges a record only when it keeps everything the record holds.

    The record is judged by what its lines and their branches hold, never by
    what the caller says about it: per-run hits need run contexts, a per-record
    product map needs ``Breakdown.line_products``.
    """

    @staticmethod
    def _record(
        breakdown: Breakdown, count: int, holder: str = "line"
    ) -> tuple[CoverageStore, FileRecord]:
        """A file whose line 1 holds the credit itself, or only its branch (0, 0) does."""
        store = _store(breakdown)
        record = store.get_or_create_file(path=Path("/a.c"))
        line = record.get_or_create_line(1)
        line.hits.add("e2e", count)
        target = line if holder == "line" else line.get_or_create_branches([(0, 0)])[0]
        store.credit_run(target, 0, count)
        return store, record

    @pytest.mark.parametrize("holder", ["line", "branch"])
    @pytest.mark.parametrize(
        ("mine", "theirs"),
        [
            (b, other)
            for b in ALL_BREAKDOWNS
            for other in ALL_BREAKDOWNS
            if (other.contexts and not b.contexts) or (other.line_products and not b.line_products)
        ],
        ids=breakdown_id,
    )
    def test_a_record_holding_what_the_store_drops_is_refused(self, mine, theirs, holder):
        store, _ = self._record(mine, 3)
        _, record = self._record(theirs, 2, holder)
        with pytest.raises(ValueError, match=r"cannot merge /a\.c") as exc:
            store.merge_file(record=record)
        where = "line 1" if holder == "line" else r"line 1 branch \(0, 0\)"
        assert re.search(rf"{where} holds ", str(exc.value))
        assert repr(mine) in str(exc.value)
        (mine_record,) = store.files()
        assert mine_record.lines[1].hits.counts == {"e2e": 3}  # untouched

    @pytest.mark.parametrize("holder", ["line", "branch"])
    def test_a_product_fold_into_a_default_store_is_refused(self, holder):
        """The probe: contexts-off products-on credit would be lost by a both-on store."""
        store = _store()
        _, record = self._record(Breakdown(contexts=False, products=True), 2, holder)
        with pytest.raises(ValueError, match="per-record product map"):
            store.merge_file(record=record)

    @pytest.mark.parametrize("holder", ["line", "branch"])
    def test_run_hits_into_a_contexts_off_store_are_refused(self, holder):
        store = _store(Breakdown(contexts=False, products=True))
        _, record = self._record(Breakdown(), 2, holder)
        with pytest.raises(ValueError, match="per-run hits"):
            store.merge_file(record=record)

    @pytest.mark.parametrize("holder", ["line", "branch"])
    def test_a_record_holding_only_what_the_store_keeps_is_merged(self, holder):
        """A contexts-on, products-off record into a both-on store loses nothing."""
        store, _ = self._record(Breakdown(), 3, holder)
        _, record = self._record(Breakdown(products=False), 2, holder)
        store.merge_file(record=record)
        (merged,) = store.files()
        line = merged.lines[1]
        target = line if holder == "line" else line.branches[0]
        assert target.run_hits == {0: 5}
        assert _products(store, target) == {"fw": {"e2e": 5}}

    def test_a_record_with_no_breakdown_data_merges_anywhere(self):
        for breakdown in ALL_BREAKDOWNS:
            store, _ = self._record(breakdown, 3)
            record = FileRecord(path=Path("/a.c"))
            record.get_or_create_line(1).hits.add("e2e", 2)
            store.merge_file(record=record)
            (merged,) = store.files()
            assert merged.lines[1].hits.counts == {"e2e": 5}

    @pytest.mark.parametrize("holder", ["line", "branch"])
    @pytest.mark.parametrize(
        ("mine", "theirs"),
        [
            (b, other)
            for b in ALL_BREAKDOWNS
            for other in ALL_BREAKDOWNS
            if not (
                (other.contexts and not b.contexts) or (other.line_products and not b.line_products)
            )
        ],
        ids=breakdown_id,
    )
    def test_an_accepted_merge_adds_and_round_trips(self, mine, theirs, holder, tmp_path):
        store, _ = self._record(mine, 3, holder)
        _, record = self._record(theirs, 2, holder)
        store.merge_file(record=record)
        (merged,) = store.files()
        line = merged.lines[1]
        target = line if holder == "line" else line.branches[0]
        assert line.hits.counts == {"e2e": 5}
        if mine == theirs:
            assert target.run_hits == ({0: 5} if mine.contexts else {})
            assert _products(store, target) == ({"fw": {"e2e": 5}} if mine.products else {})

        store.save(path=tmp_path / "store.json")
        loaded = CoverageStore.load(path=tmp_path / "store.json")
        assert loaded.breakdown == mine
        (loaded_record,) = loaded.files()
        loaded_line = loaded_record.lines[1]
        loaded_target = loaded_line if holder == "line" else loaded_line.branches[0]
        assert loaded_target.run_hits == target.run_hits
        assert _products(loaded, loaded_target) == _products(store, target)
        assert loaded_line.to_dict(breakdown=mine) == line.to_dict(breakdown=mine)


class TestBreakdownDict:
    @pytest.mark.parametrize("breakdown", ALL_BREAKDOWNS, ids=breakdown_id)
    def test_round_trips(self, breakdown):
        assert breakdown.to_dict() == {
            "contexts": breakdown.contexts,
            "products": breakdown.products,
        }
        assert Breakdown.from_dict(breakdown.to_dict()) == breakdown

    @pytest.mark.parametrize("key", ["contexts", "products"])
    @pytest.mark.parametrize("value", ["false", 0, 1, None])
    def test_refuses_a_value_that_is_not_a_bool(self, key, value):
        """A hand-edited ``"false"`` is never read as true."""
        with pytest.raises(
            ValueError,
            match=rf"coverage store breakdown {key} {value!r} is not a bool"
            r" — regenerate with otto cov get/report",
        ):
            Breakdown.from_dict({"contexts": True, "products": True, key: value})

    @pytest.mark.parametrize("value", [True, "both", [1]])
    def test_load_refuses_a_breakdown_that_is_not_an_object(self, value, tmp_path):
        sample = json.loads(SAMPLE_STORE.read_text())
        sample["breakdown"] = value
        path = tmp_path / "store.json"
        path.write_text(json.dumps(sample))
        with pytest.raises(
            ValueError,
            match=rf"coverage store breakdown {re.escape(repr(value))} is not an object"
            r" — regenerate with otto cov get/report",
        ):
            CoverageStore.load(path=path)

    @staticmethod
    def _store_file_with_run(tmp_path, where: str, run) -> Path:
        """A saved one-line, one-branch store whose *where* ("line" or "branch") carries ``run``."""
        store = _store()
        line = store.get_or_create_file(path=Path("/a.c")).get_or_create_line(1)
        line.hits.add("e2e", 1)
        line.get_or_create_branches([(0, 0)])
        path = tmp_path / "store.json"
        store.save(path=path)
        raw = json.loads(path.read_text())
        raw_line = raw["files"][0]["lines"]["1"]
        (raw_line if where == "line" else raw_line["branches"][0])["run"] = run
        path.write_text(json.dumps(raw))
        return path

    @pytest.mark.parametrize("where", ["line", "branch"])
    def test_load_reads_a_null_run_map_as_empty(self, tmp_path, where):
        """A line or branch written with ``"run": null`` loads with no credited runs."""
        path = self._store_file_with_run(tmp_path, where, None)
        (record,) = CoverageStore.load(path=path).files()
        assert record.lines[1].run_hits == {}
        assert record.lines[1].branches[0].run_hits == {}

    @pytest.mark.parametrize(
        ("run", "problem"),
        [
            *((run, f"run map {run!r} is not an object") for run in ([], 0, "", False)),
            *(
                ({"0": count}, f"run 0 count {count!r} is not an integer")
                for count in ("3", None, 1.5, True)
            ),
        ],
    )
    @pytest.mark.parametrize(
        ("where", "named"),
        [
            ("line", "coverage store /a.c line 1"),
            ("branch", "coverage store /a.c line 1 branch (0, 0)"),
        ],
    )
    def test_load_refuses_a_malformed_run_map(self, tmp_path, where, named, run, problem):
        """Only a missing or null run map is empty: any other non-object is refused, as is a
        count that is not an integer."""
        path = self._store_file_with_run(tmp_path, where, run)
        message = f"{named}: {problem} — regenerate with otto cov get/report"
        with pytest.raises(ValueError, match=rf"^{re.escape(message)}$"):
            CoverageStore.load(path=path)

    def test_load_refuses_a_non_bool_switch(self, tmp_path):
        sample = json.loads(SAMPLE_STORE.read_text())
        sample["breakdown"] = {"contexts": "false", "products": True}
        path = tmp_path / "store.json"
        path.write_text(json.dumps(sample))
        with pytest.raises(ValueError, match="breakdown contexts 'false' is not a bool"):
            CoverageStore.load(path=path)


class TestSerialization:
    @pytest.mark.parametrize("breakdown", ALL_BREAKDOWNS, ids=breakdown_id)
    def test_a_record_carries_its_product_map_only_without_run_contexts(
        self, new_record, breakdown
    ):
        """With run contexts on, a record's products are its run map's: no per-record copy."""
        record = new_record(run_hits={0: 3}, product_hits={"fw": LineHits(counts={"e2e": 3})})
        d = record.to_dict(breakdown=breakdown)
        if breakdown.products and not breakdown.contexts:
            assert d["product"] == {"fw": {"e2e": 3}}
        else:
            assert "product" not in d
        assert "product" not in new_record().to_dict(breakdown=breakdown)

    @pytest.mark.parametrize("breakdown", ALL_BREAKDOWNS, ids=breakdown_id)
    def test_a_record_writes_its_run_map_only_with_run_contexts(self, new_record, breakdown):
        """A run map that leaked into a contexts-off store is never written."""
        d = new_record(run_hits={0: 3}).to_dict(breakdown=breakdown)
        assert ("run" in d) == breakdown.contexts

    @pytest.mark.parametrize("breakdown", ALL_BREAKDOWNS, ids=breakdown_id)
    def test_save_and_load_keep_the_breakdown_and_each_record(self, breakdown, tmp_path):
        store = _store(breakdown)
        line = store.get_or_create_file(path=Path("/a.c")).get_or_create_line(1)
        line.hits.add("e2e", 3)
        store.credit_run(line, 0, 3)
        branch = line.get_or_create_branches([(0, 0)])[0]
        store.credit_run(branch, 0, 2)
        store.save(path=tmp_path / "store.json")
        raw_line = json.loads((tmp_path / "store.json").read_text())["files"][0]["lines"]["1"]
        expected = (breakdown.contexts, breakdown.products and not breakdown.contexts)
        for raw in (raw_line, raw_line["branches"][0]):
            assert ("run" in raw, "product" in raw) == expected

        loaded = CoverageStore.load(path=tmp_path / "store.json")
        assert loaded.breakdown == breakdown
        (record,) = loaded.files()
        loaded_line = record.lines[1]
        (loaded_branch,) = loaded_line.branches
        for got, want in ((loaded_line, line), (loaded_branch, branch)):
            assert got.run_hits == want.run_hits
            assert got.product_hits == want.product_hits
            assert _products(loaded, got) == _products(store, want)
        assert loaded_line.to_dict(breakdown=breakdown) == line.to_dict(breakdown=breakdown)

    def test_a_run_row_whose_id_is_not_its_position_is_refused(self, tmp_path):
        """Swapped rows would credit each line to the other run: refused before any replay."""
        sample = json.loads(SAMPLE_STORE.read_text())
        sample["runs"].reverse()
        path = tmp_path / "store.json"
        path.write_text(json.dumps(sample))
        with pytest.raises(
            ValueError,
            match=r"coverage store run row 0 declares id 1; a run's id is its position "
            r"in the run table — regenerate with otto cov get/report",
        ):
            CoverageStore.load(path=path)

    def test_a_line_run_map_naming_an_unknown_run_is_refused(self, tmp_path):
        """With run contexts on, each run map is replayed and checked against the run table."""
        sample = json.loads(SAMPLE_STORE.read_text())
        assert sample["breakdown"] == {"contexts": True, "products": True}
        sample["files"][0]["lines"]["1"]["run"] = {"7": 3}
        path = tmp_path / "store.json"
        path.write_text(json.dumps(sample))
        with pytest.raises(
            ValueError,
            match=r"coverage store /work/src/app\.c line 1: run id 7 is not in the run table "
            r"\(2 runs\) — regenerate with otto cov get/report",
        ):
            CoverageStore.load(path=path)

    def test_a_branch_run_map_naming_an_unknown_run_is_refused(self, tmp_path):
        """The refusal names the file, the line and the branch."""
        sample = json.loads(SAMPLE_STORE.read_text())
        sample["files"][0]["lines"]["2"]["branches"][1]["run"] = {"7": 1}
        path = tmp_path / "store.json"
        path.write_text(json.dumps(sample))
        with pytest.raises(
            ValueError,
            match=r"coverage store /work/src/app\.c line 2 branch \(0, 1\): run id 7 is not in "
            r"the run table \(2 runs\) — regenerate with otto cov get/report",
        ):
            CoverageStore.load(path=path)

    def test_a_store_without_run_contexts_reads_each_records_own_product_map(self, tmp_path):
        """With contexts off and products on, a ``product`` map is read as written."""
        sample = json.loads(SAMPLE_STORE.read_text())
        sample["breakdown"] = {"contexts": False, "products": True}
        lines = sample["files"][0]["lines"]
        for line in lines.values():
            line.pop("run", None)
            for branch in line["branches"]:
                branch.pop("run", None)
        lines["1"]["product"] = {"app": {"system": 3}, "bl": {"manual": 2}}
        lines["2"]["branches"][0]["product"] = {"app": {"system": 1}}
        path = tmp_path / "store.json"
        path.write_text(json.dumps(sample))
        loaded = CoverageStore.load(path=path)
        assert loaded.breakdown == Breakdown(contexts=False, products=True)
        (record,) = loaded.files()
        assert _counts(record.lines[1]) == {"app": {"system": 3}, "bl": {"manual": 2}}
        assert record.lines[1].run_hits == {}
        assert record.lines[2].product_hits == {}
        assert record.lines[2].run_hits == {}
        first, second = record.lines[2].branches
        assert _counts(first) == {"app": {"system": 1}}
        assert (second.product_hits, first.run_hits) == ({}, {})


# -- the two loaders --------------------------------------------------------


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    root = tmp_path / "sut"
    root.mkdir()
    (root / "f.c").write_text("int a;\nint b;\nint c;\n")
    for args in (["init", "-q"], ["add", "f.c"], ["commit", "-qm", "init"]):
        subprocess.run(
            ["git", *args], cwd=root, check=True, capture_output=True, env=git_env(tmp_path)
        )
    return root


def _capture(git_repo: Path) -> Capture:
    return Capture(
        tier="e2e",
        product="fw",
        base_commit=head_commit(git_repo),
        captured_at="2026-07-01T00:00:00Z",
        board="h1",
        files={
            "f.c": CaptureFileCov(
                blob=blob_sha(git_repo, Path("f.c")),
                lines={1: 2, 2: 0, 3: 1},
                branches={1: [(0, 0, 2), (0, 1, None), (0, 2, 0)]},
            )
        },
    )


def _capture_store(git_repo: Path, breakdown: Breakdown) -> CoverageStore:
    store = CoverageStore()
    store.breakdown = breakdown
    cap = _capture(git_repo)
    load_capture_into_store(
        store, cap, git_repo, run_id=register_capture_run(store, cap, source="run")
    )
    return store


def _tracefile_store(tmp_path: Path, breakdown: Breakdown) -> CoverageStore:
    info = tmp_path / "unit.info"
    info.write_text(
        f"SF:{tmp_path / 'f.c'}\nDA:1,2\nDA:2,0\nDA:3,1\n"
        "BRDA:1,0,0,2\nBRDA:1,0,1,-\nBRDA:1,0,2,0\nend_of_record\n"
    )
    store = CoverageStore()
    store.breakdown = breakdown
    run_id = store.add_run(tier="e2e", source="unit", product="fw")
    TracefileLoader(store).load(info, "e2e", run_id=run_id)
    return store


def _lines(store: CoverageStore) -> dict[int, LineRecord]:
    (record,) = store.files()
    return record.lines


@pytest.mark.parametrize("build", ["capture", "tracefile"])
def test_contexts_off_folds_products_and_keeps_hits(build, git_repo, tmp_path):
    def load(breakdown: Breakdown) -> dict[int, LineRecord]:
        if build == "capture":
            return _lines(_capture_store(git_repo, breakdown))
        return _lines(_tracefile_store(tmp_path, breakdown))

    both, products_only = load(Breakdown()), load(Breakdown(contexts=False, products=True))
    assert {n: lr.run_hits for n, lr in products_only.items()} == {1: {}, 2: {}, 3: {}}
    assert {n: _counts(lr) for n, lr in products_only.items()} == {
        1: {"fw": {"e2e": 2}},
        2: {},
        3: {"fw": {"e2e": 1}},
    }
    assert {n: lr.hits.counts for n, lr in products_only.items()} == {
        n: lr.hits.counts for n, lr in both.items()
    }
    assert line_without_breakdowns(products_only[1].to_dict(breakdown=Breakdown())) == (
        line_without_breakdowns(both[1].to_dict(breakdown=Breakdown()))
    )
    assert both[1].run_hits == {0: 2}  # positive control: on, the run map is kept
    # A branch is credited as its line is: only the branch that was taken, to its run and product.
    taken, unreached, not_taken = both[1].branches
    assert (taken.run_hits, unreached.run_hits, not_taken.run_hits) == ({0: 2}, {}, {})
    credited = products_only[1].branches
    assert [_counts(b) for b in credited] == [{"fw": {"e2e": 2}}, {}, {}]
    assert [b.run_hits for b in credited] == [{}, {}, {}]


@pytest.mark.parametrize("breakdown", ALL_BREAKDOWNS, ids=breakdown_id)
def test_both_loaders_build_one_record_from_the_same_hits(breakdown, git_repo, tmp_path):
    """The capture reader and the ``.info`` reader fold a line and its branches identically.

    The branches hold a taken count, a never-reached ``None`` and a reached
    ``0``.
    """
    from_capture = _lines(_capture_store(git_repo, breakdown))
    from_tracefile = _lines(_tracefile_store(tmp_path, breakdown))
    assert from_capture.keys() == from_tracefile.keys()
    for n, line in from_capture.items():
        assert line.to_dict(breakdown=breakdown) == from_tracefile[n].to_dict(breakdown=breakdown)
    unreached, not_taken = from_capture[1].branches[1:]
    assert (unreached.reachable, unreached.hits.counts) == ({"e2e": False}, {})
    assert (not_taken.reachable, not_taken.hits.counts) == ({"e2e": True}, {})


def test_a_revoked_manual_capture_keeps_its_stale_run_with_both_off(git_repo):
    """``stale_run`` is kept whatever the switches say: it names the capture to re-verify."""
    cap = _capture(git_repo).model_copy(update={"tier": "manual"})
    (git_repo / "f.c").write_text("int a;\nint b;\nint CHANGED;\n")
    subprocess.run(
        ["git", "commit", "-aqm", "edit"],
        cwd=git_repo,
        check=True,
        capture_output=True,
        env=git_env(git_repo.parent),
    )
    store = CoverageStore()
    store.breakdown = Breakdown(contexts=False, products=False)
    run_id = register_capture_run(store, cap, source="manual")
    apply_manual_capture(store, cap, git_repo, max_age_days=None, run_id=run_id)
    lines = _lines(store)
    assert lines[3].state == "stale"
    assert lines[3].stale_runs == [run_id]
    assert (lines[1].run_hits, lines[1].product_hits) == ({}, {})
    assert lines[1].hits.for_tier("manual") == 2
