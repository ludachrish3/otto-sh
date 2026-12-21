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
from pathlib import Path

import pytest

from otto.coverage.capture.gitio import blob_sha, head_commit
from otto.coverage.capture.model import Capture, CaptureFileCov
from otto.coverage.merge.tracefile import TracefileLoader
from otto.coverage.store.model import (
    Breakdown,
    CoverageStore,
    FileRecord,
    LineHits,
    LineRecord,
)
from otto.coverage.validity import (
    apply_manual_capture,
    load_capture_into_store,
    register_capture_run,
)
from tests._fixtures.breakdown_differential import ALL_BREAKDOWNS, breakdown_id
from tests._fixtures.gitrepo import git_env
from tests._fixtures.paths import TESTS_ROOT


def _store(breakdown: Breakdown | None = None, *, product: str = "fw") -> CoverageStore:
    store = CoverageStore(tier_order=["e2e"])
    store.breakdown = breakdown or Breakdown()
    store.add_run(tier="e2e", source="run", board="h1", host="h1", product=product)
    return store


def _counts(line: LineRecord) -> dict[str, dict[str, int]]:
    return {product: hits.counts for product, hits in line.product_hits.items()}


def _products(store: CoverageStore, line: LineRecord) -> dict[str, dict[str, int]]:
    return {product: hits.counts for product, hits in store.product_hits(line).items()}


class TestCreditRun:
    def test_credit_run_both_on(self):
        """With run contexts on, the run map is the line's only copy of its products."""
        store, line = _store(), LineRecord(line_number=1)
        store.credit_run(line, 0, 3)
        assert line.run_hits == {0: 3}
        assert line.product_hits == {}
        assert _products(store, line) == {"fw": {"e2e": 3}}

    def test_credit_run_contexts_off(self):
        store, line = _store(Breakdown(contexts=False)), LineRecord(line_number=1)
        store.credit_run(line, 0, 3)
        assert line.run_hits == {}
        assert _counts(line) == {"fw": {"e2e": 3}}
        assert store.product_hits(line) is line.product_hits

    def test_credit_run_products_off(self):
        store, line = _store(Breakdown(products=False)), LineRecord(line_number=1)
        store.credit_run(line, 0, 3)
        assert line.run_hits == {0: 3}
        assert line.product_hits == {}
        assert store.product_hits(line) == {}  # the run map is not read as products

    def test_credit_run_unnamed_product(self):
        """A ``--tier`` tracefile's run names no product, so it folds into none."""
        store, line = _store(product=""), LineRecord(line_number=1)
        store.credit_run(line, 0, 3)
        assert line.run_hits == {0: 3}
        assert line.product_hits == {}

    @pytest.mark.parametrize(("run_id", "count"), [(0, 0), (None, 3)])
    def test_credit_run_ignores_zero_and_none(self, run_id, count):
        store, line = _store(), LineRecord(line_number=1)
        store.credit_run(line, run_id, count)
        assert (line.run_hits, line.product_hits) == ({}, {})

    @pytest.mark.parametrize("run_id", [-1, 1])
    def test_credit_run_refuses_a_run_id_the_table_lacks(self, run_id):
        """A negative id would silently pick the last run; an id past the end has no run."""
        store, line = _store(), LineRecord(line_number=1)
        with pytest.raises(
            ValueError, match=rf"run id {run_id} is not in the run table \(1 runs\)"
        ):
            store.credit_run(line, run_id, 3)
        assert (line.run_hits, line.product_hits) == ({}, {})

    def test_credits_add_up(self):
        store, line = _store(), LineRecord(line_number=1)
        store.credit_run(line, 0, 3)
        store.credit_run(line, 0, 2)
        assert line.run_hits == {0: 5}
        assert _products(store, line) == {"fw": {"e2e": 5}}


