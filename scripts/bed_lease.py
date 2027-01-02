#!/usr/bin/env python3
"""The bed lease: one run per bed cell, taken by every bed lane, readable by otto.

The lab bed is single-tenant. Every Makefile target that touches it acquires
this lease first (``$(call bed_acquire,<target>)``) and releases it last; a
second run on the same cell fails fast naming the holder, or waits when
``BED_LEASE_WAIT=<seconds>`` is set. The spec is
docs/superpowers/specs/2026-11-01-bed-lease-design.md.

Verbs (``uv run python scripts/bed_lease.py --lab <lab file> <verb>``)::

    [--labs a,b] acquire --pid PID [--purpose TEXT] [--unless-all-under DIR -- PATHS...]
    release --pid PID [--force]
    status

The cell is the lab file's directory name (``tech1``); the file's ``labs``
table names the cell's labs, loaded through otto so the resource set is the
one ``otto reservation check`` computes (lab, element and host levels). The
lab file is ``tech1/lab.jsonnet``, rendered by otto
(:mod:`scripts._lab_document`); only acquire reads it, so status and release
work whatever state the template or the Jsonnet binding is in.

Two files per cell under the root (``BED_LEASE_ROOT``, default
``/tmp/otto-bed-lease``): ``<cell>.json``, the structured record, present
only while held; and ``<cell>.reservations.json``, otto's JSON reservation
backend format, re-rendered from the record by every verb (one entry while
held, none when free), so ``otto reservation check`` on the cell reports who
holds the bed. otto only reads it: the lease script is the scheduler.

A run is its holder pid plus every process group the run is known to occupy:
the holder's own, and the group of every re-entrant acquirer (a nested
``make`` started in a session of its own) when it differs. The lease is live
while the holder is alive with its recorded start time or any recorded group
has a member; a SIGKILLed ``make`` whose xdist workers still run keeps the
bed until they are gone, and the next acquirer then takes it over with a
notice. Expiry (``BED_LEASE_TTL``, default four hours) reports an overrun;
it never licenses an overlap: ``make bed-release`` is the eviction.

A run may name the labs its bed has (``--labs a,b``, the Makefile's
``BED_LABS``: its *view*, decided by
:func:`scripts._lab_document.resolve_labs`). Acquire then reserves only that
view's resources and the record keeps the view. A nested run takes the held view
or a smaller one; a wider one is refused. A record without a view (one written
before views, or by a run that named none) holds the whole bed. Release and
status read no lab file, so they take ``--labs`` and ignore it.
"""

import argparse
import contextlib
import getpass
import json
import os
import socket
import sys
from collections.abc import Collection
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
from scripts import process_group  # noqa: E402
from scripts._lab_document import add_labs_argument  # noqa: E402
from scripts.gate_stamp_common import _git, store_lock, utc_iso, write_atomically  # noqa: E402
from scripts.process_group import (  # noqa: E402
    ancestors,
    group_members,
    process_start,
    process_state,
)

if TYPE_CHECKING:
    from otto.labs.loader import Lab

DEFAULT_ROOT = Path("/tmp/otto-bed-lease")  # noqa: S108 — every user of the cell meets here
ROOT_ENV = "BED_LEASE_ROOT"
WAIT_ENV = "BED_LEASE_WAIT"
TTL_ENV = "BED_LEASE_TTL"
DRAIN_ENV = "BED_LEASE_DRAIN"
LEASE_BUDGET_KNOBS: frozenset[str] = frozenset({WAIT_ENV, TTL_ENV, DRAIN_ENV})
"""The caller's lease budgets: a runner that holds the lease for its lanes spends them
itself, so the lanes it runs do not inherit them (``ROOT_ENV`` is not one: it names the cell)."""
DEFAULT_TTL_S = 4 * 3600
DEFAULT_DRAIN_S = 30
SIBLING_WINDOW_S = 2.0
"""How long after the holder's start a process its parent started beside it counts as a sibling."""
POLL_S = 5.0
DIR_MODE = 0o777
FILE_MODE = 0o666
EXIT_HELD = 1
EXIT_USAGE = 2


class UsageError(Exception):
    """A refusal before any lease step: bad arguments, a pid that does not exist, no lab."""


class MalformedRecordError(UsageError):
    """The cell's record cannot be read: ``release --force`` is the way out."""


@dataclass
class Group:
    """One process group of the run: its id, the pid that registered it, whose it is."""

    pgid: int
    pid: int
    owner: str


