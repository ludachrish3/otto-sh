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

``tolerance=0``. The verdict is ``after <= before + tolerance``, so the bed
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
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import pytest_asyncio

from otto.host import session as session_mod
from otto.host.binary_loader import LlextHexLoader
from otto.host.command_frame import ExecInput, SessionMarkers
from otto.host.element import Element
from otto.host.file_ops import PosixFileOps
from otto.host.host import BaseHost, Expect, is_dry_run, refuse_declined_elevation
from otto.host.lab_info import LabInfo
from otto.host.login_proxy import Cred
from otto.host.session import _SESSION_ID_LEN
from otto.host.toolchain import Toolchain
from otto.host.unix_host import UnixHost
from otto.logger.mode import LogMode
from otto.result import CommandResult, Result, Results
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


class RecordingHost(BaseHost):
    """Concrete ``BaseHost`` double: records exec/put/get calls, returns scripted results.

    The shared minimal-host idiom for the *lifecycle* surface (products, dev
    tools, toolchain tools). It implements only the family hooks those verbs
    reach — ``_exec_one`` / ``put`` / ``get`` / ``as_user`` / ``close`` — and
    sets the identity attributes ``BaseHost`` reads directly, so it needs no
    dataclass machinery and no transport.

    ``_exec_one`` is the override point rather than ``exec``: ``exec`` is
    documented as final (it validates the timeout and applies the dry-run
    decline above the family hook), so overriding it would take the double off
    the path every real host uses.

    This class carries NO posix file-ops family, exactly like
    :class:`~otto.host.embedded_host.EmbeddedHost`, so it has no ``glob`` — the
    shape ``get_debug_logs`` has to refuse a pattern on. The ``recording_host``
    fixture hands out :class:`PosixRecordingHost` (the common case, glob and
    all); ``embedded_recording_host`` hands out this one.
    """

    def __init__(self) -> None:
        # Identity: the attributes BaseHost's own methods read (``__str__``,
        # the lifecycle loops, the power guard).
        self.id = "h1"
        self.name = "h1"
        self.log = LogMode.NORMAL
        self.lab_info = LabInfo()
        self.products: list = []
        self.dev_tools: list = []
        self.power_control = None
        self.toolchain = Toolchain()
        self.debug_log_globs: list[str] = []
        # Recorders.
        self.exec_calls: list[str] = []
        self.put_calls: list[tuple] = []
        self.get_calls: list[tuple] = []
        self.as_user_calls: list[str] = []
        self.event_log: list[str] = []
        self.closed = False
        self._scripted_exec: list[CommandResult] = []

    def script_exec(self, output: str = "", ok: bool = True) -> None:
        """Queue the result the next ``exec`` returns (FIFO).

        Calls beyond the script get a plain success, so a test scripts only the
        one command it cares about.
        """
        self._scripted_exec.append(
            CommandResult(
                status=Status.Success if ok else Status.Failed,
                value=output,
                retcode=0 if ok else 1,
            )
        )

    def _next_exec_result(self, cmd: str) -> CommandResult:
        if self._scripted_exec:
            return replace(self._scripted_exec.pop(0), command=cmd)
        return CommandResult(status=Status.Success, value="", command=cmd, retcode=0)

    async def _exec_one(
        self,
        cmd: str,
        timeout: float,
        log: LogMode = LogMode.NORMAL,
        user: str | None = None,
        *,
        expects: "list[Expect] | None" = None,
        needs_shell: bool = False,
        exec_input: "ExecInput | None" = None,
        owned: bool = False,
    ) -> CommandResult:
        del timeout, log, user, expects, needs_shell, exec_input, owned
        self.exec_calls.append(cmd)
        self.event_log.append(f"exec:{cmd}")
        return self._next_exec_result(cmd)

    async def put(
        self,
        src_files: list[Path] | Path,
        dest_dir: Path,
        mode: int | str | None = None,
    ) -> Result:
        """Record the transfer, and DECLINE it under a dry run like a real host.

        The decline is not decoration. A verb that transfers and then elevates
        is only dry-run-safe because ``put`` returns a ``NotRun`` result the
        verb reports and returns on, ahead of an ``as_user`` that would raise;
        a double whose ``put`` always succeeds cannot tell that ordering apart
        from the broken one.
        """
        self.put_calls.append((src_files, dest_dir, mode))
        self.event_log.append(f"put:{src_files}")
        files = src_files if isinstance(src_files, list) else [src_files]
        if is_dry_run():
            return self._dry_run_transfer("PUT", files, dest_dir, mode)
        return Result(status=Status.Success)

    async def get(self, src_files: list[Path] | Path, dest_dir: Path) -> Result:
        self.get_calls.append((src_files, dest_dir))
        self.event_log.append(f"get:{src_files}")
        files = src_files if isinstance(src_files, list) else [src_files]
        if is_dry_run():
            return self._dry_run_transfer("GET", files, dest_dir)
        return Result(status=Status.Success)

    @asynccontextmanager
    async def as_user(  # ty: ignore[invalid-overload] — the double supplies the elevation BaseHost's default refuses
        self, user: str = "root", password: str | None = None
    ) -> AsyncIterator["RecordingHost"]:
        """Record the elevation and run the block; no su, no session.

        Under a dry run this RAISES, exactly as ``PosixPrivilege.as_user``
        does: elevation returns nothing, so there is no status to harden and
        the shared refusal is the only honest answer. Keeping that arm on the
        double is what lets a test prove a verb declines *before* it elevates.
        """
        del password
        if is_dry_run():
            refuse_declined_elevation("as_user", user, self.name, self._log_command)
        self.as_user_calls.append(user)
        self.event_log.append(f"as_user:{user}")
        yield self

    async def _close(self) -> None:
        self.closed = True


