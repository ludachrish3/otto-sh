"""One project whose report exercises every input the breakdown switches could disturb.

``[coverage.report] contexts`` and ``products`` choose which per-run and
per-product breakdowns a report records; neither may move a total, a tier
count, a flag or a revoked run. :func:`build_project` lays out a project whose
one source file, ``a.c``, is touched by:

- a fresh e2e run (``r1/fw``), with non-zero branches (line 2) and a zero-count
  line (8) whose one branch was reached and never taken;
- a second product's e2e run on the same host (``r1/bl``), overlapping ``r1/fw``
  and a manual capture on line 1;
- a manual capture (``bench-1/fw``) revoked on line 3, which was edited after
  its ``base_commit``: no credit, a ``stale_run``, and its branch there is dropped;
- the older capture of that same context, superseded: it registers no run and
  its line 4 count and branch never land;
- an aging manual capture (``bench-9/bl``, tier ``field``): it keeps its credit;
- a productless ``--tier`` tracefile (``trace``) on line 7;
- an override asserting tier ``bench`` on every line ticket ``#1`` owns, which
  moves aggregate hits only;
- two exclusion rules: line 5 removed, line 6's branches removed.

:func:`report` builds the report through :class:`~otto.coverage.reporter.CoverageReporter`,
the one pipeline that takes run directories and a tracefile together, under one
:class:`~otto.coverage.store.model.Breakdown`.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from otto.coverage.capture.gitio import blob_sha, head_commit
from otto.coverage.capture.model import Capture, CaptureFileCov
from otto.coverage.capture.store_dir import write_manual_capture
from otto.coverage.exclusions.rules import load_exclusion_rules
from otto.coverage.overrides import DEFAULT_OVERRIDES_RELPATH, load_override_config
from otto.coverage.reporter import CaptureInput, CollectionInputs, CoverageReporter
from otto.coverage.store.model import Breakdown, CoverageStore
from otto.coverage.tickets import build_ticket_spec
from otto.coverage.tiers import load_tiers
from tests._fixtures.gitrepo import TmpGitRepo

COV = {
    "tiers": {
        "system": {"kind": "e2e", "precedence": 1},
        "manual": {"kind": "manual", "precedence": 2},
        "field": {"kind": "manual", "precedence": 3, "max_age": "30d"},
        "bench": {"kind": "manual", "precedence": 4},
    },
    "tickets": {"pattern": "#(?P<n>[0-9]+)"},
    "exclusions": {
        "rules": [
            {"kind": "regex", "pattern": "EXCLUDE_ME"},
            {"kind": "regex", "pattern": "BRANCHES_OFF", "stat": "branch"},
        ]
    },
}

SOURCE_AT_BASE = (
    "int a;\nif (x) y();\nint c;\nint d;\nint e; // EXCLUDE_ME\n"
    "if (z) w(); // BRANCHES_OFF\nint g;\nint h;\n"
)
SOURCE_AT_HEAD = SOURCE_AT_BASE.replace("int c;", "int CHANGED;")
"""Line 3 is edited after the manual captures' ``base_commit``, revoking it."""

ALL_BREAKDOWNS = [Breakdown(c, p) for c in (True, False) for p in (True, False)]
"""The four switch combinations, both on first."""


def breakdown_id(b: Breakdown) -> str:
    """A readable pytest id for one combination."""
    return f"contexts={'on' if b.contexts else 'off'}-products={'on' if b.products else 'off'}"


def line_without_breakdowns(line: dict[str, Any]) -> dict[str, Any]:
    """Return a line's ``to_dict`` shape without its ``run``/``product`` maps or its branches'.

    What the breakdown switches may drop is exactly these two keys, on a line
    and on each of its branches; everything else must match across them.
    """
    credit = ("run", "product")
    d = {k: v for k, v in line.items() if k not in credit}
    d["branches"] = [{k: v for k, v in b.items() if k not in credit} for b in line["branches"]]
    return d


STALE_LINE = 3
OVERLAP_LINE = 1
BRANCH_LINE = 2
SUPERSEDED_LINE = 4
EXCLUDED_LINE = 5
BRANCH_EXCLUDED_LINE = 6
TRACEFILE_LINE = 7
ZERO_LINE = 8


@dataclass(frozen=True)
class DifferentialProject:
    """The laid-out project and the report inputs every breakdown shares."""

    root: Path
    captures: list[CaptureInput]
    tracefile: Path


