"""The kmodcov compatibility matrix's two axes, derived from the tree where they can be.

``schemas/kmodcov_matrix.json`` is a ``{surface} x {profile}`` grid, a sibling
of ``schemas/support_matrix.json`` with the same three rules and none of its
code (spec 2026-09-18, kmodcov compatibility matrix, §3): only a run writes a
verdict, every verdict carries its provenance, a lost verdict stops the
release.

``surfaces``
    The kmodcov contracts: every test under ``tests/e2e/cov/test_kmodcov_*.py``
    that takes the ``built_with``, ``coverage_run`` or ``kernel_build``
    fixture. The id and title of a row are labels and are written down in
    :data:`SURFACES`; :func:`discover_contracts` walks the tree and
    ``tests/unit/test_kmodcov_matrix.py`` asserts the two sets are equal both
    ways, so a contract added, renamed or deleted fails loudly instead of
    silently losing or gaining a row.

``profiles``
    The compilers and kernels the lane measures: the Makefile's default
    KMODCOV_TOOLCHAINS (read, not copied — bed_profile_ids), one column each,
    in the bed venue; and its default KMODCOV_KERNELS (build_profile_ids), one
    column each, in the build venue — x86_64-cross first, the 6.8 source
    tree built on the host, then each provisioned kernel built in an image
    of its own era; then one ``guest`` column per QEMU guest of
    ``scripts/kmodcov_guests/recipe.json`` and build route (gcc 4.7 with
    kbuild, clang 21 without). Each column says what its cells prove:
    ``loaded`` (bed, guest) or ``compiled`` (build). A column id is the
    NAME the lane selects by, so the ``clang`` column keeps its id when the
    VM's clang changes; the measured full version is provenance on the cell.

A row and a column meet only in the same venue, so the grid holds each
venue's rows by that venue's columns, and nothing else.

REGENERATING THE AXES, when a contract or the Makefile default changes::

    PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -c "
    from tests._fixtures.kmodcov_matrix import rewrite_matrix_axes
    print(rewrite_matrix_axes())"

That rewrite adds and removes CELLS; it never touches a verdict an existing
cell carries.
"""

import ast
import json
import re
from dataclasses import dataclass
from pathlib import Path

from jsonschema import Draft202012Validator

from tests._fixtures import kmodcov_guests
from tests._fixtures.kmodcov_guests import kernel_entry, word_of
from tests._fixtures.paths import CHECKOUT_ROOT

SCHEMA_PATH = CHECKOUT_ROOT / "schemas" / "kmodcov-matrix.schema.json"
MATRIX_PATH = CHECKOUT_ROOT / "schemas" / "kmodcov_matrix.json"
PAGE_PATH = CHECKOUT_ROOT / "docs" / "cli" / "cov" / "instrumenting" / "kmodcov-matrix.md"
MAKEFILE_PATH = CHECKOUT_ROOT / "Makefile"
RECIPE_PATH = CHECKOUT_ROOT / kmodcov_guests.RECIPE_IN_CHECKOUT
KMODCOV_TESTS = sorted((CHECKOUT_ROOT / "tests" / "e2e" / "cov").glob("test_kmodcov_*.py"))

FORMAT = 1
BED = "bed"
BUILD = "build"
GUEST = "guest"
LOADED = "loaded"
COMPILED = "compiled"
PROOF_OF_VENUE = {BED: LOADED, GUEST: LOADED, BUILD: COMPILED}
"""What a column's cells can prove, by venue: a bed or a guest loads the module on a
booted kernel; a build only compiles it. Fixed by the venue, never by a record."""
CROSS_PROFILE = "x86_64-cross"
MEASURED_OK = "measured-ok"
MEASURED_BROKEN = "measured-broken"
UNTESTED_STATUS = "untested"
STATUSES = (MEASURED_OK, MEASURED_BROKEN, UNTESTED_STATUS)

