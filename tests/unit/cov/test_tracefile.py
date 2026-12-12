"""Tests for the tracefile module: reading, writing, merging and loading."""

import logging

import pytest

import otto.coverage.merge
from otto.coverage.merge import tracefile
from otto.coverage.merge.tracefile import (
    SourceRecord,
    TracefileLoader,
    _parse_block_id,
    merge_records,
    parse_fn_record,
    parse_fnda_record,
    read_info,
    write_info,
)
from otto.coverage.sources import SourceResolver, write_resolved_info
from otto.coverage.store.model import CoverageStore
from otto.coverage.unit_filter import filter_info
from tests._fixtures.gcov_records import FIXTURE_IDS, expected

SAMPLE_INFO = """\
TN:test
SF:/build/src/foo.c
DA:1,5
DA:2,0
DA:3,10
BRDA:3,0,0,5
BRDA:3,0,1,-
end_of_record
SF:/build/src/bar.c
DA:1,1
end_of_record
"""


@pytest.fixture
def info_file(tmp_path):
    p = tmp_path / "test.info"
    p.write_text(SAMPLE_INFO)
    return p


@pytest.fixture
def source_tree(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "foo.c").write_text("line1\nline2\nline3\n")
    (src / "bar.c").write_text("line1\n")
    return tmp_path


class TestTracefileLoader:
    def test_load_basic(self, info_file, source_tree):
        store = CoverageStore()
        loader = TracefileLoader(store, SourceResolver(source_tree))
        n = loader.load(info_file, "system")
        assert n == 2
        assert store.file_count() == 2
        # Loader registered the tier
        assert "system" in store.tier_order

    def test_line_hits(self, info_file, source_tree):
        store = CoverageStore()
        loader = TracefileLoader(store, SourceResolver(source_tree))
        loader.load(info_file, "system")

        foo = store.get_or_create_file(path=source_tree / "src" / "foo.c")
        assert foo.lines[1].hits.for_tier("system") == 5
        assert foo.lines[2].hits.for_tier("system") == 0
        assert foo.lines[3].hits.for_tier("system") == 10

    def test_branch_data(self, info_file, source_tree):
        store = CoverageStore()
        loader = TracefileLoader(store, SourceResolver(source_tree))
        loader.load(info_file, "system")

        foo = store.get_or_create_file(path=source_tree / "src" / "foo.c")
        branches = foo.lines[3].branches
        assert len(branches) == 2

        taken = next(b for b in branches if b.branch == 0)
        assert taken.hits.for_tier("system") == 5
        assert taken.is_reachable("system") is True

        unreachable = next(b for b in branches if b.branch == 1)
        assert unreachable.hits.for_tier("system") == 0
        assert unreachable.is_reachable("system") is False

    def test_multi_tier_loading(self, source_tree, tmp_path):
        system_info = tmp_path / "system.info"
        system_info.write_text(f"TN:\nSF:{source_tree}/src/foo.c\nDA:1,3\nend_of_record\n")
        unit_info = tmp_path / "unit.info"
        unit_info.write_text(f"TN:\nSF:{source_tree}/src/foo.c\nDA:1,7\nDA:2,1\nend_of_record\n")

        store = CoverageStore()
        loader = TracefileLoader(store)  # paths already local
        loader.load(system_info, "system")
        loader.load(unit_info, "unit")

        foo = store.get_or_create_file(path=source_tree / "src" / "foo.c")
        assert foo.lines[1].hits.for_tier("system") == 3
        assert foo.lines[1].hits.for_tier("unit") == 7
        assert foo.lines[2].hits.for_tier("unit") == 1
        assert foo.lines[2].hits.for_tier("system") == 0
        # Both tiers registered in load order
        assert store.tier_order == ["system", "unit"]

    def test_arbitrary_tier_name(self, source_tree, tmp_path):
        """Loader should accept any tier name, not just the canonical ones."""
        info = tmp_path / "smoke.info"
        info.write_text(f"TN:\nSF:{source_tree}/src/foo.c\nDA:1,2\nend_of_record\n")
        store = CoverageStore()
        loader = TracefileLoader(store)
        loader.load(info, "smoke")

        foo = store.get_or_create_file(path=source_tree / "src" / "foo.c")
        assert foo.lines[1].hits.for_tier("smoke") == 2
        assert "smoke" in store.tier_order

    def test_load_credits_run_id_for_hit_lines(self, tmp_path):
        from otto.coverage.store.model import CoverageStore

        info = tmp_path / "x.info"
        info.write_text(f"TN:\nSF:{tmp_path / 'f.c'}\nDA:1,3\nDA:2,0\nend_of_record\n")
        store = CoverageStore()
        run_id = store.add_run(tier="unit", source="unit")
        loader = TracefileLoader(store)
        loader.load(info, "unit", run_id=run_id)

        (fr,) = list(store.files())
        assert fr.lines[1].run_hits == {run_id: 3}
        assert fr.lines[2].run_hits == {}  # zero-count line: no run credit
        assert fr.lines[1].hits.for_tier("unit") == 3


