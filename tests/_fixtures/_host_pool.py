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

Waiting in the queue for a host is OFF the per-test clock (#1730). Most
leases are taken in a test's body, and pytest-timeout times exactly the body
(``timeout_func_only``), so the more workers queue for one host, the more of a
test's budget the queue used to eat, on CPUs that were idle meanwhile. The
wait now runs under :func:`otto.utils.suspended_alarm`: the clock stops while
the lease polls and resumes, with what it had left, once a host is held. The
work under the lease stays on the clock, so a hang there still fails at the
test's timeout. The queue has its own bound instead,
:func:`~tests._fixtures.bed_locks.bed_lock_wait` (``BED_LOCK_WAIT``, 1200 s by
default). Each holder writes who it is (its ``PYTEST_CURRENT_TEST``, else its
caller, and its pid) into the lock file it holds, so a wait that runs out
names the holder it waited on.

Two clocks are not paused. pytest's ``faulthandler_timeout`` (300 s, the
whole item) keeps running, so a test that queues longer than that prints every
thread's stack once. The dump is diagnostic only and does not fail the test.
A lane's own cap (``LANE_TIMEOUT``) bounds everything. The scripts that lease
(``scripts/bed_reap.py``, ``scripts/refresh_docs_captures.py``) have no
per-test timer to pause, but their wait is bounded by ``BED_LOCK_WAIT`` too.
"""

from __future__ import annotations

import fcntl
import os
import stat
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path

from otto.utils import suspended_alarm, wait_for
from tests._fixtures.bed_locks import BED_LOCK_WAIT_ENV, bed_lock_wait, lock_dir_or_root

# The unix-lab Unix peers with identical transfer backends. test3 is leased
# directly (no test1 hop — see the Phase-1 lab-data simplification).
UNIX_POOL: tuple[str, ...] = ("test1", "test2", "test3")

DOCKER_HOST = "test3"
"""The lab host whose docker daemon most of the suite's ``-e2e-`` compose stacks run on.

The docker e2e fixtures lease from test1 and test3, and the tunnel e2e brings
its stack up on test1; each holds the daemon's lease (``lease_unix_host``).
"""

_POLL_SECONDS = 0.05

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


# Lock files live under a predictable /tmp path, and a claim now writes into
# the one it holds: never through a link to somewhere else.
_OPEN_FLAGS = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW


class LockFileError(RuntimeError):
    """A lock file is not a plain file of this user's, so the lease will not write into it."""


def _check_lock_file(fd: int, path: Path) -> None:
    """Refuse a lock file that is not a regular, single-link file this user owns."""
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
        raise LockFileError(
            f"{path} is not a regular, single-link file owned by uid {os.getuid()}; "
            "the lease will not write its holder into it"
        )


def _holder_of(path: Path) -> str:
    """What the holder of *path* wrote into it, or why there is nothing to quote.

    Read after the queue's bound ran out, with the caller's timer still set
    aside, so nothing here may block: the open does not wait (a FIFO planted
    at the path would), and a file the lease would refuse to write is not read
    either.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as e:
        return f"an unknown holder ({e.strerror})"
    try:
        _check_lock_file(fd, path)
        holder = os.read(fd, 65536).decode(errors="replace").strip()
    except (OSError, LockFileError) as e:
        return f"an unknown holder ({e})"
    finally:
        os.close(fd)
    return holder or "an unknown holder"


def _release(path: Path, fd: int) -> None:
    """Clear the holder record, then close *fd*, which releases the flock."""
    _HELD.pop(path, None)
    try:
        with suppress(OSError):
            os.ftruncate(fd, 0)  # still holding the flock: no claimer can be writing
    finally:
        os.close(fd)


@contextmanager
def lease_unix_host(
    candidates: Sequence[str] = UNIX_POOL, *, lock_dir: Path | None = None
) -> Iterator[str]:
    """Lease the first free host in ``candidates``; yield its element name.

    The lock files live under :func:`~tests._fixtures.bed_locks.bed_lock_root`;
    ``lock_dir`` replaces it only for a test of this mechanism. Polls until a
    host another process holds is free, with the caller's ``SIGALRM`` timer
    suspended (the module docstring says why), and raises
    :class:`~otto.utils.WaitTimeoutError` naming each candidate's holder when
    none is free within ``BED_LOCK_WAIT``. Holds an exclusive flock for the
    lease, released by closing the fd in ``finally`` — correct even if a
    pytest-timeout signal interrupts the holder, including one that fires as
    the suspended timer is put back. A candidate this process already holds is
    skipped, and :class:`SelfLeaseError` is raised at once when every
    candidate is one.
    """
    caller = _caller()
    root = lock_dir_or_root(lock_dir)
    paths = {element: root / f"unix_pool.{element}" for element in candidates}
    mine = {element: _HELD[path] for element, path in paths.items() if path in _HELD}
    if mine and len(mine) == len(paths):
        held = ", ".join(f"{element} by {holder}" for element, holder in mine.items())
        raise SelfLeaseError(
            f"{caller} asked for a lease on {list(candidates)}, but this process already "
            f"holds every one of them ({held}); waiting would never end"
        )
    wait = bed_lock_wait()
    holder = f"{os.environ.get('PYTEST_CURRENT_TEST') or caller} (pid {os.getpid()})\n"
    claimed: list[tuple[str, Path, int]] = []

    def claim() -> bool:
        """One non-blocking pass over the candidates; True once one is held."""
        for element, path in paths.items():
            if element in mine:
                continue
            fd = os.open(str(path), _OPEN_FLAGS, 0o644)
            try:
                _check_lock_file(fd, path)
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)  # busy — try the next candidate
                continue
            except BaseException:
                os.close(fd)
                raise
            # Recorded before anything else can fail, so the finally below releases it.
            claimed.append((element, path, fd))
            _HELD[path] = caller
            os.ftruncate(fd, 0)
            os.pwrite(fd, holder.encode(), 0)
            return True
        return False

    def expired() -> str:
        waited_on = "; ".join(
            f"{element} held by {_holder_of(path)}"
            for element, path in paths.items()
            if element not in mine
        )
        return (
            f"{caller} waited {wait:g}s ({BED_LOCK_WAIT_ENV}) for a lease on "
            f"{list(candidates)} and none came free: {waited_on}"
        )

    try:
        with suspended_alarm():
            wait_for(claim, wait, interval=_POLL_SECONDS, on_timeout=expired)
        yield claimed[0][0]
    finally:
        for _element, path, fd in claimed:
            _release(path, fd)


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
