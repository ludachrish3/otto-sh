"""The cell fixture every contract in this tree takes, and the marker that files it.

Two jobs, and they are the same job seen from either end: make the suite
runnable, and keep it out of every lane that did not ask for it.

THE MARKER IS WHAT KEEPS THIS TREE OUT OF THE DEFAULT GATES, and the reason is
the same shape as ``tests/busybox/conftest.py``'s, arrived at from a different
resource. ``Makefile``'s ``M_HOSTLESS`` is a pure negation
(``not integration and not embedded and ...``), so a brand-new test carrying
none of those markers satisfies every clause and is SELECTED by the ordinary
gates. The moment ``tests/conformance`` joined ``testpaths`` — which it had to,
or a path-less ``pytest -m conformance`` collects nothing and exits 5 — every
``make coverage`` would have started a throwaway ``sshd`` on 127.0.0.1 and run
five BusyBox artifacts as subprocesses. ``not conformance`` now rides every
catch-all in ``Makefile`` and ``noxfile.py`` for exactly that reason.

DELIBERATELY STAMPS NOTHING ELSE, and ``xdist_group`` is the one it would be
tempting to add. **CORRECTED, WITH A MEASUREMENT.** This paragraph used to say
that a group stamped here would be honoured under ``make conformance`` and
silently inert under ``pytest tests/conformance``, because this hook's position
relative to xdist's own ``pytest_collection_modifyitems`` depends on the
INVOCATION SHAPE. That is TRUE of ``tests/integration/host/`` and NOT of this
tree, and the difference is structural: ``tests/conformance`` is itself a
``testpaths`` entry (``pyproject.toml``), so this conftest is an *initial*
conftest under BOTH shapes and the shape decides nothing. Measured here, one
cell's six items under ``-n2 --dist loadgroup``: with the stamp and no
``tryfirst`` there is no ``@group`` suffix in EITHER shape and the items split
across two workers; adding ``tryfirst`` makes it honoured in BOTH (``@local``
suffix, all six on one worker). What the stamp depends on is ``tryfirst`` and
``--dist loadgroup``, not the command line. This tree still stamps no group,
and ``tests/conformance/_console_safety.py`` records the three reasons a LOCK
was chosen over one for the single-client-console protection below.

Each module here ALSO declares ``pytestmark = [pytest.mark.conformance]``, and
those marks are load-bearing rather than redundant, for the reasons
``tests/busybox/conftest.py`` sets out: the stamp cannot survive its own file,
so deleting or renaming this conftest would silently rejoin every contract here
to the catch-all lanes; and a test should say what it needs where it is
written. Its third reason -- that a stamp's effect is invocation-shape
dependent while a ``pytestmark`` is attached at item construction and so is not
-- is a true statement about a stamp in general and, per the measurement above,
NOT one about a stamp in this tree.
"""

from collections.abc import Callable, Iterator, Mapping, Sequence
from functools import partial
from pathlib import Path

import pytest

from tests.conformance import _container_cells, _controls, _entry, _ftp_jail_cell
from tests.conformance._cells import resolve_space
from tests.conformance._console_safety import (
    SharedCpuLock,
    opens_a_single_client_console,
    serialized_console,
    serialized_shared_cpu,
    shared_cpu_lock,
    unhonored_console_lock,
)
from tests.conformance._controls import FRAME_LEAK_EXPECTED_MARK
from tests.conformance._evidence import manifest_header, planned_entry, write_manifest
from tests.conformance._framing import (
    PERSON_PLACES,
    Finding,
    ids_since,
    set_item_mark,
    take_child_findings,
    take_injections,
    take_value_findings,
)
from tests.conformance._known_failure import KnownFailure
from tests.conformance._mints import ids_before, mint_mark, watch_mints
from tests.conformance._observable import note_observable as _note_observable
from tests.conformance._observation import (
    FRAME_EXPECTED,
    FRAME_LEAKED,
    FRAME_MISSING,
    OBSERVATION,
    contract_of,
    domain_exclusion_records,
    note_domain_exclusions,
    observations_dir,
    phase_reports,
    planned_record,
    record_phase,
    run_id,
    write_domain_exclusions,
)
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label, draw, log_draw, root_seed
from tests.conformance._sinks import KnownLeak, watched_sinks
from tests.conformance._transferred import local_work
from tests.conformance._venue import (
    BED,
    BED_ONLY_MODULES,
    GUESTS,
    UNIX,
    cell_budget,
    current_part,
    current_venue,
    part_of_cell,
    part_of_element,
)

# pytest reads this name from a conftest: paths, relative to this directory,
# that collection skips. The bed-only modules (``_venue.BED_ONLY_MODULES``) are
# skipped outside the bed: the empty-domain refusal in
# :func:`pytest_generate_tests` stays as it is for every other module.
collect_ignore: "list[str]" = [] if current_venue() == BED else list(BED_ONLY_MODULES)

# Every marker id the product mints from here on is recorded, so the framing
# check judges marker text by the ids otto really used (``_framing.py``).
watch_mints()

_CONFORMANCE_ROOT = Path(__file__).parent

# Resolved once, at conftest import, because the sampler draws from it and
# pytest needs the parameter list before collection finishes.
# Cheap enough to sit on the collection path of every path-less run in the
# suite: measured at 0.01s for the hermetic venue's 8 cells, because
# `_cells.resolve_space` deliberately starts no daemon and fetches nothing at
# resolve time. The BED venue's 55 cells resolve in 0.018s once imported
# (re-measured after the console rows; 0.06s cold and 0.011s warm when the
# space was 51) — RE-MEASURED, and the host-build count in this comment was
# wrong before: it is 65 builds through otto's factory over 16 distinct
# elements, not nineteen. Three questions are asked per element (its kind, its
# scratch directory and its vocabulary, each of which builds the host to read
# otto's answer) on top of the menus `axis_space` reads per lab, and `test1`
# is crossed under two labs. That cost is paid only under
# `OTTO_CONFORMANCE_BED=1`, which no default lane sets.
_SPACE = resolve_space()

# An empty space is the one failure this suite could not otherwise report. Every
# contract would be parametrized over nothing, collect zero items, and the lane
# would pass — the "green run that asserted nothing" that the whole venue design
# exists to make impossible. Written for "the venue that can shrink", which now
# exists: `hermetic_space()` always contains the local cell and `bed_space()`
# cannot come back empty either (`axis_space` RAISES on a lab no host declares),
# so neither venue can fire this from real data — which is why
# `tests/unit/test_conformance_cells.py` injects an empty bed space and observes
# this refusal, rather than leaving it as a check nothing has ever reached.
if not _SPACE:
    raise RuntimeError(
        "the conformance venue resolved ZERO cells, so every contract below would "
        "be parametrized over nothing and the lane would report green having "
        "asserted nothing -- see tests/conformance/_cells.py"
    )


