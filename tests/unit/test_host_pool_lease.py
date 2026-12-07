"""Host-pool lease mechanics across processes and sessions (no VM — flock over a tmp dir)."""

from __future__ import annotations

import ast
import fcntl
import getpass
import multiprocessing as mp
import os
import subprocess
import sys
import tempfile
import textwrap
import time
import xml.etree.ElementTree as ET
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import NamedTuple

import pytest

from otto.errors import OttoError
from otto.utils import WaitTimeoutError, wait_for
from scripts.process_group import drain_after_kill, group_alive
from tests._fixtures import _host_pool
from tests._fixtures._host_pool import (
    DOCKER_HOST,
    UNIX_POOL,
    SelfLeaseError,
    docker_host_lease,
    lease_unix_host,
)
from tests._fixtures.bed_locks import (
    BED_LOCK_ROOT_ENV,
    BED_LOCK_WAIT_ENV,
    DEFAULT_BED_LOCK_WAIT,
    bed_lock_root,
    bed_lock_wait,
)
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.process_group import abort_group_in_turn, start_dumping_group
from tests._fixtures.root_conftest_pytester import outer_session_free_env


def test_lease_yields_a_pool_member(tmp_path: Path) -> None:
    with lease_unix_host(lock_dir=tmp_path) as element:
        assert element in UNIX_POOL


def test_two_leases_pick_distinct_hosts(tmp_path: Path) -> None:
    with lease_unix_host(lock_dir=tmp_path) as a, lease_unix_host(lock_dir=tmp_path) as b:
        assert a != b  # second lease skips the busy first host


@pytest.mark.serial_timing
def test_lease_releases_on_exit(tmp_path: Path) -> None:
    with lease_unix_host(["test1"], lock_dir=tmp_path) as a:
        assert a == "test1"
    # test1 is free again — re-leasing the single-host pool succeeds immediately
    start = time.monotonic()
    with lease_unix_host(["test1"], lock_dir=tmp_path) as b:
        assert b == "test1"
    assert time.monotonic() - start < 1.0


def _hold(lock_dir: str, secs: float, q) -> None:
    with lease_unix_host(["test1"], lock_dir=Path(lock_dir)):
        q.put("held")
        time.sleep(secs)


def test_lease_is_cross_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A second process blocks until the first releases (cross-process safety)."""
    monkeypatch.setenv(BED_LOCK_WAIT_ENV, "60")  # far past the hold, whatever the run set
    q = mp.Queue()
    p = mp.Process(target=_hold, args=(str(tmp_path), 0.5, q))
    p.start()
    assert q.get(timeout=5) == "held"
    start = time.monotonic()
    with lease_unix_host(["test1"], lock_dir=tmp_path):
        waited = time.monotonic() - start
    p.join()
    assert waited >= 0.3  # had to wait for the other process to release


# Each session first waits at a barrier until the other has arrived, so both
# ask for the lease at the same moment however long xdist takes to start a
# worker. Without the barrier a -n0 session can finish its hold before the
# xdist worker exists, and two separate lock files would still log in order.
_HOLD = textwrap.dedent("""
    import os, time
    from pathlib import Path
    from otto.utils import wait_for
    from tests._fixtures._host_pool import docker_host_lease

    def test_hold():
        barrier = Path(os.environ["HOLD_BARRIER"])
        with barrier.open("a") as f:
            f.write("ready\\n")
        wait_for(
            lambda: barrier.read_text().count("ready") == 2,
            30,
            interval=0.01,
            on_timeout="the other session never reached the barrier",
        )
        with docker_host_lease():
            log = Path(os.environ["HOLD_LOG"])
            with log.open("a") as f:
                f.write(f"start {time.monotonic_ns()}\\n")
            time.sleep(1.5)
            with log.open("a") as f:
                f.write(f"end {time.monotonic_ns()}\\n")
