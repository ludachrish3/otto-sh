"""Serializing this tree's access to the bed's SINGLE-CLIENT consoles.

Zephyr's ``shell_telnet`` backend accepts exactly ONE telnet client per
device. A second client is usually routine -- the guest logs ``Telnet client
already connected`` and keeps serving -- but when a send fails at accept time
it logs ``Failed to send 128, shutting down`` -> ``Telnet socket error`` ->
``Telnet shell backend initialized``, and after that re-init the guest refuses
every connection until someone runs ``make qemu-restart``. That is issue #260,
and it took two guests down in one day. The re-init is terminal: it does not
self-clear.

WHY THIS TREE NEEDS ITS OWN. ``tests/integration/host/conftest.py`` has grown
four protections for that console -- a per-device ``xdist_group`` stamped
``tryfirst``, the writer-fair lock this module reuses, an
``abort_console_transports`` teardown sweep, and ``_unhonored_group``'s
outcome re-check. NONE of them reach a sibling tree: a conftest's fixtures and
hooks apply to items under its own directory. So ``tests/conformance/``
inherits nothing, and the venue's default ``-n auto --dist loadgroup``
(``pyproject.toml`` addopts) would put two workers on one console.

WHAT THE COLLISION ACTUALLY LOOKS LIKE HERE, measured rather than assumed,
because it is not the shape the integration tree faces. The bed space is 47
cells of which 11 open a single-client console: the 7 ``bed-zephyr`` cells --
ONE cell per guest, since a Zephyr host reports a single ``(term, console)``
pair -- plus the 4 cells that reach a unix host over the ``console`` term
(``test2``'s three, one per transfer, and ``bb1350``'s one). So two Zephyr
cells can never name the same guest, but ``test2``'s three console cells all
name ONE serial line; the lock below is one exclusive hold across every
console cell, so it serializes those too. The collision the Zephyr cells
face is between the CONTRACT ITEMS of ONE cell: every
drawn cell is parametrized into every contract in this tree (re-measured on
the hermetic lane 2026-08-26: 112 cell items over 8 cells, so fourteen items
per cell), and under ``-n auto`` those fourteen scatter across workers and
open the same console at once.

THE MECHANISM: an EXCLUSIVE hold of the suite's writer-fair console lock
(``tests/_fixtures/_console_lock.py``) around every console cell's item, taken
in an autouse fixture so it spans the whole window the test can have a console
open. EXCLUSIVE and not the SHARED hold the integration tree's per-device
tests take, and the difference is not a preference: SHARED is safe THERE only
because the ``xdist_group`` stamp has already pinned one device's tests to one
worker, so the shared holders are never two clients of one console. This tree
stamps one line only, to save time (see below), and SHARED would permit exactly
the collision above on every other. EXCLUSIVE costs the parallelism of running
two DIFFERENT guests at once, which is 11 cells' worth of the space and, at the
default budget of 8 drawn from 47, usually one or two.

ANOTHER PYTEST SESSION of the same user is serialized too: the lock lives
under ``tests._fixtures.bed_locks.bed_lock_root()``, as the integration
tree's does. So a second session driving the same guests (a concurrent
``make coverage-embedded``, say) waits for this one, and this one for it.

WHERE THE BED SAYS OTHERWISE. A bed that writes a bed file
(``tests/_fixtures/guest_lease.py``) states two facts, and both locks read them.
Which guests share a processor is the file's table, and replaces the kinds and
the hop below. And on a bed that belongs to the run alone, each device's console
has a line of its own; on a guest with copies that line is the lease of the
copy, so no second lock is taken. Without a bed file, which is the local bed,
everything here is as described.

WHAT THIS DOES NOT PROTECT AGAINST, stated here rather than discovered later:

- ANY CLIENT THAT IS NOT A PYTEST ITEM -- a person on ``telnet``, a
  ``scripts/`` tool, a stale forward from an earlier run.
- A PYTEST ITEM THAT TAKES ANOTHER LOCK, OR NONE. ``make chaos-embedded``
  opens a Zephyr console with no console lock, and ``tests/e2e/console``
  guards ``test2``'s serial line with the ``test2`` host lease, which this
  lock does not exclude.
- ANOTHER USER's sessions: the root is per user.
- A SINGLE client wedging a guest on its own. #260's re-init path was not
  reproduced by any one- or two-client probe, so nothing here can claim it is
  impossible.

THE BUSYBOX GUESTS get their own, SEPARATE lock (:data:`BUSYBOX_FAMILY_LOCK`,
held by :func:`serialized_shared_cpu`),
and for a different reason. Their ``telnetd`` serves several clients, so they
carry no wedge risk; what they carry is a CPU risk (five TCG guests sharing
``test1``'s two cores) that the integration tree answers with a family
``xdist_group``. This tree recorded that THROUGHPUT exposure rather than
fixing it — until 2026-09-02, when a ``make release`` run paid for it: two
``telnet:nc`` cells on DIFFERENT guests (bb1281, bb1161) failed "Remote nc
listener on port 9000 not ready within 5.0s" on two workers simultaneously,
and both passed standalone in 2.3s. Parallel BusyBox cells starve each
other's guest CPU until otto's listener-readiness poll — contention-sensitive
by design, see ``src/otto/host/transfer/nc.py`` — expires. So BusyBox items
now serialize against EACH OTHER on a second writer-fair lock (its own
gate/resource files — holding the console lock for them would serialize them
against the Zephyr cells too, which share no resource with them), while
staying parallel with everything else. The same ``xdist_group`` and
timeout-raising alternatives were considered and rejected for the same
reasons as above — a distribution hint fails silently, and a longer timeout
just moves the load level at which the flake returns. The Ubuntu 24.04 guest
emulated on ``test4`` takes a third lock of the same kind, for the same
reason; :func:`shared_cpu_lock` is the one place that decides which of the
two shared-CPU locks a cell takes.

WHY NOT ``xdist_group``, which is what the integration tree uses -- AND THE
PLAN'S REASON FOR RULING IT OUT DOES NOT HOLD HERE, so this records the one
that does. ``tests/integration/host/conftest.py`` documents an
invocation-shape trap: its hook wins when the directory is reached through a
full-tree run and LOSES when the directory is named, because naming it makes
that conftest an *initial* one that registers at startup and therefore runs
after xdist has read the markers (measured there: zero group suffixes, 2.7
spread over four workers, 4 failed + 3 errors, a guest taken down by a CPU
exception). MEASURED IN THIS TREE, that does not reproduce, and the reason is
structural: ``tests/conformance`` is itself a ``testpaths`` entry, so this
tree's conftest is an *initial* conftest under BOTH shapes and the shape
changes nothing. What decides the stamp's fate is ``tryfirst``. Stamping
``xdist_group`` from this tree's ``pytest_collection_modifyitems`` and running
one cell's six items under ``-n2 --dist loadgroup``: WITHOUT ``tryfirst``,
inert in both shapes (no ``@group`` suffix, items split gw0/gw1); WITH it,
honoured in both (``@local`` suffix, all six on gw0).

So the option was live, and as the PROTECTION it was still not taken, for three
reasons that survive the correction:

- A GROUP IS ONLY READ BY ``--dist loadgroup``. Measured, same stamp, same
  tree, ``-n2 --dist load``: silently ignored, items split, no suffix. The
  addopts do say ``loadgroup``, but a ``--dist`` on the command line then
  removes the protection with nothing to announce it. A lock is taken at
  runtime and is indifferent to how work was distributed.
- A GROUP'S FAILURE MODE IS SILENCE -- which is why the integration tree had
  to grow ``_unhonored_group`` to make it honest at all. The lock's outcome is
  a fact the kernel will answer directly (see
  :func:`unhonored_console_lock`), so its guard reads state rather than
  inferring it from a nodeid suffix.
- THERE IS ALMOST NO PARALLELISM TO PRESERVE. A group's whole advantage over
  an exclusive lock is that two DIFFERENT guests can still run at once; 11 of
  the 47 cells are console cells, and at the default budget of 8 a run draws
  one or two of them.

A GROUP IS USED FOR THE TIME, on one line. ``test2``'s serial console is one
device with a tenth of the unix part's items and a quarter of its work, and a
worker that is handed one while another worker holds the lock sits out the
wait: 35 worker-minutes in a run of 37 minutes on four workers.
:func:`console_line` names that line, and ``tests/conformance/conftest.py``
makes its items one ``xdist_group``, so one worker takes them one after
another and the others run something else. The lock stays, and it is still
what protects the line: a group that is not honoured costs time and nothing
else. Neither says anything to those listed above who take no lock or another.

WHY NOT DROP THE CONSOLE CELLS FROM THE SPACE. That is the safest option and
it was rejected on what it costs: spec s4 names the Zephyr guests as bed
hosts, and a venue that resolves 36 of 47 cells would ship without ever
reaching the one host family whose contract nothing else crosses. The
exclusion would also have to be argued down in the docs as deliberate rather
than accidental. The lock keeps all 47.
"""

