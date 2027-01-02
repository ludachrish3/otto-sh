"""tests/unit/host — every test is bracketed on its open-descriptor count.

Adopted 2026-08-09. This directory is where the host code drives real
subprocesses with real pipes (``LocalHost.exec``, the session shells, the
file-ops helpers), so it is where a descriptor is most likely to be stranded,
and until now the only lanes with a bracket were the chaos/stability ones.

Be exact about what that buys, because the first version of this file was not:
it does NOT catch ``dab13a7b``'s leak, the one that motivated bringing the
bracket here at all. Verified by mutating that fix back out behind a probe
test that asserts nothing — the bracket stayed green and the unraisable
detector is what caught it. A leaked transport is collectable, and every
bracket path collects before its verdict, so the pipe is closed before the
count is taken; tightening the tolerance does not change that. What this file
adds is a standing net for descriptors held by something still ALIVE at
teardown, which nothing else in this lane watches. The collectable class
belongs to ``test_timed_out_exec_does_not_leak_its_pipe_fds`` (which counts
in-test, loop open, no collect in between) and to the armed detector.

Two knobs, both measured here rather than inherited from the bed lanes:

``tolerance=0``. The guard counts new descriptors still open at teardown. The bed
lanes' default of 4 cannot see a retained leak of four descriptors or fewer.
Zero is affordable here because the floor is flat: over 1426 tests, five runs,
both orderings, exactly two tests moved the count at all — and both were
multiprocessing's one-off arena, handled below.

``gc_policy="on-suspicion"``. The eager policy's two ``gc.collect()`` calls
run per TEST, not per spawn, and cost 16.1s -> 54.0s (3.3x) across this
directory — which is what an earlier version of this file tried to buy back by
listing the five modules that construct a subprocess transport. That list was
the wrong instrument twice over: it cost a spawn-counting hook whose failure
mode corrupted pytest's teardown, and its chokepoint could not see
``multiprocessing`` at all — ``test_console_lock.py`` forks its children
through neither ``BaseSubprocessTransport`` nor ``subprocess.Popen``, and it is
the ONE module in this directory that ever moved the descriptor count.
Collecting only once the raw count already looks wrong costs nothing
measurable (16.1s, unchanged) and finds the same tests, so there is no
allowlist here and nothing for a future author to remember to update.
"""

import asyncio
import multiprocessing as mp
import os
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import pytest_asyncio

from otto.host import session as session_mod
from otto.host.command_frame import SessionMarkers
from otto.host.element import Element
from otto.host.login_proxy import Cred
from otto.host.session import _SESSION_ID_LEN
from otto.host.unix_host import UnixHost
from otto.logger.mode import LogMode
from otto.result import CommandResult
from otto.utils import Status

if TYPE_CHECKING:
    from otto.context import OttoContext

# Deliberately NOT importing the authority's ``_fd_watermark`` fixture the way
# the chaos lanes do: pytest registers a fixture under its function's own name,
# so importing it here — even aliased — would silently bring the bed lanes'
# tolerance of 4 and eager gc policy with it. The generator body is the shared
# part, and that is what gets imported.
from tests._fixtures.fd_watermark import (
    SPAWN_LANE_GC_POLICY,
    SPAWN_LANE_TOLERANCE,
    fd_watermark_bracket,
)
from tests._fixtures.private_root import trusted_container_staging  # noqa: F401 — fixture
from tests._fixtures.recording_hosts import (
    EmbeddedPlanRecorder,
    PlanRecorder,
    PosixRecordingHost,
    RecordingHost,
)
from tests.unit.host._session_feed import identity_handshake_reply
from tests.unit.host.test_session import MockSession


