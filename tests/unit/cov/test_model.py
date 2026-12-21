"""Tests for the coverage data model."""

import json
from pathlib import Path

import pytest

from otto.coverage.store.model import (
    STORE_FORMAT_VERSION,
    BranchHits,
    CoverageStore,
    FileRecord,
    FunctionRecord,
    LineHits,
    LineRecord,
    OverrideRecord,
    Thresholds,
    TicketRecord,
)


def test_load_rejects_old_format(tmp_path):
    p = tmp_path / "store.json"
    p.write_text('{"format": 7, "contexts": []}')
    with pytest.raises(ValueError, match="regenerate"):
        CoverageStore.load(path=p)


class TestLineHits:
    def test_defaults(self):
        h = LineHits()
        assert h.counts == {}
        assert h.total() == 0
        assert not h.is_hit()
        assert h.for_tier("system") == 0

    def test_add_and_total(self):
        h = LineHits()
        h.add("system", 3)
        h.add("unit", 5)
        h.add("manual", 1)
        assert h.total() == 9
        assert h.is_hit()
        assert h.is_hit("unit")
        assert not h.is_hit("nonexistent")

    def test_merge(self):
        a = LineHits(counts={"system": 1, "unit": 2})
        b = LineHits(counts={"system": 3, "manual": 4})
        a.merge(b)
        assert a.for_tier("system") == 4
        assert a.for_tier("unit") == 2
        assert a.for_tier("manual") == 4

    def test_to_dict(self):
        h = LineHits()
        h.add("system", 1)
        h.add("unit", 2)
        h.add("manual", 3)
        assert h.to_dict() == {"system": 1, "unit": 2, "manual": 3}


class TestBranchHits:
    def test_defaults(self):
        bh = BranchHits(block=0, branch=1)
        assert bh.branch_id == (0, 1)
        assert bh.is_reachable("system") is None
        assert bh.is_reachable() is None
        assert not bh.is_hit_for()

    def test_set_reachable(self):
        bh = BranchHits(block=0, branch=0)
        bh.set_reachable("system", True)
        assert bh.is_reachable("system") is True
        assert bh.is_reachable() is True

    def test_reachable_stays_true(self):
        bh = BranchHits(block=0, branch=0)
        bh.set_reachable("unit", True)
        bh.set_reachable("unit", False)
        assert bh.is_reachable("unit") is True

    def test_is_hit_for(self):
        bh = BranchHits(block=0, branch=0)
        bh.hits.add("system", 5)
        assert bh.is_hit_for("system")
        assert not bh.is_hit_for("unit")
        assert bh.is_hit_for()  # any tier

    def test_merge(self):
        a = BranchHits(block=0, branch=0)
        a.hits.add("system", 1)
        a.set_reachable("system", True)
        b = BranchHits(block=0, branch=0)
        b.hits.add("unit", 2)
        b.set_reachable("unit", True)
        a.merge(b)
        assert a.hits.for_tier("system") == 1
        assert a.hits.for_tier("unit") == 2
        assert a.is_reachable("system") is True
        assert a.is_reachable("unit") is True

    def test_to_dict(self):
        bh = BranchHits(block=1, branch=2)
        bh.hits.add("system", 3)
        d = bh.to_dict()
        assert d["block"] == 1
        assert d["branch"] == 2
        assert d["hits"]["system"] == 3


class TestLineRecord:
    def test_merge(self):
        a = LineRecord(line_number=10, hits=LineHits(counts={"system": 1}))
        b = LineRecord(line_number=10, hits=LineHits(counts={"unit": 2}))
        a.merge(b)
        assert a.hits.for_tier("system") == 1
        assert a.hits.for_tier("unit") == 2

    def test_merge_branches(self):
        a = LineRecord(line_number=5)
        a.branches.append(BranchHits(block=0, branch=0, hits=LineHits(counts={"system": 1})))
        b = LineRecord(line_number=5)
        b.branches.append(BranchHits(block=0, branch=0, hits=LineHits(counts={"unit": 2})))
        b.branches.append(BranchHits(block=0, branch=1, hits=LineHits(counts={"system": 3})))
        a.merge(b)
        assert len(a.branches) == 2
        assert a.branches[0].hits.for_tier("system") == 1
        assert a.branches[0].hits.for_tier("unit") == 2


