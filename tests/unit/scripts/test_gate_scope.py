"""Pins for scripts/gate_scope.py — the diff classifier behind `make gate-scope` (#566)."""

import dataclasses
import functools
import json
import os
import re
import shlex
import subprocess
import sys
import types
from collections.abc import Mapping
from pathlib import Path

import pytest
from _pytest.mark.expression import Expression

from scripts import check_breaking_marks
from scripts import gate_scope as gs
from scripts import gate_tip as gt
from tests._fixtures.gitrepo import TmpGitRepo, failing_ls_tree, git_env
from tests._fixtures.make_recipes import makefile_live_recipe
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.conformance._venue import BED_ONLY_MODULES
from tests.unit import test_lane_invariants as _lane_invariants
from tests.unit.test_lane_invariants import (
    _PATHS_TOKEN,
    LANE_LEG_TIMEOUT_S,
    _Leg,
    _legs_including_markerless,
    _marker_matcher,
    _selected_node_ids,
    _within,
    make_legs,
    make_reachable,
    primary_ci_legs,
)
from tests.unit.test_tier_marker_invariants import (
    _makefile_marker_variables,
    _makefile_pytest_invocations,
)

pytestmark = pytest.mark.interpreter_agnostic

# The real-collection fixture, bound here so that pytest finds it in this module too. The
# collection itself is the session's one (tests/_fixtures/collected_markers.py).
collect_marker_sets = _lane_invariants.collect_marker_sets


PRODUCTION_HOSTED = dict(gs.HOSTED_LANES)
"""The table as the product ships it, read before any test patches it."""


@pytest.fixture(autouse=True)
def _nothing_hosted(monkeypatch):
    """The oracle's tests judge the oracle with no lane hosted; a test that wants the shipped
    table (or any other) says so."""
    monkeypatch.setattr(gs, "HOSTED_LANES", {})


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("docs/superpowers/specs/2026-10-14-x.md", gs.NONE),
        ("todo/anything.md", gs.NONE),
        ("AGENTS.md", gs.NONE),
        ("README.md", gs.DOCS),
        ("docs/contributing.md", gs.DOCS),
        ("docs/architecture/testing.md", gs.DOCS),
        ("docs/conf.py", None),
        ("docs/examples/getting-started/libs/gs_example/__init__.py", None),
        ("docs/examples/quickstart-shell/src/main.cpp", gs.DOCS),
        ("docs/examples/quickstart-shell/.otto/settings.toml", gs.DOCS),
        ("docs/examples/kmodcov-clang-nokbuild/build.sh", gs.SRC_LEAF),
        ("web/src/App.tsx", gs.WEB),
        ("web/src/__tests__/topology.test.ts", gs.WEB),
        ("web/src/api/types.gen.ts", None),
        ("web/package.json", None),
        ("web/vite.config.ts", None),
        ("tests/unit/cli/test_expose.py", gs.TESTS_LEAF),
        ("tests/unit/test_make_quick.py", gs.TESTS_LEAF),
        ("tests/e2e/cli/test_run.py", gs.TESTS_LEAF),
        ("tests/e2e/test_project_wide_conftest.py", gs.TESTS_LEAF),
        ("tests/unit/cli/conftest.py", gs.ESCALATE),
        ("tests/conftest.py", gs.ESCALATE),
        ("tests/integration/chaos/conftest.py", gs.ESCALATE),
        ("tests/integration/chaos/_driver.py", None),
        ("tests/_fixtures/gitrepo.py", gs.ESCALATE),
        ("tests/unit/host/survey/_fixtures/x.py", None),
        ("tests/e2e/_otto_subprocess.py", None),
        ("src/otto/cli/expose.py", gs.SRC_LEAF),
        ("src/otto/console.py", gs.SRC_LEAF),
        ("src/otto/home_root.py", gs.SRC_LEAF),
        ("src/otto/output_dir.py", gs.SRC_LEAF),
        ("src/otto/kmodcov/kmodcov.c", gs.SRC_LEAF),
        ("src/otto/py.typed", gs.ESCALATE),
        ("src/otto/__init__.py", gs.ESCALATE),
        ("src/otto/cli/__init__.py", gs.ESCALATE),
        ("src/otto/host/survey/__init__.py", gs.ESCALATE),
        ("src/otto/registry.py", gs.ESCALATE),
        ("src/otto/_shim_complete.py", gs.ESCALATE),
        ("scripts/gate_tip.py", gs.SCRIPTS),
        ("pyproject.toml", gs.ESCALATE),
        ("Makefile", gs.ESCALATE),
        ("noxfile.py", gs.ESCALATE),
        (".coveragerc", gs.ESCALATE),
        (".github/workflows/ci.yml", gs.ESCALATE),
        (".github/workflows/bed.yml", gs.WORKFLOW),
        (".github/actions/bed-setup/action.yml", gs.WORKFLOW),
        (".github/actions/bed-tree-clean/action.yml", gs.WORKFLOW),
        (".github/workflows/nightly.yml", gs.WORKFLOW),
        (".github/workflows/release.yml", gs.WORKFLOW),
        (".github/workflows/release-testpypi.yml", gs.WORKFLOW),
        (".github/workflows/untitledui-drift.yml", gs.WORKFLOW),
        (".github/workflows/new.yml", None),
        (".githooks/pre-push", gs.ESCALATE),
        ("api/public.toml", None),
        ("uv.lock", None),
    ],
)
def test_classify_path(path, expected):
    assert gs.classify_path(path) == expected


def test_a_single_star_crosses_directories_where_the_tables_rely_on_it():
    assert gs._match("tests/_fixtures/a/b.py", ("tests/_fixtures/*",))
    assert gs._match("src/otto/host/survey/__init__.py", ("src/otto/*/__init__.py",))
    assert gs._match("docs/superpowers/specs/a/b.md", gs.NONE_GLOBS)
    assert not gs._match("tests/e2e/test_project_wide_conftest.py", gs.TRIGGER_GLOBS)


def test_identities_are_class_qualified_and_classes_carry_identity():
    source = (
        "import pytest\n\n"
        "def test_a(): pass\n\n"
        "class TestX:\n"
        "    def test_b(self): pass\n"
        "    def helper(self): pass\n\n"
        "def helper(): pass\n"
    )
    assert gs.test_identities(source) == {"test_a", "TestX", "TestX.test_b"}


_MARKED = (
    "import pytest\n"
    "from pytest import mark\n"
    "pytestmark = [pytest.mark.interpreter_agnostic, pytest.mark.timeout(5)]\n\n"
    "@pytest.mark.timeout(600)\n"
    "@pytest.mark.parametrize('x', [1])\n"
    "@mark.slow\n"
    "def test_a(x): pass\n\n"
    "class TestX:\n"
    "    pytestmark: list = [pytest.mark.serial_timing]\n"
    "    @pytest.mark.skipif(False, reason='needs a browser and stability')\n"
    "    def test_b(self): pass\n"
)


def test_marker_names_read_marks_as_ast_not_substrings():
    names = gs.marker_names(_MARKED)
    assert names["pytestmark"] == {"interpreter_agnostic", "timeout"}
    assert names["test_a"] == {"timeout", "parametrize", "slow"}
    assert names["TestX"] == {"serial_timing"}
    assert names["TestX.test_b"] == {"skipif"}, "a reason string naming a marker is not a marker"
    assert gs.marker_names(None) == {}
    assert gs.marker_names("def test_(:\n") == {"<unparsable>": {"<unparsable>"}}


def test_marker_signature_keeps_the_arguments():
    signature = gs.marker_signature(_MARKED)
    assert signature["test_a"] == [
        "mark.slow",
        "pytest.mark.parametrize('x', [1])",
        "pytest.mark.timeout(600)",
    ]
    assert signature["TestX.test_b"] == [
        "pytest.mark.skipif(False, reason='needs a browser and stability')"
    ]
    assert signature["pytestmark"] == ["pytest.mark.interpreter_agnostic", "pytest.mark.timeout(5)"]
    assert gs.marker_signature(None) == {}


def test_structural_when_a_test_goes_or_a_mark_changes():
    base = "import pytest\n\ndef test_a(): pass\n\ndef test_b(): pass\n"
    assert not gs.is_structural(base, base + "\ndef test_c(): pass\n")
    assert gs.is_structural(base, "import pytest\n\ndef test_a(): pass\n")  # removal
    assert gs.is_structural(base, base.replace("test_b", "test_b2"))  # rename
    assert gs.is_structural(base, base.replace("def test_a", "@pytest.mark.slow\ndef test_a"))
    assert gs.is_structural(base, "import pytest\npytestmark = pytest.mark.slow\n" + base)
    assert gs.is_structural(base, None), "a deleted test module removes every test"
    assert not gs.is_structural(None, base), "a new module removes nothing"
    assert gs.is_structural(None, "def test_(:\n"), (
        "an unparsable new module is judged conservatively"
    )
    assert gs.is_structural(base, "def test_(:\n"), "an unparsable head is judged conservatively"


def test_a_changed_marker_argument_is_structural():
    """`timeout(5)` → `timeout(500)` and a changed parametrize case list change the
    marker signature, the spec's 'decorators unchanged'; a body edit does not."""
    base = (
        "import pytest\n@pytest.mark.timeout(5)\n@pytest.mark.parametrize('x', [1, 2])\n"
        "def test_a(x):\n    assert x\n"
    )
    assert gs.is_structural(base, base.replace("timeout(5)", "timeout(500)"))
    assert gs.is_structural(base, base.replace("[1, 2]", "[1, 2, 3]"))
    assert not gs.is_structural(base, base.replace("assert x", "assert x > 0"))
    skip = "import pytest\n@pytest.mark.skipif(False, reason='r')\ndef test_a(): pass\n"
    assert gs.is_structural(skip, skip.replace("skipif(False", "skipif(True"))
    assert gs.is_structural(skip, skip.replace("reason='r'", "reason='s'"))


def test_a_module_is_family_when_the_module_or_every_test_carries_the_mark():
    assert gs.carries_family_mark("import pytest\npytestmark = pytest.mark.interpreter_agnostic\n")
    assert gs.carries_family_mark(
        "import pytest\npytestmark = [pytest.mark.interpreter_agnostic, pytest.mark.timeout(5)]\n"
    )
    # every test carrying the mark itself is the family too: quick's legs deselect them all
    assert gs.carries_family_mark(
        "import pytest\n@pytest.mark.interpreter_agnostic\ndef test_a(): pass\n"
    )
    assert not gs.carries_family_mark(
        "import pytest\n@pytest.mark.interpreter_agnostic\ndef test_a(): pass\ndef test_b(): pass\n"
    )
    assert not gs.carries_family_mark("import pytest\n"), "no test: nothing for the guards"
    assert not gs.carries_family_mark(None)


def _reader(files: "dict[tuple[str, str], str]"):
    return lambda rev, path: files.get((rev, path))


def _scope(changes, files=None, head_paths=None):
    files = files or {}
    if head_paths is None:
        head_paths = {path for (rev, path) in files if rev == "head"}
        head_paths |= {c.path for c in changes if c.status != "D"}
    return gs.classify(changes, _reader(files), "base", "head", head_paths)


def test_a_leaf_test_change_runs_its_package():
    scope = _scope(
        [gs.Change("tests/unit/cli/test_expose.py", "M")],
        {
            ("base", "tests/unit/cli/test_expose.py"): "def test_a(): pass\n",
            ("head", "tests/unit/cli/test_expose.py"): "def test_a(): pass\ndef test_b(): pass\n",
        },
    )
    assert scope.classes == [gs.TESTS_LEAF]
    assert scope.quick_paths == ["tests/unit/cli"]
    assert scope.changed_paths == ["tests/unit/cli/test_expose.py"]
    assert scope.guard_files == []
    assert scope.unknown == []
    assert scope.full_at_commit == []
    assert scope.bed_modules == []


def test_the_vendoring_core_routes_to_both_exports_that_run_on_it():
    scope = _scope(
        [gs.Change("src/otto/vendoring.py", "M")],
        head_paths=_head_paths(),
    )
    assert scope.classes == [gs.SRC_LEAF]
    assert "tests/unit/test_kmodcov_export.py" in scope.quick_paths
    assert "tests/unit/cov/test_embedded_gcov_export.py" in scope.quick_paths
    assert "tests/unit/test_vendoring.py" in scope.quick_paths
    assert scope.unknown == []


def test_a_family_module_runs_the_guards_instead_of_quick():
    text = "import pytest\npytestmark = pytest.mark.interpreter_agnostic\ndef test_a(): pass\n"
    scope = _scope(
        [gs.Change("tests/unit/test_lane_invariants.py", "M")],
        {
            ("base", "tests/unit/test_lane_invariants.py"): text,
            ("head", "tests/unit/test_lane_invariants.py"): text + "def test_b(): pass\n",
        },
    )
    assert scope.classes == [gs.TESTS_LEAF]
    assert scope.guard_files == ["tests/unit/test_lane_invariants.py"]
    assert scope.quick_paths == []


def test_a_renamed_test_is_structural():
    scope = _scope(
        [gs.Change("tests/unit/cli/test_expose.py", "M")],
        {
            ("base", "tests/unit/cli/test_expose.py"): "def test_a(): pass\n",
            ("head", "tests/unit/cli/test_expose.py"): "def test_a2(): pass\n",
        },
    )
    assert scope.classes == [gs.TESTS_STRUCTURAL]


def test_a_renamed_file_is_a_delete_plus_an_add_and_structural():
    """The added file is leaf, the deleted one structural; structural dominates."""
    scope = _scope(
        [
            gs.Change("tests/unit/cli/test_old.py", "D"),
            gs.Change("tests/unit/cli/test_new.py", "A"),
        ],
        {
            ("base", "tests/unit/cli/test_old.py"): "def test_a(): pass\n",
            ("head", "tests/unit/cli/test_new.py"): "def test_a(): pass\n",
        },
        head_paths={"tests/unit/cli/test_new.py", "tests/unit/cli/__init__.py"},
    )
    assert scope.classes == [gs.TESTS_STRUCTURAL]
    assert scope.quick_paths == ["tests/unit/cli"]
    assert scope.changed_paths == ["tests/unit/cli/test_new.py", "tests/unit/cli/test_old.py"]
    assert scope.changed_files == ["tests/unit/cli/test_new.py"]


def test_a_deleted_test_module_is_structural_and_runs_its_surviving_package():
    scope = _scope(
        [gs.Change("tests/unit/cli/test_gone.py", "D")],
        {("base", "tests/unit/cli/test_gone.py"): "def test_a(): pass\n"},
        head_paths={"tests/unit/cli/test_other.py"},
    )
    assert scope.classes == [gs.TESTS_STRUCTURAL]
    assert scope.quick_paths == ["tests/unit/cli"]


def test_a_deleted_standalone_test_runs_its_surviving_root():
    scope = _scope(
        [gs.Change("tests/unit/test_gone.py", "D")],
        {("base", "tests/unit/test_gone.py"): "def test_a(): pass\n"},
        head_paths={"tests/unit/cli/test_other.py"},
    )
    assert scope.quick_paths == ["tests/unit"], "never a path that no longer exists"


def test_a_deleted_whole_package_runs_its_tree():
    scope = _scope(
        [gs.Change("tests/unit/gone/test_a.py", "D")],
        {("base", "tests/unit/gone/test_a.py"): "def test_a(): pass\n"},
        head_paths={"tests/unit/cli/test_other.py"},
    )
    assert scope.classes == [gs.TESTS_STRUCTURAL]
    assert scope.quick_paths == ["tests/unit"]


def test_a_package_left_with_only_an_init_climbs_to_its_tree():
    """A surviving `__init__.py` is not a surviving test: quick over the package would be empty."""
    scope = _scope(
        [gs.Change("tests/unit/gone/test_a.py", "D")],
        {("base", "tests/unit/gone/test_a.py"): "def test_a(): pass\n"},
        head_paths={"tests/unit/gone/__init__.py", "tests/unit/cli/test_other.py"},
    )
    assert scope.quick_paths == ["tests/unit"]


def test_a_deleted_tree_with_no_surviving_test_is_full():
    scope = _scope(
        [gs.Change("tests/unit/cli/test_a.py", "D")],
        {("base", "tests/unit/cli/test_a.py"): "def test_a(): pass\n"},
        head_paths={"tests/e2e/cli/test_b.py"},
    )
    assert scope.quick_paths == ["tests"], "tests/unit/cli and tests/unit hold no test; tests/ does"
    scope = _scope(
        [gs.Change("tests/unit/cli/test_a.py", "D")],
        {("base", "tests/unit/cli/test_a.py"): "def test_a(): pass\n"},
        head_paths={"src/otto/x.py"},
    )
    assert scope.full_at_commit == ["tests/unit/cli/test_a.py: no surviving test root"]
    assert scope.quick_paths == []


_FAMILY = "import pytest\npytestmark = pytest.mark.interpreter_agnostic\ndef test_g(): pass\n"


def test_an_emptied_standalone_module_is_not_its_own_quick_root():
    """Still present, but no test left: quick over the file alone would select nothing."""
    path = "tests/unit/test_emptied.py"
    scope = _scope(
        [gs.Change(path, "M")],
        {("base", path): "def test_a(): pass\n", ("head", path): "import pytest\n"},
        head_paths={path, "tests/unit/cli/test_other.py"},
    )
    assert scope.quick_paths == ["tests/unit"]


def test_a_package_left_with_only_family_modules_climbs_to_its_tree():
    """Quick's legs deselect `interpreter_agnostic`: a package whose surviving modules are
    all family-marked holds nothing quick would run, so the root climbs to the tree."""
    scope = _scope(
        [gs.Change("tests/unit/demo/test_plain.py", "D")],
        {
            ("base", "tests/unit/demo/test_plain.py"): "def test_a(): pass\n",
            ("head", "tests/unit/demo/test_guard.py"): _FAMILY,
        },
        head_paths={"tests/unit/demo/test_guard.py", "tests/unit/cli/test_other.py"},
    )
    assert scope.quick_paths == ["tests/unit"]


def test_a_src_tree_left_with_only_family_modules_drops_out_of_quick():
    head = {"src/otto/check/x.py", "tests/unit/check/test_g.py", "tests/unit/test_error_base.py"}
    scope = _scope(
        [gs.Change("src/otto/check/x.py", "M")],
        {
            ("head", "src/otto/check/x.py"): "x = 1\n",
            ("head", "tests/unit/check/test_g.py"): _FAMILY,
        },
        head_paths=head,
    )
    assert scope.full_at_commit == ["src/otto/check/x.py: none of its test trees survives at head"]
    assert scope.quick_paths == []


def test_a_module_whose_every_test_carries_the_family_mark_runs_the_guards():
    path = "tests/unit/result/test_all_agnostic.py"
    source = "import pytest\n" + "".join(
        f"@pytest.mark.interpreter_agnostic\ndef test_{n}(): pass\n" for n in "abc"
    )
    scope = _scope([gs.Change(path, "A")], {("head", path): source})
    assert scope.guard_files == [path]
    assert scope.quick_paths == []
    mixed = source + "def test_d(): pass\n"
    scope = _scope([gs.Change(path, "A")], {("head", path): mixed})
    assert scope.guard_files == []
    assert scope.quick_paths == ["tests/unit/result"]


def test_quicks_exclusions_are_the_recipes():
    makefile = (CHECKOUT_ROOT / "Makefile").read_text()
    clauses = _makefile_marker_variables(makefile)["M_QUICK"].split(" and ")
    assert all(clause.startswith("not ") for clause in clauses), clauses
    assert {clause.removeprefix("not ") for clause in clauses} == gs.QUICK_EXCLUDED


def test_a_quick_root_under_another_emitted_root_is_pruned():
    """pytest would dedup the files, but the line would mislead: the outer root runs both."""
    scope = _scope(
        [gs.Change("tests/unit/test_gone.py", "D"), gs.Change("tests/unit/cli/test_a.py", "M")],
        {
            ("base", "tests/unit/test_gone.py"): "def test_a(): pass\n",
            ("base", "tests/unit/cli/test_a.py"): "def test_a(): pass\n",
            ("head", "tests/unit/cli/test_a.py"): "def test_a(): pass\n",
        },
        head_paths={"tests/unit/cli/test_a.py"},
    )
    assert scope.quick_paths == ["tests/unit"]
    scope = _scope(
        [gs.Change("src/otto/snmp.py", "M")],
        {("head", "src/otto/snmp.py"): "x = 1\n"},
        head_paths={"src/otto/snmp.py", "tests/unit/cli/test_a.py", *gs.GUARD_RIDERS},
    )
    assert scope.quick_paths == ["tests/unit"], "the riders sit inside the unit tree"


def test_a_src_leaf_change_maps_to_its_unit_and_bed_trees_with_the_riders():
    head = {
        "tests/unit/host/test_x.py",
        "tests/integration/host/test_x.py",
        "tests/e2e/host/test_x.py",
        "tests/e2e/console/test_x.py",
        "tests/unit/test_error_base.py",
        "tests/unit/test_declared_additions.py",
        "tests/unit/init/test_init_templates.py",
        "tests/unit/import_budget/test_x.py",
        "tests/unit/api_snapshot/test_x.py",
        "src/otto/host/unix.py",
    }
    scope = _scope(
        [gs.Change("src/otto/host/unix.py", "M")],
        {("head", "src/otto/host/unix.py"): "x = 1\n"},
        head_paths=head,
    )
    assert scope.classes == [gs.SRC_LEAF]
    assert scope.src_packages == ["host"]
    assert scope.changed_files == ["src/otto/host/unix.py"]
    assert set(scope.quick_paths) == {
        "tests/unit/host",
        "tests/integration/host",
        "tests/e2e/host",
        "tests/e2e/console",
        *gs.GUARD_RIDERS,
    }
    assert scope.bed_lanes == ["make conformance-bed"]


@pytest.mark.parametrize("module", ["home_root", "output_dir"])
def test_output_dir_and_home_root_run_the_unit_tree(module):
    """Both are top-level leaves every output writer and the CLI root reach: the whole unit tree."""
    path = f"src/otto/{module}.py"
    scope = _scope(
        [gs.Change(path, "M")],
        {("head", path): "x = 1\n"},
        head_paths={path, "tests/unit/test_x.py"},
    )
    assert scope.classes == [gs.SRC_LEAF]
    assert scope.src_packages == [module]
    assert "tests/unit" in scope.quick_paths