@pytest.fixture(scope="session", autouse=True)
def _warm_multiprocessing() -> None:
    """Pay multiprocessing's one-off descriptor costs outside any test's bracket.

    ``multiprocessing`` allocates two different things lazily and keeps both
    for the life of the process. Neither is a leak, but at ``tolerance=0``
    neither is distinguishable from one, and which test gets billed depends on
    ordering:

    * The shared-memory heap's first arena — an mmap'd descriptor, allocated by
      the first ``mp.Barrier``/``mp.Value``/``mp.Event``. Costs +2 under
      ``fork``, +4 under ``forkserver``.
    * The forkserver itself — one socket to a helper process, spawned by the
      first ``Process.start()`` and reused by every later one. Costs +1, and
      ONLY where ``forkserver`` is the default start method, which on Linux
      means Python 3.14 and up.

    That second one is why this fixture starts a process rather than just
    building primitives. An earlier version did only the latter, and the
    tests_hostless-3.14 CI leg went red on
    ``test_two_readers_hold_shared_concurrently`` (42 -> 43 fds) while 3.10
    through 3.13 stayed green — a real one-off, correctly detected, simply not
    warmed. Measured directly: under 3.14 the first ``Process.start()`` is +1
    and the second and third are +0; under 3.13 the first is already +0.

    ``target=int`` because under ``forkserver`` and ``spawn`` the target is
    pickled and resolved by name in the child, so a function defined in this
    conftest would not necessarily import there; a builtin always will.

    Session-scoped and autouse, so pytest sets it up before the function-scoped
    bracket takes its first baseline. Same move
    ``test_timed_out_exec_does_not_leak_its_pipe_fds`` makes when it runs one
    throwaway ``exec`` first: take the process's one-time costs, then measure.
    """
    barrier = mp.Barrier(2)
    value = mp.Value("i", 0)
    event = mp.Event()
    del barrier, value, event

    warmup = mp.Process(target=int)
    warmup.start()
    warmup.join(timeout=30)
    if warmup.exitcode is not None:
        warmup.close()


@pytest.fixture(autouse=True)
def _no_ambient_init_timeout() -> Iterator[None]:
    """Keep a contributor's ``OTTO_INIT_TIMEOUT`` out of the host unit tests.

    The suite lets it through for the lab (tests/_ambient_env.py), but these
    tests pin the readiness default and every deadline derived from it; the
    tests of the variable itself set it. A private ``MonkeyPatch``, never the
    shared fixture: see ``_hermetic_otto_home`` in tests/conftest.py.
    """
    with pytest.MonkeyPatch.context() as private:
        private.delenv("OTTO_INIT_TIMEOUT", raising=False)
        yield


@pytest.fixture(autouse=True)
def _fd_watermark() -> Iterator[None]:
    """The authority's bracket, at this lane's measured settings.

    Delegates to ``fd_watermark_bracket`` rather than re-implementing it: the
    hand-rolled copies drifted apart once already (review §5.5), and the whole
    point of the authority is that the baseline-verdict shape lives in exactly
    one place.
    """
    yield from fd_watermark_bracket(tolerance=SPAWN_LANE_TOLERANCE, gc_policy=SPAWN_LANE_GC_POLICY)


@pytest.fixture
def recording_host() -> PosixRecordingHost:
    """A fresh :class:`PosixRecordingHost` per test — the default double."""
    return PosixRecordingHost()


@pytest.fixture
def embedded_recording_host() -> RecordingHost:
    """A fresh glob-less double, for the verbs that must name that gap."""
    return RecordingHost()


@pytest.fixture
def plan_recorder() -> PlanRecorder:
    """A fresh :class:`PlanRecorder` per test, logged in as ``admin`` (not root)."""
    return PlanRecorder()


@pytest.fixture
def root_plan_recorder() -> PlanRecorder:
    """A fresh :class:`PlanRecorder` logged in as ``root``: ``load``/``unload`` do not elevate."""
    return PlanRecorder(login="root")


@pytest.fixture
def embedded_plan_recorder() -> EmbeddedPlanRecorder:
    """A fresh :class:`EmbeddedPlanRecorder` per test."""
    return EmbeddedPlanRecorder()