class TestFileRecord:
    def test_get_or_create_line(self):
        fr = FileRecord(path=Path("/a.c"))
        lr = fr.get_or_create_line(10)
        assert lr.line_number == 10
        assert fr.get_or_create_line(10) is lr

    def test_line_coverage_pct(self):
        fr = FileRecord(path=Path("/a.c"))
        fr.get_or_create_line(1).hits.add("system", 1)
        fr.get_or_create_line(2)  # not hit
        assert fr.line_coverage_pct() == 50.0
        assert fr.line_coverage_pct("system") == 50.0
        assert fr.line_coverage_pct("unit") == 0.0

    def test_line_coverage_pct_empty(self):
        assert FileRecord(path=Path("/a.c")).line_coverage_pct() == 0.0

    def test_branch_coverage_pct(self):
        fr = FileRecord(path=Path("/a.c"))
        lr = fr.get_or_create_line(1)
        bh1 = BranchHits(block=0, branch=0, hits=LineHits(counts={"system": 1}))
        bh1.set_reachable("system", True)
        bh2 = BranchHits(block=0, branch=1)
        bh2.set_reachable("system", True)
        lr.branches = [bh1, bh2]
        assert fr.branch_coverage_pct("system") == 50.0

    def test_sorted_lines(self):
        fr = FileRecord(path=Path("/a.c"))
        fr.get_or_create_line(10)
        fr.get_or_create_line(1)
        fr.get_or_create_line(5)
        nums = [lr.line_number for lr in fr.sorted_lines()]
        assert nums == [1, 5, 10]