#: The fixtures a test takes to be a contract, and the venue each one measures in.
CONTRACT_FIXTURES = {
    "built_with": BED,
    "coverage_run": BED,
    "kernel_build": BUILD,
    "kmodcov_guest": GUEST,
}

#: The two ways a guest cell is built: gcc 4.7 through kbuild, clang 21 without it.
GUEST_ROUTES = (("gcc", "gcc 4.7.3", "kbuild"), ("clang", "clang 21.1.8", "nokbuild"))
#: How otto reaches every guest: its lab entry's login terminals.
GUEST_ACCESS = ("telnet", "ssh")
#: Guest-id prefixes whose measured-ok cells stand only on the column's attribution note.
ATTRIBUTION_REQUIRED = {"kg2616-": "FINDINGS-5"}

_BED_MODULE = "tests/e2e/cov/test_kmodcov_toolchains_e2e.py"
_BUILD_MODULE = "tests/e2e/cov/test_kmodcov_kernel_builds.py"
_GUEST_MODULE = "tests/e2e/cov/test_kmodcov_conformance_e2e.py"


@dataclass(frozen=True)
class Surface:
    """One kmodcov contract, as a matrix row."""

    id: str
    title: str
    venue: str
    contract: str
    """The test's nodeid without its ``[compiler]`` parametrization."""
    control: bool = False
    """Whether this row is the column's positive control (one bed row is)."""


