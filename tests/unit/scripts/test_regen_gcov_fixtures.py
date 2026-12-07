"""The gcov fixture generator's pure tables."""

from pathlib import Path

import pytest

from scripts.regen_gcov_fixtures import COMPILERS, reference_lcov_argv
from tests._fixtures.gcov_records import FIXTURE_IDS, GCOV_FIXTURES

pytestmark = pytest.mark.interpreter_agnostic


def test_reference_lcov_argv():
    assert reference_lcov_argv(Path("/d"), "/g", Path("/o.info"), Path("/e.rc")) == [
        "lcov",
        "--capture",
        "--directory",
        "/d",
        "--gcov-tool",
        "/g",
        "--rc",
        "branch_coverage=1",
        "--rc",
        "derive_function_end_line=0",
        "--ignore-errors",
        "source",
        "--config-file",
        "/e.rc",
        "--output-file",
        "/o.info",
    ]


def test_every_compiler_has_a_fixture_directory():
    on_disk = sorted(p.name for p in GCOV_FIXTURES.iterdir() if p.name != "sample")
    assert sorted(COMPILERS) == on_disk == sorted(FIXTURE_IDS)