class TestCoverageStore:
    def test_get_or_create_file(self):
        store = CoverageStore()
        fr = store.get_or_create_file(path=Path("/a.c"))
        assert store.file_count() == 1
        assert store.get_or_create_file(path=Path("/a.c")) is fr

    def test_register_tier(self):
        store = CoverageStore()
        store.register_tier("unit")
        store.register_tier("system")
        store.register_tier("unit")  # duplicate, should be a no-op
        assert store.tier_order == ["unit", "system"]

    def test_init_with_tier_order(self):
        store = CoverageStore(tier_order=["unit", "system", "manual"])
        assert store.tier_order == ["unit", "system", "manual"]

    def test_overall_pct(self):
        store = CoverageStore()
        fr = store.get_or_create_file(path=Path("/a.c"))
        fr.get_or_create_line(1).hits.add("system", 1)
        fr.get_or_create_line(2)
        assert store.overall_pct() == 50.0
        assert store.overall_pct(tier="system") == 50.0

    def test_save_load_roundtrip(self, tmp_path):
        store = CoverageStore(tier_order=["system", "unit"])
        store.add_run(tier="system", source="run", board="h1", host="h1", product="app")
        fr = store.get_or_create_file(path=Path("/a.c"))
        lr = fr.get_or_create_line(1)
        lr.hits.add("system", 5)
        lr.state = "stale"
        bh = BranchHits(block=0, branch=0, hits=LineHits(counts={"system": 2}))
        bh.set_reachable("system", True)
        lr.branches.append(bh)

        save_path = tmp_path / "store.json"
        store.save(path=save_path)

        loaded = CoverageStore.load(path=save_path)
        assert loaded.file_count() == 1
        assert loaded.tier_order == ["system", "unit"]
        loaded_files = list(loaded.files())
        loaded_lr = loaded_files[0].lines[1]
        assert loaded_lr.hits.for_tier("system") == 5
        assert loaded_lr.state == "stale"
        assert len(loaded_lr.branches) == 1
        assert loaded_lr.branches[0].is_reachable("system") is True
        assert loaded.runs[0].product == "app"

    def test_merge_file(self):
        store = CoverageStore()
        fr1 = FileRecord(path=Path("/a.c"))
        fr1.get_or_create_line(1).hits.add("system", 3)
        store.merge_file(record=fr1)

        fr2 = FileRecord(path=Path("/a.c"))
        fr2.get_or_create_line(1).hits.add("unit", 2)
        store.merge_file(record=fr2)

        assert store.file_count() == 1
        merged = next(iter(store.files()))
        assert merged.lines[1].hits.for_tier("system") == 3
        assert merged.lines[1].hits.for_tier("unit") == 2

    def test_load_defaults_state_runs_tier_colors_when_absent(self, tmp_path):
        # A well-formed current-version file may still omit the optional "runs"/"tier_colors"
        # keys (e.g. a minimal hand-written fixture); load() must default them.
        minimal = {
            "format": 9,
            "tier_order": ["system"],
            "files": [
                {
                    "path": "/a.c",
                    "lines": {"1": {"hits": {"system": 1}, "branches": []}},
                }
            ],
        }
        save_path = tmp_path / "minimal.json"
        save_path.write_text(json.dumps(minimal))

        loaded = CoverageStore.load(path=save_path)
        assert loaded.runs == []
        assert loaded.tier_colors == {}
        loaded_lr = next(iter(loaded.files())).lines[1]
        assert loaded_lr.state is None

    def test_save_writes_the_store_compact_on_one_line(self, tmp_path):
        """Perf is CPU: the store is written without indentation.

        A report's store holds a record per source line, tens of megabytes
        for a few hundred files. Indenting it nearly triples the file and,
        before Python 3.13, was about a third of the CPU of ``otto cov report``.
        Its readers parse it as JSON, so the layout is the encoder's plain one.
        """
        store = CoverageStore(tier_order=["system"])
        store.add_run(tier="system", source="run", board="h1", host="h1", product="app")
        lr = store.get_or_create_file(path=Path("/a.c")).get_or_create_line(1)
        lr.hits.add("system", 5)
        lr.branches.append(BranchHits(block=0, branch=0, hits=LineHits(counts={"system": 2})))
        path = tmp_path / "store.json"
        store.save(path=path)

        text = path.read_text()
        assert "\n" not in text
        assert text == json.dumps(json.loads(text))
        assert CoverageStore.load(path=path).file_count() == 1

    def test_store_has_no_provenance_attribute(self, tmp_path):
        store = CoverageStore()
        assert not hasattr(store, "provenance")
        store.add_run(tier="manual", source="manual", ticket="T-1")
        path = tmp_path / "store.json"
        store.save(path=path)
        assert "provenance" not in json.loads(path.read_text())

    def test_save_omits_removed_commit_keys(self, tmp_path):
        store = CoverageStore()
        fr = store.get_or_create_file(path=Path("/a.c"))
        fr.get_or_create_line(1).hits.add("system", 1)

        save_path = tmp_path / "store.json"
        store.save(path=save_path)

        raw = json.loads(save_path.read_text())
        line_dict = raw["files"][0]["lines"]["1"]
        assert "commit" not in line_dict
        assert "author" not in line_dict
        assert "summary" not in line_dict
        assert line_dict["state"] is None

    def test_load_tolerates_absent_excluded_lines_key(self, tmp_path):
        """A store.json with no exclusion keys at all loads both sets empty."""
        store_json = tmp_path / "store.json"
        store_json.write_text(
            json.dumps(
                {
                    "format": 9,
                    "tier_order": ["system"],
                    "files": [{"path": "/x/f.c", "lines": {}}],
                }
            )
        )
        reloaded = CoverageStore.load(path=store_json)
        (frec,) = list(reloaded.files())
        assert frec.excluded_lines == set()
        assert frec.branch_excluded_lines == set()