@dataclass
class Record:
    """The structured lease record (``<cell>.json``)."""

    owner: str
    user: str
    pid: int
    pid_started: int
    groups: list[Group]
    checkout: str
    since: str
    expires: str
    purpose: str
    resources: list[str]
    labs: "list[str] | None" = None
    """The view the run holds: the labs its bed has. ``None`` is the whole bed (no view named,
    or a record from before views): a nested run may take it all."""
    reap_failed: bool = False
    """The run's last reap did not leave the bed clean (:func:`record_reap`).

    While it is set the bed's state is unknown, so :func:`release` keeps the
    lease. It is on the record, not in a recipe's exit status, because a reap
    that fails inside a nested ``$(MAKE)`` lane reaches the outer lane only as
    "the nested make failed". A record without the key reads as ``False``.
    """
    guest_restarts: "dict[str, int] | None" = None
    """Each guest unit's systemd restart count as this run last read it, by ``hop/unit``.

    ``None`` until the run's first look (:func:`record_guest_restarts`). The
    bed reap compares the next look against it to name a guest that restarted
    during the run.
    """
    module_guests: "dict[str, str] | None" = None
    """The start of each module guest this run made or found, by ``hop/unit``: systemd's
    ``InvocationID`` (:func:`record_module_guests`).

    ``None`` until a run starts them. A guest later stopped, or in another start, ended during
    the run. A record an older checkout wrote has no such key and reads as ``None``; an older
    checkout reading this one ignores the key (:meth:`Record.from_json`), but one that rewrites
    the record (its own notes) drops it.
    """

    @classmethod
    def from_json(cls, data: dict) -> "Record":
        """Rebuild a record from its JSON object; a missing or mistyped key raises.

        Unknown keys are ignored: a newer branch's record must stay readable to an
        older one sharing the root, so the lease stays one lease across worktrees.
        """
        known = {f.name for f in fields(cls)}
        groups = [Group(**g) for g in data["groups"]]
        return cls(**{**{k: v for k, v in data.items() if k in known}, "groups": groups})


@dataclass
class Cell:
    """A bed cell: its name, its lab file and the loaded labs."""

    name: str
    lab_file: Path
    labs: list[str]
    """The labs this run's bed has: the view when one is named, else the whole bed's (every declared
    lab but the requested-only ones, :func:`scripts._lab_document.default_labs`)."""
    resources: list[str]
    """Every resource the cell's labs require; loaded for acquire, which records it."""
    root: Path
    view: "list[str] | None" = None
    """The view as named (``None``: none was); what a record keeps and the scripts' probes read."""

    @property
    def record_path(self) -> Path:
        """The structured record, present only while held."""
        return self.root / f"{self.name}.json"

    @property
    def rendered_path(self) -> Path:
        """The otto-format rendering, always present once the cell was ever leased."""
        return self.root / f"{self.name}.reservations.json"


@dataclass
class Liveness:
    """What is still alive of a record's run."""

    holder: bool
    groups: list[Group] = field(default_factory=list)

    @property
    def live(self) -> bool:
        """Whether anything of the run is still running."""
        return self.holder or bool(self.groups)

    def describe(self) -> str:
        """One phrase for the status and held lines."""
        if self.holder:
            return "holder running"
        if not self.groups:
            return "dead"
        note = ""
        if any(g.owner == "foreign" for g in self.groups):
            note = " (one is the launcher's: foreign)"
        return f"holder pid gone, {len(self.groups)} group(s) still running{note}"


# --- the cell ----------------------------------------------------------------


def cell_name(lab_file: Path) -> str:
    """Return the cell's name: its lab file's directory as given, a symlink never followed."""
    return lab_file.absolute().parent.name


def load_cell(
    lab_file: Path,
    root: Path,
    *,
    labs: "list[str] | None" = None,
    resources: bool = True,
) -> Cell:
    """Return the cell: its name is the lab file's directory, its labs the view or the file's table.

    With *resources* (acquire, and the reap, which acquires) the lab file is
    read through otto (:func:`scripts._lab_document.read_cell_document`,
    which renders a ``lab.jsonnet`` cell), its labs are loaded and the cell
    carries the resource set a new record needs. Release and status, which
    only name the cell and read the record's own resources, read nothing of
    the lab file: a template that does not render, or a Jsonnet binding that
    does not load, must not turn a green lane's release into a red exit or
    hide who holds the bed (so they read no *labs* either).

    *labs* is the run's view (``None``: none named, the whole table);
    :func:`scripts._lab_document.resolve_labs` decides it before the
    resources are computed, so the lease reserves only the view's.
    """
    if root.is_symlink():
        raise UsageError(f"lease root {root} is a symlink; refusing to follow it")
    if not lab_file.is_file():
        raise UsageError(f"no lab file at {lab_file}")
    if not resources:
        return Cell(cell_name(lab_file), lab_file, [], [], root)
    from scripts._lab_document import resolve_labs

    try:
        names = resolve_labs(lab_file, labs)
    except Exception as exc:  # any refusal (unreadable, unrendered, malformed, bad view) is named
        raise UsageError(f"cannot read {lab_file}: {exc}") from exc
    if not names:
        raise UsageError(f"{lab_file} declares no lab in its `labs` table")
    return Cell(
        cell_name(lab_file),
        lab_file,
        names,
        cell_resources(lab_file, names),
        root,
        None if labs is None else names,
    )


