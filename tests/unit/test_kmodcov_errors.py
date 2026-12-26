"""The reference page's error table and the lanes' copy of it are one table."""

import errno
import re

import pytest

from tests._fixtures.kmodcov_errors import ERRORS, OPERATIONS, allowed
from tests._fixtures.kmodcov_routes import SCENARIOS
from tests._fixtures.paths import CHECKOUT_ROOT

# It tests the kernel-coverage lanes' helpers, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic

PAGE = CHECKOUT_ROOT / "docs/cli/cov/instrumenting/kmodcov-reference.md"
SOURCES = {"the library": "library", "the module loader": "loader", "opening the file": "file"}


def _page_rows() -> "list[tuple[str, str, str]]":
    section = PAGE.read_text().split("\n### Errors\n", 1)[1].split("\n## ", 1)[0]
    rows = []
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if line.startswith("|") and cells[0] not in {"Operation", ""} and set(cells[0]) != {"-"}:
            rows.append((cells[0], cells[1].strip("`"), SOURCES[cells[2]]))
    return rows


def test_the_page_lists_exactly_the_errors_the_lanes_judge_by():
    assert _page_rows() == [(r.operation, r.error, r.source) for r in ERRORS]


def test_every_row_names_a_real_error_and_operation_once():
    assert all(hasattr(errno, r.error) for r in ERRORS)
    assert {r.operation for r in ERRORS} == set(OPERATIONS)
    assert len({(r.operation, r.error, r.source) for r in ERRORS}) == len(ERRORS)
    assert {s for r in ERRORS for s in r.scenarios} <= set(SCENARIOS)


def test_the_library_returns_no_error_the_table_lacks():
    """Every errno the library's own code names is in the table, as the library's."""
    named = set()
    for source in (CHECKOUT_ROOT / "src/otto/kmodcov").glob("kmodcov*.c"):
        text = re.sub(r"/\*.*?\*/", "", source.read_text(), flags=re.DOTALL)
        named |= set(re.findall(r"(?:return|err =|\?|:)\s*-(E[A-Z]+)\b", text))
    assert named
    # The caller of the directory creation turns this one into success.
    assert named - {"EEXIST"} <= {r.error for r in ERRORS if r.source == "library"}


@pytest.mark.parametrize(
    ("operation", "scenario", "errors"),
    [
        ("dump", "writers", set()),
        ("dump", "full", {"ENOSPC"}),
        ("dump", "read-only", {"EROFS"}),
        ("dump", "removed", {"ENOENT"}),
        ("dump", "unload-races", {"ENODEV", "ENOENT", "EACCES", "EINVAL"}),
        ("dump", "allocation-failure", {"ENOMEM", "ENOSPC", "ENFILE"}),
        ("load", "allocation-failure", {"ENOMEM"}),
        ("reset", "full", set()),
    ],
)
def test_a_scenario_allows_the_errors_it_causes_and_no_other(operation, scenario, errors):
    assert allowed(operation, scenario) == errors


def test_a_misspelt_operation_or_scenario_is_refused():
    with pytest.raises(ValueError, match="no operation"):
        allowed("dumps", "full")
    with pytest.raises(ValueError, match="no scenario"):
        allowed("dump", "fool")
