"""What a `make kmodcov` run LEAVES BEHIND: one JSON record per (test, compiler).

The kmodcov compatibility matrix (``schemas/kmodcov_matrix.json``) may gain a
``measured-*`` verdict only from these records, so this module's whole job
is to be un-fabricatable, for the reasons ``tests/conformance/_observation.py``
gives at length and this module borrows rather than restates: the outcome
is read from pytest's phase reports at the TEARDOWN report, never from a
test body (a record written inside a test reports success for a test that
then fails); a skip is its own outcome, which no collation reads as
evidence; the record's provenance — compiler version and kernel release —
is taken from the :class:`~tests.e2e.cov._project5_build.Toolchain` the
fixture already measured, through ``config.stash``, never probed again.

The records go to :func:`observations_dir`, ``reports/kmodcov-observations/``
under ``CHECKOUT_ROOT`` (git-ignored; ``make clean`` removes ``reports/``).
The first write of a session clears the directory, so a fold is never
contaminated by an earlier run's leftovers; records of one session share a
``run_id``, which is how the collate step requires a column's control and
its contracts to come from the same run. BOTH of those are properties of
ONE PROCESS: a ``-n`` run hands each xdist worker its own copy of this
module, so an N-worker run would clear the others' records out from under
them and mint N different run_ids for what is supposed to be one session.
The hook refuses to write under a worker rather than publish a record that
looks like it came from a run that never happened; ``make kmodcov`` runs
``-n0`` for exactly this reason.
"""

import hashlib
import json
import uuid
from pathlib import Path

import pytest
from _pytest.compat import NOTSET

from tests._fixtures.kmodcov_guests import pinned_sha256
from tests._fixtures.kmodcov_matrix import (
    CLEARANCE,
    GUEST,
    METHODS,
    PARAM_VENUES,
    ROUNDTRIP,
    base_guest,
    cleared,
    profiles,
    surface_for,
)
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.conformance._observation import FAILED, PASSED, SKIPPED, XPASSED, today
from tests.e2e.cov._project5_build import TOOLCHAINS_KEY

FORMAT = 2
OBSERVATION = "observation"
DEFAULT_OBSERVATIONS_DIR = CHECKOUT_ROOT / "reports" / "kmodcov-observations"

ERROR = "error"
XFAILED = "xfailed"
NEVER_RAN = "not-run"

RECORD_SUMMARY_LIMIT = 18400
"""Cap on one failure summary, for a pathological line."""


def decided(reports: "dict[str, pytest.TestReport]") -> "tuple[str, str | None]":
    """What happened to an item, and the phase that decided it, from its per-phase reports.

    The phase is None where no phase decided (a pass, an item never run). A failure in setup or
    teardown is :data:`ERROR`, not :data:`FAILED`: the test never got to speak. A skip is never a
    pass, whatever phase raised it, and a strict xfail that fired is :data:`XFAILED`.
    """
    for phase in ("setup", "call", "teardown"):
        report = reports.get(phase)
        if report is not None and report.failed:
            if phase == "call" and hasattr(report, "wasxfail"):
                return XPASSED, phase
            return (FAILED if phase == "call" else ERROR), phase
    setup = reports.get("setup")
    if setup is not None and setup.skipped:
        return SKIPPED, "setup"
    call = reports.get("call")
    if call is None:
        return NEVER_RAN, None
    if call.skipped:
        return (XFAILED if hasattr(call, "wasxfail") else SKIPPED), "call"
    return PASSED, None


def outcome_of(reports: "dict[str, pytest.TestReport]") -> str:
    """One word for what happened to an item: :func:`decided`'s outcome."""
    return decided(reports)[0]


def failure_summary(reports: "dict[str, pytest.TestReport]") -> "str | None":
    """One line saying how the deciding phase (:func:`decided`) failed, or None if none did.

    The declared reason of a strict xfail that fired, which has no failure text of its own; else
    the last ``E``-marked line of the report, which carries the message, else its last line.
    """
    outcome, phase = decided(reports)
    if phase is None or outcome in (SKIPPED, PASSED, NEVER_RAN):
        return None
    report = reports[phase]
    if outcome == XFAILED:
        return f"{phase}: expected failure -- {report.wasxfail}"[:RECORD_SUMMARY_LIMIT]  # type: ignore[attr-defined]
    lines = [line.strip() for line in report.longreprtext.splitlines() if line.strip()]
    if not lines:
        return f"{phase}: failed with no representation"
    marked = [line for line in lines if line.startswith("E ")]
    return f"{phase}: {(marked or lines)[-1]}"[:RECORD_SUMMARY_LIMIT]


_PHASE_REPORTS = pytest.StashKey["dict[str, object]"]()
_RUN = pytest.StashKey["dict[str, object]"]()


def observations_dir() -> Path:
    """Where this run writes its records: always the one committed default.

    No env override (unlike ``tests/conformance/_observation.py``'s): a
    kmodcov run has no xdir-shaped invocation to redirect from, and giving the
    collator a fixed path is what lets it be run with no arguments.
    """
    return DEFAULT_OBSERVATIONS_DIR


