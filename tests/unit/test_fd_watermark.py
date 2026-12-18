"""Pins for the shared FD-watermark bracket (``tests/_fixtures/fd_watermark.py``).

Two halves. The behavior tests drive the bracket's generator body directly —
balanced fds pass, a leak past tolerance trips, garbage that only a
``gc.collect()`` would release is absorbed rather than blamed, and a
pre-bracket cycle cannot inflate the baseline into hiding a real leak. The
drift guard scans every consumer conftest in ``_CONSUMERS``: each must import
``_fd_watermark`` from the authority and must NOT re-grow a local copy — the
exact drift this consolidation retired (review §5.5: the integration copy
skipped the baseline ``gc.collect()``, silently inflating its tolerance, while
its docstring claimed "Same shape as…").
"""

import ast
import gc
import os
import select
import sys
from pathlib import Path

import pytest

from tests._fixtures import fd_watermark as fdw
from tests._fixtures.fd_watermark import FD_TOLERANCE, fd_watermark_bracket, open_fd_count
from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.hostless


def test_balanced_fds_pass() -> None:
    gen = fd_watermark_bracket()
    next(gen)
    fd = os.open(os.devnull, os.O_RDONLY)
    os.close(fd)
    with pytest.raises(StopIteration):
        next(gen)


def test_leak_past_tolerance_trips() -> None:
    gen = fd_watermark_bracket()
    next(gen)
    leaked = [os.open(os.devnull, os.O_RDONLY) for _ in range(FD_TOLERANCE + 1)]
    try:
        with pytest.raises(AssertionError, match="fd leak"):
            next(gen)
    finally:
        for fd in leaked:
            os.close(fd)


@pytest.mark.parametrize("policy", ["always", "on-suspicion"])
@pytest.mark.parametrize("tolerance", [0, FD_TOLERANCE])
def test_closing_an_unrelated_fd_cannot_hide_a_leak(policy: fdw.GcPolicy, tolerance: int) -> None:
    """Net growth is exactly the tolerance, but every new descriptor survives."""
    gen = fd_watermark_bracket(tolerance, gc_policy=policy)
    with Path(os.devnull).open("rb") as unrelated:
        next(gen)
        leaked = [os.dup(unrelated.fileno()) for _ in range(tolerance + 1)]
    try:
        with pytest.raises(AssertionError, match="fd leak") as failure:
            next(gen)
        for fd in leaked:
            assert f"{fd}: '/dev/null'" in str(failure.value)
    finally:
        for fd in leaked:
            os.close(fd)


def test_a_leak_names_the_descriptors_that_were_not_open_before() -> None:
    """The failure says what leaked, so a red run is read without a second run."""
    gen = fd_watermark_bracket(tolerance=0, gc_policy="on-suspicion")
    next(gen)
    leaked = os.open(os.devnull, os.O_RDONLY)
    try:
        with pytest.raises(AssertionError, match="fd leak") as failure:
            next(gen)
    finally:
        os.close(leaked)
    assert f"{leaked}: '/dev/null'" in str(failure.value), failure.value


_GO_BINDING = "_gojsonnet"


@pytest.fixture
def no_poller_yet(monkeypatch: pytest.MonkeyPatch) -> None:
    """A process whose Go runtime, if it has one, has opened no poller yet.

    Where ``gojsonnet`` is the installed binding this very process may hold the
    real runtime's poller already. The descriptors open now are hidden from
    the bracket's listing, so each test below starts from a process with none,
    and no poller is accounted.
    """
    here = frozenset(fdw.open_fds())
    listing = fdw.open_fds
    monkeypatch.setattr(
        fdw, "open_fds", lambda: {fd: t for fd, t in listing().items() if fd not in here}
    )
    monkeypatch.setattr(fdw, "_go_pollers_accounted", [])


@pytest.fixture
def go_binding_loaded(monkeypatch: pytest.MonkeyPatch, no_poller_yet: None) -> None:
    """A process that has the Go binding loaded and has accounted no poller yet."""
    monkeypatch.setitem(sys.modules, _GO_BINDING, object())


