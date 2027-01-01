"""What pytest hands the conformance tree, turned into records: the part that needs pytest.

The hooks themselves are one-liners in ``tests/conformance/conftest.py``, the
way ``tests/conftest.py`` wires the retry wrapper: a hook body is the one
place a unit test cannot reach, so everything a unit test must be able to
assert about lives here as a plain function.

What a record holds and where it is written is ``_observation.py``, which
imports no pytest, so the code that only reads records needs none.
"""

from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any, TypeVar

import pytest

from tests._fixtures.docker_reap import REAP_FIXTURE
from tests._fixtures.support_matrix import SURFACES
from tests.conformance._container_cells import BED_CONTAINER
from tests.conformance._controls import control_surface_of_item, marks_a_positive_control
from tests.conformance._expected import CONTRACT
from tests.conformance._observable import observable_of
from tests.conformance._observation import (
    CONTROL,
    OBSERVATION,
    _common,
    contract_of,
    control_record,
    exclusion_record,
    failure_summary,
    observation_record,
    observations_dir,
    outcome_of,
    surface_for,
    write_record,
)
from tests.conformance._resolved import ResolvedCell

_T = TypeVar("_T")
"""What a stash slot holds: the key's type and its factory's return, tied together."""

_PHASE_REPORTS = pytest.StashKey["dict[str, pytest.TestReport]"]()
"""Per ITEM: its setup/call/teardown reports, accumulated until all three exist."""

_EXCLUSIONS = pytest.StashKey["dict[str, list[ResolvedCell]]"]()
"""Per CONFIG: contract nodeid -> the drawn cells its domain excluded.

Captured at parametrization because that is the only moment the information
exists: an excluded cell generates NO item, so no report hook can ever see it.
"""

_OBSERVED_CONTRACTS = pytest.StashKey["set[str]"]()
"""Per CONFIG: the contracts this PROCESS actually produced an observation for.

What gates the exclusion records. An exclusion says "this run exercised
contract C, and cell X was outside its domain"; a process that ran none of C's
items has not earned that sentence -- and ``make coverage``'s path-less legs
collect this tree and then deselect every item of it, so the ungated version
would have every unit lane in the suite writing conformance evidence.
"""


def phase_reports(item: pytest.Item) -> "dict[str, pytest.TestReport]":
    """The phase reports :func:`record_phase` has kept for *item* so far, by phase."""
    return item.stash.get(_PHASE_REPORTS, {})


def _slot(config: "pytest.Config", key: "pytest.StashKey[_T]", empty: "Callable[[], _T]") -> "_T":
    """Answer *config*'s stash entry for *key*, creating it from *empty* the first time.

    ANNOTATED RATHER THAN SUPPRESSED. This carried a bare
    ``# type: ignore[no-untyped-def]`` from the task that wrote it, which is a
    suppression with no justification beside it -- and it survived because that
    task's own audit ran a bare ``git diff`` AFTER committing, so it was
    grepping an empty diff. The generic is what the ignore was standing in for:
    the key's parameter and the factory's return are the same type, which is
    exactly what makes the two call sites below safe.
    """
    value = config.stash.get(key, None)
    if value is None:
        value = empty()
        config.stash[key] = value
    return value


def note_domain_exclusions(
    config: pytest.Config, contract: str, excluded: "list[ResolvedCell]"
) -> None:
    """Remember which drawn cells *contract* declared outside its domain."""
    if excluded:
        _slot(config, _EXCLUSIONS, dict)[contract] = list(excluded)


def domain_exclusions(config: pytest.Config) -> "dict[str, list[ResolvedCell]]":
    """What :func:`note_domain_exclusions` recorded on *config*, contract by contract."""
    return config.stash.get(_EXCLUSIONS, None) or {}


def record_kind_of(item: pytest.Item) -> "tuple[str, str | None] | None":
    """The kind of record *item* leaves: ``(CONTROL, surface)`` or ``(OBSERVATION, None)``.

    ``None`` for a control whose marker names no readable surface, which leaves no record.
    THE ONE DECISION, read by :func:`record_phase` when it writes and by :func:`planned_record`
    when the run says beforehand what it will write.
    """
    if marks_a_positive_control(item):
        surface = control_surface_of_item(item)
        return None if surface is None else (CONTROL, surface)
    return OBSERVATION, None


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