def contract_of(nodeid: str) -> str:
    """*nodeid* without its parametrization — the matrix row's own id."""
    return nodeid.split("[", 1)[0]


def _run(config) -> dict:
    """This session's mutable slot: a ``run_id`` minted once and which
    directories have already had their stale records cleared.

    Stashed on ``config`` rather than module state so that two ``_Config``
    instances in a test (or, in a real run, two processes each with their
    own ``pytest.Config``) never share a run identity by accident — the
    thing :func:`run_id` promises callers.
    """
    slot = config.stash.get(_RUN, None)
    if slot is None:
        slot = {"id": uuid.uuid4().hex, "cleared": set()}
        config.stash[_RUN] = slot
    return slot


def run_id(config) -> str:
    """One id per pytest session, minted on first use."""
    return _run(config)["id"]


def profile_of_item(item) -> "tuple[str, str] | None":
    """``(profile, venue)`` for *item*, or None when it measures no column.

    An item carries its column in its callspec, as the parameter of the first
    fixture of :data:`~tests._fixtures.kmodcov_matrix.PARAM_VENUES` it takes:
    a bed item the compiler NAME (``built_with``), a build item the kernel
    column id (``kernel_build``), a guest item its column id
    (``kmodcov_guest``), a methods item its twin's id
    (``kmodcov_methods_guest``). That map also names the venue.

    Placement by fixture/param alone is not the whole answer: a nodeid the
    surface table (:data:`~tests._fixtures.kmodcov_matrix.SURFACES`) does not
    name writes nothing here, silently -- that nodeid is not a matrix row,
    and ``tests/unit/test_kmodcov_matrix.py``'s axis guard is what reddens a
    contract the tree declares but the table forgets, loudly, at the point
    where a human edited the wrong file. But a nodeid the table DOES name,
    placed in a venue the table disagrees with, is not a missing row -- it
    is this function's own placement logic wrong, or a surface hand-edited
    out of step with its fixture, and that is raised rather than swallowed:
    a hook that silently mis-filed a record would let a bed result count
    toward a build column (or the reverse) with nothing in the artifact to
    say so. A placing parameter that is no column id at all is raised the
    same way.
    """
    callspec = getattr(item, "callspec", None)
    params = callspec.params if callspec is not None else {}
    placed = next(
        ((params[name], venue) for name, venue in PARAM_VENUES.items() if name in params),
        None,
    )
    # pytest's stand-in for an empty parameter set (a module with no cell to run)
    # is NOTSET: it measures nothing.
    if placed is None or placed[0] is NOTSET:
        return None
    surface = surface_for(contract_of(item.nodeid))
    if surface is None:
        return None
    if surface.venue != placed[1]:
        raise RuntimeError(
            f"{item.nodeid}: placed in venue {placed[1]!r} by its fixture/param, "
            f"but the surface table declares {surface.venue!r} for this contract"
        )
    if not isinstance(placed[0], str):
        raise RuntimeError(  # noqa: TRY004 -- a placement error, as the one above
            f"{item.nodeid}: placed by the fixture parameter {placed[0]!r}, a "
            f"{type(placed[0]).__name__}, not a column id: a placing fixture is "
            "parametrized with column ids alone"
        )
    return placed


def _image(guest: str, booted: str) -> "tuple[str, bool]":
    """The digest a record names for *guest*, and whether that image was seen to boot.

    Without a verified boot it is the pinned digest: the image the test would have
    run on, which says what a build failure or a refused image was about.
    """
    return (booted, True) if booted else (pinned_sha256(f"{guest}.bzImage"), False)


def _images(profile: str, venue: str, toolchains: dict) -> dict:
    """The image fields of a guest, roundtrip or methods record; none for another venue."""
    if venue not in (GUEST, ROUNDTRIP, METHODS):
        return {}

    def booted(name: str) -> str:
        tc = toolchains.get(name)
        return tc.image_sha256 if tc is not None else ""

    (column,) = [p for p in profiles() if p.id == profile]
    digest, verified = _image(column.guest, booted(profile))
    if venue != METHODS:
        return {"image_sha256": digest, "image_verified": verified}
    base = base_guest(profile)
    base_digest, base_verified = _image(base, booted(base))
    return {
        "image_sha256": digest,
        "base_image_sha256": base_digest,
        "image_verified": verified and base_verified,
    }


