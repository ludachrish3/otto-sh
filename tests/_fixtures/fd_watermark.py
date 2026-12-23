"""The one FD-watermark bracket for the leak-sensitive lanes (Wave 14).

Three chaos/stability conftests (``tests/e2e/tunnel_stability``,
``tests/e2e/chaos``, ``tests/integration/chaos``) used to carry hand-rolled
copies of this fixture, and one drifted: the integration copy took its
baseline *without*
a ``gc.collect()``, inflating ``before`` by whatever garbage the previous
test left uncollected — a load-dependent false tolerance while its
docstring said "Same shape as…" (review §5.5). The shape that wins is the
tunnel-stability one: collect BEFORE the baseline so the count is the
test's own floor, collect again before the verdict, and give collector
timing one retry before failing.

``tests/unit/host`` adopted it too (2026-08-09), where the real subprocess
spawning lives — but on different terms, because the two knobs below were
measured there rather than inherited.

What this bracket can and cannot see
------------------------------------
It sees descriptors still open at the verdict, held by objects that SURVIVE a
``gc.collect()``. It does not see a descriptor that the collector can release,
because every path below collects before deciding — deliberately, so collector
timing cannot manufacture a red build (``test_gc_only_garbage_is_absorbed_not_blamed``).

That exclusion is load-bearing, so do not read this bracket as cover for the
unclosed-transport flake. Measured 2026-08-09 by mutating ``dab13a7b``'s fix
back out behind a probe test that asserts nothing: the bracket stayed GREEN at
``tolerance=0`` and the unraisable ResourceWarning plugin is what went red. A
leaked asyncio transport is collectable, so the pre-verdict collect closes its
pipe before the count is taken. The instruments for THAT class are the in-test
zero-tolerance measurement (``test_timed_out_exec_does_not_leak_its_pipe_fds``
counts descriptors with the loop still open and no collect in between) and the
armed transport detector; the ast-grep rule stops the API that made the leak
unfixable in the first place. This bracket is the standing net for descriptors
held by something still alive.

Tolerance
---------
The tolerance limits newly retained descriptors. Closing a descriptor from
the baseline cannot offset a new one. A number reused for the same target
is indistinguishable from the original in these snapshots. The value 4 was
chosen for the bed lanes, where a live SSH session and its channels move the
count around under the test's feet; it also means those lanes cannot see a
leak of four descriptors or fewer. A lane can only tighten to zero if its own
floor is genuinely flat. Under ``tests/unit/host`` it is: across 1426 tests,
measured over five runs and both orderings, exactly two tests moved the count
at all, and both were multiprocessing's one-off arena allocation rather than a
leak (see that lane's conftest).

GC policy
---------
``"always"`` is the original shape and costs two ``gc.collect()`` calls PER
TEST whether or not the test goes near a descriptor. On ``tests/unit/host``
that is 16.1s -> 54.0s (**3.3x**), which is why the first adoption tried to
buy it back by naming the modules that spawn.

``"on-suspicion"`` skips both collects on the fast path and only collects —
then re-reads — when the new descriptor count came back above tolerance. Same directory,
same 1426 tests: **16.1s, no measurable cost at all**, and it reports the same
two tests as the eager policy. That is the whole reason the unit lane needs no
allowlist: an instrument that is free can cover everything.

Both policies compare descriptor numbers and targets. Garbage from an
earlier test can close during the bracket without masking a new descriptor.

One read per side
-----------------
Each side of the bracket reads the descriptor table once, and the count and
the names both come from that read. The bracket used to count first and list
second, so any descriptor that appeared between the two reads of the baseline
(another thread's, such as the Go runtime's poller below) was missing from the
count and present in the names: the test was charged for it at the verdict,
and its failure could not name it. That is how PR #2102's changed-test repeat
went red with ``19 -> 21 open fds (tolerance 0); descriptors that were not open
before: {}`` on an x86_64 runner, where the binding was then the C++ one and no Go
runtime was loaded; what opened those two descriptors was not identified. With
one read per side a descriptor is in both the baseline's count and its names,
or in neither, and a number that now points somewhere else is named as new.

Descriptors a runtime owns
--------------------------
A failure names the descriptors that are open now and were not at the
baseline, so a red run says what leaked.

One pair is taken out of the count before the verdict: the network poller of
the Go runtime inside the ``gojsonnet`` binding, which the runtime opens once
per process when it chooses and never closes (:func:`go_runtime_poller` says
how it is recognised). It is not a tolerance: it is two named descriptors,
once per process, and a descriptor leaked beside them is still charged.

Consumers import ``_fd_watermark`` by name into their conftest — pytest
registers imported fixtures exactly as if defined there — or define a local
fixture that ``yield from``s the generator below when they need non-default
knobs. The authoritative list is ``_CONSUMERS`` in
``tests/unit/test_fd_watermark.py``, which pins the bracket's behavior and
fails if any consumer conftest re-grows a local copy of the logic.
"""