#: The names a contract module may set True to also draw an extra space of
#: cells, each with that space and the word its draw is logged with. Absent or
#: False: the module draws exactly what it would if the extra cells did not exist.
_EXTRA_CELLS: "dict[str, tuple[Callable[[], list[ResolvedCell]], str]]" = {
    "CONTAINER_CELLS": (_container_cells.container_space, "containers"),
    "FTP_JAIL_CELLS": (_ftp_jail_cell.ftp_jail_space, "ftp-jail"),
}


def extras_of(names: "Mapping[str, object]") -> "tuple[str, ...]":
    """The names of :data:`_EXTRA_CELLS` a module's *names* set True, in that table's order."""
    return tuple(name for name in _EXTRA_CELLS if names.get(name, False) is True)


def venue_space(extras: "tuple[str, ...]" = ()) -> "list[ResolvedCell]":
    """The venue's resolved space, the one every draw here is taken from.

    With *extras* (names of :data:`_EXTRA_CELLS`), a copy of it with those
    spaces added; the venue's own list is never widened. A contract module
    that judges a cell against the whole space reads this rather than
    resolving a second time.
    """
    if not extras:
        return _SPACE
    return [*_SPACE, *(cell for name in extras for cell in _EXTRA_CELLS[name][0]())]


_DRAWN_KEY = pytest.StashKey["list[ResolvedCell]"]()


def _drawn_cells(config) -> "list[ResolvedCell]":
    """The cells THIS session measures: ``cell_budget()`` of them, off the root seed.

    Memoised on the CONFIG's stash rather than in a module global, so the memo
    cannot outlive the session that made it: a module global would hand a
    second ``Config`` built in the same process (this suite builds one in
    ``tests/unit/test_browser_guard.py``) the first session's draw and seed.

    The run's own log is emitted here rather than in
    :func:`pytest_sessionstart` on purpose. Whether that hook fires for this
    conftest depends on the INVOCATION SHAPE — it is registered early enough
    only when this tree is an initial conftest (named on the command line, or
    reached through ``testpaths``) — while a draw is needed unconditionally at
    parametrization. Logging from the memo means the line is emitted exactly
    once per process by whichever of the two paths gets here first, so no
    invocation can run this suite without saying what it drew.

    Every process in a session draws the SAME cells: the draw is a pure
    function of the space, the budget and the seed, and xdist hands each worker
    the controller's ``randomly_seed``. That is not merely tidy — xdist rejects
    a session whose workers collected different test ids.
    """
    drawn = config.stash.get(_DRAWN_KEY, None)
    if drawn is None:
        seed = root_seed(config)
        drawn = draw(_SPACE, cell_budget(), seed)
        config.stash[_DRAWN_KEY] = drawn
        log_draw(current_venue(), _SPACE, drawn, seed)
    return drawn


_DRAWN_FOR_SELECTION_KEY = pytest.StashKey["dict[_entry.Selection, list[ResolvedCell]]"]()

#: The draws of the modules whose extra cells add a cell here, per extras and
#: selection: a memo of their own, so an opted-in module and an ordinary one
#: with the same selection never share a draw, whichever is collected first.
_DRAWN_WITH_EXTRAS_KEY = pytest.StashKey[
    "dict[tuple[tuple[str, ...], _entry.Selection], list[ResolvedCell]]"
]()

#: Which of a module's extras add a cell in this venue, per extras asked.
_ADDING_EXTRAS_KEY = pytest.StashKey["dict[tuple[str, ...], tuple[str, ...]]"]()


def _adding(config, extras: "tuple[str, ...]") -> "tuple[str, ...]":
    """The names of *extras* whose space holds a cell in this venue, asked once per session."""
    memo = config.stash.setdefault(_ADDING_EXTRAS_KEY, {})
    if extras not in memo:
        memo[extras] = tuple(name for name in extras if _EXTRA_CELLS[name][0]())
    return memo[extras]


def _drawn_for(config, contract: str, *, extras: "tuple[str, ...]" = ()) -> "list[ResolvedCell]":
    """The cells *contract* measures: the full draw, or its selection's projected one.

    An UNMARKED contract gets :func:`_drawn_cells` itself, so the draw every
    contract took before entries existed is unchanged. A contract marked
    ``@pytest.mark.entries(...)`` (and perhaps ``@pytest.mark.legs(...)``)
    draws from :func:`tests.conformance._entry.space_for` instead -- the space
    projected to one cell per ``(element, term)``, crossed with its entries
    and legs -- under the same budget and seed. A marked contract's draw is
    memoised per :class:`~tests.conformance._entry.Selection`, so two
    contracts selecting alike draw the same cells, two selecting differently
    never share a draw whichever is collected first, and each distinct draw
    is logged once; an unmarked one returns before the memo is consulted
    (``_drawn_cells`` keeps its own). A contract with legs and no entries
    raises here, at collection (:func:`~tests.conformance._entry.selection_of`).

    *extras* (the names of :data:`_EXTRA_CELLS` a module sets, :func:`extras_of`)
    draws from :func:`venue_space` with those cells added to a COPY of the
    venue's space, never to ``_SPACE``, memoised per extras and selection;
    marked or not, such a draw is logged once, naming each extra. An extra
    whose space is empty in this venue adds nothing and is not one: a module
    whose extras all are draws exactly what it would without them, the
    session's own draw when unmarked.
    """
    selection = _entry.selection_of(contract)
    extras = _adding(config, extras) if extras else ()
    if not selection.entries and not extras:
        return _drawn_cells(config)
    if extras:
        memo = config.stash.setdefault(_DRAWN_WITH_EXTRAS_KEY, {})
        key = (extras, selection)
    else:
        memo = config.stash.setdefault(_DRAWN_FOR_SELECTION_KEY, {})
        key = selection
    drawn = memo.get(key)
    if drawn is None:
        space = _entry.space_for(contract, venue_space(extras))
        seed = root_seed(config)
        drawn = draw(space, cell_budget(), seed)
        memo[key] = drawn
        entries = f" entries={','.join(selection.entries)}" if selection.entries else ""
        legs = f" legs={','.join(selection.legs)}" if selection.legs else ""
        added = "".join(f" +{_EXTRA_CELLS[name][1]}" for name in extras)
        log_draw(f"{current_venue()}{entries}{legs}{added}", space, drawn, seed)
    return drawn