@pytest_asyncio.fixture
async def landed() -> MockSession:
    """A MockSession that has completed its bash landing handshake."""
    s = MockSession()
    await s.open_transport()
    feed = asyncio.create_task(s.feed_after_write(identity_handshake_reply(s._ready_marker)))
    await s._ensure_initialized()
    await feed
    s.written.clear()
    return s


@pytest.fixture
def ctx_with_local_lab() -> Iterator["OttoContext"]:
    """An ACTIVE ``OttoContext`` whose lab holds one :class:`LocalHost`, id ``local``.

    Installed for the test's length, so a host that claims a loop registers
    with this context's per-loop scope.
    """
    from otto.context import OttoContext, reset_context, set_context
    from otto.host.local_host import LocalHost
    from otto.labs.loader import Lab

    lab = Lab(name="t")
    lab.add_host(LocalHost())
    ctx = OttoContext(lab=lab)
    token = set_context(ctx)
    try:
        yield ctx
    finally:
        reset_context(token)


class _StalledSocket:
    """The socket a :class:`StalledTransport` reports: open until released."""

    def __init__(self) -> None:
        self._fd = 99

    def fileno(self) -> int:
        return self._fd

    def release(self) -> None:
        self._fd = -1


class StalledTransport(asyncio.Transport):
    """A transport whose peer never reads: 4096 bytes stay queued until ``abort()``.

    ``close()`` only marks it closing, as asyncio's selector transport does
    while its buffer is non-empty, so a graceful close never finishes. After
    ``abort()`` the buffer is empty, and the socket it reports through
    ``get_extra_info("socket")`` is released *release_after_turns* loop turns
    later, the way asyncio's ``_call_connection_lost`` closes the fd on a later
    turn. ``release_after_seconds`` releases it that long after ``abort()``
    instead, for a test that needs the release to land at a known point
    inside a wait. With both None it is never released, even after abort.
    """

    def __init__(
        self, release_after_turns: int | None = 1, *, release_after_seconds: float | None = None
    ) -> None:
        super().__init__()
        self.sock = _StalledSocket()
        self.release_after_turns = (
            None if release_after_seconds is not None else release_after_turns
        )
        self.release_after_seconds = release_after_seconds
        self.aborts = 0
        self.closing = False
        self.written = bytearray()

    def write(self, data: Any) -> None:
        self.written += data

    def get_write_buffer_size(self) -> int:
        return 0 if self.aborts else 4096

    def is_closing(self) -> bool:
        return self.closing

    def close(self) -> None:
        self.closing = True

    def abort(self) -> None:
        self.aborts += 1
        self.closing = True
        if self.release_after_seconds is not None:
            asyncio.get_running_loop().call_later(self.release_after_seconds, self.sock.release)
        elif self.release_after_turns is not None:
            self._release_in(self.release_after_turns)

    def _release_in(self, turns: int) -> None:
        if turns <= 0:
            self.sock.release()
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.call_soon(self._release_in, turns - 1)

    def get_extra_info(self, name: str, default: Any = None) -> Any:
        return self.sock if name == "socket" else default


@pytest.fixture
def stalled_transport() -> Callable[..., StalledTransport]:
    """A factory for :class:`StalledTransport`: ``stalled_transport(release_after_turns=...)``.

    Or ``stalled_transport(release_after_seconds=...)`` for a timed release.
    """
    return StalledTransport


@pytest.fixture
def failing_stty_on_path(tmp_path: Path) -> dict[str, str]:
    """An environment overlay putting a ``stty`` that exits 1 first on ``PATH``.

    For :func:`tests.unit.host._pty_session.pty_session`'s *env*: every
    ``stty`` the shell runs from ``PATH`` fails, so the terminal's settings
    cannot be read and the session's terminal record is empty. A shell with
    its own ``stty`` builtin or applet ahead of ``PATH`` still runs that one.
    """
    fake = tmp_path / "stty"
    fake.write_text("#!/bin/sh\nexit 1\n")
    fake.chmod(0o755)
    return {"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"}


#: The password the stand-in ``sudo`` and ``su`` of the two fixtures below accept.
FAKE_ELEVATION_PASSWORD = "secret"


