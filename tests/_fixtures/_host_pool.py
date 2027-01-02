"""Lease of one free Unix host from a small pool, across every session of this user.

A transfer/command test that needs *a* Unix host (not a specific one) leases
whichever pool member is free, spreading load off the historical favourite
(test1). Built on the same fd-flock idiom as ``_console_lock``: a non-blocking
``LOCK_EX`` on a per-host lock file claims it; closing the fd in ``finally``
releases it even if a pytest-timeout signal interrupts the holder.

A flock belongs to an open file description, so a process that asks again
for a host it already leases would wait on itself forever. The process keeps
a record of what it holds and refuses such a lease at once, naming the
holder.

Waiting for a host is not the test's work. The wait pauses pytest-timeout's
clock (:func:`~otto.utils.paused_alarm`), so a test that only queued behind
another worker is never reported as a timeout, and is bounded on its own by
:data:`LEASE_WAIT_SECONDS`: a host that never frees fails the lease with the
holder's process, call site, test and hold time, read from the record each
holder writes into its lock file.
"""

from __future__ import annotations

import fcntl
import json
import os
import sys
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from otto.utils import paused_alarm, wait_for
from tests._fixtures.bed_locks import lock_dir_or_root

# The unix-lab Unix peers with identical transfer backends. test3 is leased
# directly (no test1 hop — see the Phase-1 lab-data simplification).
UNIX_POOL: tuple[str, ...] = ("test1", "test2", "test3")

DOCKER_HOST = "test3"
"""The lab host whose docker daemon most of the suite's ``-e2e-`` compose stacks run on.

The docker e2e fixtures lease from test1 and test3, and the tunnel e2e brings
its stack up on test1; each holds the daemon's lease (``lease_unix_host``).
"""

_POLL_SECONDS = 0.05

LEASE_WAIT_SECONDS = 900.0
"""How long a lease waits for a busy host before it fails naming the holder.

The wait is outside the test's own timeout (the clock is paused), so this is
the only bound on it. A legitimate hold is one test's body (itself under
pytest-timeout) or one module-scoped fixture's module; fifteen minutes is
past both, so expiry means the holder is stuck, not slow.
"""

# What this process leases now: lock file -> who took it.
_HELD: dict[Path, str] = {}


def _caller() -> str:
    """The first frame outside this module and ``contextlib``: who is taking the lease."""
    frame = sys._getframe(1)
    while frame.f_code.co_filename in (__file__, contextmanager.__code__.co_filename):
        frame = frame.f_back
        if frame is None:
            return "an unknown caller"
    return f"{frame.f_code.co_name} ({frame.f_code.co_filename}:{frame.f_lineno})"


class SelfLeaseError(RuntimeError):
    """A lease asked only for hosts this process already holds: it would wait on itself."""


def lease_lock_path(element: str, lock_dir: Path | None = None) -> Path:
    """The file whose exclusive flock is the lease of ``element``."""
    return lock_dir_or_root(lock_dir) / f"unix_pool.{element}"


@contextmanager
def lease_unix_host(
    candidates: Sequence[str] = UNIX_POOL, *, lock_dir: Path | None = None
) -> Iterator[str]:
    """Lease the first free host in ``candidates``; yield its element name.

    The lock files live under :func:`~tests._fixtures.bed_locks.bed_lock_root`;
    ``lock_dir`` replaces it only for a test of this mechanism. Polls until a
    host another process holds is free, with the test's timeout paused and for
    at most :data:`LEASE_WAIT_SECONDS`, past which
    :class:`~otto.utils.WaitTimeoutError` names each holder. Holds an
    exclusive flock for the lease, released by closing the fd in ``finally``
    — correct even if a pytest-timeout signal interrupts the holder. A candidate this process
    already holds is skipped, and :class:`SelfLeaseError` is raised at once
    when every candidate is one.
    """
    paths = {element: lease_lock_path(element, lock_dir) for element in candidates}
    mine = {element: _HELD[path] for element, path in paths.items() if path in _HELD}
    caller = _caller()
    if mine and len(mine) == len(paths):
        held = ", ".join(f"{element} by {holder}" for element, holder in mine.items())
        raise SelfLeaseError(
            f"{caller} asked for a lease on {list(candidates)}, but this process already "
            f"holds every one of them ({held}); waiting would never end"
        )
    others = {element: path for element, path in paths.items() if element not in mine}
    claimed: list[tuple[str, Path, int]] = []

    def claim() -> bool:
        for element, path in others.items():
            fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o644)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(fd)  # busy — try the next candidate
                continue
            claimed.append((element, path, fd))
            return True
        return False

    with paused_alarm():
        wait_for(
            claim,
            LEASE_WAIT_SECONDS,
            interval=_POLL_SECONDS,
            on_timeout=lambda: (
                f"{caller} waited {LEASE_WAIT_SECONDS:g} s for a lease on {list(candidates)}, "
                f"and none came free. Held: {_holders(others)}"
            ),
        )
    element, path, fd = claimed[0]
    _HELD[path] = caller
    try:
        _record_holder(fd, caller)
        yield element
    finally:
        del _HELD[path]
        os.ftruncate(fd, 0)  # a busy file with no record is one being claimed right now
        os.close(fd)  # releases the flock


def _record_holder(fd: int, caller: str) -> None:
    """Write who holds the lease into its lock file, for a waiter that gives up to name."""
    record = {
        "pid": os.getpid(),
        "caller": caller,
        "test": os.environ.get("PYTEST_CURRENT_TEST"),
        "since": time.time(),
    }
    os.ftruncate(fd, 0)
    os.pwrite(fd, json.dumps(record).encode(), 0)


def _holders(paths: dict[str, Path]) -> str:
    """Each host in *paths* and the holder its lock file records, for a waiter's failure."""
    named = []
    for element, path in paths.items():
        try:
            record = json.loads(path.read_text() or "null")
        except (OSError, ValueError):
            record = None
        if not isinstance(record, dict):
            named.append(f"{element} by a process that has not recorded itself yet")
            continue
        test = f", test {record['test']}" if record.get("test") else ""
        held = max(0, int(time.time() - float(record.get("since", time.time()))))
        named.append(
            f"{element} by pid {record.get('pid')} ({record.get('caller')}{test}), "
            f"held for {held} s"
        )
    return "; ".join(named)


@contextmanager
def docker_host_lease() -> Iterator[str]:
    """Lease :data:`DOCKER_HOST` against every session of this user; yield its element.

    Every ``-e2e-`` stack on the docker host lives under this lock for its
    whole life, and ``tests/integration/conftest.py``'s orphan reaper takes it
    too, so the reap waits for a live stack instead of removing it. A stack on
    test1 holds test1's lease instead (``lease_unix_host``), which the reaper,
    test3's alone, never takes.
    """
    with lease_unix_host([DOCKER_HOST]) as element:
        yield element