import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from otto.host.telnet import abort_console_transports
from tests._fixtures._console_lock import GATE_NAME, RESOURCE_NAME, console_access
from tests._fixtures.bed_locks import lock_dir_or_root
from tests._fixtures.guest_lease import bed_file, lab_entry, leased_lock
from tests.conformance._bed import BED_BUSYBOX, BED_TECH, BED_UNIX, BED_ZEPHYR
from tests.conformance._entry import on_console
from tests.conformance._resolved import ResolvedCell

# Which venue kinds stand up a console that serves ONE client at a time.
#
# The kind is half the rule. A unix host reached over the `console` term is a
# single-client console too -- ser2net's `max-connections: 1` behind `test2`,
# QEMU's telnet chardev behind `bb1350` -- while the SAME host over ssh or
# telnet is not, so for those the TERM decides, not the kind: see
# `opens_a_single_client_console` below.
#
# Read off the venue's KIND rather than off the element's name, for the reason
# `tests/conformance/_bed.py` sets out at length: every Zephyr guest in this
# lab data happens to be named `zephyr*`, so a name sniff passes on all seven
# while being a claim about a naming convention rather than about the host.
#
# The kind is still this suite's own vocabulary, so it can drift away from
# what otto actually builds. `tests/unit/test_conformance_bed.py` holds the
# rule against otto's OWN answer -- `isinstance(host, EmbeddedHost)`, the class
# whose `__post_init__` is the only place in `src/` that sets
# `TelnetOptions.single_client_console=True`, or a host built on the
# `console` term -- over the whole bed space, so a renamed kind reddens
# there instead of silently unprotecting a guest.
SINGLE_CLIENT_CONSOLE_KINDS = frozenset({BED_ZEPHYR})