class PosixRecordingHost(PosixFileOps, RecordingHost):
    """:class:`RecordingHost` with the real posix file-ops family mixed in.

    The mixin is the production one, so ``glob`` here is
    :meth:`~otto.host.file_ops.PosixFileOps.glob` itself — shell round-trip,
    dry-run refusal and all — driven by whatever :meth:`script_glob` queued for
    the next ``exec``. A hand-rolled ``glob`` on the double would have proved
    only that the double agrees with itself.
    """

    def script_glob(self, paths: "list[str]") -> None:
        """Queue *paths* as the next ``glob``'s matches (one per output line)."""
        self.script_exec("\n".join(paths))


@pytest.fixture
def recording_host() -> PosixRecordingHost:
    """A fresh :class:`PosixRecordingHost` per test — the default double."""
    return PosixRecordingHost()


@pytest.fixture
def embedded_recording_host() -> RecordingHost:
    """A fresh glob-less double, for the verbs that must name that gap."""
    return RecordingHost()


class PlanRecorder(UnixHost):
    """A ``UnixHost`` whose transfers and commands are RECORDED in the plan's own vocabulary.

    The install-preview differential (spec §3) runs a kind's real ``stage`` /
    ``install`` / ``uninstall`` against this host and compares what they asked
    for with what ``plan()`` said. It is a real ``UnixHost`` so that
    ``load``/``unload``/``lsmod``/``rm`` run their production code and are
    recorded as the ``put``/``run``/``exec`` calls they really make.

    ``lines`` holds every action in order: ``PUT <src> -> <dest dir>``,
    ``sudo <cmd>`` for an elevated ``run``, and the command string for a plain
    ``run`` or ``exec``. ``take()`` hands the lines over and clears them.
    ``script(cmd, output)`` scripts the output of ONE future exec of *cmd*;
    unscripted commands answer success with empty output. ``home_reads``
    counts calls of ``login_home`` — a plan must never cause one. Like
    production, ``login_home`` answers from ``cached_login_home`` without
    counting a read.

    The plan vocabulary is ``put``, ``run`` (a string, a ``ShellCommand`` or a
    list of either, one line each) and ``run(sudo=True)``; ``exec(sudo=True)``
    is refused, because production routes it through elevation probes that
    have no plan line. ``put`` ignores ``user``/``recursive``/``concurrent``.
    """

    def __init__(self, login: str = "admin") -> None:
        super().__init__(
            ip="10.0.0.1",
            element=Element(name="h1"),
            creds=[Cred(login=login, password="x")],
            log=LogMode.QUIET,
            term="ssh",
        )
        self.id = "h1"
        self._configured_login = login
        self.lines: list[str] = []
        self.home_reads = 0
        self._scripts: dict[str, list[str]] = {}

    @property
    def current_user(self) -> str:  # ty: ignore[invalid-method-override] — the recorder stands in for the session
        return self._configured_login  # the configured login, as a fresh session is seeded with it

    def script(self, cmd: str, output: str) -> None:
        self._scripts.setdefault(cmd, []).append(output)

    def take(self) -> list[str]:
        lines, self.lines = self.lines, []
        return lines

    async def login_home(self) -> Path:
        if self.cached_login_home is not None:
            return self.cached_login_home
        self.home_reads += 1
        return Path("/home/admin")

    async def put(
        self,
        src_files,
        dest_dir,
        mode=None,
        show_progress=False,
        *,
        user=None,
        recursive=False,
        concurrent=False,
    ) -> Result:
        del mode, show_progress, user, recursive, concurrent
        files = src_files if isinstance(src_files, list) else [src_files]
        self.lines.extend(f"PUT {src} -> {dest_dir}" for src in files)
        return Result(status=Status.Success, value={})

    async def run(
        self, cmds, expects=None, timeout=None, log=LogMode.NORMAL, *, sudo=False, user=None
    ):
        del expects, timeout, log, user
        items = [cmds] if isinstance(cmds, str) or hasattr(cmds, "cmd") else list(cmds)
        results = []
        for item in items:
            cmd = item if isinstance(item, str) else item.cmd
            self.lines.append(f"sudo {cmd}" if sudo else cmd)
            results.append(CommandResult(status=Status.Success, value="", command=cmd, retcode=0))
        return Results.collect(items=results)

    async def _exec_in_turn(self, cmd, *, sudo, **kwargs):  # ty: ignore[invalid-method-override] — the recorder narrows the vocabulary
        if sudo:
            raise TypeError("the plan vocabulary has no exec(sudo=True); use run(sudo=True)")
        return await super()._exec_in_turn(cmd, sudo=sudo, **kwargs)

    async def _exec_one(
        self,
        cmd,
        timeout,
        log=LogMode.NORMAL,
        user=None,
        *,
        expects=None,
        needs_shell=False,
        exec_input=None,
        owned=False,
    ):
        del timeout, log, user, expects, needs_shell, exec_input, owned
        self.lines.append(cmd)
        queued = self._scripts.get(cmd)
        output = queued.pop(0) if queued else ""
        return CommandResult(status=Status.Success, value=output, command=cmd, retcode=0)