SURFACES: "tuple[Surface, ...]" = (
    Surface(
        "build-names-compiler",
        "build: both modules name the requested compiler",
        BED,
        f"{_BED_MODULE}::TestBuild::test_both_modules_name_the_requested_compiler",
    ),
    Surface(
        "build-init-array-bracket",
        "build: the .init_array is bracketed by the sentinels",
        BED,
        f"{_BED_MODULE}::TestBuild::test_the_init_array_is_bracketed_by_the_sentinels",
    ),
    Surface(
        "refuses-other-compiler",
        "control: a demo from another compiler is refused at load",
        BED,
        f"{_BED_MODULE}::TestBuild::test_a_demo_from_another_compiler_is_refused_at_load",
        control=True,
    ),
    Surface(
        "fetch-only-the-demo",
        "coverage: only the demo is fetched from the two hosts",
        BED,
        f"{_BED_MODULE}::TestCoverage::test_only_the_demo_is_fetched_from_the_two_hosts",
    ),
    Surface(
        "three-gcda-per-host",
        "coverage: three .gcda per host",
        BED,
        f"{_BED_MODULE}::TestCoverage::test_three_gcda_per_host",
    ),
    Surface(
        "library-loaded-on-demand",
        "coverage: the run log says the library was loaded for the demo",
        BED,
        f"{_BED_MODULE}::TestCoverage::test_the_run_log_says_the_library_was_loaded_for_the_demo",
    ),
    Surface(
        "store-three-demo-files",
        "coverage: the store has the three demo files",
        BED,
        f"{_BED_MODULE}::TestCoverage::test_store_has_the_three_demo_files",
    ),
    Surface(
        "policy-hits",
        "coverage: policy paths have the expected hits",
        BED,
        f"{_BED_MODULE}::TestCoverage::test_policy_paths_have_the_expected_hits",
    ),
    Surface(
        "parse-hits",
        "coverage: parse hits",
        BED,
        f"{_BED_MODULE}::TestCoverage::test_parse_hits",
    ),
    Surface(
        "exit-routine-once-per-host",
        "coverage: exit-routine lines are hit once per host",
        BED,
        f"{_BED_MODULE}::TestCoverage::test_exit_routine_lines_are_hit_once_per_host",
    ),
    Surface(
        "policy-branches",
        "coverage: branches are recorded for the policy switch",
        BED,
        f"{_BED_MODULE}::TestCoverage::test_branches_are_recorded_for_the_policy_switch",
    ),
    Surface(
        "mid-dump-no-double-count",
        "coverage: the mid-suite dump does not double count",
        BED,
        f"{_BED_MODULE}::TestCoverage::test_the_mid_suite_dump_does_not_double_count",
    ),
    Surface(
        "build-release",
        "build: both modules carry the tree's release",
        BUILD,
        f"{_BUILD_MODULE}::test_both_modules_carry_the_trees_release",
    ),
    Surface(
        "build-target-isa",
        "build: both modules are objects for the column's ISA",
        BUILD,
        f"{_BUILD_MODULE}::test_both_modules_are_objects_for_the_columns_isa",
    ),
    Surface(
        "build-compiler",
        "build: the column's compiler built them",
        BUILD,
        f"{_BUILD_MODULE}::test_the_columns_compiler_built_them",
    ),
    Surface(
        "build-instrumented-bracketed",
        "build: the demo is instrumented and bracketed",
        BUILD,
        f"{_BUILD_MODULE}::test_the_demo_is_instrumented_and_bracketed",
    ),
    Surface(
        "build-fixture-untouched",
        "build: the in-place fixture build was not touched",
        BUILD,
        f"{_BUILD_MODULE}::test_the_in_place_fixture_build_was_not_touched",
    ),
    Surface(
        "build-linked-against-library",
        "build: the demo linked against the library",
        BUILD,
        f"{_BUILD_MODULE}::test_the_demo_linked_against_the_library",
    ),
    Surface(
        "build-gcc-layout-assertions",
        "build: the gcc layout assertions hold",
        BUILD,
        f"{_BUILD_MODULE}::test_the_gcc_layout_assertions_hold",
    ),
    Surface(
        "build-library-warning-free",
        "build: the library compiled without a warning of its own",
        BUILD,
        f"{_BUILD_MODULE}::test_the_library_compiled_without_a_warning_of_its_own",
    ),
    Surface(
        "build-clang-backend-compiles",
        "build: the clang backend's unit compiles with the column's gcc",
        BUILD,
        f"{_BUILD_MODULE}::test_the_clang_backends_unit_compiles_with_the_columns_gcc",
    ),
    Surface(
        "build-ctors-convention-bracketed",
        "build: a .ctors-convention demo is bracketed too",
        BUILD,
        f"{_BUILD_MODULE}::test_a_ctors_convention_demo_is_bracketed_too",
    ),
    Surface(
        "build-no-debugfs-symbol",
        "build: the library references no debugfs symbol",
        BUILD,
        f"{_BUILD_MODULE}::test_the_library_references_no_debugfs_symbol",
    ),
    Surface(
        "guest-library-version",
        "guest: the library loads with the version and interface of its build",
        GUEST,
        f"{_GUEST_MODULE}::test_library_loads_with_the_version_and_interface_of_its_build",
    ),
    Surface(
        "guest-control-file-modes",
        "guest: the consumer's control files have the documented modes",
        GUEST,
        f"{_GUEST_MODULE}::test_consumer_control_files_have_documented_modes",
    ),
    Surface(
        "guest-dump-one-file-per-unit",
        "guest: a dump writes one file per unit with exact counts",
        GUEST,
        f"{_GUEST_MODULE}::test_exercise_then_dump_writes_one_file_per_unit_with_exact_counts",
    ),
    Surface(
        "guest-reset-zeroes",
        "guest: reset zeroes, then the counts are exact",
        GUEST,
        f"{_GUEST_MODULE}::test_reset_zeroes_then_counts_are_exact",
    ),
    Surface(
        "guest-no-double-count",
        "guest: a mid-run dump and the unload dump do not double count",
        GUEST,
        f"{_GUEST_MODULE}::test_mid_run_dump_then_unload_dump_does_not_double_count",
    ),
    Surface(
        "guest-unload-writes",
        "guest: unloading writes the counters and leaves nothing loaded",
        GUEST,
        f"{_GUEST_MODULE}::test_unload_writes_counters_and_leaves_nothing",
    ),
    Surface(
        "guest-library-held",
        "guest: the library does not unload while a consumer holds it",
        GUEST,
        f"{_GUEST_MODULE}::test_library_cannot_unload_while_a_consumer_holds_it",
    ),
    Surface(
        "guest-loads-sum",
        "guest: loading again sums with the earlier capture",
        GUEST,
        f"{_GUEST_MODULE}::test_loading_again_sums_with_the_earlier_capture",
    ),
    Surface(
        "guest-two-consumers",
        "guest: two consumers keep independent counts",
        GUEST,
        f"{_GUEST_MODULE}::test_two_consumers_keep_independent_counts",
    ),
    Surface(
        "guest-other-family-refused",
        "guest: a consumer of the other compiler family is refused",
        GUEST,
        f"{_GUEST_MODULE}::test_a_consumer_from_the_other_compiler_family_is_refused",
    ),
    Surface(
        "guest-unwritable-cov-dir",
        "guest: an unwritable cov_dir fails the dump and leaves the modules working",
        GUEST,
        f"{_GUEST_MODULE}::test_an_unwritable_cov_dir_reports_and_leaves_modules_working",
    ),
    Surface(
        "guest-no-debugfs",
        "guest: debugfs is not mounted while the module method runs",
        GUEST,
        f"{_GUEST_MODULE}::test_debugfs_is_not_mounted_during_module_method_tests",
    ),
    Surface(
        "guest-otto-test-cov",
        "guest: otto test --cov reports exact hits end to end",
        GUEST,
        f"{_GUEST_MODULE}::test_otto_test_cov_end_to_end_report_has_exact_hits",
    ),
)

