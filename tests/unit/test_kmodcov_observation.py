"""A guest record's attribution field, the clearance notes, and a methods record's two guests."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests._fixtures import kmodcov_matrix
from tests._fixtures.kmodcov_guests import pinned_sha256
from tests._fixtures.kmodcov_matrix import (
    CLEARANCE,
    METHODS,
    NOTES,
    SURFACES,
    Surface,
    cleared,
)
from tests._fixtures.kmodcov_published_all import published_all  # noqa: F401 -- a fixture
from tests.e2e.cov._kmodcov_observation import (
    observation_record,
    outcome_of,
    profile_of_item,
    read_records,
    record_phase,
)
from tests.e2e.cov._project5_build import TOOLCHAINS_KEY, Toolchain, note_image

pytestmark = pytest.mark.interpreter_agnostic

pytest_plugins = ["pytester"]

CONTRACT = "tests/e2e/cov/test_kmodcov_conformance_e2e.py::test_reset_zeroes_then_counts_are_exact"
TWO_SIX_SIXTEEN = ["kg2616-64-gcc", "kg2616-64-clang", "kg2616-32-gcc", "kg2616-32-clang"]


BOOTED = "ab" * 32


def _report(when: str, outcome: str, wasxfail: str = "") -> pytest.TestReport:
    """A real report, which decides for itself what ``failed`` and ``skipped`` mean."""
    report = pytest.TestReport(f"{CONTRACT}[x]", ("x", 1, "x"), {}, outcome, None, when)
    if wasxfail:
        report.wasxfail = wasxfail
    return report


@pytest.mark.parametrize(
    ("phases", "outcome"),
    [
        (["passed", "passed", "passed"], "passed"),
        (["passed", "failed", "passed"], "failed"),
        (["failed"], "error"),
        (["passed", "passed", "failed"], "error"),
        (["skipped"], "skipped"),
        (["passed", "skipped", "passed"], "skipped"),
        (["passed", "skipped known", "passed"], "xfailed"),
        (["passed", "failed known", "passed"], "xpassed"),
        (["passed"], "not-run"),
    ],
)
def test_the_outcome_is_read_from_every_phase(phases, outcome):
    """Each phase can veto a pass, and a skip is never one."""
    built = {
        when: _report(when, *said.split())
        for when, said in zip(("setup", "call", "teardown"), phases, strict=False)
    }
    assert outcome_of(built) == outcome


def _record(profile: str, *, venue: str = "guest", outcome: str = "passed", **images) -> dict:
    config = SimpleNamespace(stash={})
    config.stash[TOOLCHAINS_KEY] = {
        name: Toolchain(
            name, {}, compiler_version="4.7.3", kernel_release="2.6.16.62", image_sha256=image
        )
        for name, image in {profile: "", **images}.items()
    }
    item = SimpleNamespace(nodeid=f"{CONTRACT}[{profile}]", config=config, stash={})
    return observation_record(
        item=item, profile=profile, venue=venue, outcome=outcome, summary=None
    )


@pytest.mark.parametrize(
    ("profile", "venue", "guest"),
    [
        ("kg2625-64-plain-gcc", "guest", "kg2625-64-plain"),
        ("kg2625-64-roundtrip", "roundtrip", "kg2625-64"),
    ],
)
def test_a_guest_record_names_the_image_that_booted(profile, venue, guest):
    booted = _record(profile, venue=venue, **{profile: BOOTED})
    assert (booted["image_sha256"], booted["image_verified"]) == (BOOTED, True)
    # No verified boot: the record names the image the test would have run on.
    never = _record(profile, venue=venue, outcome="error")
    assert never["image_sha256"] == pinned_sha256(f"{guest}.bzImage")
    assert never["image_verified"] is False
    assert "base_image_sha256" not in booted


def test_a_methods_record_is_verified_only_when_both_boots_were():
    twin, base = "kg54-64-gcov", "kg54-64"
    both = _record(twin, venue=METHODS, **{twin: BOOTED, base: "cd" * 32})
    assert (both["image_sha256"], both["base_image_sha256"]) == (BOOTED, "cd" * 32)
    assert both["image_verified"] is True
    one = _record(twin, venue=METHODS, outcome="error", **{base: "cd" * 32})
    assert one["image_sha256"] == pinned_sha256("kg54-64-gcov.bzImage")
    assert one["image_verified"] is False


def test_a_bed_record_names_no_image():
    assert not {"image_sha256", "image_verified"} & set(_record("gcc-12", venue="bed"))


def test_a_boot_that_fails_does_not_keep_the_digest_of_the_boot_before_it():
    column = "kg2625-64-plain-gcc"
    config = SimpleNamespace(stash={TOOLCHAINS_KEY: {column: Toolchain(column, {}, "4.7.3")}})
    note_image(config, column, BOOTED)
    assert config.stash[TOOLCHAINS_KEY][column].image_sha256 == BOOTED
    note_image(config, column, "")
    assert config.stash[TOOLCHAINS_KEY][column] == Toolchain(column, {}, "4.7.3")


@pytest.fixture
def note(tmp_path, monkeypatch) -> Path:
    """FINDINGS-5 pointed at a scratch file the test words."""
    path = tmp_path / "FINDINGS-5-attribution.md"
    monkeypatch.setitem(NOTES, "FINDINGS-5", path)
    return path


def test_a_2616_record_carries_attribution_only_when_cleared(note):
    note.write_text("2.6.16 cells: CLEARED\n\nThe rest of the note.\n")
    assert _record("kg2616-64-gcc")["attribution"] == "FINDINGS-5"
    assert "attribution" not in _record("kg2625-64-gcc")

    # The note as the owner worded it: the first line begins with the cleared words.
    note.write_text("2.6.16 cells: CLEARED TO RUN, not yet passing (...)\n")
    assert _record("kg2616-32-gcc")["attribution"] == "FINDINGS-5"

    # CLEARED ends at a word break: a longer word is no verdict.
    note.write_text("2.6.16 cells: CLEAREDX\n")
    assert "attribution" not in _record("kg2616-64-gcc")

    note.write_text("2.6.16 cells: BLOCKED (the serial stall)\n")
    assert "attribution" not in _record("kg2616-64-gcc")

    # Cleared only on its first line: a later line saying so does not count.
    note.write_text("2.6.16 cells: BLOCKED\n2.6.16 cells: CLEARED\n")
    assert "attribution" not in _record("kg2616-64-gcc")

    note.unlink()
    assert "attribution" not in _record("kg2616-64-gcc")
    assert "attribution" not in _record("kg2625-64-gcc")


def test_clearance_is_keyed_by_the_exact_2616_columns():
    assert dict.fromkeys(TWO_SIX_SIXTEEN, "FINDINGS-5") == CLEARANCE


def test_the_committed_note_clears_the_2616_cells():
    # The guest cells of 2.6.16 run only while the note's first line clears them;
    # a rewording that drops the cleared words switches every one of them off.
    first = NOTES["FINDINGS-5"].read_text(encoding="utf-8").splitlines()[0]
    assert all(cleared(p) for p in TWO_SIX_SIXTEEN), first


def test_a_column_with_no_note_is_not_cleared():
    assert not cleared("kg2625-64-gcc")
    assert not cleared("kg54-64-gcov")


def test_a_missing_note_clears_nothing(note):
    assert not note.exists()
    assert not cleared("kg2616-64-gcc")


def test_a_note_not_on_file_clears_nothing(monkeypatch):
    monkeypatch.setitem(CLEARANCE, "kg2616-64-gcc", "FINDINGS-77")
    assert not cleared("kg2616-64-gcc")


def test_the_wrong_note_clears_nothing(tmp_path, monkeypatch):
    other = tmp_path / "FINDINGS-6-telnet.md"
    other.write_text("2.6.25 cells: CLEARED\n")
    monkeypatch.setitem(NOTES, "FINDINGS-6", other)
    monkeypatch.setitem(CLEARANCE, "kg2616-64-gcc", "FINDINGS-6")
    assert not cleared("kg2616-64-gcc")


@pytest.mark.usefixtures("published_all")
def test_the_2616_note_clears_no_other_column(monkeypatch):
    assert "kg313-64-gcc" not in CLEARANCE
    assert not cleared("kg313-64-gcc")
    # Even pointed at it by hand, the note's verdict line names 2.6.16 only.
    monkeypatch.setitem(CLEARANCE, "kg313-64-gcc", "FINDINGS-5")
    monkeypatch.setitem(CLEARANCE, "kg2625-64-gcc", "FINDINGS-5")
    monkeypatch.setitem(CLEARANCE, "kg313-64-gcov", "FINDINGS-5")
    assert not cleared("kg313-64-gcc")
    assert not cleared("kg2625-64-gcc")
    assert not cleared("kg313-64-gcov")


@pytest.mark.usefixtures("published_all")
def test_a_twin_is_cleared_by_its_own_note_only(tmp_path, monkeypatch):
    path = tmp_path / "FINDINGS-9-kg54-64-gcov.md"
    monkeypatch.setitem(NOTES, "FINDINGS-9-kg54-64-gcov", path)
    monkeypatch.setitem(CLEARANCE, "kg54-64-gcov", "FINDINGS-9-kg54-64-gcov")
    monkeypatch.setitem(CLEARANCE, "kg54-64-gcc", "FINDINGS-9-kg54-64-gcov")
    path.write_text("kg54-64-gcov cells: CLEARED\n")
    assert cleared("kg54-64-gcov")
    assert not cleared("kg54-64-gcc")
    # A note for the base's kernel series clears the base's columns, not its twin.
    path.write_text("5.4 cells: CLEARED\n")
    assert not cleared("kg54-64-gcov")
    assert cleared("kg54-64-gcc")


def test_a_methods_param_under_a_guest_surface_raises():
    guest_surface = next(s for s in SURFACES if s.venue == "guest")
    item = SimpleNamespace(
        nodeid=f"{guest_surface.contract}[kg54-64-gcov]",
        config=SimpleNamespace(stash={}),
        stash={},
        callspec=SimpleNamespace(params={"kmodcov_methods_guest": "kg54-64-gcov"}),
    )
    with pytest.raises(RuntimeError, match=guest_surface.contract):
        profile_of_item(item)


_PROBE = """\
import pytest