class TestProductHits:
    """``CoverageStore.product_hits``: the one read of a line's products."""

    def test_folds_each_run_of_a_product_under_its_tier(self):
        store = CoverageStore(tier_order=["e2e", "unit"])
        store.add_run(tier="e2e", source="run", host="h1", product="fw")
        store.add_run(tier="unit", source="unit", product="fw")
        store.add_run(tier="e2e", source="run", host="h2", product="bl")
        store.add_run(tier="e2e", source="tracefile")
        line = LineRecord(line_number=1, run_hits={0: 2, 1: 4, 2: 1, 3: 9})
        assert _products(store, line) == {"fw": {"e2e": 2, "unit": 4}, "bl": {"e2e": 1}}
        assert line.product_hits == {}  # a read, not a write

    def test_a_zero_count_and_an_unknown_run_fold_into_nothing(self):
        store = _store()
        line = LineRecord(line_number=1, run_hits={0: 0, 5: 3, -1: 2})
        assert store.product_hits(line) == {}

    def test_products_off_reads_no_products(self):
        store = _store(Breakdown(products=False))
        assert store.product_hits(LineRecord(line_number=1, run_hits={0: 3})) == {}


def test_merge_adds_product_hits():
    a = LineRecord(line_number=1, product_hits={"fw": LineHits(counts={"e2e": 2})})
    b = LineRecord(
        line_number=1,
        product_hits={"fw": LineHits(counts={"e2e": 1}), "bl": LineHits(counts={"unit": 4})},
    )
    a.merge(b)
    assert _counts(a) == {"fw": {"e2e": 3}, "bl": {"unit": 4}}
    assert b.product_hits["fw"].counts == {"e2e": 1}  # the merged-in record is left alone


def test_merge_does_not_share_product_hits_with_the_merged_in_record():
    a = LineRecord(line_number=1)
    b = LineRecord(line_number=1, product_hits={"bl": LineHits(counts={"unit": 4})})
    a.merge(b)
    a.product_hits["bl"].add("unit", 1)
    assert b.product_hits["bl"].counts == {"unit": 4}


class TestMergeFile:
    """A store merges a record only when it keeps everything the record holds.

    The record is judged by what its lines hold, never by what the caller
    says about it: per-run hits need run contexts, a per-line product map
    needs ``Breakdown.line_products``.
    """

    @staticmethod
    def _record(breakdown: Breakdown, count: int) -> tuple[CoverageStore, FileRecord]:
        store = _store(breakdown)
        record = store.get_or_create_file(path=Path("/a.c"))
        line = record.get_or_create_line(1)
        line.hits.add("e2e", count)
        store.credit_run(line, 0, count)
        return store, record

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
    def test_a_record_holding_what_the_store_drops_is_refused(self, mine, theirs):
        store, _ = self._record(mine, 3)
        _, record = self._record(theirs, 2)
        with pytest.raises(ValueError, match=r"cannot merge /a\.c") as exc:
            store.merge_file(record=record)
        assert repr(mine) in str(exc.value)
        (mine_record,) = store.files()
        assert mine_record.lines[1].hits.counts == {"e2e": 3}  # untouched

    def test_a_product_fold_into_a_default_store_is_refused(self):
        """The probe: contexts-off products-on credit would be lost by a both-on store."""
        store = _store()
        _, record = self._record(Breakdown(contexts=False, products=True), 2)
        with pytest.raises(ValueError, match="per-line product map"):
            store.merge_file(record=record)

    def test_run_hits_into_a_contexts_off_store_are_refused(self):
        store = _store(Breakdown(contexts=False, products=True))
        _, record = self._record(Breakdown(), 2)
        with pytest.raises(ValueError, match="per-run hits"):
            store.merge_file(record=record)

    def test_a_record_holding_only_what_the_store_keeps_is_merged(self):
        """A contexts-on, products-off record into a both-on store loses nothing."""
        store, _ = self._record(Breakdown(), 3)
        _, record = self._record(Breakdown(products=False), 2)
        store.merge_file(record=record)
        (merged,) = store.files()
        assert merged.lines[1].run_hits == {0: 5}
        assert _products(store, merged.lines[1]) == {"fw": {"e2e": 5}}

    def test_a_record_with_no_breakdown_data_merges_anywhere(self):
        for breakdown in ALL_BREAKDOWNS:
            store, _ = self._record(breakdown, 3)
            record = FileRecord(path=Path("/a.c"))
            record.get_or_create_line(1).hits.add("e2e", 2)
            store.merge_file(record=record)
            (merged,) = store.files()
            assert merged.lines[1].hits.counts == {"e2e": 5}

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
    def test_an_accepted_merge_adds_and_round_trips(self, mine, theirs, tmp_path):
        store, _ = self._record(mine, 3)
        _, record = self._record(theirs, 2)
        store.merge_file(record=record)
        (merged,) = store.files()
        line = merged.lines[1]
        assert line.hits.counts == {"e2e": 5}
        if mine == theirs:
            assert line.run_hits == ({0: 5} if mine.contexts else {})
            assert _products(store, line) == ({"fw": {"e2e": 5}} if mine.products else {})

        store.save(path=tmp_path / "store.json")
        loaded = CoverageStore.load(path=tmp_path / "store.json")
        assert loaded.breakdown == mine
        (loaded_record,) = loaded.files()
        loaded_line = loaded_record.lines[1]
        assert loaded_line.run_hits == line.run_hits
        assert _products(loaded, loaded_line) == _products(store, line)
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
        sample = json.loads((TESTS_ROOT / "_fixtures/formats/coverage-store/10.json").read_text())
        sample["breakdown"] = value
        path = tmp_path / "store.json"
        path.write_text(json.dumps(sample))
        with pytest.raises(
            ValueError,
            match=rf"coverage store breakdown {re.escape(repr(value))} is not an object"
            r" — regenerate with otto cov get/report",
        ):
            CoverageStore.load(path=path)

    def test_load_refuses_a_non_bool_switch(self, tmp_path):
        sample = json.loads((TESTS_ROOT / "_fixtures/formats/coverage-store/10.json").read_text())
        sample["breakdown"] = {"contexts": "false", "products": True}
        path = tmp_path / "store.json"
        path.write_text(json.dumps(sample))
        with pytest.raises(ValueError, match="breakdown contexts 'false' is not a bool"):
            CoverageStore.load(path=path)


