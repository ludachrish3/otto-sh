"""gcov classic text reports plus their notes parse to the records lcov 2.0 writes."""

import pytest

from otto.coverage.capture.gcov_run import GcovOutputError
from otto.coverage.capture.gcov_text import parse_text
from otto.coverage.merge.gcovfile import GcnoFunction
from otto.coverage.merge.tracefile import SourceRecord
from tests._fixtures.gcov_records import assert_same_records, expected, manifest, parsed

HEADER = "        -:    0:Source:/w/a.c\n        -:    0:Graph:a.gcno\n"


def _one(report: str, functions: list[GcnoFunction] | None = None) -> SourceRecord:
    records = parse_text([report], functions or [], "/d")
    assert len(records) == 1
    return next(iter(records.values()))


def test_fixture_matches_lcov() -> None:
    assert_same_records(
        parsed("gcc-4.8.5"),
        expected("gcc-4.8.5"),
        block_order=manifest("gcc-4.8.5")["lcov"]["block_order_stable"],
    )


def test_blocks_are_dense_in_ascending_order() -> None:
    notes = [GcnoFunction("f", "../src/a.c", 2), GcnoFunction("unused", "../src/a.c", 3)]
    report = (
        "        -:    0:Source:../src/a.c\n"
        "        -:    0:Graph:a.gcno\n"
        "        -:    1:/*EOF*/\n"
        "function f called 3 returned 100% blocks executed 86%\n"
        "        3:    2:/*EOF*/\n"
        "        3:    2-block  4\n"
        "branch  0 taken 1 (fallthrough)\n"
        "branch  1 taken 2\n"
        "        1:    2-block  7\n"
        "branch  2 taken 1 (fallthrough)\n"
        "branch  3 taken 0\n"
        "function unused called 0 returned 0% blocks executed 0%\n"
        "    #####:    3:/*EOF*/\n"
        "    $$$$$:    3-block  0\n"
        "branch  0 never executed\n"
        "branch  1 never executed\n"
    )
    records = parse_text([report], notes, "/d/obj")
    assert list(records) == ["/d/src/a.c"]
    record = records["/d/src/a.c"]
    assert record.lines == {2: 3, 3: 0}
    assert record.branches == {
        (2, 0, 0): 1,
        (2, 0, 1): 2,
        (2, 1, 0): 1,
        (2, 1, 1): 0,
        (3, 0, 0): None,
        (3, 0, 1): None,
    }
    assert record.function_hits == {"f": 3, "unused": 0}
    assert {n: f.start_line for n, f in record.functions.items()} == {"f": 2, "unused": 3}


def test_throw_branch_keeps_its_number_and_is_dropped() -> None:
    record = _one(
        HEADER + "        1:    5:x\n        1:    5-block  0\n"
        "branch  0 taken 1 (fallthrough)\nbranch  1 taken 0 (throw)\nbranch  2 taken 4\n"
    )
    assert record.branches == {(5, 0, 0): 1, (5, 0, 2): 4}


def test_instance_repeated_lines_are_not_added_twice() -> None:
    record = _one(
        HEADER + "        1:    1:a\n        4:    2:b\n        1:    3:c\n"
        "------------------\n_Z1fIiEvv:\n        2:    2:b\n"
    )
    assert record.lines == {1: 1, 2: 4, 3: 1}


def test_marker_counts() -> None:
    record = _one(HEADER + "    =====:    1:a\n        7*:    2:b\n        -:    3:c\n")
    assert record.lines == {1: 0, 2: 7}


def test_function_names_are_normalised() -> None:
    record = _one(
        HEADER + "function op=,x called 2 returned 100% blocks executed 100%\n"
        "        2:    1:a\nfunction other called 2 returned 100% blocks executed 100%\n",
        [GcnoFunction("op=,x", "/w/a.c", 1)],
    )
    assert set(record.functions) == {"op__x"}
    assert record.function_hits == {"op__x": 2}


def test_a_notes_function_with_no_called_line_has_zero_hits() -> None:
    record = _one(HEADER + "        -:    1:a\n", [GcnoFunction("f", "/w/a.c", 1)])
    assert record.function_hits == {"f": 0}


def test_notes_functions_of_another_source_are_not_recorded() -> None:
    record = _one(HEADER + "        1:    1:a\n", [GcnoFunction("g", "/w/b.c", 1)])
    assert record.functions == {}


def test_no_source_header_is_an_output_error() -> None:
    with pytest.raises(GcovOutputError, match="no Source header"):
        parse_text(["        1:    1:a\n"], [], "/d")


@pytest.mark.parametrize(
    "body",
    [
        "       -3:    1:a\n",
        "        1:    1:a\n        1:    1-block  0\nbranch  0 taken -1\n",
        "function f called -1 returned 0% blocks executed 0%\n        1:    1:a\n",
    ],
    ids=["line", "branch", "function"],
)
def test_a_negative_count_is_an_output_error(body: str) -> None:
    with pytest.raises(GcovOutputError, match="negative count"):
        parse_text([HEADER + body], [], "/d")