class TestFunctionRecords:
    def test_parse_fn_two_field_form(self):
        fn = parse_fn_record("4,checked_add")
        assert (fn.start_line, fn.end_line, fn.name) == (4, None, "checked_add")

    def test_parse_fn_three_field_form_lcov2(self):
        fn = parse_fn_record("4,9,checked_add")
        assert (fn.start_line, fn.end_line, fn.name) == (4, 9, "checked_add")

    def test_parse_fn_keeps_commas_inside_a_cpp_name(self):
        fn = parse_fn_record("12,std::pair<int, char> make(int, char)")
        assert fn.start_line == 12
        assert fn.end_line is None
        assert fn.name == "std::pair<int, char> make(int, char)"

    def test_parse_fn_numeric_name_is_not_mistaken_for_an_end_line(self):
        fn = parse_fn_record("4,123")
        assert (fn.start_line, fn.end_line, fn.name) == (4, None, "123")

    def test_parse_fnda_splits_once(self):
        hit = parse_fnda_record("7,std::pair<int, char> make(int, char)")
        assert hit.count == 7
        assert hit.name == "std::pair<int, char> make(int, char)"

    def test_load_records_functions_per_tier(self, source_tree, tmp_path):
        info = tmp_path / "fn.info"
        info.write_text(
            f"TN:\nSF:{source_tree}/src/foo.c\n"
            "FN:1,foo\nFN:3,bar\nFNDA:5,foo\nFNDA:0,bar\nDA:1,5\nDA:3,0\nend_of_record\n"
        )
        store = CoverageStore()
        TracefileLoader(store).load(info, "system")
        foo = store.get_or_create_file(path=source_tree / "src" / "foo.c")
        assert foo.functions["foo"].start_line == 1
        assert foo.functions["foo"].hits.for_tier("system") == 5
        assert foo.functions["bar"].hits.for_tier("system") == 0
        assert foo.functions["bar"].hits.is_hit() is False

    def test_two_loads_merge_function_hits_across_tiers(self, source_tree, tmp_path):
        a = tmp_path / "a.info"
        a.write_text(f"TN:\nSF:{source_tree}/src/foo.c\nFN:1,foo\nFNDA:2,foo\nend_of_record\n")
        b = tmp_path / "b.info"
        b.write_text(f"TN:\nSF:{source_tree}/src/foo.c\nFN:1,foo\nFNDA:3,foo\nend_of_record\n")
        store = CoverageStore()
        loader = TracefileLoader(store)
        loader.load(a, "system")
        loader.load(b, "unit")
        foo = store.get_or_create_file(path=source_tree / "src" / "foo.c")
        assert foo.functions["foo"].hits.to_dict() == {"system": 2, "unit": 3}

    def test_orphan_fnda_is_kept_at_line_zero_with_a_warning(self, source_tree, tmp_path, caplog):
        info = tmp_path / "orphan.info"
        info.write_text(f"TN:\nSF:{source_tree}/src/foo.c\nFNDA:4,ghost\nend_of_record\n")
        store = CoverageStore()
        with caplog.at_level("WARNING", logger="otto.coverage.merge.tracefile"):
            TracefileLoader(store).load(info, "system")
        foo = store.get_or_create_file(path=source_tree / "src" / "foo.c")
        assert foo.functions["ghost"].start_line == 0
        assert foo.functions["ghost"].hits.for_tier("system") == 4
        assert any("ghost" in r.message and "FN" in r.message for r in caplog.records)