# Which venue kinds stand up guests that CONTEND FOR ONE CPU BUDGET (the five
# TCG BusyBox guests on `test1`'s two cores). Family members serialize against
# each other on their own lock (see the module docstring's BusyBox paragraph);
# they neither need nor take the single-client console lock.
SHARED_CPU_FAMILY_KINDS = frozenset({BED_BUSYBOX})

# The family lock's own files — a SEPARATE lock from the console one, so a
# BusyBox item and a Zephyr item still run in parallel (they share no
# resource; only same-family CPU contention is being serialized away).
FAMILY_GATE_NAME = "busybox_family.gate"
FAMILY_RESOURCE_NAME = "busybox_family.resource"

# The guests emulated on `test4` (the Ubuntu 24.04 guest beside the Zephyr
# guests) contend for its CPU the way the BusyBox guests contend for
# `test1`'s. A guest whose lab entry hops through this host, and that is not a
# single-client console cell, takes the lock below. Keyed on the hop and not
# on the kind: the Ubuntu guest's kind is `bed-unix`, the same as `test1`'s
# own.
TEST4_GUESTS_HOP = "test4"
TEST4_GUESTS_GATE_NAME = "test4_guests.gate"
TEST4_GUESTS_RESOURCE_NAME = "test4_guests.resource"