class TestRuns:
    def test_add_run_allocates_sequential_ids(self):
        store = CoverageStore()
        a = store.add_run(tier="manual", source="manual", board="rack2-id", host="rack2-id")
        b = store.add_run(tier="system", source="run", board="gw-a", host="gw-a")
        assert (a, b) == (0, 1)

    def test_a_host_run_is_labelled_host_slash_product(self):
        store = CoverageStore()
        rid = store.add_run(
            tier="manual", source="manual", board="test2", host="test2", product="stack"
        )
        assert store.runs[rid].label == "test2/stack"

    def test_a_unit_view_is_labelled_tier_slash_product(self):
        store = CoverageStore()
        rid = store.add_run(tier="unit", source="unit", product="app")
        assert store.runs[rid].label == "unit/app"

    def test_a_tracefile_run_is_labelled_by_its_tier(self):
        store = CoverageStore()
        rid = store.add_run(tier="lab", source="tracefile")
        rec = store.runs[rid]
        assert rec.label == "lab"
        assert rec.board == ""
        assert rec.base_commit == ""
        assert rec.aging is False

    def test_a_row_whose_label_disagrees_is_refused(self, tmp_path):
        store = CoverageStore(tier_order=["manual"])
        store.add_run(tier="manual", source="manual", board="test2", host="test2", product="stack")
        path = tmp_path / "store.json"
        store.save(path=path)
        raw = json.loads(path.read_text())
        raw["runs"][0]["label"] = "test2:stack"
        path.write_text(json.dumps(raw))
        with pytest.raises(ValueError, match=r"run 0 label 'test2:stack'.*expected 'test2/stack'"):
            CoverageStore.load(path=path)

    def test_a_row_without_a_known_source_is_refused(self, tmp_path):
        store = CoverageStore(tier_order=["lab"])
        store.add_run(tier="lab", source="tracefile")
        path = tmp_path / "store.json"
        store.save(path=path)
        raw = json.loads(path.read_text())
        del raw["runs"][0]["source"]
        path.write_text(json.dumps(raw))
        with pytest.raises(ValueError, match=r"run 0 source None is not one of run, manual"):
            CoverageStore.load(path=path)

    def test_source_and_run_dir_round_trip(self, tmp_path):
        store = CoverageStore(tier_order=["e2e"])
        store.add_run(
            tier="e2e", source="run", board="h1", host="h1", product="app", run_dir="/x/run1"
        )
        path = tmp_path / "store.json"
        store.save(path=path)
        (rec,) = CoverageStore.load(path=path).runs
        assert (rec.source, rec.run_dir) == ("run", "/x/run1")

    def test_line_merge_adds_run_hits_and_unions_stale(self):
        a = LineRecord(line_number=1)
        a.run_hits = {0: 2}
        a.stale_runs = [1]
        b = LineRecord(line_number=1)
        b.run_hits = {0: 3, 2: 1}
        b.stale_runs = [1, 3]
        a.merge(b)
        assert a.run_hits == {0: 5, 2: 1}
        assert a.stale_runs == [1, 3]

    def test_runs_roundtrip_through_store_json(self, tmp_path):
        store = CoverageStore(tier_order=["manual"])
        rid = store.add_run(
            tier="manual",
            source="manual",
            board="slot4-id",
            host="slot4-id",
            product="fw",
            labs=["lab1"],
            captured_at="2026-07-01T00:00:00Z",
            tester={"name": "Alice"},
            ticket="T-1",
            note="n",
            base_commit="deadbeef",
            dirty_remap=True,
        )
        store.runs[rid].aging = True
        store.tier_colors = {"manual": "#ff0000"}
        fr = store.get_or_create_file(path=Path("/a.c"))
        lr = fr.get_or_create_line(5)
        lr.hits.add("manual", 4)
        lr.run_hits[rid] = 4
        fr.get_or_create_line(6).stale_runs.append(rid)

        path = tmp_path / "store.json"
        store.save(path=path)
        raw = json.loads(path.read_text())
        assert raw["format"] == 9
        assert raw["runs"][0]["base_commit"] == "deadbeef"
        line5 = raw["files"][0]["lines"]["5"]
        assert line5["run"] == {"0": 4}
        assert "stale_run" not in line5  # omitted when empty
        assert raw["files"][0]["lines"]["6"]["stale_run"] == [0]

        loaded = CoverageStore.load(path=path)
        assert loaded.tier_colors == {"manual": "#ff0000"}
        (lrec,) = list(loaded.runs)
        assert (lrec.id, lrec.label, lrec.ticket, lrec.aging) == (0, "slot4-id/fw", "T-1", True)
        assert lrec.dirty_remap is True
        assert lrec.base_commit == "deadbeef"
        (frec,) = list(loaded.files())
        assert frec.lines[5].run_hits == {0: 4}
        assert frec.lines[6].stale_runs == [0]

    def test_load_defaults_runs_when_absent(self, tmp_path):
        minimal = {
            "format": 9,
            "tier_order": ["system"],
            "files": [{"path": "/a.c", "lines": {"1": {"hits": {"system": 1}, "branches": []}}}],
        }
        path = tmp_path / "minimal.json"
        path.write_text(json.dumps(minimal))
        loaded = CoverageStore.load(path=path)
        assert loaded.runs == []
        assert next(iter(loaded.files())).lines[1].run_hits == {}

    def test_file_merge_clone_path_does_not_double_hits(self):
        # Regression: FileRecord.merge's else-branch seeded the clone with
        # copied counts AND then merged them again, doubling every hit.
        a = FileRecord(path=Path("/x.c"))
        b = FileRecord(path=Path("/x.c"))
        lb = b.get_or_create_line(1)
        lb.hits.add("system", 5)
        lb.run_hits = {0: 5}
        a.merge(b)
        assert a.lines[1].hits.for_tier("system") == 5
        assert a.lines[1].run_hits == {0: 5}


