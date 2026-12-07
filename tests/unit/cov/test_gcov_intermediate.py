"""gcov intermediate text parses to the records lcov 2.0 writes for it."""

import pytest

from otto.coverage.capture.gcov_intermediate import parse_intermediate
from otto.coverage.capture.gcov_run import GcovOutputError
from otto.coverage.merge.tracefile import SourceRecord
from tests._fixtures.gcov_records import assert_same_records, expected, parsed

INTERMEDIATE_IDS = ("gcc-4.9", "gcc-7", "gcc-8", "clang-18")


def _one(text: str, data_dir: str = "/d") -> SourceRecord:
    records = parse_intermediate(text, data_dir)
    assert len(records) == 1
    return next(iter(records.values()))


@pytest.mark.parametrize("fixture_id", INTERMEDIATE_IDS)
def test_fixture_matches_lcov(fixture_id: str) -> None:
    assert_same_records(parsed(fixture_id), expected(fixture_id))


def test_clang_shape() -> None:
    text = (
        "file:../src/a.c\nfunction:2,3,f\nfunction:3,0,unused\nfunction:4,1,main\n"
        "lcount:2,3\nbranch:2,taken\nbranch:2,taken\nbranch:2,nottaken\nbranch:2,taken\n"
        "lcount:3,0\nlcount:4,4\nbranch:4,taken\nbranch:4,taken\n"
    )
    records = parse_intermediate(text, "/d/obj")
    assert list(records) == ["/d/src/a.c"]
    record = records["/d/src/a.c"]
    assert record.lines == {2: 3, 3: 0, 4: 4}
    assert record.branches == {
        (2, 0, 0): 1,
        (2, 0, 1): 1,
        (2, 0, 2): 0,
        (2, 0, 3): 1,
        (4, 0, 0): 1,
        (4, 0, 1): 1,
    }
    starts = {n: f.start_line for n, f in record.functions.items()}
    assert starts == {"f": 2, "unused": 3, "main": 4}
    assert all(f.end_line is None for f in record.functions.values())
    assert record.function_hits == {"f": 3, "unused": 0, "main": 1}


def test_gcc8_shape() -> None:
    record = _one("file:/w/a.c\nfunction:10,15,3,_Z1fv\nlcount:12,4,1\nbranch:12,notexec\n")
    assert record.functions["_Z1fv"].end_line == 15
    assert record.function_hits == {"_Z1fv": 3}
    assert record.lines == {12: 4}
    assert record.branches == {(12, 0, 0): None}


def test_branch_numbers_restart_at_each_line_record() -> None:
    text = "file:/w/a.c\n" + "lcount:5,1\nbranch:5,taken\nbranch:5,taken\n" * 2
    record = _one(text)
    assert record.lines == {5: 2}
    assert record.branches == {(5, 0, 0): 2, (5, 0, 1): 2}


def test_a_file_with_no_lines_adds_no_record() -> None:
    records = parse_intermediate("file:/w/empty.h\nfile:/w/a.c\nlcount:1,1\n", "/d")
    assert list(records) == ["/w/a.c"]


def test_a_malformed_known_line_is_an_output_error() -> None:
    with pytest.raises(GcovOutputError):
        parse_intermediate("file:a.c\nlcount:x,1\n", "/d")
    assert parse_intermediate("version:1\n", "/d") == {}


@pytest.mark.parametrize("line", ["lcount:3,-1", "function:3,-1,f"])
def test_a_negative_count_is_an_output_error(line: str) -> None:
    with pytest.raises(GcovOutputError):
        parse_intermediate(f"file:/w/a.c\n{line}\n", "/d")
