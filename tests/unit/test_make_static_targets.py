"""The tree-pure static targets and the gate entry points' Makefile wiring."""

import re

import pytest

from tests._fixtures.make_recipes import makefile_live_recipe
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.test_lane_invariants import make_reachable
from tests.unit.test_make_release_lanes import _recipe, _rule

pytestmark = pytest.mark.interpreter_agnostic

_MAKEFILE = (CHECKOUT_ROOT / "Makefile").read_text()


def _targets(text: str) -> list[str]:
    return re.findall(r"^([A-Za-z0-9_-]+)\s*:(?!=)", text, re.MULTILINE)


def test_lock_check_is_uv_lock_check():
    assert [line.strip() for line in _recipe("lock-check").splitlines()] == [
        '@$(SAY) "uv lock --check"',
        "@uv lock --check",
    ]


def test_check_python_checks_the_lock_first_then_the_static_lanes_one_goal_per_line():
    prereqs, recipe = _rule(_MAKEFILE, "check-python")
    assert prereqs == []
    assert [line.strip() for line in recipe] == [
        "@$(MAKE) lock-check",
        "@$(MAKE) lint-python",
        "@$(MAKE) typecheck-python",
    ]
    # One goal per `$(MAKE)` line is what lets the census follow the recipe.
    assert {"lock-check", "lint-python", "typecheck-python"} <= set(
        make_reachable("check-python", _MAKEFILE)
    )


def test_only_check_breaking_reads_the_range():
    readers = sorted(
        {
            t
            for t in set(_targets(_MAKEFILE))
            if any("$(RANGE)" in line for line in makefile_live_recipe(_MAKEFILE, t))
        }
    )
    assert readers == ["check-breaking"]


@pytest.mark.parametrize("entry", ["gate-tip", "gate-status"])
def test_the_gate_entry_points_run_python_locked(entry):
    assert _recipe(entry).strip().startswith("@uv run --locked python scripts/gate_tip.py")


def test_the_hook_runs_python_locked():
    hook = (CHECKOUT_ROOT / ".githooks/pre-push").read_text()
    assert 'exec uv run --locked python scripts/gate_tip.py --pre-push --remote "$1"' in hook


def test_nox_typecheck_runs_the_make_target():
    noxfile = (CHECKOUT_ROOT / "noxfile.py").read_text()
    assert 'session.run("make", "typecheck-python", external=True)' in noxfile


@pytest.mark.parametrize("script", ["check_shrinking_rules.py", "check_conformance_losses.py"])
def test_check_breaking_compares_with_the_start_of_its_range(script):
    """The `--against` legs ride on the one resolved range; each script takes its merge base."""
    recipe = [line.strip() for line in makefile_live_recipe(_MAKEFILE, "check-breaking")]
    assert (
        f"@uv run python scripts/{script} --against $(firstword $(subst .., ,$(RANGE)))"
    ) in recipe


def test_module_guests_is_a_phony_target():
    assert re.search(r"^\.PHONY:.*\smodule-guests(\s|$)", _MAKEFILE, re.MULTILINE)