def pytest_sessionstart(session):
    """Draw and report at session start, per spec §4 — see :func:`_drawn_cells`.

    Session start rather than after collection, and the cost is visible: this
    tree is in ``testpaths``, so EVERY path-less run in the suite logs a draw —
    including ``make coverage``, whose two path-less legs (``Makefile:600``
    and ``:602``) each log one and then deselect every conformance item
    (measured on a full run: exactly two draw lines, and zero
    ``tests/conformance/`` node ids selected). No whole-suite deselect count is
    quoted here on purpose: it drifts with every test the suite gains, and the
    ``838`` first written in this docstring was the hostless lane's figure
    (``M_HOSTLESS``), not this one's — which is 313 today and will not stay
    313. Conditioning
    on the final selected item list is the obvious fix and a worse one: that
    list only exists in the process that collected, and measured under the
    suite's default ``-n auto`` exactly ONE of these lines reaches the terminal
    with four workers running — so a line moved later could reach no terminal
    at all. A draw announced in a run that then skips the tree is honest
    about what it says: a draw was made, from a space of this size.
    """
    _drawn_cells(session.config)


#: The name a contract module gives a one-argument predicate to DECLARE ITS
#: APPLICABLE DOMAIN -- the drawn cells it is a contract about. Absent means
#: "every drawn cell", which is what three of the seven contracts here say --
#: the three in the exec file. The other four are covered by three declarations
#: (the transfer file declares one for both of its, the progress file the same
#: predicate for its one, and the timeout file for its one), which is why the
#: module count and the contract count differ.
_DOMAIN_HOOK = "applicable_cell"

#: The name a contract module gives a function ``(resolved, test_name)`` to
#: declare that ONE ITEM on a cell is expected to fail with one exception,
#: returning a :class:`~tests.conformance._known_failure.KnownFailure` or None.
#: Applied as ``xfail(strict=True, raises=...)`` on that item alone, so a
#: control drawn on the same cell is not marked, and a failure with any other
#: exception is still a failure. Read by :func:`_expected_item_failure_marks`.
#: The hook is optional; a module without it is marked nowhere. It is the only
#: expected-failure hook: a known failure is declared on the item and the
#: exception it breaks, never on a whole cell. A declaration lives in the
#: declaring module under its own banner, so that reversing it is a
#: single-file change.
_ITEM_XFAIL_HOOK = "expected_item_failure"

#: The name a contract module gives a function ``(resolved, test_name)`` to
#: declare that an item is expected to leak frame text, returning a
#: :class:`~tests.conformance._sinks.KnownLeak` (the defect, the places and the
#: kind of text it leaks) or None. Read by :func:`frame_expectation`, the one
#: place the expectation is decided, and strict there: the known leak must be
#: found, finding none fails the item, and any finding it does not cover fails
#: the item as a leak. The two traced answer contracts define it
#: (``test_answer_traced_contract.py`` and
#: ``test_answer_traced_at_open_contract.py``); a product defect that leaks is
#: declared there rather than by skipping the item.
_FRAME_HOOK = "expected_frame_leak"

#: What an item's sinks and values were found to carry, one finding per marker
#: per place, set by :func:`_frame_capture` after the item and read by
#: :func:`deliver_frame_verdict`.
FRAME_LEAKS = pytest.StashKey["list[Finding]"]()

#: The markers a control declared it injects, each with the places it must
#: reach (``_framing.declare_injection``).
_FRAME_INJECTED = pytest.StashKey["dict[str, tuple[str, ...]]"]()

#: Frame text built from ids minted before the item, one line per place.
_FRAME_HELD = pytest.StashKey["list[str]"]()

#: The item's frame expectation, decided at setup by :func:`frame_expectation`.
_FRAME_REASON = pytest.StashKey["str | KnownLeak | None"]()

#: How many marker ids were minted when the item's setup phase began.
_SETUP_MINTS = pytest.StashKey[int]()


def pytest_generate_tests(metafunc):
    """Parametrize ``resolved_cell`` over the DRAW, narrowed to the module's domain.

    Here rather than on the fixture's ``params=``: the draw needs
    ``metafunc.config`` to read pytest-randomly's seed, and a ``params=``
    argument is evaluated at conftest import, before any config exists.

    A CONTRACT MAY DECLARE THE CELLS IT IS ABOUT, by defining a module-level
    :data:`_DOMAIN_HOOK` predicate over the ``ResolvedCell``. Three MODULES do
    today, covering four of the seven contracts, and they read different
    things:

    - ``test_transfer_contract.py`` is about ``put``/``get``, and the three bed
      guests declaring ``filesystem: "none"`` have nowhere to put a file --
      OTTO'S own answer, not this suite's (see
      :attr:`~tests.conformance._resolved.ResolvedCell.remote_scratch`).
    - ``test_progress_contract.py`` reads the SAME answer for the same reason:
      a device with nowhere to put a file has no transfer whose progress bar
      could be watched.
    - ``test_timeout_contract.py`` is about a command that outlives its budget,
      and the seven bed Zephyr cells have no such command -- THIS SUITE'S
      answer, because otto describes no host as "can be made to block". Its
      docstring says so rather than letting the two narrowings look alike.

    A CONTRACT MAY ALSO DECLARE AN ITEM ON A CELL A KNOWN FAILURE, by defining
    a module-level :data:`_ITEM_XFAIL_HOOK` function returning a
    :class:`~tests.conformance._known_failure.KnownFailure` or ``None``. That
    becomes ``xfail(strict=True, raises=...)`` on that one item -- see
    :func:`_expected_item_failure_marks` for why the strictness is not
    optional. The two hooks say DIFFERENT things and
    must not be confused: a domain says the contract is not ABOUT this cell, so
    nothing is asserted and nothing is claimed; an expected failure says the
    contract IS about it and otto currently breaks it, so the failure is
    asserted and the fix is what removes the declaration.

    Declaring a domain is NOT skipping and NOT shrinking the space. A skip
    inside a drawn cell reports success for a contract nobody ran, which is
    the failure this suite exists to make impossible; and dropping the cell
    from the space would delete the guest entirely, since a Zephyr host
    reports a single ``(term, console)`` pair and so has exactly one cell.
    What a domain says is what the contract COVERS, which is a different
    statement from what a run MEASURED, and the run's own draw line still
    names every cell it drew.

    A COMMAND CONTRACT, marked ``@pytest.mark.entries(...)``, is parametrized
    over its entries' projected draw instead (:func:`_drawn_for`), and the
    domain and expected-failure hooks then receive each cell WITH its entry.

    A module that sets a name of :data:`_EXTRA_CELLS` True also draws that
    space's cells (:func:`_drawn_for`); any other module draws none.

    A domain that narrows the draw to NOTHING raises rather than
    parametrizing over an empty list. pytest's answer to an empty parameter
    set is to mark the item SKIPPED, which would put back exactly the silent
    green this whole venue is built against -- and the failure would be
    invisible in a report that already contains the draw line. Unreachable
    from real data (of the 55 bed cells, 3 are outside the transfer domain and
    7 outside the timeout one; 0 of the 8 hermetic cells is outside either, and
    the application-shell domain keeps the loopback cells of every hermetic
    draw that holds one), so
    it is exercised by injection in
    ``tests/unit/test_conformance_bed.py`` rather than left as a check nothing
    has ever reached.
    """
    if "resolved_cell" not in metafunc.fixturenames:
        return
    drawn = _drawn_for(
        metafunc.config,
        metafunc.definition.nodeid,
        extras=extras_of(vars(metafunc.module)),
    )
    applies = getattr(metafunc.module, _DOMAIN_HOOK, None)
    if applies is not None:
        within = [resolved for resolved in drawn if applies(resolved)]
        # The complement, remembered before it disappears. An excluded cell
        # generates no item, so `pytest_runtest_makereport` can never see it --
        # and the matrix's `not_observable` list has no other source. See
        # `tests/conformance/_observation.py`.
        # Only the ones this run's part owns: the other part writes its own, and an
        # empty domain below is still judged over the whole draw.
        part = _part_of_run()
        note_domain_exclusions(
            metafunc.config,
            metafunc.definition.nodeid,
            [
                resolved
                for resolved in drawn
                if resolved not in within and (part is None or part_of_cell(resolved) == part)
            ],
        )
        if not within:
            raise RuntimeError(
                f"{metafunc.module.__name__} declares an applicable domain that none of "
                f"the {len(drawn)} drawn cells is in: "
                f"{', '.join(cell_label(resolved) for resolved in drawn)}. "
                f"Parametrizing over nothing would mark this contract SKIPPED, which "
                f"reports success for a contract nobody ran -- widen the draw "
                f"(OTTO_CONFORMANCE_CELLS), or fix the domain."
            )
        drawn = within
    expected_item = getattr(metafunc.module, _ITEM_XFAIL_HOOK, None)
    params = [
        pytest.param(
            resolved,
            marks=_expected_item_failure_marks(expected_item, resolved, metafunc.definition.name),
        )
        for resolved in drawn
    ]
    metafunc.parametrize("resolved_cell", params, ids=cell_label, indirect=True)