def load_labs(lab_file: Path, names: list[str]) -> "Lab":
    """Load the cell's labs *names* as one otto Lab (the scripts' one loader)."""
    from scripts._lab_document import load_cell_labs

    return load_cell_labs(lab_file, names)


def cell_resources(lab_file: Path, names: list[str]) -> list[str]:
    """Every resource the cell's labs require, resolved by otto (lab, element, host)."""
    from otto.reservations.check import required_resources

    try:
        lab = load_labs(lab_file, names)
    except Exception as exc:  # any loader refusal is "no lab", named
        raise UsageError(f"cannot load labs {'+'.join(names)} from {lab_file}: {exc}") from exc
    return sorted(required_resources(lab=lab))


def username() -> str:
    """Return the holder's login, as otto resolves the invoking identity on this machine."""
    from otto.reservations.identity import resolve_username

    return resolve_username(None).username


# --- the record --------------------------------------------------------------


def read_record(cell: Cell) -> "Record | None":
    """Read the cell's record, or None when the cell is free; a malformed one is a usage error."""
    if not cell.record_path.exists():
        return None
    try:
        return Record.from_json(json.loads(cell.record_path.read_text()))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise MalformedRecordError(f"malformed lease record {cell.record_path}: {exc}") from exc


def write_record(cell: Cell, record: Record) -> None:
    """Write the structured record, world-writable so another user can take a dead lease over."""
    write_atomically(cell.record_path, json.dumps(asdict(record), indent=2) + "\n", mode=FILE_MODE)


def render(cell: Cell, record: "Record | None") -> None:
    """Write the otto-format file from the record: one open-ended entry, or none."""
    entries = [] if record is None else [{"user": record.user, "resources": record.resources}]
    text = json.dumps({"version": 1, "reservations": entries}, indent=2) + "\n"
    write_atomically(cell.rendered_path, text, mode=FILE_MODE)


def remove_record(cell: Cell) -> None:
    """Free the cell: the empty rendering first, then the record's removal."""
    render(cell, None)
    cell.record_path.unlink(missing_ok=True)


# --- processes ---------------------------------------------------------------


def group_owner(pid: int) -> str:
    """Whose group *pid* is in: ``holder`` (its own), ``ancestor`` (an ancestor's) or ``foreign``.

    The note the record keeps per group; the lease counts every recorded group whatever
    the note says (a launcher's group may be wider than the run, never narrower).
    """
    pgid = os.getpgid(pid)
    if pgid == pid:
        return "holder"
    if pgid in ancestors(pid):
        return "ancestor"
    return "foreign"


def group_of(pid: int) -> Group:
    """Return *pid*'s group as a record entry."""
    return Group(pgid=os.getpgid(pid), pid=pid, owner=group_owner(pid))


def running_members(pgid: int) -> list[int]:
    """Return the members of group *pgid* still running: a zombie has run its course.

    The one reading of "alive" the lease uses, for the holder and for its groups
    alike: an exited process nobody reaped yet is still a group member to the
    kernel, and counting it would hold the bed on a launcher that never waits.
    """
    return [p for p in group_members(pgid) if process_state(p) != "Z"]


def holder_alive(record: Record) -> bool:
    """Whether the holder is that very process, still running."""
    return process_group.alive(record.pid, record.pid_started)


def liveness(record: Record) -> Liveness:
    """Return what is still alive of the record's run: the holder, the live groups."""
    holder = holder_alive(record)
    return Liveness(holder, [g for g in record.groups if running_members(g.pgid)])


def is_run_member(record: Record, pid: int) -> bool:
    """Whether *pid* is the holder or a descendant of it (the holder still being that process)."""
    return holder_alive(record) and (record.pid == pid or record.pid in ancestors(pid))


