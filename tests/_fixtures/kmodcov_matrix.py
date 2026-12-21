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
    of its own era; then one ``guest`` column per published plain image of
    ``scripts/kmodcov_guests/recipe.json`` and build route (the guest's era gcc
    with kbuild, clang 21 without), and after them the debug bases' guest
    columns, which the lane no longer runs (``"lane": "retired"``), listed in
    ``kmodcov_retired_profiles.json`` and never derived from what is published:
    their conformance results stay as measured, with their dates, and the collator
    takes no new record for them; then one ``roundtrip`` column per published
    debug base, its round trip under the kernel's checks with its era gcc; then
    one ``methods`` column per published kernel-gcov twin, where the module
    method and the kernel's own gcov are compared. Each column says what its
    cells prove: ``loaded`` (bed, guest, roundtrip, methods) or ``compiled``
    (build). A column id is the
    NAME the lane selects by, so the ``clang`` column keeps its id when the
    VM's clang changes; the measured full version is provenance on the cell.

A row and a column meet only in the same venue, so the grid holds each
venue's rows by that venue's columns, and nothing else; a row marked
``live_only`` (the version controls) skips the retired columns, which never ran it.

REGENERATING THE AXES, when a contract or the Makefile default changes::

    PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -c "
    from tests._fixtures.kmodcov_matrix import rewrite_matrix_axes
    print(rewrite_matrix_axes())"

That rewrite adds and removes CELLS; it never touches a verdict an existing
cell carries. It refuses a matrix holding a column that is neither live nor
retired: take the column out of the artifact on purpose, or, for a guest column
whose results should stay, record it in ``kmodcov_retired_profiles.json``.

A test renamed in place needs only its row's contract changed and that rewrite.
The row id is what a verdict belongs to, so a live cell keeps its verdict, date
and versions and takes the row's nodeid, and every live bed cell takes the
control row's. A retired cell keeps the nodeid that was run, as the retired data
records it. A test that now proves something else is a new row, with a new id.
"""

import ast
import datetime as dt
import json
import re
from dataclasses import dataclass
from pathlib import Path

from jsonschema import Draft202012Validator

from tests._fixtures import kmodcov_guests
from tests._fixtures.kmodcov_guests import kernel_entry, release_of, word_of
from tests._fixtures.kmodcov_routes import (
    ROUTES,
    conformance_guests,
    method_guests,
    round_trip_guests,
    route_support,
)
from tests._fixtures.kmodcov_toolchain import guest_toolchain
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
METHODS = "methods"
ROUNDTRIP = "roundtrip"
LOADED = "loaded"
COMPILED = "compiled"
PROOF_OF_VENUE = {BED: LOADED, GUEST: LOADED, ROUNDTRIP: LOADED, METHODS: LOADED, BUILD: COMPILED}
"""What a column's cells can prove, by venue: a bed, a guest, a debug round trip or a
kernel-gcov twin loads the module on a booted kernel; a build only compiles it. Fixed by
the venue, never by a record."""
RETIRED = "retired"
"""A guest column's ``lane`` when the lane no longer runs it: its cells stay as measured."""
RETIRED_PATH = Path(__file__).with_name("kmodcov_retired_profiles.json")
"""The retired guest columns, each with its metadata as it was when measured, and under
``measured`` the runs its cells stand on: each run's verdict, date and versions, and the
``nodeids`` it ran, by row id."""
CROSS_PROFILE = "x86_64-cross"
MEASURED_OK = "measured-ok"
MEASURED_BROKEN = "measured-broken"
UNTESTED_STATUS = "untested"
STATUSES = (MEASURED_OK, MEASURED_BROKEN, UNTESTED_STATUS)

#: The parametrized fixtures that place an item in a column, and the venue of each.
#: The observation hook places an item by the first of these its callspec carries,
#: and :data:`CONTRACT_FIXTURES` is built from it, so the two never disagree.
PARAM_VENUES = {
    "built_with": BED,
    "kernel_build": BUILD,
    "kmodcov_guest": GUEST,
    "kmodcov_methods_guest": METHODS,
    "kmodcov_round_trip_guest": ROUNDTRIP,
}