def test_a_src_tree_whose_tests_are_gone_drops_the_root_and_is_full_when_none_remain():
    head = {"src/otto/host/unix.py", "tests/unit/test_error_base.py"}
    scope = _scope(
        [gs.Change("src/otto/host/unix.py", "M"), gs.Change("tests/unit/host/test_x.py", "D")],
        {
            ("head", "src/otto/host/unix.py"): "x = 1\n",
            ("base", "tests/unit/host/test_x.py"): "def test_a(): pass\n",
        },
        head_paths=head,
    )
    assert scope.quick_paths == []
    assert scope.full_at_commit == [
        "src/otto/host/unix.py: none of its test trees survives at head"
    ]
    scope = _scope(
        [gs.Change("src/otto/check/x.py", "M")],
        {("head", "src/otto/check/x.py"): "x = 1\n"},
        head_paths={"src/otto/check/x.py"},
    )
    assert scope.full_at_commit == ["src/otto/check/x.py: none of its test trees survives at head"]
    assert scope.quick_paths == []


def test_a_src_tree_with_one_surviving_test_tree_keeps_only_that_root():
    head = {"src/otto/host/unix.py", "tests/unit/host/test_y.py", "tests/unit/test_error_base.py"}
    scope = _scope(
        [gs.Change("src/otto/host/unix.py", "M"), gs.Change("tests/unit/host/test_x.py", "D")],
        {
            ("head", "src/otto/host/unix.py"): "x = 1\n",
            ("base", "tests/unit/host/test_x.py"): "def test_a(): pass\n",
        },
        head_paths=head,
    )
    assert scope.full_at_commit == []
    assert scope.quick_paths == ["tests/unit/host", "tests/unit/test_error_base.py"]


def test_a_trigger_file_still_names_its_bed_lane():
    scope = _scope(
        [gs.Change("src/otto/host/__init__.py", "M")], {("head", "src/otto/host/__init__.py"): ""}
    )
    assert scope.classes == [gs.ESCALATE]
    assert scope.bed_lanes == ["make conformance-bed"]
    assert scope.quick_paths == []


def test_three_src_packages_escalate():
    changes = [gs.Change(f"src/otto/{pkg}/x.py", "M") for pkg in ("cli", "host", "link")]
    head = {c.path for c in changes} | {
        "tests/unit/cli/test_a.py",
        "tests/unit/host/test_a.py",
        "tests/unit/link/test_a.py",
        "tests/e2e/cli/test_a.py",
        "tests/integration/host/test_a.py",
        "tests/e2e/host/test_a.py",
        "tests/e2e/console/test_a.py",
        "tests/e2e/test_link_impair_e2e.py",
        *gs.GUARD_RIDERS,
        "tests/unit/import_budget/test_a.py",
        "tests/unit/api_snapshot/test_a.py",
    }
    scope = _scope(changes, {("head", c.path): "x = 1\n" for c in changes}, head_paths=head)
    assert scope.classes == [gs.ESCALATE]
    assert scope.full_at_commit == ["3 src packages (> 2)"]
    assert scope.quick_paths == []


def test_a_scripts_change_has_no_quick_paths():
    scope = _scope(
        [gs.Change("scripts/gate_tip.py", "M")], {("head", "scripts/gate_tip.py"): "x = 1\n"}
    )
    assert scope.classes == [gs.SCRIPTS]
    assert scope.quick_paths == []


def test_the_union_keeps_every_class_and_an_unknown_path_is_full():
    scope = _scope([gs.Change("docs/overview.md", "M"), gs.Change("uv.lock", "M")])
    assert scope.classes == [gs.DOCS, gs.FULL]
    assert scope.unknown == ["uv.lock"]
    assert scope.full_at_commit == ["no row: uv.lock"]


def test_special_trees_route_to_their_lanes_and_never_to_quick():
    text = "def test_a(): pass\n"
    paths = [
        "tests/conformance/test_exec.py",
        "tests/busybox/test_applets.py",
        "tests/integration/busybox_bed/test_x.py",
        "tests/e2e/monitor/dashboard/test_live.py",
        "tests/e2e/monitor/dashboard/test_replay_soak.py",
        "tests/e2e/chaos/test_console_chaos.py",
        "tests/cut_sweep/test_probe_line_cut_sweep.py",
    ]
    browser = "import pytest\npytestmark = pytest.mark.browser\ndef test_a(): pass\n"
    files = {
        (rev, p): browser if "dashboard/test_live" in p else text
        for p in paths
        for rev in ("base", "head")
    }
    scope = _scope([gs.Change(p, "M") for p in paths], files)
    assert scope.special == [
        "make busybox",
        "make chaos",
        "make chaos-embedded",
        "make conformance",
        "make coverage-unix",
        "make dashboard",
        "make dashboard-soak",
        "make stability-cut-sweep",
    ]
    assert scope.special_tip == [
        "make busybox",
        "make chaos",
        "make chaos-embedded",
        "make conformance-bed",
        "make dashboard",
        "make dashboard-soak",
    ]
    assert scope.bed_modules == ["tests/integration/busybox_bed/test_x.py"]
    assert scope.full_at_commit == []
    assert scope.quick_paths == []
    # only the bed goals reach the tip; the busybox bed module reaches the bed half
    assert gs.commands(scope, tip=True, base="origin/main") == [
        "make check-breaking",
        "make coverage-bed",
        "make chaos",
        "make chaos-embedded",
        "make conformance-bed",
    ]


def test_a_mixed_stability_file_runs_both_lanes():
    """test_unix_host.py holds ordinary tests beside its `concurrency` ones: the lane
    selects only the latter (`stability-unit`), so quick over the package runs the rest."""
    text = "import pytest\n@pytest.mark.concurrency\ndef test_a(): pass\ndef test_b(): pass\n"
    scope = _scope(
        [gs.Change("tests/unit/host/test_unix_host.py", "M")],
        {
            ("base", "tests/unit/host/test_unix_host.py"): text,
            ("head", "tests/unit/host/test_unix_host.py"): text,
        },
    )
    assert scope.special == ["make stability-unit COUNT=1"]
    assert scope.special_tip == ["make stability-unit COUNT=1"]
    assert scope.quick_paths == ["tests/unit/host"]
    assert scope.classes == [gs.TESTS_LEAF]


def test_the_conformance_bed_witness_routes_to_the_bed_lane_only():
    text = (
        "import pytest\npytestmark = [pytest.mark.conformance, pytest.mark.conformance_bed]\n"
        "def test_a(): pass\n"
    )
    path = "tests/conformance/test_bed_opener_witness.py"
    scope = _scope([gs.Change(path, "M")], {("base", path): text, ("head", path): text})
    assert scope.special == ["make conformance-bed"]
    assert scope.special_tip == ["make conformance-bed"]
    assert scope.quick_paths == []


_BED_ONLY_CONFORMANCE_PATHS = {
    "tests/conformance/test_bed_opener_witness.py",
    "tests/conformance/test_nc_rung_contract.py",
} | {f"tests/conformance/{module}" for module in BED_ONLY_MODULES}
"""Every conformance module routed to the bed lane alone: the two carrying the
`conformance_bed` mark and the modules the hermetic venue does not collect."""


def test_every_bed_only_conformance_module_routes_to_the_bed_lane_only():
    """The modules the conformance conftest collects only in the bed have a bed-only row.

    ``BED_ONLY_MODULES`` decides what the hermetic venue skips; a module in it whose
    change routed to `make conformance` would be gated by a lane that never collects it.
    """
    bed_only = ["make conformance-bed"]
    rows = {
        glob: (commit, tip)
        for glob, commit, tip in gs.SPECIAL_TREES
        if glob.startswith("tests/conformance/test_")
    }
    for module in BED_ONLY_MODULES:
        path = f"tests/conformance/{module}"
        assert rows.get(path) == (bed_only, bed_only), (
            f"{path} is collected only in the bed venue, but gate_scope has no "
            f"bed-lane-only row for it"
        )
    routed_bed_only = {glob for glob, columns in rows.items() if columns == (bed_only, bed_only)}
    assert routed_bed_only == _BED_ONLY_CONFORMANCE_PATHS, (
        "a conformance module routed to the bed lane alone is neither in BED_ONLY_MODULES "
        "nor carries the `conformance_bed` mark"
    )


def test_a_two_lane_stability_file_names_both():
    text = "import pytest\npytestmark = pytest.mark.stability\ndef test_a(): pass\n"
    path = "tests/integration/host/test_host_stability_contract.py"
    scope = _scope([gs.Change(path, "M")], {("base", path): text, ("head", path): text})
    assert scope.special == ["make stability-embedded COUNT=1", "make stability-unix COUNT=1"]
    assert scope.quick_paths == [], "every test carries the lane mark: nothing is left for quick"


def _real_scope(path: str):
    """Classify *path* changed alone against the real tree (added when it is not on disk)."""
    target = CHECKOUT_ROOT / path
    on_disk = target.is_file()
    text = target.read_text(encoding="utf-8") if on_disk else "x = 1\n"
    change = gs.Change(path, "M" if on_disk else "A")
    return gs.classify([change], _at_head(path, text), "base", "head", _head_paths() | {path})


def _stability_lines(lines: "list[str]") -> "list[str]":
    """The `make` lines naming a stability goal, wherever the goal sits among the words."""
    return [
        line
        for line in lines
        if line.startswith("make ")
        and any(word.startswith("stability-") for word in line.split()[1:])
    ]


def test_the_stability_line_filter_reads_every_word_after_make():
    assert _stability_lines(["make COUNT=1 stability-unit", "make coverage"]) == [
        "make COUNT=1 stability-unit"
    ]


_UNIT_ONCE = "make stability-unit COUNT=1"
_UNIX_ONCE = "make stability-unix COUNT=1"
_TUNNEL_ONCE = "make stability-tunnel COUNT=1 CYCLES=2"
_EMBEDDED_ONCE = "make stability-embedded COUNT=1"
# (path, stability lines at the commit, at the tip). A src leaf's bed lane rides the tip (and
# a full commit column); a test-side area runs its lane at the commit, and at the tip only
# when the lane is a bed goal (`stability-unit` is hostless: nightly's).
_STABILITY_AREAS = [
    ("src/otto/link/model.py", [], [_UNIX_ONCE]),
    ("src/otto/tunnel/model.py", [], [_TUNNEL_ONCE]),
    ("src/otto/console.py", [], [_EMBEDDED_ONCE]),
    ("src/otto/link/__init__.py", [_UNIX_ONCE], [_UNIX_ONCE]),
    ("tests/e2e/tunnel_stability/test_churn.py", [_TUNNEL_ONCE], [_TUNNEL_ONCE]),
    ("tests/e2e/tunnel_stability/_harness.py", [_TUNNEL_ONCE], [_TUNNEL_ONCE]),
    ("tests/unit/host/test_app_shell_concurrency.py", [_UNIT_ONCE], []),
    ("tests/unit/host/test_session_concurrency.py", [_UNIT_ONCE], []),
    ("tests/unit/host/test_unix_host.py", [_UNIT_ONCE], []),
    ("tests/unit/monitor/test_collector_tunnel_soak.py", [_UNIT_ONCE], []),
    ("tests/integration/host/test_app_shell_stability_integration.py", [_UNIX_ONCE], [_UNIX_ONCE]),
    (
        "tests/integration/host/test_host_stability_contract.py",
        [_EMBEDDED_ONCE, _UNIX_ONCE],
        [_EMBEDDED_ONCE, _UNIX_ONCE],
    ),
    ("tests/integration/host/test_proxy_user_stability_integration.py", [_UNIX_ONCE], [_UNIX_ONCE]),
    ("tests/integration/host/test_session_stability_integration.py", [_UNIX_ONCE], [_UNIX_ONCE]),
]


def test_the_area_table_names_every_stability_file():
    assert set(gs.STABILITY_FILES) <= {path for path, _c, _t in _STABILITY_AREAS}


@pytest.mark.parametrize(
    ("path", "at_commit", "at_tip"), _STABILITY_AREAS, ids=[p for p, _c, _t in _STABILITY_AREAS]
)
def test_a_stability_area_runs_its_lane_once(path, at_commit, at_tip):
    """Each area's stability lane is one pass (COUNT=1; the tunnel tier also at its smoke
    depth, CYCLES=2), never the Makefile's soak: the soaks are nightly CI's and `make
    release`'s, never a commit's or a landing's."""
    scope = _real_scope(path)
    assert _stability_lines(gs.commands(scope, tip=False, base="origin/main")) == at_commit
    assert _stability_lines(gs.commands(scope, tip=True, base="origin/main")) == at_tip


@pytest.mark.parametrize(
    "path",
    [
        "tests/conftest.py",
        "tests/unit/cli/conftest.py",
        "tests/_fixtures/x.py",
        "src/otto/registry.py",
        "src/otto/host/unix.py",
        "src/otto/host/__init__.py",
        "Makefile",
        "tests/unit/scripts/test_gate_tip.py",
        "scripts/gate_tip.py",
        "uv.lock",
    ],
)
def test_a_path_outside_the_stability_areas_runs_no_stability_lane_and_no_repeat(path):
    """Neither column names a stability lane outside the areas, a full gate included, and
    no path selects `nox-unit-repeat`: nightly's unit-repeat job runs the isolation guard."""
    scope = _real_scope(path)
    for tip in (False, True):
        lines = gs.commands(scope, tip=tip, base="origin/main")
        assert _stability_lines(lines) == [], (tip, lines)
        assert not any("nox-unit-repeat" in line for line in lines), (tip, lines)


def test_a_marked_file_outside_the_tables_routes_by_its_mark():
    browser = "import pytest\n@pytest.mark.browser\ndef test_a(): pass\ndef test_b(): pass\n"
    scope = _scope(
        [gs.Change("tests/e2e/cov/test_new_browser.py", "A")],
        {("head", "tests/e2e/cov/test_new_browser.py"): browser},
    )
    assert scope.special == ["make dashboard"]
    assert scope.quick_paths == ["tests/e2e/cov"]
    stability = "import pytest\npytestmark = pytest.mark.stability\ndef test_a(): pass\n"
    scope = _scope(
        [gs.Change("tests/unit/host/test_new_soak.py", "A")],
        {("head", "tests/unit/host/test_new_soak.py"): stability},
    )
    assert scope.full_at_commit == [
        "tests/unit/host/test_new_soak.py: stability/chaos mark outside every lane's roots"
    ]
    assert scope.special == []
    assert scope.quick_paths == []


def test_a_pure_lane_file_runs_its_lane_only():
    """Every test carries `kmodcov` (module mark): quick's legs would select nothing → red."""
    pure = "import pytest\npytestmark = pytest.mark.kmodcov\ndef test_a(): pass\n"
    path = "tests/e2e/cov/test_kmodcov_toolchains_e2e.py"
    scope = _scope([gs.Change(path, "M")], {("base", path): pure, ("head", path): pure})
    assert scope.special == ["make kmodcov"]
    assert scope.quick_paths == []
    mixed = (
        "import pytest\n@pytest.mark.kmodcov\ndef test_a(): pass\n\n"
        "class TestPlain:\n    def test_b(self): pass\n"
    )
    scope = _scope([gs.Change(path, "M")], {("base", path): mixed, ("head", path): mixed})
    assert scope.special == ["make kmodcov"]
    assert scope.quick_paths == ["tests/e2e/cov"]


def test_a_special_file_that_is_structural_keeps_the_structural_class():
    scope = _scope(
        [gs.Change("tests/conformance/test_exec.py", "M")],
        {
            ("base", "tests/conformance/test_exec.py"): "def test_a(): pass\ndef test_b(): pass\n",
            ("head", "tests/conformance/test_exec.py"): "def test_a(): pass\n",
        },
    )
    assert scope.classes == [gs.TESTS_STRUCTURAL]
    assert scope.special == ["make conformance"]


def test_a_conftest_under_a_special_tree_adds_that_trees_lane_beside_the_escalation():
    """The full gate excludes the conformance and chaos tiers: a fixture change there owes
    the tree's own lane in both columns, as a test module in the tree would."""
    conformance = _scope([gs.Change("tests/conformance/conftest.py", "M")])
    assert conformance.classes == [gs.ESCALATE]
    assert conformance.special == ["make conformance"]
    assert conformance.special_tip == ["make conformance-bed"]
    chaos = _scope([gs.Change("tests/e2e/chaos/conftest.py", "M")])
    assert chaos.classes == [gs.ESCALATE]
    assert chaos.special == ["make chaos", "make chaos-embedded"]
    assert chaos.special_tip == ["make chaos", "make chaos-embedded"]
    helper = _scope([gs.Change("tests/e2e/chaos/_seed.py", "M")])
    assert helper.classes == [gs.FULL], "a helper keeps its own class"
    assert helper.special == ["make chaos", "make chaos-embedded"]
    plain = _scope([gs.Change("tests/unit/cli/conftest.py", "M")])
    assert plain.classes == [gs.ESCALATE]
    assert plain.special == []
    assert plain.special_tip == []


_ALIASED = (
    "import pytest\n"
    "_CASES = pytest.mark.parametrize('n', [1, 2])\n"
    "_A = pytest.mark.slow\n"
    "_B = pytest.mark.ssh\n"
    "_X = 3\n\n"
    "@_CASES\n"
    "def test_a(n): pass\n"
)


def test_a_changed_alias_definition_is_structural():
    assert gs.is_structural(_ALIASED, _ALIASED.replace("[1, 2]", "[1]"))
    assert not gs.is_structural(_ALIASED, _ALIASED.replace("_X = 3", "_X = 4"))


def test_swapping_one_mark_alias_for_another_is_structural():
    base = _ALIASED.replace("@_CASES", "@_A")
    assert gs.is_structural(base, base.replace("@_A", "@_B"))


def test_an_aliased_lane_mark_routes_like_a_direct_one():
    source = "import pytest\n_K = pytest.mark.kmodcov\n\n@_K\ndef test_a(): pass\n"
    assert gs.marker_names(source)["test_a"] == {"kmodcov"}
    path = "tests/e2e/cov/test_new_kmod.py"
    scope = _scope([gs.Change(path, "A")], {("head", path): source})
    assert scope.special == ["make kmodcov"]
    assert scope.quick_paths == []


_APPLIED_ALIAS = (
    "import pytest\n"
    "P = pytest.mark.parametrize\n"
    "_UNUSED = pytest.mark.parametrize('n', [1, 2])\n\n"
    "@P('x', [1, 2])\n"
    "def test_a(x): pass\n"
)


def test_an_alias_applied_as_a_call_keeps_its_own_arguments():
    """`@P("x", [1, 2])` with `P = pytest.mark.parametrize`: the call's arguments are the
    signature, so `[1, 2]` → `[1]` is structural, as it is for the spelled-out mark."""
    assert gs.marker_signature(_APPLIED_ALIAS)["test_a"] == ["pytest.mark.parametrize('x', [1, 2])"]
    assert gs.marker_names(_APPLIED_ALIAS)["test_a"] == {"parametrize"}
    assert gs.is_structural(_APPLIED_ALIAS, _APPLIED_ALIAS.replace("[1, 2])\ndef", "[1])\ndef"))


def test_an_unused_alias_is_not_part_of_the_signature():
    """No test applies `_UNUSED`: editing its arguments changes no test's marks."""
    edited = _APPLIED_ALIAS.replace("('n', [1, 2])", "('n', [1])")
    assert edited != _APPLIED_ALIAS
    assert not gs.is_structural(_APPLIED_ALIAS, edited)


def test_a_concatenated_pytestmark_is_fingerprinted_whole():
    """`A + B` and a starred list are not element lists the walker reads mark by mark:
    the whole assigned value (module names it references resolved) is the module slot,
    so any edit to it, or to a list it names, is structural."""
    added = "import pytest\npytestmark = [pytest.mark.slow] + [pytest.mark.timeout(5)]\n"
    added += "def test_a(): pass\n"
    assert gs.is_structural(added, added.replace("timeout(5)", "timeout(6)"))
    starred = (
        "import pytest\n_COMMON = [pytest.mark.timeout(5)]\n"
        "pytestmark = [*_COMMON, pytest.mark.slow]\ndef test_a(): pass\n"
    )
    assert gs.is_structural(starred, starred.replace("timeout(5)", "timeout(6)"))
    helper = "import pytest\ndef _marks(): return []\npytestmark = _marks()\ndef test_a(): pass\n"
    assert gs.is_structural(helper, helper.replace("pytestmark = _marks()", "pytestmark = []"))


@pytest.mark.parametrize(
    "pytestmark_source",
    [
        "_COMMON = [pytest.mark.kmodcov]\npytestmark = [*_COMMON, pytest.mark.slow]\n",
        "def _marks():\n    return [pytest.mark.kmodcov]\npytestmark = _marks()\n",
        "pytestmark = [pytest.mark.slow] + [pytest.mark.kmodcov]\n",
    ],
)
def test_an_unreadable_pytestmark_is_the_full_gate(pytestmark_source):
    """A mark the walker cannot read may be a lane mark quick deselects: the commit column
    is the full gate with the reason named, never quick over the package."""
    source = "import pytest\n" + pytestmark_source + "def test_a(): pass\n"
    assert gs._UNPARSABLE in gs.marker_names(source)["pytestmark"]
    path = "tests/unit/cov/test_new_unreadable.py"
    scope = _scope([gs.Change(path, "A")], {("head", path): source})
    assert scope.full_at_commit == [f"{path}: unreadable pytestmark"]
    assert scope.quick_paths == []


def test_an_unreadable_decorator_is_the_full_gate():
    """A decorator naming a module-level binding that is not a mark may stand for a lane
    mark the walker cannot see: the full gate, as for an unreadable pytestmark."""
    source = "import pytest\n_D = object()\n\n@_D\ndef test_a(): pass\n"
    path = "tests/unit/cov/test_new_decorated.py"
    scope = _scope([gs.Change(path, "A")], {("head", path): source})
    assert scope.full_at_commit == [f"{path}: unreadable pytestmark"]
    assert scope.quick_paths == []


@pytest.mark.parametrize(
    "marks", ["pytest.mark.kmodcov", "[pytest.mark.kmodcov]", "(pytest.mark.kmodcov,)"]
)
def test_a_parameter_level_lane_mark_routes_to_its_lane(marks):
    source = (
        "import pytest\n"
        f"@pytest.mark.parametrize('x', [pytest.param(1, marks={marks})])\n"
        "def test_a(x): pass\n"
    )
    assert "kmodcov" in gs.marker_names(source)["test_a"]
    path = "tests/unit/cov/test_new_param.py"
    scope = _scope([gs.Change(path, "A")], {("head", path): source})
    assert scope.special == ["make kmodcov"]
    assert scope.quick_paths == [], "every item carries kmodcov: quick's legs would select none"
    mixed = source.replace("[pytest.param(", "[2, pytest.param(")
    scope = _scope([gs.Change(path, "A")], {("head", path): mixed})
    assert scope.special == ["make kmodcov"]
    assert scope.quick_paths == ["tests/unit/cov"], "the unmarked parameter is quick's"