def _manual(base: str, blob: str | None, *, tier: str, board: str, product: str, **more) -> Capture:
    lines = more.pop("lines")
    branches = more.pop("branches", {})
    return Capture(
        tier=tier,
        product=product,
        base_commit=base,
        board=board,
        ticket="#1",
        files={"a.c": CaptureFileCov(blob=blob, lines=lines, branches=branches)},
        **more,
    )


def build_project(tmp_path: Path) -> DifferentialProject:
    """Lay out the project, its committed manual store and override file, run dirs and tracefile."""
    sut = TmpGitRepo(tmp_path / "sut")
    sut.write("a.c", SOURCE_AT_BASE)
    base = sut.commit("work #1")
    blob = blob_sha(sut.root, Path("a.c"))
    sut.write("a.c", SOURCE_AT_HEAD)
    sut.commit("edit #1")

    for cap in (
        _manual(
            base,
            blob,
            tier="manual",
            board="bench-1",
            product="fw",
            captured_at="2026-01-01T00:00:00Z",
            lines={SUPERSEDED_LINE: 9},
            branches={SUPERSEDED_LINE: [(0, 0, 9)]},
        ),
        _manual(
            base,
            blob,
            tier="manual",
            board="bench-1",
            product="fw",
            captured_at="2026-06-01T00:00:00Z",
            lines={OVERLAP_LINE: 2, STALE_LINE: 1},
            branches={OVERLAP_LINE: [(0, 0, 2)], STALE_LINE: [(0, 0, 1)]},
        ),
        _manual(
            base,
            blob,
            tier="field",
            board="bench-9",
            product="bl",
            captured_at="2020-01-01T00:00:00Z",
            lines={SUPERSEDED_LINE: 1},
            branches={SUPERSEDED_LINE: [(0, 0, 1)]},
        ),
    ):
        write_manual_capture(cap, sut.root)
    as_of = head_commit(sut.root)
    sut.write(
        str(DEFAULT_OVERRIDES_RELPATH),
        f'[[bench]]\nticket = "#1"\nas_of = "{as_of}"\nreason = "bench pass"\n',
    )
    head = sut.commit("coverage store")

    run_dir = tmp_path / "runs" / "r1"
    captures = []
    for product, lines, branches in (
        (
            "fw",
            {
                OVERLAP_LINE: 3,
                BRANCH_LINE: 4,
                EXCLUDED_LINE: 1,
                BRANCH_EXCLUDED_LINE: 2,
                ZERO_LINE: 0,
            },
            {
                BRANCH_LINE: [(0, 0, 4), (0, 1, 0), (0, 2, None)],
                BRANCH_EXCLUDED_LINE: [(0, 0, 2), (0, 1, 0)],
                ZERO_LINE: [(0, 0, 0)],
            },
        ),
        ("bl", {OVERLAP_LINE: 2}, {}),
    ):
        path = run_dir / "cov" / "r1" / product / "capture.json"
        Capture(
            tier="system",
            product=product,
            base_commit=head,
            board="r1",
            files={"a.c": CaptureFileCov(lines=lines, branches=branches)},
        ).save(path)
        captures.append(CaptureInput(path=path, run_dir=run_dir))

    tracefile = tmp_path / "trace.info"
    tracefile.write_text(
        f"SF:{sut.root / 'a.c'}\nDA:{TRACEFILE_LINE},6\n"
        f"BRDA:{TRACEFILE_LINE},0,0,6\nend_of_record\n"
    )
    return DifferentialProject(root=sut.root, captures=captures, tracefile=tracefile)


async def report(
    project: DifferentialProject, output_dir: Path, breakdown: Breakdown
) -> CoverageStore:
    """Build *project*'s report into *output_dir* under *breakdown*; return its store."""
    tier_configs = load_tiers(COV, root=project.root)
    reporter = CoverageReporter(
        source_root=project.root,
        output_dir=output_dir,
        tiers=[("trace", project.tracefile)],
        collection=CollectionInputs(
            project_root=project.root,
            tier_configs=tier_configs,
            captures=project.captures,
            exclusion_rules=load_exclusion_rules(COV),
        ),
        ticket_spec=build_ticket_spec(COV["tickets"]["pattern"], None),
        overrides=load_override_config(COV, project.root, tier_configs),
        breakdown=breakdown,
    )
    return await reporter.run()
