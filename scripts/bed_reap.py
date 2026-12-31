#!/usr/bin/env python3
"""The bed reap: remove what a run left on the bed, under the lease, by hand or at a lane's edges.

Every bed lane runs this after its acquire and before its release (the quick
reap); ``make bed-reap`` runs everything (``--full``) and is what the docs name
after a killed or interrupted run. The spec is
docs/superpowers/specs/2026-11-01-bed-lease-design.md ("Decisions: the reap").

``uv run python scripts/bed_reap.py --lab <lab file> [--labs a,b] --pid PID
[--unless-all-under DIR -- PATHS...] [--full] [--restart-qemu] [--guests-only]``

``--labs`` names the labs the run's bed has (its view, the lease's: see
:func:`scripts._lab_document.resolve_labs`). Every step below then reads only
that view's hosts, and the embedded coverage product is rebuilt only for a view
that holds ``embedded``. Without it the whole bed is reaped, as before.
``--guests-only`` takes no ``--labs``: it reads the view from the lease record
the run holds.

In order, printing one line per thing removed and ``bed-reap: clean`` when
there was nothing:

0. Under the lease, after a drain: the lease is acquired for *PID*'s run
   (re-entrant inside a lane's ``make``). A lease another live run holds is a
   refusal before any probe; so are this run's own survivors past the drain.
0b. The module guests (:func:`scripts.bed.module_guests.settle`): one the lease has a start of
   that is no longer running in it ended DURING THE RUN (exit 3, as a restarted guest); one whose
   unit is not enabled is stopped and read back, its note dropped before the stop. A guest on demand
   that is not running is left out of the hosts below; an enabled one that is dead stays, and
   fails there.
1. The unix bed hosts, direct or behind a hop (the chaos guest, whose sshd is
   awaited first: a guest interrupted mid-reboot is booting, not gone), each
   over a fresh connection, snapshotted by the hygiene oracle: the
   otto-tunnel daemons it lists (by id), otto-check echoes (with ``otto
   tunnel check``'s confirmed kill), otto-impair timers, otto-placed
   qdiscs (a netem root with otto's handle or a guarded tree anywhere, a
   netem root without the handle only on a netdev a declared link places
   on), the ``ifb`` devices and redirects otto made to impair what an
   interface receives, nc listeners and ``/tmp/otto*``
   staging entries are removed through otto's own removers.
   An unresolved end prints ``unresolved, left to the qdisc sweep`` when
   every affected host was swept. Otherwise ``unresolved, on a host this
   reap does not sweep`` names the gap and the failure stands.
2. Docker, on the cell's container parents, under each host's own pool lease:
   orphan stacks, e2e-labelled images and expired otto scan snapshots.
3. The embedded coverage product, local to this machine: a declared build
   whose directory exists without its artifact is rebuilt (a cut ``west build``
   left it); a directory that does not exist was never started and is left alone.
4. The consoles that log in (``lab_health.reset_logged_in_consoles``): each
   left logged in is reset to its login prompt, and one that cannot be is a
   failure. With ``--full`` that reset is ``make console-logout``'s own, which
   adds the whole-bed health report, Zephyr consoles included; it runs after
   ``make qemu-restart`` with ``--restart-qemu``, so a wedged guest is
   restarted before its console is judged, re-entering this run's lease.
5. The guest units (``lab_health.guest_unit_restarts``): a guest that crashed
   is restarted by its systemd unit and answers every later probe as healthy,
   so the reap reads each unit's restart count and prints a ``guest unit``
   line for one that rose since this run's last look, with the last crash
   lines of its journal; the run's first look prints the units that had
   restarted before it. The counts are kept on the lease record. A unit
   restarted DURING THE RUN fails the lane (exit 3): its tests ran against a
   guest that crashed under them, whatever they reported. The bed itself is
   clean then, so the lease this run holds is released before the exit (the
   lane's recipe stops at the failing reap, before its own release). Restarts
   from before the run, and a hop that could not be read, are lines only.
6. The after-snapshot of every host, taken last: its residual dirt is the
   verdict, printed, and exit 1 if anything remains, any host was unreachable
   or any step failed.

``--guests-only`` does step 5 and the judging of 0b alone (nothing is stopped or cleared), for a
run that holds the lease, and always exits 0: a lane that fails runs it before its release
(the Makefile's ``bed_fail``), so a lane that is already red names the guest that restarted
under it.

Nothing here names a host, an IP or a lab path: a different ``--lab`` reaps a
different cell. Exit 0 clean, 1 refused or still dirty, 2 usage, 3 clean but a
guest unit was restarted, or a module guest ended, during the run.
"""

