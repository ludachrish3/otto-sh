"""Start the module guests on a bed, once per run, and wait until both are ready.

``make module-guests`` runs ``python -m scripts.bed.module_guests start --lab FILE [--labs L]
--pid PID [--headers-from DIR]``: exit 0 when both guests (``ubumod1`` behind ``test1`` and
``ubumod2`` behind ``test2``) are ready, 1 with the reason when not.

A guest's unit, enabled or not, is provisioned by the Vagrantfile. An enabled unit is a runner's:
it starts with the bed, and this command only checks it. One that is not enabled is on demand: this
command starts it, and notes on the bed's lease which start of each guest it made or found
(systemd's ``InvocationID``, :func:`scripts.bed_lease.record_module_guests`). A guest noted and
since stopped, or in another start, ended during the run: it is never started again, since a fresh
guest would hide that a test ran against one that died. A second session of the same run (nox,
several Pythons) therefore finds the same starts or fails.

The way to a hop is ``scripts/lab_health.py``'s ssh with the lab's credentials, on every bed.
"What ready and failed mean" is :mod:`scripts.bed.ubuntu_ready`, which the runner's bring-up asks
too. This file imports neither the runner's bring-up, the guest files nor the image store: the
bed's reap imports it, and the gate's census follows imports.
"""

import argparse
import dataclasses
import shlex
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from scripts import bed_lease
from scripts._lab_document import cell_hosts
from scripts.bed import kernel_headers, ubuntu_ready
from scripts.bed.common import BedError
from scripts.bed.ubuntu_ready import Answer, OnHop
from scripts.lab_health import _ON_DEMAND_UNIT, _hop_index, _run_ssh, _ssh_user_pass
from scripts.render_chaos_guest_seed import UbuntuGuest
from scripts.render_chaos_guest_seed import module_guests as module_guest_rows

LAB = "modules"
"""The lab that holds the module guests and their hops: the view a lease must hold."""
WAIT_S = 600
"""The upper bound of the wait for both guests: twice the slowest boot measured."""
POLL_S = 2
"""How often the wait asks again."""
CONSOLE_LINES = 25
"""How much of a console a failure or a time-out prints."""
LEASE_CHANGED = (
    "the bed's lease changed while the guests were being started: it is no longer this run's"
)
NOT_HELD = 'the bed\'s lease is not held by this run: take it with make bed-lease PURPOSE="..."'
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
        user, password = _ssh_user_pass(hop["creds"])

        def on(argv: Sequence[str]) -> Answer:
            status, out, err = _run_ssh(hop["ip"], user, password, shlex.join(argv))
            return Answer(status, out, err)

        return on

    return way


def _key(guest: UbuntuGuest) -> str:
    """Return the guest's name on the lease: ``hop/unit``."""
    return f"{guest.hop}/{guest.unit}"