def survivors(record: Record) -> list[int]:
    """Return the run's processes still running: the recorded groups' members that are its own.

    Not this process or its ancestors (the lane asking is part of the run), and
    not a pipeline sibling: a process the holder's own parent started beside it
    in the same group, within :data:`SIBLING_WINDOW_S` of the holder's start
    (``make lane 2>&1 | tee log``: ``tee`` is in make's group, is not the run's,
    and outlives the lane by design). The window is what tells a sibling from
    a worker a lane left behind that a subreaper parent adopted: the worker
    came seconds to hours later, and finding it is what this function is for.
    """
    me = os.getpid()
    mine = {me, *ancestors(me)}
    launcher = ancestors(record.pid)[:1]
    sibling_until = record.pid_started + SIBLING_WINDOW_S * os.sysconf("SC_CLK_TCK")
    found: set[int] = set()
    for group in record.groups:
        for pid in running_members(group.pgid):
            if pid in mine:
                continue
            chain = ancestors(pid)
            started = process_start(pid)
            if (
                chain[:1] == launcher
                and launcher != [1]
                and record.pid not in chain
                and started is not None
                and started <= sibling_until
            ):
                continue
            found.add(pid)
    return sorted(found)


def drain(record: Record, budget_s: float) -> list[int]:
    """Wait up to *budget_s* for the run's survivors to exit; return the ones left."""
    from otto.utils import WaitTimeoutError, wait_for

    try:
        wait_for(
            lambda: not survivors(record),
            budget_s,
            interval=0.2,
            on_timeout="survivors remain",
        )
    except WaitTimeoutError:
        return survivors(record)
    return []


def drained_run(cell: Cell, record: Record, budget_s: float) -> "tuple[Record | None, list[int]]":
    """Drain *record*'s run outside the lock, then re-read it: the current record and what is left.

    The drain is the long step and runs unlocked; the record is re-read under the
    lock afterwards, and a group a nested acquire registered during the drain is
    counted too, so a run that grew while it was being waited for is not called
    empty. The current record is ``None`` when the cell went free meanwhile, and
    another run's when it changed hands (:func:`same_run` tells).
    """
    left = drain(record, budget_s)
    with _lock(cell):
        current = read_record(cell)
        if same_run(record, current) and current is not None and current.groups != record.groups:
            left = sorted(set(left) | set(survivors(current)))
        return current, left


# --- paths (make quick's classifier) -------------------------------------------


def paths_need_bed(checkout: Path, under: str, paths: list[str]) -> bool:
    """Whether any of *paths* lies outside *under* (both resolved against *checkout*).

    ``make quick``'s one classifier, shared with the reap: normalised, so
    ``tests/unit/../integration``, ``./tests/unit/x``, ``.`` and ``tests``
    classify as what they name. No path at all is the whole tree (pytest's
    reading of an empty selection), so it needs the bed.
    """
    if not paths:
        return True
    base = Path(os.path.normpath(checkout / under))
    for raw in paths:
        path = Path(os.path.normpath(checkout / raw))
        if path != base and base not in path.parents:
            return True
    return False


# --- environment ----------------------------------------------------------------


def seconds_from_env(env: str, default: int) -> int:
    """Return the non-negative seconds *env* holds, *default* when unset or empty."""
    raw = os.environ.get(env)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        value = -1
    if value < 0:
        raise UsageError(f"{env} must be a non-negative integer of seconds, got {raw!r}")
    return value


def _checkout() -> str:
    try:
        return _git(Path.cwd(), "rev-parse", "--show-toplevel").strip()
    except Exception:  # noqa: BLE001 — outside a repository the cwd is the checkout
        return str(Path.cwd())


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(when: str) -> datetime:
    return datetime.fromisoformat(when)


def _overrun(record: Record) -> "timedelta | None":
    late = _now() - _parse(record.expires)
    return late if late > timedelta(0) else None


def _held_line(cell: Cell, record: Record, alive: Liveness) -> str:
    line = (
        f"bed-lease: {cell.name} is held by {record.owner} ({record.purpose!r}, pid {record.pid}, "
        f"since {record.since}, expires {record.expires}): {alive.describe()}"
    )
    late = _overrun(record)
    if late is not None:
        line += f"; overran its budget by {late}"
    return line


# --- verbs ----------------------------------------------------------------------


def _new_record(pid: int, purpose: str, cell: Cell, ttl_s: int) -> Record:
    now = _now()
    return Record(
        owner=f"{getpass.getuser()}@{socket.gethostname()}",
        user=username(),
        pid=pid,
        pid_started=process_start(pid) or 0,
        groups=[group_of(pid)],
        checkout=_checkout(),
        since=utc_iso(now),
        expires=utc_iso(now + timedelta(seconds=ttl_s)),
        purpose=purpose,
        resources=cell.resources,
        labs=cell.view,
    )