import argparse
import asyncio
import contextlib
import copy
import fnmatch
import os
import shutil
import sys
from collections.abc import Callable, Collection
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
from scripts import bed_lease  # noqa: E402
from scripts.bed import module_guests  # noqa: E402
from scripts.bed_lease import (  # noqa: E402
    DEFAULT_DRAIN_S,
    DRAIN_ENV,
    EXIT_USAGE,
    Cell,
    UsageError,
    add_cell_arguments,
    add_run_arguments,
    classifier_says_skip,
    require_pid,
    root_from,
    seconds_from_env,
)
from scripts.lab_health import (  # noqa: E402
    _hop_index,
    _load_hosts,
    console_recovery,
    direct_ssh_host_ids,
    guest_unit_restarts,
    guest_unit_selection,
    hopped_ssh_host_ids,
    reset_logged_in_consoles,
    wait_for_hopped_ssh,
)

if TYPE_CHECKING:
    from tests._fixtures.bed_hygiene import HygieneSnapshot

PRODUCT_DIR = REPO_ROOT / "tests" / "project3" / "product"
CONSOLE_TARGETS = {False: ["console-logout"], True: ["qemu-restart", "LOGOUT_CONSOLES=1"]}
"""The console step's ``make`` arguments, by ``restart_qemu``: the Makefile's own targets,
so the lines live there. The restart resets the consoles in the same run, after the
guests are back: a console left logged in is reset before the report judges it."""
EXIT_DIRTY = 1
EXIT_GUEST_RESTARTED = 3
"""A clean bed on which systemd restarted a guest unit during the run: the lane fails."""
PURPOSE = "bed-reap"


# --- what the reap calls (module names, so a test injects doubles) --------------


def _hygiene() -> Any:
    from tests._fixtures import bed_hygiene

    return bed_hygiene


def _docker() -> Any:
    from tests._fixtures import docker_reap

    return docker_reap


def _builds() -> Any:
    if str(PRODUCT_DIR) not in sys.path:
        sys.path.insert(0, str(PRODUCT_DIR))
    import product_builds

    return product_builds


async def remove_tunnels(lab: Any, tunnel_ids: list[str]) -> list[str]:
    """Remove the tunnels *tunnel_ids* (the ones a bed host's scan named); survivors raised.

    By id through :func:`otto.tunnel.remove_tunnel`, never the owner-agnostic
    sweep: that one reaps every lab host, the dev VM's own ``local`` included.
    """
    from otto.tunnel import remove_tunnel

    removed: list[str] = []
    for tunnel_id in tunnel_ids:
        report = await remove_tunnel(lab, tunnel_id=tunnel_id)
        if report.survivors:
            raise RuntimeError(
                f"tunnel {tunnel_id}: processes survived removal: {report.survivors}"
            )
        removed.extend(report.removed_ids)
    return removed


async def kill_echoes(host: Any, pids: list[int]) -> None:
    """Kill the otto-check echoes *pids* on *host* with ``otto tunnel check``'s own confirmed kill.

    Survivors, or a ``ps`` that could not list after the kill, raise.
    """
    from otto.tunnel import _tunnel_echoes

    survivors = await _tunnel_echoes.kill_confirmed(host, pids)
    if survivors is None:
        raise RuntimeError("ps could not list processes after the otto-check echo kill")
    if survivors:
        raise RuntimeError(f"otto-check echoes survived their kill: {sorted(survivors)}")


async def cancel_timers(host: Any) -> int:
    """Cancel every otto expire-timer on *host*; the count."""
    from otto.link.sitecore import cancel_all_timers

    return await cancel_all_timers(host)


async def repair_links(lab: Any, swept: Collection[str]) -> list[str]:
    """Repair every declared link; the failures, if any (a skipped link is no failure).

    A link whose only miss is an end otto cannot place
    (``RepairAllReport.unresolved_hosts``, #1771) is no reap failure either, but only
    when every such end's host is in *swept*: a host this reap snapshotted,
    cleared on every netdev and judges again in its after-snapshot. Examples
    are a link derived from ``hop`` on a hub that declares several interfaces,
    or a guest whose route is ``lo``. The discounted entry is printed, never
    dropped. An unresolved end on any other host keeps its failure: nothing
    else would look at that host, so dropping it could report clean over a
    leftover impairment.
    """
    from otto.link import repair_all

    report = await repair_all(lab=lab)
    covered = frozenset(swept)
    discounted: set[str] = set()
    for failure, hosts in report.unresolved_hosts.items():
        if hosts and hosts <= covered:
            _say(f"unresolved, left to the qdisc sweep: {failure}")
            discounted.add(failure)
        else:
            unswept = ", ".join(sorted(hosts - covered)) or "unknown"
            _say(f"unresolved, on a host this reap does not sweep ({unswept}): {failure}")
    return [failure for failure in report.failures if failure not in discounted]