@pytest.fixture
def fake_sudo_on_path(tmp_path: Path) -> dict[str, str]:
    """An environment overlay putting the stand-in ``sudo`` first on ``PATH``.

    For :func:`tests.unit.host._pty_session.pty_session`'s *env*: the one
    stand-in (:mod:`tests._fixtures.fake_elevation`), accepting
    :data:`FAKE_ELEVATION_PASSWORD` from fd 0 and keeping its timestamp, so
    ``sudo -n`` after a ``sudo -S -v`` runs its command.
    """
    from tests._fixtures.fake_elevation import install_fake_elevation

    return install_fake_elevation(
        tmp_path / "elevation", password=FAKE_ELEVATION_PASSWORD, keeps_timestamp=True
    )


@pytest.fixture
def fake_sudo_without_timestamp_on_path(tmp_path: Path) -> dict[str, str]:
    """:func:`fake_sudo_on_path`, but the stand-in keeps no timestamp (``timestamp_timeout=0``).

    A ``sudo -S -v`` validates the password and keeps nothing, so a later
    ``sudo -n`` answers ``sudo: a password is required``.
    """
    from tests._fixtures.fake_elevation import install_fake_elevation

    return install_fake_elevation(
        tmp_path / "elevation", password=FAKE_ELEVATION_PASSWORD, keeps_timestamp=False
    )


@pytest.fixture
def fake_su_on_path(fake_sudo_on_path: dict[str, str]) -> dict[str, str]:
    """An environment overlay putting the stand-in ``su`` first on ``PATH``.

    The same installation as :func:`fake_sudo_on_path` (one directory holds
    both): ``su -c CMD`` reads root's password, :data:`FAKE_ELEVATION_PASSWORD`,
    from fd 0 once, then runs ``sh -c CMD``. A BusyBox shell's own ``su``
    applet runs ahead of ``PATH``.
    """
    return fake_sudo_on_path


async def unix_host_over_scripted(
    term: str,
    *,
    elevation: str,
    creds: "list[Cred]",
    replies: "dict[str, tuple[str, int]] | None" = None,
    refuses_fd0_dup: bool = False,
    hang: "frozenset[str]" = frozenset({"c"}),
    **fields: object,
) -> "tuple[UnixHost, list[Any]]":
    """A ``UnixHost`` over *term* whose shell sessions are scripted shells, and those sessions.

    *fields* are further ``UnixHost`` fields (a console term's
    ``valid_terms`` and ``console_options``). A command in *hang* begins and
    never completes on its own: the test feeds its completion.

    The host is ``test_privilege._host_wired_to``'s, with a resolved userland
    declaring *elevation*; its manager's session factory builds
    ``scripted_shell_unopened(replies=replies, refuses_fd0_dup=refuses_fd0_dup)``
    sessions and appends each to
    the returned list, so an ``exec`` goes through the real ``BaseHost.exec``,
    ``_exec_one``, ``UnixHost._run_exec``, ``SessionManager.exec_pooled``,
    the pooled session and ``ShellSession.run_cmd``.
    """
    from tests.unit.host._session_feed import scripted_shell_unopened
    from tests.unit.host.test_privilege import _declared_userland, _host_wired_to

    userland = _declared_userland(elevation)
    await userland.resolve()
    host = _host_wired_to(userland, creds, term=term, **fields)
    sessions: list[Any] = []

    def factory(**_kw: object) -> Any:
        session = scripted_shell_unopened(
            replies=replies, refuses_fd0_dup=refuses_fd0_dup, hang=hang
        )
        sessions.append(session)
        return session

    host._live_session_mgr()._session_factory = factory
    return host, sessions


@pytest.fixture
def unix_host_ssh() -> UnixHost:
    """A UnixHost on ssh: its ``exec`` has channels of its own, beside the session."""
    return UnixHost(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=[Cred(login="user", password="pass")],
        log=LogMode.QUIET,
    )