def _expected_item_failure_marks(
    expected: "Callable[[ResolvedCell, str], KnownFailure | None] | None",
    resolved: "ResolvedCell",
    test_name: str,
) -> "list[pytest.MarkDecorator]":
    """``[xfail(strict=True, raises=...)]`` when the module declares this item on *resolved* a
    known failure.

    STRICT, ALWAYS, and never parametrized on that. A non-strict xfail is a
    suppression -- it absorbs both outcomes, so the lane goes green whether
    the defect is present or fixed and nothing ever forces the marker's
    removal. Strict asserts the failure: the item must fail, and the day otto
    is fixed the run reports ``XPASS`` and the lane is RED until someone
    deletes the declaration. That is the property that makes this an
    assertion about a known product defect rather than a way to buy a green.

    Bounded by the declared exception as well: pytest reports a failure with
    any other exception as a failure, not an expected one.

    Kept out of :func:`pytest_generate_tests` so the strictness is stated in
    one place and cannot be softened per module.
    """
    if expected is None:
        return []
    known = expected(resolved, test_name)
    if known is None:
        return []
    return [pytest.mark.xfail(reason=known.reason, strict=True, raises=known.raises)]


def _part_of_run() -> "str | None":
    """The part this run takes (`current_part`), or a usage error for one it cannot take."""
    try:
        return current_part()
    except ValueError as exc:
        raise pytest.UsageError(str(exc)) from exc


def _nc_element_of(node) -> "str | None":
    """The element a netcat contract item *node* names, or ``None`` for any other item.

    The netcat contract (``test_nc_rung_contract.py``) parametrizes its own arguments rather
    than ``resolved_cell``, so its cell is read off the callspec by
    :func:`~tests.conformance._nc_rungs.nc_cell_element`. Imported here, not at module scope:
    the netcat cell reads the bed lab data, which no import of this tree may do. THE ONE
    READ of that element from a node, for the part of an item and for its shared-CPU lock.
    """
    callspec = getattr(node, "callspec", None)
    if callspec is None:
        return None
    from tests.conformance._nc_rungs import NC_CONTRACT_MODULE, nc_cell_element

    if node.path.name != NC_CONTRACT_MODULE:
        return None
    return nc_cell_element(callspec.params)


def part_of_item(item) -> str:
    """The part of the bed selection that owns *item*: ``unix`` or ``guests``.

    THE ONE DECISION of which part runs an item, applied to the items the draw and every
    domain left, so a part never changes what the whole selection is, only who runs each:

    - an item on a cell, by the element whose host the cell reaches: a container cell by its
      parent, a leg by its base cell (:func:`~tests.conformance._venue.part_of_cell`);
    - a netcat contract item, by the element it names (:func:`_nc_element_of`);
    - any other item that reaches a guest, by its ``bed_guests`` mark: the BusyBox opener
      witness;
    - an item with no cell, to ``unix``: a pure control opens no host.

    That last rule is not read: nothing refuses a cell-less item that names a guest and lacks
    ``bed_guests``. The shared bed-parts guard (``tests/_fixtures/bed_parts.py``) reads only
    the items of the ``integration`` and ``embedded`` tiers, and these carry neither, so a
    new such item is the author's to mark (docs/contributing.md, the parts of
    ``conformance-bed``).
    """
    resolved = _cell_under_test(item)
    if resolved is not None:
        return part_of_cell(resolved)
    element = _nc_element_of(item)
    if element is not None:
        return part_of_element(element)
    return GUESTS if item.get_closest_marker("bed_guests") is not None else UNIX


def pytest_collection_modifyitems(config, items):
    """Auto-apply the ``conformance`` marker to every item under this tree, then take a part.

    Idempotent and additive: an item that already declares the marker is
    unharmed, and any other marker it carries survives.

    A run of one part (``OTTO_CONFORMANCE_PART``) deselects this tree's items the other part
    owns (:func:`part_of_item`), after the draw and every domain have decided which items
    exist, so the two parts' items are disjoint and together are what a run of the whole
    selection collects. Unset, nothing is deselected.
    """
    ours = [item for item in items if _CONFORMANCE_ROOT in item.path.parents]
    for item in ours:
        item.add_marker("conformance")
    part = _part_of_run()
    if part is None:
        return
    other = [item for item in ours if part_of_item(item) != part]
    if other:
        config.hook.pytest_deselected(items=other)
        gone = {id(item) for item in other}
        items[:] = [item for item in items if id(item) not in gone]