#: The fixtures a test takes to be a contract, and the venue each one measures in:
#: every placing fixture, and the bed's coverage run, which takes ``built_with``.
CONTRACT_FIXTURES = {**PARAM_VENUES, "coverage_run": BED}

#: How otto reaches every guest: its lab entry's login terminals.
GUEST_ACCESS = ("telnet", "ssh")

_SPECS = CHECKOUT_ROOT / "docs" / "superpowers" / "specs"

#: Each clearance note by name, and the file whose first line is its verdict.
NOTES: "dict[str, Path]" = {
    "FINDINGS-5": _SPECS / "2026-12-10-kmodcov-kernels-2-6-16-spike" / "FINDINGS-5-attribution.md",
}

#: The columns whose measured-ok cells stand only on a clearance note, by exact column
#: id, and the note each one needs. See :func:`cleared` for what clearing takes.
CLEARANCE: "dict[str, str]" = {
    "kg2616-64-gcc": "FINDINGS-5",
    "kg2616-64-clang": "FINDINGS-5",
    "kg2616-32-gcc": "FINDINGS-5",
    "kg2616-32-clang": "FINDINGS-5",
}

_JUDGED = "not needed"
_REQUIRED = "required"

#: Whether each guest, round-trip and methods column needs attribution runs, one value per
#: column. ``required``: the design repeats the attribution runs on every guest, and a column
#: with no note in :data:`CLEARANCE` renders "not run". ``not needed`` is a judgment, made for
#: the debug 2.6.25 and 2.6.32 columns: their guests' attribution runs are in FINDINGS-5, and
#: the design gates claiming cells on a clearance note only for the debug 2.6.16 kernels;
#: and for the plain and round-trip columns: the stop the note is about was seen on a debug
#: kernel, so a plain cell is claimed when it passes, and a round trip is a load under the
#: checks, not a conformance claim.
ATTRIBUTION: "dict[str, str]" = {
    **{
        f"{g}-{c}": _REQUIRED
        for g in ("kg2616-64", "kg2616-32", "kg313-64", "kg44-64", "kg54-64")
        for c in ("gcc", "clang")
    },
    **{
        f"{g}-{c}": _JUDGED
        for g in ("kg2625-64", "kg2625-32", "kg2632-64")
        for c in ("gcc", "clang")
    },
    **{
        f"{g}-{c}": _REQUIRED
        for g in ("kg515-64", "kg515-32", "kg617-64")
        for c in ("gcc", "clang")
    },
    **{
        f"{g}-gcov": _REQUIRED
        for g in ("kg313-64", "kg44-64", "kg54-64", "kg515-64", "kg515-32", "kg617-64")
    },
    **{
        f"{g}-{c}": _JUDGED
        for g in (
            "kg2616-64-plain",
            "kg2616-32-plain",
            "kg2625-64-plain",
            "kg2625-32-plain",
            "kg2632-64-plain",
            "kg313-64-plain",
            "kg44-64-plain",
            "kg54-64-plain",
            "kg515-64-plain",
            "kg515-32-plain",
            "kg617-64-plain",
        )
        for c in ("gcc", "clang")
    },
    **{
        f"{g}-roundtrip": _JUDGED
        for g in (
            "kg2616-64",
            "kg2616-32",
            "kg2625-64",
            "kg2625-32",
            "kg2632-64",
            "kg313-64",
            "kg44-64",
            "kg54-64",
            "kg515-64",
            "kg515-32",
            "kg617-64",
        )
    },
}

_VERDICT = re.compile(r"(?P<scope>\S+) cells: CLEARED\b")
"""A note's verdict line: its first, ``<scope> cells: CLEARED`` and any text after a word break.

The scope names what the note clears: a column id (``kg2616-64-gcc``), a guest
id (``kg2616-64``), or, for a base guest, its kernel series (``2.6.16``); see
:func:`_scopes`. ``CLEARED`` must end at a word boundary, so ``CLEAREDX`` clears
nothing."""

