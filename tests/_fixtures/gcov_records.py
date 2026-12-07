"""The gcov capture fixtures and the one statement of the record equality they are held to.

Each directory under ``tests/unit/cov/data/gcov_capture`` (bar ``sample``) is one
compiler's recorded gcov output plus lcov 2.0's tracefile for the same data,
written by ``scripts/regen_gcov_fixtures.py``. Unit and integration tests both
compare otto's records against ``expected.info`` through
:func:`assert_same_records`, so what "the same records" means lives here once.
"""

import json
from functools import cache
from pathlib import Path
from typing import Any

from otto.coverage.capture.gcov_intermediate import parse_intermediate
from otto.coverage.capture.gcov_json import parse_json, split_documents
from otto.coverage.capture.gcov_text import parse_text
from otto.coverage.merge.gcovfile import gcno_functions
from otto.coverage.merge.tracefile import SourceRecord, TracefileLoader, merge_records, read_info
from otto.coverage.store.model import CoverageStore
from tests._fixtures.paths import TESTS_ROOT

GCOV_FIXTURES = TESTS_ROOT / "unit" / "cov" / "data" / "gcov_capture"

FIXTURE_IDS: tuple[str, ...] = (
    "gcc-4.8.5",
    "gcc-4.9",
    "gcc-7",
    "gcc-8",
    "gcc-9",
    "gcc-13",
    "gcc-14",
    "clang-18",
)


@cache
def manifest(fixture_id: str) -> dict[str, Any]:
    """Return the fixture's ``manifest.json``."""
    return json.loads((GCOV_FIXTURES / fixture_id / "manifest.json").read_text(encoding="utf-8"))


def expected(fixture_id: str) -> dict[str, SourceRecord]:
    """Return lcov 2.0's records for the fixture (``expected.info``)."""
    return read_info(GCOV_FIXTURES / fixture_id / "expected.info")


def run_dir(fixture_id: str, run: dict[str, Any]) -> Path:
    """Return the directory holding one run's recorded streams and output files."""
    return GCOV_FIXTURES / fixture_id / run["raw"]


def run_data_dir(run: dict[str, Any]) -> str:
    """Return the directory of the data file a run read, as recorded."""
    return str(Path(run["data"]).parent)


def run_reports(fixture_id: str, run: dict[str, Any]) -> list[str]:
    """Return the text of every ``.gcov`` file a run created, in manifest order."""
    folder = run_dir(fixture_id, run)
    return [
        (folder / name).read_text(encoding="utf-8")
        for name in run["outputs"]
        if name.endswith(".gcov")
    ]


def run_notes(fixture_id: str, run: dict[str, Any]) -> Path:
    """Return the recorded notes file of a run's data file (classic-text fixtures keep them)."""
    argv = manifest(fixture_id)["lcov"]["argv"]
    data_root = Path(argv[argv.index("--directory") + 1])
    relative = Path(run["data"]).relative_to(data_root).with_suffix(".gcno")
    return GCOV_FIXTURES / fixture_id / "notes" / relative


def parsed(fixture_id: str) -> dict[str, SourceRecord]:
    """Parse every run of the fixture with its form's parser and merge the results."""
    data = manifest(fixture_id)
    form = data["form"]
    got: dict[str, SourceRecord] = {}
    for run in data["runs"]:
        merge_records(got, _parse_run(fixture_id, form, run))
    return got


def _parse_run(fixture_id: str, form: str, run: dict[str, Any]) -> dict[str, SourceRecord]:
    data_dir = run_data_dir(run)
    if form == "json":
        stdout = (run_dir(fixture_id, run) / "stdout.txt").read_text(encoding="utf-8")
        got: dict[str, SourceRecord] = {}
        for document in split_documents(stdout):
            merge_records(got, parse_json(document, data_dir))
        return got
    if form == "intermediate":
        got = {}
        for text in run_reports(fixture_id, run):
            merge_records(got, parse_intermediate(text, data_dir))
        return got
    if form == "text":
        functions = gcno_functions(run_notes(fixture_id, run))
        if functions is None:
            raise AssertionError(f"{fixture_id}: the notes of {run['data']} do not walk")
        return parse_text(run_reports(fixture_id, run), functions, data_dir)
    raise NotImplementedError(f"no parser for the {form} form")