class TestStoreConfig:
    def test_save_emits_thresholds_and_stat_types(self, tmp_path) -> None:
        store = CoverageStore(tier_order=["system"])
        p = tmp_path / "store.json"
        store.save(path=p)
        raw = json.loads(p.read_text())
        assert raw["format"] == 9
        assert raw["thresholds"] == {"high": 80.0, "medium": 70.0}
        assert raw["stat_types"] == ["line", "branch", "decision"]

    def test_thresholds_roundtrip(self, tmp_path) -> None:
        store = CoverageStore(tier_order=["system"])
        store.thresholds = Thresholds(high=90.0, medium=75.0)
        p = tmp_path / "store.json"
        store.save(path=p)
        loaded = CoverageStore.load(path=p)
        assert loaded.thresholds == Thresholds(high=90.0, medium=75.0)

    def test_load_defaults_thresholds_when_absent(self, tmp_path) -> None:
        p = tmp_path / "store.json"
        p.write_text('{"format": 9, "tier_order": ["system"], "files": []}')
        loaded = CoverageStore.load(path=p)
        assert loaded.thresholds == Thresholds()

    def test_load_rejects_v3(self, tmp_path) -> None:
        p = tmp_path / "store.json"
        p.write_text('{"format": 3, "tier_order": [], "files": []}')
        with pytest.raises(ValueError, match="found v3"):
            CoverageStore.load(path=p)


def test_run_record_product_defaults_empty_and_serialises():
    store = CoverageStore(tier_order=["e2e"])
    rid = store.add_run(tier="e2e", source="run", board="h1", host="h1", product="app")
    assert store.runs[rid].product == "app"
    assert store.runs[rid].to_dict()["product"] == "app"
    assert store.add_run(tier="unit", source="unit") == 1
    assert store.runs[-1].product == ""


class TestRunHost:
    def test_add_run_host_roundtrip(self, tmp_path) -> None:
        store = CoverageStore(tier_order=["nightly"])
        rid = store.add_run(tier="nightly", source="run", board="rig-1", host="rig-1")
        p = tmp_path / "store.json"
        store.save(path=p)
        raw = json.loads(p.read_text())
        assert raw["runs"][0]["host"] == "rig-1"
        loaded = CoverageStore.load(path=p)
        assert loaded.runs[rid].host == "rig-1"

    def test_add_run_defaults_host_empty(self) -> None:
        store = CoverageStore(tier_order=["system"])
        rid = store.add_run(tier="system", source="tracefile")
        assert store.runs[rid].host == ""

    def test_per_host_lines_derivable_from_run_hits(self) -> None:
        """Plan C's per-host breakdown needs no new per-line data: grouping
        LineRecord.run_hits by RunRecord.host reconstructs per-host line
        counts, because one capture == one host == one run."""
        store = CoverageStore(tier_order=["nightly"])
        r1 = store.add_run(tier="nightly", source="run", host="rig-1")
        r2 = store.add_run(tier="nightly", source="run", host="rig-2")
        f = FileRecord(path=Path("src/a.c"))
        l1 = f.get_or_create_line(1)
        l1.hits.add("nightly", 1)
        l1.run_hits = {r1: 1}
        l2 = f.get_or_create_line(2)
        l2.hits.add("nightly", 1)
        l2.run_hits = {r1: 1, r2: 1}
        store.merge_file(record=f)
        per_host: dict[str, int] = {}
        for rec in store.files():
            for line in rec.lines.values():
                for rid in line.run_hits:
                    host = store.runs[rid].host
                    per_host[host] = per_host.get(host, 0) + 1
        assert per_host == {"rig-1": 2, "rig-2": 1}