""")


class _Session(NamedTuple):
    cmd: list[str]
    proc: subprocess.Popen[bytes]
    log: Path


def _start_session(
    cmd: list[str], *, env: dict[str, str], cwd: Path, log: Path, stack: ExitStack
) -> _Session:
    """Start a child pytest session that can dump its stacks, its output in *log*.

    The group is started by
    :func:`~tests._fixtures.process_group.start_dumping_group`; *stack* kills
    whatever is left of it on the way out.
    """
    sink = stack.enter_context(log.open("wb"))
    proc = start_dumping_group(cmd, env=env, cwd=cwd, sink=sink)
    stack.callback(_kill_session, proc)
    return _Session(cmd, proc, log)


def _kill_session(proc: subprocess.Popen[bytes]) -> None:
    drain_after_kill(proc)


def _outputs(runs: list[_Session]) -> str:
    return "\n".join(f"--- {' '.join(r.cmd)}\n{r.log.read_text()}" for r in runs)


def _wait_for_sessions(runs: list[_Session], timeout: float) -> list[int]:
    """Return the sessions' exit codes, or fail with the stacks of the ones still running.

    Every process of a session still running at *timeout* is aborted in turn
    (:func:`~tests._fixtures.process_group.abort_group_in_turn`), so the
    failure shows where each was stuck instead of only that one was.
    """
    try:
        wait_for(
            lambda: all(r.proc.poll() is not None for r in runs),
            timeout,
            on_timeout=f"a child session was still running after {timeout}s",
        )
    except WaitTimeoutError as e:
        hung = [r.proc for r in runs if r.proc.poll() is None]
        survivors = [pid for proc in hung for pid in abort_group_in_turn(proc.pid)]
        for proc in hung:
            if proc.pid not in survivors:
                proc.wait()  # dead already: reap it
        cut = f"; {survivors} outlived SIGABRT, so a dump may be cut short" if survivors else ""
        pytest.fail(
            f"{e}; SIGABRT made each of its processes dump its threads{cut}:\n{_outputs(runs)}"
        )
    return [r.proc.returncode for r in runs]


_WEDGES = {
    # The worker never finishes its test.
    "in_the_test": (
        "test_wedge.py",
        """
        import time
        from pathlib import Path

        def test_wedged_in_the_worker():
            Path({started!r}).touch()
            time.sleep(600)
        """,
        "test_wedged_in_the_worker",
    ),
    # The test passes; both processes hang at exit, after pytest disarmed its faulthandler.
    "after_unconfigure": (
        "conftest.py",
        """
        import atexit, time
        from pathlib import Path

        def _wedged_at_exit():
            Path({started!r}).touch()
            time.sleep(600)

        atexit.register(_wedged_at_exit)
        """,
        "_wedged_at_exit",
    ),
}


@pytest.mark.parametrize("wedge", sorted(_WEDGES))
def test_a_hung_session_fails_with_its_stacks(tmp_path: Path, wedge: str) -> None:
    """A child xdist session that never ends is aborted, and where it hangs is the failure."""
    filename, source, frame = _WEDGES[wedge]
    started = tmp_path / "started"
    (tmp_path / filename).write_text(textwrap.dedent(source.format(started=str(started))))
    if not (tmp_path / "test_wedge.py").exists():
        (tmp_path / "test_wedge.py").write_text("def test_passes():\n    pass\n")
    cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "addopts="]
    with ExitStack() as stack:
        runs = [
            _start_session(
                [*cmd, "--rootdir", str(tmp_path), "-n", "1", str(tmp_path / "test_wedge.py")],
                env=dict(os.environ),
                cwd=tmp_path,
                log=tmp_path / "wedge.out",
                stack=stack,
            )
        ]

        def wedged() -> bool:
            if runs[0].proc.poll() is not None:
                raise AssertionError(f"the session ended before it wedged:\n{_outputs(runs)}")
            return started.exists()

        wait_for(wedged, 60, on_timeout="the session never reached its wedge")
        with pytest.raises(pytest.fail.Exception, match=rf"line \d+ in {frame}"):
            _wait_for_sessions(runs, 0.1)
        pgid = runs[0].proc.pid
    # The orphaned worker is reaped by init, not by this process: this assumes
    # a reaping init, as the dev VM (systemd) and CI's runners have.
    wait_for(lambda: not group_alive(pgid), 10, on_timeout="the aborted session left a process")


@pytest.mark.serial_timing
def test_two_sessions_with_different_basetemps_contend_for_one_host(tmp_path: Path) -> None:
    """An xdist session and a -n0 session with its own --basetemp hold one lock file."""
    (tmp_path / "test_hold_a.py").write_text(_HOLD)
    (tmp_path / "test_hold_b.py").write_text(_HOLD)
    env = {
        **os.environ,
        "BED_LOCK_ROOT": str(tmp_path / "locks"),
        "HOLD_LOG": str(tmp_path / "log"),
        "HOLD_BARRIER": str(tmp_path / "barrier"),
        "BED_LOCK_WAIT": "60",  # far past the hold, whatever the run set
        "PYTHONPATH": str(CHECKOUT_ROOT),
    }
    base = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "-o",
        "addopts=",
        "--rootdir",
        str(tmp_path),
    ]
    with ExitStack() as stack:
        runs = [
            _start_session(
                [*base, "-n", "1", str(tmp_path / "test_hold_a.py")],
                env=env,
                cwd=tmp_path,
                log=tmp_path / "a.out",
                stack=stack,
            ),
            _start_session(
                [
                    *base,
                    "-n0",
                    "--basetemp",
                    str(tmp_path / "custom"),
                    str(tmp_path / "test_hold_b.py"),
                ],
                env=env,
                cwd=tmp_path,
                log=tmp_path / "b.out",
                stack=stack,
            ),
        ]
        assert _wait_for_sessions(runs, 60) == [0, 0], _outputs(runs)
    events = [line.split() for line in (tmp_path / "log").read_text().splitlines()]
    assert [kind for kind, _ in events] == ["start", "end", "start", "end"], events


def test_the_root_is_made_on_first_use(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "a" / "b"
    monkeypatch.setenv("BED_LOCK_ROOT", str(root))
    assert bed_lock_root() == root
    assert root.is_dir()


def test_the_default_root_names_no_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The default is one fixed path per user, whatever the session's temp dir."""
    expected = Path(f"/tmp/otto-bed-locks-{getpass.getuser()}")
    monkeypatch.delenv(BED_LOCK_ROOT_ENV, raising=False)
    assert bed_lock_root() == expected
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", None)  # gettempdir() caches; make it re-read TMPDIR
    assert bed_lock_root() == expected