def refuse_wider_view(cell: Cell, record: Record) -> None:
    """Refuse a nested run whose bed has a lab, or a resource, the hold does not.

    The held view is the record's; :func:`view_holds` decides. A wider one
    would let the nested run touch hosts the outer run never reserved, so it is
    a usage error naming both. The record's resources are checked beside it: a
    record an older script rewrote has lost its view (it reads as the whole
    bed) but still lists the narrow resources it was taken with, and a run that
    needs more than those is wider than the hold whatever the view says. So is
    a run whose lab file declares more than the hold's did.
    """
    missing = sorted(set(cell.resources) - set(record.resources))
    if view_holds(record.labs, cell.view) and missing:
        raise UsageError(
            f"{cell.name}: this run needs resources its run does not hold: {', '.join(missing)}; "
            "take the hold from a checkout whose lab file declares them"
        )
    if not view_holds(record.labs, cell.view):
        held = record.labs or []  # a whole-bed record (None) never gets here
        if cell.view is None:
            raise UsageError(
                f"{cell.name}: this run names no view, which is the whole bed, while its run "
                f"holds only the view {', '.join(held)}"
            )
        wider = [name for name in cell.labs if name not in held]
        raise UsageError(
            f"{cell.name}: this run asks for the labs {', '.join(cell.labs)}, wider than the "
            f"view {', '.join(held)} its run holds ({', '.join(wider)} not held)"
        )


def _lock(cell: Cell):  # noqa: ANN202 — a context manager over store_lock, with the lease's modes
    return store_lock(cell.root, dir_mode=DIR_MODE, file_mode=FILE_MODE)


def _try_acquire(cell: Cell, pid: int, purpose: str, ttl_s: int, said: list[str]) -> "str | None":
    """One attempt under the lock: the line to print on success, None while held.

    A held cell's line is printed once, and again only when it changes (a
    waiting acquire polls every :data:`POLL_S` seconds; a two-hour wait must
    not print it hundreds of times).
    """
    with _lock(cell):
        record = read_record(cell)
        if record is None:
            fresh = _new_record(pid, purpose, cell, ttl_s)
            write_record(cell, fresh)
            render(cell, fresh)
            return (
                f"bed-lease: {cell.name} taken by {fresh.owner} (pid {pid}) for {purpose!r} "
                f"until {fresh.expires}"
            )
        if is_run_member(record, pid):
            refuse_wider_view(cell, record)
            mine = group_of(pid)
            if mine.pgid not in {g.pgid for g in record.groups}:
                record.groups.append(mine)
                write_record(cell, record)
            render(cell, record)
            line = (
                f"bed-lease: {cell.name} held by this run (pid {record.pid}, since {record.since})"
            )
            late = _overrun(record)
            return line if late is None else f"{line}; overran its budget by {late}"
        alive = liveness(record)
        if alive.live:
            render(cell, record)
            line = _held_line(cell, record, alive)
            if line not in said:
                said.append(line)
                print(line)
            return None
        fresh = _new_record(pid, purpose, cell, ttl_s)
        write_record(cell, fresh)
        render(cell, fresh)
        state = "dead" if _overrun(record) is None else "dead, expired"
        return (
            f"bed-lease: {cell.name} taken over from {record.owner} ({record.purpose!r}, "
            f"since {record.since}): {state}; now {fresh.owner} (pid {pid}) for {purpose!r}"
        )


def acquire(cell: Cell, pid: int, purpose: str) -> int:
    """Take the lease for *pid*'s run, polling for ``BED_LEASE_WAIT`` seconds while held."""
    from otto.utils import WaitTimeoutError, wait_for

    ttl_s = seconds_from_env(TTL_ENV, DEFAULT_TTL_S)
    wait_s = seconds_from_env(WAIT_ENV, 0)
    outcome: list[str] = []
    said: list[str] = []

    def attempt() -> bool:
        line = _try_acquire(cell, pid, purpose, ttl_s, said)
        if line is not None:
            outcome.append(line)
        return bool(outcome)

    if wait_s == 0:
        attempt()
    else:
        with contextlib.suppress(WaitTimeoutError):
            wait_for(attempt, wait_s, interval=POLL_S, on_timeout="the bed stayed held")
    if not outcome:
        return EXIT_HELD
    print(outcome[0])
    return 0


def same_run(a: "Record | None", b: "Record | None") -> bool:
    """Whether two records (either possibly None) name the same run: pid and start time."""
    return a is not None and b is not None and (a.pid, a.pid_started) == (b.pid, b.pid_started)