def test_a_parameter_without_marks_changes_nothing():
    plain = "import pytest\n@pytest.mark.parametrize('x', [1])\ndef test_a(x): pass\n"
    wrapped = plain.replace("[1]", "[pytest.param(1, id='one')]")
    assert gs.marker_names(wrapped) == gs.marker_names(plain) == {"test_a": {"parametrize"}}
    path = "tests/unit/cov/test_new_plain.py"
    scope = _scope([gs.Change(path, "A")], {("head", path): wrapped})
    assert scope.special == []
    assert scope.quick_paths == ["tests/unit/cov"]


def test_nested_classes_merge_every_enclosing_class_mark():
    source = (
        "import pytest\n"
        "@pytest.mark.kmodcov\n"
        "class TestA:\n"
        "    class TestB:\n"
        "        def test_c(self): pass\n"
    )
    assert not gs._has_tests_outside(source, {"kmodcov"})
    plain = source.replace("@pytest.mark.kmodcov\n", "")
    assert gs._has_tests_outside(plain, {"kmodcov"})


def _tracked(prefix: str) -> "list[str]":
    """Tracked paths under *prefix*, NUL-delimited, with the suite's hermetic git env."""
    out = subprocess.run(
        ["git", "ls-files", "-z", "--", prefix],
        cwd=CHECKOUT_ROOT,
        capture_output=True,
        text=True,
        check=True,
        env=git_env(CHECKOUT_ROOT),
    ).stdout
    return [p for p in out.split("\0") if p]


def _head_paths() -> "set[str]":
    return set(_tracked("."))


@functools.cache
def _each_test_module_alone() -> "Mapping[str, gs.Scope]":
    """The scope of every tracked test module, changed alone, by path.

    The tests that ask something of every module share it, and one xdist group keeps them in
    one worker: classifying them all takes most of a minute on a CI runner.
    """
    head = _head_paths()
    return types.MappingProxyType(
        {
            path: gs.classify(
                [gs.Change(path, "M")],
                _at_head(path, (CHECKOUT_ROOT / path).read_text(encoding="utf-8")),
                "base",
                "head",
                head,
            )
            for path in _tracked("tests")
            if gs._is_test_module(path)
        }
    )


def _at_head(changed: str, text: "str | None"):
    """A reader for the real tree: `text` for the changed path, the file on disk otherwise."""

    def read(_rev: str, path: str) -> "str | None":
        if path == changed:
            return text
        target = CHECKOUT_ROOT / path
        return target.read_text(encoding="utf-8") if target.is_file() else None

    return read


def test_every_src_path_has_a_row():
    missing = [
        path
        for path in _tracked("src/otto")
        if gs.classify_path(path) is None
        or (gs.classify_path(path) == gs.SRC_LEAF and gs._src_key(path) not in gs.UNIT_TREES)
    ]
    assert not missing, "src paths with no row (add to UNIT_TREES or TRIGGER_*):\n  " + "\n  ".join(
        missing
    )


def test_every_standalone_unit_module_named_for_a_package_is_in_its_row():
    """A standalone `tests/unit/test_<...>.py` whose name carries a package's key tests that
    package: a leaf change to the package must run it, so the key's row holds the file or a
    directory above it. Tokens are the basename split on `_` (`test`/`py` dropped)."""
    missing = []
    for path in _tracked("tests/unit"):
        parts = path.split("/")
        if len(parts) != _STANDALONE_DEPTH or not gs._is_test_module(path):
            continue
        tokens = set(parts[-1].removesuffix(".py").split("_")) - {"test", "py"}
        for key, row in gs.UNIT_TREES.items():
            if key in tokens and not any(path == r or path.startswith(r + "/") for r in row):
                missing.append(f"{key}: {path}")
    assert missing == [], "add each module to its package's UNIT_TREES row:\n  " + "\n  ".join(
        missing
    )


_STANDALONE_DEPTH = 3  # tests/unit/test_x.py


def _src_leaf_quick(path: str) -> "list[str]":
    """The `quick` roots a one-line change to `path` gets against the real tree."""
    scope = gs.classify(
        [gs.Change(path, "M")], _at_head(path, "x = 1\n"), "base", "head", _head_paths()
    )
    return scope.quick_paths


_RIDERS = [
    "tests/unit/api_snapshot",
    "tests/unit/import_budget",
    "tests/unit/init/test_init_templates.py",
    "tests/unit/test_declared_additions.py",
    "tests/unit/test_error_base.py",
]


def test_a_kmodcov_change_runs_its_direct_tests():
    # the row's family-marked modules (collate, cov dir param, the guest images and their wait,
    # kernel columns, matrix, the no-kbuild example, provision)
    # hold nothing quick's legs select: `make quick-guards`, which a src-leaf commit runs, is theirs
    assert _src_leaf_quick("src/otto/kmodcov/library.py") == sorted(
        [
            "tests/e2e/cov",
            "tests/integration/cov",
            "tests/unit/cov",
            "tests/unit/host/test_kmod_tool_kind.py",
            "tests/unit/host/test_kmodcov_guest_lab_entries.py",
            "tests/unit/host/test_kmodcov_guest_session.py",
            "tests/unit/scripts/test_build_kmodcov_guest_cli.py",
            "tests/unit/test_kmodcov_cells_data.py",
            "tests/unit/test_kmodcov_compat_overrides.py",
            "tests/unit/test_kmodcov_export.py",
            "tests/unit/test_kmodcov_guest_kernel_log.py",
            "tests/unit/test_kmodcov_methods_data.py",
            "tests/unit/test_kmodcov_override.py",
            "tests/unit/test_kmodcov_plt32_rewrite.py",
            "tests/unit/test_kmodcov_toolchains_control.py",
            *_RIDERS,
        ]
    )


def test_an_edit_to_the_kmodcov_example_runs_the_kmodcov_row_and_the_docs():
    path = "docs/examples/kmodcov-clang-nokbuild/build.sh"
    assert _src_leaf_quick(path) == _src_leaf_quick("src/otto/kmodcov/library.py")
    scope = gs.classify(
        [gs.Change(path, "M")], _at_head(path, "x = 1\n"), "base", "head", _head_paths()
    )
    assert gs.DOCS in scope.classes
    # the example's own tests are of the guards
    assert "make quick-guards" in gs.commands(scope, tip=False, base="origin/main")


def test_a_fleet_change_runs_its_direct_tests():
    assert _src_leaf_quick("src/otto/fleet.py") == sorted(
        [
            "tests/unit/fleet",
            "tests/unit/test_lab_facade.py",
            *_RIDERS,
        ]
    )


def test_a_project_change_runs_its_direct_tests():
    # the row's interpreter-agnostic test_project_scaffold_policy.py is quick-guards', not quick's
    assert _src_leaf_quick("src/otto/project/actions.py") == sorted(
        [
            "tests/unit/project",
            "tests/unit/test_fake_project_fixture.py",
            "tests/unit/test_project_instruction_table.py",
            "tests/unit/test_project_scaffold_fixture.py",
            *_RIDERS,
        ]
    )


def test_a_cli_change_runs_its_direct_tests():
    assert _src_leaf_quick("src/otto/cli/expose.py") == sorted(
        [
            "tests/e2e/cli",
            "tests/unit/cli",
            "tests/unit/test_cli_exposed_output_dir.py",
            "tests/unit/test_utils_cli_markers.py",
            *_RIDERS,
        ]
    )


@pytest.mark.xdist_group("lane_leg_membership")
def test_every_tracked_test_module_classifies_to_a_runnable_scope():
    """Every test module, changed alone: a class, and either quick roots that hold a test
    at head, guard files, a special lane, or a stated full-gate reason — never nothing.

    This pins that an answer EXISTS; whether the answer's lanes select the module's items
    is the census's question (`test_every_collected_item_is_selected_by_the_oracles_commit_lanes`).
    """
    head = _head_paths()
    silent = []
    for path, scope in _each_test_module_alone().items():
        runs = scope.quick_paths or scope.guard_files or scope.special or scope.full_at_commit
        if not runs or any(not gs._holds_a_test(p, head) for p in scope.quick_paths):
            silent.append(f"{path}: {scope}")
    assert silent == [], "\n".join(silent)


def test_every_special_glob_matches_a_tracked_test_module():
    tracked = [p for p in _tracked("tests") if gs._is_test_module(p)]
    empty = [
        glob for glob, _a, _b in gs.SPECIAL_TREES if not any(gs._match(p, (glob,)) for p in tracked)
    ]
    assert empty == [], f"special rows matching no tracked test module: {empty}"


def test_every_other_tree_scripts_web_docs_and_build_file_has_a_row():
    probes = {
        "scripts/x.py",
        "web/src/x.ts",
        "docs/x.md",
        "README.md",
        "Makefile",
        "noxfile.py",
        "pyproject.toml",
        ".coveragerc",
        ".github/workflows/ci.yml",
        ".github/workflows/nightly.yml",
        ".githooks/pre-push",
    }
    unknown = sorted(p for p in probes if gs.classify_path(p) is None)
    assert unknown == [], unknown


def test_every_workflow_file_has_a_row():
    """A new workflow must join WORKFLOW_ROWS (or, like ci.yml, the build files), or it is a
    stray path that sends its commit to the full gate and its tip to the bed half (#952)."""
    workflows = sorted(
        p.relative_to(CHECKOUT_ROOT).as_posix()
        for p in (CHECKOUT_ROOT / ".github" / "workflows").iterdir()
        if p.suffix in (".yml", ".yaml")
    )
    assert workflows, "premise: the checkout has workflow files"
    stray = [p for p in workflows if p not in gs.WORKFLOW_ROWS and p not in gs.BUILD_FILES]
    assert stray == [], f"workflows with no row: {stray}"
    gone = sorted(path for path in gs.WORKFLOW_ROWS if not (CHECKOUT_ROOT / path).is_file())
    assert gone == [], f"rows naming files that do not exist: {gone}"


def test_the_workflow_readers_row_is_every_reader_in_the_test_tree():
    """A new reader of the workflows must join the row, or a workflow edit under-gates it."""
    sources = {
        p: (CHECKOUT_ROOT / p).read_text()
        for p in _head_paths()
        if p.startswith("tests/") and p.endswith(".py")
    }
    assert gs.workflow_readers(sources) == gs.WORKFLOW_READERS
    for rows in gs.WORKFLOW_ROWS.values():
        assert rows == gs.WORKFLOW_READERS, "two readers enumerate every workflow"


def test_the_reader_census_is_one_function_for_matrices_and_workflows():
    sources = {
        "tests/unit/test_reads.py": 'P = ".github/workflows"\n',
        "tests/unit/test_pin.py": "from scripts import gate_scope\nP = '.github/workflows'\n",
        "tests/unit/test_unparsable.py": "def test_a(:\n    'workflows'\n",
        "tests/_fixtures/workflows.py": "workflows = 1\n",
    }
    assert gs.workflow_readers(sources) == gs.readers_of(sources, ["workflows"])
    assert gs.workflow_readers(sources) == [
        "tests/unit/test_reads.py",
        "tests/unit/test_unparsable.py",
    ]


_WORKFLOW_QUICK = (
    'make quick PATHS="tests/unit/host/test_busybox_artifacts.py '
    "tests/unit/host/test_cut_sweep_shards.py "
    "tests/unit/scripts/test_build_kmodcov_guest_cli.py "
    "tests/unit/scripts/test_canary_collection_failure.py "
    'tests/unit/test_jsonnet_markers.py"'
)


@pytest.mark.parametrize("workflow", sorted(gs.WORKFLOW_ROWS))
def test_a_workflow_routes_to_the_guards_that_pin_it_not_the_full_gate(workflow):
    scope = gs.classify(
        [gs.Change(workflow, "M")], _at_head(workflow, "on: push\n"), "base", "head", _head_paths()
    )
    assert scope.classes == [gs.WORKFLOW]
    assert scope.full_at_commit == []
    assert scope.unknown == []
    commit = gs.commands(scope, tip=False, base="origin/main")
    assert commit == [
        "make check-breaking",
        "make check-vocabulary",
        _WORKFLOW_QUICK,
        "make quick-guards",
    ]
    assert not set(gs.FULL_GATE) & set(commit)
    assert gs.commands(scope, tip=True, base="origin/main") == ["make check-breaking"]


def test_a_workflow_beside_a_src_file_adds_its_readers_to_the_src_column():
    workflow, src = ".github/workflows/nightly.yml", "src/otto/cli/expose.py"
    head = _head_paths()
    scope = gs.classify(
        [gs.Change(workflow, "M"), gs.Change(src, "M")],
        _at_head(workflow, "on: push\n"),
        "base",
        "head",
        head,
    )
    assert scope.classes == [gs.SRC_LEAF, gs.WORKFLOW]
    assert scope.full_at_commit == []
    assert "tests/unit/host/test_busybox_artifacts.py" in scope.quick_paths
    assert "tests/unit/cli" in scope.quick_paths
    commit = gs.commands(scope, tip=False, base="origin/main")
    assert commit.count("make quick-guards") == 1
    assert not set(gs.FULL_GATE) & set(commit)
    tip = gs.commands(scope, tip=True, base="origin/main")
    assert "make coverage-bed" in tip, "the src file, not the workflow, reaches the bed half"


def test_a_workflow_beside_ci_yml_keeps_ci_ymls_escalation():
    workflow, ci = ".github/workflows/nightly.yml", ".github/workflows/ci.yml"
    scope = gs.classify(
        [gs.Change(workflow, "M"), gs.Change(ci, "M")],
        _at_head(workflow, "on: push\n"),
        "base",
        "head",
        _head_paths(),
    )
    assert scope.classes == [gs.ESCALATE, gs.WORKFLOW]
    commit = gs.commands(scope, tip=False, base="origin/main")
    assert set(gs.FULL_GATE) <= set(commit)
    assert "make quick-guards" in commit
    assert "make coverage-bed" in gs.commands(scope, tip=True, base="origin/main")


def test_a_workflow_whose_readers_are_gone_is_a_full_gate():
    workflow = ".github/workflows/nightly.yml"
    scope = _scope([gs.Change(workflow, "M")], {}, head_paths={workflow})
    assert scope.quick_paths == []
    assert any("no surviving reader" in reason for reason in scope.full_at_commit)


@pytest.mark.parametrize(
    ("path", "cls"),
    [
        (".github/workflows/nightly.yml", gs.WORKFLOW),
        ("schemas/kmodcov_matrix.json", gs.TESTS_LEAF),
    ],
)
def test_a_reader_row_with_no_readers_is_no_surviving_reader(monkeypatch, path, cls):
    """An empty row is still a row: it never falls through to the other routes."""
    monkeypatch.setitem(gs.READER_ROWS, path, [])
    scope = _scope([gs.Change(path, "M")], {}, head_paths=_head_paths())
    assert scope.classes == [cls]
    assert scope.unknown == []
    assert scope.full_at_commit == [f"{path}: no surviving reader"]


def test_a_workflow_beside_a_script_runs_its_readers_and_names_no_tip_lane():
    workflow, script = ".github/workflows/nightly.yml", "scripts/gate_scope.py"
    scope = gs.classify(
        [gs.Change(workflow, "M"), gs.Change(script, "M")],
        _at_head(workflow, "on: push\n"),
        "base",
        "head",
        _head_paths(),
    )
    assert scope.classes == [gs.SCRIPTS, gs.WORKFLOW]
    assert scope.full_at_commit == []
    commit = gs.commands(scope, tip=False, base="origin/main")
    assert _WORKFLOW_QUICK in commit, "the workflow's readers run though no test class does"
    assert "make quick-guards" in commit
    assert not set(gs.FULL_GATE) & set(commit)
    assert gs.commands(scope, tip=True, base="origin/main") == ["make check-breaking"]


def test_every_path_and_lane_the_tables_name_exists():
    paths = (
        {p for trees in gs.UNIT_TREES.values() for p in trees}
        | set(gs.GUARD_RIDERS)
        | set(gs.STABILITY_FILES)
        | set(gs.WORKFLOW_READERS)
    )
    missing = sorted(p for p in paths if not (CHECKOUT_ROOT / p).exists())
    assert missing == [], f"rows naming paths that do not exist: {missing}"
    makefile = (CHECKOUT_ROOT / "Makefile").read_text()
    commands = [
        *(c for lanes in gs.STABILITY_FILES.values() for c in lanes),
        *gs.LANE_MARKERS.values(),
        *gs.FULL_GATE,
    ]
    commands += [c for _g, a, b in gs.SPECIAL_TREES for c in (*a, *b) if c != gs.FULL]
    lanes = {cmd.split()[1] for cmd in commands if cmd.startswith("make ")}
    lanes |= {lane.split()[1] for lanes_ in gs.BED_LANES.values() for lane in lanes_}
    missing_lanes = sorted(
        name for name in lanes if not re.search(rf"^{re.escape(name)}:", makefile, re.MULTILINE)
    )
    assert missing_lanes == [], missing_lanes
    assert set(gs.LANE_COVERS) >= {c for lanes in gs.STABILITY_FILES.values() for c in lanes} | set(
        gs.LANE_MARKERS.values()
    )


def test_the_stability_files_are_the_lanes_own():
    from tests.unit.test_lane_invariants import _STABILITY_UNIT_FILES, _STABILITY_UNIX_FILES

    unit, unix = gs.stability_once("stability-unit"), gs.stability_once("stability-unix")
    assert {p for p, lanes in gs.STABILITY_FILES.items() if unit in lanes} == set(
        _STABILITY_UNIT_FILES
    )
    assert {p for p, lanes in gs.STABILITY_FILES.items() if unix in lanes} == set(
        _STABILITY_UNIX_FILES
    )


def test_removing_a_special_row_changes_the_routing(monkeypatch):
    """Control for the classifier: without the busybox row the tree's module is a plain leaf
    and routes to quick over itself (a tree-level file is its own root). The oracle census
    (`test_the_census_reddens_when_a_lane_row_is_removed`) is what turns that into a red:
    quick's legs deselect every `busybox` item."""
    monkeypatch.setattr(
        gs, "SPECIAL_TREES", [r for r in gs.SPECIAL_TREES if not r[0].startswith("tests/busybox/")]
    )
    head = _head_paths()
    path = next(p for p in _tracked("tests/busybox") if gs._is_test_module(p))
    scope = gs.classify(
        [gs.Change(path, "M")], _at_head(path, "def test_a(): pass\n"), "base", "head", head
    )
    assert scope.special == [], "the control did not change the routing"
    assert scope.quick_paths == [path], "the control did not change the routing"


def _stamps_a_bed_lane(p: "gs.Plan") -> bool:
    """Whether a stamped lane of *p* takes the bed lease."""
    return any(gs.is_bed(key) for key in p.stamped)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True, env=git_env(repo)
    ).stdout


