"""Start the module guests on a bed, once per run, and wait until both are ready; settle them.

``make module-guests`` runs ``python -m scripts.bed.module_guests start --lab FILE [--labs L]
--pid PID``: exit 0 when both guests (``ubumod1`` behind ``test1`` and
``ubumod2`` behind ``test2``) are ready, 1 with the reason when not.

``make quick`` adds ``--if-selected EXPR`` and its classifier (``--unless-all-under DIR -- PATHS``):
a run that takes no lease starts nothing, and one that does starts the guests only when a
collection of PATHS under ``bed_modules and (EXPR)`` selects a test (:func:`selects_a_module_test`);
either way the line says so and the exit is 0.

A guest's unit, enabled or not, is provisioned by the Vagrantfile. An enabled unit is a runner's:
it starts with the bed, and this command only checks it. One that is not enabled is on demand: this
command starts it, and notes on the bed's lease which start of each guest it made or found
(systemd's ``InvocationID``, :func:`scripts.bed_lease.record_module_guests`). A guest noted and
since stopped, or in another start, ended during the run: it is never started again, since a fresh
guest would hide that a test ran against one that died. A second session of the same run (nox,
several Pythons) therefore finds the same starts or fails.

:func:`settle` is the bed reap's half: it judges each guest against the lease's notes (one that
ended during the run is *lost*) and stops the ones that are not enabled.

The way to a hop is ``scripts/lab_health.py``'s ssh with the lab's credentials, on every bed.
"What ready and failed mean" is :mod:`scripts.bed.ubuntu_ready`, which the runner's bring-up asks
too. This file imports neither the runner's bring-up, the guest files nor the image store: the
bed's reap imports it, and the gate's census follows imports.
"""

import argparse
import dataclasses
import os
import subprocess
import sys
from collections.abc import Callable, Collection, Sequence

from scripts import bed_lease
from scripts._lab_document import cell_hosts, resolve_labs
from scripts.bed import kernel_headers, ubuntu_ready
from scripts.bed.common import BedError
from scripts.bed.ubuntu_ready import STOPPED, OnHop
from scripts.lab_health import _ON_DEMAND_UNIT, _hop_index, _on_hop, on_demand
from scripts.render_chaos_guest_seed import UbuntuGuest
from scripts.render_chaos_guest_seed import module_guests as module_guest_rows

LAB = "modules"
"""The lab that holds the module guests and their hops: the view a lease must hold."""
WAIT_S = 600
"""The upper bound of the wait for both guests: twice the slowest boot measured."""
POLL_S = 2
"""How often the wait asks again."""
COLLECT_S = 600
"""The upper bound of the collection that says whether a run holds a module test."""
COLLECTION_ARGS = ("--collect-only", "-q", "--no-cov", "-n0")
"""What makes a collection only that: no coverage and no xdist. No `-p no:...`: a run's own
PYTEST_ADDOPTS (`--randomly-seed`, `--lf`) names options those plugins own, and a plugin the child
did not load refuses them. The leg's last-failed list is not changed by a collection; the child
only rewrites pytest-randomly's seed in the cache."""
MODULE_MARK = "bed_modules"
"""The mark of a test that loads a kernel module on a host (``tests/_fixtures/bed_parts.py``)."""
NO_COLLECTION = 5
"""The status pytest exits with when it collected nothing."""
CONSOLE_LINES = 25
"""How much of a console a failure or a time-out prints."""
JOURNAL_LINES = 15
"""How much of the unit's journal it prints after that."""
LEASE_CHANGED = (
    "the bed's lease changed while the guests were being started: it is no longer this run's"
)
NOT_HELD = 'the bed\'s lease is not held by this run: take it with make bed-lease PURPOSE="..."'
ACTIVE_COLUMN = 2
"""The column of ``systemctl list-units --plain`` that holds a unit's active state."""
RUNNING = ("active", "activating")
"""The states of a unit that is up or coming up: it is not started again, and it is waited for."""

HopWays = Callable[[str], OnHop]
"""The way to a hop by its host id."""