def _hold(cell: bed_lease.Cell, pid: int) -> bed_lease.Record:
    """Return the lease record of the run of *pid*, refusing one whose view lacks :data:`LAB`.

    The lease's own rule for a nested run decides it (:func:`scripts.bed_lease.refuse_wider_view`).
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


def _still_mine(cell: bed_lease.Cell, record: bed_lease.Record) -> None:
    """Refuse unless the lease on disk is still the run of *record*."""
    try:
        now = bed_lease.read_record(cell)
    except bed_lease.UsageError as exc:
        raise BedError(str(exc)) from exc
    if not bed_lease.same_run(record, now):
        raise BedError(LEASE_CHANGED)


def _note(cell: bed_lease.Cell, record: bed_lease.Record, guest: UbuntuGuest, value: str) -> None:
    """Note the start of *guest* on the lease: ``""`` for one asked, then the ``InvocationID``.

    A note that is an id is never replaced by another id.

    Raises:
        BedError: The note is another id, or the lease is no longer this run's.
    """
    try:
        now = bed_lease.read_record(cell)
    except bed_lease.UsageError as exc:
        raise BedError(str(exc)) from exc
    old = ((now.module_guests if now is not None else None) or {}).get(_key(guest))
    if old and old != value:
        raise BedError(
            f"{guest.element} ended during this run: noted in the start {old}, now in {value}"
        )
    if not bed_lease.record_module_guests(cell, {_key(guest): value}, record):
        raise BedError(LEASE_CHANGED)


def _refuse_old_kernel_guests(ons: "dict[str, OnHop]") -> None:
    """Refuse while an old-kernel guest (``kmodcov-guest@*``) is up or coming up on a hop."""
    for hop, on in ons.items():
        listed = on(
            [
                "systemctl",
                "list-units",
                "--plain",
                "--no-legend",
                f"--state={','.join(RUNNING)}",
                _ON_DEMAND_UNIT.format("*"),
            ]
        )
        if listed.returncode != 0:
            raise BedError(f"the units of the old-kernel guests could not be read in {hop}")
        running = [line.split()[0] for line in listed.stdout.splitlines() if line.split()]
        if running:
            stops = "; ".join(f"ssh {hop} sudo -n systemctl stop {unit}" for unit in running)
            raise BedError(
                f"{', '.join(running)} runs in {hop}: the module guests never run beside an "
                f"old-kernel guest; stop it with: {stops}"
            )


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
        return f"{guest.element} was started by this run and did not come up", False
    up = state.get("ActiveState") in RUNNING
    if noted is not None and (not up or state.get("InvocationID") != noted):
        ended = (
            f"{guest.element} ended during this run: its unit is {state.get('ActiveState')} "
            f"(start {state.get('InvocationID') or 'none'}, noted {noted})"
        )
        return ended, False
    if up:
        return "", False
    if state.get("UnitFileState", "").startswith("enabled"):
        return f"{guest.element} is down: its unit is enabled and {state.get('ActiveState')}", False
    return "", True


def start(cell: bed_lease.Cell, pid: int, *, headers_from: "Path | None" = None) -> None:
    """Start the module guests that are not up and wait until both are ready.

    *pid* is the run that must hold the lease: the holder or a descendant of it.

    Raises:
        BedError: The lease is not this run's or its view lacks the modules lab; the headers
            cannot be made; an old-kernel guest runs; a unit does not exist, is enabled and down,
            or ended during the run (nothing is started then); a guest fails or is not ready in
            :data:`WAIT_S` s (the message holds the last :data:`CONSOLE_LINES` lines of the
            console).
    """
    record = _hold(cell, pid)
    kernel_headers.ensure(headers_from)
    _still_mine(cell, record)
    rows = module_guest_rows()
    ways = reach(cell)
    ons = {guest.hop: ways(guest.hop) for guest in rows}
    _refuse_old_kernel_guests(ons)
    held = bed_lease.read_record(cell)
    notes = (held.module_guests if held is not None else None) or {}

    def tails(group: "Sequence[UbuntuGuest]") -> str:
        return "\n".join(
            ons[guest.hop](ubuntu_ready.console_command(guest, CONSOLE_LINES)).stdout
            for guest in group
        )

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

    _still_mine(cell, record)
    for guest, invocation in up_unnoted:  # a start found is noted before any is made
        if not invocation:
            raise BedError(f"{guest.unit} in {guest.hop} is up and has no InvocationID")
        _note(cell, record, guest, invocation)
    for guest in to_start:  # one guest at a time: noted asked, started, read, noted with its id
        _note(cell, record, guest, "")
        started = ons[guest.hop](["sudo", "systemctl", "start", guest.unit])
        state, error = ubuntu_ready.unit_state(ons[guest.hop], guest.unit, guest.hop)
        invocation = state.get("InvocationID", "")
        if invocation:
            _note(cell, record, guest, invocation)
        why = ""
        if started.returncode != 0:
            why = (
                f"sudo systemctl start {guest.unit} failed in {guest.hop} (status "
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


def main(argv: "Sequence[str] | None" = None) -> int:
    """Run the command line; return its exit status (0 ready, 1 not, with the reason on stderr)."""
    parser = argparse.ArgumentParser(prog="module_guests", description=__doc__.split("\n")[0])
    verbs = parser.add_subparsers(dest="verb", required=True)
    starting = verbs.add_parser("start", help="start the guests and wait for them")
    bed_lease.add_cell_arguments(starting)
    starting.add_argument("--pid", type=int, required=True, help="the run's pid (the lane's make)")
    starting.add_argument(
        "--headers-from", type=Path, help="a directory with the headers' packages"
    )
    args = parser.parse_args(argv)
    try:
        cell = bed_lease.load_cell(args.lab, bed_lease.root_from(args.root), resources=False)
        start(dataclasses.replace(cell, view=args.labs), args.pid, headers_from=args.headers_from)
    except (BedError, bed_lease.UsageError) as exc:
        print(f"module_guests: {exc}", file=sys.stderr)
        return 1
    print("module_guests: both module guests are ready")
    return 0


if __name__ == "__main__":
    sys.exit(main())
