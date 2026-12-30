"""
Embedded (bare-metal / RTOS) host class.

An :class:`~otto.host.embedded_host.EmbeddedHost` is a network-reached target whose "OS" is a
real-time kernel or bare-metal firmware rather than a POSIX system — Zephyr is the first
concrete example. It is exposed through the *same* :class:`~otto.host.host.Host`
API as :class:`~otto.host.unix_host.UnixHost` (``run``/``exec``/``send``/
``expect``/``put``/``get``) so test code does not care whether a target is a
Linux box or a microcontroller.

What makes an embedded target different from a Unix host:

- **One console.** A Zephyr device exposes a *single* shell over telnet. There
  is no second channel to run commands out-of-band, so ``exec`` shares
  the one persistent session with ``run`` and is therefore **not**
  concurrency-safe (it is on :class:`~otto.host.unix_host.UnixHost`). For the
  same reason, prefer the default session (``run``) over ``open_session`` —
  a second named session opens a second telnet connection to the device,
  which most RTOS shell backends do not accept concurrently.
- **No bash.** No ``$?``, no command substitution, no ``scp``/``ftp``/``nc``.
  Command framing and file transfer cannot reuse the Unix machinery.
- **Telnet only.** The shell is reached over telnet (optionally through an SSH
  hop), never SSH directly.

Command execution requires a *command frame*: a
:class:`~otto.host.command_frame.CommandFrame` instance
that frames each command for the target's RTOS shell over the plain telnet
transport and parses the output/return-code back. There is **no default frame**
— a bare :class:`EmbeddedHost` raises ``ValueError`` at construction if none
is supplied (fail loud). The frame is provided by:

- a registered :class:`~otto.host.os_profile.OsProfile` data bundle (e.g. a
  ``command_frame`` key in an ``[os_profiles.<name>]`` settings table), or
- a concrete subclass that re-declares the default, or
- an explicit constructor argument.

:class:`ZephyrHost` is the in-tree concrete class: it subclasses
:class:`EmbeddedHost` and declares :class:`~otto.host.command_frame.ZephyrFrame`
as the default ``command_frame`` (along with ``os_type='zephyr'`` and
``os_name='Zephyr'``). Zephyr-specific framing and OS naming live on
:class:`ZephyrHost`, not on the base class.

File transfer (``get``/``put``) is delegated to
:class:`~otto.host.transfer.EmbeddedFileTransfer`, which speaks the
device shell only (the ``console`` backend uses Zephyr's ``fs`` commands).
``login`` bridges that same shell to the user's terminal, so it holds the one
console for as long as it lasts: otto's own session is closed first, and a
command sent meanwhile waits for the login to end.
"""

import logging
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Annotated, Any, Literal, NoReturn, cast

from typing_extensions import final, override

from ..logger.mode import LogMode
from ..result import CommandResult, Result
from ..utils import Arg, Exclude, Opt, Status, cli_exposed
from .binary_loader import BinaryLoader
from .capability import menu_capability, settle_selections
from .capability_grid import HostCapabilities, OptionSupport, SessionIdentity, UserSupport
from .command_frame import CommandFrame, ZephyrFrame
from .connections import ConnectionManager, TermContext, build_term_backend
from .embedded_filesystem import EmbeddedFileSystem, NoFileSystem
from .host import (
    CONCURRENT_HELP,
    DEFAULT_COMMAND_TIMEOUT,
    Host,
    SuppressCommandOutput,
    is_dry_run,
    refuse_declined_fact,
    run_own,
)
from .limitation import Limitation
from .power import power_control_from_spec
from .remote_host import OsType, RemoteHost
from .session import (
    _SLOT_HELD,
    SessionManager,
)
from .transfer import TransferContext, build_transfer_backend
from .transfer.embedded_base import EmbeddedFileTransfer
from .transfer.progress import _acquire_shared_progress, make_rich_progress_handler
from .userland import UserlandHost

logger = logging.getLogger(__name__)

# Readiness-handshake ceiling for an embedded telnet console. The Zephyr shell
# under QEMU can take a few seconds after the TCP connection opens before it
# starts reading input, so the marker handshake needs a more generous ceiling
# than the bash default (10 s). Passed to the SessionManager as the family's
# ``default_init_timeout``, so OTTO_INIT_TIMEOUT replaces it as it does bash's.
_EMBEDDED_INIT_TIMEOUT = 15.0