def record_reap(cell: Cell, *, clean: bool, expected: "Record | None" = None) -> None:
    """Note on the held record whether the run's reap left the bed clean.

    Called by the reap, which holds the lease. A reap that was not clean sets
    ``reap_failed``; a clean one clears it only when its view holds the held
    one (:func:`view_holds`): a narrower reap says nothing of the hosts it did
    not look at. :func:`release` reads the flag. With *expected* (the record the reap held) a
    record of another run is left as it is.
    """
    with _lock(cell):
        record = read_record(cell)
        if record is None or (expected is not None and not same_run(expected, record)):
            return
        if not clean and not record.reap_failed:
            record.reap_failed = True
        elif clean and record.reap_failed and view_holds(cell.view, record.labs):
            record.reap_failed = False
        else:
            return
        write_record(cell, record)


def view_holds(holder: "list[str] | None", asked: "list[str] | None") -> bool:
    """Whether the view *holder* holds every lab of the view *asked*; ``None`` is the whole bed.

    The one rule for "does this view hold that one": the whole bed holds any
    view, and a named view never holds the whole bed (even one that names
    every lab: no view means whatever the file declares, now or later).
    """
    if holder is None:
        return True
    return asked is not None and set(asked) <= set(holder)


def record_guest_restarts(cell: Cell, counts: "dict[str, int]") -> None:
    """Note on the held record each guest unit's restart count as the run just read it."""
    with _lock(cell):
        record = read_record(cell)
        if record is not None and record.guest_restarts != counts:
            record.guest_restarts = counts
            write_record(cell, record)


class NoteReplacedError(Exception):
    """A note that is an ``InvocationID`` was to be replaced by another id."""

    def __init__(self, key: str, noted: str, now: str) -> None:
        super().__init__(f"{key}: noted in the start {noted}, now in {now}")
        self.key = key
        self.noted = noted
        self.now = now


class ReservationGoneError(Exception):
    """An id was to be written over a reservation that is no longer on the record."""

    def __init__(self, key: str) -> None:
        super().__init__(f"{key}: the reservation of its start is gone")
        self.key = key


def record_module_guests(
    cell: Cell,
    notes: "dict[str, str] | None",
    expected: Record,
    *,
    drop: "Collection[str]" = (),
    reserved: "Collection[str]" = (),
) -> bool:
    """Note on the held record which start of each module guest the run made or found.

    *notes* maps ``hop/unit`` to the unit's ``InvocationID`` (``""``: a start was asked and its
    outcome is not read yet); it replaces only the keys it names, so a look at one guest keeps
    what was noted of the other. ``None`` clears every note, and *drop* clears the keys it names
    and no other. A note that exists is never written again as ``""`` (the first note is the
    reservation of the start: two starters cannot both make it), and an id is written over ``""``
    only, or over no note when the start was found and not made. A key in *reserved* is a start
    this run made: its id is written over its reservation and nowhere else. Under the lock it
    writes only when the record on disk is the run of *expected* (:func:`same_run`); otherwise it
    writes nothing and returns ``False``.

    Raises:
        NoteReplacedError: The key has a note and *notes* would write ``""`` or another id over
            it; nothing is written.
        ReservationGoneError: A key of *reserved* has no note; nothing is written.
    """
    with _lock(cell):
        record = read_record(cell)
        if not same_run(expected, record) or record is None:
            return False
        old = record.module_guests or {}
        if notes is None:
            merged = None
        else:
            for key in reserved:
                if key in notes and key not in old:
                    raise ReservationGoneError(key)
            for key, value in notes.items():
                if key in old and (value == "" or (old[key] and old[key] != value)):
                    raise NoteReplacedError(key, old[key], value)
            merged = {k: v for k, v in {**old, **notes}.items() if k not in drop}
        if record.module_guests != merged:
            record.module_guests = merged
            write_record(cell, record)
        return True


