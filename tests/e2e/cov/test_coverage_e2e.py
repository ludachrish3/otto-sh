"""End-to-end tests for otto's coverage reporting pipeline.

Emulates the real user workflow::

    otto -l unix test --cov TestCoverageProduct
    otto -l unix cov <log_dir> --dir ./report

Both stages run as real subprocesses so every code path a user exercises
(argv parsing, Typer wiring, ``--lab`` resolution, config init,
logger output-dir creation, ``collect_coverage`` fetch, ``CoverageReporter``)
is covered. Subprocess coverage is captured via ``coverage.process_startup()``
invoked from ``tests/_coverage_bootstrap/sitecustomize.py`` — the same
mechanism ``tests/unit/config/test_completion_cache.py`` uses.

**Prerequisites**:

- Vagrant test VMs ``test1``, ``test2``, ``test3`` must be running.
- ``gcc`` and ``gcov`` must be installed on the dev VM.

**Running**::

    uv run pytest tests/unit/cov/test_coverage_e2e.py -m integration -v \\
        --override-ini 'addopts='

All tests carry ``@pytest.mark.xdist_group("coverage_e2e")`` so pytest-xdist
pins them to a single worker. Without this pinning, concurrent workers
would race on the shared Vagrant VMs (both running ``clean_coverage``
and ``collect_coverage`` against the same ``/var/coverage/product`` directory),
which deadlocks asyncssh transfers.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import ClassVar

import pytest

from otto import _webassets, layout
from otto.coverage.capture.model import Capture
from otto.coverage.store.model import CoverageStore, FileRecord
from tests._fixtures.labdata import tech1_lab_source
from tests._fixtures.product_tree import (
    make_product,
    private_product_project,
    product_build_dir,
)
from tests._fixtures.project_scaffold import make_project
from tests.e2e._otto_subprocess import (
    PREPARATION_TIMEOUT,
    SHARED_BED_CLEANUP,
    output_dirs,
    run_otto,
)

# project1's `[[products]]` entry — the `<product>` segment of every run tree
# below, and the name each capture.json records.
PRODUCT = "product"

# Every otto invocation in this module targets the unix lab (test1 /
# test2 / test3) against a private copy of the project1 fixture project.
_LAB = "unix"


def _built_project(dst: Path) -> Path:
    """A private copy of project1 at *dst* with its product built, and nothing else.

    The copy, never ``tests/project1`` itself: every xdist worker reads the
    checked-in product tree, and a build there changes what another group's
    ``otto test`` scans (:mod:`tests._fixtures.product_tree`, #1924).

    The product is built before any otto invocation. The suite's own class
    fixture builds it too, but INSIDE the run, and that is too late: whether
    coverage retrieval runs at all is decided by a local scan of the declared
    artifact (``Product.instrumented()`` reads the binary's ``.gcda`` strings)
    before a single host is contacted, so the first invocation on an unbuilt
    tree would find no artifact, score "unknown", and refuse ``--cov``.

    Building here means the artifact scan decides on the REAL binary, which is
    the property these tests exist to certify (the suite's incremental
    ``make`` is then a no-op). It is deliberately not papered over with
    ``instrumented = true`` in settings: that would assert the verdict instead
    of measuring it.
    """
    project = private_product_project(dst)
    assert make_product(project, "all").is_file()
    return project


@pytest.fixture(scope="module")
def product_project(tmp_path_factory) -> Path:
    """The module's project: one built private copy of project1, shared by its runs.

    ``polluted_run`` rebuilds a product tree, so it takes a copy of its own
    and leaves this one's build as the other classes found it.
    """
    return _built_project(tmp_path_factory.mktemp("product_project") / "project1")


# ---------------------------------------------------------------------------
# Subprocess runner — the shared harness plus a fail-loud wrapper
# ---------------------------------------------------------------------------


def _run_otto(
    argv: list[str],
    *,
    project: Path,
    xdir: Path,
    timeout: int,
) -> subprocess.CompletedProcess[str]:
    """Run ``otto --lab unix ARGV`` in *project* and fail loudly if it exits non-zero."""
    result = run_otto(argv, xdir=xdir, roots=project, lab=_LAB, timeout=timeout)
    if result.returncode != 0:
        raise AssertionError(
            f"otto --lab {_LAB} {' '.join(argv)} exited {result.returncode}\n"
            f"--- stdout ---\n{result.stdout}\n"
            f"--- stderr ---\n{result.stderr}"
        )
    return result


def _find_test_log_dir(xdir: Path) -> Path:
    """Locate the timestamped output dir ``otto test`` created under xdir.

    Logger layout: ``<xdir>/test/<YYYYMMDD_HHMMSS_mmm>_<subcommand>``.
    Only one run happens per fixture invocation, so the glob is
    unambiguous.
    """
    candidates = sorted(layout.command_output_dir(xdir, "test").glob("*"))
    if len(candidates) != 1:
        raise AssertionError(
            f"Expected exactly one ``test`` output dir under {xdir}, found {candidates}"
        )
    return candidates[0]


# ---------------------------------------------------------------------------
# Fixture: run the real CLI, return (store, report_dir, cov_dir)
# ---------------------------------------------------------------------------


def _find_file_record(store: CoverageStore, suffix: str) -> FileRecord:
    for fr in store.files():
        if str(fr.path).endswith(suffix):
            return fr
    raise AssertionError(f"No FileRecord ending with {suffix!r} in store")


def _mangle_path(path: str) -> str:
    """Replicate ``spa_data.mangle_path`` (same formula the retired
    ``HtmlRenderer._file_link`` used) — this module intentionally
    reimplements it as an independent oracle rather than importing the
    renderer, so a mangling regression there would still be caught here."""
    return path.replace("/", "_").replace("\\", "_").lstrip("_")


def _file_chunk_link(path: str) -> str:
    """Report-relative path to *path*'s per-file JS chunk (SpaRenderer's
    ``cov_data/files/<mangled>.js`` — see spa_renderer.py/spa_data.py)."""
    return f"cov_data/files/{_mangle_path(path)}.js"


def _index_payload(report_dir: Path) -> dict:
    """Parse ``cov_data/index.js``'s ``window.__OTTO_COV__ = {...};`` body."""
    text = (report_dir / "cov_data" / "index.js").read_text()
    return json.loads(text[len("window.__OTTO_COV__ = ") : -2])


def _file_chunk(chunk_path: Path) -> dict:
    """Parse a per-file chunk's ``window.__OTTO_COV_FILE__({...});`` body."""
    text = chunk_path.read_text()
    return json.loads(text[len("window.__OTTO_COV_FILE__(") : -3])


@pytest.fixture(scope="module")
def coverage_run(tmp_path_factory, product_project):
    """Run the real ``otto test --cov`` + ``otto cov`` pipeline.

    Returns ``(store, report_dir, cov_dir)``:
      - ``store``: ``CoverageStore`` loaded from ``store.json`` that
        ``CoverageReporter.run()`` persists next to ``index.html``.
      - ``report_dir``: HTML report directory.
      - ``cov_dir``: the ``cov/`` subdirectory inside the ``otto test``
        log dir that holds per-host ``.gcda`` files.
    """
    tmp_dir = tmp_path_factory.mktemp("coverage_e2e")
    xdir = tmp_dir / "xdir"
    xdir.mkdir()
    report_dir = tmp_dir / "report"

    # Stage 1 — run the suite and fetch .gcda files from the remotes.
    _run_otto(
        ["test", "--cov", "TestCoverageProduct"],
        project=product_project,
        xdir=xdir,
        timeout=PREPARATION_TIMEOUT,
    )

    log_dir = _find_test_log_dir(xdir)
    cov_dir = layout.cov_dir(log_dir)
    assert cov_dir.is_dir(), f"Expected {cov_dir} after coverage fetch"

    # Two levels, not one: cov/<host>/<product>/. Every host carries exactly
    # the one declared product, and each product dir holds the capture that
    # anchors its counters at collection time.
    for host_id in EXPECTED_HOST_IDS:
        products = sorted(p.name for p in (cov_dir / host_id).iterdir())
        assert products == [PRODUCT], f"{host_id} staged {products}, expected [{PRODUCT!r}]"
        assert (cov_dir / host_id / PRODUCT / "capture.json").is_file(), (
            f"no capture.json for {PRODUCT} on {host_id}"
        )

    # Stage 2 — render the HTML report and persist the store JSON.
    _run_otto(
        ["cov", "report", str(log_dir), "--dir", str(report_dir)],
        project=product_project,
        xdir=xdir,
        timeout=120,
    )

    store_path = report_dir / "store.json"
    assert store_path.is_file(), f"CoverageReporter did not write {store_path}"
    store = CoverageStore.load(path=store_path)

    # `otto cov report` takes the standard per-invocation output dir like
    # every other writing verb now, even though its real artifacts go to
    # --dir: exactly one `cov/<timestamp>_report` dir from this invocation,
    # alongside stage 1's `test` dir.
    report_output_dirs = output_dirs(xdir, "cov")
    assert len(report_output_dirs) == 1, (
        f"expected exactly one cov output dir from `cov report`, found: {report_output_dirs}"
    )

    return store, report_dir, cov_dir


# ---------------------------------------------------------------------------
# Test Class 1: SPA Report Structure
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.xdist_group("coverage_e2e")
class TestSpaReportStructure:
    """Verify the SPA report has the correct file structure and content.

    Ported (Task 8 fix round) from the Jinja-era ``TestHtmlReportStructure``
    (``files/*.html`` pages, a ``"tier-system"`` CSS pill, ``<tr class="line
    ...">`` rows) onto the artifacts :class:`~otto.coverage.renderer.spa_renderer.SpaRenderer`
    actually emits: ``index.html`` + ``dist/`` at the report root, and the
    ``cov_data/index.js`` / ``cov_data/files/<mangled>.js`` data chunks (see
    ``spa_renderer.py``'s and ``spa_data.py``'s module docstrings for the
    exact layout). Every test here keeps its ORIGINAL intent — it is only
    the artifact shape that moved; the underlying store-level expectations
    (e.g. "hits > 0", "branch was taken") are untouched.
    """

    def test_index_html_exists(self, coverage_run):
        _, report_dir, *_ = coverage_run
        index = report_dir / "index.html"
        assert index.exists(), "index.html was not generated"
        assert index.stat().st_size > 0, "index.html is empty"

    def test_per_file_chunk_for_math_ops(self, coverage_run):
        store, report_dir, *_ = coverage_run
        rec = _find_file_record(store, "math_ops.c")
        link = _file_chunk_link(str(rec.path))
        assert (report_dir / link).exists(), f"Per-file chunk not found at {link}"

    def test_per_file_chunk_for_main_c(self, coverage_run):
        store, report_dir, *_ = coverage_run
        rec = _find_file_record(store, "main.c")
        link = _file_chunk_link(str(rec.path))
        assert (report_dir / link).exists(), f"Per-file chunk not found at {link}"

    def test_exactly_two_file_chunks(self, coverage_run):
        _, report_dir, *_ = coverage_run
        files_dir = report_dir / "cov_data" / "files"
        assert files_dir.is_dir(), "cov_data/files/ directory not created"
        chunk_files = list(files_dir.glob("*.js"))
        assert len(chunk_files) == 2, (
            f"Expected 2 per-file chunks, found {len(chunk_files)}: {chunk_files}"
        )

    def test_index_payload_references_file_chunks(self, coverage_run):
        store, report_dir, *_ = coverage_run
        index_text = (report_dir / "cov_data" / "index.js").read_text()
        for suffix in ("math_ops.c", "main.c"):
            rec = _find_file_record(store, suffix)
            chunk_id = _mangle_path(str(rec.path))
            assert chunk_id in index_text, f"index.js tree missing chunk reference for {suffix}"

    def test_index_payload_shows_nonzero_system_pct(self, coverage_run):
        store, report_dir, *_ = coverage_run
        payload = _index_payload(report_dir)
        # tier_order carries every tier the report knows about (the JSON
        # analog of the old "tier-system" CSS pill in the summary table).
        assert "system" in payload["tier_order"], "System tier missing from tier_order"
        # Store should agree the system coverage is non-zero.
        assert store.overall_pct(tier="system") > 0

    def test_file_chunk_source_has_all_lines(self, coverage_run, product_project):
        store, report_dir, *_ = coverage_run
        rec = _find_file_record(store, "math_ops.c")
        chunk = _file_chunk(report_dir / _file_chunk_link(str(rec.path)))
        # The chunk's full source text is what the SPA renders one code row
        # per line of — the JSON analog of the old `<tr class="line ...">`
        # count (which counted rendered rows, one per source line).
        source = product_build_dir(product_project) / "math_ops.c"
        source_line_count = len(source.read_text().splitlines())
        chunk_line_count = len(chunk["source"].splitlines())
        assert chunk_line_count == source_line_count, (
            f"Expected {source_line_count} source lines in the chunk, found {chunk_line_count}"
        )

    def test_file_chunk_contains_taken_branch(self, coverage_run):
        store, report_dir, *_ = coverage_run
        rec = _find_file_record(store, "math_ops.c")
        chunk = _file_chunk(report_dir / _file_chunk_link(str(rec.path)))
        all_branches = [b for line in chunk["lines"].values() for b in line["branches"]]
        assert all_branches, "No branches found in chunk"
        assert any(b["hits"].get("system", 0) > 0 for b in all_branches), (
            "No taken (system-hit) branches found"
        )

    def test_chunk_hit_counts_match_store(self, coverage_run):
        store, report_dir, *_ = coverage_run
        rec = _find_file_record(store, "math_ops.c")
        chunk = _file_chunk(report_dir / _file_chunk_link(str(rec.path)))

        expected_hits = rec.lines[4].hits.for_tier("system")
        assert expected_hits > 0

        actual_hits = chunk["lines"]["4"]["hits"]["system"]
        assert actual_hits == expected_hits


# ---------------------------------------------------------------------------
# Test Class 2: Line Hit Counts
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.xdist_group("coverage_e2e")
class TestLineHitCounts:
    """Verify exact line-level hit counts in the CoverageStore."""

    # 3 hosts: test1, test2, test3
    # All hosts run: add, sub, mul, div (1 call each)
    # First host (test1): extra div 1 0 (divide-by-zero)
    # Last host (test3): 3 clamp calls (below, above, in-range)
    MATH_OPS_EXPECTED: ClassVar = {
        4: 3,  # return a + b (3 hosts x 1 add)
        8: 3,  # return a - b (3 hosts x 1 sub)
        12: 3,  # return a * b (3 hosts x 1 mul)
        16: 4,  # if (b == 0): 3 normal div + 1 div-by-zero
        17: 1,  # return -1: only the div-by-zero on first host
        19: 3,  # *result = a / b: 3 normal divides
        20: 3,  # return 0: 3 normal divides
        24: 3,  # if (value < lo): 3 clamp calls on last host
        25: 1,  # return lo: clamp(1,5,10) -> 5
        27: 2,  # if (value > hi): 2 remaining clamp calls
        28: 1,  # return hi: clamp(15,5,10) -> 10
        30: 1,  # return value: clamp(7,5,10) -> 7
    }

    def test_store_has_exactly_two_files(self, coverage_run):
        store, *_ = coverage_run
        assert store.file_count() == 2

    def test_math_ops_line_hits(self, coverage_run):
        store, *_ = coverage_run
        rec = _find_file_record(store, "math_ops.c")
        for lineno, expected in self.MATH_OPS_EXPECTED.items():
            assert lineno in rec.lines, f"Line {lineno} not in coverage data"
            actual = rec.lines[lineno].hits.for_tier("system")
            assert actual == expected, (
                f"math_ops.c:{lineno}: expected {expected} system hits, got {actual}"
            )

    def test_main_c_dispatcher_hits(self, coverage_run):
        store, *_ = coverage_run
        rec = _find_file_record(store, "main.c")
        actual = rec.lines[23].hits.for_tier("system")
        assert actual == 3, f"main.c:23 (add printf): expected 3, got {actual}"

    def test_main_c_untaken_paths_are_zero(self, coverage_run):
        store, *_ = coverage_run
        rec = _find_file_record(store, "main.c")
        for lineno in (14, 15):
            if lineno in rec.lines:
                assert rec.lines[lineno].hits.for_tier("system") == 0, (
                    f"main.c:{lineno} should have 0 hits (argc guard)"
                )
        if 44 in rec.lines:
            assert rec.lines[44].hits.for_tier("system") == 0

    def test_math_ops_100pct_line_coverage(self, coverage_run):
        store, *_ = coverage_run
        rec = _find_file_record(store, "math_ops.c")
        pct = rec.line_coverage_pct("system")
        assert pct == 100.0, f"math_ops.c system line coverage: {pct}%"

    def test_main_c_less_than_100pct(self, coverage_run):
        store, *_ = coverage_run
        rec = _find_file_record(store, "main.c")
        pct = rec.line_coverage_pct("system")
        assert 50.0 < pct < 100.0, f"main.c system line coverage: {pct}%"

    def test_no_unit_or_manual_hits(self, coverage_run):
        store, *_ = coverage_run
        for fr in store.files():
            for lineno, lr in fr.lines.items():
                unit = lr.hits.for_tier("unit")
                manual = lr.hits.for_tier("manual")
                assert unit == 0, f"{fr.path}:{lineno}: unexpected unit hits ({unit})"
                assert manual == 0, f"{fr.path}:{lineno}: unexpected manual hits ({manual})"

    def test_hits_are_additive_not_max(self, coverage_run):
        store, *_ = coverage_run
        rec = _find_file_record(store, "math_ops.c")
        actual = rec.lines[4].hits.for_tier("system")
        assert actual == 3, f"Line 4 hits = {actual}, expected 3 (additive across 3 hosts)"


# ---------------------------------------------------------------------------
# Test Class 3: Branch Coverage
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.xdist_group("coverage_e2e")
class TestBranchCoverage:
    """Verify branch-level coverage data."""

    def test_divide_condition_has_two_branches(self, coverage_run):
        store, *_ = coverage_run
        rec = _find_file_record(store, "math_ops.c")
        lr = rec.lines[16]
        assert len(lr.branches) >= 2

    def test_divide_both_branches_taken(self, coverage_run):
        store, *_ = coverage_run
        rec = _find_file_record(store, "math_ops.c")
        for b in rec.lines[16].branches:
            assert b.hits.for_tier("system") > 0, f"Line 16 branch ({b.block}.{b.branch}) not taken"

    def test_clamp_lt_lo_both_branches_taken(self, coverage_run):
        store, *_ = coverage_run
        rec = _find_file_record(store, "math_ops.c")
        lr = rec.lines[24]
        assert len(lr.branches) >= 2
        for b in lr.branches:
            assert b.hits.for_tier("system") > 0

    def test_clamp_gt_hi_both_branches_taken(self, coverage_run):
        store, *_ = coverage_run
        rec = _find_file_record(store, "math_ops.c")
        lr = rec.lines[27]
        assert len(lr.branches) >= 2
        for b in lr.branches:
            assert b.hits.for_tier("system") > 0

    def test_all_math_ops_branches_taken(self, coverage_run):
        store, *_ = coverage_run
        rec = _find_file_record(store, "math_ops.c")
        for lineno, lr in rec.lines.items():
            for b in lr.branches:
                assert b.hits.for_tier("system") > 0, (
                    f"math_ops.c:{lineno} branch ({b.block}.{b.branch}) not taken"
                )

    def test_math_ops_branch_coverage_100pct(self, coverage_run):
        store, *_ = coverage_run
        rec = _find_file_record(store, "math_ops.c")
        pct = rec.branch_coverage_pct("system", conservative=True)
        assert pct == 100.0

    def test_main_c_has_untaken_branches(self, coverage_run):
        store, *_ = coverage_run
        rec = _find_file_record(store, "main.c")
        lr = rec.lines.get(13)
        if lr and lr.branches:
            untaken = [b for b in lr.branches if b.hits.for_tier("system") == 0]
            assert len(untaken) > 0

    def test_main_c_branch_coverage_below_100(self, coverage_run):
        store, *_ = coverage_run
        rec = _find_file_record(store, "main.c")
        pct = rec.branch_coverage_pct("system", conservative=True)
        assert pct < 100.0

    def test_branch_reachability_system_only(self, coverage_run):
        store, *_ = coverage_run
        for fr in store.files():
            for lr in fr.lines.values():
                for b in lr.branches:
                    # System tier saw the branch (recorded reachability).
                    assert b.is_reachable("system") is not None
                    # No data for unit/manual tiers.
                    assert b.is_reachable("unit") is None
                    assert b.is_reachable("manual") is None

    def test_conservative_vs_nonconservative(self, coverage_run):
        store, *_ = coverage_run
        rec = _find_file_record(store, "main.c")
        conservative = rec.branch_coverage_pct("system", conservative=True)
        non_conservative = rec.branch_coverage_pct("system", conservative=False)
        assert 0.0 <= conservative <= 100.0
        assert 0.0 <= non_conservative <= 100.0


# ---------------------------------------------------------------------------
# Test Class 4: Coverage Integrity
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.xdist_group("coverage_e2e")
class TestCoverageIntegrity:
    """Structural integrity and edge-case verifications."""

    def test_store_json_roundtrip(self, coverage_run, tmp_path):
        store, *_ = coverage_run
        json_path = tmp_path / "store.json"
        store.save(path=json_path)
        loaded = CoverageStore.load(path=json_path)
        assert loaded.file_count() == store.file_count()
        assert loaded.overall_pct() == pytest.approx(store.overall_pct())
        orig = _find_file_record(store, "math_ops.c")
        roundtripped = _find_file_record(loaded, "math_ops.c")
        assert roundtripped.lines[4].hits.for_tier("system") == orig.lines[4].hits.for_tier(
            "system"
        )

    def test_single_host_data_preserved_in_merge(self, coverage_run):
        store, *_ = coverage_run
        rec = _find_file_record(store, "math_ops.c")
        assert 24 in rec.lines
        assert rec.lines[24].hits.for_tier("system") == 3
        assert 25 in rec.lines
        assert rec.lines[25].hits.for_tier("system") == 1

    def test_file_paths_are_resolved_and_exist(self, coverage_run):
        store, *_ = coverage_run
        for fr in store.files():
            assert fr.path.is_absolute(), f"Path not absolute: {fr.path}"
            assert fr.path.exists(), f"Path does not exist: {fr.path}"

    def test_overall_pct_within_bounds(self, coverage_run):
        store, *_ = coverage_run
        pct = store.overall_pct(tier="system")
        assert 0 < pct <= 100

    def test_overall_branch_pct_within_bounds(self, coverage_run):
        store, *_ = coverage_run
        pct = store.overall_branch_pct(tier="system", conservative=True)
        assert 0 < pct <= 100

    def test_spa_bundle_assets_copied(self, coverage_run):
        """SpaRenderer copies the built covapp bundle (index.html + dist/)
        to the report ROOT — unlike the retired HtmlRenderer, there is no
        ``static/`` subdirectory, and the bundle's hidden sourcemap must
        never be copied into an emitted report (see spa_renderer.py's
        ``_copy_bundle`` docstring)."""
        _, report_dir, *_ = coverage_run
        bundle_src = _webassets.COVAPP
        if bundle_src.exists():
            assert (report_dir / "index.html").is_file()
            assert (report_dir / "dist" / "covapp.js").is_file()
            assert not (report_dir / "static").exists(), (
                "SPA reports have no static/ dir — the Jinja lane's layout leaked in"
            )
            assert not list(report_dir.rglob("*.map")), "*.map must be excluded from the copy"


# ---------------------------------------------------------------------------
# Test Class 5: .gcda Fetch Structure
# ---------------------------------------------------------------------------

# Expected host layout from tests/_fixtures/lab_data/tech1/lab.jsonnet for lab "unix".
# Discovering the list from disk rather than calling all_hosts() keeps this
# test process free of otto.config singletons.
EXPECTED_HOST_IDS = {"test1", "test2", "test3"}


def _host_dirs(cov_dir: Path) -> list[Path]:
    """The ``cov/<host_id>/`` directories, sorted; dot entries are otto's own, not hosts."""
    return sorted(d for d in cov_dir.iterdir() if d.is_dir() and not d.name.startswith("."))


def _product_dirs(cov_dir: Path) -> list[Path]:
    """The ``cov/<host_id>/<product>/`` directories, sorted."""
    return [p for host_dir in _host_dirs(cov_dir) for p in sorted(host_dir.iterdir()) if p.is_dir()]


@pytest.mark.integration
@pytest.mark.xdist_group("coverage_e2e")
class TestGcdaFetchStructure:
    """Verify that the .gcda fetch creates the expected directory layout.

    The tree is two levels deep — ``cov/<host_id>/<product>/`` — because a
    host can carry more than one product and each one's counters have to stay
    separable all the way to the report.
    """

    def test_cov_directory_exists(self, coverage_run):
        *_, cov_dir = coverage_run
        assert cov_dir.is_dir(), f"cov/ directory not found at {cov_dir}"

    def test_every_host_has_subdirectory(self, coverage_run):
        *_, cov_dir = coverage_run
        actual_dirs = {d.name for d in _host_dirs(cov_dir)}
        assert actual_dirs == EXPECTED_HOST_IDS, (
            f"Expected host dirs {EXPECTED_HOST_IDS}, found {actual_dirs}"
        )

    def test_staging_does_not_outlive_collection(self, coverage_run):
        """The capture's ``.otto-stage`` scratch tree is gone once every product is done."""
        *_, cov_dir = coverage_run
        leftovers = sorted(p.name for p in cov_dir.iterdir() if p.name.startswith("."))
        assert leftovers == [".otto_cov_meta.json"], leftovers

    def test_every_host_has_one_product_dir(self, coverage_run):
        *_, cov_dir = coverage_run
        for host_dir in _host_dirs(cov_dir):
            products = sorted(p.name for p in host_dir.iterdir())
            assert products == [PRODUCT], f"{host_dir.name} staged {products}"

    def test_no_host_dir_holds_counters_directly(self, coverage_run):
        """The one-level tree is gone: nothing lands beside the product dirs.

        A ``.gcda`` (or a ``capture.json``) directly under a host dir is the
        pre-product layout, which the reporter refuses by name rather than
        misreading the host directory as a product.
        """
        *_, cov_dir = coverage_run
        for host_dir in _host_dirs(cov_dir):
            assert not list(host_dir.glob("*.gcda")), f"{host_dir} holds .gcda directly"
            assert not (host_dir / "capture.json").exists()

    def test_every_product_has_gcda_files(self, coverage_run):
        *_, cov_dir = coverage_run
        for product_dir in _product_dirs(cov_dir):
            gcda_files = list(product_dir.glob("*.gcda"))
            assert gcda_files, f"No .gcda files in {product_dir}"

    def test_gcda_files_are_nonempty(self, coverage_run):
        *_, cov_dir = coverage_run
        for product_dir in _product_dirs(cov_dir):
            for gcda in product_dir.glob("*.gcda"):
                assert gcda.stat().st_size > 0, f"{gcda} is empty"

    def test_gcda_file_count_per_product(self, coverage_run):
        """Each host's product should have exactly 2 .gcda (main.c + math_ops.c)."""
        *_, cov_dir = coverage_run
        for product_dir in _product_dirs(cov_dir):
            gcda_files = list(product_dir.glob("*.gcda"))
            assert len(gcda_files) == 2, (
                f"Expected 2 .gcda files in {product_dir.parent.name}/{product_dir.name}, "
                f"found {len(gcda_files)}: {[f.name for f in gcda_files]}"
            )

    def test_capture_names_its_product(self, coverage_run):
        """capture.json records which product it came from."""
        *_, cov_dir = coverage_run
        for product_dir in _product_dirs(cov_dir):
            capture = Capture.load(product_dir / "capture.json")
            assert capture.product == product_dir.name


# ---------------------------------------------------------------------------
# Test Class 6: Suite Runner Integration
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def auto_cov_run(tmp_path_factory, product_project):
    """Run ``otto test TestCoverageProduct`` as a subprocess — NO ``--cov``.

    Verifies the real ``otto test`` invocation path (``run_tests``),
    catching class-lifecycle issues (e.g. missing event loops in
    class-scoped fixtures) that direct-call e2e tests would miss. Pinned to
    the same xdist group as the rest of this file so it doesn't race on VMs.

    The absence of ``--cov`` is now load-bearing twice over: it is still the
    plain-``otto test`` path, and it is the auto-on case — the hosts carry an
    instrumented product and the project declares ``[coverage]``, so retrieval
    switches itself on. Returns ``(result, xdir)``.
    """
    tmp_dir = tmp_path_factory.mktemp("suite_runner")
    xdir = tmp_dir / "xdir"
    xdir.mkdir()

    result = run_otto(
        ["test", "TestCoverageProduct"],
        xdir=xdir,
        roots=product_project,
        lab=_LAB,
        timeout=PREPARATION_TIMEOUT,
    )
    return result, xdir


@pytest.fixture(scope="module")
def suite_run_exit_code(auto_cov_run):
    """The plain ``otto test`` run's CompletedProcess (see :func:`auto_cov_run`)."""
    result, _xdir = auto_cov_run
    return result


@pytest.mark.integration
@pytest.mark.xdist_group("coverage_e2e")
class TestSuiteRunnerIntegration:
    """Verify that TestCoverageProduct passes when run via ``otto test``.

    Mirrors the real ``otto test`` invocation path and catches
    class-lifecycle issues (e.g. missing event loops in class-scoped
    fixtures) that direct-call e2e tests would miss.
    """

    def test_suite_exits_successfully(self, suite_run_exit_code):
        assert suite_run_exit_code.returncode == 0, (
            f"otto test TestCoverageProduct exited with "
            f"{suite_run_exit_code.returncode}\n"
            f"--- stdout ---\n{suite_run_exit_code.stdout}\n"
            f"--- stderr ---\n{suite_run_exit_code.stderr}"
        )

    def test_fleet_run_leaves_no_side_effects_on_the_runner(self, suite_run_exit_code):
        """A real fleet deploy must never touch the machine otto runs ON.

        Regression guard for the fleet-contamination bug: injecting the
        built-in ``local`` host into ``lab.hosts`` silently enrolled the
        runner in ``all_hosts()``/``do_for_all_hosts()`` — the suite then
        installed the product onto the runner (sudo mkdir/rm -rf on the dev
        machine) and host-pinned coverage vanished into never-fetched local
        .gcda. A recurrence through ANY future path recreates these exact
        directories locally; their absence after a real ``otto test`` run is
        the contract.
        """
        assert suite_run_exit_code.returncode == 0
        for runner_path in ("/opt/coverage_product", "/var/coverage/product"):
            assert not Path(runner_path).exists(), (
                f"{runner_path} exists on the RUNNER after a fleet deploy — "
                f"a local/loopback host is participating in fleet operations again"
            )


@pytest.mark.integration
@pytest.mark.xdist_group("coverage_e2e")
class TestCoverageSwitchesItselfOn:
    """A plain ``otto test`` collects coverage when the fleet is instrumented.

    Nobody typed ``--cov``. The hosts carry an instrumented product and project1
    declares a ``[coverage]`` table, so retrieval is on — the whole point of
    the tri-state: ``--cov`` becomes a way to *force* a decision (and to fail
    loudly when it cannot be honoured), not the only way to get coverage.
    """

    def test_auto_run_produces_the_per_product_tree(self, auto_cov_run):
        result, xdir = auto_cov_run
        assert result.returncode == 0, result.stdout[-3000:]
        cov_dir = layout.cov_dir(_find_test_log_dir(xdir))
        assert cov_dir.is_dir(), (
            f"no cov/ dir after a plain `otto test` — retrieval did not switch "
            f"itself on\n{result.stdout[-3000:]}"
        )
        for host_id in EXPECTED_HOST_IDS:
            assert (cov_dir / host_id / PRODUCT / "capture.json").is_file(), (
                f"no capture for {PRODUCT} on {host_id} under {cov_dir}"
            )

    def test_auto_run_says_so_in_the_log(self, auto_cov_run):
        """The decision is announced, not silent — a run that starts fetching
        from every host without saying why is the surprise this line avoids."""
        _result, xdir = auto_cov_run
        console = (_find_test_log_dir(xdir) / "console.log").read_text()
        # Whitespace-collapsed: console.log is a faithful transcript, wrapping
        # and all, and the phrase must not have to survive a column count.
        assert "coverage retrieval on" in " ".join(console.split()), console[-3000:]


@pytest.fixture(scope="module")
def refusal(tmp_path_factory, product_project):
    """``otto --lab embedded test --cov`` from project1: a forced-on refusal.

    project1 declares its product only for the unix bed (``test[1-3]``), so the
    same project pointed at the ``embedded`` lab is a fleet otto has nothing to
    collect from. Returns ``(result, xdir)``. Nothing is contacted — the
    decision is taken before the first connection — so this costs no bed time.
    """
    tmp_dir = tmp_path_factory.mktemp("cov_refusal")
    xdir = tmp_dir / "xdir"
    xdir.mkdir()
    result = run_otto(
        ["test", "--cov", "TestCoverageProduct"],
        xdir=xdir,
        roots=product_project,
        lab="embedded",
        timeout=120,
    )
    return result, xdir


@pytest.mark.integration
@pytest.mark.xdist_group("coverage_e2e")
class TestForcedCovRefusesAnUninstrumentedFleet:
    """``--cov`` against a lab with no instrumented product refuses up front.

    Forced-on coverage is a request that must be answerable *now*: it fails
    before the suite runs rather than running everything and discarding the
    collection failure at the end.
    """

    def test_exits_non_zero_naming_the_reason(self, refusal):
        result, _xdir = refusal
        combined = result.stdout + result.stderr
        # Rich hard-wraps the error panel at the terminal width, so the message
        # arrives with newlines inside its sentences. Collapse whitespace before
        # matching: asserting on the wrapped form would pin the console width.
        flat = " ".join(combined.split())
        assert result.returncode != 0, f"--cov was honoured on an uninstrumented lab:\n{combined}"
        assert "no products on any coverage host" in flat, combined[-3000:]
        assert "coverage cannot be collected" in flat, combined[-3000:]
        assert "Traceback" not in combined, f"user saw a traceback:\n{combined}"

    def test_creates_no_cov_dir(self, refusal):
        """The refusal precedes every side effect — no staging root is made."""
        _result, xdir = refusal
        staged = [p for p in xdir.rglob("cov") if p.is_dir()]
        assert not staged, f"a refused --cov run still created {staged}"


@pytest.fixture(scope="module")
def polluted_run(tmp_path_factory):
    """One collect-then-rebuild cycle shared by the polluted-tree tests.

    Runs ``otto test --cov`` against the current build, then forces a full
    product rebuild so the tree's fresh .gcno stamps no longer match the
    fetched .gcda. Returns ``(project, xdir, log_dir)``.

    The project is a copy of project1 that only these tests use: the run
    deploys the copy's build (the suite finds the tree beside itself), and the
    reports below run in the copy, so the rebuilt tree is the one otto pairs
    the counters against (the ``[[products]]`` entry is relative to the
    project root). No other test, on this worker or another, reads a tree
    that was cleaned under it or deploys the rebuilt product (#1924).
    """
    tmp_dir = tmp_path_factory.mktemp("polluted_tree")
    project = _built_project(tmp_dir / "project1")
    xdir = tmp_dir / "xdir"
    xdir.mkdir()

    _run_otto(
        ["test", "--cov", "TestCoverageProduct"],
        project=project,
        xdir=xdir,
        timeout=PREPARATION_TIMEOUT,
    )
    log_dir = _find_test_log_dir(xdir)

    make_product(project, "clean", "all")
    return project, xdir, log_dir


@pytest.mark.integration
@pytest.mark.xdist_group("coverage_e2e")
class TestPollutedBuildTree:
    """Rebuilding the product between the test run and the report — the
    classic polluted-tree hazard.

    Coverage data (.gcda) embeds a build stamp that must match the build
    tree's .gcno notes files, so raw counters cannot be paired after a
    rebuild. A captured run dir is immune: its per-product ``capture.json``
    anchors the hits at collection time, so the report never touches the
    polluted tree. A product dir not yet captured is paired at report time
    against the rebuilt tree, and must fail with a helpful error naming the
    likely cause and the remedy — never a traceback, never silent zeros.
    """

    def test_report_after_rebuild_succeeds_from_captures(
        self, polluted_run: tuple[Path, Path, Path], tmp_path: Path
    ) -> None:
        project, xdir, log_dir = polluted_run
        report_dir = tmp_path / "report"

        result = _run_otto(
            ["cov", "report", str(log_dir), "--dir", str(report_dir)],
            project=project,
            xdir=xdir,
            timeout=120,
        )

        assert (report_dir / "index.html").is_file()
        assert "Traceback" not in result.stdout + result.stderr

    def test_report_after_rebuild_fails_helpfully_without_captures(
        self, polluted_run: tuple[Path, Path, Path], tmp_path: Path
    ) -> None:
        project, xdir, log_dir = polluted_run

        # Emulate a run dir whose products are not yet captured: same fetched
        # .gcda, no capture.json, so the report captures them against the
        # rebuilt tree. Work on a copy so the capture-bearing sibling test
        # stays intact.
        legacy_dir = tmp_path / log_dir.name
        shutil.copytree(log_dir, legacy_dir)
        for capture in legacy_dir.glob("cov/*/*/capture.json"):
            capture.unlink()

        result = run_otto(
            ["cov", "report", str(legacy_dir), "--dir", str(tmp_path / "report")],
            xdir=xdir,
            roots=project,
            lab=_LAB,
            timeout=120,
        )
        combined = result.stdout + result.stderr
        # Rich wraps the warning at the console width; match on flattened text.
        flat = " ".join(combined.split())
        assert result.returncode == 1, f"expected exit 1, got {result.returncode}:\n{combined}"
        assert "Traceback" not in combined, f"user saw a traceback:\n{combined}"
        assert "failed to capture" in flat, combined[-3000:]
        assert "rebuilt" in flat, combined[-3000:]  # the likely cause...
        assert "otto test --cov" in flat, combined[-3000:]  # ...and the remedy


# ---------------------------------------------------------------------------
# Cleanup owns the coverage data (#777)
# ---------------------------------------------------------------------------

# project1's declared `cov_dir` for PRODUCT, on every EXPECTED_HOST_IDS host.
PRODUCT_COV_DIR = "/var/coverage/product"


@pytest.mark.integration
@pytest.mark.xdist_group("coverage_e2e")
class TestCleanupRemovesCoverage:
    """``otto run cleanup`` removes the coverage data under each product's ``cov_dir``.

    Its cleanup uninstalls the product and sweeps the ``cov_dir`` that
    ``coverage_run``'s install made; a later run here installs again. All
    preconditions on every host first, then ONE fleet-wide cleanup, then all
    postconditions: a per-host loop that cleaned inside the loop would let
    host 1's fleet-wide cleanup satisfy host 2's postcondition unchecked. The
    cleanup leaves the lab's tunnels and impairments to the other groups
    using them.

    The fetch already took the counters, and a flat ``cov_dir`` left empty is
    clean by the spec, so the precondition plants what gcov leaves under a
    prefix: a counter in a subdirectory, and an empty subdirectory. The
    ``cov_dir`` itself sits under a root-owned parent the session user cannot
    write, so cleanup may keep it, empty; that is clean too (spec ruling I1).

    ``is-clean`` also asks whether the staged product file
    (``/opt/coverage_product/product``, declared ``stage_dir``) is gone, but
    here the answer comes from the suite's own teardown, which ``rm -rf``s
    ``/opt/coverage_product`` before this class runs: the path is already
    absent, so cleanup's removal of a staged file is not exercised by this test
    (``TestCleanupRemovesTheStagedFile`` is).
    """

    def test_cleanup_removes_every_cov_dir_and_the_host_is_clean(
        self, coverage_run, product_project, tmp_path
    ):
        xdir = tmp_path / "xdir"
        xdir.mkdir()
        planted = f"{PRODUCT_COV_DIR}/otto-bed-777"
        plant = f"mkdir -p {planted}/counters {planted}/empty && touch {planted}/counters/x.gcda"
        swept = (
            f"test ! -e {planted} && "
            f'{{ test ! -e {PRODUCT_COV_DIR} || test -z "$(ls -A {PRODUCT_COV_DIR})"; }}'
        )

        def otto(argv: list[str], timeout: int = 300) -> subprocess.CompletedProcess[str]:
            return run_otto(argv, xdir=xdir, roots=product_project, lab=_LAB, timeout=timeout)

        def said(result: subprocess.CompletedProcess[str]) -> str:
            return f"exited {result.returncode}\n{result.stdout}\n{result.stderr}"

        hosts = sorted(EXPECTED_HOST_IDS)
        for host in hosts:
            seeded = otto(["host", host, "exec", plant])
            assert seeded.returncode == 0, f"{host}: {said(seeded)}"
            dirty = otto(["host", host, "coverage-dirs-clean"])
            assert dirty.returncode == 1, f"{host}: {said(dirty)}"

        cleanup = otto(list(SHARED_BED_CLEANUP), timeout=900)
        assert cleanup.returncode == 0, said(cleanup)

        for host in hosts:
            gone = otto(["host", host, "exec", swept])
            assert gone.returncode == 0, f"{host}: {said(gone)}"
            clean = otto(["host", host, "is-clean"])
            assert clean.returncode == 0, f"{host}: {said(clean)}"
            assert "True" in clean.stdout, f"{host}: {said(clean)}"


# ---------------------------------------------------------------------------
# Cleanup owns the files otto staged (#837)
# ---------------------------------------------------------------------------

# A product that is only a staged file: no `uninstall`, so nothing but cleanup
# can remove it. The stage directory sits under /tmp, whose parent the session
# user may write, so the empty directory can go too (a directory under a
# root-owned parent such as /opt is kept, and that is not a failure).
STAGED_PARENT = "/tmp/otto-staged-837"
STAGED_DIR = f"{STAGED_PARENT}/stage"
STAGED_FILE = f"{STAGED_DIR}/staged-837.txt"
STAGED_HOST = "test1"


_STAGED_SETTINGS = f"""\
[project]
lab_patterns = [".*"]

{tech1_lab_source()}
[[products]]
name = "staged-837"
kind = "shell"
artifact = "staged-837.txt"
stage_dir = "{STAGED_DIR}"
match = {{ id = "{STAGED_HOST}" }}
"""


@pytest.mark.integration
@pytest.mark.xdist_group("coverage_e2e")
class TestCleanupRemovesTheStagedFile:
    """``uninstall`` leaves a staged shell artifact; ``cleanup`` removes it and its empty directory.

    The product declares no ``uninstall``, so nothing the user wrote can delete
    the file: it is present after ``uninstall`` and gone after ``cleanup``, with
    the declared stage directory it was alone in. ``staged-files-absent`` is the
    host's own question, and agrees at each point. Only ``test1`` is touched.
    """

    def test_uninstall_leaves_the_file_and_cleanup_removes_it_and_the_directory(self, tmp_path):
        project = make_project(
            tmp_path / "staged837",
            name="staged837",
            version="0.1.0",
            extra=_STAGED_SETTINGS,
            custom_hosts=True,
            files={"staged-837.txt": "staged by otto\n"},
            known_hosts=tmp_path / "known_hosts",
        )
        xdir = tmp_path / "xdir"
        xdir.mkdir()

        def otto(argv: list[str], timeout: int = 300) -> subprocess.CompletedProcess[str]:
            return run_otto(argv, xdir=xdir, roots=project, lab=_LAB, timeout=timeout)

        def said(result: subprocess.CompletedProcess[str]) -> str:
            return f"exited {result.returncode}\n{result.stdout}\n{result.stderr}"

        def on_host(command: str) -> subprocess.CompletedProcess[str]:
            return otto(["host", STAGED_HOST, "exec", command])

        try:
            assert on_host(f"rm -rf {STAGED_PARENT}").returncode == 0

            staged = otto(["host", STAGED_HOST, "stage"])
            assert staged.returncode == 0, said(staged)
            uninstalled = otto(["host", STAGED_HOST, "uninstall"])
            assert uninstalled.returncode == 0, said(uninstalled)

            present = on_host(f"test -f {STAGED_FILE}")
            assert present.returncode == 0, f"uninstall removed the staged file: {said(present)}"
            dirty = otto(["host", STAGED_HOST, "staged-files-absent"])
            assert dirty.returncode == 1, said(dirty)
            unclean = otto(["host", STAGED_HOST, "is-clean"])
            assert unclean.returncode == 1, said(unclean)

            cleaned = otto(["host", STAGED_HOST, "cleanup"], timeout=600)
            assert cleaned.returncode == 0, said(cleaned)

            gone = on_host(f"test ! -e {STAGED_FILE} && test ! -e {STAGED_DIR}")
            assert gone.returncode == 0, f"cleanup left the file or its directory: {said(gone)}"
            parent = on_host(f"test -d {STAGED_PARENT}")
            assert parent.returncode == 0, (
                f"cleanup removed a parent it did not create: {said(parent)}"
            )
            absent = otto(["host", STAGED_HOST, "staged-files-absent"])
            assert absent.returncode == 0, said(absent)
            assert "True" in absent.stdout, said(absent)
            clean = otto(["host", STAGED_HOST, "is-clean"])
            assert clean.returncode == 0, said(clean)
        finally:
            on_host(f"rm -rf {STAGED_PARENT}")