class TestLineTicketSlot:
    def test_ticket_roundtrip(self, tmp_path) -> None:
        store = CoverageStore(tier_order=["system"])
        f = FileRecord(path=Path("a.c"))
        line = f.get_or_create_line(1)
        line.hits.add("system", 1)
        line.ticket = ["PROJ-123"]
        store.merge_file(record=f)
        p = tmp_path / "store.json"
        store.save(path=p)
        loaded = CoverageStore.load(path=p)
        assert next(iter(loaded.files())).lines[1].ticket == ["PROJ-123"]

    def test_ticket_absent_when_unset(self, tmp_path) -> None:
        store = CoverageStore(tier_order=["system"])
        f = FileRecord(path=Path("a.c"))
        f.get_or_create_line(1).hits.add("system", 1)
        store.merge_file(record=f)
        p = tmp_path / "store.json"
        store.save(path=p)
        raw = json.loads(p.read_text())
        (line_dict,) = raw["files"][0]["lines"].values()
        assert "ticket" not in line_dict

    def test_merge_unions_ticket_lists(self) -> None:
        a = LineRecord(line_number=1, ticket=["PROJ-1"])
        b = LineRecord(line_number=1, ticket=["PROJ-2"])
        a.merge(b)
        assert a.ticket == ["PROJ-1", "PROJ-2"]
        c = LineRecord(line_number=1)
        c.merge(b)
        assert c.ticket == ["PROJ-2"]


def test_format_is_nine():
    """v9 labels a run ``<host>/<product>`` and adds a per-run ``source`` and ``run_dir``."""
    assert STORE_FORMAT_VERSION == 9


def test_v8_store_fails_loud(tmp_path):
    """The v9 bump is real for on-disk data: a v8 store is refused, not read."""
    (tmp_path / "store.json").write_text('{"format": 8}')
    with pytest.raises(ValueError, match="v9 required"):
        CoverageStore.load(path=tmp_path / "store.json")


def test_line_ticket_defaults_to_empty_list():
    """``LineRecord.ticket`` defaults to ``[]``, not ``None``."""
    assert LineRecord(line_number=1).ticket == []


def test_empty_ticket_list_is_omitted_from_json(tmp_path):
    """The v4 `is not None` guard serialized a meaningless empty string."""
    store = CoverageStore(tier_order=["unit"])
    rec = store.get_or_create_file(path=tmp_path / "a.c")
    rec.get_or_create_line(1)
    path = tmp_path / "store.json"
    store.save(path=path)
    assert "ticket" not in json.loads(path.read_text())["files"][0]["lines"]["1"]


def test_ticket_list_round_trips(tmp_path):
    """Per-line ticket lists and the top-level ticket table both round-trip."""
    store = CoverageStore(tier_order=["unit"])
    rec = store.get_or_create_file(path=tmp_path / "a.c")
    rec.get_or_create_line(1).ticket = ["PROJ-1", "PROJ-2"]
    store.tickets["PROJ-1"] = TicketRecord(id="PROJ-1", url="u/1", commits=["abc"])
    path = tmp_path / "store.json"
    store.save(path=path)

    loaded = CoverageStore.load(path=path)

    assert next(loaded.files()).lines[1].ticket == ["PROJ-1", "PROJ-2"]
    assert loaded.tickets["PROJ-1"].url == "u/1"
    assert loaded.tickets["PROJ-1"].commits == ["abc"]