_BED_MODULE = "tests/e2e/cov/test_kmodcov_toolchains_e2e.py"
_BUILD_MODULE = "tests/e2e/cov/test_kmodcov_kernel_builds.py"
_GUEST_MODULE = "tests/e2e/cov/test_kmodcov_conformance_e2e.py"
_METHODS_MODULE = "tests/e2e/cov/test_kmodcov_methods_e2e.py"
_VERSIONS_MODULE = "tests/e2e/cov/test_kmodcov_versions_e2e.py"
_ROUND_TRIP_MODULE = "tests/e2e/cov/test_kmodcov_debug_round_trip_e2e.py"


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
    live_only: bool = False
    """Whether the row is crossed only with its venue's live columns: a contract the lane
    began running after the retired columns stopped, which they never measured (the
    version controls, on kernels the debug columns' kernels do not version)."""

    def as_json(self) -> dict:
        """The artifact's form of this row."""
        return {
            "id": self.id,
            "title": self.title,
            "venue": self.venue,
            "contract": self.contract,
            "control": self.control,
        }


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
    Surface(
        "guest-version-no-table",
        "versions: a module with no version table is refused or taints",
        GUEST,
        f"{_VERSIONS_MODULE}::test_a_module_with_no_version_table_is_refused_or_taints",
        live_only=True,
    ),
    Surface(
        "guest-version-one-missing",
        "versions: a module missing one version is refused or warned about",
        GUEST,
        f"{_VERSIONS_MODULE}::test_a_module_missing_one_version_is_refused_or_warned",
        live_only=True,
    ),
    Surface(
        "guest-version-wrong-crc",
        "versions: a module with a wrong version is refused",
        GUEST,
        f"{_VERSIONS_MODULE}::test_a_module_with_a_wrong_version_is_refused",
        live_only=True,
    ),
    Surface(
        "guest-version-library-without-crcs",
        "versions: a library without export versions is refused with its consumer, or taints",
        GUEST,
        f"{_VERSIONS_MODULE}::test_a_library_without_export_versions_is_refused_or_taints",
        live_only=True,
    ),
    Surface(
        "guest-debug-round-trip",
        "round trip: the library loads, counts exactly and unloads under the kernel's checks",
        ROUNDTRIP,
        f"{_ROUND_TRIP_MODULE}::test_library_round_trips_under_the_checks",
    ),
    Surface(
        "methods-agree",
        "methods: both methods agree",
        METHODS,
        f"{_METHODS_MODULE}::test_both_methods_agree",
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
    base: "str | None" = None
    """A methods column's base guest: the kernel-gcov twin's own build without gcov."""
    route_verdict: bool = False
    """Whether the route-support table is this column's one source of ``unsupported``."""
    unsupported: "tuple[str, str] | None" = None
    """The table's ``(reason, evidence)`` when it records this column's route unsupported."""
    lane: "str | None" = None
    """:data:`RETIRED` for a guest column the lane no longer runs; None for a live one."""
    access: "tuple[str, ...]" = GUEST_ACCESS
    """How otto reaches (for a retired column, reached) the column's guest."""

    def as_json(self, existing: "dict | None" = None) -> dict:
        """The artifact's form of this column.

        A guest or methods column keeps the attribution note and the unsupported
        reason it carries: neither is derived from the tree.
        """
        doc: dict = {"id": self.id, "title": self.title, "venue": self.venue}
        doc["proof"] = PROOF_OF_VENUE[self.venue]
        if self.venue in (GUEST, ROUNDTRIP, METHODS):
            doc["guest"] = self.guest
            if self.venue == METHODS:
                doc["base"] = self.base
            doc.update(
                word=self.word,
                compiler=self.compiler,
                route=self.route,
                checks=list(self.checks),
                access=list(self.access),
            )
            for key in ("attribution", "unsupported"):
                if existing and key in existing:
                    doc[key] = existing[key]
            if self.route_verdict:
                doc.pop("unsupported", None)
                if self.unsupported is not None:
                    reason, evidence = self.unsupported
                    doc["unsupported"] = {"reason": reason, "evidence": evidence}
            if self.lane is not None:
                doc["lane"] = self.lane
        return doc


def base_guest(gid: str, recipe: "dict | None" = None) -> str:
    """The base guest of kernel-gcov twin *gid*: its id without the variant suffix."""
    entry = kernel_entry(kmodcov_guests.load_guest_recipe() if recipe is None else recipe, gid)
    variant = entry.get("variant")
    if variant is None:
        raise ValueError(f"{gid} is a base guest, not a variant of one")
    return entry.get("base") or gid.removesuffix(f"-{variant}")


def _series(release: str) -> str:
    """The kernel series a release belongs to: ``2.6.16`` for 2.6, ``5.4`` after it."""
    return ".".join(release.split(".")[: 3 if release.startswith("2.") else 2])


def _scopes(profile_id: str) -> "set[str]":
    """Every verdict-line scope that names *profile_id*'s column.

    The column itself and its guest always; a base guest's column also by its
    kernel series, which a kernel-gcov twin never shares: a twin is cleared only
    by a note that names it.
    """
    guest = next(
        (
            profile_id.removesuffix(f"-{r.suffix}")
            for r in ROUTES.values()
            if profile_id.endswith(f"-{r.suffix}")
        ),
        profile_id,
    )
    recipe = kmodcov_guests.load_guest_recipe()
    try:
        entry = kernel_entry(recipe, guest)
    except KeyError:
        return {profile_id}
    scopes = {profile_id, guest}
    if "variant" not in entry:
        scopes.add(_series(release_of(guest, recipe)))
    return scopes


def cleared(profile_id: str) -> bool:
    """Whether the note :data:`CLEARANCE` names for *profile_id* clears its cells now.

    The note must be on file in :data:`NOTES`, and its first line must read
    ``<scope> cells: CLEARED`` with a scope naming this column (see
    :func:`_scopes`): so a 2.6.16 note clears no other kernel's column, whatever
    :data:`CLEARANCE` says. A column with no note in :data:`CLEARANCE` is not
    cleared; callers ask only for the columns that need one.
    """
    note = CLEARANCE.get(profile_id)
    path = NOTES.get(note) if note is not None else None
    if path is None or not path.is_file():
        return False
    lines = path.read_text(encoding="utf-8").splitlines()
    verdict = _VERDICT.match(lines[0]) if lines else None
    return verdict is not None and verdict["scope"] in _scopes(profile_id)


def _compiler(guest: str, suffix: str, version: "str | None", recipe: dict) -> str:
    """``gcc <ver>`` from the guest's toolchain, or the route's pinned compiler."""
    return f"{suffix} {version or guest_toolchain(guest, recipe).gcc_version}"


def _guest_columns(guest: str, recipe: dict, support: dict) -> "list[Profile]":
    """*guest*'s two live guest columns, one per build route."""
    tree = kmodcov_guests.tree_id(guest, recipe)
    columns = []
    for name, route in ROUTES.items():
        compiler = _compiler(guest, route.suffix, route.version, recipe)
        entry = support[tree].get(name) if route.route == "nokbuild" else None
        verdict = None
        if entry is not None and entry["status"] == "unsupported":
            verdict = (entry["reason"], entry["evidence"])
        columns.append(
            Profile(
                f"{guest}-{route.suffix}",
                f"{guest} {compiler} ({route.route})",
                GUEST,
                guest=guest,
                word=int(word_of(guest, recipe)),
                compiler=compiler,
                route=route.route,
                checks=tuple(kernel_entry(recipe, guest)["checks"]),
                route_verdict=route.route == "nokbuild",
                unsupported=verdict,
            )
        )
    return columns


def retired_profiles() -> "list[Profile]":
    """The retired guest columns, as :data:`RETIRED_PATH` records them.

    Membership and metadata are that file's alone: what a column was built with
    and checked by when it was measured, whatever is published today.
    """
    return [
        Profile(
            entry["id"],
            entry["title"],
            GUEST,
            guest=entry["guest"],
            word=entry["word"],
            compiler=entry["compiler"],
            route=entry["route"],
            checks=tuple(entry["checks"]),
            access=tuple(entry["access"]),
            lane=RETIRED,
        )
        for entry in json.loads(RETIRED_PATH.read_text(encoding="utf-8"))
    ]


def guest_profiles() -> "list[Profile]":
    """The guest columns: one live column per published plain image and route, then the retired.

    A column id in both groups is a ValueError: it is either measured by the
    lane or history, and only an edit of :data:`RETIRED_PATH` moves it.
    """
    recipe = kmodcov_guests.load_guest_recipe()
    support = route_support()
    live = [c for g in conformance_guests() for c in _guest_columns(g, recipe, support)]
    retired = retired_profiles()
    live_ids = {p.id for p in live}
    both = [p.id for p in retired if p.id in live_ids]
    if both:
        raise ValueError(f"guest columns both live and retired: {', '.join(both)}")
    return [*live, *retired]


def round_trip_profiles() -> "list[Profile]":
    """One column per published debug base: its round trip under the checks, era gcc, kbuild."""
    recipe = kmodcov_guests.load_guest_recipe()
    columns = []
    for gid in round_trip_guests():
        compiler = _compiler(gid, "gcc", None, recipe)
        columns.append(
            Profile(
                f"{gid}-roundtrip",
                f"{gid} round trip under the checks ({compiler})",
                ROUNDTRIP,
                guest=gid,
                word=int(word_of(gid, recipe)),
                compiler=compiler,
                route=ROUTES["gcc"].route,
                checks=tuple(kernel_entry(recipe, gid)["checks"]),
            )
        )
    return columns


def methods_profiles() -> "list[Profile]":
    """One column per published kernel-gcov twin, in the guest recipe's order."""
    recipe = kmodcov_guests.load_guest_recipe()
    columns = []
    for gid in method_guests():
        compiler = _compiler(gid, "gcc", None, recipe)
        columns.append(
            Profile(
                gid,
                f"{gid} module vs kernel method ({compiler})",
                METHODS,
                guest=gid,
                base=base_guest(gid, recipe),
                word=int(word_of(gid, recipe)),
                compiler=compiler,
                route=ROUTES["gcc"].route,
                checks=tuple(kernel_entry(recipe, gid)["checks"]),
            )
        )
    return columns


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
    """Every matrix column: bed toolchains, build kernels, guests, round trips, then twins."""
    return [
        *(Profile(n, n, BED) for n in bed_profile_ids()),
        *(Profile(k, _build_title(k), BUILD) for k in build_profile_ids()),
        *guest_profiles(),
        *round_trip_profiles(),
        *methods_profiles(),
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

_UNKNOWN_COLUMN = (
    f"neither live nor retired; remove the column on purpose or record it in {RETIRED_PATH.name}"
)


def _derived(surface: Surface) -> dict:
    """The fields of a measured cell the surface table gives, not the run.

    :func:`build_matrix` writes them and :func:`_cell_errors` compares them, both
    from here, so whatever validation refuses in a live cell regeneration corrects.
    """
    return {
        "nodeid": surface.contract,
        "venue": surface.venue,
        "control": CONTROL_SURFACE.contract if surface.venue == BED else None,
    }


def _crossed(surface: Surface, venue: "str | None", lane: "str | None") -> bool:
    """Whether the grid holds a cell where *surface* meets a column of *venue* and *lane*."""
    return venue == surface.venue and not (surface.live_only and lane == RETIRED)


def build_matrix(existing: "dict | None" = None) -> dict:
    """The artifact for the tree as it stands, keeping *existing* verdicts.

    Cells the tree still declares keep whatever verdict they carry; cells it
    no longer declares are dropped and new ones start :data:`UNTESTED`. This
    function NEVER writes a ``measured-*`` verdict of its own -- that is
    reserved for the collator (spec 2026-09-18 §3). A row named in
    RENAMED_ROWS is carried under its new id. A live cell's :func:`_derived`
    fields are the table's, whatever they were; a retired cell stays as it was
    run. An existing column that is neither live nor retired is a ValueError: its
    measured cells are never dropped silently.
    """
    old: dict[str, dict] = {}
    for row_id, row in (existing or {}).get("cells", {}).items():
        new_id = RENAMED_ROWS.get(row_id, row_id)
        old.setdefault(new_id, {}).update(row)
    cols = profiles()
    old_profiles = {p["id"]: p for p in (existing or {}).get("profiles", [])}
    unknown = sorted(old_profiles.keys() - {p.id for p in cols})
    if unknown:
        raise ValueError(f"{', '.join(unknown)}: {_UNKNOWN_COLUMN}")

    def cell(s: Surface, p: Profile) -> dict:
        # An unsupported column holds only untested cells: the route was not run.
        kept = dict(UNTESTED if p.unsupported else old.get(s.id, {}).get(p.id, UNTESTED))
        if kept["status"] != UNTESTED_STATUS and p.lane != RETIRED:
            kept.update(_derived(s))
        return kept

    return {
        "$schema": "./kmodcov-matrix.schema.json",
        "format": FORMAT,
        "surfaces": [s.as_json() for s in SURFACES],
        "profiles": [p.as_json(old_profiles.get(p.id)) for p in cols],
        "cells": {
            s.id: {p.id: cell(s, p) for p in cols if _crossed(s, p.venue, p.lane)} for s in SURFACES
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


def _unsupported_errors(matrix: dict) -> "list[str]":
    """A cell other than untested under an unsupported column, which no schema rule reaches."""
    problems = []
    profiles_ = matrix.get("profiles")
    cells = matrix.get("cells")
    if not isinstance(profiles_, list) or not isinstance(cells, dict):
        return problems
    for p in profiles_:
        if not isinstance(p, dict) or "unsupported" not in p:
            continue
        for surface, row in cells.items():
            cell = row.get(p.get("id")) if isinstance(row, dict) else None
            if isinstance(cell, dict) and cell.get("status") != UNTESTED_STATUS:
                problems.append(
                    f"cells/{surface}/{p['id']}: {cell.get('status')!r} under an unsupported "
                    f"column; only {UNTESTED_STATUS} cells may sit there"
                )
    return problems


def _differences(where: str, have: dict, want: dict) -> "list[str]":
    """Every field of *have* that is not *want*'s, absent ones as None."""
    return [
        f"{where}/{key}: {have.get(key)!r}, not {want.get(key)!r}"
        for key in {**want, **have}
        if have.get(key) != want.get(key)
    ]


_REGENERATE = "; if the tree changed, regenerate the axes with rewrite_matrix_axes()"


def _duplicates(axis: str, entries: "list[dict]") -> "list[str]":
    ids = [e["id"] for e in entries]
    return [f"{axis}/{i}: declared twice" for i in dict.fromkeys(ids) if ids.count(i) > 1]


def _surface_errors(matrix: dict) -> "list[str]":
    """Every row that is not the surface table's, field for field, and every one missing."""
    have = {s["id"]: s for s in matrix["surfaces"]}
    problems = _duplicates("surfaces", matrix["surfaces"])
    for s in SURFACES:
        if s.id in have:
            differences = _differences(f"surfaces/{s.id}", have[s.id], s.as_json())
            problems += [d + _REGENERATE for d in differences]
        else:
            problems.append(f"surfaces/{s.id}: missing")
    tabled = {s.id for s in SURFACES}
    return problems + [f"surfaces/{i}: not in the surface table" for i in have if i not in tabled]


def _membership_errors(matrix: dict) -> "list[str]":
    """Every column neither live nor retired, missing, or unlike its source.

    A column's fields are the recipe's, the toolchain's and the route table's, or
    for a retired one :data:`RETIRED_PATH`'s. The two it may carry itself are
    ``attribution`` (:func:`_attribution_errors`) and, on a live column the route
    table does not judge, a hand-recorded ``unsupported``.
    """
    try:
        columns = {p.id: p for p in profiles()}
    except ValueError as e:
        return [f"profiles: {e}"]
    have = {p["id"]: p for p in matrix["profiles"]}
    problems = _duplicates("profiles", matrix["profiles"])
    problems += [f"profiles/{pid}: {_UNKNOWN_COLUMN}" for pid in have if pid not in columns]
    for pid, column in columns.items():
        if pid not in have:
            problems.append(f"profiles/{pid}: missing; every live and retired column is declared")
            continue
        own = ("attribution",) if column.lane == RETIRED else ("attribution", "unsupported")
        carried = {k: have[pid][k] for k in own if k in have[pid]}
        problems += _differences(f"profiles/{pid}", have[pid], column.as_json(carried))
    return problems


def _attribution_errors(matrix: dict) -> "list[str]":
    """Every note that is not the column's in :data:`CLEARANCE`, and every claim without one."""
    problems = []
    for p in matrix["profiles"]:
        note, have = CLEARANCE.get(p["id"]), p.get("attribution")
        claims = any(
            row.get(p["id"], UNTESTED)["status"] == MEASURED_OK for row in matrix["cells"].values()
        )
        if have != note and (have is not None or claims):
            problems.append(f"profiles/{p['id']}/attribution: {have!r}, not {note!r}")
    return problems


def _retired_measurements() -> "dict[tuple[str, str], dict]":
    """What each retired cell says, by row id (as it is now) and column id."""
    return {
        (RENAMED_ROWS.get(row_id, row_id), entry["id"]): {
            **{key: value for key, value in run.items() if key != "nodeids"},
            "nodeid": nodeid,
        }
        for entry in json.loads(RETIRED_PATH.read_text(encoding="utf-8"))
        for run in entry.get("measured", ())
        for row_id, nodeid in run.get("nodeids", {}).items()
    }


def _cell_errors(matrix: dict) -> "list[str]":
    """Every measured cell its row, its column or the calendar contradicts.

    A live cell's :func:`_derived` fields are the table's; its versions are its
    own provenance, what the run read. A retired cell says exactly what
    :data:`RETIRED_PATH` records of its run, the nodeid included, whatever the
    row's test is called now.
    """
    table = {s.id: s for s in SURFACES}
    retired = _retired_measurements()
    columns = {p["id"]: p for p in matrix["profiles"]}
    problems = []
    for surface_id, row in matrix["cells"].items():
        surface = table.get(surface_id)
        for pid, cell in row.items():
            if surface is None or pid not in columns or cell["status"] == UNTESTED_STATUS:
                continue
            lane = columns[pid].get("lane")
            if not _crossed(surface, columns[pid]["venue"], lane):
                continue  # _grid_errors refuses the cell itself
            where = f"cells/{surface_id}/{pid}"
            want = _derived(surface)
            hint = _REGENERATE
            if lane == RETIRED:
                hint = ""
                if (surface_id, pid) in retired:
                    want.update(retired[surface_id, pid])
                else:
                    problems.append(
                        f"{where}: measured, but {RETIRED_PATH.name} records no run of it"
                    )
                    want = {}
            differences = _differences(where, {k: cell[k] for k in want}, want)
            problems += [d + hint for d in differences]
            try:
                dt.date.fromisoformat(cell["as_of"])
            except ValueError:
                problems.append(f"{where}/as_of: {cell['as_of']!r} is no date")
    return problems


def _grid_errors(matrix: dict) -> "list[str]":
    """Every cell whose row and column do not meet or are undeclared, and every one missing.

    A ``live_only`` row has no cell under a retired column, measured or not; that
    is the only place a row of a column's venue may lack one.
    """
    table = {s.id: s for s in SURFACES}
    declared = {s["id"] for s in matrix["surfaces"]}
    columns = {p["id"] for p in matrix["profiles"]}
    problems = [f"cells/{s}: undeclared surface" for s in matrix["cells"] if s not in declared]
    problems += [
        f"cells/{s}/{pid}: undeclared column"
        for s, row in matrix["cells"].items()
        for pid in row
        if pid not in columns
    ]
    for surface_id in (s["id"] for s in matrix["surfaces"] if s["id"] in table):
        surface = table[surface_id]
        row = matrix["cells"].get(surface_id, {})
        for p in matrix["profiles"]:
            crossed = _crossed(surface, p["venue"], p.get("lane"))
            where = f"cells/{surface_id}/{p['id']}"
            if crossed and p["id"] not in row:
                problems.append(f"{where}: missing; the row runs on this column")
            elif not crossed and p["id"] in row:
                problems.append(
                    f"{where}: {row[p['id']].get('status')!r} where the row is never run"
                )
    return problems


def validation_errors(matrix: dict) -> "list[str]":
    """Every schema message *matrix* raises, in path order, then what no schema rule reaches.

    Those are the unsupported columns' cells and, for a matrix the schema accepts,
    whether every row, column and cell is what its source says and meets the others.
    """
    validator = Draft202012Validator(json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))
    schema = [
        f"{'/'.join(str(p) for p in e.absolute_path) or '<root>'}: {e.message}"
        for e in sorted(
            validator.iter_errors(matrix), key=lambda e: list(map(str, e.absolute_path))
        )
    ]
    checks = (
        _surface_errors,
        _membership_errors,
        _attribution_errors,
        _grid_errors,
        _cell_errors,
    )
    beyond = [] if schema else [problem for check in checks for problem in check(matrix)]
    return [*schema, *_unsupported_errors(matrix), *beyond]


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