def release(cell: Cell, pid: int, *, force: bool) -> int:
    """Release the lease *pid*'s run holds (after a drain), or anyone's with *force*.

    The drain (up to ``BED_LEASE_DRAIN`` seconds) runs outside the lock: the lock
    is one per root and only for short steps, and a status or a fast-failing
    acquire must not block behind a lane's survivors. The record is re-read
    under the lock afterwards and removed only if it is still this run's.
    """
    with _lock(cell):
        try:
            record = read_record(cell)
        except MalformedRecordError as exc:
            if not force:
                raise
            remove_record(cell)
            print(f"bed-lease: {cell.name} released by force; evicted an unreadable record ({exc})")
            return 0
        if record is None:
            render(cell, None)
            print(f"bed-lease: {cell.name} free")
            return 0
        if force:
            remove_record(cell)
            print(
                f"bed-lease: {cell.name} released by force; evicted {record.owner} "
                f"({record.purpose!r}, pid {record.pid})"
            )
            return 0
        if not (record.pid == pid and holder_alive(record)):
            render(cell, record)
            print(f"bed-lease: {cell.name} not held by pid {pid} (held by {record.owner}); kept")
            return 0
    current, left = drained_run(cell, record, seconds_from_env(DRAIN_ENV, DEFAULT_DRAIN_S))
    with _lock(cell):
        if not same_run(record, current) or read_record(cell) != current:
            render(cell, current)
            print(f"bed-lease: {cell.name} is no longer pid {pid}'s during its drain; kept as is")
            return 0
        if current is not None and current.reap_failed:
            render(cell, current)
            print(
                f"bed-lease: {cell.name} kept: this run's last reap failed, so the bed's state "
                "is unknown; `make bed-reap` cleans it and releases"
            )
            return 0
        if left:
            render(cell, current)
            print(
                f"bed-lease: {cell.name} kept: {len(left)} process(es) of this run still running "
                f"(pids {' '.join(map(str, left))}); the next acquirer takes it over when they "
                "are gone, `make bed-release` evicts it"
            )
            return 0
        remove_record(cell)
        print(f"bed-lease: {cell.name} released by pid {pid}")
        return 0


def status(cell: Cell) -> int:
    """Print the cell's lease, or ``free``; always exit 0."""
    with _lock(cell):
        record = read_record(cell)
        render(cell, record)
    if record is None:
        print(f"{cell.name}: free")
        return 0
    alive = liveness(record)
    print(f"{cell.name}: held by {record.owner} for {record.purpose!r}")
    print(f"  pid {record.pid} ({alive.describe()})")
    for group in record.groups:
        state = "running" if running_members(group.pgid) else "gone"
        print(f"  group {group.pgid} ({group.owner}, registered by pid {group.pid}): {state}")
    print(f"  since {record.since}, expires {record.expires}")
    late = _overrun(record)
    if late is not None:
        print(f"  overran its budget by {late}")
    print(f"  checkout {record.checkout}")
    print(f"  resources {' '.join(record.resources)}")
    return 0


# --- CLI ------------------------------------------------------------------------


def add_cell_arguments(parser: argparse.ArgumentParser) -> None:
    """``--lab``, ``--labs`` and ``--root``: how the lease verbs and the reap name the cell."""
    parser.add_argument("--lab", required=True, type=Path, help="the cell's lab file (lab.jsonnet)")
    add_labs_argument(parser)
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help=f"lease root (default ${ROOT_ENV}, then {DEFAULT_ROOT})",
    )


def add_run_arguments(parser: argparse.ArgumentParser, *, skip_help: str) -> None:
    """Add ``--pid`` and ``make quick``'s classifier: the run a verb names, and when to skip."""
    parser.add_argument("--pid", type=int, required=True, help="the run's pid (the lane's make)")
    parser.add_argument("--unless-all-under", metavar="DIR", help=f"{skip_help} (make quick)")
    parser.add_argument("paths", nargs="*")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="the bed lease: one run per bed cell")
    add_cell_arguments(parser)
    verbs = parser.add_subparsers(dest="verb", required=True)
    acq = verbs.add_parser("acquire", help="take the cell's lease for PID's run")
    add_run_arguments(acq, skip_help="take no lease when every PATH after `--` is under DIR")
    acq.add_argument("--purpose", default="")
    needs = acq.add_mutually_exclusive_group()
    needs.add_argument(
        "--whole-bed",
        action="store_true",
        help="refuse a named view: the lane needs the whole bed (hosts outside any view, or work "
        "not yet split out to run on a narrower one)",
    )
    needs.add_argument(
        "--needs-lab",
        metavar="LAB",
        action="append",
        help="refuse a named view without LAB: the lane touches only that lab's hosts, "
        "so any view holding it serves (no view is the whole bed); repeat it for a lane "
        "that touches several labs, and the view must hold every one",
    )
    rel = verbs.add_parser("release", help="release the lease PID's run holds")
    add_run_arguments(rel, skip_help="do nothing when every PATH after `--` is under DIR")
    rel.add_argument("--force", action="store_true", help="release whoever holds it")
    verbs.add_parser("status", help="print the cell's lease")
    return parser