def test_merge_unions_tickets_without_duplicates():
    """Merging two captures of the same line unions ticket ids, order-preserving, no dupes."""
    a = LineRecord(line_number=1, ticket=["PROJ-1"])
    b = LineRecord(line_number=1, ticket=["PROJ-2", "PROJ-1"])
    a.merge(b)
    assert a.ticket == ["PROJ-1", "PROJ-2"]


def test_v4_store_is_rejected_loud(tmp_path):
    """A v4 store.json (pre-list ticket, no tickets table) fails loud, no migration."""
    path = tmp_path / "store.json"
    path.write_text(json.dumps({"format": 4, "files": [], "runs": []}))
    with pytest.raises(ValueError, match="v9"):
        CoverageStore.load(path=path)


def test_store_v6_round_trips_overrides_and_asserted(tmp_path):
    store = CoverageStore(tier_order=["bench"])
    store.overrides.append(
        OverrideRecord(id=0, tier="bench", key="ticket:#1", reason="legacy", as_of="a" * 40)
    )
    store.overrides_file_active = True
    rec = store.get_or_create_file(path=tmp_path / "a.c")
    line = rec.get_or_create_line(1)
    line.hits.add("bench", 1)
    line.asserted = {"bench": [0]}
    store.save(path=tmp_path / "store.json")
    loaded = CoverageStore.load(path=tmp_path / "store.json")
    (ov,) = loaded.overrides
    assert (ov.id, ov.tier, ov.key, ov.reason, ov.as_of) == (
        0,
        "bench",
        "ticket:#1",
        "legacy",
        "a" * 40,
    )
    (fr,) = list(loaded.files())
    assert fr.lines[1].asserted == {"bench": [0]}
    assert loaded.overrides_file_active is True


def test_overrides_file_active_defaults_false_and_round_trips(tmp_path):
    """F2 follow-up (coordinator re-review): `overrides_file_active` — the
    flag `ticket_export.build_ticket_export` reads for `overrides_active`
    — must itself survive save/load, both when true (a report ran with an
    override file, even a reattribute-only one carrying zero
    `OverrideRecord`s) and when it's the unset default (no override file
    at all)."""
    store = CoverageStore(tier_order=["bench"])
    assert store.overrides_file_active is False
    store.save(path=tmp_path / "store.json")
    raw = json.loads((tmp_path / "store.json").read_text())
    assert raw["overrides_file_active"] is False
    loaded = CoverageStore.load(path=tmp_path / "store.json")
    assert loaded.overrides_file_active is False

    # True with an empty `overrides` list — the reattribute-only shape
    # `overrides_active` (spec §7) must distinguish from `bool(overrides)`.
    store2 = CoverageStore(tier_order=["bench"])
    store2.overrides_file_active = True
    store2.save(path=tmp_path / "store2.json")
    raw2 = json.loads((tmp_path / "store2.json").read_text())
    assert raw2["overrides_file_active"] is True
    assert raw2["overrides"] == []
    loaded2 = CoverageStore.load(path=tmp_path / "store2.json")
    assert loaded2.overrides_file_active is True
    assert loaded2.overrides == []


def test_asserted_is_omitted_from_json_when_empty(tmp_path):
    store = CoverageStore(tier_order=["bench"])
    rec = store.get_or_create_file(path=tmp_path / "a.c")
    rec.get_or_create_line(1).hits.add("bench", 1)
    store.save(path=tmp_path / "store.json")
    raw = (tmp_path / "store.json").read_text()
    assert '"asserted"' not in raw
    assert json.loads(raw)["overrides"] == []


def test_line_merge_unions_asserted_ids_per_tier():
    a = LineRecord(line_number=1, asserted={"bench": [0, 2]})
    b = LineRecord(line_number=1, asserted={"bench": [2, 3], "field": [1]})
    a.merge(b)
    assert a.asserted == {"bench": [0, 2, 3], "field": [1]}


def test_v5_store_fails_loud(tmp_path):
    (tmp_path / "store.json").write_text('{"format": 5}')
    with pytest.raises(ValueError, match="v9 required"):
        CoverageStore.load(path=tmp_path / "store.json")


def test_v6_store_fails_loud(tmp_path):
    """A v6 store is refused, not read."""
    (tmp_path / "store.json").write_text('{"format": 6}')
    with pytest.raises(ValueError, match="v9 required"):
        CoverageStore.load(path=tmp_path / "store.json")


