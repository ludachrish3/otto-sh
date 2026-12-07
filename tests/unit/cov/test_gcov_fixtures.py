"""The checked-in gcov fixtures agree with the generator's table and hold the sample."""

import pytest

from scripts.regen_gcov_fixtures import COMPILERS
from tests._fixtures.gcov_records import FIXTURE_IDS, GCOV_FIXTURES, expected, manifest


@pytest.mark.parametrize("fixture_id", FIXTURE_IDS)
def test_manifest_agrees_with_the_compiler_table(fixture_id: str):
    found = manifest(fixture_id)
    assert found["form"] == COMPILERS[fixture_id].form
    assert found["options"] == COMPILERS[fixture_id].options
    for run in found["runs"]:
        raw = GCOV_FIXTURES / fixture_id / run["raw"]
        assert (raw / "stdout.txt").is_file()
        assert (raw / "stderr.txt").is_file()
    assert (found["batch"] is not None) == (found["form"] == "json")
    assert (GCOV_FIXTURES / fixture_id / "notes").is_dir() == (found["form"] == "text")


def _only(records: dict, suffix: str) -> str:
    matches = [path for path in records if path.endswith(suffix)]
    assert len(matches) == 1, f"paths ending {suffix}: {matches}"
    return matches[0]


@pytest.mark.parametrize("fixture_id", FIXTURE_IDS)
def test_expected_holds_the_sample(fixture_id: str):
    records = expected(fixture_id)
    _only(records, "/a/util.c")
    _only(records, "/b/util.c")
    assert any(path.endswith("/shared.h") for path in records)
    main = records[_only(records, "/main.c")]
    assert main.function_hits["never_called"] == 0
    assert None in main.branches.values()
    if "c++" in manifest(fixture_id)["languages"]:
        shapes = records[_only(records, "/shapes.cpp")]
        assert sum(name.startswith("_Z7largest") for name in shapes.functions) >= 2