def reach(cell: bed_lease.Cell) -> HopWays:
    """Return the way to each hop of the module guests: ssh with the lab's credentials.

    Raises:
        BedError: (from the returned function) the lab has no such host.
    """
    hops = _hop_index(cell_hosts(cell.lab_file, [LAB]))

    def way(hop_id: str) -> OnHop:
        hop = hops.get(hop_id)
        if hop is None:
            raise BedError(f"{hop_id} is not a host of the lab {LAB} in {cell.lab_file}")
        return _on_hop(hop)

    return way


def _key(guest: UbuntuGuest) -> str:
    """Return the guest's name on the lease: ``hop/unit``."""
    return f"{guest.hop}/{guest.unit}"


def hold(cell: bed_lease.Cell, pid: int) -> bed_lease.Record:
    """Return the lease record of the run of *pid*, refusing one whose view lacks :data:`LAB`.

    The lease's own rule for a nested run decides it (:func:`scripts.bed_lease.refuse_wider_view`).
    *pid* is the holder or a descendant of it: the start's, and a test process's own.

    Raises:
        BedError: The lease is not this run's, or its view lacks the modules lab.
    """
    try:
        record = bed_lease.read_record(cell)
        if record is None or not bed_lease.is_run_member(record, pid):
            raise BedError(NOT_HELD)
        if cell.view is not None and not bed_lease.view_holds(cell.view, [LAB]):
            raise BedError(f"this run's bed has the labs {', '.join(cell.view)}, not {LAB}")
        bed_lease.refuse_wider_view(
            bed_lease.load_cell(cell.lab_file, cell.root, labs=[LAB]), record
        )
    except bed_lease.UsageError as exc:
        raise BedError(str(exc)) from exc
    return record


def _still_mine(cell: bed_lease.Cell, record: bed_lease.Record) -> bed_lease.Record:
    """Return the lease record on disk, refusing unless it is still the run of *record*."""
    try:
        now = bed_lease.read_record(cell)
    except bed_lease.UsageError as exc:
        raise BedError(str(exc)) from exc
    if now is None or not bed_lease.same_run(record, now):
        raise BedError(LEASE_CHANGED)
    return now


def _note(
    cell: bed_lease.Cell,
    record: bed_lease.Record,
    guest: UbuntuGuest,
    value: str,
    *,
    over_reservation: bool = False,
) -> None:
    """Note the start of *guest* on the lease: ``""`` for one asked, then the ``InvocationID``.

    A note that is an id is never replaced by another id; the lease decides it under its lock.
    The id of a start this run made (*over_reservation*) is written over its reservation only.

    Raises:
        BedError: The note is another id, the reservation is gone, or the lease is no longer this
            run's.
    """
    reserved = [_key(guest)] if over_reservation else []
    try:
        written = bed_lease.record_module_guests(
            cell, {_key(guest): value}, record, reserved=reserved
        )
    except bed_lease.ReservationGoneError as exc:
        raise BedError(
            f"{guest.element}: a reap ran meanwhile and dropped the reservation of its start; "
            f"the guest is running and nothing noted it: run make bed-reap to stop it"
        ) from exc
    except bed_lease.NoteReplacedError as exc:
        if exc.now == "":
            raise BedError(
                f"{guest.element}: a start of it was asked already (another command of this run "
                "is starting it): run make bed-reap if none is"
            ) from exc
        raise BedError(
            f"{guest.element} ended during this run: noted in the start {exc.noted}, "
            f"now in {exc.now}"
        ) from exc
    except bed_lease.UsageError as exc:
        raise BedError(str(exc)) from exc
    if not written:
        raise BedError(LEASE_CHANGED)


def is_up(active_state: str) -> bool:
    """Say whether a unit in *active_state* still holds its guest's memory: anything not stopped.

    A unit that is ``deactivating`` (a stop that has not taken) still has its QEMU.
    """
    return active_state not in STOPPED


def _refuse_old_kernel_guests(ons: "dict[str, OnHop]") -> None:
    """Refuse while an old-kernel guest (``kmodcov-guest@*``) is not stopped on a hop."""
    for hop, on in ons.items():
        listed = on(
            [
                "systemctl",
                "list-units",
                "--all",
                "--plain",
                "--no-legend",
                _ON_DEMAND_UNIT.format("*"),
            ]
        )
        if listed.returncode != 0:
            raise BedError(f"the units of the old-kernel guests could not be read in {hop}")
        rows = [line.split() for line in listed.stdout.splitlines() if line.split()]
        running = [row[0] for row in rows if len(row) <= ACTIVE_COLUMN or is_up(row[ACTIVE_COLUMN])]
        if running:
            stops = "; ".join(f"ssh {hop} sudo -n systemctl stop {unit}" for unit in running)
            raise BedError(
                f"{', '.join(running)} runs in {hop}: the module guests never run beside an "
                f"old-kernel guest; stop it with: {stops}"
            )