def pytest_collection_finish(session):
    """Refuse a selection that would let another suite's sweep remove a live container.

    Read here, not in ``pytest_collection_modifyitems``, because this is the
    list left after ``-m`` and ``-k`` have deselected. Then, for a run with an id, say
    which records it will leave (:func:`_write_run_manifest`).
    """
    _container_cells.refuse_mixed_selection(session.items)
    _write_run_manifest(session)


def _write_run_manifest(session) -> None:
    """Write the list of records this run owes, before its first test, when it has an id.

    One entry per selected item that leaves a record (:func:`planned_record`, the same
    decision :func:`~tests.conformance._observation.record_phase` writes by), then one per
    drawn cell a contract excluded, for each contract with a selected observation item and
    only for the cells this run's part owns: the rule :func:`write_domain_exclusions` writes
    by (the list and its check are `tests/conformance/_evidence.py`). Nothing is written for a
    session that selected nothing, which is an xdist controller's.
    """
    run = run_id()
    if run is None or not session.items:
        return
    venue = current_venue()
    plan: "list[dict]" = []
    judged: "set[str]" = set()
    for item in session.items:
        resolved = _cell_under_test(item)
        if resolved is None:
            continue
        record = planned_record(item, resolved, venue)
        if record is None:
            continue
        plan.append(planned_entry(record))
        if record["kind"] == OBSERVATION:
            judged.add(record["contract"])
    plan += [
        planned_entry(record) for record in domain_exclusion_records(session.config, venue, judged)
    ]
    if plan:
        header = manifest_header(run=run, part=_part_of_run(), venue=venue)
        write_manifest(observations_dir(), header, plan)


def _cell_under_test(node) -> "ResolvedCell | None":
    """The cell *node* was parametrized over, or None if it was not.

    Read off the CALLSPEC rather than off the fixture, and that is what makes
    it usable from a hook: :func:`pytest_runtest_call` runs before any fixture
    value is reachable, and asking the fixture would be asking the very
    machinery whose effect is in question. ``resolved_cell`` is an INDIRECT
    param, and an indirect param's raw value is what ``callspec.params`` holds
    -- the same read ``tests/integration/host/conftest.py`` makes of its own
    indirect ``host1``.

    ``isinstance`` rather than a bare lookup: this tree's non-parametrized
    tests (the bed opener witness) and anything a future module parametrizes
    under a name collision must answer None rather than a value this code would
    then call ``.kind`` on.
    """
    callspec = getattr(node, "callspec", None)
    if callspec is None:
        return None
    resolved = callspec.params.get("resolved_cell")
    return resolved if isinstance(resolved, ResolvedCell) else None


# No source-reachability hook here, on purpose. One lived at
# ``pytest_collection_finish``, keyed on a BusyBox cell surviving collection —
# reasoning that was right about deselection (``make coverage`` collects this
# tree and deselects all of it) and silent about ``--collect-only``, which
# collects the cells, executes none of them, and fires the hook regardless
# (issue #264). ``session.items`` being non-empty proves items were COLLECTED,
# never that they will EXECUTE. The one-probe bound now lives in
# ``tests._fixtures.busybox.busybox_binary``, the consumer, which every
# BusyBox cell's ``open_host`` reaches at the moment it needs the artifact.


@pytest.fixture(autouse=True)
def _single_client_console(request: pytest.FixtureRequest, _shared_cpu_family: None):
    """Hold the console EXCLUSIVELY for any item whose cell opens a single-client one.

    Autouse and function-scoped, and depending on neither ``resolved_cell`` nor
    the host, so the hold spans the entire window in which the test body can
    have a console open -- the ``async with resolved_cell.open_host()`` in
    every contract here opens and closes inside the body, well within it.

    A no-op for every other cell. That is the whole point of a lock rather than
    an ``-n0`` lane: the bed venue's 55 cells include 11 single-client console
    ones, and only those eleven pay for the serialization. Full one-group
    serialization of the bed measured >450s against the Makefile's 240s cap
    (``tests/integration/host/conftest.py``'s grouping note), which is the
    price this does not pay.

    Why an EXCLUSIVE hold rather than the SHARED one the integration tree's
    per-device tests take, and what it does not cover, are in
    ``tests/conformance/_console_safety.py``.

    It depends on ``_shared_cpu_family``, so a cell that takes both locks
    takes the shared-CPU one first, in every item alike.
    """
    resolved = _cell_under_test(request.node)
    if resolved is None or not opens_a_single_client_console(resolved):
        yield
        return
    with serialized_console():
        yield


def _shared_cpu_lock_of(node) -> "SharedCpuLock | None":
    """The shared-CPU lock the item *node* takes, by :func:`shared_cpu_lock`; None when none.

    The cell under test is a ``resolved_cell`` item's cell, or a netcat
    contract item's (:func:`_nc_element_of`).
    """
    resolved = _cell_under_test(node)
    if resolved is not None:
        return shared_cpu_lock(resolved.kind, resolved.cell.element)
    element = _nc_element_of(node)
    if element is None:
        return None
    from tests.conformance._bed import nc_bed_cell

    return shared_cpu_lock(nc_bed_cell(element).kind, element)


@pytest.fixture(autouse=True)
def _shared_cpu_family(request: pytest.FixtureRequest):
    """Serialize items of one shared-CPU guest family against each other.

    The BusyBox guests are multi-client (no console to protect) but five TCG
    guests share ``test1``'s two cores, so parallel BusyBox cells starve each
    other's guest CPU until otto's 5s nc listener-readiness poll expires —
    exactly what took down a ``make release`` on 2026-09-02 (two ``telnet:nc``
    cells on DIFFERENT guests, simultaneously, both green standalone). The
    integration tree answers this with a family ``xdist_group``; this tree's
    translation is a runtime lock, for the reasons
    ``tests/conformance/_console_safety.py`` records against distribution
    hints.

    A SEPARATE lock from ``_single_client_console``'s, held the same way
    (autouse, function-scoped, spanning the whole window the body can have the
    host open): family members serialize against each other only, and still
    run in parallel with the Zephyr and unix cells they share nothing with.
    A no-op for every non-family cell. Which lock a cell takes is
    :func:`~tests.conformance._console_safety.shared_cpu_lock`'s decision,
    for a ``resolved_cell`` item and a netcat contract item alike
    (:func:`_shared_cpu_lock_of`). Held here, by a fixture, so the wait for
    it is outside the item's timed body (``timeout_func_only``).
    """
    lock = _shared_cpu_lock_of(request.node)
    if lock is None:
        yield
        return
    with serialized_shared_cpu(lock):
        yield


