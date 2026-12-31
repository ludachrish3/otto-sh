"""Render ``schemas/kmodcov_matrix.json`` into ``docs/cli/cov/instrumenting/kmodcov-matrix.md``.

Run from the repo root::

    uv run python -m scripts.render_kmodcov_matrix           # write the page
    uv run python -m scripts.render_kmodcov_matrix --check   # render, check the axes, write nothing

The page states what the last measured ``make kmodcov`` observed, cell by
cell, with provenance per column; the phrasing of each state lives here and
never in the artifact (a hand-written sentence beside a machine-written
verdict is the fabrication path the guards close). ``docs/conf.py`` runs
this at ``builder-inited`` for every builder; the page is git-ignored.
"""

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

from tests._fixtures.kmodcov_matrix import (
    ATTRIBUTION,
    BED,
    BUILD,
    CLEARANCE,
    CONTROL_SURFACE,
    GUEST,
    MATRIX_PATH,
    MEASURED_BROKEN,
    MEASURED_OK,
    METHODS,
    PAGE_PATH,
    RETIRED,
    ROUNDTRIP,
    SURFACES,
    UNTESTED,
    UNTESTED_STATUS,
    axes_mismatch,
    cleared,
    validation_errors,
)

# ○ for untested rather than an em dash: the em dash is this page's own
# separator, in the legend and in a provenance row nothing was measured for.
SYMBOL = {MEASURED_OK: "✅", MEASURED_BROKEN: "❌", UNTESTED_STATUS: "○"}
STATE_MEANING = {
    MEASURED_OK: (
        "the contract passed on this compiler in the last measured run, and (bed columns) "
        "the column's control passed in the same run"
    ),
    MEASURED_BROKEN: (
        "the contract failed or errored, or it passed under a control that did not — the "
        "failure summary says which"
    ),
    UNTESTED_STATUS: "no run has drawn this cell; not a claim either way",
}

LIVE_ONLY = frozenset(s.id for s in SURFACES if s.live_only)
"""The rows the retired columns never ran: :data:`NOT_RUN_HERE` there."""
NOT_RUN_HERE = "n/a"
"""A grid cell the artifact does not hold: a row its column never ran (a retired column)."""
NOT_RUN_HERE_MEANING = (
    "the contract is not run on this column: a retired column stopped before the contract was added"
)

#: How much of a failure summary a table cell can hold before it crowds the grid out.
SUMMARY_LIMIT = 160


def _esc(text: str) -> str:
    """Escape what a Markdown table row cannot hold literally."""
    return text.replace("|", "\\|").replace("\n", " ")


def _claimed(profile: dict) -> bool:
    """Whether *profile*'s measured-ok cells may show as ✅: no note needed, or its note clears.

    A column whose clearance note is missing or no longer clears it keeps its cells in
    the artifact (a retired column could never earn them again), and shows them ○.
    """
    note = CLEARANCE.get(profile["id"])
    return note is None or (profile.get("attribution") == note and cleared(profile["id"]))


def _cell_or_none(matrix: dict, surface: dict, profile: dict) -> "dict | None":
    """Return the cell of *surface* and *profile*; None only where the row never runs there.

    That is a ``live_only`` row (the surface table says which) on a retired column.
    Any other missing cell is a fault of the artifact, and raises the KeyError.
    """
    if profile.get("lane") == RETIRED and surface["id"] in LIVE_ONLY:
        return None
    return matrix["cells"][surface["id"]][profile["id"]]


def _grid(matrix: dict, venue: str) -> "list[str]":
    """One venue's grid: its contracts down the side, its compilers across the top."""
    rows = [s for s in matrix["surfaces"] if s["venue"] == venue]
    cols = [p for p in matrix["profiles"] if p["venue"] == venue]
    if not rows:
        return [
            "No contract measures in this venue yet, so its columns hold no cells: "
            + ", ".join(f"`{p['id']}`" for p in cols)
            + "."
        ]
    out = [
        "| contract | " + " | ".join(f"`{p['id']}`" for p in cols) + " |",
        "|---|" + "---|" * len(cols),
    ]
    for s in rows:
        cells = []
        for p in cols:
            cell = _cell_or_none(matrix, s, p)
            if cell is None:
                cells.append(NOT_RUN_HERE)
                continue
            status = cell["status"]
            if status == MEASURED_OK and not _claimed(p):
                status = UNTESTED_STATUS
            token = SYMBOL[status]
            if cell["status"] == MEASURED_BROKEN:
                token += f" {_esc(cell['failure_summary'][:SUMMARY_LIMIT])}"
            cells.append(token)
        label = f"{_esc(s['title'])}" + (" *(control)*" if s["control"] else "")
        out.append(f"| {label} | " + " | ".join(cells) + " |")
    return out