def link_netdevs(lab: Any, host_id: str) -> frozenset[str]:
    """Return the netdevs on *host_id* that a declared link places on, from lab data alone.

    Through the link layer's own clearing resolution, so the reap and a repair
    agree on where a link lands. An in-path link is left out: only its
    middlebox's live address table could say which netdev it uses. A link the
    resolution refuses places nothing.
    """
    from otto.link.model import Way
    from otto.link.placement import BOTH_DIRECTIONS
    from otto.link.resolve import lab_placements

    netdevs: set[str] = set()
    for link in getattr(lab, "links", ()):
        try:
            placements = lab_placements(lab, link, BOTH_DIRECTIONS, clearing=True)
        except ValueError:
            continue
        netdevs.update(
            p.netdev for p in placements or () if p.host_id == host_id and p.way is Way.OUT
        )
    return frozenset(netdevs)


async def clear_qdisc(host: Any, netdev: str) -> None:
    """Delete the otto qdisc tree on *netdev* with the impairer's own ``tc qdisc del`` line.

    One root delete removes every shape otto builds, a guarded tree's guard
    filters included. Through the link layer's privileged run (sudo unless
    root); its result is checked here, as every other removal's is.
    """
    from otto.link.commands import site_commands
    from otto.link.hostio import root_run
    from otto.link.netem import NetEmImpairer
    from otto.link.params import ScopedState

    for command in site_commands(NetEmImpairer(), netdev, current=None, target=ScopedState.clean()):
        _hygiene().check_probe_result(host.id, await root_run(host, command))


async def kill_listeners(host: Any, pids: list[int]) -> None:
    """Kill the nc listeners *pids* on *host*, as the user that owns them (the login user)."""
    from otto.host.daemon import kill_command

    await _checked(host, kill_command(pids))


async def remove_staging(host: Any, entries: list[str]) -> None:
    """Remove the ``/tmp/otto*`` staging *entries* (the oracle's probe lists them) on *host*."""
    await _checked(host, "rm -rf -- " + " ".join(entries))


async def run_lab_health(
    *, restart_qemu: bool, labs: "list[str] | None", lab_file: Path, root: Path
) -> int:
    """Run the console step's ``make`` invocation for this run's cell; its exit status.

    Everything the step depends on is passed, never inherited: the view *labs*
    (``BED_LABS=`` empty for the whole bed, so an exported value cannot narrow
    it), the *lab_file* the reap was given and the lease *root* it holds the
    lease in (the step re-enters that lease).
    """
    view = f"BED_LABS={','.join(labs) if labs else ''}"
    proc = await asyncio.create_subprocess_exec(
        "make",
        "--no-print-directory",
        *CONSOLE_TARGETS[restart_qemu],
        view,
        f"LAB_FILE={lab_file.absolute()}",
        cwd=REPO_ROOT,
        env={**os.environ, bed_lease.ROOT_ENV: str(root.absolute())},
    )
    return await proc.wait()


async def _checked(host: Any, command: str) -> None:
    from otto.host.host import exec_own
    from otto.logger.mode import LogMode

    result = await exec_own(host, command, timeout=60, log=LogMode.QUIET)
    _hygiene().check_probe_result(host.id, result)


def _reset_consoles(lab_file: Path, out: "Outcome", labs: "list[str] | None" = None) -> None:
    """Bring every console that logs in back to its login prompt; what it could not, a failure.

    A console a killed lane left logged in fails the next lane's first console
    tests (#1124), so every reap resets it; ``--full`` does it through ``make
    console-logout`` instead. A failure names what recovers it
    (:func:`~scripts.lab_health.console_recovery`).
    """
    try:
        results = reset_logged_in_consoles(lab_file, labs=labs)
    except Exception as exc:  # noqa: BLE001 -- reported, never fatal to the other steps
        out.failures.append(f"consoles: {exc}")
        return
    for element, res in results:
        if res["ok"]:
            if res.get("reset_from"):
                out.removed.append(f"{element}: console reset from {res['reset_from']}")
            continue
        detail = f": {res['detail']}" if res.get("detail") else ""
        out.failures.append(
            f"console {element}: {res['status']} ({res.get('info', '')}{detail}); "
            f"see {console_recovery(res['status'])}"
        )


def _unit_key(unit: dict) -> str:
    """Name a guest unit on the lease record: ``hop/unit``."""
    return f"{unit['hop']}/{unit['unit']}"