def _repo(tmp_path: Path) -> Path:
    """main with two commits; a feature branch with two commits on top; origin/main is main."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "pyproject.toml").write_text('[tool.pytest.ini_options]\ntestpaths = ["tests"]\n')
    (repo / "docs").mkdir()
    (repo / "tests/unit/cli").mkdir(parents=True)
    (repo / "src/otto/cli").mkdir(parents=True)
    (repo / "tests/e2e/cli").mkdir(parents=True)
    (repo / "docs/a.md").write_text("a\n")
    (repo / "tests/unit/cli/test_a.py").write_text("def test_a(): pass\n")
    (repo / "tests/e2e/cli/test_e.py").write_text("def test_e(): pass\n")
    (repo / "src/otto/cli/x.py").write_text("x = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    (repo / "README.md").write_text("r\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base 2")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "checkout", "-qb", "feature")
    (repo / "docs/a.md").write_text("a b\n")
    _git(repo, "commit", "-qam", "docs")
    (repo / "src/otto/cli/x.py").write_text("x = 2\n")
    (repo / "tests/unit/cli/test_a.py").write_text("def test_a(): pass\ndef test_b(): pass\n")
    _git(repo, "commit", "-qam", "src+test")
    return repo


def _closed_environ(monkeypatch: pytest.MonkeyPatch, repo: Path) -> "dict[str, str]":
    """Replace the WHOLE ambient environment with `git_env(repo)` for the test's duration.

    `git_env` is complete and must never be merged over os.environ (gitrepo.py:39-40):
    an ambient GIT_DIR, GIT_WORK_TREE or GIT_CONFIG_* would otherwise reach every git the
    script — and `gate_stamp_common.tree_state`, which takes no env — spawns in-process.
    """
    closed = git_env(repo)
    for key in list(os.environ):
        monkeypatch.delenv(key, raising=False)
    for key, value in closed.items():
        monkeypatch.setenv(key, value)
    return closed


def _main(monkeypatch: pytest.MonkeyPatch, repo: Path, *args: str) -> int:
    """The script's main under a closed environment: its own spawns get `env=`, and the
    spawns it cannot parameterize (`tree_state`) inherit the same closed os.environ."""
    closed = _closed_environ(monkeypatch, repo)
    return gs.main(["--repo", str(repo), *args], env=closed)


_SCOPE_FIELDS = [
    "quick", "guards", "packages", "files", "paths", "special", "special_tip", "bed",
    "unknown", "full_commit", "bed_modules",
]  # fmt: skip


def _s(classes, **fields):
    """A Scope by keyword, in field order; `paths` defaults to `files` (nothing deleted)."""
    unknown = set(fields) - set(_SCOPE_FIELDS)
    if unknown:
        raise TypeError(f"unknown Scope field(s): {sorted(unknown)}")
    given = {name: list(fields.get(name, [])) for name in _SCOPE_FIELDS}
    if "paths" not in fields:
        given["paths"] = list(given["files"])
    return gs.Scope(list(classes), *(given[name] for name in _SCOPE_FIELDS))


def test_commands_for_each_class():
    base = "origin/main"
    cb = "make check-breaking"
    cv = "make check-vocabulary"
    assert gs.commands(_s([gs.NONE]), tip=False, base=base) == [cb]
    assert gs.commands(_s([gs.NONE]), tip=True, base=base) == [cb]
    assert gs.commands(_s([gs.NONE]), tip=False, base="main") == [
        "make check-breaking RANGE=main..HEAD"
    ]
    docs = _s([gs.DOCS], files=["docs/a.md"])
    assert gs.commands(docs, tip=False, base=base) == [cb, cv, "make docs"]
    assert gs.commands(docs, tip=True, base=base) == [cb], "the docs build is CI's"
    web = _s([gs.WEB], files=["web/src/App.tsx"])
    assert gs.commands(web, tip=False, base=base) == [cb, cv, "make check-ts", "make test-ts"]
    assert gs.commands(web, tip=True, base=base) == [cb], "TypeScript is CI's"
    leaf = _s([gs.TESTS_LEAF], quick=["tests/unit/cli"], files=["tests/unit/cli/test_a.py"])
    assert gs.commands(leaf, tip=False, base=base) == [
        cb,
        cv,
        'make quick PATHS="tests/unit/cli"',
        "uv run ruff check tests/unit/cli/test_a.py",
        "make lint-arch",
    ]
    assert gs.commands(leaf, tip=True, base=base) == [cb], "the static lanes are CI's"
    bed_leaf = _s(
        [gs.TESTS_LEAF],
        quick=["tests/integration/cli"],
        files=["tests/integration/cli/test_a.py"],
        bed_modules=["tests/integration/cli/test_a.py"],
    )
    assert gs.commands(bed_leaf, tip=True, base=base) == [cb, "make coverage-bed"]
    structural = _s(
        [gs.TESTS_STRUCTURAL], quick=["tests/unit/cli"], files=["tests/unit/cli/test_a.py"]
    )
    assert gs.commands(structural, tip=False, base=base) == [
        cb,
        cv,
        'make quick PATHS="tests/unit/cli"',
        "uv run ruff check tests/unit/cli/test_a.py",
        "make lint-arch",
        "make quick-guards",
    ]
    guard = _s(
        [gs.TESTS_LEAF],
        guards=["tests/unit/test_lane_invariants.py"],
        files=["tests/unit/test_lane_invariants.py"],
    )
    assert gs.commands(guard, tip=False, base=base) == [
        cb,
        cv,
        "uv run ruff check tests/unit/test_lane_invariants.py",
        "make lint-arch",
        "make quick-guards",
    ]
    src = _s(
        [gs.SRC_LEAF],
        quick=["tests/unit/host", *gs.GUARD_RIDERS],
        packages=["host"],
        files=["src/otto/host/unix.py"],
        bed=["make conformance-bed"],
    )
    assert gs.commands(src, tip=False, base=base) == [
        cb,
        cv,
        f'make quick PATHS="{" ".join(["tests/unit/host", *gs.GUARD_RIDERS])}"',
        "uv run ty check src/otto/host/unix.py",
        "uv run ruff check src/otto/host/unix.py",
        "make lint-arch",
        "make quick-guards",
    ]
    assert gs.commands(src, tip=True, base=base) == [
        cb,
        "make coverage-bed",
        "make conformance-bed",
    ], "a src-leaf tip: the bed half of coverage, its bed lane"
    whole = _s([gs.SRC_LEAF], quick=["tests/unit"], packages=["utils"], files=["src/otto/utils.py"])
    assert gs.commands(whole, tip=True, base=base) == [cb, "make coverage-bed"], (
        "a whole-unit-tree row is a src-leaf tip like any other"
    )
    scripts = _s([gs.SCRIPTS], files=["scripts/gate_tip.py"])
    assert gs.commands(scripts, tip=False, base=base) == [
        cb,
        cv,
        "make quick-guards",
        "uv run ty check --extra-search-path . scripts/gate_tip.py",
        "uv run ruff check scripts/gate_tip.py",
    ]
    assert gs.commands(scripts, tip=True, base=base) == [cb], (
        "a script only hostless tests exercise takes no lease"
    )
    bed_script = _s([gs.SCRIPTS], files=["scripts/bed_lease.py"])
    assert gs.commands(bed_script, tip=True, base=base) == [cb, "make coverage-bed"]
    esc = _s([gs.ESCALATE], files=["Makefile"], bed=["make stability-unix COUNT=1"])
    assert gs.commands(esc, tip=False, base=base) == [
        cb,
        cv,
        *gs.FULL_GATE,
        "make stability-unix COUNT=1",
        "make quick-guards",
    ]
    assert gs.commands(esc, tip=True, base=base) == [
        cb,
        "make coverage-bed",
        "make stability-unix COUNT=1",
    ]
    # the isolation guard is nightly's unit-repeat job: a conftest, a fixture or
    # the registry, deleted or not, adds no line to the full gate in either column
    for paths in (
        ["tests/conftest.py"],
        ["tests/unit/cli/conftest.py"],
        ["tests/_fixtures/old.py"],
        ["src/otto/registry.py"],
    ):
        for files in (paths, []):
            rider = _s([gs.ESCALATE], files=files, paths=paths)
            assert gs.commands(rider, tip=False, base=base) == [cb, cv, *gs.FULL_GATE], paths
            assert gs.commands(rider, tip=True, base=base) == [cb, "make coverage-bed"], paths
    full = _s(
        [gs.DOCS, gs.FULL],
        files=["docs/a.md", "uv.lock"],
        unknown=["uv.lock"],
        full_commit=["no row: uv.lock"],
    )
    assert gs.commands(full, tip=False, base=base) == [cb, cv, *gs.FULL_GATE], (
        "the full gate already runs `make docs`"
    )
    special = _s(
        [gs.TESTS_LEAF],
        files=["tests/conformance/test_x.py"],
        special=["make conformance"],
        special_tip=["make conformance-bed"],
    )
    assert gs.commands(special, tip=False, base=base) == [
        cb,
        cv,
        "uv run ruff check tests/conformance/test_x.py",
        "make lint-arch",
        "make conformance",
    ]
    assert gs.commands(special, tip=True, base=base) == [cb, "make conformance-bed"]
    hostless_special = _s(
        [gs.TESTS_LEAF],
        files=["tests/busybox/test_x.py"],
        special=["make busybox"],
        special_tip=["make busybox"],
    )
    assert gs.commands(hostless_special, tip=True, base=base) == [cb], (
        "a special row whose goal is not a bed goal stays at the commit"
    )


def test_a_full_column_keeps_the_special_lanes():
    """`make coverage-bed` selects the bed half only (integration and embedded items within
    M_COVERAGE, which excludes conformance): a Makefile change beside a conformance test
    change still owes `make conformance`."""
    base = "origin/main"
    both = _s(
        [gs.ESCALATE, gs.TESTS_LEAF],
        files=["Makefile", "tests/conformance/test_x.py"],
        special=["make conformance"],
        special_tip=["make conformance-bed"],
    )
    assert gs.commands(both, tip=False, base=base) == [
        cb := "make check-breaking",
        "make check-vocabulary",
        *gs.FULL_GATE,
        "make quick-guards",
        "make conformance",
    ]
    assert gs.commands(both, tip=True, base=base) == [
        cb,
        "make coverage-bed",
        "make conformance-bed",
    ]


def test_the_union_composes_every_class_before_deduplication():
    base = "origin/main"
    mixed = _s(
        [gs.SRC_LEAF, gs.WEB, gs.DOCS],
        quick=["tests/unit/cli"],
        packages=["cli"],
        files=["src/otto/cli/x.py", "web/src/App.tsx", "docs/a.md"],
    )
    at_tip = gs.commands(mixed, tip=True, base=base)
    assert at_tip == ["make check-breaking", "make coverage-bed"], at_tip
    at_commit = gs.commands(mixed, tip=False, base=base)
    assert at_commit == [
        "make check-breaking",
        "make check-vocabulary",
        'make quick PATHS="tests/unit/cli"',
        "uv run ty check src/otto/cli/x.py",
        "uv run ruff check src/otto/cli/x.py",
        "make lint-arch",
        "make quick-guards",
        "make docs",
        "make check-ts",
        "make test-ts",
    ], at_commit
    escalated = _s([gs.ESCALATE, gs.WEB], files=["Makefile", "web/src/App.tsx"])
    assert gs.commands(escalated, tip=False, base=base) == [
        "make check-breaking",
        "make check-vocabulary",
        *gs.FULL_GATE,
        "make quick-guards",
        "make test-ts",
    ], "the full gate's own `make check-ts` is not run a second time"
    assert gs.commands(escalated, tip=True, base=base) == [
        "make check-breaking",
        "make coverage-bed",
    ]


# Lines outside the census's scope: check-breaking, docs, check-ts and collect-check run no
# Python test leg this census reads (check-ts is the TypeScript gate; collect-check only
# collects). `check-python` and `lint-arch` DO reach pytest (the ast-grep rule tests,
# `lint-arch`) and are walked like any lane.
_OUT_OF_SCOPE_LINES = frozenset({"check-breaking", "docs", "check-ts", "collect-check"})
# The emitted lines that run no pytest: the type checker and the linter over changed files.
_NO_PYTEST_PREFIXES = ("uv run ty check ", "uv run ruff check ")


def _quick_legs(makefile: str, roots: "list[str]") -> "list[_Leg]":
    """`make quick PATHS="<roots>"`'s legs, read from the quick target's live recipe.

    `$(PATHS)` is substituted with the concrete roots, and the invocations go through the
    same reader as every reached lane, so a `-k`, `--deselect` or `--ignore` in the recipe is
    refused and an edited `-m` is what the census evaluates.
    """
    invocations = []
    for tokens in _makefile_pytest_invocations("\n".join(makefile_live_recipe(makefile, "quick"))):
        assert _PATHS_TOKEN in tokens, f"a quick leg without {_PATHS_TOKEN}: {' '.join(tokens)}"
        at = tokens.index(_PATHS_TOKEN)
        invocations.append([*tokens[:at], *roots, *tokens[at + 1 :]])
    assert invocations, "the census found no pytest leg in the quick recipe"
    return _legs_including_markerless(
        "Makefile:quick", invocations, _makefile_marker_variables(makefile)
    )


def _oracle_legs(lines: "list[str]", makefile: str) -> "list[_Leg]":
    """The pytest legs the oracle's commands run.

    `make quick` is read from its recipe in *makefile* (`$(PATHS)` substituted); every
    other `make <x>` is the legs `make <x>` reaches (nox sessions included). Only the ty
    and ruff lines run no pytest. A line this reader does not know is an error, never a
    skip: the oracle emits no bare `nox` line since the hostless matrix moved to the
    pull request's CI (#795).
    """
    legs: "list[_Leg]" = []
    for line in lines:
        if line.startswith('make quick PATHS="'):
            legs += _quick_legs(makefile, line[len('make quick PATHS="') : -1].split())
        elif line.startswith("make ") and line.split()[1] not in _OUT_OF_SCOPE_LINES:
            legs += make_legs(line.split()[1])
        elif line.startswith(_NO_PYTEST_PREFIXES) or (
            line.startswith("make ") and line.split()[1] in _OUT_OF_SCOPE_LINES
        ):
            continue
        else:
            raise AssertionError(
                f"the census does not know what `{line}` runs — teach _oracle_legs"
            )
    return legs


def _ci_hostless_legs() -> "list[_Leg]":
    """The pull request's hostless legs on the primary Python, read from the noxfile
    as the partition pin (`test_lane_invariants`) reads them."""
    return primary_ci_legs()


@functools.cache
def _items_by_path(collect) -> "dict[str, list]":
    """The collection's items grouped by file, built once per collection (#1253).

    The commit census asks for one file's items for every tracked test module; scanning the
    whole collection each time was quadratic in the tree's size.
    """
    grouped: "dict[str, list]" = {}
    for item in collect(()):
        grouped.setdefault(item.path, []).append(item)
    return grouped


def _uncovered(
    path: str, lines: "list[str]", collect, makefile: str, *, ci: "list[_Leg] | None" = None
) -> "list[str]":
    """Node ids collected in *path* that no emitted leg selects — full gate or not.

    *ci* adds the pull request's hostless legs as a venue: the commit's full column runs no
    hostless suite locally, CI does.
    """
    legs = [*_oracle_legs(lines, makefile), *(ci or [])]
    items = _items_by_path(collect).get(path, [])
    selected = _selected_node_ids(legs, items)
    return [item.nodeid for item in items if item.nodeid not in selected]


@pytest.mark.timeout(LANE_LEG_TIMEOUT_S)
@pytest.mark.xdist_group("lane_leg_membership")
def test_every_collected_item_is_selected_by_the_oracles_commit_lanes(collect_marker_sets):
    """THE CENSUS. For every tracked test module changed alone, the commit column's
    legs — the full gate's included — or the pull request's hostless CI legs (the venue of
    the hostless half a full column no longer runs locally) select every item pytest
    collects in it."""
    makefile = (CHECKOUT_ROOT / "Makefile").read_text()
    ci = _ci_hostless_legs()
    gaps = []
    for path, scope in _each_test_module_alone().items():
        lines = gs.commands(scope, tip=False, base="origin/main")
        gaps += [
            f"{nodeid}  ← {lines}"
            for nodeid in _uncovered(path, lines, collect_marker_sets, makefile, ci=ci)
        ]
    assert gaps == [], f"{len(gaps)} item(s) no emitted lane selects:\n  " + "\n  ".join(gaps[:60])


@pytest.mark.timeout(LANE_LEG_TIMEOUT_S)
@pytest.mark.xdist_group("lane_leg_membership")
def test_the_census_reddens_when_a_lane_row_is_removed(collect_marker_sets, monkeypatch):
    """Negative control through the SAME checker: without the busybox row (the tree row AND the
    `busybox` mark route that would otherwise still reach the lane) the module routes to
    quick, whose legs deselect every `busybox` item — the census must report them."""
    monkeypatch.setattr(
        gs, "SPECIAL_TREES", [r for r in gs.SPECIAL_TREES if not r[0].startswith("tests/busybox/")]
    )
    monkeypatch.setattr(
        gs, "LANE_MARKERS", {k: v for k, v in gs.LANE_MARKERS.items() if k != "busybox"}
    )
    head = _head_paths()
    makefile = (CHECKOUT_ROOT / "Makefile").read_text()
    path = next(p for p in _tracked("tests/busybox") if gs._is_test_module(p))
    text = (CHECKOUT_ROOT / path).read_text(encoding="utf-8")
    scope = gs.classify([gs.Change(path, "M")], _at_head(path, text), "base", "head", head)
    lines = gs.commands(scope, tip=False, base="origin/main")
    assert any(line.startswith("make quick PATHS") for line in lines)
    assert "make busybox" not in lines
    gaps = _uncovered(path, lines, collect_marker_sets, makefile, ci=_ci_hostless_legs())
    assert gaps, "the control removed the row but the census saw no gap — it proves nothing"


@pytest.mark.timeout(LANE_LEG_TIMEOUT_S)
@pytest.mark.xdist_group("lane_leg_membership")
def test_the_busybox_tree_row_and_the_mark_route_are_redundant_on_purpose(
    collect_marker_sets, monkeypatch
):
    """Removing only the TREE row leaves the `busybox` mark route: the module still emits
    `make busybox` and the census finds no gap. Each route alone is enough, deliberately."""
    monkeypatch.setattr(
        gs, "SPECIAL_TREES", [r for r in gs.SPECIAL_TREES if not r[0].startswith("tests/busybox/")]
    )
    head = _head_paths()
    makefile = (CHECKOUT_ROOT / "Makefile").read_text()
    path = next(p for p in _tracked("tests/busybox") if gs._is_test_module(p))
    text = (CHECKOUT_ROOT / path).read_text(encoding="utf-8")
    scope = gs.classify([gs.Change(path, "M")], _at_head(path, text), "base", "head", head)
    lines = gs.commands(scope, tip=False, base="origin/main")
    assert "make busybox" in lines
    assert _uncovered(path, lines, collect_marker_sets, makefile) == []


@pytest.mark.timeout(LANE_LEG_TIMEOUT_S)
@pytest.mark.xdist_group("lane_leg_membership")
def test_the_census_reddens_when_a_full_column_hides_a_lane(collect_marker_sets, monkeypatch):
    """Second control: without the chaos row a chaos module is a stray mark → the FULL
    column. The console chaos module carries `stability` (test_console_chaos.py:90-93), which
    M_COVERAGE and M_HOSTLESS exclude (M_COVERAGE, M_HOSTLESS), so neither the full column's
    own legs nor CI's hostless legs select its items: the census must report them. A full
    column is never a vacuous pass."""
    monkeypatch.setattr(
        gs,
        "SPECIAL_TREES",
        [r for r in gs.SPECIAL_TREES if not r[0].startswith("tests/e2e/chaos/")],
    )
    head = _head_paths()
    makefile = (CHECKOUT_ROOT / "Makefile").read_text()
    path = "tests/e2e/chaos/test_console_chaos.py"
    text = (CHECKOUT_ROOT / path).read_text(encoding="utf-8")
    scope = gs.classify([gs.Change(path, "M")], _at_head(path, text), "base", "head", head)
    lines = gs.commands(scope, tip=False, base="origin/main")
    assert "make coverage-bed" in lines, lines
    assert "make chaos" not in lines, lines
    gaps = _uncovered(path, lines, collect_marker_sets, makefile, ci=_ci_hostless_legs())
    assert gaps, "the full column hid the chaos lane and the census saw no gap — it proves nothing"


def _quick_routed(path: str) -> "list[str]":
    """The commit column for a one-module change, read from disk like the census."""
    text = (CHECKOUT_ROOT / path).read_text(encoding="utf-8")
    scope = gs.classify([gs.Change(path, "M")], _at_head(path, text), "base", "head", _head_paths())
    return gs.commands(scope, tip=False, base="origin/main")


_QUICK_CONTROL = "tests/unit/cli/test_cache_cli.py"
_PARALLEL_SELECTOR = '-m "$(M_QUICK) and not serial_timing" --no-cov'


@pytest.mark.timeout(LANE_LEG_TIMEOUT_S)
@pytest.mark.xdist_group("lane_leg_membership")
def test_the_census_reads_quicks_recipe_not_a_copy_of_it(collect_marker_sets):
    """Negative controls through the SAME checker: quick's legs come from its recipe, so an
    edit to the recipe's selection reaches the census. A selector that matches nothing
    leaves the module's items uncovered; a narrowing flag (`-k`) is refused outright."""
    lines = _quick_routed(_QUICK_CONTROL)
    assert any(line.startswith('make quick PATHS="') for line in lines), lines
    makefile = (CHECKOUT_ROOT / "Makefile").read_text()
    assert _PARALLEL_SELECTOR in makefile
    assert _uncovered(_QUICK_CONTROL, lines, collect_marker_sets, makefile) == []
    emptied = makefile.replace(
        _PARALLEL_SELECTOR, '-m "$(M_QUICK) and not serial_timing and no_such_mark" --no-cov'
    )
    gaps = _uncovered(_QUICK_CONTROL, lines, collect_marker_sets, emptied)
    assert gaps, "the recipe's parallel leg selects nothing and the census saw no gap"
    narrowed = makefile.replace(_PARALLEL_SELECTOR, f"{_PARALLEL_SELECTOR} -k nothing_matches_this")
    with pytest.raises(AssertionError, match="narrows"):
        _uncovered(_QUICK_CONTROL, lines, collect_marker_sets, narrowed)


def test_the_census_refuses_a_line_it_cannot_read():
    """Only the ty and ruff lines run no pytest; any other `uv run` line is unknown."""
    makefile = (CHECKOUT_ROOT / "Makefile").read_text()
    assert _oracle_legs(["uv run ty check x.py", "uv run ruff check x.py"], makefile) == []
    with pytest.raises(AssertionError, match="does not know"):
        _oracle_legs(["uv run pytest tests/unit"], makefile)


def test_the_full_gate_is_pinned_literally():
    """Written out, not derived: dropping a line from the production constant reddens this."""
    assert gs.FULL_GATE == [
        "make check-python",
        "make check-ts",
        "make collect-check",
        "make docs",
        "make coverage-bed",
    ]
    full = _s([gs.FULL], files=["uv.lock"], unknown=["uv.lock"], full_commit=["no row: uv.lock"])
    assert gs.commands(full, tip=False, base="origin/main") == [
        "make check-breaking",
        "make check-vocabulary",
        "make check-python",
        "make check-ts",
        "make collect-check",
        "make docs",
        "make coverage-bed",
    ]


def test_the_gate_pin_reader_reads_the_three_absolute_import_forms():
    """`_imports_a_gate_pin` reads `import`, `from … import` and `from pkg import mod`."""
    assert gs._imports_a_gate_pin("from scripts import gate_scope as gs\n")
    assert gs._imports_a_gate_pin("import scripts.gate_tip\n")
    assert gs._imports_a_gate_pin("from scripts.gate_scope import classify\n")
    assert not gs._imports_a_gate_pin("from scripts import gate_stamp_common\n")
    assert not gs._imports_a_gate_pin("from . import gate_scope\n")


_SRC_ROWS = sorted(gs.UNIT_TREES)
"""Every src package row."""


def _src_row_tip(package: str) -> "list[str]":
    """The tip for a change to one file of *package*, read against the real tree."""
    path = f"src/otto/{package}/x.py"
    head = _head_paths() | {path}
    scope = gs.classify([gs.Change(path, "M")], _at_head(path, ""), "base", "head", head)
    return gs.commands(scope, tip=True, base="origin/main")


@pytest.mark.parametrize("package", _SRC_ROWS)
def test_every_bed_reaching_tip_emits_coverage_bed(package):
    """A src change reaches the bed half: its tip runs `make coverage-bed`, never `make
    coverage` and never a scoped `quick`."""
    lines = _src_row_tip(package)
    assert "make coverage-bed" in lines, lines
    assert "make coverage" not in lines, lines
    assert not [line for line in lines if line.startswith("make quick")], lines


@pytest.fixture(scope="module")
def coverage_census(collect_marker_sets) -> "tuple[str, list, set[str]]":
    """What the tip census shares across its rows, computed once (#1253).

    The Makefile, the collection's items `make coverage` would select (M_COVERAGE), and the
    node ids among them that the pull request's hostless legs select. None depends on the
    row, and recomputing them per row cost about 13 s a case, which ran the changed-test
    repeat past its job timeout.
    """
    makefile = (CHECKOUT_ROOT / "Makefile").read_text()
    coverage = Expression.compile(
        _lane_invariants._makefile_marker_variables(makefile)["M_COVERAGE"]
    )
    items = [
        item for item in collect_marker_sets(()) if coverage.evaluate(_marker_matcher(item.markers))
    ]
    return makefile, items, _selected_node_ids(_ci_hostless_legs(), items)