class TestBlockIdParsing:
    """``BRDA:<line>,[e]<block>,<branch>,<taken>`` (``man geninfo``): a
    leading ``e`` on the block field is the exception tag — "'exception
    tag' is 'e' if this is a branch related to exception handling" —
    confirmed against lcov 2.0's own parser (``lcovutil.pm``:
    ``/^BRDA:(\\d+),(e?)(\\d+),(.+)$/``). Seen live as
    ``BRDA:<line>,e0,<branch>,<taken>`` from arm64 kernel headers'
    asm-goto alternatives in a kmod product's report; otto's store has no
    exception-branch concept, so these records are dropped entirely."""

    def test_decimal_block_id_stays_decimal(self):
        assert _parse_block_id("20") == 20

    def test_exception_tagged_block_id_is_dropped(self):
        assert _parse_block_id("e0") is None

    def test_load_drops_an_exception_tagged_branch(self, source_tree, tmp_path):
        info = tmp_path / "exception_block.info"
        info.write_text(
            f"TN:\nSF:{source_tree}/src/foo.c\nDA:3,10\nBRDA:3,e0,0,5\nBRDA:3,e0,1,-\nend_of_record\n"
        )
        store = CoverageStore()
        TracefileLoader(store).load(info, "system")
        foo = store.get_or_create_file(path=source_tree / "src" / "foo.c")
        assert foo.lines[3].branches == []

    def test_load_keeps_an_untagged_branch(self, source_tree, tmp_path):
        info = tmp_path / "untagged_block.info"
        info.write_text(
            f"TN:\nSF:{source_tree}/src/foo.c\nDA:3,10\nBRDA:3,0,0,5\nBRDA:3,0,1,-\nend_of_record\n"
        )
        store = CoverageStore()
        TracefileLoader(store).load(info, "system")
        foo = store.get_or_create_file(path=source_tree / "src" / "foo.c")
        branches = foo.lines[3].branches
        assert len(branches) == 2
        assert all(b.block == 0 for b in branches)

    def test_load_a_mixed_file_yields_only_the_untagged_branches(self, source_tree, tmp_path):
        info = tmp_path / "mixed_block.info"
        info.write_text(
            f"TN:\nSF:{source_tree}/src/foo.c\nDA:3,10\n"
            "BRDA:3,0,0,5\nBRDA:3,0,1,-\nBRDA:3,e1,0,3\nBRDA:3,e1,1,-\n"
            "end_of_record\n"
        )
        store = CoverageStore()
        TracefileLoader(store).load(info, "system")
        foo = store.get_or_create_file(path=source_tree / "src" / "foo.c")
        branches = foo.lines[3].branches
        assert len(branches) == 2
        assert all(b.block == 0 for b in branches)


def test_write_info_text(tmp_path):
    r = SourceRecord("/w/a.c")
    r.add_function("f", 2, 4)
    r.add_function("g", 9)
    r.add_function_hits("f", 3)
    r.add_line(2, 3)
    r.add_line(3, 0)
    r.add_branch(2, 0, 0, 1)
    r.add_branch(2, 0, 1, None)
    p = tmp_path / "out.info"
    write_info({"/w/a.c": r}, p)
    assert p.read_text() == (
        "TN:\nSF:/w/a.c\nFN:2,4,f\nFN:9,g\nFNDA:3,f\nFNF:2\nFNH:1\n"
        "BRDA:2,0,0,1\nBRDA:2,0,1,-\nBRF:2\nBRH:1\nDA:2,3\nDA:3,0\nLF:2\nLH:1\n"
        "end_of_record\n"
    )


@pytest.mark.parametrize("fixture_id", FIXTURE_IDS)
def test_write_then_read_round_trips(tmp_path, fixture_id):
    want = expected(fixture_id)
    p = tmp_path / "out.info"
    write_info(want, p)
    assert read_info(p) == want


def test_merge_records_adds_lines_and_keeps_a_reached_branch():
    into = {
        "/w/a.c": SourceRecord("/w/a.c", lines={1: 2}, branches={(1, 0, 0): None, (1, 0, 1): 4})
    }
    more = {
        "/w/a.c": SourceRecord("/w/a.c", lines={1: 3}, branches={(1, 0, 0): 2, (1, 0, 1): None})
    }
    merge_records(into, more)
    assert into["/w/a.c"].lines == {1: 5}
    assert into["/w/a.c"].branches == {(1, 0, 0): 2, (1, 0, 1): 4}