@pytest.fixture(params=["kg54-64-gcov"])
def kmodcov_methods_guest(request):
    return request.param


def test_both_methods_agree(kmodcov_methods_guest):
    assert kmodcov_methods_guest == "kg54-64-gcov"
"""


class _RecordingPlugin:
    """The observation hook of the coverage e2e tree, writing to *directory*."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def pytest_configure(self, config) -> None:
        config.stash[TOOLCHAINS_KEY] = {
            "kg54-64-gcov": Toolchain(
                "kg54-64-gcov", {}, compiler_version="9.4.0", kernel_release="5.4.302"
            ),
            # Distinct from the twin's, so the record cannot have read one guest twice.
            "kg54-64": Toolchain(
                "kg54-64", {}, compiler_version="9.4.0-base", kernel_release="5.4.302-base"
            ),
        }

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(self, item, call):
        report = yield
        record_phase(item, report, self.directory)
        return report


@pytest.mark.usefixtures("published_all")
def test_a_methods_item_writes_one_methods_record_with_both_guests(pytester, monkeypatch, tmp_path):
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    contract = "test_methods_probe.py::test_both_methods_agree"
    row = Surface("methods-agree", "methods: both methods agree", METHODS, contract)
    monkeypatch.setattr(kmodcov_matrix, "SURFACES", (*SURFACES, row))
    pytester.makepyfile(test_methods_probe=_PROBE)
    records = tmp_path / "records"
    # In process, so the surface table patched above holds in the inner session.
    # Playwright's soft-assertion wrapper would nest inside the outer test's own.
    result = pytester.inline_run(
        *("-p", "no:randomly", "-p", "no:asyncio", "-p", "no:playwright"),
        *("-p", "no:cacheprovider"),
        plugins=[_RecordingPlugin(records)],
    )
    result.assertoutcome(passed=1)
    (record,) = read_records(records)
    assert (record["venue"], record["profile"], record["nodeid"]) == (
        METHODS,
        "kg54-64-gcov",
        contract,
    )
    assert record["outcome"] == "passed"
    assert (record["kernel_release"], record["compiler_version"]) == ("5.4.302", "9.4.0")
    assert (record["base_release"], record["base_compiler_version"]) == (
        "5.4.302-base",
        "9.4.0-base",
    )
    assert json.loads(json.dumps(record)) == record