@pytest.mark.timeout(LANE_LEG_TIMEOUT_S)
@pytest.mark.xdist_group("lane_leg_membership")
@pytest.mark.parametrize("package", _SRC_ROWS)
def test_every_row_item_the_tip_does_not_run_is_in_ci_s_hostless_selection(
    coverage_census, package
):
    """THE TIP CENSUS. For a src change in any row, every item under the row's unit trees
    that `make coverage` would select (M_COVERAGE) and no tip leg selects is in the pull
    request's `tests_hostless` selection: the tip and CI together run what `make coverage`
    would. The tiers M_COVERAGE excludes (stability, browser, busybox, conformance, kmodcov)
    keep their own lanes, special rows or nightly."""
    makefile, coverage_items, ci = coverage_census
    lines = _src_row_tip(package)
    items = [item for item in coverage_items if gs._within(item.path, gs.UNIT_TREES[package])]
    tip = _selected_node_ids(_oracle_legs(lines, makefile), items)
    gaps = [item.nodeid for item in items if item.nodeid not in tip and item.nodeid not in ci]
    assert gaps == [], f"{len(gaps)} item(s) neither the tip nor CI selects:\n  " + "\n  ".join(
        gaps[:40]
    )


@pytest.mark.xdist_group("lane_leg_membership")
def test_no_tip_list_runs_the_hostless_matrix_locally():
    """The hostless sessions, docs and TypeScript are the pull request's CI (#795): every
    tip line over the real tracked modules names only bed or live goals. (The commit
    column is not checked here: `goals()` validates it against the same union plus the
    commit-only goals, so such a check could only fail by raising.)"""
    tip_goals = set(gs.STAMPED_GOALS + gs.LIVE_GOALS)
    head = _head_paths()
    stray = []
    scopes = dict(_each_test_module_alone())
    paths = [f"src/otto/{package}/x.py" for package in _SRC_ROWS]
    paths += ["scripts/gate_tip.py", "Makefile", "uv.lock", "docs/index.md", "web/src/App.tsx"]
    for path in paths:
        on_disk = CHECKOUT_ROOT / path
        text = on_disk.read_text(encoding="utf-8") if on_disk.is_file() else ""
        scopes[path] = gs.classify(
            [gs.Change(path, "M")], _at_head(path, text), "base", "head", head
        )
    for path, scope in scopes.items():
        stray += [
            f"{path}: {line}"
            for line in gs.commands(scope, tip=True, base="origin/main")
            if not set(gs.goals(line)) <= tip_goals
        ]
    assert stray == [], "\n".join(stray[:40])


def test_one_classification_parses_each_source_once(monkeypatch):
    """Classifying a changed test module reads its base and head text many times over:
    each distinct text is parsed once. Re-parsing it per reader was most of what put
    `test_no_tip_list_runs_the_hostless_matrix_locally` near its timeout on CI (#1083)."""
    import ast

    parsed: list[str] = []
    real = ast.parse

    def counting(source, *args, **kwargs):
        parsed.append(source)
        return real(source, *args, **kwargs)

    gs._parse.cache_clear()
    monkeypatch.setattr(ast, "parse", counting)
    path = "tests/unit/scripts/test_gate_scope.py"
    text = (CHECKOUT_ROOT / path).read_text(encoding="utf-8")
    gs.classify([gs.Change(path, "M")], _at_head(path, text), "base", "head", _head_paths())
    assert parsed, "the classification parsed nothing; the count proves nothing"
    assert len(parsed) == len(set(parsed))


def test_the_full_gate_runs_every_static_lane_before_any_test_suite():
    """Cheap first: a lint, type or docs failure must never wait behind the suites."""
    suites = [line for line in gs.FULL_GATE if line in gs.TEST_SUITE_LANES]
    assert suites == gs.TEST_SUITE_LANES, "the suite lanes are the full gate's, in its order"
    assert gs.FULL_GATE == gs.STATIC_LANES + gs.TEST_SUITE_LANES
    assert not set(gs.STATIC_LANES) & set(gs.TEST_SUITE_LANES)
    assert gs.FULL_GATE[0] == "make check-python", "the cheapest check is the first lane"
    assert gs.FULL_GATE[:2] == ["make check-python", "make check-ts"], "together: `make check`"


@pytest.mark.xdist_group("lane_leg_membership")
def test_no_special_tree_is_ever_handed_to_quick():
    """Both quick legs deselect the busybox, conformance and stability trees by marker (and
    browser items by `not browser`): a `quick` over such a tree runs and selects nothing, and
    two empty legs are red. Every tracked module, alone."""
    offenders = []
    for path, scope in _each_test_module_alone().items():
        quick_lines = [
            c
            for c in gs.commands(scope, tip=False, base="origin/main")
            if c.startswith("make quick PATHS")
        ]
        roots = {r for c in quick_lines for r in c[len('make quick PATHS="') : -1].split()}
        for glob, _a, _b in gs.SPECIAL_TREES:
            if gs._match(path, (glob,)) and any(_within(path, (r,)) for r in roots):
                offenders.append(f"{path} → {quick_lines}")
    assert offenders == [], "\n".join(offenders)


def test_the_browser_trees_route_by_source_marks_not_by_a_tree_row():
    """`test_marking.py` carries `browser` in source, so the mark route sends it to
    `make dashboard` and quick never sees it. `test_harness.py` is hostless: a plain leaf
    whose surviving package root is `tests/e2e/monitor` (the nearest enclosing root with a
    test module; the dashboard directory is below the package depth), where quick's
    `not browser` deselects the browser items."""
    head = _head_paths()
    browser_path = "tests/e2e/monitor/dashboard/test_marking.py"
    plain_path = "tests/e2e/monitor/dashboard/test_harness.py"
    texts = {p: (CHECKOUT_ROOT / p).read_text(encoding="utf-8") for p in (browser_path, plain_path)}

    def scope_of(path):
        return gs.classify(
            [gs.Change(path, "M")], _at_head(path, texts[path]), "base", "head", head
        )

    browser, plain = scope_of(browser_path), scope_of(plain_path)
    assert browser.special == ["make dashboard"]
    assert browser.quick_paths == []
    assert plain.special == []
    assert plain.quick_paths == ["tests/e2e/monitor"]


def test_a_scripts_path_gets_the_repo_root_on_its_ty_line_and_tests_get_none():
    base = "origin/main"
    mixed = _s(
        [gs.SRC_LEAF, gs.SCRIPTS, gs.TESTS_LEAF],
        quick=["tests/unit/cli"],
        packages=["cli"],
        files=["src/otto/cli/x.py", "scripts/gate_tip.py", "tests/unit/cli/test_a.py"],
    )
    lines = gs.commands(mixed, tip=False, base=base)
    assert "uv run ty check src/otto/cli/x.py" in lines
    assert "uv run ty check --extra-search-path . scripts/gate_tip.py" in lines
    assert not [line for line in lines if "ty check" in line and "tests/" in line]


def test_every_guard_family_is_reached_by_a_src_leaf_commit():
    """Each tree-wide guard rides `quick` (GUARD_RIDERS) or is family-marked (quick-guards)."""
    families = [
        "tests/unit/test_error_base.py",
        "tests/unit/test_declared_additions.py",
        "tests/unit/init/test_init_templates.py",
        "tests/unit/import_budget",
        "tests/unit/api_snapshot",
    ]
    scope = gs.classify(
        [gs.Change("src/otto/cli/expose.py", "M")],
        _at_head("src/otto/cli/expose.py", "x = 1\n"),
        "base",
        "head",
        _head_paths(),
    )
    lines = gs.commands(scope, tip=False, base="origin/main")
    quick = next(c for c in lines if c.startswith("make quick PATHS"))
    assert "make quick-guards" in lines
    unreached = []
    for family in families:
        target = CHECKOUT_ROOT / family
        modules = sorted(target.rglob("test_*.py")) if target.is_dir() else [target]
        for module in modules:
            rel = str(module.relative_to(CHECKOUT_ROOT))
            rides = (
                any(rel == r or rel.startswith(r + "/") for r in gs.GUARD_RIDERS)
                and family in quick
            )
            guarded = gs.carries_family_mark(module.read_text(encoding="utf-8"))
            if not (rides or guarded):
                unreached.append(rel)
    assert unreached == [], unreached


def test_main_classifies_the_commit_and_the_tip(tmp_path: Path, capsys, monkeypatch):
    repo = _repo(tmp_path)
    rc = _main(monkeypatch, repo, "--base", "origin/main")
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "this commit (HEAD^1..HEAD): src-leaf, tests-leaf" in out
    quick = [line for line in out.splitlines() if 'make quick PATHS="' in line]
    assert quick, out
    assert "tests/unit/cli" in quick[0], out
    assert "tests/e2e/cli" in quick[0], out
    assert "tip (" in out
    assert "docs, src-leaf, tests-leaf" in out
    assert "make coverage-bed" in out.split("tip (")[1]


def test_main_refuses_a_dirty_tracked_tree(tmp_path: Path, capsys, monkeypatch):
    repo = _repo(tmp_path)
    (repo / "docs/a.md").write_text("dirty\n")
    assert _main(monkeypatch, repo) == 2
    assert "commit first" in capsys.readouterr().err


def test_main_fails_loud_without_the_base_or_a_repository(tmp_path: Path, capsys, monkeypatch):
    repo = _repo(tmp_path)
    assert _main(monkeypatch, repo, "--base", "origin/nowhere") == 1
    assert "origin/nowhere" in capsys.readouterr().err
    (tmp_path / "plain").mkdir()
    assert _main(monkeypatch, tmp_path / "plain") == 1
    assert "gate-scope:" in capsys.readouterr().err


def test_an_ambient_git_dir_cannot_reach_the_script(tmp_path: Path, capsys, monkeypatch):
    """Regression for the closed environment: a hostile GIT_DIR in the test process must
    not steer the script's own git at another repository. `main` is called directly with
    `env=git_env(repo)` and WITHOUT `_closed_environ`, so the hostile variables stay in
    os.environ: only the script's `env=` on each spawn keeps them out. `tree_state` takes
    no env (it legitimately inherits the ambient one), so it is stubbed clean."""
    repo = _repo(tmp_path)
    monkeypatch.setattr(gs, "tree_state", lambda _repo: types.SimpleNamespace(tracked_dirty=[]))
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere" / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path / "elsewhere"))
    rc = gs.main(["--repo", str(repo), "--base", "origin/main"], env=git_env(repo))
    out = capsys.readouterr()
    assert rc == 0, out.err
    assert "this commit (HEAD^1..HEAD): src-leaf, tests-leaf" in out.out


def test_the_commit_range_is_the_first_parent(tmp_path: Path, capsys, monkeypatch):
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "main")
    (repo / "docs/b.md").write_text("b\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "main moves")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "checkout", "-q", "feature")
    _git(repo, "merge", "-q", "--no-edit", "main")
    assert _main(monkeypatch, repo) == 0
    out = capsys.readouterr().out
    # the merge brought docs/b.md only; a wrong range (merge-base..HEAD, HEAD^2..HEAD) would
    # add src-leaf and tests-leaf, and the classes are sorted, so only the whole line pins it
    assert "this commit (HEAD^1..HEAD): docs \u2014 1 file(s) at head" in out.splitlines(), out


def test_a_head_at_the_merge_base_has_an_empty_tip(tmp_path: Path, capsys, monkeypatch):
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "main")
    assert _main(monkeypatch, repo, "--base", "main") == 0
    out = capsys.readouterr().out
    assert "tip: HEAD is the merge base with main — nothing to land" in out


def test_a_non_default_base_reaches_every_line_that_runs_check_breaking(
    tmp_path: Path, capsys, monkeypatch
):
    """Without origin/main, `--base main` must govern the check-breaking line in both
    columns (`_with_range` is one function over every RANGE_TARGETS line). The default base
    adds nothing, so the common case's lines are unchanged."""
    repo = _repo(tmp_path)
    _git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    assert _main(monkeypatch, repo, "--base", "main") == 0
    lines = [line.strip() for line in capsys.readouterr().out.splitlines()]
    ranged = [line for line in lines if " RANGE=" in line]
    assert {line.split()[1] for line in ranged} == {"check-breaking"}, lines
    assert len(ranged) == 2, "one live line per column"
    assert all(line.endswith(" RANGE=main..HEAD") for line in ranged), ranged
    assert "make lint-arch" in lines, "a tree-pure lane takes no range"
    (tmp_path / "default").mkdir()
    default = _repo(tmp_path / "default")
    assert _main(monkeypatch, default) == 0
    assert "RANGE=" not in capsys.readouterr().out


def test_the_ranged_targets_are_the_ones_that_reach_check_breaking():
    """Only `check-breaking` reads history: the static lanes are tree-pure (no target the
    oracle emits reaches check-breaking as a prerequisite), so RANGE rides one line."""
    makefile = (CHECKOUT_ROOT / "Makefile").read_text()
    emitted = {line.split()[1] for line in gs.FULL_GATE if line.startswith("make ")}
    emitted |= {"check-breaking", "lint-arch", "quick", "quick-guards", "collect-check"}
    reaching = {t for t in emitted if "check-breaking" in make_reachable(t, makefile)}
    assert reaching == set(gs.RANGE_TARGETS)


def test_a_head_without_a_parent_is_refused(tmp_path: Path, capsys, monkeypatch):
    repo = tmp_path / "root"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "pyproject.toml").write_text('[tool.pytest.ini_options]\ntestpaths = ["tests"]\n')
    (repo / "README.md").write_text("r\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "root")
    assert _main(monkeypatch, repo, "--base", "main") == 2
    assert "gate-scope: HEAD has no parent; nothing to classify per commit" in (
        capsys.readouterr().err
    )


def test_the_script_runs_as_a_file_from_the_repo_root(tmp_path: Path):
    """`python scripts/gate_scope.py` (what `uv run python …` in the Makefile executes) puts
    scripts/ first on sys.path; the script must establish the repo root itself to import
    scripts.gate_stamp_common. The interpreter is this venv's own (`sys.executable`, absolute) and
    the environment is the closed `git_env(repo)` verbatim — `uv` itself is not under test:
    with HOME confined it would rebuild its cache."""
    repo = _repo(tmp_path)
    completed = subprocess.run(
        [sys.executable, str(CHECKOUT_ROOT / "scripts/gate_scope.py"), "--repo", str(repo)],
        cwd=CHECKOUT_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env=git_env(repo),
    )
    assert completed.returncode == 0, completed.stderr
    assert "this commit (HEAD^1..HEAD)" in completed.stdout


def _real_reader_sources() -> "dict[tuple[str, str], str]":
    return {("head", p): (CHECKOUT_ROOT / p).read_text() for p in gs.MATRIX_READERS}


def test_a_measured_matrix_routes_its_readers_as_tests_leaf_changes():
    for path in gs.MEASURED_ROWS:
        assert gs.classify_path(path) == gs.TESTS_LEAF
    scope = _scope(
        [gs.Change("schemas/kmodcov_matrix.json", "M")],
        _real_reader_sources(),
        head_paths=set(gs.MATRIX_READERS) | {"schemas/kmodcov_matrix.json"},
    )
    assert scope.classes == [gs.TESTS_LEAF]
    family = [
        p for p in gs.MATRIX_READERS if gs.carries_family_mark((CHECKOUT_ROOT / p).read_text())
    ]
    assert scope.guard_files == family
    assert scope.quick_paths == [p for p in gs.MATRIX_READERS if p not in family]
    assert scope.full_at_commit == []
    assert scope.unknown == []
    commit = gs.commands(scope, tip=False, base="origin/main")
    assert "make quick-guards" in commit
    assert any(
        line.startswith('make quick PATHS="tests/unit/test_matrix_downgrades.py') for line in commit
    )
    tip = gs.commands(scope, tip=True, base="origin/main")
    assert tip == ["make check-breaking"]


def test_a_measured_matrix_whose_readers_are_gone_is_a_full_gate():
    scope = _scope(
        [gs.Change("schemas/kmodcov_matrix.json", "M")],
        {},
        head_paths={"schemas/kmodcov_matrix.json"},
    )
    assert scope.quick_paths == []
    assert scope.guard_files == []
    assert any("no surviving reader" in reason for reason in scope.full_at_commit)


def test_the_matrix_reader_census_separates_readers_from_gate_pins():
    kmodcov = 'X = "schemas/kmodcov_matrix.json"\n'
    sources = {
        "tests/unit/test_new_reader.py": "import json\n" + kmodcov,
        "tests/unit/scripts/test_gate_pin.py": "from scripts import gate_scope\n" + kmodcov,
        "tests/unit/scripts/test_runner_pin.py": "from scripts.gate_tip import goals\n" + kmodcov,
        "tests/unit/scripts/test_both_pin.py": (
            "from scripts import gate_stamp_common, gate_scope as gs, gate_tip as gt\n" + kmodcov
        ),
        "tests/unit/scripts/test_dotted_pin.py": "import scripts.gate_tip\n" + kmodcov,
        "tests/unit/test_unparsable.py": 'def test_a(:\n    "schemas/kmodcov_matrix.json"\n',
        "tests/unit/test_unrelated.py": "def test_a(): pass\n",
        "tests/_fixtures/matrix.py": kmodcov,
    }
    assert gs.matrix_readers(sources) == [
        "tests/unit/test_new_reader.py",
        "tests/unit/test_unparsable.py",
    ]


def test_the_matrix_readers_row_is_every_reader_in_the_test_tree():
    """A new reader of the matrix must join the row, or the row under-gates it."""
    sources = {
        p: (CHECKOUT_ROOT / p).read_text()
        for p in _head_paths()
        if p.startswith("tests/") and p.endswith(".py")
    }
    assert gs.matrix_readers(sources) == gs.MATRIX_READERS


BED_MODULE = "import pytest\npytestmark = pytest.mark.integration\n\n\ndef test_b(): pass\n"


def _tests_only_repo(tmp_path: Path) -> "tuple[Path, str, str]":
    """Build base, tip and HEAD commits; return (repo, base_sha, tip_sha).

    base: one unit module; tip: adds a plain second module; HEAD: the SAME module, now
    integration-marked — so the oracle leaves the bed alone when it reads test_b.py at the
    tip and sends the tip to the bed half when it reads it at HEAD.
    """
    repo = tmp_path / "trepo"
    (repo / "tests/unit/cli").mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    (repo / "tests/unit/cli/test_a.py").write_text("def test_a(): pass\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD").strip()
    (repo / "tests/unit/cli/test_b.py").write_text("def test_b(): pass\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "tip")
    tip = _git(repo, "rev-parse", "HEAD").strip()
    (repo / "tests/unit/cli/test_b.py").write_text(BED_MODULE)
    (repo / "tests/unit/other").mkdir()
    (repo / "tests/unit/other/test_c.py").write_text("def test_c(): pass\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "after the tip: test_b joins the bed, test_c appears elsewhere")
    return repo, base, tip


def test_head_tree_and_tip_commands_read_the_given_revision(tmp_path):
    repo, base, tip = _tests_only_repo(tmp_path)
    env = git_env(repo)
    assert "tests/unit/other/test_c.py" not in gs.head_tree(repo, env, tip)
    assert "tests/unit/other/test_c.py" in gs.head_tree(repo, env, "HEAD")
    # a hostless tests-leaf tip: the live line ranged to the tip's sha, and no lane
    assert gs.tip_commands(repo, base, tip, env) == [f"make check-breaking RANGE={base}..{tip}"]
    # at HEAD, test_b.py is integration-marked: the bed half joins. Reading sources at the
    # tip is what keeps the tip off the bed
    assert gs.tip_commands(repo, base, "HEAD", env) == [
        f"make check-breaking RANGE={base}..HEAD",
        "make coverage-bed",
    ]


def test_tip_commands_read_the_tree_at_the_given_revision(tmp_path):
    """The tip's paths decide routing: a reader deleted after the tip still routes at the tip."""
    repo = tmp_path / "mrepo"
    reader = "tests/unit/test_kmodcov_matrix.py"
    matrix = "schemas/kmodcov_matrix.json"
    (repo / "tests/unit").mkdir(parents=True)
    (repo / "schemas").mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / reader).write_text("def test_a(): pass\n")
    (repo / matrix).write_text("{}\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD").strip()
    (repo / matrix).write_text('{"measured": 1}\n')
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "tip: the matrix is measured")
    tip = _git(repo, "rev-parse", "HEAD").strip()
    (repo / reader).unlink()
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "after the tip: the only reader goes")
    env = git_env(repo)
    # at the tip the reader exists: a hostless tests-leaf route over it
    assert gs.tip_commands(repo, base, tip, env) == [f"make check-breaking RANGE={base}..{tip}"]
    # at HEAD it is gone: the measured matrix has no surviving reader, a `full_at_commit`
    # reason, so the tip falls back to the bed half
    assert gs.tip_commands(repo, base, "HEAD", env) == [
        f"make check-breaking RANGE={base}..HEAD",
        "make coverage-bed",
    ]


def test_the_report_ends_with_the_gate_tip_remedy_only_when_a_lane_is_stamped():
    docs = _scope([gs.Change("docs/a.md", "M")])
    text = gs.render(
        docs,
        docs,
        base="origin/main",
        merge_base="abc",
        commit_range="a..b",
        tip_range="a..b",
        count=1,
    )
    assert text.rstrip().endswith(
        "no local gate is needed: the tip stamps no lane, so GitHub's checks decide"
    )
    assert "make gate-tip" not in text
    scope = _scope([gs.Change("src/otto/host/unix.py", "M")])
    text = gs.render(
        scope,
        scope,
        base="origin/main",
        merge_base="abc",
        commit_range="a..b",
        tip_range="a..b",
        count=1,
    )
    assert "make docs-captures-check" in text, "a lane that is stamped"
    assert text.rstrip().endswith("run them and stamp the tree: make gate-tip")
    scope = docs
    text = gs.render(
        scope,
        None,
        base="origin/main",
        merge_base="abc",
        commit_range="a..b",
        tip_range="a..b",
        count=0,
    )
    assert "gate-tip" not in text


def test_the_report_names_why_the_tip_reaches_the_bed_half():
    path = "tests/unit/cov/test_u.py"
    source = "import pytest\n_M=[pytest.mark.kmodcov]\npytestmark=[*_M]\ndef test_a(): pass\n"
    scope = _scope([gs.Change(path, "M")], {("head", path): source})
    text = gs.render(
        scope,
        scope,
        base="origin/main",
        merge_base="abc",
        commit_range="a..b",
        tip_range="a..b",
        count=1,
    )
    tip = text.split("\ntip (")[1]
    assert f"  (bed half: {path}: unreadable pytestmark)" in tip
    assert "  make coverage-bed" in tip
    assert f"  (full gate: {path}: unreadable pytestmark)" in text.split("\ntip (")[0]


# --- a release's own non-code edits (#660) ---------------------------------