_ZEPHYR_PRIVILEGE_MEASUREMENTS = [
    (
        f"2026-11-18, Zephyr {version} ({guest}): `sudo true`, `su`, `whoami` and `id` "
        f"each answer `<name>: command not found` (retcode -8); `help` lists no user or "
        f"privilege command (tests/measurements/zephyr_privilege/{guest}.txt)"
    )
    for version, guest in [
        ("2.7.6", "zephyr27_fat"),
        ("3.7.2", "zephyr37_fat"),
        ("4.4.1", "zephyr44_lfs"),
    ]
]
"""The bed transcripts behind both embedded option refusals."""

_NO_SUDO = Limitation(
    kind="device",
    affects="elevating a command with `sudo=` on `run` and `exec`",
    reason=(
        "The device shell has no privilege levels to elevate between: it offers no "
        "`sudo` or `su`, and every command already runs with the shell's one identity. "
        "Measured on Zephyr; a family for another RTOS declares its own measurement."
    ),
    measured_on=_ZEPHYR_PRIVILEGE_MEASUREMENTS,
    summary="no `sudo` or `su` on the device shell",
)
"""Why an embedded host refuses ``sudo=``."""

_NO_USERS = Limitation(
    kind="device",
    affects="another `user=` on `run`, `exec` and `login`",
    reason=(
        "The device shell has no user accounts to switch to: it offers no `su`, "
        "`whoami` or `id`, and the console's one identity is the only one there is. "
        "Measured on Zephyr; a family for another RTOS declares its own measurement."
    ),
    measured_on=_ZEPHYR_PRIVILEGE_MEASUREMENTS,
    summary="no user accounts on the device shell",
)
"""Why an embedded host refuses ``user=`` on ``run``, ``exec`` and ``login``."""