def _control_caveats(matrix: dict) -> "list[str]":
    """Name every bed column holding ✅ cells above a control that is not ✅ itself.

    A run's verdicts bind only the cells that run drew; every other cell is
    copied forward from the previous artifact. So a partial hand run can write
    this column's control ❌ and leave its other cells ✅ from an older run.
    The provenance table shows the mismatch; this says what it means.
    """
    out = []
    for p in matrix["profiles"]:
        if p["venue"] != BED:
            continue
        cells = {
            s["id"]: matrix["cells"][s["id"]][p["id"]]
            for s in matrix["surfaces"]
            if s["venue"] == BED
        }
        control = cells[CONTROL_SURFACE.id]
        if control["status"] == MEASURED_OK:
            continue
        if not any(c["status"] == MEASURED_OK for s, c in cells.items() if s != CONTROL_SURFACE.id):
            continue
        out.append(
            f"- `{p['id']}`: this column's {SYMBOL[MEASURED_OK]} cells stand on a control that "
            f"did not pass in the run that last drew them — they were measured earlier and "
            f"copied forward. A full `make kmodcov` re-measures them."
        )
    return ["", *out] if out else []


def _measured(matrix: dict, profile: dict) -> "list[dict]":
    """Every cell of *profile*'s column a run has drawn."""
    return [
        c
        for s in matrix["surfaces"]
        if s["venue"] == profile["venue"]
        for c in [_cell_or_none(matrix, s, profile) or UNTESTED]
        if c["status"] != UNTESTED_STATUS
    ]


NOT_MEASURED = "not measured yet"


def _attribution(profile: dict) -> str:
    """Say whether the column's attribution note is there, not run, or judged not needed."""
    note = CLEARANCE.get(profile["id"])
    if note is None:
        return "not needed" if ATTRIBUTION.get(profile["id"]) == "not needed" else "not run"
    if profile.get("attribution") == note:
        if not cleared(profile["id"]):
            return f"{note} no longer clears this column — no cell of it is claimed"
        return f"{note} present"
    return f"{note} missing — no cell of this column is claimed"


def _state(matrix: dict, profile: dict) -> str:
    """Say whether *profile*'s column was measured and when.

    A retired column says the date its cells were last measured and that the
    lane no longer runs it: that date is history, not the column's latest run.
    """
    measured = _measured(matrix, profile)
    if not measured:
        return NOT_MEASURED
    date = max(c["as_of"] for c in measured)
    if profile.get("lane") == RETIRED:
        return f"measured {date}, no longer run"
    return f"measured, as of {date}"