def running(cell: bed_lease.Cell, hops: "Collection[str]") -> "list[str]":
    """Return the units of the module guests behind *hops* that are not stopped.

    The one question an old-kernel guest asks before it starts (the two kinds never run side by
    side: :func:`_refuse_old_kernel_guests` is the same rule from the other side). Only the hops
    named are asked: the rule is about the memory of the machine that runs both, so another hop's
    silence is not this guest's failure. A unit that is coming up or going down counts
    (:func:`is_up`). A hop asked that does not answer is an error, never "nothing runs".

    Raises:
        BedError: A hop asked, or its unit, cannot be read (the message names the hop).
    """
    ways = reach(cell)
    up: "list[str]" = []
    for guest in module_guest_rows():
        if guest.hop not in hops:
            continue
        state, error = ubuntu_ready.unit_state(ways(guest.hop), guest.unit, guest.hop)
        if error:
            raise BedError(error)
        if is_up(state.get("ActiveState", "")):
            up.append(guest.unit)
    return up


def _judge(guest: UbuntuGuest, state: "dict[str, str]", noted: "str | None") -> "tuple[str, bool]":
    """Return ``(problem, to_start)`` for a guest whose unit is in *state*.

    *noted* is the start the lease holds of it. A problem is a sentence that ends the command; a
    guest with none is started when ``to_start``, and otherwise only checked.
    """
    if state.get("LoadState") != "loaded":
        missing = (
            f"{guest.element}: {guest.unit} is not installed in {guest.hop}: run "
            f"vagrant provision {guest.hop} --provision-with module-guest"
        )
        return missing, False
    if noted == "":
        return (
            f"{guest.element} was started by this run and did not come up: "
            "make bed-reap clears the note"
        ), False
    up = state.get("ActiveState") in RUNNING
    if noted is not None and (not up or state.get("InvocationID") != noted):
        ended = (
            f"{guest.element} ended during this run: its unit is {state.get('ActiveState')} "
            f"(start {state.get('InvocationID') or 'none'}, noted {noted})"
        )
        return ended, False
    if up:
        return "", False
    if not on_demand(state.get("UnitFileState", "")):
        return f"{guest.element} is down: its unit is enabled and {state.get('ActiveState')}", False
    return "", True


def _journal_command(guest: UbuntuGuest) -> "list[str]":
    """Return the command that prints the end of the unit's journal, on its hop.

    A QEMU that refuses to start (a file it lacks, an argument it does not know, no TAP) says so
    there and writes no console.
    """
    return ["sudo", "-n", "journalctl", "--no-pager", "-n", str(JOURNAL_LINES), "-u", guest.unit]