_PYPROJECT = (CHECKOUT_ROOT / "pyproject.toml").read_text()
_LOCK = (CHECKOUT_ROOT / "uv.lock").read_text()
_VERSION = gs._BUMP_CONFIG_VERSION.search(_PYPROJECT)[1]


def _bump(text: str, new: str = "99.0.0") -> str:
    """bump-my-version's own edit, spelled as its config spells it."""
    return text.replace(f'version = "{_VERSION}"', f'version = "{new}"')


def _bump_lock(text: str, new: str = "99.0.0") -> str:
    entry = 'name = "otto-sh"\nversion = "{}"'
    return text.replace(entry.format(_VERSION), entry.format(new))


def _one(path: str, base: str, head: str, status: str = "M"):
    return _scope([gs.Change(path, status)], {("base", path): base, ("head", path): head})


def test_a_version_only_pyproject_bump_needs_no_lane():
    bumped = _bump(_PYPROJECT)
    assert bumped.count('version = "99.0.0"') == 2, "the bump rewrites version and current_version"
    scope = _one("pyproject.toml", _PYPROJECT, bumped)
    assert scope.classes == [gs.NONE]
    assert scope.changed_paths == [], "a release edit must not trigger the build-file rider"
    assert gs.commands(scope, tip=True, base="origin/main") == ["make check-breaking"]
    assert gs.commands(scope, tip=False, base="origin/main") == ["make check-breaking"]


@pytest.mark.parametrize(
    "extra",
    [
        lambda t: t.replace("[tool.bumpversion]", "[tool.bumpversion]\nallow_dirty = true"),
        lambda t: t + "\n# a trailing comment\n",
        lambda t: t.replace('version = "99.0.0"', 'version = "99.0.1"', 1),
    ],
    ids=["tool-setting", "comment", "versions-disagree"],
)
def test_a_bump_with_any_other_pyproject_edit_is_classified_as_before(extra):
    scope = _one("pyproject.toml", _PYPROJECT, extra(_bump(_PYPROJECT)))
    assert gs.NONE not in scope.classes
    assert gs.ESCALATE in scope.classes
    assert "make coverage-bed" in gs.commands(scope, tip=True, base="origin/main")


def test_a_pyproject_edit_that_moves_no_version_is_not_a_release_edit():
    scope = _one("pyproject.toml", _PYPROJECT, _PYPROJECT + "\n")
    assert gs.ESCALATE in scope.classes


def test_otto_s_own_lock_version_bump_needs_no_lane_but_any_other_lock_edit_does():
    assert _one("uv.lock", _LOCK, _bump_lock(_LOCK)).classes == [gs.NONE]
    moved_dep = _bump_lock(_LOCK).replace(
        'name = "rich"\nversion = "', 'name = "rich"\nversion = "0', 1
    )
    assert moved_dep != _bump_lock(_LOCK), "the fixture must really move a dependency"
    scope = _one("uv.lock", _LOCK, moved_dep)
    assert scope.classes == [gs.FULL]


_MATRIX_BASE = json.dumps(
    {"format": 1, "cells": {"s": {"p": {"verdict": "measured-ok", "as_of": "2026-10-18"}}}}
)
_MATRIX_REDATED = _MATRIX_BASE.replace("2026-10-18", "2026-10-19")
_MATRIX_IMPROVED = _MATRIX_REDATED.replace("measured-ok", "measured-broken")


def test_a_matrix_re_dated_and_nothing_else_needs_no_lane():
    base = _MATRIX_BASE
    scope = _one("schemas/kmodcov_matrix.json", base, _MATRIX_REDATED)
    assert scope.classes == [gs.NONE]
    changed_verdict = _MATRIX_IMPROVED
    scope = _scope(
        [gs.Change("schemas/kmodcov_matrix.json", "M")],
        {
            ("base", "schemas/kmodcov_matrix.json"): base,
            ("head", "schemas/kmodcov_matrix.json"): changed_verdict,
            **_real_reader_sources(),
        },
        head_paths=set(gs.MATRIX_READERS) | {"schemas/kmodcov_matrix.json"},
    )
    assert scope.classes == [gs.TESTS_LEAF], "a verdict change still runs the matrix readers"


@pytest.mark.parametrize(
    "as_of",
    [None, "not-a-date", {"d": "2026-10-19"}, "2026-10-19\n", "drop"],
    ids=["null", "not-a-date", "a-dict", "trailing-newline", "deleted"],
)
def test_a_matrix_whose_as_of_is_no_longer_a_date_is_not_a_release_edit(as_of):
    cell = {"verdict": "measured-ok", "as_of": "2026-10-18"}
    base = json.dumps({"cells": {"s": cell}})
    head_cell = {"verdict": "measured-ok"} if as_of == "drop" else {**cell, "as_of": as_of}
    assert not gs._redated_matrix(base, json.dumps({"cells": {"s": head_cell}}))


def test_a_version_that_spans_lines_is_not_a_release_edit():
    broken = _bump(_PYPROJECT, new="99.0.0\nX")
    assert not gs._bumped_pyproject(_PYPROJECT, broken)
    assert not gs._bumped_lock(_LOCK, _bump_lock(_LOCK, new="99.0.0\nX"))


def test_an_unparsable_matrix_is_not_a_release_edit():
    assert not gs._redated_matrix("{", "{")


def test_an_added_or_deleted_release_file_is_never_a_release_edit():
    for status in ("A", "D"):
        change = gs.Change("pyproject.toml", status)
        files = {
            ("base", "pyproject.toml"): _PYPROJECT,
            ("head", "pyproject.toml"): _bump(_PYPROJECT),
        }
        assert not gs.release_owned(change, _reader(files), "base", "head")


def test_a_whole_release_range_needs_only_live_lanes():
    """The 0.17.0 shape: two matrix re-dates and the bump commit with its CHANGELOG."""
    base_matrix = json.dumps({"cells": {"a": {"as_of": "2026-10-18"}}})
    head_matrix = base_matrix.replace("18", "19")
    files = {
        ("base", "pyproject.toml"): _PYPROJECT,
        ("head", "pyproject.toml"): _bump(_PYPROJECT),
        ("base", "uv.lock"): _LOCK,
        ("head", "uv.lock"): _bump_lock(_LOCK),
        ("base", "CHANGELOG.md"): "# Changelog\n",
        ("head", "CHANGELOG.md"): "# Changelog\n\n## [99.0.0]\n",
        ("base", "schemas/kmodcov_matrix.json"): base_matrix,
        ("head", "schemas/kmodcov_matrix.json"): head_matrix,
    }
    changes = [gs.Change(path, "M") for (rev, path) in files if rev == "head"]
    tip = gs.commands(_scope(changes, files), tip=True, base="origin/main")
    assert tip == ["make check-breaking"]
    assert [line for line in tip if not gt.is_live(line)] == []


@pytest.mark.parametrize(
    "path",
    [
        "scripts/refresh_docs_captures.py",
        "scripts/check_docs_examples.py",
        "scripts/build_example_archives.py",
        "scripts/lint_docs_citations.py",
    ],
)
def test_a_docs_harness_script_also_runs_the_docs_lane(path):
    scope = _scope([gs.Change(path, "M")], {("head", path): "x = 1\n", ("base", path): "x = 0\n"})
    assert scope.classes == [gs.SCRIPTS]
    assert "make docs" in gs.commands(scope, tip=False, base="origin/main")


def test_an_example_project_change_runs_the_docs_lane_not_the_full_gate():
    path = "docs/examples/quickstart-shell/src/main.cpp"
    scope = _scope([gs.Change(path, "M")])
    assert scope.classes == [gs.DOCS]
    assert scope.full_at_commit == []
    assert gs.commands(scope, tip=False, base="origin/main") == [
        "make check-breaking",
        "make check-vocabulary",
        "make docs",
    ]


@pytest.mark.parametrize(
    "path",
    [
        "docs/examples/captures.toml",
        "docs/examples/captures/probe-test1.txt",
        "docs/examples/bed/quickstart-shell/lab_data/lab.json",
    ],
)
def test_the_shared_captures_manifest_and_artifacts_are_docs_rows(path):
    assert gs.classify_path(path) == gs.DOCS


@pytest.mark.parametrize(
    "path",
    [
        "src/otto/host/userland.py",
        "docs/examples/captures.toml",
        "docs/examples/captures/probe-test1.txt",
        "docs/examples/quickstart-shell/src/shout/main.cpp",
        "docs/examples/getting-started/libs/x.py",
        "docs/examples/getting-started-inventory/.otto/settings.toml",
        "scripts/refresh_docs_captures.py",
        "scripts/captures_module_guest.py",
        "scripts/check_docs_examples.py",
        "scripts/docs_display_env.py",
        "scripts/_lab_document.py",
        "scripts/lab_health.py",
        "scripts/render_chaos_guest_seed.py",
        "tests/_fixtures/_host_pool.py",
        "tests/_fixtures/lease_env.py",
        "tests/_fixtures/module_hosts.py",
        "tests/_fixtures/lab_data/tech1/lab.jsonnet",
        "tests/firmware/zephyr/common/otto-overlay.conf",
        "tests/project3/third_party/embedded-gcov",
        "pyproject.toml",
        "uv.lock",
    ],
)
def test_a_change_the_docs_captures_read_runs_their_drift_check_at_the_tip(path):
    """The captures record otto's output on the bed: any src or example change can move them."""
    scope = _scope([gs.Change(path, "M")], {("head", path): "x = 1\n", ("base", path): "x = 0\n"})
    assert "make docs-captures-check" in gs.commands(scope, tip=True, base="origin/main")
    assert "make docs-captures-check" not in gs.commands(scope, tip=False, base="origin/main")


def test_a_docs_page_change_does_not_run_the_captures_drift_check():
    scope = _scope([gs.Change("docs/configuration/settings.md", "M")])
    assert "make docs-captures-check" not in gs.commands(scope, tip=True, base="origin/main")


# ── the slim tip: goal classes, the bed reach, one plan() for every consumer ──


def test_goal_classification_lives_in_the_oracle():
    assert gs.STATIC_GOALS == ["check-python", "collect-check"]
    assert gs.BED_GOALS == [
        "coverage-bed",
        "coverage-bed-unix",
        "coverage-bed-modules",
        "coverage-bed-guests",
        "conformance-bed",
        "conformance-bed-unix",
        "conformance-bed-guests",
        "stability-unix",
        "stability-tunnel",
        "stability-embedded",
        "docs-captures-check",
        "kmodcov",
        "chaos",
        "chaos-embedded",
    ]
    assert gs.LIVE_GOALS == gs.RANGE_TARGETS == ["check-breaking"]
    assert gs.RESULT_GOALS == ["conformance-results"]
    assert gs.STAMPED_GOALS == gs.BED_GOALS + gs.RESULT_GOALS, "a bed lane or its judge (#2439)"
    for goal in gs.ALWAYS_GOALS + gs.STATIC_GOALS:  # working checks: classified, never stamped
        assert gs.goals(f"make {goal}") == [goal]
        assert goal not in gs.STAMPED_GOALS
    assert gs.goals("make check-breaking RANGE=a..b") == ["check-breaking"]
    assert gs.is_live("make check-breaking RANGE=a..b")
    assert gs.lane_key("make check-breaking RANGE=a..b") == "make check-breaking"
    with pytest.raises(gs.UnknownGoalError):
        gs.goals("make gate-fresh")
    assert not hasattr(gs, "SRC_LEAF_TIP_LANES")
    assert not hasattr(gs, "consumers")


TIP = {"tip": True, "base": "origin/main"}
_BED_MARKED = "import pytest\npytestmark = pytest.mark.integration\ndef test_a(): pass\n"
_HOSTLESS = "def test_a(): pass\n"


def test_the_vocabulary_guard_is_an_always_goal_of_the_commit_column_and_never_stamped():
    assert gs.ALWAYS_GOALS == ["check-vocabulary"]
    assert not set(gs.ALWAYS_GOALS) & set(gs.STAMPED_GOALS + gs.LIVE_GOALS)
    assert not set(gs.ALWAYS_GOALS) & set(gs.STATIC_GOALS + gs.BED_GOALS)


@pytest.mark.parametrize(
    ("path", "sources"),
    [
        ("docs/a.md", {}),
        ("tests/unit/cli/test_a.py", {("head", "tests/unit/cli/test_a.py"): _HOSTLESS}),
        ("src/otto/cli/a.py", {}),
        ("Makefile", {}),
        (".github/workflows/nightly.yml", {}),
    ],
)
def test_every_diff_runs_the_vocabulary_guard_per_commit_and_never_at_the_tip(path, sources):
    s = _scope([gs.Change(path, "M")], sources)
    tip = gs.commands(s, **TIP)
    assert "make check-vocabulary" not in tip, tip
    commit = gs.commands(s, tip=False, base="origin/main")
    assert commit[:2] == ["make check-breaking", "make check-vocabulary"], commit


def test_an_empty_range_runs_no_vocabulary_guard():
    s = _scope([])
    assert gs.commands(s, **TIP) == ["make check-breaking"]
    assert gs.commands(s, tip=False, base="origin/main") == ["make check-breaking"]


def test_a_docs_tip_is_the_live_line_alone():
    assert gs.commands(_scope([gs.Change("docs/a.md", "M")]), **TIP) == ["make check-breaking"]


def test_a_hostless_test_change_earns_no_tip_lane_at_all():
    path = "tests/unit/cli/test_a.py"
    s = _scope([gs.Change(path, "M")], {("head", path): _HOSTLESS})
    assert gs.commands(s, **TIP) == ["make check-breaking"]
    assert s.bed_modules == []
    assert not gs.bed_reach(s)


def test_a_script_change_takes_no_lease_unless_the_bed_half_runs_on_the_script():
    hostless = _scope([gs.Change("scripts/gate_scope.py", "M")])
    assert hostless.classes == [gs.SCRIPTS]
    assert not gs.bed_reach(hostless)
    assert gs.commands(hostless, **TIP) == ["make check-breaking"]
    for status in ("M", "D"):
        bed = _scope([gs.Change("scripts/lab_health.py", status)])
        assert gs.bed_reach(bed), status
        assert gs.commands(bed, **TIP)[1:] == [
            "make coverage-bed",
            gs.CAPTURES_LANE,  # the way to the module guest is in the script too
        ], status
    mixed = _scope([gs.Change("scripts/gate_scope.py", "M"), gs.Change("scripts/bed_reap.py", "M")])
    assert gs.bed_reach(mixed)


def test_a_provisioning_change_selects_the_bed_lanes_its_hosts_run_and_nothing_else():
    """The row names whole lanes, and a `scripts/bed` script takes no lease via `BED_SCRIPTS`."""
    for path in ("scripts/bed/provision/base.sh", "scripts/bed/provision/docker.sh"):
        scope = _scope([gs.Change(path, "M")])
        assert scope.classes == [gs.SCRIPTS], path
        assert scope.bed_lanes == sorted(gs.PROVISION_LANES), path
        assert not gs.bed_reach(scope), path
        lines = gs.commands(scope, **TIP)
        assert set(gs.PROVISION_LANES) <= set(lines), path
    assert gs.PROVISION_LANES == ["make coverage-bed", "make conformance-bed", gs.STABILITY_TUNNEL]
    assert not any(path.startswith(gs.PROVISION_PATHS) for path in gs.BED_SCRIPTS)


def test_a_provisioning_change_runs_the_unix_part_once_it_is_all_that_is_held_back(monkeypatch):
    """The whole lanes the row names become their parts exactly as any other bed change does."""
    monkeypatch.setattr(gs, "HOSTED_LANES", {"make coverage-bed-unix": "coverage-bed-unix"})
    scope = _scope([gs.Change("scripts/bed/provision/docker.sh", "M")])
    lines = gs.commands(scope, **TIP)
    assert "make coverage-bed" not in lines
    assert {
        "make coverage-bed-unix",
        "make coverage-bed-modules",
        "make coverage-bed-guests",
    } <= set(lines)
    assert "make conformance-bed" in lines


def test_a_deleted_or_renamed_provisioning_file_still_selects_the_lanes():
    """The row is a prefix: the old path of a removed script names the lanes, with no list to
    keep."""
    for status in ("D", "R", "A"):
        scope = _scope([gs.Change("scripts/bed/provision/gone.sh", status)])
        assert scope.bed_lanes == sorted(gs.PROVISION_LANES), status
    assert not _scope([gs.Change("scripts/bed_other.py", "M")]).bed_lanes


def test_a_change_of_the_beds_lab_data_runs_conformance_beside_the_bed_half():
    """It says how otto connects to every host; a green bed half alone did not check that."""
    scope = _scope([gs.Change("tests/_fixtures/lab_data/tech1/lab.jsonnet", "M")])
    lines = gs.commands(scope, **TIP)
    assert {"make coverage-bed", "make conformance-bed"} <= set(lines)


GUEST_SET_UP_PATHS = (
    "scripts/bed/guests/busybox.sh",
    "scripts/bed/guests/chaos.sh",
    "scripts/bed/guests/zephyr.sh",
    "scripts/bed/guests/zephyr_build.sh",
    "scripts/bed/guests/_lib.sh",
    "scripts/bed/guest_scripts.py",
    "scripts/bed/zephyr_guests.py",
    "scripts/bed/zephyr_guests.json",
    "scripts/build_busybox_guest_images.py",
    "scripts/render_chaos_guest_seed.py",
)


@pytest.mark.parametrize("path", GUEST_SET_UP_PATHS)
def test_a_guest_set_up_change_selects_the_lanes_that_run_on_the_guests(path):
    """BusyBox, Zephyr and the reboot guest are set up by these; the lanes that use any of the
    guests are the row's, whole, and only the renderer (which the bed half imports) earns the lease
    through `BED_SCRIPTS`."""
    scope = _scope([gs.Change(path, "M")])
    assert scope.classes == [gs.SCRIPTS]
    assert scope.bed_lanes == sorted(set(gs.GUEST_LANES))
    assert gs.bed_reach(scope) == (path in gs.BED_SCRIPTS)
    assert set(gs.GUEST_LANES) <= set(gs.commands(scope, **TIP))


@pytest.mark.parametrize(
    "path",
    [
        "tests/firmware/zephyr/common/otto-overlay.conf",
        "tests/firmware/zephyr/patches/v3_7-socket-service-stale-revents.patch",
        "tests/firmware/zephyr/snmp_agent/zephyr/module.yml",
        "tests/firmware/zephyr/ext_svc/src/gone.c",
    ],
)
@pytest.mark.parametrize("status", ["M", "D"])
def test_a_zephyr_firmware_input_selects_the_lanes_that_run_on_the_guests(path, status):
    """The firmware the Zephyr guests boot is built from these: a change names every lane of the
    guests, which the class `full` alone (`make coverage-bed`) would not."""
    scope = _scope([gs.Change(path, status)])
    assert set(gs.GUEST_LANES) <= set(gs.commands(scope, **TIP))
    assert scope.bed_lanes == sorted(set(gs.GUEST_LANES))


@pytest.mark.parametrize(
    "path",
    ["scripts/bed/provision/_lib.sh", "scripts/bed/hosts.json", "scripts/bed/hosts.py"],
)
def test_what_every_guest_script_and_every_host_reads_selects_both_rows_lanes(path):
    scope = _scope([gs.Change(path, "M")])
    union = set(gs.GUEST_LANES) | set(gs.PROVISION_LANES)
    assert scope.bed_lanes == sorted(union)
    assert union <= set(gs.commands(scope, **TIP))


def test_the_vagrantfile_selects_no_guest_lane():
    assert not _scope([gs.Change("Vagrantfile", "M")]).bed_lanes


def test_the_guest_row_names_every_lane_that_runs_on_a_guest_and_no_other():
    assert gs.GUEST_LANES == [
        "make coverage-bed",
        "make conformance-bed",
        gs.STABILITY_UNIX,
        gs.STABILITY_EMBEDDED,
        "make chaos",
        "make chaos-embedded",
    ]
    assert gs.BED_SCRIPT_ROWS == (
        (gs.PROVISION_PATHS, gs.PROVISION_LANES),
        (gs.GUEST_PATHS, gs.GUEST_LANES),
        (("scripts/conformance_results.py",), ["make conformance-bed"]),
        (("tests/_fixtures/lab_data/tech1/",), ["make conformance-bed"]),
    )
    assert not "scripts/bed/provision/base.sh".startswith(gs.GUEST_PATHS), "a role is no guest's"
    shared = [path for path in gs.GUEST_PATHS if path.startswith(gs.PROVISION_PATHS)]
    assert shared == [
        "scripts/bed/hosts.json",
        "scripts/bed/hosts.py",
        "scripts/bed/provision/_lib.sh",
    ], "the inputs both rows read"


@pytest.mark.parametrize("status", ["D", "R", "A"])
def test_a_deleted_or_renamed_guest_script_still_selects_the_lanes(status):
    scope = _scope([gs.Change("scripts/bed/guests/gone.sh", status)])
    assert scope.bed_lanes == sorted(set(gs.GUEST_LANES)), status


def test_a_guest_set_up_change_runs_the_guests_parts_once_one_is_held_back(monkeypatch):
    monkeypatch.setattr(gs, "HOSTED_LANES", {"make coverage-bed-guests": "coverage-bed-guests"})
    scope = _scope([gs.Change("scripts/bed/guests/chaos.sh", "M")])
    lines = gs.commands(scope, **TIP)
    assert "make coverage-bed" not in lines
    assert {
        "make coverage-bed-unix",
        "make coverage-bed-modules",
        "make coverage-bed-guests",
    } <= set(lines)
    assert "make conformance-bed" in lines


def test_the_bed_workflow_selects_no_local_lane():
    """The runner's bed job reports; changing it holds the local bed for nothing."""
    scope = _scope([gs.Change(".github/workflows/bed.yml", "M")])
    assert scope.classes == [gs.WORKFLOW]
    assert scope.bed_lanes == []
    assert scope.special == []


@pytest.mark.parametrize("name", ["bed-setup", "bed-tree-clean"])
def test_the_bed_workflows_composite_actions_select_no_local_lane(name):
    """As the workflow that uses them: they run on a runner, so no local bed is held."""
    scope = _scope([gs.Change(f".github/actions/{name}/action.yml", "M")])
    assert scope.classes == [gs.WORKFLOW]
    assert scope.bed_lanes == []
    assert scope.special == []


def test_the_image_and_the_runner_bring_up_select_no_local_lane():
    """No VM runs them, so a change to one holds no local bed."""
    for path in (
        "scripts/bed/runner_bed.py",
        "scripts/bed/image/Dockerfile",
        "scripts/bed/image/boot.sh",
        "scripts/bed/image/otto-bed.service",
    ):
        assert not _scope([gs.Change(path, "M")]).bed_lanes, path