def test_no_lcov_named_export():
    assert not hasattr(otto.coverage.merge, "LCOVLoader")
    assert otto.coverage.merge.TracefileLoader is tracefile.TracefileLoader


def test_a_path_byte_that_is_not_utf8_survives_write_read_and_rewrite(tmp_path, caplog):
    """gcov may name a source with a byte that is not UTF-8; it is kept as written."""
    # The resolver's INFO line for the unmatched path would carry the surrogate,
    # which xdist cannot ship between processes; this test is about the bytes.
    caplog.set_level(logging.WARNING, logger="otto.coverage.sources")
    path = "/src/caf\udcff.c"  # b"/src/caf\xff.c" decoded with surrogate escapes
    record = SourceRecord(path, lines={1: 2})
    info = tmp_path / "a.info"
    write_info({path: record}, info)
    assert b"SF:/src/caf\xff.c\n" in info.read_bytes()
    assert read_info(info)[path].lines == {1: 2}

    resolved = tmp_path / "resolved.info"
    write_resolved_info(info, resolved, SourceResolver(tmp_path))
    assert b"SF:/src/caf\xff.c\n" in resolved.read_bytes()
    kept = tmp_path / "kept.info"
    filter_info(info, kept, set(), tmp_path, SourceResolver(tmp_path))
    assert kept.read_bytes() == b""


class TestFnlFnaFormat:
    """lcov ≥ 2.2 writes functions only as ``FNL:<index>,<start>[,<end>]``
    leaders and ``FNA:<index>,<count>,<name>`` aliases (``man geninfo``,
    lcov 2.3.1 ``lcovutil.pm``); the reader loads them as it loads the
    ``FN``/``FNDA`` pair (#1658)."""

    OLD = (
        "SF:{src}\nFN:1,3,used\nFN:5,7,unused\nFNDA:4,used\nFNDA:0,unused\n"
        "FNF:2\nFNH:1\nDA:2,4\nDA:6,0\nLF:2\nLH:1\nend_of_record\n"
    )
    NEW = (
        "SF:{src}\nFNL:0,1,3\nFNA:0,4,used\nFNL:1,5,7\nFNA:1,0,unused\n"
        "FNF:2\nFNH:1\nDA:2,4\nDA:6,0\nLF:2\nLH:1\nend_of_record\n"
    )

    @staticmethod
    def _functions(tmp_path, text):
        info = tmp_path / "t.info"
        info.write_text(text.format(src=tmp_path / "m.c"))
        store = CoverageStore()
        TracefileLoader(store).load(info, "unit")
        (rec,) = store.files()
        return {n: (f.start_line, f.end_line, f.hits.to_dict()) for n, f in rec.functions.items()}

    def test_new_format_loads_like_the_old(self, tmp_path):
        expected = {"used": (1, 3, {"unit": 4}), "unused": (5, 7, {"unit": 0})}
        assert self._functions(tmp_path, self.OLD) == expected
        assert self._functions(tmp_path, self.NEW) == expected

    def test_aliases_share_their_leaders_lines(self, tmp_path):
        text = (
            "SF:{src}\nFNL:0,10\nFNA:0,2,std::pair<int, char> make(int, char)\n"
            "FNA:0,1,alias\nend_of_record\n"
        )
        assert self._functions(tmp_path, text) == {
            "std::pair<int, char> make(int, char)": (10, None, {"unit": 2}),
            "alias": (10, None, {"unit": 1}),
        }

    def test_indices_are_per_record(self, tmp_path):
        text = (
            "SF:{src}\nFNL:0,1,3\nFNA:0,1,a\nend_of_record\n"
            "SF:{src}\nFNL:0,1,3\nFNA:0,2,a\nend_of_record\n"
        )
        assert self._functions(tmp_path, text) == {"a": (1, 3, {"unit": 3})}

    def test_an_index_never_reaches_into_the_next_record(self, tmp_path):
        """Record 2 aliases index 0 without declaring it. Record 1's ``FNL:0``
        must not lend ``b`` its lines: an undeclared alias is kept at line 0."""
        text = "SF:{src}\nFNL:0,1,3\nFNA:0,1,a\nend_of_record\nSF:{src}\nFNA:0,2,b\nend_of_record\n"
        assert self._functions(tmp_path, text) == {
            "a": (1, 3, {"unit": 1}),
            "b": (0, None, {"unit": 2}),
        }