def start(cell: bed_lease.Cell, pid: int) -> None:
    """Start the module guests that are not up and wait until both are ready.

    *pid* is the run that must hold the lease: the holder or a descendant of it.

    Raises:
        BedError: The lease is not this run's or its view lacks the modules lab; the headers
            cannot be made; an old-kernel guest runs; a unit does not exist, is enabled and down,
            or ended during the run (nothing is started then); a guest fails or is not ready in
            :data:`WAIT_S` s (the message holds the last :data:`CONSOLE_LINES` lines of the
            console and the end of the unit's journal).
    """
    record = hold(cell, pid)
    kernel_headers.ensure()
    record = _still_mine(cell, record)
    notes = record.module_guests or {}
    rows = module_guest_rows()
    ways = reach(cell)
    ons = {guest.hop: ways(guest.hop) for guest in rows}
    _refuse_old_kernel_guests(ons)

    def tails(group: "Sequence[UbuntuGuest]") -> str:
        said = []
        for guest in group:
            on = ons[guest.hop]
            said.append(on(ubuntu_ready.console_command(guest, CONSOLE_LINES)).stdout)
            said.append(f"== the journal of {guest.unit} in {guest.hop}")
            said.append(on(_journal_command(guest)).stdout)
        return "\n".join(said)

    problems: "list[str]" = []
    to_start: "list[UbuntuGuest]" = []
    up_unnoted: "list[tuple[UbuntuGuest, str]]" = []
    for guest in rows:
        state, error = ubuntu_ready.unit_state(ons[guest.hop], guest.unit, guest.hop)
        if error:
            raise BedError(error)
        noted = notes.get(_key(guest))
        problem, wanted = _judge(guest, state, noted)
        if problem:
            problems.append(problem)
        elif wanted:
            to_start.append(guest)
        elif noted is None:
            up_unnoted.append((guest, state.get("InvocationID", "")))
    if problems:
        raise BedError("\n".join(problems))

    for guest, invocation in up_unnoted:  # a start found is noted before any is made
        if not invocation:
            raise BedError(f"{guest.unit} in {guest.hop} is up and has no InvocationID")
        _note(cell, record, guest, invocation)
    for guest in to_start:  # one guest at a time: noted asked, started, read, noted with its id
        _note(cell, record, guest, "")
        started = ons[guest.hop](["sudo", "-n", "systemctl", "start", guest.unit])
        state, error = ubuntu_ready.unit_state(ons[guest.hop], guest.unit, guest.hop)
        invocation = state.get("InvocationID", "")
        if invocation:
            _note(cell, record, guest, invocation, over_reservation=True)
        why = ""
        if started.returncode != 0:
            why = (
                f"sudo -n systemctl start {guest.unit} failed in {guest.hop} (status "
                f"{started.returncode}): {started.stdout} {started.stderr}".rstrip()
            )
        elif error:
            why = error
        elif not invocation:
            why = f"{guest.unit} in {guest.hop} has no InvocationID after its start"
        if why:
            raise BedError(f"{guest.element} (in {guest.hop}): {why}\n{tails([guest])}")

    ubuntu_ready.wait_ready(
        rows,
        ready=lambda guest, errors: ubuntu_ready.ready(ons[guest.hop], guest, errors),
        failure=lambda guest, errors: ubuntu_ready.failure(ons[guest.hop], guest, errors),
        label=lambda guest: f"{guest.element} (in {guest.hop})",
        tails=tails,
        timeout_s=WAIT_S,
        poll_s=POLL_S,
    )


@dataclasses.dataclass
class Unread:
    """A module guest whose unit could not be read: its hop did not answer."""

    guest: UbuntuGuest
    why: str
    noted: bool
    """The lease holds a start of it: the run cannot tell whether it ended, so a reap fails."""


@dataclasses.dataclass
class Settled:
    """What :func:`settle` found of the module guests of one view."""

    lost: "list[UbuntuGuest]" = dataclasses.field(default_factory=list)
    """Guests the lease has a start of that ended during the run."""
    why: "dict[str, str]" = dataclasses.field(default_factory=dict)
    """For a lost guest (by element) that the console condemned: the console's line."""
    stopped: "list[UbuntuGuest]" = dataclasses.field(default_factory=list)
    """Guests that were up and not enabled, and that were stopped."""
    down: "list[UbuntuGuest]" = dataclasses.field(default_factory=list)
    """Guests whose unit is not running and is on demand or not installed: nothing to reap."""
    unread: "list[Unread]" = dataclasses.field(default_factory=list)
    not_stopped: "list[tuple[UbuntuGuest, str]]" = dataclasses.field(default_factory=list)
    """Guests whose stop did not take (or whose read-back was not answered), and why."""
    lease_changed: bool = False
    """The lease stopped being this run's: the settling ended there, what was found is kept."""

    def failures(self) -> "list[str]":
        """Return what makes the settling a failure besides a lost guest, one line each."""
        lines = [
            f"module guest {guest.element} on {guest.hop} was not stopped: {why}"
            for guest, why in self.not_stopped
        ]
        if self.lease_changed:
            lines.append("module guests: the lease is no longer this run's; none settled after")
        lines += [
            f"module guest {u.guest.element} on {u.guest.hop} not read: {u.why}"
            for u in self.unread
        ]
        return lines


def lost_line(guest: UbuntuGuest, why: str = "") -> str:
    """Return the one text that names a module guest whose start ended during the run."""
    line = f"module guest {guest.element} on {guest.hop} ended DURING THIS RUN"
    return f"{line}: {why}" if why else line