def _blocks_of_lines(
    branches: dict[tuple[int, int, int], int | None],
) -> dict[int, list[tuple[tuple[int, int | None], ...]]]:
    """Per line, the sorted list of its blocks, each a tuple of ``(branch, taken)`` pairs."""
    blocks: dict[tuple[int, int], list[tuple[int, int | None]]] = {}
    for (line, block, branch), taken in branches.items():
        blocks.setdefault((line, block), []).append((branch, taken))
    lines: dict[int, list[tuple[tuple[int, int | None], ...]]] = {}
    for (line, _block), pairs in blocks.items():
        lines.setdefault(line, []).append(tuple(sorted(pairs)))
    return {line: sorted(found, key=repr) for line, found in lines.items()}


def _first_difference(got: dict, want: dict) -> str:
    for key in sorted(set(got) | set(want), key=repr):
        if got.get(key, "<absent>") != want.get(key, "<absent>"):
            return f"{key!r}: got {got.get(key, '<absent>')!r}, want {want.get(key, '<absent>')!r}"
    return "none"


def assert_same_records(
    got: dict[str, SourceRecord],
    want: dict[str, SourceRecord],
    *,
    block_order: bool = True,
) -> None:
    """Assert the section 1 equality: paths, line counts, branches, function starts and hits.

    ``None`` is a never-reached branch (``-``). With ``block_order=False`` the
    block numbers of a line are free and everything inside a block is exact.
    Function end lines are never compared.
    """
    only_got, only_want = sorted(set(got) - set(want)), sorted(set(want) - set(got))
    assert (only_got, only_want) == ([], []), "paths differ: (only in got, only in want)"
    for path in sorted(want):
        g, w = got[path], want[path]
        assert g.lines == w.lines, f"{path} lines differ at {_first_difference(g.lines, w.lines)}"
        if block_order:
            gb, wb = g.branches, w.branches
        else:
            gb, wb = _blocks_of_lines(g.branches), _blocks_of_lines(w.branches)
        assert gb == wb, f"{path} branches differ at {_first_difference(gb, wb)}"
        gf = {name: fn.start_line for name, fn in g.functions.items()}
        wf = {name: fn.start_line for name, fn in w.functions.items()}
        assert gf == wf, f"{path} functions differ at {_first_difference(gf, wf)}"
        assert g.function_hits == w.function_hits, (
            f"{path} function hits differ at {_first_difference(g.function_hits, w.function_hits)}"
        )


def _store(*infos: Path) -> CoverageStore:
    store = CoverageStore()
    loader = TracefileLoader(store)
    for info in infos:
        loader.load(info, "e2e")
    return store


def assert_merges_without_double_counting(
    lcov_info: Path, otto_info: Path, *, block_order: bool = True
) -> None:
    """Assert an lcov capture and an otto capture of the same data merge in one store.

    Loading both under one tier must double every count and add no branch: a
    branch otto numbers differently from lcov would show up as an extra one.
    With ``block_order=False`` (classic text: lcov's block numbers for that form
    change from run to run, so its own stored captures never merged by block)
    only line counts and function hits are asserted, not branches.
    """
    once, both = _store(lcov_info), _store(lcov_info, otto_info)
    files_once = {f.path: f for f in once.files()}
    files_both = {f.path: f for f in both.files()}
    assert set(files_both) == set(files_once), "the merge added or lost a file"
    for path, one in files_once.items():
        two = files_both[path]
        assert set(two.lines) == set(one.lines), f"{path}: the merge added or lost a line"
        for number, line in one.lines.items():
            merged = two.lines[number]
            assert merged.hits.total() == 2 * line.hits.total(), f"{path}:{number} line hits"
            if not block_order:
                continue
            assert len(merged.branches) == len(line.branches), f"{path}:{number} branch count"
            twice = {b.branch_id: b.hits.total() for b in merged.branches}
            for branch in line.branches:
                assert twice[branch.branch_id] == 2 * branch.hits.total(), (
                    f"{path}:{number} branch {branch.branch_id}"
                )
        for name, fn in one.functions.items():
            assert two.functions[name].hits.total() == 2 * fn.hits.total(), f"{path} {name}"