def pytest_runtest_call(item):
    """Refuse to run a console cell that is not actually holding the console.

    The regression guard for the fixture above, and it is deliberately NOT
    written as "the fixture ran". ``tests/integration/host/conftest.py``'s
    ``_unhonored_group`` makes the same distinction from the other side: the
    presence of an ``xdist_group`` marker proves nothing, because xdist may
    have read the markers before they were set, so that guard looks for the
    ``@group`` suffix xdist LEAVES BEHIND. Here the equivalent of the ignored
    marker is a ``console_access`` that opened its lock files in a directory no
    other worker uses, or one replaced by a no-op: every local signal still
    says "protected". :func:`unhonored_console_lock` asks the kernel instead.

    In ``pytest_runtest_call`` rather than ``pytest_runtest_setup`` because the
    thing it checks is a fixture's OUTCOME, so it has to run after setup;
    pluggy dispatches this conftest's impl before ``_pytest.runner``'s (core
    plugins register first, and same-phase impls run LIFO), so a failure here
    aborts the item before its body can open anything. Verified in this
    worktree, both invocation shapes.
    """
    resolved = _cell_under_test(item)
    if resolved is None or not opens_a_single_client_console(resolved):
        return
    unhonored = unhonored_console_lock()
    if unhonored is not None:
        pytest.fail(
            f"single-client console serialization is NOT in effect for "
            f"{cell_label(resolved)}: {unhonored}.\n"
            "A single-client console (a Zephyr guest's, or any host on the `console` "
            "term) admits one client; a second one is refused or collides. On a Zephyr "
            "console it is not a flake -- when a send fails at accept time the guest "
            "re-initialises its telnet backend and then refuses every connection until "
            "`make qemu-restart` (issue #260; two guests taken down that way in one "
            "day).\n"
            "Cause: tests/conformance/conftest.py's autouse `_single_client_console` "
            "fixture must wrap every item whose cell opens one. If it was narrowed or "
            "removed, restore it rather than silencing this check.",
            pytrace=False,
        )


@pytest.hookimpl(wrapper=True)
def pytest_runtest_setup(item):
    """Note how many marker ids were minted before this item's fixtures are set up.

    Any wrapper's first half runs before ``_pytest.runner`` sets the item's
    fixtures up, so the ids minted between this note and
    :func:`_frame_capture`'s start are exactly those minted by fixtures set up
    ahead of the capture, every fixture of wider scope among them.
    """
    item.stash[_SETUP_MINTS] = mint_mark()
    return (yield)


@pytest.fixture(autouse=True)
def _frame_capture(request: pytest.FixtureRequest, tmp_path: Path):
    """Run the item inside otto's real sinks, and keep where frame text reached them.

    Every item of this tree, whatever it is about: the frame contract says a
    command frame never reaches a person, and a contract about something else
    that makes otto print one has found a leak all the same. The sinks are
    installed into ``tmp_path / "sinks"`` (``_sinks.watched_sinks``); the ids
    judged are those otto minted from the item's start (``_framing.ids_since``),
    and the same mark is what ``framing_leak`` and ``clean`` judge a value
    against while the item runs.

    The item's frame expectation (:func:`frame_expectation`) is decided here,
    at setup, so a wrong declaration is an error of that item and not of the
    run. Beside the sinks, what :func:`~tests.conformance._framing.clean` and
    its siblings found in the item's values (``_framing.take_value_findings``),
    what a child ``otto`` of the item was found to carry
    (``_framing.take_child_findings``) and the markers a control declared it
    injects are read at the end.

    The capture lowers the ``otto`` logger to DEBUG for the item
    (``_log.watching_records``), so DEBUG records are built that a run at
    ``--log-level INFO`` would not build: a command output record is judged
    at every level, and a person at ``--log-level DEBUG`` sees those. What the
    sinks receive does not change, because each sink keeps its own level
    (``tests/unit/test_conformance_sinks.py`` pins that a DEBUG record reaches
    none of them); the only cost is building and keeping those records, and
    the timing contracts run under it.

    Raises nothing for a leak: the leak lines go to the item's stash, and
    :func:`deliver_frame_verdict` turns them into the teardown report's outcome
    after pytest has settled the item's other expectations, so that a strict
    ``xfail`` cannot absorb them. A sink that cannot be installed or drained
    raises, and that is an error of the item.

    A session held across items is caught twice. A fixture of wider scope
    cannot depend on this function-scoped one (pytest refuses the scope
    mismatch), so its ids are minted outside any item's window. If it opens
    its session while this item is being set up, the ids minted between
    :func:`pytest_runtest_setup` and this fixture name it, and the item errors
    at once. Whenever such a session puts frame text in a sink during a later
    item, the sinks are also judged against every id minted before this item
    (``_mints.ids_before``), and a hit fails the item as a session opened
    outside its capture. A value is still judged against the item's own ids.
    """
    item = request.node
    mark = mint_mark()
    early = ids_since(item.stash[_SETUP_MINTS])
    if early:
        raise RuntimeError(
            f"a fixture set up before the frame capture opened a session (marker ids "
            f"{sorted(early)}), so a host is held where no item's capture watches it. "
            f"Open the host in the test body or in a function-scoped fixture."
        )
    item.stash[_FRAME_REASON] = frame_expectation(item)
    set_item_mark(mark)
    try:
        with watched_sinks(tmp_path / "sinks") as watch:
            yield
        values = take_value_findings()
        children = take_child_findings()
        injected = take_injections()
    finally:
        set_item_mark(None)
    item.stash[FRAME_LEAKS] = [*watch.findings(ids_since(mark)), *values, *children]
    item.stash[_FRAME_INJECTED] = injected
    item.stash[_FRAME_HELD] = watch.leaks(ids_before(mark))