CONTROL_SURFACE = next(s for s in SURFACES if s.control)

RENAMED_ROWS = {
    "cross-release": "build-release",
    "cross-x86_64-objects": "build-target-isa",
    "cross-compiler-built": "build-compiler",
    "cross-instrumented-bracketed": "build-instrumented-bracketed",
    "cross-fixture-untouched": "build-fixture-untouched",
    "cross-linked-against-library": "build-linked-against-library",
}
"""Row ids the build venue used while it had one column, mapped to their ids now.

Applied by :func:`build_matrix` to whatever artifact it is given, so the
``x86_64-cross`` verdicts and their provenance travelled to the new ids
with nothing lost, even transiently; on the rewritten artifact it is a
no-op, which is what keeps ``build_matrix(committed) == committed``.
"""


def surface_for(contract: str) -> "Surface | None":
    """The row *contract* is, or None when the table does not name it."""
    return next((s for s in SURFACES if s.contract == contract), None)


@dataclass(frozen=True)
class Profile:
    """One compiler, as a matrix column."""

    id: str
    title: str
    venue: str
    guest: "str | None" = None
    word: "int | None" = None
    compiler: "str | None" = None
    route: "str | None" = None
    checks: "tuple[str, ...]" = ()

    def as_json(self, existing: "dict | None" = None) -> dict:
        """The artifact's form of this column; a guest keeps an attribution note it carries."""
        doc: dict = {"id": self.id, "title": self.title, "venue": self.venue}
        doc["proof"] = PROOF_OF_VENUE[self.venue]
        if self.venue == GUEST:
            doc.update(
                guest=self.guest,
                word=self.word,
                compiler=self.compiler,
                route=self.route,
                checks=list(self.checks),
                access=list(GUEST_ACCESS),
            )
            if existing and "attribution" in existing:
                doc["attribution"] = existing["attribution"]
        return doc


def required_attribution(profile_id: str) -> "str | None":
    """The attribution note a guest column's measured-ok cells need, or None."""
    return next((n for pre, n in ATTRIBUTION_REQUIRED.items() if profile_id.startswith(pre)), None)


