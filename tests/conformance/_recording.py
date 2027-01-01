"""What pytest hands the conformance tree, turned into records: the part that needs pytest.

The hooks themselves are in ``tests/conformance/conftest.py``; what a record holds and where it
is written is ``_observation.py``.
"""

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from otto.testing.route import whole_key
from tests._fixtures.docker_reap import REAP_FIXTURE
from tests._fixtures.support_matrix import SURFACES
from tests.conformance._container_cells import BED_CONTAINER
from tests.conformance._controls import control_surface_of_item, marks_a_positive_control
from tests.conformance._expected import CONTRACT, CONTROL
from tests.conformance._nc_rungs import NC_CONTRACTS, NETCAT
from tests.conformance._observation import (
    FAILED,
    KNOWN,
    NOT_RUN,
    PASSED,
    SKIPPED,
    UNASKED,
    XPASSED,
    Record,
    contract_of,
    records_dir,
    run_id,
    surface_for,
    write_record,
)
from tests.conformance._parts import PartsFailed
from tests.conformance._resolved import ResolvedCell
from tests.conformance._route import route_taken

_PHASE_REPORTS = pytest.StashKey["dict[str, pytest.TestReport]"]()
"""Per item: its setup, call and teardown reports, as far as it got."""

_BODY = pytest.StashKey["tuple[str, list[str], dict[str, list[str]]]"]()
"""Per item: what its body came to, the parts that failed and those it left (:func:`_body_of`)."""

FRAME_VERDICT = pytest.StashKey[str]()
"""Per item: what its frame check says, in a record's words, put there by the conftest before it
changes the report: the report cannot say it of an expected leak whose clean-up raised as well."""

CLEANUP_RAISED = pytest.StashKey[bool]()
"""Per item: whether its clean-up raised of its own, put there by the conftest likewise."""

_WHY_LIMIT = 4000
"""Cap on what a record quotes of pytest's reports."""


def phase_reports(item: pytest.Item) -> "dict[str, pytest.TestReport]":
    """The phase reports :func:`record_phase` has kept for *item* so far, by phase."""
    return item.stash.setdefault(_PHASE_REPORTS, {})


def behaviour_of(node: pytest.Item) -> "tuple[str, str] | None":
    """The behaviour and the item of it (the contract, or the control beside it) that *node* is,
    as the expected results name them; ``None`` for a test that no row of the matrix names.

    THE ONE WAY from a test to its expected results (``tests/conformance/_promise.py``).
    """
    if marks_a_positive_control(node):
        surface = control_surface_of_item(node)
        return (surface, CONTROL) if any(row.id == surface for row in SURFACES) else None
    row = surface_for(contract_of(node.nodeid))
    return None if row is None else (row.id, CONTRACT)


def asked_of(node: pytest.Item, resolved: "ResolvedCell | None") -> "tuple[str, str, str] | None":
    """The behaviour, the route and the item that *node*'s record names; ``None`` for a test that
    leaves none.

    A netcat check has no resolved cell: its own name is its route. The controls of that module
    belong to no one check, so they leave none.
    """
    if contract_of(node.name) in NC_CONTRACTS:
        return NETCAT, node.name, CONTRACT
    asked = behaviour_of(node)
    if resolved is None or asked is None:
        return None
    return asked[0], whole_key(route_taken(resolved)), asked[1]


def _body_of(
    report: "pytest.TestReport", call: "pytest.CallInfo[None]"
) -> "tuple[str, list[str], dict[str, list[str]]]":
    """What the call report says of the body, with the parts that failed and those left unasked.

    A failed call that raised nothing is a strict expected failure that passed.
    """
    raised = None if call.excinfo is None else call.excinfo.value
    parts = (sorted(raised.parts), raised.left) if isinstance(raised, PartsFailed) else ([], {})
    if report.passed:
        return PASSED, *parts
    if report.skipped:
        return (KNOWN if hasattr(report, "wasxfail") else SKIPPED), *parts
    return (XPASSED if raised is None else FAILED), *parts