def planned_record(item: pytest.Item, resolved: ResolvedCell, venue: str) -> "dict | None":
    """The identity fields of the record *item* will leave on *resolved*, or ``None`` for none.

    What :func:`record_filename` names a record by, with no outcome: the same fields
    :func:`record_phase` writes, which is what lets a run list its records before the first test.
    """
    planned = record_kind_of(item)
    if planned is None:
        return None
    kind, surface = planned
    record = _common(kind, resolved, venue, contract_of(item.nodeid))
    if surface is not None:
        record["surface"] = surface
    return record


def record_phase(
    item: pytest.Item,
    report: "pytest.TestReport",
    resolved: "ResolvedCell | None",
    venue: str,
) -> "Path | None":
    """Accumulate *report*, and on TEARDOWN write this item's observation.

    Teardown and not call, so that :func:`outcome_of` sees every phase: an
    item that errored in setup never reached its contract, and one that
    passed its call and then failed teardown did not leave the cell as it
    found it. Either read from the call phase alone would report a pass.

    A POSITIVE CONTROL LEAVES NO **OBSERVATION** RECORD, and that exclusion is
    not tidiness. A control takes ``resolved_cell`` exactly as a contract does
    -- it has to run on the cell it vouches for -- so without this it would
    emit an observation whose ``contract`` names no matrix row and whose
    ``surface`` is therefore ``null``, the very shape :func:`surface_for`
    documents as "unreachable in a committed tree" and the collator must
    refuse. Worse, it would be evidence of the wrong KIND: a control's outcome
    is a statement about the INSTRUMENT, and folding it in beside the
    contract's own result would let a cell's verdict rest on a test that never
    asserted anything about the host.

    It leaves a ``control`` RECORD instead, which is a different claim filed
    under a different kind: *the instrument for surface S proved itself on cell
    X, or did not*. Nothing downstream may read it as an observation -- the
    collator never puts a control's element in ``observed_on`` -- and what it
    buys is the one question a constructed nodeid cannot answer. See
    :func:`control_record` and ``tests/conformance/_controls.py``.

    Answers the path written, or None when there is nothing to record: an item
    with no cell (this tree's bed-opener witness), a control whose marker names
    no readable surface, or a non-teardown phase.
    """
    reports = item.stash.get(_PHASE_REPORTS, None)
    if reports is None:
        reports = {}
        item.stash[_PHASE_REPORTS] = reports
    reports[report.when] = report
    if report.when != "teardown" or resolved is None:
        return None
    planned = record_kind_of(item)
    if planned is None:
        return None
    kind, surface = planned
    if kind == CONTROL and surface is not None:
        return write_record(
            observations_dir(),
            control_record(
                resolved=resolved,
                venue=venue,
                surface=surface,
                control=contract_of(item.nodeid),
                nodeid=item.nodeid,
                outcome=outcome_of(reports),
                summary=failure_summary(reports),
            ),
        )
    contract = contract_of(item.nodeid)
    record = observation_record(
        resolved=resolved,
        venue=venue,
        contract=contract,
        nodeid=item.nodeid,
        outcome=outcome_of(reports),
        summary=failure_summary(reports),
        observable=observable_of(item, resolved),
    )
    written = write_record(observations_dir(), record)
    _slot(item.config, _OBSERVED_CONTRACTS, set).add(contract)
    return written


def domain_exclusion_records(
    config: pytest.Config, venue: str, contracts: "Iterable[str]"
) -> "list[dict]":
    """The exclusion record of each drawn cell a contract in *contracts* excluded, in order.

    THE ONE ENUMERATION of them: what a run writes (:func:`write_domain_exclusions`, for the
    contracts it ran) and what it lists beforehand (``_evidence.py``, for the contracts it
    selected an item of) are this list, so neither can drift from the other.
    """
    exclusions = domain_exclusions(config)
    return [
        exclusion_record(resolved=resolved, venue=venue, contract=contract)
        for contract in sorted(contracts)
        for resolved in exclusions.get(contract, [])
    ]


def write_domain_exclusions(config: pytest.Config, venue: str) -> "list[Path]":
    """Write one record per drawn cell excluded by a contract this process RAN."""
    observed = config.stash.get(_OBSERVED_CONTRACTS, None) or set()
    directory = observations_dir()
    return [
        write_record(directory, record)
        for record in domain_exclusion_records(config, venue, observed)
    ]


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