def guest_profiles() -> "list[Profile]":
    """One column per published guest and build route, in the guest recipe's order."""
    recipe = kmodcov_guests.load_guest_recipe()
    return [
        Profile(
            f"{guest}-{name}",
            f"{guest} {compiler} ({route})",
            GUEST,
            guest=guest,
            word=int(word_of(guest, recipe)),
            compiler=compiler,
            route=route,
            checks=tuple(kernel_entry(recipe, guest)["checks"]),
        )
        for guest in kmodcov_guests.published_guests()
        for name, compiler, route in GUEST_ROUTES
    ]


def _makefile_default(variable: str) -> "list[str]":
    text = MAKEFILE_PATH.read_text(encoding="utf-8")
    m = re.search(rf"^{variable} \?= (.+)$", text, re.MULTILINE)
    if not m:
        raise RuntimeError(f"{MAKEFILE_PATH} declares no `{variable} ?= …` line")
    return [name.strip() for name in m.group(1).split(",") if name.strip()]


def bed_profile_ids() -> "list[str]":
    """The Makefile's default ``KMODCOV_TOOLCHAINS``, read off the file."""
    return _makefile_default("KMODCOV_TOOLCHAINS")


def build_profile_ids() -> "list[str]":
    """The Makefile's default ``KMODCOV_KERNELS``, read off the file; ``x86_64-cross`` leads."""
    return _makefile_default("KMODCOV_KERNELS")


def _build_title(kernel_id: str) -> str:
    return "x86_64 cross build" if kernel_id == CROSS_PROFILE else f"kernel {kernel_id}"


def profiles() -> "list[Profile]":
    """Every matrix column: the Makefile's bed toolchains, its build kernels, then the guests."""
    return [
        *(Profile(n, n, BED) for n in bed_profile_ids()),
        *(Profile(k, _build_title(k), BUILD) for k in build_profile_ids()),
        *guest_profiles(),
    ]


def _fixtures_of(node: "ast.FunctionDef | ast.AsyncFunctionDef") -> "set[str]":
    args = node.args
    return {a.arg for a in [*args.posonlyargs, *args.args, *args.kwonlyargs]}


def _walk(path: Path):
    """Every ``test*`` function *path* defines, as ``(nodeid, node)``, classes included."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    rel = path.relative_to(CHECKOUT_ROOT).as_posix()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
            "test"
        ):
            yield f"{rel}::{node.name}", node
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            for inner in node.body:
                if isinstance(
                    inner, (ast.FunctionDef, ast.AsyncFunctionDef)
                ) and inner.name.startswith("test"):
                    yield f"{rel}::{node.name}::{inner.name}", inner


def discover_contracts() -> "list[str]":
    """Every kmodcov contract the tree declares now: file order, then source order."""
    return [
        nodeid
        for path in KMODCOV_TESTS
        for nodeid, node in _walk(path)
        if _fixtures_of(node) & CONTRACT_FIXTURES.keys()
    ]


def venue_of_contract(contract: str) -> "str | None":
    """The venue a contract measures in, from the fixture it takes; None when it takes none."""
    for path in KMODCOV_TESTS:
        for nodeid, node in _walk(path):
            if nodeid == contract:
                taken = _fixtures_of(node) & CONTRACT_FIXTURES.keys()
                return CONTRACT_FIXTURES[min(taken)] if taken else None
    return None


UNTESTED: "dict[str, str]" = {"status": UNTESTED_STATUS}


def build_matrix(existing: "dict | None" = None) -> dict:
    """The artifact for the tree as it stands, keeping *existing* verdicts.

    Cells the tree still declares keep whatever verdict they carry; cells it
    no longer declares are dropped and new ones start :data:`UNTESTED`. This
    function NEVER writes a ``measured-*`` verdict of its own -- that is
    reserved for the collator (spec 2026-09-18 §3). A row named in
    RENAMED_ROWS is carried under its new id, its cells' nodeid rewritten to
    the new contract.
    """
    contract_of_id = {s.id: s.contract for s in SURFACES}
    old: dict[str, dict] = {}
    for row_id, row in (existing or {}).get("cells", {}).items():
        new_id = RENAMED_ROWS.get(row_id, row_id)
        carried = {}
        for profile_id, raw_cell in row.items():
            cell = dict(raw_cell)
            if row_id != new_id and "nodeid" in cell and new_id in contract_of_id:
                cell["nodeid"] = contract_of_id[new_id]
            carried[profile_id] = cell
        old.setdefault(new_id, {}).update(carried)
    cols = profiles()
    old_profiles = {p["id"]: p for p in (existing or {}).get("profiles", [])}
    return {
        "$schema": "./kmodcov-matrix.schema.json",
        "format": FORMAT,
        "surfaces": [
            {
                "id": s.id,
                "title": s.title,
                "venue": s.venue,
                "contract": s.contract,
                "control": s.control,
            }
            for s in SURFACES
        ],
        "profiles": [p.as_json(old_profiles.get(p.id)) for p in cols],
        "cells": {
            s.id: {
                p.id: dict(old.get(s.id, {}).get(p.id, UNTESTED))
                for p in cols
                if p.venue == s.venue
            }
            for s in SURFACES
        },
    }


def rewrite_matrix_axes() -> str:
    """Re-derive :data:`MATRIX_PATH`'s axes in place; report what moved."""
    existing = json.loads(MATRIX_PATH.read_text(encoding="utf-8")) if MATRIX_PATH.exists() else None
    rebuilt = build_matrix(existing)
    MATRIX_PATH.write_text(json.dumps(rebuilt, indent=2) + "\n", encoding="utf-8")
    was = {(s, p) for s, row in (existing or {}).get("cells", {}).items() for p in row}
    now = {(s, p) for s, row in rebuilt["cells"].items() for p in row}
    return f"{MATRIX_PATH}: {len(now)} cells (+{len(now - was)} added, -{len(was - now)} removed)"