@dataclass(slots=True, kw_only=True)
class EmbeddedHost(UserlandHost, RemoteHost):
    """OS-agnostic bare-metal / RTOS host reached over telnet.

    :class:`EmbeddedHost` carries no OS-specific defaults. A ``command_frame``
    must be supplied — either via a profile, a subclass (e.g.
    :class:`ZephyrHost`), or an explicit constructor argument — or construction
    raises ``ValueError`` (fail loud). :class:`ZephyrHost` is the in-tree
    concrete subclass and worked example.

    Every field this class shares with the unix family lives on
    :class:`~otto.host.remote_host.RemoteHost`; what follows is the embedded
    family's own, plus the value-policy overrides below.

    It composes :class:`~otto.host.userland.UserlandHost` for the ``probe``
    verb alone (the mixin's ``__slots__ = ()`` keeps it compatible with
    ``@dataclass(slots=True)``). The userland hook keeps the mixin's ``None``
    answer -- an RTOS has no GNU userland to resolve -- so the userland
    section of ``otto host <id> probe`` states exactly that, and the protocol
    survey below it does the work for this family.
    """

    capabilities = HostCapabilities(
        sudo=OptionSupport.refused(limitation=_NO_SUDO),
        expects=OptionSupport.honoured(),
        user_refusal=_NO_USERS,
        run_user=UserSupport.refused,
        exec_user=UserSupport.refused,
        put_user=UserSupport.refused,
        get_user=UserSupport.refused,
        show_progress=True,
        session_identity=SessionIdentity.none,
        transfer_family="embedded",
        note=(
            "A serial console has no user to switch to, and transfer ownership "
            "follows the connection's own identity. Refuses `put`/`get` with "
            "`--recursive`; moves one file at a time, so `--concurrent` is a "
            "no-op."
        ),
    )
    """What this family promises. :class:`ZephyrHost` inherits it unchanged --
    a Zephyr target answers ``user=`` no differently from any other embedded
    one. See :class:`~otto.host.capability_grid.HostCapabilities`."""

    os_type: OsType = "embedded"

    has_bash: bool = False

    term: str = menu_capability(family="embedded", name="term").default_pin

    transfer: str = menu_capability(family="embedded", name="transfer").default_pin

    valid_terms: list[str] = field(
        default_factory=menu_capability(family="embedded", name="term").fresh_menu
    )

    valid_transfers: list[str] = field(
        default_factory=menu_capability(family="embedded", name="transfer").fresh_menu
    )

    filesystem: EmbeddedFileSystem = field(default_factory=NoFileSystem)
    """On-device filesystem variant — e.g. :class:`~otto.host.embedded_filesystem.FatRamFileSystem`,
    :class:`~otto.host.embedded_filesystem.LittleFsFileSystem`, or
    :class:`~otto.host.embedded_filesystem.NoFileSystem` (the default).
    Carries the mount path, the optional ``fs mount`` command, and the
    command-formation hooks the transfer code and the embedded monitor's
    disk parser drive. See :mod:`otto.host.embedded_filesystem`.

    Lab data declares the variant by string in the ``filesystem`` field;
    the host factory resolves the string to a class. Projects can
    register custom variants via
    :func:`otto.host.embedded_filesystem.register_filesystem`."""

    loader: BinaryLoader | None = None
    """Binary-load strategy for this target's runtime (e.g. Zephyr LLEXT).
    Unlike ``command_frame`` it is *optional* — many embedded hosts never load
    binaries. Lab data declares it by string in the ``loader`` field (e.g.
    ``"llext-hex"``); ``__post_init__`` resolves the string to an instance.
    ``load()`` / ``unload()`` fail loud (``ValueError``) when it is None. Projects
    register custom loaders via
    :func:`otto.host.binary_loader.register_binary_loader`."""

    _file_transfer: EmbeddedFileTransfer = field(init=False, repr=False)
    """Handles ``get``/``put`` over the device shell for this host."""

    def __post_init__(self) -> None:
        RemoteHost.__post_init__(self)

        self.id = self._generate_id()
        if not self.name:
            self.name = self._generate_name()

        # Lab JSON serializes ``filesystem`` as a string; the host factory
        # resolves it to a class instance for declared hosts, but a directly-
        # constructed EmbeddedHost may still pass a string here. Coerce.
        if isinstance(self.filesystem, str):
            from .embedded_filesystem import build_filesystem

            self.filesystem = build_filesystem(self.filesystem)

        # Same for ``command_frame`` and ``landing_frame`` — lab JSON declares
        # both dialects by name, one shared import serving both coercions.
        if isinstance(self.command_frame, str) or isinstance(self.landing_frame, str):
            from .command_frame import build_command_frame

            if isinstance(self.command_frame, str):
                self.command_frame = build_command_frame(type_name=self.command_frame)
            if isinstance(self.landing_frame, str):
                self.landing_frame = build_command_frame(type_name=self.landing_frame)

        if self.session_setup is not None:
            from .session_setup import session_setup_from_spec  # off the startup graph on purpose

            self.session_setup = session_setup_from_spec(self.session_setup)

        # Same for ``loader`` — lab JSON declares the binary-load strategy by
        # name. Optional, so no fail-loud here (load()/unload() check at call).
        if isinstance(self.loader, str):
            from .binary_loader import build_binary_loader

            self.loader = build_binary_loader(self.loader)

        self.power_control = power_control_from_spec(value=self.power_control, host_id=self.id)

        # A bare 'embedded' host carries no shell-framing dialect. Fail loud
        # rather than silently inheriting one, so a misconfigured non-Zephyr
        # host is caught at construction, not at first command.
        if self.command_frame is None:
            raise ValueError(
                f"EmbeddedHost {self.name!r} has no command_frame. A bare "
                f"'embedded' host carries no shell-framing dialect. Set os_type "
                f'to a profile that supplies one (e.g. "zephyr"), or pass an '
                f"explicit command_frame."
            )

        # Lab JSON serializes ``default_dest_dir`` as a string; coerce so
        # callers can use Path arithmetic uniformly. When the field was left
        # at its empty default and the filesystem declares a mount, fall back
        # to that mount so fan-out callers land on the FS root automatically.
        if not isinstance(self.default_dest_dir, Path):
            self.default_dest_dir = Path(self.default_dest_dir)
        if self.default_dest_dir == Path() and self.filesystem.mount is not None:
            self.default_dest_dir = Path(self.filesystem.mount)

        settle_selections(self, family="embedded")

        # An RTOS shell has no login step — force ``login=False`` on both the
        # telnet and the console options so the connection never blocks
        # waiting for a ``login:`` prompt that the device will never send.
        if self.term == "console" and self.console_options.login:
            logger.debug(f"{self.name}: console_options.login overridden to False (no RTOS login)")
        self._build_connection_state()

    @override
    def _rebuild_connections(self) -> None:
        """Recreate the ConnectionManager and its dependents, dropping the old ones unclosed.

        This family's override of the ``_rebuild_connections`` hook that
        :meth:`~otto.host.host.BaseHost.rebuild_connections` calls: how a host
        moves to another event loop (or a rebooted board). The old
        manager's transports may belong to a dead loop, so they are abandoned
        rather than closed: released at once, with no I/O
        (``ConnectionManager.abandon``). That includes a cached console
        client, since the console server serves one client and a client left
        holding it would refuse every dial the new manager makes, and its hop
        transports, which nothing else would close.
        """
        abandon = getattr(self._connections, "abandon", None)
        if abandon is not None:
            abandon()
        self._build_connection_state()

    @override
    def _build_connections(self) -> ConnectionManager:
        """Construct the console backend for the current ``term`` via the registry seam.

        Shared by construction, :meth:`rebuild_connections` and the fresh down probe.
        """
        hop_transport = self._build_hop_transport() if self.hop else None
        # Through the registry, as a unix host builds: a backend registered over
        # `telnet` or `console` reaches this family too (#601). The embedded
        # options are forced in the context, so every backend sees them: an RTOS
        # shell has no login step, and its one console serves one client.
        telnet_options = replace(self.telnet_options, login=False, single_client_console=True)
        return build_term_backend(
            name=self.term,
            ctx=TermContext(
                ip=self.ip,
                creds=self.creds,
                term=self.term,
                name=self.name,
                hop=hop_transport,
                telnet_options=telnet_options,
                console_options=replace(self.console_options, login=False),
                # The bound method, not its result: the server is looked up in
                # the lab on the first console dial, never at construction.
                console_endpoint=self.console_endpoint if self.term == "console" else None,
                host_id=self.id,
                release_quiet=self.release_quiet,
            ),
        )

    def _build_connection_state(self) -> None:
        """Build the connection manager, session manager and transfer backend from the fields.

        Shared by ``__post_init__`` and :meth:`rebuild_connections`, so a
        rebuilt host is wired exactly as a new one.
        """
        self._connections = self._build_connections()
        self._session_mgr = SessionManager(
            connections=self._connections,
            name=self.name,
            log_command=self._log_command,
            log_output=self._log_output,
            fold_log=self._session_fold(),
            command_frame=self.command_frame,
            default_init_timeout=_EMBEDDED_INIT_TIMEOUT,
            # This family was the only one omitting it, so every session-layer
            # message that names a host — `perform_switch`'s proxy errors, a
            # dry run's `CommandNotRunError` — said `host ''` here. `self.id`
            # rather than `self.name` to match the three sibling families
            # (unix, local, docker) and the field's own name; `__post_init__`
            # assigns it above, so it is populated by this line.
            host_id=self.id,
            landing_frame=self.landing_frame,
            session_setup=self.session_setup,
        )
        self._file_transfer = cast(
            "EmbeddedFileTransfer",
            build_transfer_backend(
                name=self.transfer,
                ctx=TransferContext(
                    transfer=self.transfer,
                    host_name=self.name,
                    exec_cmd=lambda *a, **kw: self._run_one_in_turn(
                        "transfer", *a, owned=True, **kw
                    ),
                    filesystem=self.filesystem,
                    max_filename_len=self.max_filename_len,
                ),
            ),
        )

    def _live_file_transfer(self) -> "EmbeddedFileTransfer":
        """Return the transfer backend, after claiming the running loop (see ``_claim_loop``)."""
        self._claim_loop()
        return self._file_transfer

    ####################
    #  Connection
    ####################

    @override
    async def _release_probe_line(self) -> None:
        """On a ``console`` term, release the cached client: the one console serves one client."""
        if self.term != "console":
            return
        abandon_console = getattr(self._live_connections(), "abandon_console", None)
        if abandon_console is not None:
            abandon_console()

    @override
    async def _probe_with(self, conns: ConnectionManager) -> None:
        """Open the single console (telnet or console term) on *conns*."""
        await (conns.console() if self.term == "console" else conns.telnet())

    ####################
    #  Command execution
    ####################

    @override
    def _shares_one_line(self) -> bool:
        """Answer True: an embedded target has one console and no second session beside it."""
        return True

    async def _run_one_in_turn(self, verb: str, *args: Any, **kwargs: Any) -> CommandResult:
        """One command on the console, entered as *verb*: the transfer's and the file ops'.

        The commands a file transfer or a file operation type reach the
        session without going through ``run`` or ``exec``, so they enter the
        host here (:meth:`~otto.host.host.BaseHost._host_entry`). A file
        operation's one command takes the line's turn; a transfer's commands
        re-enter the turn :meth:`put` or :meth:`get` holds over all of them.
        """
        async with self._host_entry(verb):
            return await self._run_one(*args, **kwargs)

    async def _session_cmd_in_turn(self, verb: str, **kwargs: Any) -> CommandResult:
        """One ``SessionManager.run_cmd`` on the console, entered as *verb*: the loader's."""
        async with self._host_entry(verb):
            return await self._live_session_mgr().run_cmd(**kwargs)

    @override
    async def run_login(self, *, user: str | None = None, force: bool = False) -> None:
        """Bridge the board's one shell to the local terminal, over telnet or a console.

        The call holds the line's turn from before otto's own session (and
        any named one) is closed until the login's client has let go of the
        line, so a ``run``, an ``exec`` or a transfer waits for its end, and
        a login waits for theirs.

        The one line otto types is the command frame's
        :meth:`~otto.host.command_frame.CommandFrame.restore_interactive`,
        which makes the shell show what the user types; a host with a
        ``session_setup`` hook runs the hook first. No window size is sent:
        over telnet the board closes the connection on one, and over a
        console its bytes land in the shell's input. A hook works on a shell
        that does not echo, as in otto's own session.

        *user* is refused before this is called. *force* only reports that
        there is no login to reset.

        Raises:
            ConnectionError: the board closed the line before it sent
                anything, which is what some boards do while another client
                holds them. Others leave the login open and silent, and
                nothing is raised.
        """
        from .interact import run_telnet_login  # only a login needs the bridge

        assert self.command_frame is not None  # noqa: S101 — internal invariant: __post_init__ refuses a host without one
        async with self._host_entry("login"):
            # Before anything is closed or dialled: a bad OTTO_INIT_TIMEOUT is refused here.
            bridge = self._bridge_setup()
            async with self._dedicated_line(
                credentials=self._live_connections().credentials,
                interactive=bridge is None,
                window_size=False,
            ) as client:
                what = f"closed the connection before it sent anything; {_SLOT_HELD}"
                await run_telnet_login(
                    client=client,
                    host_name=self.name,
                    via_login=client.user,
                    host_id=self.id,
                    bridge_setup=bridge,
                    transport_label=self.term,
                    notice=self._nothing_to_reset() if force else None,
                    last_line=self.command_frame.restore_interactive(),
                    said_nothing=(
                        client._fail(what)  # noqa: SLF001 — intra-package: names the console and its server
                        if self.term == "console"
                        else ConnectionError(f"{self.name}: {what}")
                    ),
                )

    @override
    async def run_logout(self) -> Result:
        """Report that there is nothing to reset: an RTOS console has no login step.

        The console term forces ``console_options.login`` off for an embedded
        host, so no login prompt exists to return the line to; nothing is
        dialled. Any other term is refused, as on a unix host.
        """
        self._refuse_console_verb("logout")
        return Result(
            status=Status.Success,
            value=self._nothing_to_reset(),
        )

    @override
    def _terminal_limitation(
        self, terminal: bool, *, verb: Literal["run", "exec", "open_session"]
    ) -> str | None:
        """Refuse a session without a terminal: an embedded target's one console is a terminal."""
        return (
            None
            if terminal
            else "is not available on an embedded host, whose console is a terminal"
        )

    def _require_loader(self) -> BinaryLoader:
        """Return this host's binary loader, or fail loud if none is declared."""
        if self.loader is None:
            raise ValueError(
                f"EmbeddedHost {self.name!r} has no binary loader. Declare a "
                f"'loader' (e.g. \"llext-hex\") in the host's profile/lab data, "
                f"or pass an explicit loader, before calling load()/unload()."
            )
        return self.loader

    ####################
    #  File transfer
    ####################

    @override
    @cli_exposed(success="Download complete.", dry_run_preview=True)
    async def get(
        self,
        src_files: Annotated[
            list[Path] | Path,
            Arg(elem_type=Path, help="Remote file(s) to download."),
        ],
        dest_dir: Path,
        *,
        user: Annotated[
            str | None,
            Opt(
                help="Not supported on this host type — containers chown, "
                "unix hosts authenticate as the user."
            ),
        ] = None,
        show_progress: Annotated[bool, Exclude] = True,
        recursive: Annotated[bool, Opt(short="-r", help="Recurse into directory sources.")] = False,
        concurrent: Annotated[bool, Opt(help=CONCURRENT_HELP)] = True,
    ) -> Result:
        """Transfer files from the embedded host to the local machine.

        Delegates to :class:`~otto.host.transfer.EmbeddedFileTransfer`,
        which speaks the device shell (the ``console`` backend uses Zephyr's
        ``fs`` commands). One file at a time -- an embedded target has a
        single console -- so ``concurrent`` is accepted and is a no-op; see
        :ref:`concurrent-transfers`.

        ``recursive`` is not supported: see :ref:`recursive-transfers`.
        """
        if recursive:
            raise NotImplementedError(
                f"{self.name}: get(recursive=True) is not supported on EmbeddedHost — "
                f"a console transfer of a tree needs its own measurement; transfer files one by one"
            ) from None
        if user is not None:
            raise NotImplementedError(
                f"{self.name}: get(user=...) is not supported on EmbeddedHost — "
                f"transfer ownership follows the connection's own identity"
            ) from None
        if not isinstance(src_files, list):
            src_files = [src_files]
        if is_dry_run():
            return self._dry_run_transfer("GET", src_files, dest_dir)
        # One turn for every command of the transfer: another caller's would
        # land in the middle of a file.
        async with self._host_entry("get"):
            with SuppressCommandOutput(host=cast("Host", self)):
                return await self._live_file_transfer().get_files(
                    src_files=src_files,
                    dest_dir=dest_dir,
                    show_progress=show_progress,
                    concurrent=concurrent,
                )

    @override
    @cli_exposed(success="Transfer complete.", dry_run_preview=True)
    async def put(
        self,
        src_files: Annotated[
            list[Path] | Path, Arg(elem_type=Path, help="Local file(s) to upload.")
        ],
        dest_dir: Path,
        *,
        mode: Annotated[
            int | str | None,
            Opt(help="Octal permission bits for the uploaded file(s), e.g. 755, 0644, 0o4755."),
        ] = None,
        user: Annotated[
            str | None,
            Opt(
                help="Not supported on this host type — containers chown, "
                "unix hosts authenticate as the user."
            ),
        ] = None,
        show_progress: Annotated[bool, Exclude] = True,
        recursive: Annotated[bool, Opt(short="-r", help="Recurse into directory sources.")] = False,
        concurrent: Annotated[bool, Opt(help=CONCURRENT_HELP)] = True,
    ) -> Result:
        """Transfer files from the local machine to the embedded host.

        Delegates to :class:`~otto.host.transfer.EmbeddedFileTransfer`
        (the ``console`` backend writes via Zephyr's chunked ``fs write``).
        One file at a time -- an embedded target has a single console -- so
        ``concurrent`` is accepted and is a no-op; see
        :ref:`concurrent-transfers`.

        ``dest_dir`` is resolved against :attr:`default_dest_dir` so a
        generic ``Path()`` from a fan-out caller lands on the host's
        mounted filesystem (e.g. ``/RAM:`` on a FAT target) rather than on
        Zephyr's bare ``/``, which has no FS and rejects opens with
        ``-ENOENT``.

        A non-``None`` *mode* is **rejected before any bytes move**: an
        embedded filesystem (FAT, LittleFS) has no permission bits to set, so
        accepting one would be a silent lie. The parameter exists on the
        signature only so the failure names this host and backend rather than
        surfacing as an unknown-argument error.

        ``recursive`` is not supported: see :ref:`recursive-transfers`.
        """
        if recursive:
            raise NotImplementedError(
                f"{self.name}: put(recursive=True) is not supported on EmbeddedHost — "
                f"a console transfer of a tree needs its own measurement; transfer files one by one"
            ) from None
        if user is not None:
            raise NotImplementedError(
                f"{self.name}: put(user=...) is not supported on EmbeddedHost — "
                f"transfer ownership follows the connection's own identity"
            ) from None
        if not isinstance(src_files, list):
            src_files = [src_files]
        dest_dir = self._resolve_dest(dest_dir)
        if is_dry_run():
            return self._dry_run_transfer("PUT", src_files, dest_dir, mode)
        async with self._host_entry("put"):  # one turn, as in get()
            with SuppressCommandOutput(host=cast("Host", self)):
                return await self._live_file_transfer().put_files(
                    src_files=src_files,
                    dest_dir=dest_dir,
                    show_progress=show_progress,
                    mode=mode,
                    concurrent=concurrent,
                )

    ####################
    #  File operations
    ####################

    @cli_exposed(output_dir=False, help_="Check whether path exists on the device (`fs ls`).")
    async def exists(self, path: "str | Path") -> bool:
        """Return ``True`` when *path* exists on the device (via ``fs ls``).

        Raises:
            ~otto.result.CommandNotRunError: under a dry run, which asked the
                device nothing — see
                :func:`~otto.host.host.refuse_declined_fact`.
        """
        result = await self._run_one_in_turn(
            "exists",
            self.filesystem.ls_command(str(path)),
            timeout=DEFAULT_COMMAND_TIMEOUT,
            owned=True,
        )
        refuse_declined_fact(result, asked=f"exists({str(path)!r})")
        return result.status.is_ok

    @cli_exposed(
        output_dir=False,
        help_="List entry names in path on the device (`fs ls`); `--all` has no effect.",
    )
    async def ls(
        self,
        path: "Annotated[str | Path, Arg()]" = ".",
        *,
        all: bool = False,  # noqa: A002, ARG002 — A002: CLI-exposed param name; ARG002: required by UnixHost.ls override signature
    ) -> list[str]:
        """List entry names in *path* via the device ``fs ls`` former.

        Raises:
            ~otto.result.CommandNotRunError: under a dry run — see
                :func:`~otto.host.host.refuse_declined_fact`.
        """
        result = await self._run_one_in_turn(
            "ls",
            self.filesystem.ls_command(str(path)),
            timeout=DEFAULT_COMMAND_TIMEOUT,
            owned=True,
        )
        refuse_declined_fact(result, asked=f"ls({str(path)!r})")
        if not result.status.is_ok:
            return []
        return [line for line in result.output.splitlines() if line]

    @cli_exposed(
        help_="Remove path on the device (`fs rm`); `--recursive` and `--force` have no effect."
    )
    async def rm(
        self,
        path: "str | Path",
        *,
        recursive: bool = False,  # noqa: ARG002 — required by UnixHost.rm override signature (flags not supported on embedded)
        force: bool = False,  # noqa: ARG002 — required by UnixHost.rm override signature (flags not supported on embedded)
    ) -> Result:
        """Remove *path* via the device ``fs rm`` former (flags ignored)."""
        result = await self._run_one_in_turn(
            "rm",
            self.filesystem.rm_command(str(path)),
            timeout=DEFAULT_COMMAND_TIMEOUT,
            owned=True,
        )
        return Result(status=result.status, msg=result.output)

    def _no_fileop(self, name: str) -> NoReturn:
        raise NotImplementedError(
            f"{name}() is not supported on embedded host {self.name!r}; the "
            f"device shell has no equivalent. Use get()/put() for reads/writes."
        ) from None

    async def mkdir(self, path: "str | Path", *, parents: bool = True) -> Result:  # noqa: ARG002 — required by UnixHost.mkdir override signature (always raises)
        """Not supported — embedded targets have no shell ``mkdir`` equivalent."""
        self._no_fileop("mkdir")

    async def cp(
        self,
        src: "str | Path",  # noqa: ARG002 — required by UnixHost.cp override signature (always raises)
        dst: "str | Path",  # noqa: ARG002 — required by UnixHost.cp override signature (always raises)
        *,
        recursive: bool = False,  # noqa: ARG002 — required by UnixHost.cp override signature (always raises)
    ) -> Result:
        """Not supported — embedded targets have no shell ``cp`` equivalent."""
        self._no_fileop("cp")

    async def mv(self, src: "str | Path", dst: "str | Path") -> Result:  # noqa: ARG002 — required by UnixHost.mv override signature (always raises)
        """Not supported — embedded targets have no shell ``mv`` equivalent."""
        self._no_fileop("mv")

    async def read_file(self, path: "str | Path") -> str:  # noqa: ARG002 — required by UnixHost.read_file override signature (always raises)
        """Not supported — use :meth:`get` to retrieve files from an embedded target."""
        self._no_fileop("read_file")

    async def write_file(
        self,
        path: "str | Path",  # noqa: ARG002 — required by UnixHost.write_file override signature (always raises)
        *,
        data: str,  # noqa: ARG002 — required by UnixHost.write_file override signature (always raises)
        append: bool = False,  # noqa: ARG002 — required by UnixHost.write_file override signature (always raises)
    ) -> Result:
        """Not supported — use :meth:`put` to send files to an embedded target."""
        self._no_fileop("write_file")

    ####################
    #  Binary load
    ####################

    @cli_exposed(
        success="Binary loaded.",
        dry_run_preview=True,
        help_="Load a binary into the device runtime through the host's binary loader.",
    )
    async def load(
        self,
        file: Annotated[Path, Arg(help="Binary to load into the device runtime.")],
        *,
        name: Annotated[str, Opt(help="Name to register the loaded binary under.")],
        show_progress: Annotated[bool, Exclude] = False,
        timeout: Annotated[float, Exclude] = 120.0,
    ) -> Result:
        """Load a binary into the device runtime via the host's binary loader.

        Distinct from :meth:`put` (a *file* transfer to a mounted filesystem):
        ``load`` pushes a binary into the target's loader (e.g. Zephyr LLEXT's
        ``llext load_hex``), with no destination file. The payload is read from
        *file*, formatted into the device command by the loader, and sent with
        ``log=LogMode.NEVER`` so the (large) encoded payload never reaches the
        console or log. Returns a :class:`~otto.result.Result`; ``msg`` carries
        the device's failure text on error.

        ``show_progress`` is **off by default** (the bar only renders in
        interactive / ``otto run``; under ``otto test`` output is captured). When
        enabled it drives a transfer-style Rich bar from the paced telnet write
        of the payload — the only measurable progress (the device's relocation
        emits no incremental signal). Fails loud (``ValueError``) if the host
        declares no loader.
        """
        loader = self._require_loader()
        if is_dry_run():
            return self._dry_run_transfer("LOAD", [file], Path(name))
        payload = file.read_bytes()
        cmd = loader.load_command(name, payload)
        if show_progress:
            async with _acquire_shared_progress() as progress:
                handler = make_rich_progress_handler(progress=progress, host_name=self.name)

                def _wp(done: int, total: int) -> None:
                    handler(str(file), f"{self.name}:{name}", done, total)

                result = await self._session_cmd_in_turn(
                    "load",
                    cmd=cmd,
                    timeout=timeout,
                    log=LogMode.NEVER,
                    write_progress=_wp,
                    owned=True,
                )
        else:
            result = await self._session_cmd_in_turn(
                "load", cmd=cmd, timeout=timeout, log=LogMode.NEVER, owned=True
            )
        ok, reason = loader.check_loaded(result.output)
        if ok:
            return Result(status=Status.Success)
        return Result(status=Status.Error, msg=f"load {name} from {file} failed: {reason}")

    @cli_exposed(
        success="Binary unloaded.",
        dry_run_preview=True,
        help_="Unload a binary from the device runtime; succeeds if it is not loaded.",
    )
    async def unload(
        self,
        name: Annotated[str, Arg(help="Name of the binary to unload.")],
        *,
        timeout: Annotated[float, Exclude] = 20.0,
    ) -> Result:
        """Unload *name* from the device runtime, draining to full eviction.

        Some loaders (LLEXT) refcount a resident binary, so one unload may only
        decrement it. ``unload`` loops the loader's unload command until
        :meth:`~otto.host.binary_loader.BinaryLoader.is_fully_unloaded` reports
        the binary gone (bounded by ``loader.max_unload_rounds``). Idempotent:
        unloading something not loaded succeeds on the first round. Returns a
        :class:`~otto.result.Result`; fails loud (``ValueError``) if no loader
        is declared.
        """
        loader = self._require_loader()
        if is_dry_run():
            return self._dry_run_transfer("UNLOAD", [], Path(name))
        cmd = loader.unload_command(name)
        last = ""
        for _ in range(loader.max_unload_rounds):
            result = await self._session_cmd_in_turn("unload", cmd=cmd, timeout=timeout, owned=True)
            last = result.output
            if loader.is_fully_unloaded(result.output):
                return Result(status=Status.Success)
        return Result(
            status=Status.Error,
            msg=(
                f"{name} still resident after {loader.max_unload_rounds} "
                f"unload rounds: {last.strip()}"
            ),
        )


