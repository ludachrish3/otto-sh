"""Dependabot's groups sort a bump by what landing it costs.

Membership is decided by the routine groups' exclusions: Dependabot gives a
package to the group whose pattern names it most specifically and checks
update-types only when it builds that group's pull request, so a one-package
group with update-types would claim a package and reject its other bumps,
which then skip the routine groups and open alone (the comment at the top of
``.github/dependabot.yml`` cites the dependabot-core source).

Each routine group's name says what its pull request holds: Python packages a
user's install gets (``routine-runtime``), Python packages only otto's own
development uses (``routine-dev``), and the dashboard's npm packages
(``routine-web``).
"""

import pytest
import yaml

from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic

CONFIG = yaml.safe_load((CHECKOUT_ROOT / ".github" / "dependabot.yml").read_text())

ALWAYS_ALONE = {
    "uv": ["ty", "ruff", "typer", "pytest", "pytest-asyncio"],
    "npm": ["@biomejs/biome", "knip"],
}

ROUTINE = {
    "uv": {"routine-runtime": "production", "routine-dev": "development"},
    "npm": {"routine-web": None},
}
"""Each ecosystem's routine groups, and the dependency-type each is limited to (None: every one)."""


def _groups(ecosystem: str) -> dict:
    (update,) = [u for u in CONFIG["updates"] if u["package-ecosystem"] == ecosystem]
    return update["groups"]


def _routine_cases() -> "list[tuple[str, str, str | None]]":
    return [(eco, name, kind) for eco, groups in ROUTINE.items() for name, kind in groups.items()]


@pytest.mark.parametrize(("ecosystem", "name", "dependency_type"), _routine_cases())
def test_a_routine_group_takes_patch_and_minor_of_all_but_the_packages_that_land_alone(
    ecosystem, name, dependency_type
):
    expected = {
        "patterns": ["*"],
        "exclude-patterns": ALWAYS_ALONE[ecosystem],
        "update-types": ["minor", "patch"],
    }
    if dependency_type is not None:
        expected["dependency-type"] = dependency_type
    assert _groups(ecosystem)[name] == expected


@pytest.mark.parametrize("ecosystem", sorted(ROUTINE))
def test_every_routine_group_says_what_it_holds(ecosystem):
    """No group is named plain ``routine``: the name tells runtime, dev and web apart."""
    named = {name for name in _groups(ecosystem) if name.startswith("routine")}
    assert named == set(ROUTINE[ecosystem])


@pytest.mark.parametrize("ecosystem", sorted(ALWAYS_ALONE))
def test_only_the_routine_groups_restrict_update_types(ecosystem):
    """A narrower group with update-types would keep its package's other bumps out of
    the routine groups; their own restriction only keeps majors out of them."""
    for name, group in _groups(ecosystem).items():
        if name not in ROUTINE[ecosystem]:
            assert "update-types" not in group, name
