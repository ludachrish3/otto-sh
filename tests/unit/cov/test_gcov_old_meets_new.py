"""A capture lcov 2.0 stored and otto's capture of the same data merge without double counting."""

from pathlib import Path

import pytest

from otto.coverage.merge.tracefile import write_info
from tests._fixtures.gcov_records import (
    FIXTURE_IDS,
    GCOV_FIXTURES,
    assert_merges_without_double_counting,
    manifest,
    parsed,
)


@pytest.mark.parametrize("fixture_id", FIXTURE_IDS)
def test_lcov_and_otto_captures_merge(fixture_id: str, tmp_path: Path) -> None:
    otto_info = tmp_path / "otto.info"
    write_info(parsed(fixture_id), otto_info)
    # Classic text (gcc 4.8.5): lcov numbers that form's blocks in an order that
    # changes from run to run, so only line and function counts are asserted.
    assert_merges_without_double_counting(
        GCOV_FIXTURES / fixture_id / "expected.info",
        otto_info,
        block_order=manifest(fixture_id)["lcov"]["block_order_stable"],
    )