class TestSerialization:
    @pytest.mark.parametrize("breakdown", ALL_BREAKDOWNS, ids=breakdown_id)
    def test_a_line_carries_its_product_map_only_without_run_contexts(self, breakdown):
        """With run contexts on, a line's products are its run map's: no per-line copy."""
        line = LineRecord(
            line_number=1, run_hits={0: 3}, product_hits={"fw": LineHits(counts={"e2e": 3})}
        )
        d = line.to_dict(breakdown=breakdown)
        if breakdown.products and not breakdown.contexts:
            assert d["product"] == {"fw": {"e2e": 3}}
        else:
            assert "product" not in d
        assert "product" not in LineRecord(line_number=2).to_dict(breakdown=breakdown)

    @pytest.mark.parametrize("breakdown", ALL_BREAKDOWNS, ids=breakdown_id)
    def test_a_line_writes_its_run_map_only_with_run_contexts(self, breakdown):
        """A run map that leaked into a contexts-off store is never written."""
        d = LineRecord(line_number=1, run_hits={0: 3}).to_dict(breakdown=breakdown)
        assert ("run" in d) == breakdown.contexts

    @pytest.mark.parametrize("breakdown", ALL_BREAKDOWNS, ids=breakdown_id)
    def test_save_and_load_keep_the_breakdown_and_each_line(self, breakdown, tmp_path):
        store = _store(breakdown)
        line = store.get_or_create_file(path=Path("/a.c")).get_or_create_line(1)
        line.hits.add("e2e", 3)
        store.credit_run(line, 0, 3)
        store.save(path=tmp_path / "store.json")
        raw_line = json.loads((tmp_path / "store.json").read_text())["files"][0]["lines"]["1"]
        assert ("run" in raw_line, "product" in raw_line) == (
            breakdown.contexts,
            breakdown.products and not breakdown.contexts,
        )

        loaded = CoverageStore.load(path=tmp_path / "store.json")
        assert loaded.breakdown == breakdown
        (record,) = loaded.files()
        assert record.lines[1].run_hits == line.run_hits
        assert record.lines[1].product_hits == line.product_hits
        assert _products(loaded, record.lines[1]) == _products(store, line)
        assert record.lines[1].to_dict(breakdown=breakdown) == line.to_dict(breakdown=breakdown)

    def test_an_older_store_reads_its_products_from_its_run_map(self, tmp_path):
        """A v9 store kept every run's hits; its products are folded from them."""
        sample = json.loads((TESTS_ROOT / "_fixtures/formats/coverage-store/9.json").read_text())
        tracefile_run = {"id": 2, "tier": "system", "label": "system", "source": "tracefile"}
        sample["runs"].append(tracefile_run)
        sample["files"][0]["lines"]["1"]["run"] = {"0": 3, "2": 5}
        path = tmp_path / "store.json"
        path.write_text(json.dumps(sample))
        loaded = CoverageStore.load(path=path)
        assert loaded.breakdown == Breakdown()
        (record,) = loaded.files()
        assert record.lines[1].run_hits == {0: 3, 2: 5}
        # Run 2 names no product.
        assert _products(loaded, record.lines[1]) == {"app": {"system": 3}}
        assert _products(loaded, record.lines[2]) == {"app": {"manual": 1}}
        assert _products(loaded, record.lines[3]) == {}
        assert all(not line.product_hits for line in record.lines.values())

    @pytest.mark.parametrize("version", [9, 10])
    def test_a_run_row_whose_id_is_not_its_position_is_refused(self, version, tmp_path):
        """Swapped rows would credit each line to the other run: refused before any replay."""
        sample = json.loads(
            (TESTS_ROOT / f"_fixtures/formats/coverage-store/{version}.json").read_text()
        )
        sample["runs"].reverse()
        path = tmp_path / "store.json"
        path.write_text(json.dumps(sample))
        with pytest.raises(
            ValueError,
            match=r"coverage store run row 0 declares id 1; a run's id is its position "
            r"in the run table — regenerate with otto cov get/report",
        ):
            CoverageStore.load(path=path)

    @pytest.mark.parametrize("version", [9, 10])
    def test_a_replayed_run_map_naming_an_unknown_run_is_refused(self, version, tmp_path):
        """A v9 store and a v10 store with run contexts on both replay each run map."""
        sample = json.loads(
            (TESTS_ROOT / f"_fixtures/formats/coverage-store/{version}.json").read_text()
        )
        if version == 10:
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

    def test_a_store_without_run_contexts_reads_each_lines_own_product_map(self, tmp_path):
        """With contexts off and products on, a line's ``product`` map is read as written."""
        sample = json.loads((TESTS_ROOT / "_fixtures/formats/coverage-store/10.json").read_text())
        sample["breakdown"] = {"contexts": False, "products": True}
        lines = sample["files"][0]["lines"]
        for line in lines.values():
            line.pop("run", None)
        lines["1"]["product"] = {"app": {"system": 3}, "bl": {"manual": 2}}
        path = tmp_path / "store.json"
        path.write_text(json.dumps(sample))
        loaded = CoverageStore.load(path=path)
        assert loaded.breakdown == Breakdown(contexts=False, products=True)
        (record,) = loaded.files()
        assert _counts(record.lines[1]) == {"app": {"system": 3}, "bl": {"manual": 2}}
        assert record.lines[1].run_hits == {}
        assert record.lines[2].product_hits == {}
        assert record.lines[2].run_hits == {}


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
                branches={1: [(0, 0, 2), (0, 1, None)]},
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
    info.write_text(f"SF:{tmp_path / 'f.c'}\nDA:1,2\nDA:2,0\nDA:3,1\nBRDA:1,0,0,2\nend_of_record\n")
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
    assert [b.to_dict() for b in products_only[1].branches] == [
        b.to_dict() for b in both[1].branches
    ]
    assert both[1].run_hits == {0: 2}  # positive control: on, the run map is kept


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