def _go_shaped_poller() -> tuple[select.epoll, int]:
    """One epoll descriptor that watches one eventfd.

    The kernel objects the Go runtime's network poller is made of, measured in
    a process that loaded ``_gojsonnet``: ``anon_inode:[eventpoll]`` whose
    ``fdinfo`` holds one ``tfd:`` line, naming an ``anon_inode:[eventfd]``.
    """
    poller = select.epoll()
    event = os.eventfd(0, os.EFD_NONBLOCK)
    poller.register(event, select.EPOLLIN)
    return poller, event


@pytest.mark.usefixtures("go_binding_loaded")
def test_the_go_runtimes_poller_is_not_charged_to_the_test_it_opens_in() -> None:
    """The runtime opens it once, when it chooses, and keeps it: no test leaked it."""
    gen = fd_watermark_bracket(tolerance=0, gc_policy="on-suspicion")
    next(gen)
    poller, event = _go_shaped_poller()
    try:
        with pytest.raises(StopIteration):
            next(gen)
    finally:
        poller.close()
        os.close(event)


@pytest.mark.usefixtures("go_binding_loaded")
def test_a_second_poller_in_the_same_process_is_charged() -> None:
    """The runtime has one poller. A second pair of the same shape is a leak."""
    opened: list[tuple[select.epoll, int]] = []
    try:
        first = fd_watermark_bracket(tolerance=0, gc_policy="on-suspicion")
        next(first)
        opened.append(_go_shaped_poller())
        with pytest.raises(StopIteration):
            next(first)
        second = fd_watermark_bracket(tolerance=0, gc_policy="on-suspicion")
        next(second)
        opened.append(_go_shaped_poller())
        with pytest.raises(AssertionError, match="fd leak"):
            next(second)
    finally:
        for poller, event in opened:
            poller.close()
            os.close(event)


@pytest.mark.usefixtures("go_binding_loaded")
def test_a_poller_open_before_the_bracket_spends_the_allowance() -> None:
    """A runtime whose poller is already open has none left to open.

    The pair is open at the baseline, so no bracket ever trips on it. Were the
    allowance left unspent, a pair of the same shape leaked later would be
    forgiven as the runtime's.
    """
    opened = [_go_shaped_poller()]
    try:
        gen = fd_watermark_bracket(tolerance=0, gc_policy="on-suspicion")
        next(gen)
        opened.append(_go_shaped_poller())
        with pytest.raises(AssertionError, match="fd leak"):
            next(gen)
    finally:
        for poller, event in opened:
            poller.close()
            os.close(event)


@pytest.mark.usefixtures("no_poller_yet")
def test_a_poller_is_charged_when_the_go_binding_is_not_loaded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a Go runtime in the process the same descriptors are somebody's leak."""
    monkeypatch.setitem(sys.modules, _GO_BINDING, None)
    gen = fd_watermark_bracket(tolerance=0, gc_policy="on-suspicion")
    next(gen)
    poller, event = _go_shaped_poller()
    try:
        with pytest.raises(AssertionError, match="fd leak"):
            next(gen)
    finally:
        poller.close()
        os.close(event)


@pytest.mark.usefixtures("go_binding_loaded")
def test_an_epoll_that_watches_something_else_is_charged() -> None:
    """An event loop's selector watches a socket or a pipe, never only an eventfd."""
    gen = fd_watermark_bracket(tolerance=0, gc_policy="on-suspicion")
    next(gen)
    poller = select.epoll()
    event = os.eventfd(0, os.EFD_NONBLOCK)
    read_end, write_end = os.pipe()
    poller.register(read_end, select.EPOLLIN)
    try:
        with pytest.raises(AssertionError, match="fd leak"):
            next(gen)
    finally:
        poller.close()
        for fd in (event, read_end, write_end):
            os.close(fd)