@pytest.fixture
def console_unix_host(monkeypatch: pytest.MonkeyPatch) -> UnixHost:
    """A UnixHost on a ``console`` term: ``run`` and ``exec`` share its one line."""
    from otto.host.connections import TelnetTarget
    from otto.host.options import ConsoleOptions

    h = UnixHost(
        ip="10.0.0.2",
        element=Element(name="test2"),
        creds=[Cred(login="test", password="Password1")],
        log=LogMode.QUIET,
        valid_terms=["console"],
        term="console",
        console_options=ConsoleOptions(server="test1", port=4001),
    )

    async def fake_target() -> TelnetTarget:
        return TelnetTarget("localhost", 4001)

    monkeypatch.setattr(h._connections, "console_target", fake_target)
    return h


class InFlight:
    """A stand-in for the session manager's ``run_cmd`` and exec entries that counts overlap.

    Each call records ``cmd:<cmd>`` in *seq* (when given), counts the calls
    inside it at once into :attr:`max_in_flight`, yields one loop turn (or,
    with *hold*, sets :attr:`started` and waits for :meth:`release`), and
    returns a success.
    """

    def __init__(self, seq: "list[str] | None" = None, *, hold: bool = False) -> None:
        self.seq = seq if seq is not None else []
        self.hold = hold
        self.in_flight = 0
        self.max_in_flight = 0
        self.started = asyncio.Event()
        self._released = asyncio.Event()

    def release(self) -> None:
        self._released.set()

    async def _call(self, cmd: str) -> CommandResult:
        self.seq.append(f"cmd:{cmd}")
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.hold:
                self.started.set()
                await self._released.wait()
            else:
                await asyncio.sleep(0)
        finally:
            self.in_flight -= 1
        return CommandResult(command=cmd, output="", status=Status.Success, retcode=0)

    async def run_cmd(self, **kw: Any) -> CommandResult:
        return await self._call(kw["cmd"])

    async def exec_pooled(self, *, cmd: str, **_kw: Any) -> CommandResult:
        return await self._call(cmd)

    async def exec_on_default_session(self, *, cmd: str, **_kw: Any) -> CommandResult:
        return await self._call(cmd)


def recording_as_user(seq: "list[str]") -> Callable[..., Any]:
    """An ``as_user`` stand-in recording ``switch:<user>`` on entry, ``switch:back`` on exit."""

    @asynccontextmanager
    async def as_user(*, user: str = "root", password: object = None) -> AsyncIterator[None]:
        seq.append(f"switch:{user}")
        await asyncio.sleep(0)
        try:
            yield
        finally:
            seq.append("switch:back")

    return as_user


class OpenSteps(list):
    """The steps a pooled session's open took, in order; see :func:`open_steps`."""

    switch_raises: "Exception | None" = None
    """Raised by the switch step instead of switching, when set."""