def load_matrix() -> dict:
    """The committed artifact at :data:`MATRIX_PATH`, as-is."""
    return json.loads(MATRIX_PATH.read_text(encoding="utf-8"))


def validation_errors(matrix: dict) -> "list[str]":
    """Every schema message *matrix* raises, in path order."""
    validator = Draft202012Validator(json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))
    return [
        f"{'/'.join(str(p) for p in e.absolute_path) or '<root>'}: {e.message}"
        for e in sorted(
            validator.iter_errors(matrix), key=lambda e: list(map(str, e.absolute_path))
        )
    ]


def axes_mismatch(matrix: dict) -> "list[str]":
    """Every way *matrix*'s axes disagree with the tree's (rows) and the Makefile's (columns)."""
    problems: "list[str]" = []
    # The TITLE is compared too: it is the row label the page renders from the
    # artifact, so a title left behind when the table's moved on is a caption
    # that describes a contract the row no longer holds.
    want_rows = [(s.id, s.title, s.contract, s.venue, s.control) for s in SURFACES]
    have_rows = [
        (s["id"], s["title"], s["contract"], s["venue"], s["control"]) for s in matrix["surfaces"]
    ]
    if have_rows != want_rows:
        problems.append(f"surfaces differ from the table: {have_rows} != {want_rows}")
    declared = set(discover_contracts())
    tabled = {s.contract for s in SURFACES}
    for extra in sorted(declared - tabled):
        problems.append(f"the tree declares {extra}, which the surface table does not name")
    for gone in sorted(tabled - declared):
        problems.append(f"the surface table names {gone}, which the tree no longer declares")
    want_cols = [(p.id, p.venue) for p in profiles()]
    have_cols = [(p["id"], p["venue"]) for p in matrix["profiles"]]
    for p in matrix["profiles"]:
        if p.get("proof") != PROOF_OF_VENUE.get(p["venue"]):
            problems.append(f"profile {p['id']}: proof {p.get('proof')!r} is not its venue's")
    if have_cols != want_cols:
        problems.append(f"profiles differ from the Makefile default: {have_cols} != {want_cols}")
    return problems
