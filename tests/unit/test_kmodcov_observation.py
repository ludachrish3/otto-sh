"""A guest record's attribution field: written for a 2.6.16 cell only while its note clears it."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.e2e.cov._kmodcov_observation import (
    ATTRIBUTION_FINDINGS,
    attribution_cleared,
    observation_record,
)
from tests.e2e.cov._project5_build import TOOLCHAINS_KEY, Toolchain

pytestmark = pytest.mark.interpreter_agnostic

CONTRACT = "tests/e2e/cov/test_kmodcov_conformance_e2e.py::test_reset_zeroes_then_counts_are_exact"


def _record(profile: str, findings: Path) -> dict:
    config = SimpleNamespace(stash={})
    config.stash[TOOLCHAINS_KEY] = {
        profile: Toolchain(profile, {}, compiler_version="4.7.3", kernel_release="2.6.16.62")
    }
    item = SimpleNamespace(nodeid=f"{CONTRACT}[{profile}]", config=config, stash={})
    return observation_record(
        item=item,
        profile=profile,
        venue="guest",
        outcome="passed",
        summary=None,
        findings=findings,
    )


def test_a_2616_record_carries_attribution_only_when_cleared(tmp_path):
    findings = tmp_path / "FINDINGS-5-attribution.md"

    findings.write_text("2.6.16 cells: CLEARED\n\nThe rest of the note.\n")
    assert _record("kg2616-64-gcc", findings)["attribution"] == "FINDINGS-5"
    assert "attribution" not in _record("kg2625-64-gcc", findings)

    # The note as the owner worded it: the first line begins with the cleared words.
    findings.write_text("2.6.16 cells: CLEARED TO RUN, not yet passing (...)\n")
    assert _record("kg2616-32-gcc", findings)["attribution"] == "FINDINGS-5"

    findings.write_text("2.6.16 cells: BLOCKED (the serial stall)\n")
    assert "attribution" not in _record("kg2616-64-gcc", findings)

    # Cleared only on its first line: a later line saying so does not count.
    findings.write_text("2.6.16 cells: BLOCKED\n2.6.16 cells: CLEARED\n")
    assert "attribution" not in _record("kg2616-64-gcc", findings)

    findings.unlink()
    assert "attribution" not in _record("kg2616-64-gcc", findings)
    assert "attribution" not in _record("kg2625-64-gcc", findings)


def test_the_committed_note_clears_the_2616_cells():
    # The guest cells of 2.6.16 run only while the note's first line clears them;
    # a rewording that drops the cleared words switches every one of them off.
    assert attribution_cleared(), ATTRIBUTION_FINDINGS.read_text(encoding="utf-8").splitlines()[0]