import gc
import os
import stat
import sys
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path
from typing import Literal

import pytest
from typing_extensions import override

FD_TOLERANCE = 4

GcPolicy = Literal["always", "on-suspicion"]

SPAWN_LANE_TOLERANCE = 0
"""The tolerance measured on ``tests/unit/host`` (that directory's conftest says how).

``tests/unit/host`` and ``tests/cut_sweep`` (a fresh shell on a fresh pty per
case, which the measurement did not include) both bracket at it, so a change
to the measured value reaches both."""

SPAWN_LANE_GC_POLICY: GcPolicy = "on-suspicion"
"""The collection policy measured on ``tests/unit/host``, for the same lanes."""


_FD_DIR = "/proc/self/fd"


def open_fd_count() -> int:
    """Number of file descriptors currently open in this process, the listing's own included.

    The bracket does not use it: its count is the length of its listing
    (:func:`open_fds`), so that the count and the names are one read.
    """
    return len(list(Path(_FD_DIR).iterdir()))


class _RegularFile(str):
    """Compare by device and inode, but report the path from this snapshot."""

    __slots__ = ("path",)

    path: str

    def __new__(cls, info: os.stat_result, path: str):
        target = super().__new__(cls, f"file:{info.st_dev}:{info.st_ino}")
        target.path = path
        return target

    @override
    def __repr__(self) -> str:
        return repr(self.path)


def open_fds() -> dict[int, str]:
    """Each descriptor open in this process and what it points at.

    The descriptor the listing itself held is closed by the time it is read
    back, and is left out, as is any other closed between the two reads.
    """
    # The bracket reads this twice per test on every test of its lanes, so it
    # takes the os calls: a third of pathlib's cost here (90us against 215us
    # for 18 descriptors), which buys back the second read.
    fds: dict[int, str] = {}
    for name in os.listdir(_FD_DIR):  # noqa: PTH208 — listed whole, so its descriptor is closed
        try:
            fd = int(name)
            target = os.readlink(f"{_FD_DIR}/{name}")  # noqa: PTH115 — see above
            if target.startswith("/"):
                info = os.fstat(fd)
                if stat.S_ISREG(info.st_mode):
                    target = _RegularFile(info, target)
            elif target == _EVENTFD and not os.get_blocking(fd):
                for line in Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines():
                    if line.startswith("eventfd-id:"):
                        target += line
                        break
            fds[fd] = target
        except OSError:
            continue
    return fds


_EPOLL = "anon_inode:[eventpoll]"
_EVENTFD = "anon_inode:[eventfd]"
_WAKEUP = _EVENTFD + "eventfd-id:"
_GO_BINDING = "_gojsonnet"

_go_pollers_accounted: list[frozenset[int]] = []
"""The Go runtime's poller, once a bracket in this process has taken it out of a count."""


def _epoll_watched(fd: int) -> list[int]:
    """The descriptors the epoll descriptor *fd* watches, from its ``fdinfo``."""
    try:
        text = Path(f"/proc/self/fdinfo/{fd}").read_text()
    except OSError:
        return []
    return [int(line.split()[1]) for line in text.splitlines() if line.startswith("tfd:")]


def _poller_outstanding() -> bool:
    return not _go_pollers_accounted and sys.modules.get(_GO_BINDING) is not None


def go_runtime_poller(new: dict[int, str]) -> frozenset[int]:
    """The Go runtime's network poller among the descriptors *new*, or nothing.

    The Go runtime that lives inside the ``gojsonnet`` binding opens two
    descriptors of its own, once per process, and keeps them for the life of
    the process: an epoll descriptor and the eventfd that wakes it. It opens
    them on its own threads at a moment no test controls. On the aarch64 dev VM
    that is within two seconds of the import, with no evaluation at all. On an
    x86_64 CI runner the moment is not measured: two sightings of a leak of
    this size were charged to a test in a later file, so it can be that late.
    Whichever test is running then did not leak them.

    They are recognised by all of: the Go binding is loaded in this process, no
    bracket in this process has accounted a poller before (the runtime has
    one, and a bracket that finds it open at its baseline accounts it too),
    and *new* holds an epoll descriptor whose ``fdinfo`` names exactly one
    watched descriptor, an eventfd that is also in *new*. An event loop's selector watches a
    socket or a pipe, so a leaked loop does not have this shape.
    """
    if not _poller_outstanding():
        return frozenset()
    eventfds = {fd for fd, target in new.items() if target.startswith(_WAKEUP)}
    for fd, target in new.items():
        if target != _EPOLL:
            continue
        watched = _epoll_watched(fd)
        if len(watched) == 1 and watched[0] in eventfds:
            return frozenset({fd, watched[0]})
    return frozenset()