@dataclass(frozen=True)
class SharedCpuLock:
    """One shared-CPU lock: what it serializes, and its own two lock files."""

    name: str
    gate_name: str
    resource_name: str


BUSYBOX_FAMILY_LOCK = SharedCpuLock("the BusyBox family", FAMILY_GATE_NAME, FAMILY_RESOURCE_NAME)
TEST4_GUESTS_LOCK = SharedCpuLock(
    "the guests on test4", TEST4_GUESTS_GATE_NAME, TEST4_GUESTS_RESOURCE_NAME
)

# The lock this process currently holds, innermost last. A list rather than a
# bool so the state is the PATH: the guard below re-derives nothing, it probes
# the very file the hold was taken on.
_HELD: "list[Path]" = []


def opens_a_single_client_console(resolved: ResolvedCell) -> bool:
    """Whether standing *resolved* up puts a client on a single-client console."""
    return resolved.kind in SINGLE_CLIENT_CONSOLE_KINDS or on_console(resolved)


def console_line(resolved: ResolvedCell) -> "str | None":
    """The one serial line *resolved* is reached over, by the name the lab gives it, or None.

    That is what the lab entry of its host reserves, and a host with one line for everybody
    reserves it. No other console is named: a guest's is a port of its emulator, and a bed can
    have more of them.
    """
    return _reserved_by(resolved.host_element) if on_console(resolved) else None


@cache
def _reserved_by(element: str) -> "str | None":
    """What *element*'s lab entry reserves, in one name. Every item of a run asks."""
    return "+".join(sorted(lab_entry(element, tech=BED_TECH).get("resources", ()))) or None


def shared_cpu_lock(kind: "str | None", element: str) -> "SharedCpuLock | None":
    """The shared-CPU lock a cell of *element*, of venue *kind*, takes; None when it takes none.

    The one decision, for every caller: ``tests/conformance/conftest.py``'s
    ``_shared_cpu_family`` asks it for each ``resolved_cell`` item, and the
    netcat contract's items (``tests/conformance/test_nc_rung_contract.py``),
    whose own parameters that fixture reads. A BusyBox guest takes the family lock, by its kind. A
    guest whose lab entry hops through ``test4`` takes the ``test4`` guests'
    lock, unless it is a single-client console guest (the Zephyr guests),
    which this lock does not cover yet. Any other host takes none. An item with no cell
    (*kind* ``None``) takes none either.

    A bed file replaces all of that with its own table: *element* takes the lock of the
    group the file puts it in, and none where it names no group.
    """
    bed = bed_file()
    if bed is not None:
        group = bed.shared_cpu.get(element)
        if group is None:
            return None
        return SharedCpuLock(
            f"the guests of {group}", f"shared_cpu.{group}.gate", f"shared_cpu.{group}.resource"
        )
    if kind in SHARED_CPU_FAMILY_KINDS:
        return BUSYBOX_FAMILY_LOCK
    # Only a bed unix host can be a non-console guest on test4: the Zephyr
    # guests are console cells, and a hermetic cell's element is not in the
    # bed lab data at all.
    if kind != BED_UNIX:
        return None
    if lab_entry(element, tech=BED_TECH).get("hop") == TEST4_GUESTS_HOP:
        return TEST4_GUESTS_LOCK
    return None


@contextmanager
def serialized_shared_cpu(lock: SharedCpuLock, lock_dir: Path | None = None) -> "Iterator[None]":
    """Hold the shared-CPU *lock* EXCLUSIVELY for the duration of the block.

    One item of *lock*'s guests at a time across every session's workers — the
    runtime-lock translation of the integration tree's family ``xdist_group``.
    Unlike :func:`serialized_console` there is no held-path record and no
    transport sweep on exit: an interrupted item on these guests leaves nothing
    wedged (none of them is a single-client console), so the only job here is
    the flock itself, and closing the fds releases that even through a
    pytest-timeout signal. A cell that also takes the console lock takes this
    one first (``tests/conformance/conftest.py``'s console fixture depends on
    the shared-CPU one).
    """
    with console_access(
        lock_dir,
        exclusive=True,
        gate_name=lock.gate_name,
        resource_name=lock.resource_name,
    ):
        yield