@pytest.mark.usefixtures("go_binding_loaded")
def test_a_descriptor_leaked_beside_the_go_poller_is_charged_and_named() -> None:
    """The poller is taken out of the count; what a test leaked beside it is not."""
    gen = fd_watermark_bracket(tolerance=0, gc_policy="on-suspicion")
    next(gen)
    poller, event = _go_shaped_poller()
    leaked = os.open(os.devnull, os.O_RDONLY)
    try:
        with pytest.raises(AssertionError, match="fd leak") as failure:
            next(gen)
    finally:
        poller.close()
        os.close(event)
        os.close(leaked)
    message = str(failure.value)
    assert f"{leaked}: '/dev/null'" in message, message
    assert "eventpoll" not in message, message
    assert "eventfd" not in message, message


@pytest.mark.usefixtures("go_binding_loaded")
def test_a_poller_opened_while_the_baseline_is_read_is_the_baselines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The runtime's threads can open the poller while the baseline is being read.

    The bracket used to read the baseline twice: a count, then a listing. When
    the poller opened between the two, the count lacked it and the listing had
    it, so the verdict charged two descriptors to the test and the report could
    name none of them: "19 -> 21 open fds ...: {}" (CI, PR #2102). Here the
    pair opens inside the baseline's read, which is where that race puts it;
    one snapshot must give both the count and the names.
    """
    opened: list[tuple[select.epoll, int]] = []
    listing = fdw.open_fds

    def racing_listing() -> dict[int, str]:
        if not opened:
            opened.append(_go_shaped_poller())  # the Go runtime, on its own thread
        return listing()

    monkeypatch.setattr(fdw, "open_fds", racing_listing)
    gen = fd_watermark_bracket(tolerance=0, gc_policy="on-suspicion")
    try:
        next(gen)
        with pytest.raises(StopIteration):
            next(gen)
    finally:
        for poller, event in opened:
            poller.close()
            os.close(event)


@pytest.mark.usefixtures("no_poller_yet")
def test_a_leak_on_a_reused_descriptor_number_is_named() -> None:
    """A number open at the baseline that now points elsewhere is a new descriptor."""
    reused = os.open(os.devnull, os.O_RDONLY)
    gen = fd_watermark_bracket(tolerance=0, gc_policy="on-suspicion")
    next(gen)
    read_end, write_end = os.pipe()
    os.dup2(read_end, reused)
    os.close(read_end)
    read_end = reused
    try:
        with pytest.raises(AssertionError, match="fd leak") as failure:
            next(gen)
    finally:
        os.close(read_end)
        os.close(write_end)
    message = str(failure.value)
    assert f"{read_end}: 'pipe:" in message, message
    assert f"{write_end}: 'pipe:" in message, message


def test_baseline_gc_keeps_prior_garbage_out_of_the_tolerance() -> None:
    """Garbage predating the bracket must not inflate the baseline.

    The drifted integration copy skipped the baseline ``gc.collect()``
    (review §5.5): fds held by a previous test's uncollected cycles counted
    into ``before``, and when the bracket's post-yield collect freed them the
    slack hid a REAL leak of the same size. Reproduce that exactly — a
    pre-bracket cycle of ``FD_TOLERANCE + 1`` fds plus an equally-sized real
    leak inside the bracket — and require the bracket to detect the retained descriptors.
    """

    class _FdHolder:
        def __init__(self) -> None:
            self.fd = os.open(os.devnull, os.O_RDONLY)
            self.me = self

        def __del__(self) -> None:
            os.close(self.fd)

    gc.disable()
    leaked: list[int] = []
    try:
        prior_cycle = [_FdHolder() for _ in range(FD_TOLERANCE + 1)]
        del prior_cycle  # unreachable, but only a collect frees the fds
        gen = fd_watermark_bracket()
        next(gen)
        leaked = [os.open(os.devnull, os.O_RDONLY) for _ in range(FD_TOLERANCE + 1)]
        with pytest.raises(AssertionError, match="fd leak"):
            next(gen)
    finally:
        gc.enable()
        for fd in leaked:
            os.close(fd)


def test_gc_only_garbage_is_absorbed_not_blamed() -> None:
    """FDs held only by an unreferenced reference cycle must not read as a leak.

    The bracket's job is to blame the TEST's descriptors, not the collector's
    timing: a post-yield ``gc.collect()`` frees the cycle's fds before the
    VERDICT is reached, so the bracket completes cleanly. Deliberately
    path-agnostic: the first post-yield collect and the retry arm are
    defense-in-depth for the same property (mutating either one away leaves
    the other absorbing the garbage — a behavior-preserving mutant, proven
    during Wave 14's mutation run), so this pins the property, not which
    pass pays for it.
    """

    class _FdHolder:
        """Holds one fd; closes it silently on finalization (no ResourceWarning,
        which the suite promotes to an error via the unraisable hook)."""

        def __init__(self) -> None:
            self.fd = os.open(os.devnull, os.O_RDONLY)
            self.me = self  # unreachable-by-refcount cycle (PEP 442 collectable)

        def __del__(self) -> None:
            os.close(self.fd)

    gc.disable()  # auto-gc between the probes below would vacuously pass this test
    try:
        gen = fd_watermark_bracket()
        next(gen)
        cycle = [_FdHolder() for _ in range(FD_TOLERANCE + 1)]
        baseline_probe = open_fd_count()
        del cycle
        # Positive control: the cycle's fds really are still open
        # (refcount alone can't free a cycle) …
        assert open_fd_count() == baseline_probe
        # … yet the bracket must absorb them via its gc pass instead of tripping.
        with pytest.raises(StopIteration):
            next(gen)
    finally:
        gc.enable()


def test_zero_tolerance_sees_a_single_descriptor() -> None:
    """The verdict boundary is where the arithmetic says it is.

    A tolerance of ONE still passes a
    one-descriptor leak, which is why ``tests/unit/host`` runs at zero. Pinned
    both ways with the same single descriptor: green at 1, red at 0.

    The descriptor here is a bare ``os.open`` held by a live local, i.e. the
    RETAINED class this bracket actually covers. It is deliberately not a
    stand-in for the unclosed-transport flake — that one is collectable, and
    the pre-verdict ``gc.collect()`` releases it before the count is taken
    (measured; see the module docstring of the authority).
    """
    for tolerance, should_trip in ((1, False), (0, True)):
        gen = fd_watermark_bracket(tolerance)
        next(gen)
        fd = os.open(os.devnull, os.O_RDONLY)
        try:
            if should_trip:
                with pytest.raises(AssertionError, match="fd leak"):
                    next(gen)
            else:
                with pytest.raises(StopIteration):
                    next(gen)
        finally:
            os.close(fd)


def test_on_suspicion_policy_does_not_collect_when_the_count_is_flat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The whole reason the unit lane can bracket every test for free.

    ``"always"`` pays two collects per test whether or not the test touches a
    descriptor — 3.3x on ``tests/unit/host``. ``"on-suspicion"`` pays none on
    the flat path, which is 1424 of that directory's 1426 tests. If a future
    edit reintroduces an unconditional collect the cost comes back silently,
    so count the calls rather than trust the branch.
    """
    calls = []
    monkeypatch.setattr(fdw.gc, "collect", lambda *a, **k: calls.append(1))

    gen = fd_watermark_bracket(0, gc_policy="on-suspicion")
    next(gen)
    with pytest.raises(StopIteration):
        next(gen)
    assert calls == [], f"flat boundary collected {len(calls)} time(s)"

    # Positive control for the same instrument: the eager policy DOES collect,
    # so an empty list above means "did not collect", not "did not measure".
    gen = fd_watermark_bracket(0)
    next(gen)
    with pytest.raises(StopIteration):
        next(gen)
    assert len(calls) == 2, f"eager policy collected {len(calls)} time(s), expected 2"


def test_on_suspicion_policy_collects_before_blaming_a_test() -> None:
    """Skipping the collects must not turn collector timing into a red build.

    The fast path's cheapness is only sound if suspicion still escalates: a
    new descriptor count over tolerance has to trigger a collect and a re-read before the
    verdict, or every cycle-held descriptor becomes a false leak. Same
    construction as the eager test above — a cycle only a collect can free —
    but through the policy that skips the unconditional passes.
    """

    class _FdHolder:
        def __init__(self) -> None:
            self.fd = os.open(os.devnull, os.O_RDONLY)
            self.me = self

        def __del__(self) -> None:
            os.close(self.fd)

    gc.disable()
    try:
        gen = fd_watermark_bracket(0, gc_policy="on-suspicion")
        next(gen)
        cycle = [_FdHolder() for _ in range(3)]
        del cycle
        with pytest.raises(StopIteration):
            next(gen)
    finally:
        gc.enable()


# The lanes whose conftests must consume the authority. A new leak-sensitive
# lane should be added here when it adopts the bracket.
_CONSUMERS = (
    "tests/e2e/tunnel_stability/conftest.py",
    "tests/e2e/chaos/conftest.py",
    "tests/integration/chaos/conftest.py",
    # Not a chaos lane like the three above: tests/unit/host is where the real
    # subprocess spawning lives, so it is where an unclosed transport is most
    # likely to be born (dab13a7b was). Adopted 2026-08-09.
    "tests/unit/host/conftest.py",
    # Marker-scoped rather than module-scoped: the hop tests are the ones that
    # open port forwards on a tunnel transport. Adopted 2026-08-10.
    "tests/integration/host/conftest.py",
    # The cut sweep's tree (#1399): its cases spawn a shell on a pty, as
    # tests/unit/host's do, and it brackets at the same measured settings.
    "tests/cut_sweep/conftest.py",
)


@pytest.mark.parametrize("conftest_rel", _CONSUMERS)
def test_consumers_import_the_authority_and_own_no_copy(conftest_rel: str) -> None:
    """A consumer may adopt the bracket either way, but never re-implement it.

    Two legitimate shapes. The chaos/stability lanes import the authority's
    ``_fd_watermark`` fixture wholesale, bracketing every test in the lane.
    ``tests/unit/host`` instead defines a local ``_fd_watermark`` that
    DELEGATES to ``fd_watermark_bracket`` for a measured subset of modules,
    because there the bracket is worth its two gc passes only on the tests that
    can actually spawn (see that conftest). Importing the fixture there would
    re-arm it for all 1426 tests, which is the cost being avoided.

    What both shapes must share is that the collect-baseline-collect-verdict
    body lives in the authority. A local definition is therefore allowed only
    if it calls ``fd_watermark_bracket``; a body that re-grows the logic is the
    drift this guard exists to stop (review §5.5).
    """
    tree = ast.parse((CHECKOUT_ROOT / conftest_rel).read_text())
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "tests._fixtures.fd_watermark"
        for alias in node.names
    }
    local_defs = [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "_fd_watermark"
    ]
    for node in local_defs:
        delegates = any(
            isinstance(stmt, ast.YieldFrom)
            and isinstance(stmt.value, ast.Call)
            and isinstance(stmt.value.func, ast.Name)
            and stmt.value.func.id == "fd_watermark_bracket"
            for stmt in ast.walk(node)
        )
        assert delegates, (
            f"{conftest_rel}:{node.lineno} re-defines _fd_watermark without a "
            "`yield from fd_watermark_bracket(...)` — the hand-rolled copies drifted apart "
            "once already (review §5.5); drive the authority's generator instead of "
            "re-growing its body"
        )
        # Merely CALLING the authority is not delegation, which is why the
        # check above insists on ``yield from``: `next(fd_watermark_bracket())`
        # followed by a bare `yield` runs the baseline and then throws the
        # generator away, bracketing nothing while reading as a consumer.
        autouse = any(
            keyword.arg == "autouse"
            and isinstance(keyword.value, ast.Constant)
            and keyword.value.value is True
            for decorator in node.decorator_list
            if isinstance(decorator, ast.Call)
            for keyword in decorator.keywords
        )
        assert autouse, (
            f"{conftest_rel}:{node.lineno} defines _fd_watermark without autouse=True, so "
            "the lane runs with no bracket unless a test asks for one by name — which none "
            "do. The imported-fixture shape carries autouse in the authority; a local one "
            "has to declare it"
        )
    assert "_fd_watermark" in imported or local_defs, (
        f"{conftest_rel} neither imports _fd_watermark from "
        "tests/_fixtures/fd_watermark.py nor defines a delegating one — the lane runs "
        "with no FD bracket"
    )
    if local_defs:
        assert "fd_watermark_bracket" in imported, (
            f"{conftest_rel} defines a local _fd_watermark but does not import "
            "fd_watermark_bracket from the authority"
        )


@pytest.mark.usefixtures("go_binding_loaded")
def test_go_poller_can_finish_opening_after_the_baseline() -> None:
    with select.epoll() as poller:
        gen = fd_watermark_bracket(tolerance=0, gc_policy="on-suspicion")
        next(gen)
        event = os.eventfd(0, os.EFD_NONBLOCK)
        try:
            poller.register(event, select.EPOLLIN)
            with pytest.raises(StopIteration):
                next(gen)
        finally:
            os.close(event)


@pytest.mark.usefixtures("go_binding_loaded")
def test_go_poller_registers_just_after_teardown_reads_fdinfo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gen = fd_watermark_bracket(tolerance=0, gc_policy="on-suspicion")
    next(gen)
    with select.epoll() as poller:
        event = os.eventfd(0, os.EFD_NONBLOCK)
        read = fdw._epoll_watched

        def register_after_read(fd: int) -> list[int]:
            watched = read(fd)
            if not watched:
                poller.register(event, select.EPOLLIN)
            return watched

        monkeypatch.setattr(fdw, "_epoll_watched", register_after_read)
        try:
            with pytest.raises(StopIteration):
                next(gen)
        finally:
            os.close(event)


@pytest.mark.usefixtures("go_binding_loaded")
@pytest.mark.parametrize(("event_first", "flags"), [(True, 0), (True, os.EFD_NONBLOCK), (False, 0)])
def test_application_poller_is_charged(event_first, flags):
    gen = fd_watermark_bracket(tolerance=0, gc_policy="on-suspicion")
    if event_first:
        event = os.eventfd(0, flags)
        next(gen)
        poller = select.epoll()
    else:
        poller = select.epoll()
        next(gen)
        event = os.eventfd(0, flags)
    try:
        poller.register(event, select.EPOLLIN)
        with pytest.raises(AssertionError, match="fd leak"):
            next(gen)
    finally:
        poller.close()
        os.close(event)


@pytest.mark.parametrize("unlink", [True, False])
def test_an_open_file_keeps_its_identity_across_name_changes(tmp_path, unlink):
    path = tmp_path / "original"
    with path.open("wb"):
        gen = fd_watermark_bracket(tolerance=0, gc_policy="on-suspicion")
        next(gen)
        if unlink:
            path.unlink()
        else:
            path.rename(tmp_path / "renamed")
        with pytest.raises(StopIteration):
            next(gen)


@pytest.mark.usefixtures("go_binding_loaded")
@pytest.mark.parametrize("before", [True, False])
def test_replacement_epoll_cannot_explain_original_snapshot(monkeypatch, before):
    gen = fd_watermark_bracket(tolerance=0, gc_policy="on-suspicion")
    next(gen)
    with select.epoll() as original:
        event = os.eventfd(0, os.EFD_NONBLOCK)
        read = fdw._epoll_watched
        replaced = False

        def replace_at_read(fd):
            nonlocal replaced
            watched = None if before else read(fd)
            if not replaced:
                replaced = True
                with select.epoll() as replacement:
                    os.dup2(replacement.fileno(), original.fileno())
                    replacement.register(event, select.EPOLLIN)
            return read(fd) if before else watched

        monkeypatch.setattr(fdw, "_epoll_watched", replace_at_read)
        try:
            with pytest.raises(AssertionError, match="fd leak"):
                next(gen)
            assert replaced
        finally:
            os.close(event)


def test_a_leaked_regular_file_is_named(tmp_path):
    path = tmp_path / "leaked-file"
    gen = fd_watermark_bracket(tolerance=0, gc_policy="on-suspicion")
    next(gen)
    with path.open("wb"), pytest.raises(AssertionError, match="leaked-file"):
        next(gen)