def _lost(state: "dict[str, str]", noted: "str | None") -> bool:
    """Say whether the start noted of a guest ended.

    It did when the unit is not active or is in another start (a unit that is really gone reads
    ``inactive``; one whose file is gone or masked but that still runs is not lost).

    *noted* is ``None`` (no start was asked), ``""`` (one was asked and its outcome never read:
    no test ran in the guest, so there is nothing to lose) or an ``InvocationID``.
    """
    if noted is None or noted == "":
        return False
    return state.get("ActiveState") != "active" or state.get("InvocationID") != noted


def _stop(on: OnHop, guest: UbuntuGuest) -> str:
    """Stop *guest*'s unit and read it back; return why it did not stop, or ``""``."""
    stopping = on(["sudo", "-n", "systemctl", "stop", guest.unit])
    state, error = ubuntu_ready.unit_state(on, guest.unit, guest.hop)
    if not error and state.get("ActiveState") in STOPPED:
        return ""
    why = f"{guest.unit} in {guest.hop} is {state.get('ActiveState', 'unknown')} after its stop"
    if stopping.returncode != 0:
        why += f" (status {stopping.returncode}): {stopping.stdout} {stopping.stderr}".rstrip()
    return f"{why}: {error}" if error else why


def _labs_of(cell: bed_lease.Cell) -> "list[str]":
    """Return the labs the view of *cell* has: its own, or the whole bed's when it names none.

    Read from the lab file each time: a cell loaded without its resources carries no labs, and a
    lab file need not have the modules lab at all.

    Raises:
        BedError: The lab file cannot be read, or the view names a lab it does not have.
    """
    try:
        return resolve_labs(cell.lab_file, cell.view)
    except Exception as exc:  # any refusal of the lab file is named, as the lease does
        raise BedError(f"cannot read {cell.lab_file}: {exc}") from exc


def settle(
    cell: bed_lease.Cell,
    stop: bool = True,
    on_lost: "Callable[[UbuntuGuest, str], None] | None" = None,
    held: "bed_lease.Record | None" = None,
) -> Settled:
    """Judge the module guests of the view of *cell* against the lease's notes and stop them.

    Guest by guest, in this order: read its unit; when the lease has an id for it and the unit is
    not active, is in another start or no longer exists, or when its console says ``Kernel panic``
    (a guest that panicked can keep its process and its start), it is *lost* and *on_lost* is
    called at once with the guest and the console's line (or ""); with *stop*, its note is dropped
    (the reap's own record is the expected one); then a unit that is running and not enabled
    (:func:`scripts.lab_health.on_demand`) is stopped and read back. A stop that did not take is
    in :attr:`Settled.not_stopped` and never raised, so the other guest is still settled and what
    was found is kept. A guest whose hop did not answer keeps its note, and so does one whose
    console cannot be read. A lease that is no longer this run's ends the settling there; with
    *held* (the record the caller validated) the live record must be that run's before anything is
    read or written. A view without the lab :data:`LAB` looks at none.

    Raises:
        BedError: The lease or the lab file cannot be read.
    """
    settled = Settled()
    try:
        record = bed_lease.read_record(cell)
    except bed_lease.UsageError as exc:
        raise BedError(str(exc)) from exc
    if LAB not in _labs_of(cell):
        return settled
    if held is not None and not bed_lease.same_run(held, record):
        settled.lease_changed = True
        return settled
    if record is None:
        return settled
    notes = record.module_guests or {}
    expected = held or record
    ways = reach(cell)
    for guest in module_guest_rows():
        key = _key(guest)
        noted = notes.get(key)
        on = ways(guest.hop)
        # The console first, the unit after it: a QEMU that ends between the two is then judged
        # by the unit as it is, never by the state it had before.
        panic = ""
        console_errors: "list[str]" = []
        if noted:
            panic = ubuntu_ready.panic_line(on, guest, console_errors)
        state, error = ubuntu_ready.unit_state(on, guest.unit, guest.hop)
        if error:
            settled.unread.append(Unread(guest, error, noted is not None))
            continue
        if console_errors and not _lost(state, noted):
            settled.unread.append(Unread(guest, console_errors[0], True))
            continue
        if panic or _lost(state, noted):
            settled.lost.append(guest)
            if panic:
                settled.why[guest.element] = panic
            if on_lost is not None:
                on_lost(guest, panic)
        if stop:
            try:
                written = bed_lease.record_module_guests(cell, {}, expected, drop=[key])
            except bed_lease.UsageError:
                written = False
            if not written:
                settled.lease_changed = True
                return settled
        if state.get("ActiveState") not in STOPPED and on_demand(state.get("UnitFileState", "")):
            if not stop:
                continue
            why = _stop(on, guest)
            if why:
                settled.not_stopped.append((guest, why))
                continue
            settled.stopped.append(guest)
        gone = state.get("ActiveState") in STOPPED or guest in settled.stopped
        if gone and on_demand(state.get("UnitFileState", "")):
            settled.down.append(guest)
    return settled