def frame_expectation(item: pytest.Item) -> "str | KnownLeak | None":
    """What *item* is expected to leak, or None when it is not.

    Two declarations, one per kind of test: a contract module's
    :data:`_FRAME_HOOK` function over the item's cell and test name, which
    answers a :class:`~tests.conformance._sinks.KnownLeak`, and a control's
    ``@pytest.mark.frame_leak_expected("<reason>")``, answered here by its
    reason; the control names its exact marker while it runs
    (``_framing.declare_injection``). The marker is honoured only on a control
    named in ``_controls.FRAME_LEAK_INJECTORS``, however it reached the item
    (decorator, class, module ``pytestmark`` or a parameter's marks). An item
    carrying both declarations, a hook answering anything but a ``KnownLeak``
    or None, a marker without exactly one non-empty reason, or a marker on an
    unlisted test raises.
    """
    marker = item.get_closest_marker(FRAME_LEAK_EXPECTED_MARK)
    hook = getattr(getattr(item, "module", None), _FRAME_HOOK, None)
    resolved = _cell_under_test(item)
    name = getattr(item, "originalname", item.name)
    declared = hook(resolved, name) if hook is not None and resolved is not None else None
    if declared is not None and not isinstance(declared, KnownLeak):
        raise ValueError(
            f"{item.nodeid}: {_FRAME_HOOK} answers a KnownLeak (the defect, its places and "
            f"its kind of text) or None; got {declared!r}"
        )
    if marker is None:
        return declared
    if declared:
        raise ValueError(
            f"{item.nodeid}: a frame leak is expected both by @pytest.mark."
            f"{FRAME_LEAK_EXPECTED_MARK} and by its module's {_FRAME_HOOK}; declare it once"
        )
    if contract_of(item.nodeid) not in _controls.FRAME_LEAK_INJECTORS:
        raise ValueError(
            f"{item.nodeid}: @pytest.mark.{FRAME_LEAK_EXPECTED_MARK} is for the controls "
            f"that inject frame text on purpose, listed in tests/conformance/_controls.py "
            f"FRAME_LEAK_INJECTORS; this test is not one of them"
        )
    if len(marker.args) != 1 or not isinstance(marker.args[0], str) or not marker.args[0]:
        raise ValueError(
            f"{item.nodeid}: @pytest.mark.{FRAME_LEAK_EXPECTED_MARK} takes one non-empty "
            f"string, the reason; got {marker.args!r}"
        )
    return marker.args[0]


def _fail_teardown(report: pytest.TestReport, text: str, verdict: str, *, own: bool) -> None:
    """Make *report* failed with *text*, keeping the text of a failure of its own (*own*)."""
    if own and report.longrepr is not None:
        text = f"{report.longreprtext}\n\n{text}"
    report.outcome = "failed"
    report.longrepr = text
    # A failed report that keeps `wasxfail` is not counted as a failure by the
    # session, which would then exit 0.
    if hasattr(report, "wasxfail"):
        del report.wasxfail
    report.frame_verdict = verdict  # type: ignore[attr-defined]


def _body_ran(item: pytest.Item) -> bool:
    """Whether *item*'s call phase ran its body: it reported, and was not skipped by a skip."""
    call = phase_reports(item).get("call")
    return call is not None and (not call.skipped or hasattr(call, "wasxfail"))


def frame_places_missing(
    found: "list[Finding]", injected: "Mapping[str, Sequence[str]]"
) -> "list[str]":
    """The places a control's own marker did not reach, of those it declared.

    A control proves every place it names can see the frame, so each marker
    it declared (*injected*, each marker with its places as
    ``_framing.declare_injection`` keeps them) must be found in each of its
    places; a finding of any other marker does not stand in for it. With
    nothing declared, every place a person reads
    (:data:`~tests.conformance._framing.PERSON_PLACES`) is missing.
    """
    if not injected:
        return list(PERSON_PLACES)
    named = dict.fromkeys(place for places in injected.values() for place in places)
    return [
        place
        for place in named
        if not all(
            any(f.place == place and f.marker == marker for f in found)
            for marker, places in injected.items()
            if place in places
        )
    ]


def _lines(found: "list[Finding]") -> str:
    return "\n".join(f"  {finding.line}" for finding in found)


def deliver_frame_verdict(
    item: pytest.Item, report: pytest.TestReport, call: "pytest.CallInfo[None]"
) -> None:
    """Turn *item*'s captured frame findings into its teardown report's outcome.

    Called on the report pytest has already settled, ``xfail`` included, so
    nothing after it can absorb the verdict. The findings are the sinks', the
    item's values' and its child processes' together (:func:`_frame_capture`),
    so a leak that reached only a value or a child's terminal fails the item
    whatever the body did:

    - frame text of a session opened before the item: failed, whatever is
      expected;
    - no expectation and no finding: the report is untouched;
    - no expectation and a finding: failed with the findings, whatever marks
      the item carries (a strict ``xfail`` on the body does not cover it);
    - an expectation covers only itself: a finding a module's
      :class:`~tests.conformance._sinks.KnownLeak` does not cover, or of a
      marker a control did not declare, fails the item as a leak;
    - a module's known leak found, and nothing else: an expected failure, as
      pytest writes one (``skipped`` with ``wasxfail``), unless teardown
      raised on its own;
    - an expectation and nothing it covers, once the body ran: failed,
      because the expectation is strict;
    - a control's own marker missing from one of the places it declared
      (every place a person reads, unless it named others): failed, naming
      the places (:func:`frame_places_missing`), because a control proves
      every such place can see the frame, not one of them;
    - a control's own marker in every declared place, and nothing else: the report is
      untouched, so the control passes. Its leak is the control's own
      assertion holding, not a defect, and the collator counts only a
      control that passed as backing a cell.

    A teardown that raised on its own keeps its exception text, before the
    findings. The verdict is also left on the report as ``frame_verdict``,
    which ``_observation.outcome_of`` reads to file a leak as a failure of the
    contract rather than an error of the run. An item that was never captured
    (its setup failed before the capture began) has nothing to deliver.
    """
    if report.when != "teardown":
        return
    found = item.stash.get(FRAME_LEAKS, None)
    if found is None:
        return
    own = call.excinfo is not None or report.failed
    held = item.stash[_FRAME_HELD]
    if held:
        lines = "\n".join(f"  {line}" for line in held)
        text = f"frame text of a session opened outside this item's capture:\n{lines}"
        _fail_teardown(report, text, FRAME_LEAKED, own=own)
        own = True
    expected = item.stash[_FRAME_REASON]
    if expected is None:
        if found:
            _fail_teardown(
                report, f"frame text reached a person:\n{_lines(found)}", FRAME_LEAKED, own=own
            )
        return
    control = isinstance(expected, str)
    reason = expected if control else expected.reason
    injected = item.stash[_FRAME_INJECTED]

    def is_expected(finding: Finding) -> bool:
        return finding.marker in injected if control else expected.covers(finding)

    covered = [finding for finding in found if is_expected(finding)]
    unexpected = [finding for finding in found if not is_expected(finding)]
    if unexpected:
        head = "frame text the control did not inject" if control else "frame text reached a person"
        _fail_teardown(report, f"{head}:\n{_lines(unexpected)}", FRAME_LEAKED, own=own)
        own = True
    if not covered:
        if _body_ran(item) and not unexpected:
            text = f"expected a frame leak ({reason}) and found none"
            if control and injected:
                # A control that declared its marker's places is told each one
                # it reached none of, as a control missing only some is.
                places = ", ".join(frame_places_missing([], injected))
                text = f"expected the frame in {places} ({reason}) and found it in none"
            _fail_teardown(report, text, FRAME_MISSING, own=own)
        return
    if control:
        missing = frame_places_missing(covered, injected)
        if missing:
            text = (
                f"expected the frame in {', '.join(missing)} ({reason}); it reached only:\n"
                f"{_lines(covered)}"
            )
            _fail_teardown(report, text, FRAME_LEAKED if unexpected else FRAME_MISSING, own=own)
        # A control's injected leak, found everywhere: the control's own
        # assertion held, so the report is left as pytest settled it.
        return
    if not own:
        report.outcome = "skipped"
        report.longrepr = None
        report.wasxfail = reason  # type: ignore[attr-defined]
        report.frame_verdict = FRAME_EXPECTED  # type: ignore[attr-defined]


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    """Emit this item's observation record, from the phase reports themselves.

    A WRAPPER over the report hook and not a line in the contract bodies, and
    the difference is the whole point: a record written inside a test, before
    its assertions run, reports success for a test that then fails -- a green
    record vouching for a red test, which is the fabrication
    ``schemas/support_matrix.json`` exists to prevent. Here the outcome is
    already decided and is read off pytest's own report.

    The cell is read off the CALLSPEC (:func:`_cell_under_test`) rather than
    off the fixture, for the reason that function gives: a report hook has no
    fixture values to ask.

    The frame verdict is delivered here too (:func:`deliver_frame_verdict`),
    before the record is written so the record carries it. A wrapper in this
    conftest is registered after ``_pytest.skipping``'s, so it is the outer
    one: what ``yield`` returns is the report after pytest's xfail handling
    has rewritten it, and a verdict set on it is final. The order matters
    when an xfail-marked item's cleanup raises and it leaks, and
    ``tests/unit/test_conformance_frame_protocol.py`` pins that case.

    Not guarded by ``suppress``. An emitter that failed quietly would leave a
    run looking measured while it recorded nothing, which is worse than the
    loud INTERNALERROR a raise here produces.
    """
    report = yield
    deliver_frame_verdict(item, report, call)
    record_phase(item, report, _cell_under_test(item), current_venue())
    return report