def observation_record(
    *,
    item,
    profile: str,
    venue: str,
    outcome: str,
    summary: "str | None",
) -> dict:
    """The JSON-able document for one placed item's outcome.

    Provenance is read off ``item.config.stash[TOOLCHAINS_KEY]`` -- the
    toolchain the fixture already measured for *profile* -- and NEVER
    re-probed here: probing again would let this record disagree with the
    one the fixture actually built with, and would give the hook a reason
    to run at all outside a test session. Absent (``tc is None``) is a real
    outcome, not a bug -- see the null-provenance test -- and is carried
    through as ``None`` rather than guessed.

    A methods record also carries its base guest's provenance
    (``base_release``, ``base_compiler_version``), read off the same stash
    under the base guest's id: the comparison ran on both kernels, and the
    collator requires both.

    A record of a guest names the kernel image it ran on (``image_sha256``; a
    methods record its base guest's too, ``base_image_sha256``), and
    ``image_verified`` says whether every image it names was compared with the pin
    on the boot the test used.

    A column whose cells stand on a clearance note
    (:data:`~tests._fixtures.kmodcov_matrix.CLEARANCE`) gets ``"attribution"``
    naming it, but only while that note clears the column: the record then
    says which note it was measured under.
    """
    toolchains = item.config.stash.get(TOOLCHAINS_KEY, None) or {}
    tc = toolchains.get(profile)
    record = {
        "kind": OBSERVATION,
        "format": FORMAT,
        "nodeid": contract_of(item.nodeid),
        "item": item.nodeid,
        "profile": profile,
        "venue": venue,
        "outcome": outcome,
        "compiler_version": tc.compiler_version if tc is not None else None,
        "kernel_release": tc.kernel_release if tc is not None else None,
        "as_of": today(),
        "run_id": run_id(item.config),
    }
    if venue == METHODS:
        base = toolchains.get(base_guest(profile))
        record["base_release"] = base.kernel_release if base is not None else None
        record["base_compiler_version"] = base.compiler_version if base is not None else None
    record.update(_images(profile, venue, toolchains))
    if summary is not None:
        record["failure_summary"] = summary
    note = CLEARANCE.get(profile)
    if note is not None and cleared(profile):
        record["attribution"] = note
    return record


def record_filename(record: dict) -> str:
    """Stable per (nodeid, profile), so a rerun REPLACES rather than accumulates."""
    digest = hashlib.sha256(f"{record['nodeid']}\x1f{record['profile']}".encode()).hexdigest()[:16]
    return f"{record['kind']}-{record['profile']}-{digest}.json"


def write_record(directory: Path, record: dict) -> Path:
    """Write *record* to its stable path under *directory*, creating it first.

    ``record_filename`` keys the path on ``(nodeid, profile)``, so this
    OVERWRITES a prior record for the same cell rather than accumulating a
    second file for it -- a rerun of the same item under the same compiler
    replaces its own evidence rather than leaving stale evidence beside it.
    A different nodeid or a different profile gets its own path, and both
    survive side by side.
    """
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / record_filename(record)
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return path


def read_records(directory: Path) -> "list[dict]":
    """Every record under *directory*, sorted by filename for a stable fold.

    An absent directory answers ``[]`` rather than raising: the collate
    step's own job is to tell an empty run from a missing one, not this
    reader's.
    """
    if not directory.is_dir():
        return []
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(directory.glob("*.json"))]


def _clear_once(config, directory: Path) -> None:
    """Empty *directory* the FIRST time this session writes to it, never again.

    Refuses outright under an xdist worker (``config.workerinput`` is only
    ever set on a worker's own ``Config``, never on the controller's): each
    worker imports this module fresh, so an N-worker run would mint N
    run_ids and each worker's first write would delete every other worker's
    records out from under it -- the exact contamination this function
    exists to prevent, turned into contamination it would be the CAUSE of.
    Loud rather than quiet, like every other hook fault here: a run that
    silently dropped this guard would still look "measured", one compiler
    short of the truth.
    """
    if hasattr(config, "workerinput"):
        raise RuntimeError(
            "kmodcov observations are written by a -n0 run only: each xdist worker "
            "would clear the others' records and mint its own run_id; make kmodcov "
            "runs -n0"
        )
    cleared = _run(config)["cleared"]
    if directory in cleared:
        return
    if directory.is_dir():
        for stale in directory.glob("*.json"):
            stale.unlink()
    cleared.add(directory)


def record_phase(item, report, directory: Path) -> "Path | None":
    """Accumulate *report*; on TEARDOWN write the item's record. None otherwise.

    Placement is checked FIRST, before this item's phase reports are ever
    stashed: an item that ``profile_of_item`` answers None for measures no
    matrix column, so nothing about it should accumulate here at all -- and
    checking first is also what lets a misplaced item's :class:`RuntimeError`
    surface at ``setup``, rather than waiting for ``teardown`` to notice.
    """
    placed = profile_of_item(item)
    if placed is None:
        return None
    profile, venue = placed
    reports = item.stash.get(_PHASE_REPORTS, None)
    if reports is None:
        reports = {}
        item.stash[_PHASE_REPORTS] = reports
    reports[report.when] = report
    if report.when != "teardown":
        return None
    _clear_once(item.config, directory)
    return write_record(
        directory,
        observation_record(
            item=item,
            profile=profile,
            venue=venue,
            outcome=outcome_of(reports),
            summary=failure_summary(reports),
        ),
    )