def _guest_restarts(
    units: list[dict], before: "dict[str, int] | None"
) -> "list[tuple[dict, int, bool]]":
    """Each restarted unit of *units* as ``(unit, count, during_this_run)``.

    The one rule for what a restart count means against the counts of the
    run's last look (*before*, by :func:`_unit_key`; ``None`` on its first).
    A unit's first look (the run's, or a later one for a unit whose hop had
    not answered until now) is before the run: nothing says when those
    restarts happened. A later look counts a unit whose count rose, by the
    difference; a count that fell means the unit was started by hand since
    (that sets it to 0), so all of the new count is the run's.
    """
    found: list[tuple[dict, int, bool]] = []
    for unit in units:
        now = unit["restarts"]
        was = None if before is None else before.get(_unit_key(unit))
        count = now if was is None or now < was else now - was
        if count > 0:
            found.append((unit, count, was is not None))
    return found


def guest_restart_lines(units: list[dict], before: "dict[str, int] | None") -> list[str]:
    """Say which guest *units* systemd restarted, against the counts of the last look.

    *units* is :func:`~scripts.lab_health.guest_unit_restarts`'s list and
    *before* is :func:`_guest_restarts`'s, whose rule this prints. Each line
    is followed by the unit's last crash lines, indented.
    """
    return _restart_lines(_guest_restarts(units, before))


def _restart_lines(found: "list[tuple[dict, int, bool]]") -> list[str]:
    """Print :func:`_guest_restarts`'s answer: a line per unit, its crash lines indented."""
    lines: list[str] = []
    for unit, count, during in found:
        times = "once" if count == 1 else f"{count} times"
        when = "DURING THIS RUN" if during else "before this run"
        since = f" (up since {unit['since']})" if unit["since"] else ""
        lines.append(
            f"guest unit {unit['unit']} on {unit['hop']} was restarted by systemd {times} "
            f"{when}{since}"
        )
        lines.extend(f"    {text}" for text in unit["log"])
    return lines


def _view_reads(cell: Cell, labs: "list[str] | None") -> Callable[[str], bool]:
    """Return whether the view *labs* reads a unit key (``hop/unit``).

    No view is the default labs, as :func:`guest_unit_selection` reads them. A unit the view
    does not read keeps its count on the record: the run that holds the wider view compares
    against it at its own next look.
    """
    hop_ids, globs = guest_unit_selection(cell.lab_file, labs)
    hops = set(hop_ids)

    def reads(key: str) -> bool:
        hop, _, unit = key.partition("/")
        return hop in hops and any(fnmatch.fnmatchcase(unit, glob) for glob in globs)

    return reads


def _note_guest_restarts(cell: Cell, notes: list[str], labs: "list[str] | None" = None) -> bool:
    """Add the guest-restart lines since this run's last look to *notes*; keep the new counts.

    Returns whether a guest unit was restarted during this run. The caller's
    run holds the lease. A hop that did not answer, or a read that raised, is
    a note and no restart: a count that could not be read fails no lane.
    *labs* is the view looked at (``None``: the whole bed); the counts of a hop
    outside it stay on the record for the run that holds the wider view.
    """
    try:
        # First: a view that cannot be read must not come after a restart already found.
        reads = _view_reads(cell, labs)
        units, unread = guest_unit_restarts(cell.lab_file, labs=labs)
        record = bed_lease.read_record(cell)
        if record is None:
            return False
        found = _guest_restarts(units, record.guest_restarts)
        notes.extend(_restart_lines(found))
        during = any(d for _u, _c, d in found)
        notes.extend(f"guest units not read on {hop}: {why}" for hop, why in unread)
        counts = {_unit_key(u): u["restarts"] for u in units}
        # A hop that did not answer keeps its last counts for the next look.
        silent = {hop for hop, _why in unread}
        kept = {
            key: count
            for key, count in (record.guest_restarts or {}).items()
            if key.partition("/")[0] in silent or not reads(key)
        }
        bed_lease.record_guest_restarts(cell, {**kept, **counts})
    except Exception as exc:  # noqa: BLE001 -- an unread count is a line, never a verdict
        notes.append(f"guest units not read: {exc}")
        return False
    return during


def report_guest_restarts(cell: Cell, pid: int) -> None:
    """Print the guest-restart lines and the module guests that ended, for *pid*'s run.

    Only when that run holds the lease; the module guests are judged over the view of the live
    record (this cell has none), and nothing is stopped or cleared.
    """
    record = bed_lease.read_record(cell)
    if record is None or not bed_lease.is_run_member(record, pid):
        return
    notes: list[str] = []
    _note_guest_restarts(cell, notes, record.labs)
    for line in notes:
        _say(line)
    out = Outcome()
    _settle_module_guests(replace(cell, view=record.labs), out, stop=False)
    for line in [*out.notes, *out.failures]:
        _say(line)


# --- the hosts --------------------------------------------------------------------