def _settled_poller(
    current: dict[int, str], new: dict[int, str], *, settle: bool
) -> frozenset[int]:
    """Allow a pending epoll registration to become visible before judging a leak.

    Keep the verdict snapshot fixed. Only an observed kernel watch can exempt
    a descriptor, even if registration finishes after the first fdinfo read.
    """
    # Go opens epoll first. Its wakeup event must be new, even if epoll
    # was already open at baseline. Never admit a later replacement.
    candidates = {fd: target for fd, target in current.items() if fd in new or target == _EPOLL}
    if not _poller_outstanding() or not any(t.startswith(_WAKEUP) for t in new.values()):
        return frozenset()
    if not settle:
        return go_runtime_poller(candidates)
    from otto.utils import WaitTimeoutError, wait_for

    # Hold the kernel objects while waiting. A reused fd number and an
    # identical /proc link do not establish that this was the same epoll.
    with ExitStack() as held:
        pinned = {}
        for fd, target in candidates.items():
            if target != _EPOLL and not target.startswith(_WAKEUP):
                continue
            try:
                copy = os.dup(fd)
            except OSError:
                return frozenset()
            held.callback(os.close, copy)
            pinned[fd] = copy
        poller: frozenset[int] = frozenset()

        def registered() -> bool:
            nonlocal poller
            latest = open_fds()
            stable = {
                (copy if candidates[fd] == _EPOLL else fd): candidates[fd]
                for fd, copy in pinned.items()
                if latest.get(fd) == candidates[fd]
            }
            observed = go_runtime_poller(stable)
            poller = frozenset(
                fd for fd, copy in pinned.items() if copy in observed or fd in observed
            )
            return bool(poller)

        try:
            wait_for(registered, 1.0, interval=0.01, on_timeout="no Go poller registration")
        except WaitTimeoutError:
            return frozenset()
        return poller


def _new_fds(known: dict[int, str]) -> tuple[dict[int, str], dict[int, str]]:
    """Read once and keep descriptors absent from the baseline or pointing elsewhere."""
    current = open_fds()
    return current, {fd: target for fd, target in current.items() if known.get(fd) != target}


def fd_watermark_bracket(
    tolerance: int = FD_TOLERANCE, *, gc_policy: GcPolicy = "always"
) -> Iterator[None]:
    """Generator body of the bracket, driveable directly by unit tests.

    See the module docstring for what the two knobs cost and what they buy.
    Both policies reach the same verdict expression; they differ only in
    whether the collects happen unconditionally or only once the new descriptor count
    has already looked wrong.
    """
    if gc_policy == "always":
        gc.collect()
    # One snapshot per side gives both the count and the names. A count and a
    # listing read separately disagree whenever another thread (the Go
    # runtime's, for one) opens a descriptor between the two reads, and the
    # verdict then charges the test for descriptors the report cannot name.
    known = open_fds()
    already_open = go_runtime_poller(known)
    if already_open:
        # The runtime has one poller and it is open: nothing later is its.
        _go_pollers_accounted.append(already_open)
    yield
    if gc_policy == "always":
        gc.collect()
    current, new = _new_fds(known)
    if len(new) > tolerance:
        # Give unreachable objects a chance to release their descriptors.
        gc.collect()
        current, new = _new_fds(known)
    # The baseline can fall between opening the epoll fd and its eventfd.
    poller = _settled_poller(current, new, settle=len(new) > tolerance)
    if poller:
        _go_pollers_accounted.append(poller)
        for fd in poller:
            new.pop(fd, None)
    assert len(new) <= tolerance, (
        f"local fd leak across test: {len(new)} new open fds (tolerance {tolerance}); "
        f"descriptors that were not open before: {new}"
    )


@pytest.fixture(autouse=True)
def _fd_watermark() -> Iterator[None]:
    """Local-side leak bracket: limit new descriptors still open after teardown.
    Autouse and dependency-free, so pytest instantiates it BEFORE (and
    finalizes it AFTER) the lane's host/lab fixtures — the bracket wraps
    their whole lifetime. One gc pass before the baseline keeps the
    previous test's uncollected garbage out of the baseline; one more before
    the verdict (with a single retry) absorbs collector timing."""
    yield from fd_watermark_bracket()