def test_a_unit_test_never_resolves_the_real_root(tmp_path_factory: pytest.TempPathFactory) -> None:
    """The unit tree's autouse fixture keeps every unit test's locks under its basetemp."""
    assert tmp_path_factory.getbasetemp().resolve() in bed_lock_root().resolve().parents


def test_a_subprocess_started_from_the_environment_inherits_the_unit_root(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """A pytest or python child built from ``os.environ`` locks under its unit test's basetemp."""
    child = subprocess.run(
        [
            sys.executable,
            "-c",
            "from tests._fixtures.bed_locks import bed_lock_root; print(bed_lock_root())",
        ],
        env={**os.environ, "PYTHONPATH": str(CHECKOUT_ROOT)},
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    child_root = Path(child.stdout.strip())
    assert child_root == bed_lock_root()
    assert tmp_path_factory.getbasetemp().resolve() in child_root.resolve().parents


def test_a_default_lease_lives_under_the_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BED_LOCK_ROOT", str(tmp_path))
    with docker_host_lease() as element:
        assert element == DOCKER_HOST
        fd = os.open(tmp_path / f"unix_pool.{DOCKER_HOST}", os.O_RDWR)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)


# The calls that take a lock directory, and how many leading positional
# arguments each may pass before one is the directory.
_LOCK_CALLS = {
    "lease_unix_host": 1,
    "console_access": 0,
    "serialized_console": 0,
    "serialized_shared_cpu": 1,
}


def _directory_passing_calls(source: str) -> list[int]:
    """Lines where a lock call outside a lock-forwarding function names its own directory.

    A function with a ``lock_dir`` parameter may forward it: that is the
    injection seam itself. Anyone else takes the default, the bed-lock root.
    """
    found: list[int] = []

    def visit(node: ast.AST, forwarding: bool) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            args = node.args
            forwarding = any(a.arg == "lock_dir" for a in [*args.args, *args.kwonlyargs])
        if isinstance(node, ast.Call) and not forwarding:
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name in _LOCK_CALLS and (
                len(node.args) > _LOCK_CALLS[name]
                or any(k.arg == "lock_dir" for k in node.keywords)
            ):
                found.append(node.lineno)
        for child in ast.iter_child_nodes(node):
            visit(child, forwarding)

    try:
        tree = ast.parse(source)
    except SyntaxError:  # a deliberately broken fixture file: nothing imports it
        return found
    visit(tree, False)
    return found


def test_no_bed_lock_outside_the_unit_tree_names_its_own_directory() -> None:
    """Every lease and lock outside tests/unit takes the bed-lock root, never its own directory."""
    offenders = [
        f"{p.relative_to(CHECKOUT_ROOT)}:{line}"
        for p in (CHECKOUT_ROOT / "tests").rglob("*.py")
        if "tests/unit" not in p.as_posix()
        for line in _directory_passing_calls(p.read_text())
    ]
    assert not offenders, offenders


def test_the_lock_call_scanner_sees_the_shapes_it_judges() -> None:
    """Positive controls: the shapes the guard must refuse, and the ones it must allow."""
    refused = [
        "lease_unix_host(lock_dir=d)\n",
        "lease_unix_host(UNIX_POOL, lock_dir=tmp_path_factory.mktemp('x'))\n",
        "d = tmp_path_factory.getbasetemp().parent\nconsole_access(d, exclusive=True)\n",
        "serialized_console(tmp_path)\n",
        "_console_safety.serialized_shared_cpu(lock, d)\n",
    ]
    allowed = [
        "lease_unix_host(('test2',))\n",
        "docker_host_lease()\n",
        "console_access(exclusive=False)\n",
        "def serialized_console(lock_dir=None):\n    console_access(lock_dir, exclusive=True)\n",
    ]
    assert [bool(_directory_passing_calls(src)) for src in refused] == [True] * len(refused)
    assert [bool(_directory_passing_calls(src)) for src in allowed] == [False] * len(allowed)


def _refuse_polling(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make a lease that would poll fail at once, rather than wait for its bound.

    The lease polls through ``wait_for``. This stand-in probes once, as
    ``wait_for``'s first probe does, and fails if that probe found every
    candidate busy.
    """

    def probe_once(predicate, _timeout, **_kwargs) -> None:
        if not predicate():
            pytest.fail("the lease polled on a busy host")

    monkeypatch.setattr(_host_pool, "wait_for", probe_once)


def test_a_lease_of_a_host_this_process_holds_raises_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A nested lease of a held host names its holder instead of waiting on itself."""
    monkeypatch.setenv(BED_LOCK_ROOT_ENV, str(tmp_path))
    _refuse_polling(monkeypatch)
    with lease_unix_host([DOCKER_HOST]):
        refused = pytest.raises(
            SelfLeaseError, match=r"test3 by test_a_lease_of_a_host_this_process"
        )
        with refused, docker_host_lease():
            pass
    with docker_host_lease() as element:  # released on the way out: leasable again
        assert element == DOCKER_HOST


def test_a_partial_self_hold_does_not_raise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lease whose candidates include a host this process holds takes a free one.

    Only a lease with NOTHING but self-held candidates is refused; here the
    free candidate is leased in the first round, without polling.
    """
    _refuse_polling(monkeypatch)
    held = lease_unix_host(["test1"], lock_dir=tmp_path)
    with held, lease_unix_host(["test1", "test2"], lock_dir=tmp_path) as element:
        assert element == "test2"


def test_the_chaos_bed_never_draws_the_docker_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """The chaos bed leases from the pool less the docker host, which its docker scenarios lease.

    With every host of its pool held by this process, the bed has nothing left
    to draw: it refuses at once, so it never reaches the docker host.
    """
    from tests.e2e.chaos._bed import CHAOS_POOL, leased_bed

    assert DOCKER_HOST not in CHAOS_POOL
    assert set(CHAOS_POOL) == set(UNIX_POOL) - {DOCKER_HOST}
    _refuse_polling(monkeypatch)
    with ExitStack() as held:
        for element in CHAOS_POOL:
            held.enter_context(lease_unix_host([element]))
        with pytest.raises(SelfLeaseError), leased_bed():
            pass


def _hold_as(path: Path, holder: str) -> int:
    """Hold *path*'s flock on a descriptor of its own, as another holder would; return the fd.

    A flock belongs to the open file description, so this conflicts with a
    lease in this very process, while the process's own record (``_HELD``)
    knows nothing of it: to the lease it is someone else's hold.
    """
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX)
    os.write(fd, f"{holder}\n".encode())
    return fd


def test_the_holder_is_recorded_while_held_and_cleared_on_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "tests/e2e/test_x.py::test_y (call)")
    lock = tmp_path / "unix_pool.test1"
    with lease_unix_host(["test1"], lock_dir=tmp_path):
        assert lock.read_text() == f"tests/e2e/test_x.py::test_y (call) (pid {os.getpid()})\n"
    assert lock.read_text() == ""


def test_a_holder_outside_pytest_is_recorded_by_its_caller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    with lease_unix_host(["test1"], lock_dir=tmp_path):
        recorded = (tmp_path / "unix_pool.test1").read_text()
    assert recorded.startswith("test_a_holder_outside_pytest_is_recorded_by_its_caller (")
    assert recorded.endswith(f"(pid {os.getpid()})\n")


def test_a_wait_past_the_bound_names_the_host_and_its_holder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(BED_LOCK_WAIT_ENV, "0.3")
    fd = _hold_as(tmp_path / "unix_pool.test2", "tests/e2e/test_z.py::test_holds (call) (pid 4242)")
    try:
        with (
            pytest.raises(WaitTimeoutError) as raised,
            lease_unix_host(["test2"], lock_dir=tmp_path),
        ):
            pytest.fail("leased a host another holder has")
    finally:
        os.close(fd)
    message = str(raised.value)
    assert "waited 0.3s (BED_LOCK_WAIT)" in message
    assert "test2 held by tests/e2e/test_z.py::test_holds (call) (pid 4242)" in message
    with lease_unix_host(["test2"], lock_dir=tmp_path) as element:  # nothing left claimed
        assert element == "test2"


def test_a_holder_that_wrote_nothing_is_named_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(BED_LOCK_WAIT_ENV, "0.1")
    fd = os.open(tmp_path / "unix_pool.test1", os.O_RDWR | os.O_CREAT, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        with (
            pytest.raises(WaitTimeoutError, match="test1 held by an unknown holder"),
            lease_unix_host(["test1"], lock_dir=tmp_path),
        ):
            pass
    finally:
        os.close(fd)


def test_a_signal_as_the_clock_resumes_still_releases_the_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A timeout that fires the moment the suspended timer is put back leaves no host held.

    The restore is where a nearly spent per-test budget fires: the host is
    already claimed then, and the lease must still release it.
    """

    class Expired(BaseException):
        pass

    @contextmanager
    def fires_on_resume(**_kwargs):
        yield True
        raise Expired

    monkeypatch.setattr(_host_pool, "suspended_alarm", fires_on_resume)
    with pytest.raises(Expired), lease_unix_host(["test1"], lock_dir=tmp_path):
        pytest.fail("the lease reached its body past the timeout")
    assert not _host_pool._HELD
    monkeypatch.undo()
    _refuse_polling(monkeypatch)
    with lease_unix_host(["test1"], lock_dir=tmp_path) as element:
        assert element == "test1"


def test_the_queue_bound_defaults_and_reads_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(BED_LOCK_WAIT_ENV, raising=False)
    assert bed_lock_wait() == DEFAULT_BED_LOCK_WAIT == 1200
    monkeypatch.setenv(BED_LOCK_WAIT_ENV, "")
    assert bed_lock_wait() == DEFAULT_BED_LOCK_WAIT
    monkeypatch.setenv(BED_LOCK_WAIT_ENV, "2.5")
    assert bed_lock_wait() == 2.5


@pytest.mark.parametrize("value", ["0", "-1", "abc", "inf", "nan"])
def test_a_queue_bound_that_is_not_finite_and_positive_is_refused(
    value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(BED_LOCK_WAIT_ENV, value)
    with pytest.raises(OttoError, match=rf"^BED_LOCK_WAIT={value!r} is not a number of seconds"):
        bed_lock_wait()


def test_reading_a_holder_never_blocks_on_a_fifo(tmp_path: Path) -> None:
    """The expiry message reads each holder with the timer set aside: a FIFO must not hang it."""
    fifo = tmp_path / "unix_pool.test1"
    os.mkfifo(fifo)
    assert _host_pool._holder_of(fifo).startswith("an unknown holder (")


# One child session, pytest-timeout's signal method timing the call phase as
# pyproject.toml's settings do. Each test holds the lock itself before it
# leases, so the lease is contended however long the session took to start,
# and a timer thread releases it.
_CLOCK = textwrap.dedent("""
    import fcntl, os, threading, time
    import pytest
    from tests._fixtures._host_pool import lease_unix_host
    from tests._fixtures.bed_locks import bed_lock_root

    def _held_for(seconds):
        fd = os.open(bed_lock_root() / "unix_pool.test1", os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX)
        threading.Timer(seconds, os.close, [fd]).start()

    @pytest.mark.timeout(2)
    def test_queueing_past_the_timeout_passes():
        _held_for(4)
        start = time.monotonic()
        with lease_unix_host(["test1"]):
            assert time.monotonic() - start >= 3.5  # it really queued, past its 2 s

    @pytest.mark.timeout(3)
    def test_the_queue_resumes_the_budget_it_left():
        time.sleep(1.5)
        _held_for(3)
        with lease_unix_host(["test1"]):
            time.sleep(2.5)  # 1.5 + 2.5 is past the 3 s budget

    @pytest.mark.timeout(2)
    def test_work_under_the_lease_is_timed():
        with lease_unix_host(["test1"]):
            time.sleep(6)
""")


@pytest.mark.serial_timing
def test_queueing_is_off_the_per_test_clock_and_the_work_is_on_it(tmp_path: Path) -> None:
    """A test that queues past its timeout passes; a test whose leased work hangs still fails."""
    (tmp_path / "test_clock.py").write_text(_CLOCK)
    env = {
        **outer_session_free_env(),
        "BED_LOCK_ROOT": str(tmp_path / "locks"),
        "BED_LOCK_WAIT": "120",  # far past the 4 s hold, whatever the outer run set
        "PYTHONPATH": str(CHECKOUT_ROOT),
    }
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "-p",
        "no:cacheprovider",
        "-p",
        "no:randomly",
        "-o",
        "addopts=",
        "-o",
        "timeout_method=signal",
        "-o",
        "timeout_func_only=true",
        "-n0",
        "--junitxml",
        str(tmp_path / "clock.xml"),
        "--rootdir",
        str(tmp_path),
        str(tmp_path / "test_clock.py"),
    ]
    with ExitStack() as stack:
        runs = [_start_session(cmd, env=env, cwd=tmp_path, log=tmp_path / "clock.out", stack=stack)]
        exit_codes = _wait_for_sessions(runs, 120)
    out = _outputs(runs)
    assert exit_codes == [1], out  # tests failed: no usage, collection or internal error
    junit = ET.parse(tmp_path / "clock.xml")  # noqa: S314 — the JUnit file the child wrote
    cases = {case.get("name"): case for case in junit.iter("testcase")}
    assert cases.keys() == {
        "test_queueing_past_the_timeout_passes",
        "test_the_queue_resumes_the_budget_it_left",
        "test_work_under_the_lease_is_timed",
    }, out
    outcomes = {name: [child.tag for child in case] for name, case in cases.items()}
    assert not any(tag in ("skipped", "error") for tags in outcomes.values() for tag in tags), out
    assert "failure" not in outcomes["test_queueing_past_the_timeout_passes"], out
    failures = {name: case.find("failure") for name, case in cases.items()}
    # Each timeout fired in the work under the lease, not in the queue for it.
    for name, line in (
        ("test_the_queue_resumes_the_budget_it_left", "time.sleep(2.5)"),
        ("test_work_under_the_lease_is_timed", "time.sleep(6)"),
    ):
        failure = failures[name]
        assert failure is not None, out
        assert "Timeout" in failure.get("message", ""), out
        assert f">           {line}" in (failure.text or ""), out


def test_a_lock_file_that_is_a_link_is_never_written_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A planted symlink at a lock path makes the lease fail; its target is left untouched."""
    _refuse_polling(monkeypatch)
    target = tmp_path / "precious"
    target.write_text("keep me\n")
    (tmp_path / "unix_pool.test1").symlink_to(target)
    refused = pytest.raises(OSError, match="Too many levels of symbolic links")  # ELOOP
    with refused, lease_unix_host(["test1"], lock_dir=tmp_path):
        pytest.fail("leased through a symlink")
    assert target.read_text() == "keep me\n"


def test_a_lock_file_with_a_second_link_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hard link to another file at a lock path is refused before anything is written."""
    _refuse_polling(monkeypatch)
    target = tmp_path / "precious"
    target.write_text("keep me\n")
    os.link(target, tmp_path / "unix_pool.test1")
    with (
        pytest.raises(_host_pool.LockFileError, match="single-link"),
        lease_unix_host(["test1"], lock_dir=tmp_path),
    ):
        pytest.fail("leased through a hard link")
    assert target.read_text() == "keep me\n"