def unix_bed_hosts(lab: Any, lab_file: Path, labs: "list[str] | None" = None) -> list[Any]:
    """Return the view's SSH hosts, direct then hopped, by ``lab_health.py``'s two rules."""
    ids = [*direct_ssh_host_ids(lab_file, labs), *hopped_ssh_host_ids(lab_file, labs)]
    return [lab.hosts[host_id] for host_id in ids if host_id in lab.hosts]


@dataclass
class Outcome:
    """What one reap did and found."""

    removed: list[str] = field(default_factory=list)
    unreachable: list[str] = field(default_factory=list)
    """Hosts a snapshot could not be taken on: nothing was judged there."""
    residual: dict[str, list[str]] = field(default_factory=dict)
    failures: list[str] = field(default_factory=list)
    """Steps that raised: a remover on a host (the rest of that host is skipped), a build."""
    links_touched: bool = False
    """A timer was cancelled or an otto qdisc cleared: the declared links get a repair pass."""
    notes: list[str] = field(default_factory=list)
    """The guest-unit lines: the units systemd restarted, the hops that were not read."""
    lost: list[str] = field(default_factory=list)
    """The lines that name the module guests whose start ended, said again at the end."""
    guest_restarted: bool = False
    """A guest unit was restarted during this run: the lane fails, on a bed that may be clean."""
    guest_lost: bool = False
    """A module guest the run started or found ended during it: the lane fails the same way."""

    @property
    def clean(self) -> bool:
        """Nothing left, every host reached, every step done."""
        return not (self.unreachable or self.failures or any(self.residual.values()))


def _lost_line(guest: Any, why: str = "") -> str:
    """Return the one text that names a module guest whose start ended during the run."""
    line = f"module guest {guest.element} on {guest.hop} ended DURING THIS RUN"
    return f"{line}: {why}" if why else line


def _settle_module_guests(
    cell: Cell, out: Outcome, *, stop: bool = True, held: "bed_lease.Record | None" = None
) -> "module_guests.Settled":
    """Judge and (with *stop*) stop the view's module guests; record what was found in *out*.

    A guest that ended during the run is named at once, when it is found, and again in the
    last lines (:attr:`Outcome.lost`), and sets :attr:`Outcome.guest_lost`. A stop that did not
    take, a lease that is no longer this run's, or a unit or console that could not be read (noted
    or not: a failed lane releases its lease without stopping the guests), is a failure.
    Whatever raised is a failure too: the settling never ends the reap.
    """
    try:
        settled = module_guests.settle(
            cell, stop, on_lost=lambda guest, why: _say(_lost_line(guest, why)), held=held
        )
    except Exception as exc:  # noqa: BLE001 -- the settling never ends the reap
        out.failures.append(f"module guests: {exc}")
        return module_guests.Settled()
    for guest in settled.stopped:
        out.removed.append(f"module guest {guest.element} on {guest.hop}: stopped")
    out.lost.extend(_lost_line(g, settled.why.get(g.element, "")) for g in settled.lost)
    out.guest_lost = bool(settled.lost)
    for guest, why in settled.not_stopped:
        out.failures.append(f"module guest {guest.element} on {guest.hop} was not stopped: {why}")
    if settled.lease_changed:
        out.failures.append("module guests: the lease is no longer this run's; none settled after")
    for unread in settled.unread:
        line = f"module guest {unread.guest.element} on {unread.guest.hop} not read: {unread.why}"
        out.failures.append(line)
    return settled


def _without_hosts(lab: Any, ids: "Collection[str]") -> Any:
    """Return a copy of *lab* without the hosts *ids*, so no step of the reap dials them.

    The copy shares every host object and every link with *lab*, which is not changed.
    """
    narrowed = copy.copy(lab)
    narrowed.hosts = {host_id: host for host_id, host in lab.hosts.items() if host_id not in ids}
    return narrowed


def _await_hopped_guests(
    lab_file: Path, hosts: list[Any], out: Outcome, labs: "list[str] | None" = None
) -> list[Any]:
    """Wait for each hopped host's sshd; the hosts to reap (the rest go to ``out.unreachable``)."""
    entries = _hop_index(_load_hosts(lab_file, labs))
    hopped = set(hopped_ssh_host_ids(lab_file, labs))
    reachable: list[Any] = []
    for host in hosts:
        if host.id in hopped:
            result = wait_for_hopped_ssh(entries[host.id], entries)
            if result["status"] != "up":
                out.unreachable.append(f"{host.id}: {result['status']}")
                continue
        reachable.append(host)
    return reachable