def _guests(matrix: dict, venue: str = GUEST) -> "list[str]":
    """Say what each of *venue*'s guest columns is, whether it was measured, and its note."""
    out = [
        (
            "| column | guest | word | compiler | build route | measured | attribution note | "
            "kernel checks | access |"
        ),
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for p in matrix["profiles"]:
        if p["venue"] != venue:
            continue
        out.append(
            f"| `{p['id']}` | {p['guest']} | {p['word']}-bit | {p['compiler']} | {p['route']} | "
            f"{_state(matrix, p)} | {_attribution(p)} | {', '.join(p['checks']) or '—'} | "
            f"{', '.join(p['access'])} |"
        )
    return out


def _guest_intro(matrix: dict) -> "list[str]":
    """Name the kbuild compilers the guest columns use, from their profiles."""
    gccs = sorted(
        {
            p["compiler"].removeprefix("gcc ")
            for p in matrix["profiles"]
            if p["venue"] == GUEST and p["route"] == "kbuild" and p.get("lane") != RETIRED
        },
        key=lambda v: tuple(int(x) for x in v.split(".") if x.isdigit()),
    )
    named = ", ".join(gccs[:-1]) + f" or {gccs[-1]}" if len(gccs) > 1 else "".join(gccs)
    return [
        "One column per guest kernel and build route: the gcc of the guest's era through",
        f"kbuild (gcc {named}; the compiler column below names each), clang 21",
    ]


def _unsupported(matrix: dict, venue: str) -> "list[str]":
    """Name each of *venue*'s columns that cannot be measured, with its reason and evidence."""
    out = [
        f"- `{p['id']}`: unsupported — {_esc(p['unsupported']['reason'])} "
        f"(evidence: {_esc(p['unsupported']['evidence'])})"
        for p in matrix["profiles"]
        if p["venue"] == venue and "unsupported" in p
    ]
    return ["", *out] if out else []


def _versions(cells: "list[dict]", key: str) -> str:
    return ", ".join(sorted({c[key] for c in cells})) or "—"


def _methods(matrix: dict) -> "list[str]":
    """Say what each methods column compares, on which two guests, measured with what."""
    out = [
        (
            "| column | twin | base guest | word | compiler | measured | twin kernel | "
            "twin compiler | base kernel | base compiler | attribution note | access |"
        ),
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for p in matrix["profiles"]:
        if p["venue"] != METHODS:
            continue
        measured = _measured(matrix, p)
        state = _state(matrix, p)
        out.append(
            f"| `{p['id']}` | {p['guest']} | {p['base']} | {p['word']}-bit | {p['compiler']} | "
            f"{state} | {_versions(measured, 'kernel_release')} | "
            f"{_versions(measured, 'compiler_version')} | {_versions(measured, 'base_release')} | "
            f"{_versions(measured, 'base_compiler_version')} | {_attribution(p)} | "
            f"{', '.join(p['access'])} |"
        )
    return out


def _round_trip_section(matrix: dict) -> "list[str]":
    """Render the debug round-trip columns' grid and table; nothing when there are none."""
    if not any(p["venue"] == ROUNDTRIP for p in matrix["profiles"]):
        return []
    return [
        "### Debug round-trip columns",
        "",
        "One column per debug guest kernel, the one built with the kernel's lock prover,",
        "address checker and leak detector where its era has them: the library and the demo",
        "built with the era gcc through kbuild, loaded, exercised, dumped with exact counts and",
        "unloaded, and the kernel log clean of the checks' reports.",
        "",
        *_grid(matrix, ROUNDTRIP),
        "",
        *_guests(matrix, ROUNDTRIP),
        *_unsupported(matrix, ROUNDTRIP),
        "",
    ]


def _methods_section(matrix: dict) -> "list[str]":
    """Render the coverage-method columns' grid and provenance; nothing when there are none."""
    if not any(p["venue"] == METHODS for p in matrix["profiles"]):
        return []
    return [
        "### Coverage-method columns",
        "",
        "One column per kernel-gcov twin: the same kernel as its base guest, built with the",
        "kernel's own gcov. A measured cell compared the module method on the base guest with",
        "the kernel method on the twin, so it names both guests' kernel and compiler.",
        "",
        *_grid(matrix, METHODS),
        "",
        *_methods(matrix),
        *_unsupported(matrix, METHODS),
        "",
    ]


def _provenance(matrix: dict) -> "list[str]":
    """Say what each column's verdicts were measured with, read off the cells themselves."""
    out = [
        "| column | venue | proof | compiler version | kernel release | as of | control |",
        "|---|---|---|---|---|---|---|",
    ]
    for p in matrix["profiles"]:
        measured = _measured(matrix, p)
        if not measured:
            out.append(f"| `{p['id']}` | {p['venue']} | {NOT_MEASURED} | — | — | — | — |")
            continue
        versions = sorted({c["compiler_version"] for c in measured})
        releases = sorted({c["kernel_release"] for c in measured})
        as_of = max(c["as_of"] for c in measured)
        if p["venue"] == BED:
            control = matrix["cells"][CONTROL_SURFACE.id][p["id"]]
            control_text = f"{SYMBOL[control['status']]} {control['status']}"
        elif p["venue"] in (GUEST, ROUNDTRIP):
            control_text = "none — the module was loaded on the guest's booted kernel"
        elif p["venue"] == METHODS:
            control_text = (
                "none — both methods ran on booted kernels; "
                "the methods table names the base guest's"
            )
        else:
            control_text = "none — a build-only column proves what a build can prove"
        out.append(
            f"| `{p['id']}` | {p['venue']} | {p['proof']} | {', '.join(versions)} | "
            f"{', '.join(releases)} | {as_of} | {control_text} |"
        )
    return out


def render(matrix: dict, *, rendered_on: "dt.date | None" = None) -> str:
    """Compose the whole page, as Markdown."""
    rendered_on = rendered_on or dt.datetime.now(tz=dt.timezone.utc).date()
    lines = [
        "(kmodcov-matrix)=",
        "# otto_kmodcov compatibility matrix",
        "",
        "*Reference.*",
        "",
        (
            "<!-- GENERATED by scripts/render_kmodcov_matrix.py from"
            " schemas/kmodcov_matrix.json; do not edit -->"
        ),
        "",
        "Which compilers and kernels `otto_kmodcov` was measured working with. To build",
        "it for a kernel of your own, see the",
        "[kmodcov reference](kmodcov-reference.md#another-kernel-isa-or-compiler).",
        "",
        "What the last measured `make kmodcov` run observed, per compiler and per contract, on",
        "this project's dev VM: the Ubuntu hosts of its bed for the bed columns, and for the",
        "build columns its provisioned kernel set (scripts/provision_kmodcov_kernels.sh), each",
        "kernel built in a container image of its own Ubuntu release with that release's gcc, the",
        "x86_64 cross build on the host. A cell",
        "is written only by a run (`scripts/collate_kmodcov_matrix.py`), carries the compiler",
        "version, kernel release and date it was measured with, and a lost verdict stops",
        "`make release`. GCC and clang parity is read off identical rows: the `clang` column",
        "against each `gcc-N` column.",
        "",
        "What it does not claim: the compiler range the",
        "[kmodcov reference](kmodcov-reference.md#another-kernel-isa-or-compiler) states is the",
        "vendored table's own claim, and compilers this VM cannot run are not measured here",
        "and have no column. Nor does it hold what the library's stability and chaos lanes found:",
        "`make kmodcov-nightly` keeps",
        (
            "[their records](../../../developing/kmodcov-provisioning.md"
            "#what-make-kmodcov-nightly-proves)"
        ),
        "under `reports/kmodcov-nightly/`.",
        "",
        "## Loaded on a booted kernel",
        "",
        "Every cell in this section gave the module to a running kernel's loader: the bed's",
        "6.8 kernel, or an old-kernel QEMU guest. Given a version control's damaged module,",
        "the kernel must do what its loader contract says: refuse it, load it with a warning,",
        "or load it and force-taint the kernel.",
        "",
        "### Bed columns",
        "",
        "Each column's library and demo were built with that compiler for the kernel of the bed's",
        "Ubuntu hosts, loaded on them, and driven through `otto test --cov`. The *control* row is",
        "the column's positive control: the library refusing a demo from another compiler.",
        "A bed cell is ✅ only when that control passed in the same run.",
        "",
        *_grid(matrix, BED),
        *_control_caveats(matrix),
        "",
        "### Guest columns",
        "",
        *_guest_intro(matrix),
        "without it. In a measured cell otto drove the guest's booted kernel. A measured",
        "version-control cell proves the kernel did with a damaged module what its loader",
        "contract says: refuse it, load it with a warning, or load it and force-taint the",
        "kernel. A column marked *not measured yet* below proves nothing so far. The live",
        "columns are the plain guest kernels (`-plain`), built without the kernel's debug",
        "options. The debug guest kernels' columns follow them: the lane no longer runs them,",
        "and their cells are what was measured on the date each says. A debug 2.6.16 cell is",
        "✅ only when its attribution note backs it; a pass without the note stays ○.",
        "",
        *_grid(matrix, GUEST),
        "",
        *_guests(matrix),
        *_unsupported(matrix, GUEST),
        "",
        *_round_trip_section(matrix),
        *_methods_section(matrix),
        "## Compiled only",
        "",
        "These cells only compiled the module; none of them loaded it. One column per kernel",
        "of the set: the library and the demo built against that kernel's tree with its era's",
        "compiler. The arm64 columns (3.13 to 6.17) are among them. A build column has no",
        "control, and its cells prove what a build can prove.",
        "",
        *_grid(matrix, BUILD),
        "",
        "## Provenance",
        "",
        *_provenance(matrix),
        "",
        "## Legend",
        "",
        *(f"- {SYMBOL[state]} `{state}` — {meaning}" for state, meaning in STATE_MEANING.items()),
        f"- {NOT_RUN_HERE} — {NOT_RUN_HERE_MEANING}",
        "",
        (
            f"Rendered {rendered_on.isoformat()} from `schemas/kmodcov_matrix.json` "
            f"(format {matrix['format']})."
        ),
        "",
    ]
    return "\n".join(lines)


def main(argv: "list[str]") -> int:
    """Render the page, or check the artifact and write nothing."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--matrix", type=Path, default=MATRIX_PATH)
    parser.add_argument("--output", type=Path, default=PAGE_PATH)
    parser.add_argument(
        "--check", action="store_true", help="render and check the axes; write nothing"
    )
    args = parser.parse_args(argv)
    matrix = json.loads(args.matrix.read_text(encoding="utf-8"))
    problems = validation_errors(matrix) + axes_mismatch(matrix)
    if problems:
        print(
            "\n".join(
                [
                    "kmodcov matrix: the artifact disagrees with its schema or the tree's axes:",
                    *problems,
                ]
            ),
            file=sys.stderr,
        )
        return 1
    page = render(matrix)
    if args.check:
        print(f"kmodcov matrix: {args.matrix} renders ({len(page.splitlines())} lines); axes agree")
        return 0
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(page, encoding="utf-8")
    print(f"kmodcov matrix: wrote {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
