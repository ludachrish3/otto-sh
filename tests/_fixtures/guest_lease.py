"""Which copy of a bed guest an item uses, and the entry that reaches it.

A bed may start several copies of one guest (``scripts/bed/guest_copies.py``) and says so in
its bed file, which ``OTTO_BED_FILE`` names. With no file there is one guest of each, its entry
is the lab file's, and nothing here locks or opens anything.

With copies, an item leases one for its whole life (:func:`lease_copy`), and :func:`bed_entry`
gives the entry to open. It refuses a guest that has copies and no lease of this process, so a
caller that nobody gave a copy fails instead of sharing copy 1 unseen. An ``otto`` child gets no
bed file and reads the lab file, which is copy 1: whoever starts one holds copy 1
(:func:`require_first_copy`).

The lease is a host lease of the existing pool (``_host_pool``), named ``<element>.<number>``.
"""

from __future__ import annotations

import functools
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from otto.utils import WaitTimeoutError, wait_for
from scripts.bed.guest_copies import BedFile, Copy, overlay, read
from tests._ambient_env import ambient
from tests._fixtures._host_pool import lease_lock_path, lease_unix_host
from tests._fixtures.labdata import flat_hosts, host_data_as

BED_FILE_ENV = "OTTO_BED_FILE"

ORPHAN_RESET_S = 60.0
"""The bound on the wait for a console that a killed holder's reset still has open. Longer than the
reset's own limit on its remote client (``scripts/lab_health.py``)."""

# What this process leases now: element -> the copy, and the lock file that holds it.
_LEASED: "dict[str, tuple[Copy, Path]]" = {}


class UnleasedCopyError(RuntimeError):
    """A guest with copies was asked for by a caller that does not hold the copy it needs."""


@functools.cache
def bed_file() -> "BedFile | None":
    """The bed file ``OTTO_BED_FILE`` names, read once; ``None`` when no file is named.

    A named file that cannot be read raises (``OSError`` or ``ValueError``).
    """
    path = ambient(BED_FILE_ENV, "")
    return read(Path(path)) if path else None


def copies_of(element: str) -> "tuple[Copy, ...]":
    """The copies of *element*, in order of number; empty where it has only the one guest."""
    bed = bed_file()
    if bed is None:
        return ()
    copies = sorted((c for c in bed.copies if c.element == element), key=lambda c: c.number)
    if len(copies) <= 1:
        return ()
    numbers = [c.number for c in copies]
    if numbers != list(range(1, len(copies) + 1)):
        raise ValueError(f"the bed file numbers the copies of {element} {numbers}, not from 1 on")
    return tuple(copies)


def leased(element: str) -> "Copy | None":
    """The copy of *element* this process holds, or ``None``."""
    held = _LEASED.get(element)
    return None if held is None else held[0]


def leased_lock(element: str) -> "Path | None":
    """The lock file of the copy of *element* this process holds, or ``None``."""
    held = _LEASED.get(element)
    return None if held is None else held[1]


@contextmanager
def lease_copy(
    element: str, *, first_only: bool = False, lock_dir: "Path | None" = None
) -> "Iterator[Copy | None]":
    """Lease a free copy of *element* for the block, waiting for one; ``None`` where it has none.

    Copy 1 is tried last, so it stays free for those that can use no other. *first_only* asks
    for copy 1 alone. The lock is freed when its holder ends, killed or not.
    """
    copies = copies_of(element)
    if not copies:
        yield None
        return
    if element in _LEASED:
        raise RuntimeError(
            f"this process already holds copy {_LEASED[element][0].number} of {element}"
        )
    first, *others = copies
    wanted = {f"{element}.{c.number}": c for c in ([first] if first_only else [*others, first])}
    with lease_unix_host(list(wanted), lock_dir=lock_dir) as name:
        _LEASED[element] = (wanted[name], lease_lock_path(name, lock_dir))
        try:
            yield wanted[name]
        finally:
            del _LEASED[element]


def require_first_copy(element: str) -> None:
    """Refuse unless copy 1 is the guest a child reading the lab file may reach: *element* has
    no copies, or this process holds copy 1."""
    if not copies_of(element):
        return
    held = leased(element)
    if held is None or held.number != 1:
        holds = "no copy" if held is None else f"copy {held.number}"
        raise UnleasedCopyError(
            f"a child process reads the lab file, which is copy 1 of {element}, and this "
            f"process holds {holds} of it"
        )


def lab_entry(element: str, login: "str | None" = None, tech: str = "tech1") -> "dict[str, Any]":
    """*element*'s entry as the lab file has it (:func:`~tests._fixtures.labdata.host_data_as`).

    For what is read and never dialled: the cells, their routes and their facts.
    """
    return host_data_as(element, login, tech)


def bed_entry(element: str, login: "str | None" = None, tech: str = "tech1") -> "dict[str, Any]":
    """The entry to open *element* with: the lab's, laid over with the leased copy's addresses.

    Raises:
        UnleasedCopyError: *element* has copies and this process holds none of them.
    """
    entry = lab_entry(element, login, tech)
    if not copies_of(element):
        return entry
    held = leased(element)
    if held is None:
        raise UnleasedCopyError(
            f"{element} has copies and this process leases none: an item takes one before it "
            f"opens the guest (tests/conformance/conftest.py, _guest_copy)"
        )
    return overlay(entry, held)


def reset_leased_console(element: str) -> None:
    """Bring the console of the leased copy of *element* to its login prompt; nothing to do
    where no copy is leased.

    A holder that was killed can leave the console logged in, which otto refuses. The reset is
    the bed reap's (:func:`scripts.lab_health.reset_console`). A holder killed in the middle of its
    own reset leaves that reset's client on the line, which ends by itself: until it does, a console
    server says ``BUSY`` and QEMU's own listener nothing (``SILENT``), and both are asked again.

    Raises:
        RuntimeError: the console could not be brought to its login prompt.
    """
    held = leased(element)
    if held is None:
        return
    from scripts import lab_health

    host, hosts = {**bed_entry(element), "element": element}, flat_hosts("tech1")
    result: "dict[str, Any]" = {}

    def answered() -> bool:
        result.update(lab_health.reset_console(host, hosts))
        return result["status"] not in ("BUSY", "SILENT")

    with suppress(WaitTimeoutError):  # reported below, as any other failed reset
        wait_for(answered, ORPHAN_RESET_S, interval=1.0, on_timeout="the console stayed taken")
    if not result["ok"]:
        raise RuntimeError(
            f"the console of {element} copy {held.number} could not be reset: "
            f"{result['status']}, {result['info']} {result.get('detail', '')}".rstrip()
        )