def test_branch_excluded_lines_round_trip(tmp_path):
    """v7's per-file ``branch_excluded_lines`` is written sorted and read back."""
    store = CoverageStore(tier_order=["unit"])
    rec = store.get_or_create_file(path=Path("/a.c"))
    rec.get_or_create_line(1)
    rec.branch_excluded_lines = {7, 2}
    path = tmp_path / "store.json"
    store.save(path=path)
    assert json.loads(path.read_text())["files"][0]["branch_excluded_lines"] == [2, 7]
    (reloaded,) = list(CoverageStore.load(path=path).files())
    assert reloaded.branch_excluded_lines == {2, 7}


class TestFunctions:
    def test_function_record_roundtrips_through_store_json(self, tmp_path):
        store = CoverageStore(tier_order=["system"])
        rec = store.get_or_create_file(path=Path("/x/f.c"))
        fn = rec.get_or_create_function("checked_add", start_line=4, end_line=9)
        fn.hits.add("system", 3)
        path = tmp_path / "store.json"
        store.save(path=path)

        reloaded = CoverageStore.load(path=path)
        (frec,) = list(reloaded.files())
        assert frec.functions["checked_add"].start_line == 4
        assert frec.functions["checked_add"].end_line == 9
        assert frec.functions["checked_add"].hits.for_tier("system") == 3

    def test_load_tolerates_absent_functions_key(self, tmp_path):
        """A v7 store.json written before functions existed loads with none."""
        store_json = tmp_path / "store.json"
        store_json.write_text(
            json.dumps(
                {
                    "format": 9,
                    "tier_order": ["system"],
                    "files": [{"path": "/x/f.c", "lines": {}}],
                }
            )
        )
        (frec,) = list(CoverageStore.load(path=store_json).files())
        assert frec.functions == {}

    def test_load_registers_tiers_seen_only_on_functions(self, tmp_path):
        store_json = tmp_path / "store.json"
        store_json.write_text(
            json.dumps(
                {
                    "format": 9,
                    "tier_order": [],
                    "files": [
                        {
                            "path": "/x/f.c",
                            "lines": {},
                            "functions": [
                                {
                                    "name": "f",
                                    "start_line": 1,
                                    "end_line": None,
                                    "hits": {"bench": 2},
                                }
                            ],
                        }
                    ],
                }
            )
        )
        assert "bench" in CoverageStore.load(path=store_json).tier_order

    def test_merge_adds_function_hits_and_keeps_first_seen_lines(self):
        first = FunctionRecord(name="f", start_line=4, end_line=9, hits=LineHits({"system": 1}))
        second = FunctionRecord(name="f", start_line=40, end_line=None, hits=LineHits({"unit": 5}))
        first.merge(second)
        assert first.start_line == 4
        assert first.end_line == 9
        assert first.hits.to_dict() == {"system": 1, "unit": 5}

    def test_file_merge_clones_unknown_functions_without_aliasing(self):
        a = FileRecord(path=Path("/x/f.c"))
        b = FileRecord(path=Path("/x/f.c"))
        b.get_or_create_function("g", start_line=2).hits.add("unit", 1)
        a.merge(b)
        b.functions["g"].hits.add("unit", 10)
        assert a.functions["g"].hits.for_tier("unit") == 1

        # A second merge of the SAME name goes through the known-name branch:
        # hits add up, the first-seen lines survive.
        c = FileRecord(path=Path("/x/f.c"))
        c.get_or_create_function("g", start_line=99).hits.add("unit", 4)
        a.merge(c)
        assert a.functions["g"].start_line == 2
        assert a.functions["g"].hits.for_tier("unit") == 5

    def test_to_dict_orders_functions_by_start_line_then_name(self):
        rec = FileRecord(path=Path("/x/f.c"))
        rec.get_or_create_function("zeta", start_line=10)
        rec.get_or_create_function("alpha", start_line=10)
        rec.get_or_create_function("main", start_line=1)
        names = [f["name"] for f in rec.to_dict()["functions"]]
        assert names == ["main", "alpha", "zeta"]