@contextmanager
def serialized_console(
    lock_dir: Path | None = None, *, device: "str | None" = None
) -> "Iterator[None]":
    """Hold the console of *device* EXCLUSIVELY for the duration of the block.

    Which file that is (:func:`_console_line`): the lease of *device*'s copy where this
    process holds one, which is then not locked again; a line of *device*'s own where the
    bed belongs to this run; else, and always without a bed file, the one console lock.

    Three things in one context manager because their ORDER is the contract
    and a caller that got it wrong would still look right:

    1. the writer-fair EXCLUSIVE hold (``console_access``), so no other worker
       of any session can be on any single-client console;
    2. the record of WHICH lock file is held, which is the only thing
       :func:`unhonored_console_lock` will accept as evidence;
    3. ``abort_console_transports()`` on the way out, WHILE THE LOCK IS STILL
       HELD. That sweep exists because ``pytest-timeout``'s signal can abort a
       test before its ``close()`` runs, leaving the guest's one client slot
       occupied by a transport nobody owns; releasing the lock first would
       hand the next holder a console that is still taken.
    """
    with _console_line(lock_dir, device) as path:
        _HELD.append(path)
        try:
            yield
        finally:
            try:
                abort_console_transports()
            finally:
                _HELD.pop()


@contextmanager
def _console_line(lock_dir: Path | None, device: "str | None") -> "Iterator[Path]":
    """Hold *device*'s console line for the block, and yield the file whose lock holds it."""
    lease = None if device is None else leased_lock(device)
    if lease is not None:
        yield lease
        return
    gate_name, resource_name = GATE_NAME, RESOURCE_NAME
    bed = bed_file()
    if device is not None and bed is not None and bed.own_bed:
        gate_name, resource_name = f"console.{device}.gate", f"console.{device}.resource"
    root = lock_dir_or_root(lock_dir)
    with console_access(root, exclusive=True, gate_name=gate_name, resource_name=resource_name):
        yield root / resource_name


def unhonored_console_lock() -> "str | None":
    """Why this process is NOT holding the console exclusively, or None if it is.

    The outcome, not the intent -- the same distinction
    ``tests/integration/host/conftest.py``'s ``_unhonored_group`` draws when it
    refuses to accept the presence of an ``xdist_group`` marker as proof that
    xdist applied it. "The fixture ran" is this mechanism's version of that
    marker: a ``console_access`` that opened its files somewhere else, or that
    was replaced by a no-op, leaves every piece of local bookkeeping looking
    correct and the guest just as exposed.

    So the evidence is the KERNEL's. A second file descriptor on the same lock
    file is opened and asked for a NON-BLOCKING SHARED ``flock``: an exclusive
    hold anywhere on the machine refuses it. ``flock`` locks are tied to the
    open file description rather than to the process (measured on this VM: a
    second fd in the SAME process gets ``BlockingIOError: [Errno 11]``), which
    is what makes this readable from inside the holder.

    Returns the reason rather than a bool so the caller can say which file it
    was and not look it up a second time.
    """
    if not _HELD:
        return (
            "this process holds NO exclusive console lock -- "
            "tests/conformance/conftest.py's autouse console fixture did not run for "
            "this item, or did not recognise its cell as a single-client console one"
        )
    path = _HELD[-1]
    probe = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(probe, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return None
    else:
        fcntl.flock(probe, fcntl.LOCK_UN)
        return (
            f"the console lock file {path} is NOT actually locked, though this process "
            f"recorded a hold on it -- a shared flock on a second descriptor was granted "
            f"immediately, so nothing is stopping another worker from opening the same "
            f"console"
        )
    finally:
        os.close(probe)