async def _reap_host_state(lab: Any, host: Any, snapshot: "HygieneSnapshot", out: Outcome) -> None:
    """Remove what *snapshot* lists on *host*, each kind through its own remover."""
    hygiene = _hygiene()
    tunnel_ids = hygiene.tunnel_ids(snapshot)
    if tunnel_ids:
        for tunnel_id in await remove_tunnels(lab, tunnel_ids):
            out.removed.append(f"{host.id}: otto-tunnel {tunnel_id}")
    # Before the timers are cancelled: a clear lets a timer that is in the
    # middle of its own finish it, and discards the others.
    if snapshot.receive.devices:
        await _reap_receive(host, out)
    if snapshot.impair_timers:
        cancelled = await cancel_timers(host)
        out.removed.append(f"{host.id}: {cancelled} otto-impair timer(s)")
        out.links_touched = True
    pids = hygiene.listener_pids(snapshot)
    if pids:
        await kill_listeners(host, pids)
        out.removed.extend(f"{host.id}: nc listener pid {pid}" for pid in pids)
    entries = sorted(snapshot.staging)  # the oracle's probe lists only /tmp/otto* entries
    if entries:
        await remove_staging(host, entries)
        out.removed.extend(f"{host.id}: staging entry {entry}" for entry in entries)
    on_link = link_netdevs(lab, host.id)
    for dev in sorted(snapshot.qdiscs):
        kind = hygiene.qdisc_kind(snapshot.qdiscs[dev], on_link=dev in on_link)
        if kind in ("whole", "scoped"):
            await clear_qdisc(host, dev)
            out.removed.append(f"{host.id}: otto qdisc on {dev} ({kind})")
            out.links_touched = True
    # After the removers that cannot leave survivors: a stuck echo raises, and
    # must not keep this host's timers, listeners, staging or qdiscs in place.
    echoes = hygiene.echo_pids(snapshot)
    if echoes:
        await kill_echoes(host, echoes)
        out.removed.extend(
            f"{host.id}: tunnel-check echo {line}" for line in sorted(snapshot.check_echoes)
        )


async def _reap_receive(host: Any, out: Outcome) -> None:
    """Remove the ``ifb`` devices otto made on *host*, each with its redirect and its timers.

    One that fails, or has to stay, does not stop the rest. A check's device is
    removed whatever its age: the reap runs under the bed's lease, so no check
    runs beside it.
    """
    from otto.link.manage import remove_entry
    from otto.link.netem import NetEmImpairer
    from otto.link.receive import own_devices, read_links

    for own in own_devices(await read_links(host, strict=True)):
        what = f"{host.id}: otto ifb device {own.name} for {own.netdev or 'no interface'}"
        try:
            outcome = await remove_entry(host, NetEmImpairer(), own)
        except Exception as exc:  # noqa: BLE001 -- reported, never fatal to the other devices
            out.failures.append(f"{what}: {exc}")
            continue
        if outcome.cleared and outcome.kept:
            on_it = f"impairment on otto ifb device {own.name} for {own.netdev}"
            out.removed.append(f"{host.id}: {on_it}")
        elif outcome.cleared:
            out.removed.append(what)
        if outcome.kept:
            out.failures.append(f"{what} stays: {outcome.kept}")


async def _guarded(host: Any, bucket: list[str], step: Any) -> bool:
    """Await *step*; a failure is reported in *bucket* under the host's name, and the rest go on."""
    try:
        await step
    except Exception as exc:  # noqa: BLE001 -- reported, never fatal to the other hosts
        bucket.append(f"{host.id}: {exc}")
        return False
    return True


def _link_state(host: Any) -> bool:
    """Whether the reap reads and clears *host*'s impairment state: only a ``netem_capable`` host.

    An unflagged host is still reaped for tunnels, listeners and staging; otto
    sends it no ``tc`` and no timer scan, so its snapshot holds no timer and
    no qdisc and the reap's two link branches are never reached for it.
    """
    from otto.link import is_netem_capable

    return is_netem_capable(host)


async def _snapshot(host: Any, snapshots: dict) -> None:
    snapshots[host.id] = await _hygiene().snapshot_host(host, link_state=_link_state(host))


async def _snapshot_residual(lab: Any, host: Any, out: Outcome) -> None:
    hygiene = _hygiene()
    snapshot = await hygiene.snapshot_host(host, link_state=_link_state(host))
    out.residual[host.id] = hygiene.residual_dirt(snapshot, link_netdevs=link_netdevs(lab, host.id))


async def _reap_unix(lab: Any, hosts: list[Any], out: Outcome) -> dict[str, Any]:
    """Snapshot and reap every host; the snapshots of the hosts that answered."""
    snapshots: dict[str, Any] = {}
    swept: set[str] = set()
    for host in hosts:
        if await _guarded(host, out.unreachable, _snapshot(host, snapshots)):
            cleared = await _guarded(
                host, out.failures, _reap_host_state(lab, host, snapshots[host.id], out)
            )
            if cleared and _link_state(host):
                swept.add(host.id)
    if out.links_touched:
        out.failures.extend(await repair_links(lab, swept=swept))
    return snapshots


