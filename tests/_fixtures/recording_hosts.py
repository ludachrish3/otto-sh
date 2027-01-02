"""Recording host doubles shared by the host tests and the docs example tests.

``RecordingHost`` / ``PosixRecordingHost`` record a lifecycle verb's calls;
``PlanRecorder`` and ``EmbeddedPlanRecorder`` record a product's real hooks
in the dry-run plan's own vocabulary, so a test can compare what the hooks did
with what ``plan`` said. ``tests/unit/host/conftest.py`` hands them out as
fixtures; other directories construct them directly.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

from otto.host.binary_loader import LlextHexLoader
from otto.host.command_frame import ExecInput
from otto.host.element import Element
from otto.host.file_ops import PosixFileOps
from otto.host.host import BaseHost, Expect, _LineTurn, is_dry_run, refuse_declined_elevation
from otto.host.lab_info import LabInfo
from otto.host.login_proxy import Cred
from otto.host.toolchain import Toolchain
from otto.host.unix_host import UnixHost
from otto.logger.mode import LogMode
from otto.result import CommandResult, Result, Results
from otto.utils import Status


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
        self._line_lock = _LineTurn()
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
                output=output,
                retcode=0 if ok else 1,
            )
        )

    def _next_exec_result(self, cmd: str) -> CommandResult:
        if self._scripted_exec:
            return replace(self._scripted_exec.pop(0), command=cmd)
        return CommandResult(status=Status.Success, output="", command=cmd, retcode=0)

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
            results.append(CommandResult(status=Status.Success, output="", command=cmd, retcode=0))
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
        return CommandResult(status=Status.Success, output=output, command=cmd, retcode=0)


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