def pytest_sessionfinish(session, exitstatus):
    """Write the domain-exclusion records this process earned.

    At session finish because the gate is "a contract this process actually
    ran": an exclusion record says *this run exercised contract C and cell X
    was outside its domain*, and only the completed run knows the first half.
    See ``tests/conformance/_observation.py`` for why the excluded cells
    cannot be recovered from any report hook.

    Then removes the containers this process started for the container
    cells (``tests/conformance/_container_cells.py``); it starts none, and
    removes none, unless an item opened one.
    """
    try:
        write_domain_exclusions(session.config, current_venue())
    finally:
        _container_cells.remove_started()


@pytest.fixture
def resolved_cell(request: pytest.FixtureRequest) -> ResolvedCell:
    """One drawn cell of the selected venue's space, per test.

    Parametrized indirectly by :func:`pytest_generate_tests` above, which is
    where the draw and the ids live. Reproduce a failing cell with the
    ``--randomly-seed=N`` this run printed in its header;
    ``OTTO_CONFORMANCE_CELLS=all`` widens any run back to the whole space.

    Hands back the ``ResolvedCell``, not an open host: opening is an async
    context manager the test enters itself, so a contract that wants to observe
    the host both during and after a failure (the timeout contract does) can
    keep the session in scope for exactly as long as it needs.
    """
    return request.param


@pytest.fixture
def note_observable(request: pytest.FixtureRequest) -> "Callable[[str], None]":
    """Let a CONTRACT say which observable this cell actually gave it.

    A thin adapter over ``tests/conformance/_observable.py``'s function of the
    same name, so a contract body reads ``note_observable("...")`` rather than
    threading ``request`` through itself.

    WHY A CONTRACT WOULD NEED THIS AT ALL, when it already declares an
    observable on its ``@pytest.mark.observable`` marker: the marker is a
    template rendered against the cell's vocabulary, and a template cannot
    express a branch the CELL decides at run time. ``put(mode=...)`` is read
    back with ``stat -c %a`` where the backend carries a permission model and
    is a pre-flight REFUSAL where it does not; the framing contract can assert
    exact equality only where the tester chose the output. Those are different
    observables, not two spellings of one, and only the running test knows
    which it got.

    THIS DOES NOT MAKE A RECORD FABRICABLE. The OUTCOME still comes from
    pytest's own report at teardown -- nothing written through here can turn a
    failure into a pass. What a body supplies is the DESCRIPTION of what it
    watched, which is the one thing only the body knows.
    """
    return partial(_note_observable, request)


@pytest.fixture
def transfer_work(tmp_path: Path) -> Iterator[Path]:
    """One local directory for everything a transfer contract's item or control writes,
    removed after it, strictly (:func:`~tests.conformance._transferred.local_work`)."""
    yield from local_work(tmp_path)


@pytest.fixture
def remote_scratch(resolved_cell: ResolvedCell, tmp_path: Path) -> Path:
    """A directory ON THIS CELL'S HOST that the test may transfer into.

    The venue answers, not the contract, and that is the whole point: the
    hermetic venue's far side IS the runner, so its answer is a directory
    under this test's own ``tmp_path``; the bed venue's far side is a device
    across a hop, so its answer is a path otto resolved from the host's
    declared filesystem. A contract that spelled either one itself would be
    right in one venue and wrong in the other -- which is the bug this
    fixture replaces, a runner ``tmp_path`` handed to ``scp`` as a remote
    directory on every bed cell.

    Raises rather than returning a fallback for a cell that has nowhere to
    put a file. That cell should never reach here: a contract needing a
    remote directory declares that domain (``applicable_cell``) and is not
    parametrized over it at all, so arriving here means the domain and the
    fixture disagree -- and a fallback would silently transfer into a
    runner path again.
    """
    if resolved_cell.remote_scratch is None:
        raise RuntimeError(
            f"{cell_label(resolved_cell)} has nowhere on its host to put a file, so this "
            f"contract must declare an applicable domain (`applicable_cell`) that excludes "
            f"it rather than asking for a remote directory it does not have"
        )
    return resolved_cell.remote_scratch(tmp_path)