async def _judge_unix(lab: Any, hosts: list[Any], snapshots: dict[str, Any], out: Outcome) -> None:
    """Take the after-snapshot of every host that answered, then close every connection."""
    for host in hosts:
        if host.id in snapshots:
            await _guarded(host, out.unreachable, _snapshot_residual(lab, host, out))
    for host in hosts:
        with contextlib.suppress(Exception):
            await host.close()


async def _reap_docker(lab: Any, hosts: list[Any], out: Outcome) -> None:
    docker = _docker()
    from tests._fixtures._host_pool import lease_unix_host

    try:
        parents = docker.docker_parents(hosts)
    except Exception as exc:  # noqa: BLE001
        out.failures.append(f"docker parents: {exc}")
        return
    for name in parents:
        host = lab.hosts[name]
        try:
            with lease_unix_host([name]):
                out.removed.extend(
                    f"{name}: docker {item}" for item in await docker.reap_docker(host)
                )
                images = await docker.remove_labelled_images(host, docker.E2E_IMAGE_LABEL)
                out.removed.extend(f"{name}: docker image {image}" for image in images)
                swept = await docker.sweep_stale_scans(host)
                out.removed.extend(f"{name}: docker {item}" for item in swept.removed)
                out.failures.extend(f"{name}: docker scan sweep: {e}" for e in swept.errors)
        except Exception as exc:  # noqa: BLE001
            out.failures.append(f"{name}: docker: {exc}")


async def _rebuild_products(out: Outcome) -> None:
    builds = _builds()
    try:
        declared = builds.declared_builds()
    except Exception as exc:  # noqa: BLE001
        out.failures.append(f"product builds: {exc}")
        return
    for build in declared:
        if build.artifact.exists() or not Path(build.build_dir).is_dir():
            continue  # built, or never started: a cut build leaves a directory, nothing else does
        shutil.rmtree(build.build_dir)
        out.removed.append(f"product build dir {build.build_dir} (artifact missing)")
        try:
            await builds.build_extension(build.build_dir, build.zver)
            out.removed.append(f"product {build.os_version} rebuilt into {build.build_dir}")
        except Exception as exc:  # noqa: BLE001
            out.failures.append(f"product {build.os_version}: {exc}")


# --- the reap -----------------------------------------------------------------


def _say(text: str) -> None:
    print(f"bed-reap: {text}", flush=True)


def _hold(cell: Cell, pid: int) -> "tuple[str | None, bed_lease.Record | None]":
    """Take or re-enter the lease and drain this run; ``(refusal, the record held)``.

    The refusal is None to proceed. The record is the one validated here: the settling and the
    last update of the lease are made for it, never for whatever record is live by then.
    """
    if bed_lease.acquire(cell, pid, PURPOSE) != 0:
        return "the bed is held by another live run; no reap", None
    record = bed_lease.read_record(cell)
    if record is None:
        return "the lease vanished under the reap; no reap", None
    current, left = bed_lease.drained_run(
        cell, record, seconds_from_env(DRAIN_ENV, DEFAULT_DRAIN_S)
    )
    if not bed_lease.same_run(record, current):
        return "the lease changed hands under the reap; no reap", None
    if left:
        pids = " ".join(map(str, left))
        return f"this run still has {len(left)} process(es) running (pids {pids}); no reap", None
    return None, record


def reap(cell: Cell, pid: int, *, full: bool = False, restart_qemu: bool = False) -> int:
    """Run the reap for *pid*'s run on *cell*; print what it did; the exit status.

    The lease is the caller's to release, :data:`EXIT_GUEST_RESTARTED` included.
    """
    refusal, held = _hold(cell, pid)
    if refusal is not None:
        _say(refusal)
        return EXIT_DIRTY
    out: "Outcome | None" = None
    try:
        out = _reap_held(cell, full=full, restart_qemu=restart_qemu, held=held)
    finally:
        # On the record, so a release keeps the lease after a failed reap even
        # when the reap ran in a nested lane (an escaped exception counts). A
        # guest that restarted leaves the bed clean: that lease is released.
        bed_lease.record_reap(cell, clean=out is not None and out.clean, expected=held)
    if not out.clean:
        return EXIT_DIRTY
    if out.guest_lost:
        _say("a module guest ended DURING THIS RUN: the lane fails (the bed is clean)")
    if out.guest_restarted:
        _say("a guest unit was restarted DURING THIS RUN: the lane fails (the bed is clean)")
    if out.guest_lost or out.guest_restarted:
        return EXIT_GUEST_RESTARTED
    return 0