@pytest.fixture
def open_steps(monkeypatch: pytest.MonkeyPatch) -> OpenSteps:
    """Record each step of ``SessionManager.open_session`` on a stub-built manager.

    ``"ssh_as:<user>"`` when the transport is that user's own ssh connection,
    ``"handshake"``, ``"proxy"`` (only when there are hops to replay),
    ``"switch:<user>"`` after the real switch (so its stamp happens), and
    ``"setup:<kind>(user=<user>)"``, where the user is the session's
    ``current_user`` as ``_apply_session_setup`` is called: the value the
    ``SetupContext`` it builds reads (``test_session_manager_setup.py`` pins
    the context itself with a real hook).
    """
    from otto.host import login_proxy
    from otto.host import session as session_mod
    from otto.host.session import SessionManager
    from tests.unit.host.test_session import _StubExecSession

    monkeypatch.setattr(login_proxy, "_RESYNC_SETTLE", 0.0)
    steps = OpenSteps()

    def instrumented(session: Any) -> Any:
        real = session._ensure_initialized

        async def handshake() -> None:
            # Every send re-enters it; the handshake is the first entry only.
            if not session._initialized:
                steps.append("handshake")
            await real()

        session._ensure_initialized = handshake
        return session

    real_from_factory = SessionManager._from_factory
    monkeypatch.setattr(
        SessionManager, "_from_factory", lambda self, f: instrumented(real_from_factory(self, f))
    )
    # The own-connection transport builds an SshSession over `ssh_as`'s
    # connection; here it is the same stub the factory builds.
    monkeypatch.setattr(
        session_mod, "SshSession", lambda *a, **kw: instrumented(_StubExecSession())
    )

    real_init = SessionManager.__init__

    def init(self: Any, *a: Any, **kw: Any) -> None:
        real_init(self, *a, **kw)

        async def ssh_as(*, user: str) -> object:
            steps.append(f"ssh_as:{user}")
            return object()

        if self._connections is not None:
            self._connections.ssh_as = ssh_as

    monkeypatch.setattr(SessionManager, "__init__", init)

    real_proxy = SessionManager._apply_login_proxy

    async def proxy(self: Any, session: Any, **kw: Any) -> None:
        if getattr(self._connections, "proxy_hops", []):
            steps.append("proxy")
        await real_proxy(self, session, **kw)

    monkeypatch.setattr(SessionManager, "_apply_login_proxy", proxy)

    real_switch = session_mod.switch_and_stamp

    async def switch(**kw: Any) -> Any:
        if steps.switch_raises is not None:
            raise steps.switch_raises
        applied = await real_switch(**kw)
        steps.append(f"switch:{kw['user']}")
        return applied

    monkeypatch.setattr(session_mod, "switch_and_stamp", switch)

    real_setup = SessionManager._apply_session_setup

    async def setup(self: Any, session: Any, kind: Any, **kw: Any) -> None:
        steps.append(f"setup:{kind}(user={session.current_user})")
        await real_setup(self, session, kind, **kw)

    monkeypatch.setattr(SessionManager, "_apply_session_setup", setup)
    return steps


@pytest_asyncio.fixture
async def piped(tmp_path):
    """An ssh host whose connection opens real local shells, and that connection.

    The host is ``test_terminal_switch._unix()``; the connection its
    ``_EitherConnection`` over *tmp_path*, reaped after the host is closed.
    """
    from unittest.mock import AsyncMock

    from tests.unit.host.test_terminal_switch import _EitherConnection, _unix

    host = _unix()
    conn = _EitherConnection(tmp_path)
    host._connections.ssh = AsyncMock(return_value=conn)  # ty: ignore[invalid-assignment]
    yield host, conn
    await host.close()
    await conn.reap()


_SYNTHETIC = SessionMarkers.for_session(session_id="0" * _SESSION_ID_LEN)
"""The marker set the sizers render against: a measurement, not a typed payload."""


@pytest.fixture
def frames(monkeypatch: pytest.MonkeyPatch) -> "list[tuple[str, bool]]":
    """Every ``(cmd, owned)`` a session handed :func:`render_payload` to type.

    The sizers' renders (against :data:`_SYNTHETIC`) are left out: they measure
    a line, and type nothing.
    """
    seen: list[tuple[str, bool]] = []
    real = session_mod.render_payload

    def spy(frame, cmd, *, m, exec_input, terminal, owned=False):
        if m != _SYNTHETIC:
            seen.append((cmd, owned))
        return real(frame, cmd, m=m, exec_input=exec_input, terminal=terminal, owned=owned)

    monkeypatch.setattr(session_mod, "render_payload", spy)
    return seen


def _owned_of(frames: "list[tuple[str, bool]]", cmd: str) -> list[bool]:
    """The ``owned`` of each time *cmd* reached the :func:`frames` spy, in order."""
    return [owned for typed, owned in frames if typed == cmd]


@pytest.fixture
def short_end_by_close_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cut the wait for a netcat listener to end by otto's close.

    For a fake listener that runs until it is cancelled: no close ends it, so
    its teardown would wait the product's whole bound.
    """
    monkeypatch.setattr("otto.host.transfer.nc._END_BY_CLOSE_BOUND", 0.01)
