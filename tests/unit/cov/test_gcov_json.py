"""gcov JSON output parses to the records lcov 2.0 writes for it."""

import pytest

from otto.coverage.capture.gcov_json import parse_json, split_documents
from otto.coverage.capture.gcov_run import GcovOutputError
from otto.coverage.merge.tracefile import FunctionRecord, SourceRecord, merge_records
from tests._fixtures.gcov_records import (
    GCOV_FIXTURES,
    assert_same_records,
    expected,
    manifest,
    parsed,
)

JSON_IDS = ("gcc-9", "gcc-13", "gcc-14")


def _one(document: dict, data_dir: str = "/d") -> SourceRecord:
    records = parse_json(document, data_dir)
    assert len(records) == 1
    return next(iter(records.values()))


def _lines_doc(*lines: dict) -> dict:
    return {
        "current_working_directory": "/w",
        "files": [{"file": "a.c", "functions": [], "lines": list(lines)}],
    }


@pytest.mark.parametrize("fixture_id", JSON_IDS)
def test_fixture_matches_lcov(fixture_id: str) -> None:
    assert_same_records(parsed(fixture_id), expected(fixture_id))


@pytest.mark.parametrize("fixture_id", JSON_IDS)
def test_batch_stream_matches_lcov(fixture_id: str) -> None:
    text = (GCOV_FIXTURES / fixture_id / "raw" / "_batch" / "stdout.txt").read_text(
        encoding="utf-8"
    )
    documents = split_documents(text)
    assert len(documents) == len(manifest(fixture_id)["runs"])
    got: dict[str, SourceRecord] = {}
    for document in documents:
        merge_records(got, parse_json(document, "/nowhere"))
    assert_same_records(got, expected(fixture_id))


def test_a_line_under_two_functions_adds() -> None:
    record = _one(
        _lines_doc(
            {"line_number": 7, "count": 3, "unexecuted_block": False, "branches": []},
            {"line_number": 7, "count": 2, "unexecuted_block": False, "branches": []},
        )
    )
    assert record.lines == {7: 5}


def test_throw_branch_keeps_its_number_and_is_dropped() -> None:
    branches = [
        {"count": 1, "throw": False},
        {"count": 0, "throw": True},
        {"count": 2, "throw": False},
    ]
    record = _one(
        _lines_doc({"line_number": 7, "count": 3, "unexecuted_block": False, "branches": branches})
    )
    assert record.branches == {(7, 0, 0): 1, (7, 0, 2): 2}


@pytest.mark.parametrize(("unexecuted", "taken"), [(True, None), (False, 0)])
def test_unexecuted_line_branches_are_never_reached(unexecuted: bool, taken: int | None) -> None:
    branches = [{"count": 0, "throw": False}, {"count": 0, "throw": False}]
    record = _one(
        _lines_doc(
            {"line_number": 4, "count": 0, "unexecuted_block": unexecuted, "branches": branches}
        )
    )
    assert record.branches == {(4, 0, 0): taken, (4, 0, 1): taken}


def test_relative_name_uses_the_documents_cwd() -> None:
    entry = {"file": "../src/a.c", "functions": [], "lines": []}
    with_cwd = {"current_working_directory": "/w/build", "files": [entry]}
    assert list(parse_json(with_cwd, "/elsewhere")) == ["/w/src/a.c"]
    assert list(parse_json({"files": [entry]}, "/elsewhere")) == ["/src/a.c"]


def test_function_record() -> None:
    document = {
        "files": [
            {
                "file": "/w/a.cpp",
                "functions": [
                    {
                        "name": "_Z1fv",
                        "demangled_name": "f()",
                        "start_line": 4,
                        "end_line": 6,
                        "execution_count": 2,
                    }
                ],
                "lines": [],
            }
        ]
    }
    record = _one(document)
    assert record.functions["_Z1fv"] == FunctionRecord(name="_Z1fv", start_line=4, end_line=6)
    assert record.function_hits == {"_Z1fv": 2}


def test_unreadable_text_is_an_output_error() -> None:
    with pytest.raises(GcovOutputError):
        split_documents('{"files": 3')
    with pytest.raises(GcovOutputError):
        split_documents("garbage")
    with pytest.raises(GcovOutputError):
        parse_json({"gcc_version": "13"}, "/d")


@pytest.mark.parametrize(
    "document",
    [
        _lines_doc({"line_number": 3, "count": -1, "branches": []}),
        _lines_doc({"line_number": 3, "count": 1, "branches": [{"count": -2, "throw": False}]}),
        {
            "files": [
                {
                    "file": "/w/a.c",
                    "functions": [{"name": "f", "start_line": 1, "execution_count": -1}],
                    "lines": [],
                }
            ]
        },
    ],
)
def test_a_negative_count_is_an_output_error(document: dict) -> None:
    with pytest.raises(GcovOutputError, match="negative count"):
        parse_json(document, "/d")


def test_a_file_with_no_lines_and_no_functions_still_has_a_record() -> None:
    # lcov 2.0 writes an SF record with no DA, FN or BRDA for every source a
    # document names, so the source still counts as instrumented.
    document = {"current_working_directory": "/w", "files": [{"file": "empty.h"}]}
    records = parse_json(document, "/data")
    assert list(records) == ["/w/empty.h"]
    record = records["/w/empty.h"]
    assert (record.lines, record.branches, record.functions) == ({}, {}, {})