def _print_outcome(out: Outcome) -> None:
    """Print what the reap did, in the order a reader looks for it."""
    for line in out.removed:
        _say(f"removed {line}")
    for line in out.unreachable:
        _say(f"unreachable {line}")
    for line in out.failures:
        _say(f"failed {line}")
    for line in out.notes:
        _say(line)
    for line in out.lost:
        _say(line)
    for host, leftovers in out.residual.items():
        if leftovers:
            print(_hygiene().format_residual_report(host, leftovers), flush=True)
    if out.clean:
        _say("clean")


def _reap_held(
    cell: Cell, *, full: bool, restart_qemu: bool, held: "bed_lease.Record | None" = None
) -> Outcome:
    """Reap *cell* under the lease the caller holds; print what was done; the outcome."""
    lab = bed_lease.load_labs(cell.lab_file, cell.labs)
    out = Outcome()
    view = cell.view
    settled = _settle_module_guests(cell, out, held=held)
    if settled.lease_changed:
        # The bed is another run's now: nothing of it is looked at, killed, removed or counted.
        _print_outcome(out)
        return out
    down = {guest.host_id for guest in settled.down}
    lab = _without_hosts(lab, down)
    hosts = unix_bed_hosts(lab, cell.lab_file, view)
    hosts = _await_hopped_guests(cell.lab_file, hosts, out, view)

    async def _run() -> None:
        snapshots = await _reap_unix(lab, hosts, out)
        await _reap_docker(lab, hosts, out)
        if view is None or "embedded" in view:  # the product is the embedded lab's
            await _rebuild_products(out)
        if not full:  # --full's console-logout is this same reset, after any qemu-restart
            _reset_consoles(cell.lab_file, out, view)
        if full and await run_lab_health(
            restart_qemu=restart_qemu, labs=view, lab_file=cell.lab_file, root=cell.root
        ):
            out.failures.append("the console step reported an unhealthy bed")
        restarted = _note_guest_restarts(cell, out.notes, view)
        out.guest_restarted = out.guest_restarted or restarted
        await _judge_unix(lab, hosts, snapshots, out)

    asyncio.run(_run())
    _print_outcome(out)
    return out


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="the bed reap: clean the cell under its lease")
    add_cell_arguments(parser)
    add_run_arguments(parser, skip_help="reap nothing when every PATH after `--` is under DIR")
    parser.add_argument(
        "--full", action="store_true", help="add the whole-bed console health report"
    )
    parser.add_argument(
        "--restart-qemu", action="store_true", help="with --full: restart the guests"
    )
    parser.add_argument(
        "--guests-only",
        action="store_true",
        help="only report the guest units systemd restarted since this run's last look; exit 0",
    )
    return parser


def _check_flags(args: argparse.Namespace) -> None:
    if args.restart_qemu and not args.full:
        raise UsageError("--restart-qemu needs --full")
    if args.guests_only and args.full:
        raise UsageError("--guests-only reports and reaps nothing: it takes no --full")
    if args.guests_only and args.labs is not None:
        raise UsageError("--guests-only reads the view from the lease record: it takes no --labs")


def _reap_for_a_lane(cell: Cell, args: argparse.Namespace) -> int:
    """Reap as a lane's recipe step does; free a clean bed the step is about to fail on."""
    status = reap(cell, args.pid, full=args.full, restart_qemu=args.restart_qemu)
    if status == EXIT_GUEST_RESTARTED:
        # The recipe stops at this failing step, before its own release, and the
        # bed is clean: free it here (a nested lane's hold is its outer run's
        # and stays, by the release's own rule).
        bed_lease.release(cell, args.pid, force=False)
    return status


def main(argv: "list[str] | None" = None) -> int:
    """Parse the CLI and reap; 0 clean, 1 refused or dirty, 2 usage, 3 a guest restarted."""
    args = _parser().parse_args(argv)
    try:
        if classifier_says_skip(args):
            if not args.guests_only:
                _say("no bed path in PATHS, no reap")
            return 0
        _check_flags(args)
        require_pid(args.pid)
        if args.guests_only:
            # Names the cell only, as a release does: a lab that does not load must
            # not add a second failure to a lane that is already failing.
            report_guest_restarts(
                bed_lease.load_cell(args.lab, root_from(args.root), resources=False), args.pid
            )
            return 0
        cell = bed_lease.load_cell(args.lab, root_from(args.root), labs=args.labs)
        return _reap_for_a_lane(cell, args)
    except UsageError as exc:
        print(f"bed-reap: {exc}", file=sys.stderr)
        return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