def leave(cell: bed_lease.Cell, pid: int) -> None:
    """End the use of the module guests by the test process *pid*: settle them and stop them.

    For a process that holds the lease and is done loading modules while old-kernel guests are
    still to come: :func:`settle` with its stop, so a guest on demand is down and one enabled (a
    runner's) stays up. A guest that ended during the run, a stop that did not take, a hop that
    did not answer and a lease that changed are errors, all of them in one message.

    Raises:
        BedError: The lease is not this run's, or the settling found anything to report.
    """
    record = hold(cell, pid)
    settled = settle(cell, True, held=record)
    lines = [lost_line(guest, settled.why.get(guest.element, "")) for guest in settled.lost]
    lines += settled.failures()
    if lines:
        raise BedError("\n".join(lines))


def selects_a_module_test(expression: str, paths: "Sequence[str]") -> bool:
    """Whether a run of *paths* under the marker expression *expression* holds a module test.

    One collection in a child pytest of the run's own environment (``--collect-only``: no test,
    no fixture and no bed is touched, and the conftest files' session hooks only compute).

    Raises:
        BedError: The collection failed or did not finish in :data:`COLLECT_S` s.
    """
    argv = [
        sys.executable,
        "-m",
        "pytest",
        *COLLECTION_ARGS,
        "-m",
        f"{MODULE_MARK} and ({expression})",
        *paths,
    ]
    try:
        done = subprocess.run(  # noqa: S603 -- the running interpreter's own pytest
            argv,
            env=dict(os.environ),
            capture_output=True,
            text=True,
            timeout=COLLECT_S,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise BedError(
            f"the collection of {' '.join(paths)} did not finish in {COLLECT_S} s"
        ) from exc
    if done.returncode not in (0, NO_COLLECTION):
        raise BedError(
            f"the collection of {' '.join(paths)} failed (exit {done.returncode}):\n"
            f"{done.stdout[-2000:]}{done.stderr[-2000:]}"
        )
    return done.returncode == 0


def main(argv: "Sequence[str] | None" = None) -> int:
    """Run the command line; return its exit status (0 ready, 1 not, with the reason on stderr)."""
    parser = argparse.ArgumentParser(prog="module_guests", description=__doc__.split("\n")[0])
    verbs = parser.add_subparsers(dest="verb", required=True)
    starting = verbs.add_parser("start", help="start the guests and wait for them")
    bed_lease.add_cell_arguments(starting)
    bed_lease.add_run_arguments(
        starting, skip_help="start nothing when every PATH after `--` is under DIR"
    )
    starting.add_argument(
        "--if-selected",
        metavar="EXPR",
        help="start the guests only when the run of PATHS under the marker expression EXPR "
        "holds a module test (make quick)",
    )
    args = parser.parse_args(argv)
    try:
        if bed_lease.classifier_says_skip(args):
            print("module_guests: the run takes no bed: no guest is started")
            return 0
        if args.if_selected is not None and not selects_a_module_test(args.if_selected, args.paths):
            print("module_guests: no module test is selected: no guest is started")
            return 0
        cell = bed_lease.load_cell(args.lab, bed_lease.root_from(args.root), resources=False)
        start(dataclasses.replace(cell, view=args.labs), args.pid)
    except (BedError, bed_lease.UsageError) as exc:
        print(f"module_guests: {exc}", file=sys.stderr)
        return 1
    print("module_guests: both module guests are ready")
    return 0


if __name__ == "__main__":
    sys.exit(main())