def _why(reports: "dict[str, pytest.TestReport]") -> str:
    """What pytest said of each phase that did not pass: the lines it marks as the error, else
    the last one."""
    said = []
    for phase, report in reports.items():
        lines = report.longreprtext.splitlines() if report.failed else []
        marked = [line[1:].strip() for line in lines if line.startswith("E ")]
        if lines:
            said.append(f"{phase}: " + "\n".join(marked or lines[-1:]))
        elif hasattr(report, "wasxfail"):
            said.append(f"{phase}: known: {report.wasxfail}")
    return "\n".join(said)[:_WHY_LIMIT]


def record_phase(
    item: pytest.Item,
    report: "pytest.TestReport",
    call: "pytest.CallInfo[None]",
    resolved: "ResolvedCell | None",
) -> "Path | None":
    """Keep *report* and, at the call, what the body came to; at teardown write *item*'s record.

    Nothing is written where the run names no directory, or for an item that leaves no record
    (:func:`asked_of`). Returns the path written.
    """
    reports = phase_reports(item)
    reports[report.when] = report
    if report.when == "call":
        item.stash[_BODY] = _body_of(report, call)
    directory = records_dir()
    if report.when != "teardown" or directory is None:
        return None
    if (asked := asked_of(item, resolved)) is None:
        return None
    setup = reports.get("setup")
    body, failed, left = item.stash.get(
        _BODY, (SKIPPED if setup is not None and setup.skipped else NOT_RUN, [], {})
    )
    if setup is not None and setup.failed:
        trouble = "setup"
    else:
        trouble = "cleanup" if item.stash.get(CLEANUP_RAISED, False) else ""
    return write_record(
        directory,
        Record(
            run=run_id(),
            behaviour=asked[0],
            route=asked[1],
            item=asked[2],
            body=body,
            failed=failed,
            left=left,
            frame=item.stash.get(FRAME_VERDICT, UNASKED),
            trouble=trouble,
            why=_why(reports),
        ),
    )


def _sweeps(item: Any) -> bool:
    """Whether *item*'s fixture closure holds the orphan sweep (:data:`REAP_FIXTURE`)."""
    return REAP_FIXTURE in getattr(item, "fixturenames", ())


def _on_a_container_cell(item: Any) -> bool:
    """Whether *item* is parametrized over a container cell, read off its params or its nodeid."""
    callspec = getattr(item, "callspec", None)
    resolved = getattr(callspec, "params", {}).get("resolved_cell") if callspec else None
    if isinstance(resolved, ResolvedCell):
        return resolved.kind == BED_CONTAINER
    return f"[{BED_CONTAINER}[" in item.nodeid


def refuse_mixed_selection(items: "Sequence[Any]") -> None:
    """Refuse a selection holding a container-cell item and an item that runs the orphan sweep.

    The integration tree's orphan sweep (``tests/_fixtures/docker_reap.py``,
    run by the session fixture :data:`REAP_FIXTURE` in
    ``tests/integration/conftest.py``, which only the items requesting it
    run) removes every container whose name carries ``-e2e-``, running or not,
    and the container cells keep one running across items with no host-pool
    lease. In one session the sweep would remove them under the items using
    them. Decided from the items' fixture closures alone, with no host reached.

    Raises:
        pytest.UsageError: both kinds of item are selected; names one of each.
    """
    container = next((item for item in items if _on_a_container_cell(item)), None)
    sweeping = next((item for item in items if _sweeps(item)), None)
    if container is not None and sweeping is not None:
        raise pytest.UsageError(
            f"this selection holds a conformance item on a container cell "
            f"({container.nodeid}) and an item that runs the integration tree's docker "
            f"orphan sweep ({sweeping.nodeid}), which removes the containers the container "
            f"cells keep running; run the two in separate sessions."
        )