def test_every_file_under_scripts_bed_is_read_by_a_hostless_test():
    """Each file under `scripts/bed/` is named by a hostless test (a `.py` by its import), so a
    file nothing reads cannot hide under the row."""
    on_disk = [
        path.relative_to(CHECKOUT_ROOT).as_posix()
        for path in (CHECKOUT_ROOT / "scripts" / "bed").rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    ]
    assert on_disk
    texts = [
        path.read_text(encoding="utf-8")
        for path in (CHECKOUT_ROOT / "tests" / "unit").rglob("test_*.py")
        if path.name != "test_gate_scope.py"
    ]
    for member in sorted(on_disk):
        if member.startswith("scripts/bed/provision/"):
            # Run whole by the harness (`PROVISION`); a roles test ties each script to hosts.json.
            needle = "PROVISION"
        elif member.endswith(".py"):
            needle = member[: -len(".py")].replace("/", ".")
        else:
            needle = member.rsplit("/", 1)[-1]
        assert any(needle in text for text in texts), f"no hostless test reads {member}"


def _local_imports(root: Path, module: Path) -> "set[Path]":
    """Return the `tests` and `scripts` modules under *root* that *module* imports, at any depth."""
    tree = gs._parse(module.read_text(encoding="utf-8"))
    found = set()
    for name in () if tree is None else gs._imported_names(tree):
        if name.split(".")[0] not in ("tests", "scripts"):
            continue
        parts = name.split(".")
        # Importing a.b.c runs a/__init__.py and a/b/__init__.py on the way to c.
        packages = [
            root.joinpath(*parts[:depth], "__init__.py") for depth in range(1, len(parts) + 1)
        ]
        candidates = [root.joinpath(*parts).with_suffix(".py"), *packages]
        found |= {c for c in candidates if c.is_file()}
    return found


def _bed_reached_scripts(root: Path, recipe: "set[str]") -> "set[str]":
    """Return the scripts under *root* the bed half runs on: *recipe*, and every script a
    bed-half test module or a conftest above one imports, through `tests` and `scripts`."""
    todo = [root / path for path in recipe]
    for module in (root / "tests").rglob("test_*.py"):
        rel = module.relative_to(root).as_posix()
        if gs.in_bed_half(rel, module.read_text(encoding="utf-8")):
            above = [
                d / "conftest.py" for d in module.parents if (root / "tests") in [d, *d.parents]
            ]
            todo += [module, *(c for c in above if c.is_file())]
    seen: "set[Path]" = set()
    while todo:
        module = todo.pop()
        if module not in seen:
            seen.add(module)
            todo += _local_imports(root, module)
    rels = {module.relative_to(root).as_posix() for module in seen}
    return {rel for rel in rels if rel.startswith("scripts/")}


def test_bed_scripts_are_exactly_what_the_bed_half_runs_on():
    """BED_SCRIPTS against the live tree: the lease and the reap the bed lanes' recipes run,
    and every script a bed-half test module or a conftest above one imports."""
    makefile = (CHECKOUT_ROOT / "Makefile").read_text()
    recipe = set(re.findall(r"^BED_(?:LEASE|REAP) := .*?(scripts/\w+\.py)", makefile, re.MULTILINE))
    assert recipe == {"scripts/bed_lease.py", "scripts/bed_reap.py"}, recipe
    reached = _bed_reached_scripts(CHECKOUT_ROOT, recipe)
    assert reached == gs.BED_SCRIPTS, (
        f"missing from BED_SCRIPTS: {sorted(reached - gs.BED_SCRIPTS)}; "
        f"no longer reached: {sorted(gs.BED_SCRIPTS - reached)}"
    )


def test_the_bed_scripts_pin_follows_fixtures_conftests_and_marks(tmp_path):
    """The pin's own reach, on a planted tree: a script behind a fixture, behind a conftest
    above a bed module, behind another script, behind a package's `__init__`, and one a
    marked test outside tests/integration imports are all found; a hostless test's is not."""
    files = {
        "scripts/recipe.py": "from scripts import recipe_helper\n",
        "scripts/recipe_helper.py": "",
        "scripts/behind_fixture.py": "import scripts.behind_script\n",
        "scripts/behind_script.py": "",
        "scripts/behind_conftest.py": "",
        "scripts/behind_marked.py": "",
        "scripts/behind_init.py": "",
        "scripts/hostless_only.py": "",
        "tests/conftest.py": "from scripts.behind_conftest import x\n",
        "tests/_fixtures/__init__.py": "",
        "tests/_fixtures/lab.py": "from scripts import behind_fixture\n",
        "tests/integration/x/test_bed.py": "from tests._fixtures import lab\n",
        "tests/integration/x/test_deep.py": "import tests.pkg.mod\n",
        "tests/pkg/__init__.py": "import scripts.behind_init\n",
        "tests/pkg/mod.py": "",
        "tests/unit/test_marked.py": "import scripts.behind_marked\n" + _BED_MARKED,
        "tests/unit/test_hostless.py": "import scripts.hostless_only\n" + _HOSTLESS,
    }
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    assert _bed_reached_scripts(tmp_path, {"scripts/recipe.py"}) == {
        "scripts/recipe.py",
        "scripts/recipe_helper.py",
        "scripts/behind_fixture.py",
        "scripts/behind_script.py",
        "scripts/behind_conftest.py",
        "scripts/behind_marked.py",
        "scripts/behind_init.py",
    }


@pytest.mark.parametrize(
    ("path", "source"),
    [
        ("tests/unit/cli/test_a.py", _BED_MARKED),
        (
            "tests/e2e/x/test_b.py",
            (
                "import pytest\n"
                "@pytest.mark.parametrize('v', [pytest.param(1, marks=pytest.mark.embedded)])\n"
                "def test_b(v): pass\n"
            ),
        ),
        ("tests/integration/x/test_c.py", "def test_c(): pass\n"),
    ],
)
def test_a_bed_half_test_change_adds_coverage_bed(path, source):
    s = _scope([gs.Change(path, "M")], {("head", path): source})
    assert s.bed_modules == [path]
    assert gs.commands(s, **TIP) == ["make check-breaking", "make coverage-bed"]


def test_the_one_mixed_module_in_the_tree_is_in_the_bed_half():
    path = "tests/e2e/host/test_app_shell_e2e.py"
    assert gs.in_bed_half(path, (CHECKOUT_ROOT / path).read_text())


def test_an_unreadable_mark_falls_back_to_the_bed_half():
    path = "tests/unit/cov/test_u.py"
    source = "import pytest\n_M=[pytest.mark.kmodcov]\npytestmark=[*_M]\ndef test_a(): pass\n"
    s = _scope([gs.Change(path, "M")], {("head", path): source})
    assert s.full_at_commit == [f"{path}: unreadable pytestmark"]
    assert "make coverage-bed" in gs.commands(s, **TIP)


def test_a_src_leaf_tip_is_the_bed_half_plus_its_bed_lane():
    path = "src/otto/host/x.py"
    s = _scope([gs.Change(path, "M")], {("head", path): "x = 1\n"})
    assert gs.commands(s, **TIP) == [
        "make check-breaking",
        "make coverage-bed",
        "make conformance-bed",
        "make docs-captures-check",  # every src change can move a docs capture
    ]


def test_an_escalating_tip_runs_no_quick_no_ty_and_no_docs():
    path = "src/otto/__init__.py"
    lines = gs.commands(_scope([gs.Change(path, "M")], {("head", path): ""}), **TIP)
    assert lines[:2] == ["make check-breaking", "make coverage-bed"]
    banned = ("make quick", "uv run", "make docs ", "make gate-fresh", "make coverage ")
    assert not any(line.startswith(banned) or line == "make docs" for line in lines)


def test_a_python_file_classed_docs_names_no_static_lane_at_the_tip():
    path = "docs/examples/quickstart-x/run.py"
    s = _scope([gs.Change(path, "M")], {("head", path): "x=1\n"})
    assert gs.DOCS in s.classes
    tip = gs.commands(s, **TIP)
    assert tip == ["make check-breaking", "make docs-captures-check"]


def test_a_web_tip_is_the_live_line_and_the_commit_column_keeps_check_ts():
    s = _scope([gs.Change("web/src/a.ts", "M")], {("head", "web/src/a.ts"): ""})
    assert gs.commands(s, **TIP) == ["make check-breaking"]
    assert "make check-ts" in gs.commands(s, tip=False, base="origin/main")


def test_a_special_row_reaches_the_tip_only_through_a_bed_goal():
    soak = "tests/e2e/monitor/dashboard/test_replay_soak.py"
    soak_source = (
        "import pytest\npytestmark=[pytest.mark.browser, pytest.mark.soak]\ndef test_a(): pass\n"
    )
    s = _scope([gs.Change(soak, "M")], {("head", soak): soak_source})
    assert "make dashboard-soak" in gs.commands(s, tip=False, base="origin/main")
    assert "make dashboard-soak" not in gs.commands(s, **TIP)
    chaos = "tests/e2e/chaos/test_c.py"
    chaos_scope = _scope([gs.Change(chaos, "M")], {("head", chaos): _HOSTLESS})
    assert "make chaos" in gs.commands(chaos_scope, **TIP)


def test_the_busybox_bed_row_has_no_full_tip_any_more():
    path = "tests/integration/busybox_bed/test_x.py"
    s = _scope([gs.Change(path, "M")], {("head", path): _HOSTLESS})
    assert not hasattr(s, "full_at_tip")
    assert gs.commands(s, **TIP) == ["make check-breaking", "make coverage-bed"]


def test_the_commit_full_column_is_static_lanes_then_the_bed_half():
    s = _scope([gs.Change("uv.lock", "M")], {("head", "uv.lock"): "x"})
    assert gs.commands(s, tip=False, base="origin/main") == [
        "make check-breaking",
        "make check-vocabulary",
        *gs.FULL_GATE,
    ]


def test_an_improving_matrix_is_a_tests_leaf_change_that_names_no_tip_lane():
    # a re-dated matrix is release-owned (class none, the live line alone); a changed verdict
    # is an ordinary tests-leaf change whose readers are hostless unit tests
    path = "schemas/kmodcov_matrix.json"
    redated = _one(path, _MATRIX_BASE, _MATRIX_REDATED)
    assert redated.classes == [gs.NONE]
    # TIP's base is "origin/main": the display pair, a bare live line
    assert gs.commands(redated, **TIP) == ["make check-breaking"]
    improved = _scope(
        [gs.Change(path, "M")],
        {("base", path): _MATRIX_BASE, ("head", path): _MATRIX_IMPROVED, **_real_reader_sources()},
        head_paths=set(gs.MATRIX_READERS) | {path},
    )
    assert improved.classes == [gs.TESTS_LEAF]
    # the whole tip: no bed fallback for readers outside the bed half
    assert gs.commands(improved, **TIP) == ["make check-breaking"]


def test_plan_names_the_tip_in_the_live_line_and_the_stamped_keys(tmp_path, monkeypatch):
    monkeypatch.setattr(gs, "HOSTED_LANES", {})
    repo = _repo(tmp_path)
    base = _git(repo, "rev-parse", "main").strip()
    tip = _git(repo, "rev-parse", "feature").strip()
    p = gs.plan(repo, base, tip, git_env(repo))
    assert (p.base_sha, p.tip_sha, p.tree) == (
        base,
        tip,
        _git(repo, "rev-parse", f"{tip}^{{tree}}").strip(),
    )
    assert p.live == [f"make check-breaking RANGE={base}..{tip}"]
    # cli has no BED_LANES row; its src change can move a docs capture
    assert p.stamped == ["make coverage-bed", "make docs-captures-check"]
    assert p.needs_local_gate
    assert _stamps_a_bed_lane(p)


def test_a_plan_names_its_ranges_classes(tmp_path):
    repo = _repo(tmp_path)
    base = _git(repo, "rev-parse", "main").strip()
    docs = _git(repo, "rev-parse", "feature~1").strip()  # the feature's docs-only commit
    assert gs.plan(repo, base, docs, git_env(repo)).classes == ["docs"]
    tip = _git(repo, "rev-parse", "feature").strip()  # then a src and test commit
    assert "src-leaf" in gs.plan(repo, base, tip, git_env(repo)).classes


def test_an_empty_range_is_a_plan_of_the_live_line_alone(tmp_path):
    repo = _repo(tmp_path)
    base = _git(repo, "rev-parse", "main").strip()
    p = gs.plan(repo, base, base, git_env(repo))
    assert p.live == [f"make check-breaking RANGE={base}..{base}"]
    assert p.stamped == []
    assert not _stamps_a_bed_lane(p)


def test_a_suspended_lane_leaves_the_plans_stamped_keys_for_its_suspended_list(
    tmp_path, monkeypatch
):
    """gate_scope.SUSPENDED_LANES is the one place: the oracle still emits the lane (the
    census keeps proving a change reaches it), the plan lists it under ``suspended``, so no
    consumer runs it, stamps it or demands it."""
    monkeypatch.setattr(gs, "SUSPENDED_LANES", {"make coverage-bed": "test: held back"})
    repo = _repo(tmp_path)
    base = _git(repo, "rev-parse", "main").strip()
    tip = _git(repo, "rev-parse", "feature").strip()
    p = gs.plan(repo, base, tip, git_env(repo))
    assert p.suspended == ["make coverage-bed"]
    assert p.stamped == ["make docs-captures-check"]
    assert _stamps_a_bed_lane(p), "docs-captures-check still takes the lease"
    # the oracle's own list is unchanged: suspension is the plan's, not the scope's
    scope = _scope([gs.Change("tests/e2e/chaos/test_c.py", "M")])
    assert "make chaos" in gs.commands(scope, **TIP)


def test_a_hosted_lane_leaves_the_stamped_keys_but_the_plan_still_reaches_the_bed(
    tmp_path, monkeypatch
):
    """Reaching the bed and needing the local bed are separate answers: a hosted bed lane runs
    in CI, so nothing here takes the lease or stamps it, yet the change still reaches the bed."""
    repo = _repo(tmp_path)
    base = _git(repo, "rev-parse", "main").strip()
    tip = _git(repo, "rev-parse", "feature").strip()
    before = gs.plan(repo, base, tip, git_env(repo))
    bed_keys = [key for key in before.stamped if gs.is_bed(key)]
    assert "make docs-captures-check" in bed_keys
    monkeypatch.setattr(gs, "HOSTED_LANES", dict.fromkeys(bed_keys, "bed-job"))
    p = gs.plan(repo, base, tip, git_env(repo))
    assert p.hosted == bed_keys
    assert p.stamped == [key for key in before.stamped if key not in bed_keys]
    assert p.stamped == [], "a plan of hosted lanes alone stamps nothing"
    assert not p.needs_local_gate
    assert not _stamps_a_bed_lane(p)
    assert p.reaches_bed is True
    assert p.suspended == []