@pytest.fixture
def plan_recorder() -> PlanRecorder:
    """A fresh :class:`PlanRecorder` per test, logged in as ``admin`` (not root)."""
    return PlanRecorder()


@pytest.fixture
def root_plan_recorder() -> PlanRecorder:
    """A fresh :class:`PlanRecorder` logged in as ``root``: ``load``/``unload`` do not elevate."""
    return PlanRecorder(login="root")


class EmbeddedPlanRecorder(RecordingHost):
    """:class:`RecordingHost` with an LLEXT loader, recording in the plan's vocabulary.

    It records ``load``, ``unload`` and ``exec``.

    ``EmbeddedHost.load`` sends the loader's command over the device console
    with the whole payload hex-encoded, so the plan's vocabulary for it is
    ``LOAD <local> as <name>``; ``unload`` sends ``loader.unload_command(name)``
    once per round until the device reports it gone, and the plan shows that
    command once. ``call_after_load`` functions go through ``exec`` and are
    recorded verbatim.
    """

    def __init__(self) -> None:
        super().__init__()
        self.loader = LlextHexLoader()
        self.lines: list[str] = []

    def take(self) -> list[str]:
        lines, self.lines = self.lines, []
        return lines

    async def load(
        self, file: Path, name: str, show_progress: bool = False, timeout: float = 120.0
    ) -> Result:
        del show_progress, timeout
        self.lines.append(f"LOAD {file} as {name}")
        return Result(status=Status.Success)

    async def unload(self, name: str, timeout: float = 20.0) -> Result:
        del timeout
        self.lines.append(self.loader.unload_command(name))
        return Result(status=Status.Success)

    async def _exec_one(
        self,
        cmd: str,
        timeout: float,
        log: LogMode = LogMode.NORMAL,
        user: str | None = None,
        *,
        expects: "list[Expect] | None" = None,
        needs_shell: bool = False,
        exec_input: "ExecInput | None" = None,
        owned: bool = False,
    ) -> CommandResult:
        self.lines.append(cmd)
        return await super()._exec_one(
            cmd,
            timeout,
            log,
            user,
            expects=expects,
            needs_shell=needs_shell,
            exec_input=exec_input,
            owned=owned,
        )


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
        return CommandResult(command=cmd, value="", status=Status.Success, retcode=0)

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

    async def proxy(self: Any, session: Any) -> None:
        if getattr(self._connections, "proxy_hops", []):
            steps.append("proxy")
        await real_proxy(self, session)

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

    async def setup(self: Any, session: Any, kind: Any) -> None:
        steps.append(f"setup:{kind}(user={session.current_user})")
        await real_setup(self, session, kind)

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
