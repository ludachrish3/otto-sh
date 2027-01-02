"""One JSON record per test of the otto_kmodcov stability and chaos lanes.

The records say what ran, on which image, and how it ended. They are the lanes' own: they
go to :func:`records_dir` under ``reports/kmodcov-nightly/`` and the compatibility matrix
never reads them. A record's file name holds the lane, the test, the guest, the compiler asked
for, the scenario or the boot's workload, and the boot, so two boots of one guest keep two
records, and writing one never removes another's.

A lane test tells what it learns through :func:`note`; the report hook in this directory's
``conftest.py`` writes the record after the teardown, whatever the outcome.
"""

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

import pytest
from _pytest.compat import NOTSET

from tests._fixtures.paths import CHECKOUT_ROOT
from tests.conformance._observation import today

NIGHTLY_DIR = CHECKOUT_ROOT / "reports" / "kmodcov-nightly"
"""Everything one run of the two lanes leaves: the records, and each test's evidence."""

LANE_MARKERS = {"kmodcov_stability": "stability", "kmodcov_chaos": "chaos"}

KIND = "kmodcov-lane"
"""Not the matrix's record kind, so its collator refuses a record that strays there."""

_REPORTS = pytest.StashKey["dict[str, pytest.TestReport]"]()
_FACTS = pytest.StashKey["dict[str, object]"]()

LEARNED = (
    "rounds_asked",
    "rounds_run",
    "compiler",
    "route",
    "accelerator",
    "host_arch",
    "processor",
    "image_sha256",
    "kernel_release",
    "slowest_round_s",
    "memory_growth_kb",
    "memory_control_kb",
    "memory_judged",
    "files_lost",
    "dumps_enoent",
)
"""The fields a test fills in while it runs; one it never reached stays null."""


@dataclass(frozen=True)
class LaneRecord:
    """What one lane test ran and how it ended."""

    lane: str
    nodeid: str
    guest: str
    scenario: "str | None"
    """The chaos scenario; None in the stability lane."""
    workload: "str | None"
    """What the stability lane's boot was for (``Workload`` in ``_kmodcov_lanes.py``); None in the
    chaos lane."""
    boot: int
    compiler_asked: str
    """The compiler the run chose, by its name in ``ROUTES``."""
    outcome: str
    """``passed``, ``failed`` or ``skipped``, over setup, call and teardown together."""
    rounds_asked: "int | None"
    rounds_run: "int | None"
    compiler: "str | None"
    """The compiler and version the built modules name themselves, as ``clang 21.1.8``."""
    route: "str | None"
    """How they were built: ``kbuild`` or ``nokbuild``."""
    accelerator: "str | None"
    """How QEMU ran the guest: ``kvm`` or ``tcg``."""
    host_arch: "str | None"
    """The architecture of the machine that ran QEMU, not of the one that ran the test."""
    processor: "str | None"
    """That machine's processor model: times from two models do not compare. None where the
    machine does not name it."""
    image_sha256: "str | None"
    kernel_release: "str | None"
    slowest_round_s: "float | None"
    memory_growth_kb: "int | None"
    """What the kernel lost between the two memory samples; None where the check did not run,
    as in a boot of fewer rounds than it needs."""
    memory_control_kb: "int | None"
    """The same in the control boot, whose modules have no coverage."""
    memory_judged: "bool | None"
    """Whether the difference was held against the guest's limit. False for a boot too short for
    that, or of a guest whose memory is judged in another boot; None in the chaos lane."""
    files_lost: "int | None"
    """How many valid counter files the full disk cost; None outside the ``full`` scenario, and
    where its run stopped before its end."""
    dumps_enoent: "int | None"
    """How many dumps failed because their directory was being removed; None outside the
    ``removed`` scenario, and where its run stopped before its end."""
    failure_summary: "str | None"


def records_dir() -> Path:
    """Where the lanes write their records."""
    return NIGHTLY_DIR / "records"


def _slug(*parts: object) -> str:
    return "--".join(re.sub(r"[^A-Za-z0-9._-]+", "-", str(p)) for p in parts)


def record_filename(record: LaneRecord) -> str:
    """Return the record's own file name, made of all that tells one test of a run from another."""
    test = record.nodeid.split("[", 1)[0].rsplit("::", 1)[-1]
    what = record.scenario or record.workload
    boot = f"boot-{record.boot}"
    return _slug(record.lane, test, record.guest, record.compiler_asked, what, boot) + ".json"


def write_lane_record(directory: Path, record: LaneRecord) -> Path:
    """Write *record* under *directory* and return its path; no other record is touched."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / record_filename(record)
    document = {"kind": KIND, "as_of": today(), **asdict(record)}
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    return path


def note(item: pytest.Item, **facts: object) -> None:
    """Add *facts* to *item*'s record; each is one of :data:`LEARNED`."""
    unknown = sorted(set(facts) - set(LEARNED))
    if unknown:
        raise ValueError(f"a lane record has no field {', '.join(unknown)}")
    item.stash.setdefault(_FACTS, {}).update(facts)


def lane_of(item: pytest.Item) -> "str | None":
    """Return the lane *item* belongs to; None for an item of neither."""
    return next((lane for m, lane in LANE_MARKERS.items() if item.get_closest_marker(m)), None)


def _outcome(reports: "dict[str, pytest.TestReport]") -> str:
    if any(r.failed for r in reports.values()):
        return "failed"
    return "skipped" if any(r.skipped for r in reports.values()) else "passed"


def _summary(reports: "dict[str, pytest.TestReport]") -> "str | None":
    """Return each failed phase with the first line of its error, which holds the test's message."""
    said = []
    for phase, report in reports.items():
        if not report.failed:
            continue
        lines = report.longreprtext.splitlines()
        first = next((x[1:].strip() for x in lines if x.startswith("E ")), None)
        said.append(f"{phase}: {first or (lines[-1].strip() if lines else 'no text')}")
    return "; ".join(said) or None


def record_lane_phase(
    item: pytest.Item, report: pytest.TestReport, directory: Path
) -> "Path | None":
    """Keep *report*; after the teardown of a lane's item, write its record.

    The item that pytest makes of an empty list of cases is for no guest, and gets none.
    """
    lane = lane_of(item)
    if lane is None:
        return None
    case = item.callspec.params["case"]  # type: ignore[attr-defined]
    if case is NOTSET:
        return None
    reports = item.stash.setdefault(_REPORTS, {})
    reports[report.when] = report
    if report.when != "teardown":
        return None
    learned: "dict[str, object]" = {
        **dict.fromkeys(LEARNED),
        **item.stash.get(_FACTS, {}),
    }
    return write_lane_record(
        directory,
        LaneRecord(
            lane=lane,
            nodeid=item.nodeid,
            guest=case.guest,
            scenario=getattr(case, "scenario", None),
            workload=getattr(case, "workload", None),
            boot=getattr(case, "boot", 1),
            compiler_asked=case.compiler,
            outcome=_outcome(reports),
            failure_summary=_summary(reports),
            **learned,  # type: ignore[arg-type]
        ),
    )