def test_a_suspended_bed_lane_still_reaches_the_bed(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    base = _git(repo, "rev-parse", "main").strip()
    tip = _git(repo, "rev-parse", "feature").strip()
    keys = [key for key in gs.plan(repo, base, tip, git_env(repo)).stamped if gs.is_bed(key)]
    monkeypatch.setattr(gs, "SUSPENDED_LANES", dict.fromkeys(keys, "test: held back"))
    p = gs.plan(repo, base, tip, git_env(repo))
    assert not _stamps_a_bed_lane(p)
    assert p.reaches_bed is True


def test_a_plan_with_no_bed_lane_does_not_reach_the_bed(tmp_path):
    repo = _repo(tmp_path)
    base = _git(repo, "rev-parse", "main").strip()
    docs = _git(repo, "rev-parse", "feature~1").strip()  # the feature's docs-only commit
    p = gs.plan(repo, base, docs, git_env(repo))
    assert p.reaches_bed is False
    assert not _stamps_a_bed_lane(p)
    assert p.hosted == []
    assert p.stamped == [], "the static lanes are CI's, not the tip's"
    assert not p.needs_local_gate


def test_the_report_names_a_hosted_lane_with_its_job(monkeypatch):
    monkeypatch.setattr(gs, "HOSTED_LANES", {"make coverage-bed": "bed-job"})
    assert gs._rendered("make coverage-bed") == "  make coverage-bed  (hosted — CI job bed-job)"
    assert gs._rendered("make check-breaking") == "  make check-breaking"


def test_the_rendered_report_names_a_hosted_lane_with_its_job(monkeypatch):
    scope = _scope([gs.Change("src/otto/host/unix.py", "M")])
    assert "make coverage-bed" in gs.commands(scope, **TIP)
    monkeypatch.setattr(gs, "HOSTED_LANES", {"make coverage-bed": "bed-job"})
    report = gs.render(
        scope,
        scope,
        base="origin/main",
        merge_base="abc",
        commit_range="a..b",
        tip_range="abc..HEAD",
        count=1,
    )
    assert "\n  make coverage-bed  (hosted — CI job bed-job)\n" in report
    assert "\n  make check-breaking\n" in report


def test_a_lane_both_suspended_and_hosted_is_suspended_only(tmp_path, monkeypatch):
    monkeypatch.setattr(gs, "SUSPENDED_LANES", {"make coverage-bed": "test: held back"})
    monkeypatch.setattr(gs, "HOSTED_LANES", {"make coverage-bed": "bed-job"})
    repo = _repo(tmp_path)
    base = _git(repo, "rev-parse", "main").strip()
    tip = _git(repo, "rev-parse", "feature").strip()
    p = gs.plan(repo, base, tip, git_env(repo))
    assert p.suspended == ["make coverage-bed"]
    assert "make coverage-bed" not in p.hosted
    assert gs.held_back("make coverage-bed") == ("suspended", "test: held back")


def test_check_breaking_accepts_a_range_ending_at_the_sha_head_resolves_to(tmp_path):
    # the plan's live line names the tip by sha; check-breaking must take that for HEAD
    repo = _repo(tmp_path)  # HEAD is the feature tip
    base = _git(repo, "rev-parse", "main").strip()
    tip = _git(repo, "rev-parse", "HEAD").strip()
    live = gs.plan(repo, base, tip, git_env(repo)).live
    assert live == [f"make check-breaking RANGE={base}..{tip}"]
    check_breaking_marks.require_range_ends_at_head(repo, live[0].partition("RANGE=")[2])


def test_the_admission_imports_need_only_the_stdlib_and_tomli():
    """CI's admission runs under ``uv run --no-project --with tomli``: no otto, no packaging."""
    code = (
        "import sys; "
        f"sys.path.insert(0, {str(CHECKOUT_ROOT)!r}); "
        "import scripts.gate_scope, scripts.gate_stamp_common, scripts.local_gate_status; "
        "bad = [m for m in sys.modules if m == 'otto' or m.startswith('otto.') "
        "or m == 'packaging' or m.startswith('packaging.')]; "
        "print(bad); sys.exit(1 if bad else 0)"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-c", code], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stdout + done.stderr


# --- the import-budget gate's scope ----------------------------------------


_EMPTY_SCOPE = gs.classify([], lambda rev, path: None, "a", "b", set())


@pytest.mark.parametrize(
    ("classes", "changed", "eligible"),
    [
        (["src-leaf"], [], True),
        (["escalate"], [], True),
        (["full"], [], True),
        (["scripts"], [], True),
        (["docs"], [], False),
        (["none", "docs"], [], False),
        (["tests-leaf"], [], False),
        (["tests-leaf"], ["tests/unit/import_budget/approved_growth.json"], True),
    ],
)
def test_budget_eligible_reads_the_classes_and_the_approvals_path(classes, changed, eligible):
    import dataclasses

    scope = dataclasses.replace(_EMPTY_SCOPE, classes=classes, changed_paths=changed)
    assert gs.budget_eligible(scope) is eligible


_APPROVALS = "tests/unit/import_budget/approved_growth.json"


@pytest.mark.parametrize(
    ("before", "after", "every"),
    [
        ({}, {_APPROVALS: "{}"}, True),
        ({_APPROVALS: "{}"}, {_APPROVALS: '{"base": "v1"}'}, True),
        ({_APPROVALS: "{}"}, {_APPROVALS: None}, True),
        ({_APPROVALS: "{}"}, {_APPROVALS: None, "docs/moved.json": "{}"}, True),
        ({_APPROVALS: "{}"}, {"src/otto/host/x.py": "x = 1\n"}, False),
    ],
    ids=["added", "edited", "deleted", "renamed", "untouched"],
)
def test_any_change_to_the_approvals_file_measures_every_python(
    tmp_path: Path, capsys, monkeypatch, before, after, every
):
    """An approval can name one Python and the release judges all of them. A deleted file is in
    no list of the files that are left, and it takes its approvals with it."""
    repo = _repo(tmp_path)
    for files in (before, after):
        for path, text in files.items():
            if text is None:
                (repo / path).unlink()
            else:
                (repo / path).parent.mkdir(parents=True, exist_ok=True)
                (repo / path).write_text(text)
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "--allow-empty", "-m", "change")
    span = ["--tip", "HEAD", "--base", "HEAD~1"]
    assert _main(monkeypatch, repo, "--budget-every-python", *span) == 0
    assert capsys.readouterr().out == f"run={str(every).lower()}\n"
    assert _main(monkeypatch, repo, "--budget-eligible", *span) == 0
    assert capsys.readouterr().out == "run=true\n"


def test_the_budget_eligible_flag_prints_run_true_or_false(tmp_path: Path, capsys, monkeypatch):
    repo = _repo(tmp_path)
    flag = ["--budget-eligible", "--tip"]
    assert _main(monkeypatch, repo, *flag, "HEAD~1", "--base", "HEAD~2") == 0
    assert capsys.readouterr().out == "run=false\n", "a docs edit cannot move the budget"
    assert _main(monkeypatch, repo, *flag, "HEAD", "--base", "HEAD~1") == 0
    assert capsys.readouterr().out == "run=true\n", "a src edit can"
    assert _main(monkeypatch, repo, *flag, "HEAD", "--base", "no-such-rev") == 1
    assert "gate-scope:" in capsys.readouterr().err


# --- the host record's inputs ------------------------------------------------


def _tests_imports(path: Path) -> "set[str]":
    """The ``tests.`` modules *path* imports, anywhere in the module."""
    import ast

    names: "set[str]" = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
    return {n for n in names if n == "tests" or n.startswith("tests.")}


def _module_file(name: str) -> "Path | None":
    base = CHECKOUT_ROOT / Path(*name.split("."))
    for candidate in (base.with_suffix(".py"), base / "__init__.py"):
        if candidate.is_file():
            return candidate
    return None


def test_every_module_the_harness_imports_from_tests_is_a_host_record_input():
    """The harness's ``tests.`` imports outside its package, and theirs one level on, are
    all inputs: a change to one runs the host-record lane, so the list cannot rot."""
    package = CHECKOUT_ROOT / "tests/unit/host_record"
    first = set().union(*(_tests_imports(p) for p in package.rglob("*.py")))
    first = {n for n in first if not n.startswith("tests.unit.host_record")}
    files = {f for f in map(_module_file, first) if f is not None}
    assert files, "the harness imports nothing from tests/ (guard misparse?)"
    second = set().union(*(_tests_imports(f) for f in files))
    files |= {f for f in map(_module_file, second) if f is not None}
    rels = sorted(f.relative_to(CHECKOUT_ROOT).as_posix() for f in files)
    missing = [r for r in rels if not gs._match(r, gs.HOST_RECORD_INPUTS)]
    assert not missing, (
        f"the harness is built from these, but HOST_RECORD_INPUTS misses them: {missing}"
    )


@pytest.mark.parametrize(
    ("path", "reached"),
    [
        ("src/otto/host/x.py", True),
        ("tests/unit/host_record/_generate.py", True),
        ("tests/unit/host/test_session.py", True),
        ("tests/_fixtures/fake_shell.py", True),
        ("tests/conftest.py", True),
        ("noxfile.py", True),
        (".github/workflows/ci.yml", True),
        ("uv.lock", True),
        (".github/actions/hostless-setup/action.yml", True),
        ("scripts/render_identity_page.py", False),
        ("docs/cli/host/users.md", False),
        (".github/workflows/nightly.yml", False),
    ],
)
def test_host_record_reach_reads_the_input_list(path, reached):
    import dataclasses

    scope = dataclasses.replace(_EMPTY_SCOPE, changed_paths=[path])
    assert gs.host_record_reach(scope) is reached


@pytest.mark.parametrize(
    ("diff", "eligible"),
    [
        (["src/otto/host/unix_host.py"], True),
        (["tests/unit/host_record/scenarios.py"], True),
        (["tests/_fixtures/fake_shell.py"], True),
        (["noxfile.py"], True),
        ([".github/workflows/ci.yml"], True),
        ([".github/actions/hostless-setup/action.yml"], True),
        (["docs/contributing.md"], False),
        (["docs/cli/host/users.md", "scripts/render_identity_page.py"], False),
        (["tests/unit/result/test_result.py"], False),
    ],
)
def test_the_host_record_flag_runs_the_lane_only_for_a_diff_reaching_an_input(
    diff, eligible, monkeypatch, capsys
):
    """The `--host-record-eligible` verb end to end over a classified diff."""
    import argparse

    changes = [gs.Change(p, "M") for p in diff]
    monkeypatch.setattr(
        gs,
        "scope_between",
        lambda repo, base, tip, env=None: gs.classify(
            changes, lambda rev, path: None, base, tip, set(diff)
        ),
    )
    args = argparse.Namespace(repo=Path(), base="b", tip="t")
    assert gs._eligible_verb(args, None, "--host-record-eligible", gs.host_record_reach) == 0
    assert capsys.readouterr().out == f"run={'true' if eligible else 'false'}\n"


@pytest.mark.parametrize(
    ("path", "names"),
    [
        (".github/required_contexts.json", ["required_contexts.json", "REQUIRED_CONTEXTS_FILE"]),
        (".python-versions", [".python-versions"]),
    ],
)
def test_a_config_row_is_every_reader_of_its_file(path, names):
    """A pinned data file routes to the tests that read it, and the row names every one."""
    sources = {
        p: (CHECKOUT_ROOT / p).read_text()
        for p in _head_paths()
        if p.startswith("tests/") and p.endswith(".py")
    }
    assert gs.classify_path(path) == gs.TESTS_LEAF
    assert gs.config_readers(sources, names) == gs.CONFIG_ROWS[path]


def _runner_records() -> "list[dict[str, str]]":
    from scripts.bed import hosted

    every = hosted.lanes_for("workflow_dispatch")
    return [*every["unix"], *every["guests"]]


def test_the_runners_tunnel_soak_runs_once_as_the_gate_runs_it():
    """The runner's command for one pass of the soak is :func:`gs.stability_once`'s line."""
    [record] = [r for r in _runner_records() if r["lane"] == "stability-tunnel"]
    assert record["command"] == gs.stability_once("stability-tunnel")


def test_the_runners_lanes_take_the_gates_arguments():
    records = _runner_records()
    assert records
    for record in records:
        lane = record["lane"]
        expected = gs.stability_once(lane) if lane.startswith("stability-") else f"make {lane}"
        assert record["command"] == expected, lane


# --- LANE_PARTS: one table says what a bed lane's parts are --------------------------------

_SPLITS = {
    "make coverage-bed": [
        "make coverage-bed-unix",
        "make coverage-bed-modules",
        "make coverage-bed-guests",
    ],
    "make conformance-bed": [
        "make conformance-bed-unix",
        "make conformance-bed-guests",
        "make conformance-results",
    ],
}


def _patch_split(monkeypatch):
    """Give both lanes their parts, and host the first part of each."""
    monkeypatch.setattr(gs, "LANE_PARTS", _SPLITS)
    monkeypatch.setattr(gs, "SUSPENDED_LANES", {})
    monkeypatch.setattr(gs, "HOSTED_LANES", {parts[0]: "bed-job" for parts in _SPLITS.values()})


def _patch_whole(monkeypatch):
    """No lane split, held back or hosted: whatever the real tables say today."""
    for table in ("LANE_PARTS", "HOSTED_LANES", "SUSPENDED_LANES"):
        monkeypatch.setattr(gs, table, {})


def _whole_commands(monkeypatch, scope, tip):
    """The oracle's list with every lane whole: the baseline each split is compared with."""
    with monkeypatch.context() as inner:
        _patch_whole(inner)
        return gs.commands(scope, tip=tip, base="origin/main")


def _in_parts(lines):
    """The whole-lane list with each whole lane replaced by all its parts, in order."""
    out = []
    for line in lines:
        out += _SPLITS.get(line, [line])
    return list(dict.fromkeys(out))


_SPLIT_ROWS = [
    glob
    for glob, _commit, tip in gs.SPECIAL_TREES
    if "make conformance-bed" in tip and "*" not in glob
]
_BED_TEST = "tests/integration/host/test_new.py"
_SPLIT_SCOPES = {
    "a source change": ([gs.Change("src/otto/host/unix.py", "M")], {}),
    **{f"row {glob}": ([gs.Change(glob, "M")], {}) for glob in _SPLIT_ROWS},
    "a conformance helper": ([gs.Change("tests/conformance/_container_cells.py", "M")], {}),
    "a bed conftest": ([gs.Change("tests/conformance/conftest.py", "M")], {}),
    "an added bed test": ([gs.Change(_BED_TEST, "A")], {("head", _BED_TEST): _BED_MARKED}),
    "a deleted bed test": ([gs.Change(_BED_TEST, "D")], {("base", _BED_TEST): _BED_MARKED}),
    "an escalating change": ([gs.Change("Makefile", "M")], {}),
}


def test_the_scenarios_hold_every_conformance_row():
    """One scenario for each module routed to the bed lane alone, counted by no number."""
    assert set(_SPLIT_ROWS) == _BED_ONLY_CONFORMANCE_PATHS
    rows = {name.removeprefix("row ") for name in _SPLIT_SCOPES if name.startswith("row ")}
    assert rows == _BED_ONLY_CONFORMANCE_PATHS


def test_the_real_split_table_is_made_of_single_bed_goal_lines(monkeypatch):
    monkeypatch.setattr(gs, "HOSTED_LANES", PRODUCTION_HOSTED)
    assert {k: list(v) for k, v in gs.LANE_PARTS.items()} == _SPLITS, "these parts, in run order"
    parts = [part for found in gs.LANE_PARTS.values() for part in found]
    assert len(parts) == len(set(parts)), "a part is named once"
    for whole, found in gs.LANE_PARTS.items():
        assert found, f"{whole} is split into nothing"
        for line in [whole, *found]:
            assert len(gs.goals(line)) == 1
            assert gs.goals(line)[0] in gs.STAMPED_GOALS
        assert gs.is_bed(whole)
        assert whole not in parts, "a part is never itself a whole lane"
        assert gs.held_back(whole) is None or not any(map(gs.held_back, found)), (
            "a lane is held back whole or by its parts, not both"
        )


@pytest.mark.parametrize("tip", [True, False], ids=["tip", "commit"])
@pytest.mark.parametrize("name", list(_SPLIT_SCOPES))
def test_a_lane_with_a_hosted_part_is_named_as_all_its_parts(name, tip, monkeypatch):
    changes, files = _SPLIT_SCOPES[name]
    scope = _scope(changes, files)
    whole = _whole_commands(monkeypatch, scope, tip)
    _patch_split(monkeypatch)
    assert gs.commands(scope, tip=tip, base="origin/main") == _in_parts(whole)


@pytest.mark.parametrize("tip", [True, False], ids=["tip", "commit"])
@pytest.mark.parametrize("name", list(_SPLIT_SCOPES))
def test_a_lane_runs_whole_while_none_of_its_parts_is_held_back(name, tip, monkeypatch):
    changes, files = _SPLIT_SCOPES[name]
    scope = _scope(changes, files)
    whole = _whole_commands(monkeypatch, scope, tip)
    _patch_split(monkeypatch)
    monkeypatch.setattr(gs, "HOSTED_LANES", {})
    assert gs.commands(scope, tip=tip, base="origin/main") == whole


@pytest.mark.parametrize("table", ["HOSTED_LANES", "SUSPENDED_LANES"])
@pytest.mark.parametrize("lane", list(_SPLITS))
def test_a_part_held_back_splits_its_own_lane_only(lane, table, monkeypatch):
    _patch_split(monkeypatch)
    monkeypatch.setattr(gs, "HOSTED_LANES", {})
    monkeypatch.setattr(gs, table, {_SPLITS[lane][-1]: "held"})
    (other,) = set(_SPLITS) - {lane}
    assert gs.expand_parts([other, lane]) == [other, *_SPLITS[lane]]


def test_a_lane_held_back_whole_is_not_split(monkeypatch):
    """Its parts would otherwise run while the lane they make up is suspended."""
    _patch_split(monkeypatch)
    monkeypatch.setattr(gs, "SUSPENDED_LANES", {"make coverage-bed": "test: held back"})
    assert gs.expand_parts(["make coverage-bed"]) == ["make coverage-bed"]


@pytest.mark.parametrize("name", list(_SPLIT_SCOPES))
def test_every_scenario_names_a_split_lane_in_a_column(name, monkeypatch):
    """The comparison above proves something only where a whole lane is named."""
    changes, files = _SPLIT_SCOPES[name]
    scope = _scope(changes, files)
    named = [
        line
        for tip in (True, False)
        for line in _whole_commands(monkeypatch, scope, tip)
        if line in _SPLITS
    ]
    assert named, f"{name} names no lane the table splits"


def test_the_commit_column_of_a_full_gate_names_the_parts_of_the_bed_half(monkeypatch):
    scope = _scope([gs.Change("Makefile", "M")])
    _patch_split(monkeypatch)
    lines = gs.commands(scope, tip=False, base="origin/main")
    assert _SPLITS["make coverage-bed"] == [line for line in lines if "coverage-bed" in line]


def test_a_lane_the_table_does_not_split_passes_through_untouched(monkeypatch):
    _patch_split(monkeypatch)
    lines = ["make check-vocabulary", gs.STABILITY_UNIX, 'make quick PATHS="a b"', "make docs"]
    assert gs.expand_parts(lines) == lines


@pytest.mark.parametrize(
    "line", ["make coverage-bed WORKERS=3", "make check-python coverage-bed"], ids=["var", "beside"]
)
def test_a_split_lane_named_in_any_other_form_than_its_line_is_refused(line, monkeypatch):
    _patch_split(monkeypatch)
    with pytest.raises(gs.UnknownGoalError, match="the lane coverage-bed, which has parts"):
        gs.expand_parts([line])


def test_a_line_of_an_unknown_goal_raises_at_the_tip_and_at_the_commit(monkeypatch):
    with pytest.raises(gs.UnknownGoalError):
        gs.expand_parts(["make no-such-goal"])
    scope = dataclasses.replace(
        _scope([gs.Change("src/otto/host/unix.py", "M")]),
        special=["make no-such-goal"],
        special_tip=["make no-such-goal"],
    )
    for tip in (True, False):
        with pytest.raises(gs.UnknownGoalError):
            gs.commands(scope, tip=tip, base="origin/main")
    commit_only = dataclasses.replace(scope, special_tip=[])
    with pytest.raises(gs.UnknownGoalError):
        gs.commands(commit_only, tip=False, base="origin/main")


def test_a_part_of_an_unknown_goal_raises(monkeypatch):
    monkeypatch.setattr(gs, "LANE_PARTS", {"make coverage-bed": ["make coverage-bed-nowhere"]})
    with pytest.raises(gs.UnknownGoalError):
        gs.expand_parts(["make coverage-bed"])


@pytest.mark.parametrize("part_first", [True, False], ids=["part-first", "whole-first"])
def test_a_part_named_beside_its_whole_lane_is_listed_once(part_first, monkeypatch):
    _patch_split(monkeypatch)
    part = "make conformance-bed-guests"
    base = _scope([gs.Change("src/otto/host/unix.py", "M")])
    scope = dataclasses.replace(
        base,
        bed_lanes=[part] if part_first else ["make conformance-bed"],
        special_tip=["make conformance-bed"] if part_first else [part],
    )
    lines = gs.commands(scope, tip=True, base="origin/main")
    conformance = [line for line in lines if "make conformance-" in line]
    assert sorted(conformance) == sorted(_SPLITS["make conformance-bed"])
    assert conformance[0] == (part if part_first else "make conformance-bed-unix")


def _host_branch(repo):
    """A branch off main whose one commit changes src/otto/host: it reaches conformance-bed."""
    _git(repo, "checkout", "-qb", "hostfeat", "main")
    (repo / "src/otto/host").mkdir(parents=True)
    (repo / "src/otto/host/unix.py").write_text("x = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "host")
    return _git(repo, "rev-parse", "hostfeat").strip()


@pytest.mark.parametrize("branch", ["feature", "host"])
def test_the_parts_of_a_plan_are_stamped_hosted_or_suspended_and_together_the_whole(
    branch, tmp_path, monkeypatch
):
    repo = _repo(tmp_path)
    base = _git(repo, "rev-parse", "main").strip()
    tip = _host_branch(repo) if branch == "host" else _git(repo, "rev-parse", "feature").strip()
    with monkeypatch.context() as inner:
        _patch_whole(inner)
        whole = gs.plan(repo, base, tip, git_env(repo))
    assert any(key in _SPLITS for key in whole.stamped)
    _patch_split(monkeypatch)
    holds = {"make coverage-bed-unix": "bed-job", "make conformance-bed-unix": "bed-job"}
    monkeypatch.setattr(gs, "HOSTED_LANES", holds)
    monkeypatch.setattr(gs, "SUSPENDED_LANES", {"make coverage-bed-guests": "test: held back"})
    p = gs.plan(repo, base, tip, git_env(repo))
    assert p.hosted == [key for key in _in_parts(whole.stamped) if key in holds]
    assert p.suspended == ["make coverage-bed-guests"]
    assert not set(p.stamped) & set(_SPLITS)
    named = [*p.stamped, *p.hosted, *p.suspended]
    assert sorted(named) == sorted(_in_parts(whole.stamped))
    assert p.reaches_bed is True


def test_a_path_with_an_unbalanced_quote_is_quoted_in_the_ruff_and_ty_lines():
    path = "src/otto/cli/it's.py"
    scope = _scope([gs.Change(path, "M")], head_paths={path, "tests/unit/cli/test_a.py"})
    lines = gs.commands(scope, tip=False, base="origin/main")
    assert f"uv run ruff check {shlex.quote(path)}" in lines
    assert f"uv run ty check {shlex.quote(path)}" in lines
    assert all(shlex.split(line) for line in lines)


def test_main_reports_an_unclassified_line_and_exits_2(tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path)

    def refuse(*args, **kwargs):
        raise gs.UnknownGoalError("the oracle emitted a lane it does not classify: make x")

    monkeypatch.setattr(gs, "render", refuse)
    assert _main(monkeypatch, repo, "--base", "main") == 2
    assert "does not classify: make x" in capsys.readouterr().err


def test_a_provisioning_change_plans_the_hosted_lanes_for_github_and_the_rest_here(
    tmp_path, monkeypatch
):
    """The shipped table: the change reaches every hosted lane, and no bed lane is left here."""
    monkeypatch.setattr(gs, "HOSTED_LANES", PRODUCTION_HOSTED)
    repo = _repo(tmp_path)
    base = _git(repo, "rev-parse", "feature").strip()
    (repo / "scripts/bed/provision").mkdir(parents=True)
    (repo / "scripts/bed/provision/docker.sh").write_text("x\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "provision")
    tip = _git(repo, "rev-parse", "HEAD").strip()
    p = gs.plan(repo, base, tip, git_env(repo))
    assert p.hosted == [
        "make conformance-bed-unix",
        "make conformance-bed-guests",
        "make conformance-results",
        "make coverage-bed-unix",
        "make coverage-bed-modules",
        "make coverage-bed-guests",
        gs.STABILITY_TUNNEL,
        gs.STABILITY_UNIX,
        gs.STABILITY_EMBEDDED,
        gs.CAPTURES_LANE,
    ]
    assert p.stamped == []
    assert not p.needs_local_gate
    assert p.reaches_bed is True


def _tip_hosted(path, status="M"):
    lines = gs.commands(_scope([gs.Change(path, status)]), **TIP)
    return {key for key in map(gs.lane_key, lines) if gs.is_hosted(key)}


@pytest.mark.parametrize(
    "path",
    [
        ".github/workflows/bed.yml",
        ".github/actions/bed-setup/action.yml",
        ".github/actions/bed-tree-clean/action.yml",
        "scripts/bed/runner_bed.py",
        "scripts/bed/hosted.py",
        "scripts/bed/image/Dockerfile",
        "scripts/bed/guest_files.py",
        "scripts/bed/guests/busybox.sh",
        ".github/actions/hostless-setup/action.yml",
        "scripts/ci_apt_install.sh",
        "scripts/gate_tip.py",
        "scripts/local_gate_status.py",
        "tests/_fixtures/busybox_pins.json",
    ],
)
def test_a_change_to_what_the_hosted_lanes_run_on_needs_them_all(monkeypatch, path):
    assert _tip_hosted(path) == set(), "nothing is hosted: the rule adds nothing"
    monkeypatch.setattr(gs, "HOSTED_LANES", PRODUCTION_HOSTED)
    assert _tip_hosted(path) == set(PRODUCTION_HOSTED)
    assert _tip_hosted(path, "D") == set(PRODUCTION_HOSTED)


def test_every_file_the_unix_job_starts_from_reaches_a_hosted_lane(monkeypatch):
    """The scripts and actions that bed.yml's jobs, their actions and ``runner_bed.py`` name
    themselves; what those scripts import in turn is not followed."""
    monkeypatch.setattr(gs, "HOSTED_LANES", PRODUCTION_HOSTED)
    actions = {".github/workflows/bed.yml"}
    todo = list(actions)
    while todo:
        text = (CHECKOUT_ROOT / todo.pop()).read_text()
        named = re.findall(r"uses: \./(\.github/actions/[\w-]+)", text)
        new = {f"{name}/action.yml" for name in named} - actions
        actions |= new
        todo += new
    read = actions | {"scripts/bed/runner_bed.py"}
    text = "\n".join((CHECKOUT_ROOT / path).read_text() for path in read)
    imported = re.findall(r"^\s*from scripts\.(\w+) import", text, re.MULTILINE)
    imported += re.findall(r"^\s*from scripts import (\w+)", text, re.MULTILINE)
    files = {f"scripts/{name}.py" for name in imported} | set(
        re.findall(r"scripts/[\w/]+\.(?:sh|py)", text)
    )
    files = read | {path for path in files if (CHECKOUT_ROOT / path).is_file()}
    assert {"scripts/ci_apt_install.sh", "scripts/gate_tip.py", "scripts/lab_health.py"} <= files
    assert [path for path in sorted(files) if not _tip_hosted(path)] == []


@pytest.mark.parametrize(
    "path", ["scripts/conformance_results.py", "tests/conformance/expected.toml"]
)
def test_the_expected_results_and_their_judge_each_need_both_halves_and_the_judge(
    monkeypatch, path
):
    monkeypatch.setattr(gs, "HOSTED_LANES", PRODUCTION_HOSTED)
    assert _tip_hosted(path) >= set(_SPLITS["make conformance-bed"])


def test_a_suspended_lane_is_not_added_for_what_it_runs_on(monkeypatch):
    monkeypatch.setattr(gs, "HOSTED_LANES", PRODUCTION_HOSTED)
    monkeypatch.setattr(gs, "SUSPENDED_LANES", {gs.STABILITY_TUNNEL: "why"})
    lines = gs.commands(_scope([gs.Change("scripts/bed/runner_bed.py", "M")]), **TIP)
    assert "make conformance-bed-unix" in lines
    assert gs.STABILITY_TUNNEL not in lines


@pytest.mark.parametrize("path", ["docs/contributing.md", "scripts/junit_durations.py"])
def test_a_change_beside_what_the_hosted_lanes_run_on_needs_none_of_them(monkeypatch, path):
    monkeypatch.setattr(gs, "HOSTED_LANES", PRODUCTION_HOSTED)
    assert _tip_hosted(path) == set()


def test_with_every_conformance_part_hosted_the_tip_names_no_local_part_of_it(monkeypatch):
    monkeypatch.setattr(gs, "HOSTED_LANES", PRODUCTION_HOSTED)
    parts = gs.expand_parts(["make conformance-bed"])
    assert parts == _SPLITS["make conformance-bed"]
    assert all(gs.held_back(part) is not None for part in parts)


def test_the_reader_tells_a_file_a_revision_lacks_from_one_git_failed_to_read(
    tmp_path, monkeypatch
):
    repo = TmpGitRepo(tmp_path / "repo")
    repo.write("a.py", "x = 1\n")
    repo.commit("a")
    read = gs._reader(repo.root, None)
    assert read("HEAD", "a.py") == "x = 1\n"
    assert read("HEAD", "gone.py") is None
    failing_ls_tree(monkeypatch)
    with pytest.raises(gs.GateScopeError, match="simulated failure"):
        read("HEAD", "a.py")