@final
@dataclass(slots=True, kw_only=True)
class ZephyrHost(EmbeddedHost):
    """A Zephyr RTOS host — the concrete, registered embedded host.

    This is the worked example for shipping a host subclass: it declares nothing
    of its own and re-states only the Zephyr-specific field VALUES that
    :class:`EmbeddedHost` does not assume, and is registered under
    ``os_type: "zephyr"`` via
    :func:`otto.host.os_profile.register_host_class`. External repositories
    register their own ``EmbeddedHost``/``UnixHost`` subclasses the same way
    (from an init module listed in ``.otto/settings.toml``), and may layer
    per-build ``OsProfile`` data bundles over them.
    """

    os_type: OsType = "zephyr"

    os_name: str | None = "Zephyr"

    command_frame: "CommandFrame | None" = field(default_factory=ZephyrFrame)

    # A stock Zephyr sends a lost packet again after 200 to 300 ms, and its
    # shell sends a prompt up to 100 ms late.
    release_quiet: float = 0.45

    ####################
    #  Power / reboot
    ####################

    @override
    async def _soft_reboot(self) -> Result:
        # UNREACHABLE UNDER A DRY RUN, and unsafe there: the `Success` is
        # returned whatever `run` answered, so a dry run's `NotRun` decline
        # would be reported as a reboot. `BaseHost.reboot`'s dry-run arm
        # returns above the only call site — a future caller reaching this
        # under a dry run needs its own arm. Same note as
        # `UnixHost._soft_reboot`.
        await run_own(self, "kernel reboot cold", timeout=10.0)
        return Result(status=Status.Success)

    @override
    async def _uptime(self) -> float | None:
        """Return the uptime from ``kernel uptime`` (``Uptime: <int> ms`` on 2.7, 3.7 and 4.4)."""
        output = await self._uptime_output("kernel uptime")
        found = re.findall(r"^\s*Uptime: (\d+) ms\s*$", output, flags=re.MULTILINE)
        return int(found[0]) / 1000 if len(found) == 1 else None