def classifier_says_skip(args: argparse.Namespace) -> bool:
    """Whether ``--unless-all-under DIR -- PATHS`` says this verb has no bed to touch.

    The lease's and the reap's one reading of ``make quick``'s classifier: stray
    PATHS without the option are a usage error, and with it the verb is skipped
    when :func:`paths_need_bed` says every path is under DIR.
    """
    if args.paths and args.unless_all_under is None:
        raise UsageError("PATHS are only read after --unless-all-under DIR --")
    return args.unless_all_under is not None and not paths_need_bed(
        Path.cwd(), args.unless_all_under, args.paths
    )


def require_pid(pid: int) -> None:
    """Refuse a *pid* no process has (usage: the caller named the wrong run)."""
    if process_start(pid) is None:
        raise UsageError(f"no process with pid {pid}")


def root_from(arg: "Path | None") -> Path:
    """Return the lease root: the ``--root`` argument, else ``BED_LEASE_ROOT``, else the default."""
    return arg or Path(os.environ.get(ROOT_ENV) or DEFAULT_ROOT)


VIEW_COMMANDS = (
    "make bed-reap",
    "make vm-health",
    "make qemu-restart",
    "make console-logout",
    "make lab-reachability",
    "make coverage-bed-unix",
    "make conformance-bed-unix",
    "make stability-tunnel",
    "make coverage-bed-modules",
    "make coverage-bed-guests",
    "make conformance-bed-guests",
    "make stability-unix",
    "make stability-embedded",
    "make chaos",
    "make chaos-embedded",
    "make console-release-bed",
    "make kmodcov-nightly-job",
    "make docs-captures",
    "make docs-captures-check",
)
"""The commands that accept a view: they read or reap hosts, or run a suite that touches only
the hosts of the labs it names (`coverage-bed-unix`, `conformance-bed-unix`, `stability-tunnel`:
the unix lab; the modules part: the lab `modules`; the old kernels' job: the lab `kmodcov`; the
guests parts, the two stability soaks, the two chaos lanes, the console-release proof and the docs
captures: several), so a bed whose view holds those labs serves it."""


def refuse_view_the_lane_cannot_use(args: argparse.Namespace) -> None:
    """Refuse an acquire whose named view lacks what the lane needs; the lease is never taken.

    ``--whole-bed``: the lane needs the whole bed (hosts outside any view, as today's suites
    that go through test4 do, or work not yet split out to run on a narrower bed), so no view may
    start it. ``--needs-lab LAB`` (once per lab): the lane touches only those labs' hosts, so a
    view holding every one serves it and a view missing one would reserve and reap the wrong
    hosts; the refusal names the labs it lacks. No
    view named is the whole bed, which always serves. Runs after the classifier that skips a
    lane with no bed path (``make quick`` on unit tests only), which takes no lease.
    """
    if args.labs is None:
        return
    if args.whole_bed:
        raise UsageError(
            "BED_LABS names a view of the bed, and this lane needs the whole bed (it reaches hosts "
            "outside any view, or is not split out to run on a narrower bed yet); run it "
            f"without BED_LABS. Commands that accept a view: {', '.join(VIEW_COMMANDS)}"
        )
    if args.needs_lab and args.labs and not view_holds(args.labs, args.needs_lab):
        lacking = [lab for lab in args.needs_lab if lab not in args.labs]
        needed = ", ".join(args.needs_lab)
        raise UsageError(
            f"BED_LABS names {', '.join(args.labs)}, and this lane runs tests on the "
            f"hosts of the labs {needed}; the view lacks {', '.join(lacking)}: name a view "
            f"that holds {needed}, or run it without BED_LABS"
        )


def main(argv: "list[str] | None" = None) -> int:
    """Run one verb; 0 taken or done, 1 held by another run, 2 usage."""
    args = _parser().parse_args(argv)
    root = root_from(args.root)
    try:
        if args.verb in ("acquire", "release") and classifier_says_skip(args):
            print("bed-lease: no bed path in PATHS, no lease")
            return 0
        if args.verb == "acquire":
            refuse_view_the_lane_cannot_use(args)
            seconds_from_env(WAIT_ENV, 0)
            seconds_from_env(TTL_ENV, DEFAULT_TTL_S)
            require_pid(args.pid)
            cell = load_cell(args.lab, root, labs=args.labs)
            return acquire(cell, args.pid, args.purpose)
        if args.verb == "release":
            require_pid(args.pid)
            cell = load_cell(args.lab, root, resources=False)
            return release(cell, args.pid, force=args.force)
        cell = load_cell(args.lab, root, resources=False)
        return status(cell)
    except UsageError as exc:
        print(f"bed-lease: {exc}", file=sys.stderr)
        return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
