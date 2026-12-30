"""
Unix host class.

Unix hosts (Linux being the concrete kernel today; BSD trivially
compatible) accessed over the network via SSH or Telnet, with bash as the
remote shell. Manages two responsibilities:

- Command execution

  - SSH (via asyncssh)
  - telnet (via telnetlib3)

- File transfers

  - SCP (via asyncssh)
  - SFTP (via asyncssh)
  - FTP (via aioftp)
  - netcat (via commands on the client and host)

All kinds of host connections, for command execution and for file transfers, should be able to
establish a connection first, keep it open, and then use it for multiple commands and transfers.
Host connections can be explicitly closed by calling the `.close()` method (or via ``async with``),
and any still-open connections are closed automatically when the host's context scope exits.

The `.run()` method runs a single command (str) or a list of commands. Depending on the `.term`
value the correct connection type (ssh or telnet) is used without being specified as an argument.

The `.put()` and `.get()` methods both take a single file or a list of files. Depending on the
`.transfer` value the correct connection type (scp, sftp, ftp, or netcat) is used without being
specified as an argument.

History: this class was originally named ``RemoteHost``. With the introduction of
:class:`~otto.host.embedded_host.EmbeddedHost` for bare-metal/RTOS targets, ``RemoteHost`` is
now an abstract base for any network-reached host and the bash-on-SSH/Telnet concrete class lives
here as ``UnixHost``.
"""

# TODO: Consider having a single function that takes a connection, and does the lower level asyncio stuff  # noqa: E501 — TODO comment
# For example, run could dynamically dispatch to _runSshCmds(), which would pass along the _ssh_conn member  # noqa: E501 — TODO comment
# Then the _ssh_conn would be the connection used in an "async with" block to issue the command.
# Main problem here is that eash library uses its own method names to run commands and put/get files
# Possibly make the homegrown TelnetClient class mirror asyncssh? that could really help with design symmetry.  # noqa: E501 — TODO comment
import asyncio
import contextlib
import logging
import re
import socket
from contextvars import ContextVar
from dataclasses import (
    dataclass,
    field,
    replace,
)
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Annotated,
    cast,
)

from pydantic import SecretStr
from typing_extensions import override

from ..link.host_slot import HostImpairments, HostImpairReport, HostRepairReport, host_form
from ..link.options import (
    Corrupt,
    Delay,
    Direction,
    Duplicate,
    Expire,
    ImpairInterface,
    ImpairPort,
    Interface,
    Jitter,
    Loss,
    Proto,
    Rate,
    Reorder,
    RepairPort,
    Side,
    impair_request,
    repair_selector,
)
from ..logger.mode import LogMode
from ..models.base import Cred, cred_identity
from ..result import CommandResult, Result
from ..utils import (
    Arg,
    Exclude,
    Opt,
    Status,
    WaitTimeoutError,
    _prints_errors_unfolded,
    cli_exposed,
    wait_for_async,
)
from .capability import menu_capability, settle_selections
from .capability_grid import HostCapabilities, OptionSupport, SessionIdentity, UserSupport
from .command_frame import ExecInput, build_command_frame
from .connections import (
    ConnectionManager,
    TermContext,
    _UserConnections,
    build_term_backend,
)
from .errors import (
    CommandValueError,
    ConsoleError,
    ForgetResult,
    HostCommandError,
    UnsupportedOnUserlandError,
)
from .file_ops import PosixFileOps
from .host import (
    CONCURRENT_HELP,
    CredentialExpect,
    Expect,
    Host,
    SuppressCommandOutput,
    _ConsoleReset,
    _owned_choice,
    _validate_user,
    exec_own,
    is_dry_run,
    own_exec_needs_shell,
    refuse_declined_fact,
    runs_stock_exec,
)
from .interact import run_ssh_login, run_telnet_login
from .login_proxy import LoginProxyError, cred_for, resolve_chain
from .options import (
    FtpOptions,
    NcOptions,
    ScpOptions,
    SftpOptions,
    SshOptions,
    UserlandOptions,
)
from .os_profile import ProfileFields, construction_fields, resolve_console_prompts
from .power import power_control_from_spec
from .privilege import PosixPrivilege
from .remote_host import RemoteHost
from .session import (
    SessionManager,
)
from .transfer import TransferContext, aggregate_transfer, build_transfer_backend
from .transfer.unix_base import UnixFileTransfer
from .userland import (
    APPLET_ABSENT,
    APPLET_PRESENT,
    Userland,
    applet_capability,
    refuse_if_gapped,
)
from .value_reader import AbsolutePath, read_value

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable

    # `otto.host.console` stays off the CLI startup import graph: the console
    # branches import it lazily, so the names are for annotations only.
    from .console import ConsoleState
    from .recursive_transfer import RemoteListing

logger = logging.getLogger(__name__)

_RECOVERY_PROBE_TIMEOUT = 10.0
"""Per-attempt bound for the post-reboot shell probe (`exec "true"`)."""

_UPTIME_COMMAND = "cat /proc/uptime /proc/1/stat"
"""What a unix host is asked for its uptime: no root, and BusyBox has both files."""

_UPTIME_LINE = re.compile(r"\s*(\d+\.\d\d) \d+\.\d\d\s*")
"""``/proc/uptime`` as every kernel writes it: two numbers with two decimals."""

_INIT_STAT_HEAD = re.compile(r"\s*1 \(")
_STAT_START_FIELD = 22
"""The field of ``/proc/<pid>/stat`` that holds when the process started, in clock ticks."""

_CONTAINER_INIT_TICKS = 3000
"""Ticks after the machine's boot beyond which process 1 is a container's, not the machine's.

One hundred ticks are a second. A container's ``/proc/uptime`` can be that of the
machine around it, and its process 1 started with the container, long after.
"""


def _init_start_ticks(output: str) -> int | None:
    """Return when process 1 started, in ticks after the boot, from its ``stat`` line, if shown.

    The fields after the process name count from the LAST ``)``: the name may
    hold spaces and parentheses.
    """
    for line in output.splitlines():
        if _INIT_STAT_HEAD.match(line) is None:
            continue
        fields = line[line.rfind(")") + 1 :].split()
        index = _STAT_START_FIELD - 3  # the first field after the name is the third
        if len(fields) > index and re.fullmatch(r"[0-9]+", fields[index]):
            return int(fields[index])
    return None


def _uptime_from_proc(output: str) -> float | None:
    """Return the host's uptime in seconds from ``cat /proc/uptime /proc/1/stat``, else ``None``.

    Exactly one line must be ``/proc/uptime``'s. A host whose process 1
    started more than :data:`_CONTAINER_INIT_TICKS` ticks after the machine's
    boot is taken for a container, and ``None`` too: its ``/proc/uptime`` may
    be its machine's. Nothing is subtracted, because where the container has
    its own uptime a subtraction would call an old boot new. An unreadable
    ``/proc/1/stat`` changes nothing.
    """
    found = [m for line in output.splitlines() if (m := _UPTIME_LINE.fullmatch(line))]
    if len(found) != 1:
        return None
    started = _init_start_ticks(output)
    if started is not None and started > _CONTAINER_INIT_TICKS:
        return None
    return float(found[0].group(1))


GNU_SHUTDOWN = "shutdown -h now"
"""The coreutils/systemd spelling, and still the default when nothing says otherwise.

Exactly what ``UnixHost.shutdown`` emitted, unconditionally, before
:func:`shutdown_command` existed -- which is the whole reason it is the fallback
rather than :data:`BUSYBOX_POWEROFF`. A host whose applet batch could not be
asked gets this and is therefore UNCHANGED by the probe; falling back the other
way would quietly re-spell the command on every host otto has ever run against,
which is not something any measurement here asked for.
"""

BUSYBOX_POWEROFF = "poweroff"
"""The spelling a BusyBox device actually has. Measured, not inferred.

``shutdown`` is absent and ``poweroff`` present on all five matrix artifacts --
1.16.1, 1.21.1, 1.28.1, 1.31.0 and 1.35.0 -- recorded per row by
``tests/integration/busybox_bed/test_applet_userland.py`` and by the ``shutdown-command``
record in :data:`~otto.host.userland.GAPS`. Not a BusyBox-only spelling: a GNU
host normally has ``poweroff`` too, so this arm is only ever reached on a device
that answered "no ``shutdown``".
"""


def shutdown_command(userland: "Userland", *, host: str = "") -> str:
    """Return the shutdown spelling *userland* actually has.

    **The gap registry's fourth product call site, and the first that FIXES a
    surface rather than declining it.** The other three --
    :func:`otto.host.session.refuse_if_typed_line_would_be_cut`,
    :func:`otto.host.daemon.refuse_if_launch_wrapper_needs_bash` and
    :func:`otto.host.file_ops.refuse_if_base64_is_absent` -- all answer a
    measured device limitation by refusing. This one answers it by asking the
    device which spelling it has and emitting that, so a BusyBox host is shut
    down instead of being told otto cannot.

    THREE OUTCOMES:

    * ``shutdown`` present -- :data:`GNU_SHUTDOWN`, unchanged from what otto
      emitted before this function existed. A GNU host takes this arm and
      nothing about it moves;
    * ``shutdown`` absent, ``poweroff`` present -- :data:`BUSYBOX_POWEROFF`.
      Every matrix row lands here;
    * both measured absent -- refused through
      :func:`~otto.host.userland.refuse_if_gapped`, so the message, the
      evidence and the docs anchor are the ``shutdown-command`` record's and
      not a second, drifting copy. Downgrading that record to ``untested``
      stops the refusal and the caller falls back to :data:`GNU_SHUTDOWN` --
      the CALLER decides this host is in the measured class, the TABLE decides
      whether that class is refused at all.

    **WHY THE CHOICE READS THE VALUE ALONE WHILE THE REFUSAL ASKS
    :meth:`~otto.host.userland.Userland.is_settled` FIRST.** The two
    neighbouring guards do the opposite of the first half of that and the
    difference is deliberate, not an inconsistency. ``is_settled`` draws the
    line itself: *a consumer that DEGRADES may read the value alone --
    degrading on a guess costs a weaker mode. A consumer that REFUSES has to
    ask this first.* Picking a spelling is a degrade: the worst a guess buys is
    a command the device does not have, which is precisely the situation otto
    was in before this function existed. Refusing is not: an applet batch that
    could not be ASKED must never become a verdict that the device has neither
    spelling, or an sshd at its ``MaxSessions`` ceiling turns a healthy host
    into an un-shutdownable one.

    That gate is belt-and-braces TODAY and is written anyway, because what
    makes it redundant is a value that can change. ``_UNASKABLE_DEFAULTS`` maps
    every applet to :data:`~otto.host.userland.APPLET_PRESENT`, so an unasked
    batch currently reads as "``shutdown`` is there", takes the first arm, and
    emits what otto always emitted. Flip that default to ``absent`` and the
    unsettled host would fall through to the refusal with nothing measured --
    which is what the ``is_settled`` calls stop, and what
    ``test_an_unsettled_absence_degrades_rather_than_refusing`` holds by
    flipping exactly that default.

    **COSTS NOTHING EXTRA ON THIS PATH.** Reading an applet needs a resolved
    userland, and ``UnixHost.shutdown`` issues its command as root work, under
    ``sudo`` unless the session is root, and an elevated ``Host.run`` awaits
    ``PosixPrivilege._prepare_elevation`` --
    i.e. the same :meth:`~otto.host.userland.Userland.resolve` -- before it
    sends anything. Resolving up front only moves that round earlier in the
    same call; ``resolve()`` is idempotent on what is settled, so the second
    one costs a lock acquisition and nothing on the wire.

    Args:
        userland: the host's RESOLVED capabilities.
            :meth:`~otto.host.userland.Userland.resolve` must have been awaited
            -- :meth:`~otto.host.userland.Userland.has_applet` raises otherwise,
            deliberately, rather than answering from an empty table.
        host: the host's name, for the refusal message only. Never changes the
            verdict.

    Returns:
        The command to emit.

    Raises:
        ~otto.host.errors.UnsupportedOnUserlandError: the device was measured to
            have neither spelling and the ``shutdown-command`` record is
            ``measured-broken``. Nothing was attempted.
    """
    if userland.has_applet(applet="shutdown") == APPLET_PRESENT:
        return GNU_SHUTDOWN
    if userland.has_applet(applet="poweroff") == APPLET_PRESENT:
        return BUSYBOX_POWEROFF
    if _measured_absent(userland, "shutdown") and _measured_absent(userland, "poweroff"):
        refuse_if_gapped("shutdown-command", host=host, attempted=GNU_SHUTDOWN)
    return GNU_SHUTDOWN


def _measured_absent(userland: "Userland", applet: str) -> bool:
    """Whether *applet* is absent AND that absence was declared or measured.

    The ``is_settled``-first shape :meth:`~otto.host.userland.Userland.has_applet`
    documents for a consumer that refuses. *applet* is validated twice against
    the same closed list -- once by ``has_applet`` and once by
    :func:`~otto.host.userland.applet_capability` on the way into
    :meth:`~otto.host.userland.Userland.is_settled` -- so a typo raises here
    rather than becoming a condition that quietly never fires.
    """
    return (
        userland.is_settled(name=applet_capability(applet))
        and userland.has_applet(applet=applet) == APPLET_ABSENT
    )


async def _run_root_work(host: "UnixHost", command: str, *, timeout: float | None = None) -> Result:
    """Run one root-only *command* the way root work runs on *host*.

    ``otto.host.product.run_root_work``, the host's one path for
    root-only work (staging, the move into ``install_dir``, cleanup, and
    here ``insmod``, ``rmmod``, ``reboot`` and the power-off), imported here
    so the product graph stays off the host import path. Elevated only when
    the session is not already root.
    """
    from .product import run_root_work

    return await run_root_work(host, command, timeout=timeout)


def _module_step(result: Result, what: str) -> Result:
    """Map an ``insmod`` or ``rmmod`` *result*: the decline, success, or *what* failed."""
    if result.status is Status.NotRun:
        return Result(status=Status.NotRun)
    if result.status.is_ok:
        return Result(status=Status.Success)
    return Result(status=Status.Error, msg=f"{what} failed: {result.msg}")


@dataclass(slots=True, kw_only=True, eq=False)
class _MeasuringScope:
    """What one :meth:`UnixHost.measuring` block reads in place of the host's own.

    Held in :data:`_MEASURING`, so it is the measuring task's alone (and its
    children's): an ordinary command on the same host from another task never
    sees it, and nothing on the host is replaced to make it visible.
    ``connections`` is the manager the scope's transfers were built over; when
    the host rebuilds its connections inside the block, what was built over
    the old manager is dropped (:meth:`UnixHost._measuring_scope`).
    """

    host: object
    userland: Userland
    connections: object
    transfers: "dict[str | None, UnixFileTransfer]" = field(default_factory=dict)
    elevated_via: "dict[str, str]" = field(default_factory=dict)
    root_login_works: "bool | None" = None


_MEASURING: "ContextVar[tuple[_MeasuringScope, ...]]" = ContextVar("otto_measuring", default=())
"""The open :meth:`UnixHost.measuring` blocks of the current task, one per host.

The host object is compared by identity, as ``privilege._FORCED_ELEVATION``
does, so another host (or one reusing a collected host's ``id``) never reads
a scope that is not its own."""


@dataclass(slots=True, kw_only=True)
class UnixHost(PosixPrivilege, PosixFileOps, RemoteHost):
    """Unix host accessed via SSH or Telnet, with bash as the remote shell.

    Every field this class shares with the other network family lives on
    :class:`~otto.host.remote_host.RemoteHost`; what follows is the unix
    family's own, plus the two value-policy overrides below.
    """

    capabilities = HostCapabilities(
        sudo=OptionSupport.honoured(),
        expects=OptionSupport.honoured(),
        user_refusal=None,
        run_user=UserSupport.switch,
        exec_user=UserSupport.switch,
        put_user=UserSupport.chown,
        get_user=UserSupport.chown,
        show_progress=True,
        session_identity=SessionIdentity.as_user_scoped,
        transfer_family="unix",
        note=(
            "`exec --user` reaches any login — direct creds authenticate on "
            "their own SSH connection; otherwise, and on a proxied or hooked "
            "host, it runs in a pooled shell opened as that user. "
            "`put`/`get --user` act with that user's permissions: a user with "
            "no direct cred, and root when root's own login is refused, are "
            "reached by moving the files as the login and elevating (sudo when "
            "the login can use it, else su with root's password); any other "
            "user with a direct cred, root included, is authenticated on their "
            "own SSH connection. Never "
            "over the `ftp` backend, which authenticates separately with "
            "its own credentials. `scp`, `sftp` and `nc` fan a batch out under "
            "`max_concurrent_transfers`; `shell` and `ftp` move one file at a "
            "time."
        ),
    )
    """What this family promises. See :class:`~otto.host.capability_grid.HostCapabilities`."""

    creds: list[Cred] = field(default_factory=list)

    os_name: str | None = "Linux"

    docker_capable: bool = False
    """Whether this host can run Docker containers (i.e., has a docker daemon
    and the configured user can talk to it). Containers declared by projects
    are scheduled onto docker-capable hosts; non-capable hosts are skipped."""

    docker_priority: int = 0
    """Rank of this host as a default docker parent; highest wins."""

    impairer: str = menu_capability(family="unix", name="impairer").default_pin
    """Active impairer used for link-impairment placements on this host."""

    cached_login_home: Path | None = field(default=None, init=False, repr=False)
    """The login user's home, once :meth:`login_home` has asked for it.

    Discovered lazily and kept for the host's lifetime: the login does not
    change under a host object (a different ``--user`` opens its own session
    and never reaches staging), and the probe costs a command. ``None`` means
    "not asked yet", never "no home" — a probe that cannot answer raises."""

    valid_impairers: list[str] = field(
        default_factory=menu_capability(family="unix", name="impairer").fresh_menu
    )
    """Closed menu of impairers this host supports (active is ``impairer``)."""

    ssh_options: SshOptions = field(default_factory=SshOptions, repr=False)
    """Connection options for SSH sessions (port, timeout, known_hosts,
    port-forwarding rules, etc.)."""

    sftp_options: SftpOptions = field(default_factory=SftpOptions, repr=False)
    """Connection options for SFTP file transfers."""

    scp_options: ScpOptions = field(default_factory=ScpOptions, repr=False)
    """Connection options for SCP file transfers."""

    ftp_options: FtpOptions = field(default_factory=FtpOptions, repr=False)
    """Connection options for FTP file transfers (port, encoding, FTPS, etc.)."""

    nc_options: NcOptions = field(default_factory=NcOptions, repr=False)
    """Connection options for netcat file transfers (nc executable, port
    strategy, listener check, etc.)."""

    # Spec: docs/superpowers/specs/2026-08-11-busybox-host-support-design.md
    userland_options: UserlandOptions = field(default_factory=UserlandOptions, repr=False)
    """Declared answers about this host's userland — which elevation mechanism
    it has, which ``timeout`` convention its applet speaks, and so on. Every
    field defaults to ``None``, meaning "ask the device"; a declared value wins
    outright and skips the probe.

    Not a per-protocol table like its neighbours. These are facts about the
    DEVICE, so one table answers for every backend, and ``_userland()`` turns
    it into the single :class:`~otto.host.userland.Userland` this host's
    consumers share. See the BusyBox host-support spec."""

    shell_history: bool = False
    """Whether otto's commands are recorded in this host's shell history.

    Defaults False: otto neutralizes ``HISTFILE`` on every interactive shell
    it opens, so automation traffic doesn't bury a human's own history on a
    shared lab box. Set True where otto's commands should stay auditable from
    the shell's own history file.

    Suppression is best-effort and silent — see
    :meth:`~otto.host.command_frame.BashFrame.quiet_history` for the payload
    and why it neutralizes ``HISTFILE`` rather than clearing ``HISTSIZE``. It
    covers the persistent interactive sessions otto opens (SSH, telnet,
    including shells reached through a login proxy); ``exec``-channel commands
    were never recorded in the first place, and ``otto login`` deliberately
    leaves a human's shell alone."""

    init_timeout: float | None = None
    """Seconds a newly opened shell has to answer otto's readiness probe.

    ``None`` (the default) keeps the session's own ceiling: ``OTTO_INIT_TIMEOUT``
    when that is set, else 10 s. Over telnet
    the window opens once the password is written, so it covers the login
    itself, the MOTD and the shell's startup files; raise it for a host whose
    login is slow, or a lab where the machine running otto is heavily loaded.
    A login that never yields a shell fails after this long, and the default
    session retries once, so a lower value surfaces bad credentials sooner."""

    _file_transfer: UnixFileTransfer = field(init=False, repr=False)
    """Handles all file transfer protocols for this host."""

    _user_transfers: "dict[str, UnixFileTransfer]" = field(
        default_factory=dict, init=False, repr=False
    )
    """Per-user transfer backends (spec 2026-09-01 §4), built lazily by
    :meth:`_transfer_for` and dropped by ``rebuild_connections`` (their
    connections die with the manager's per-user cache in ``close``)."""

    _own_elevated_via: "dict[str, str]" = field(default_factory=dict, init=False, repr=False)
    """The host's own answers behind :attr:`_elevated_via`, outside any measuring block."""

    _own_root_login_works: bool | None = field(default=None, init=False, repr=False)
    """The host's own answer behind :attr:`_root_login_works`, outside any measuring block."""

    _userland_cache: Userland | None = field(default=None, init=False, repr=False, compare=False)
    """Backing store for :meth:`_userland` — see there for why it is built on
    demand rather than by a ``default_factory``."""

    _profile_fields: ProfileFields | None = field(
        default=None, init=False, repr=False, compare=False
    )
    """The fields of the profile this host was built from, filled once by
    :meth:`_build_connections`: what the factory resolved
    (:func:`~otto.host.os_profile.constructing_with`), else the code, class or
    built-in profile ``os_type`` names. Kept across a rebuild, and carried into
    a copy by :func:`~otto.host.os_profile.copy_host`, so the console prompts
    stay those of the profile the host was built from."""

    ####################
    #  Privilege
    ####################

    @override
    def _userland(self) -> Userland:
        """Return this host's one :class:`~otto.host.userland.Userland`, building it on first ask.

        Inside an open :meth:`measuring` block of the calling task it is that
        block's measuring resolver instead; every other caller gets the host's own.

        **One per host instance, never rebuilt.** Every consumer — the
        elevation path in :class:`~otto.host.privilege.PosixPrivilege`, the
        netcat backend's listener cap — reads through this, so the probe round
        is paid once for the host rather than once per reader. That matters
        more than it sounds: ``resolve()`` serializes its callers, and the
        heaviest consumer fans out over files against a server that REFUSES
        excess channels rather than queueing them.

        **Built here rather than by a ``default_factory``,** which is what the
        sibling ``*_options`` fields use. A ``Userland`` is not inert data: it
        needs a ``run`` callable bound to this host, and a field default has no
        access to ``self``. Building it on demand also means a subclass that
        replaces ``__post_init__`` cannot leave the seam uninitialized, and a
        ``dataclasses.replace`` copy — which skips ``init=False`` fields — gets
        its own rather than inheriting one whose ``run`` still points at the
        original instance.

        The lambda is deliberate, and matches :meth:`_build_file_transfer`'s:
        binding the runner eagerly would freeze out a test (or a subclass)
        that swaps the method afterwards. The runner is :func:`exec_own`, the
        entry for a command otto wrote, which picks its primitive per call (on
        a ``console`` term, the default session), so this cached instance
        stays right across a ``term`` change.
        """
        scope = self._measuring_scope()
        if scope is not None:
            return scope.userland
        if self._userland_cache is None:
            self._userland_cache = self._build_userland(declared=True)
        return self._userland_cache

    def _own_userland(self) -> Userland:
        """Return what :meth:`_userland` answers outside any :meth:`measuring` block of this host.

        The hook itself is asked (so a subclass's override still decides),
        with this host's measuring scope hidden for the one call. It is what
        a backend the host keeps is built over (:meth:`_build_file_transfer`),
        so one built inside a block (a connection rebuild there) never keeps
        the measuring resolver after it.
        """
        token = _MEASURING.set(tuple(sc for sc in _MEASURING.get() if sc.host is not self))
        try:
            return self._userland()
        finally:
            _MEASURING.reset(token)

    def _build_userland(self, *, declared: bool) -> Userland:
        """Build a :class:`Userland` over this host: its declared values, or none at all.

        The one place a host's resolver is constructed. ``declared=True`` is
        :meth:`_userland`'s: ``userland_options`` and the host's
        ``command_frame``. ``declared=False`` passes ``UserlandOptions()`` and
        no frame, so every capability is asked of the device
        (:meth:`measuring`), in one round that is never retried. The run
        callable and ``line_turn`` are the same either way.
        """
        return Userland(
            self.userland_options if declared else UserlandOptions(),
            lambda *a, **kw: exec_own(self, *a, **kw),
            line_turn=lambda: self._host_entry("exec"),
            command_frame=(
                self.command_frame.type_name if declared and self.command_frame else None
            ),
            one_round=not declared,
        )

    @override
    @contextlib.asynccontextmanager
    async def measuring(self) -> "AsyncGenerator[Userland | None, None]":
        """Measure with a resolver that trusts none of this host's pins, in this task only.

        Yields a ``_build_userland(declared=False)`` resolver. Until the block
        exits, every reader in the CALLING TASK (and the tasks it starts)
        sees that one: ``_userland()``, the elevation mechanism, the
        transfer backends (built fresh over it, never the host's cached
        ones) and the per-login answers about reaching root, which start
        empty. The scope lives in a ``ContextVar`` (``_MEASURING``), so
        no host field is replaced: an ordinary command on the same host from
        another task keeps the pins, and nothing has to be restored when the
        block exits, raises or is cancelled.

        Raises:
            RuntimeError: the block is entered again in the same task while it is open.
        """
        scope = self._open_measuring_scope()
        token = _MEASURING.set((*_MEASURING.get(), scope))
        try:
            yield scope.userland
        finally:
            _MEASURING.reset(token)

    def _open_measuring_scope(self) -> _MeasuringScope:
        """Build the scope :meth:`measuring` sets; refuse a second one in this task.

        Synchronous because it reads the raw connection manager, as the
        loop-claim guard (``test_host_access_guard``) requires.
        """
        if self._measuring_scope() is not None:
            raise RuntimeError(f"{self.name}: measuring() is already open on this host")
        return _MeasuringScope(
            host=self,
            userland=self._build_userland(declared=False),
            connections=self._connections,
        )

    def _measuring_scope(self) -> "_MeasuringScope | None":
        """Return this task's open measuring scope on this host, or ``None``.

        When the host rebuilt its connections since the scope last looked,
        the transfers and per-login answers built over the old manager are
        dropped here, so the block never uses an abandoned connection.
        """
        for scope in _MEASURING.get():
            if scope.host is self:
                if scope.connections is not self._connections:
                    scope.connections = self._connections
                    scope.transfers.clear()
                    scope.elevated_via.clear()
                    scope.root_login_works = None
                return scope
        return None

    @property
    def _elevated_via(self) -> "dict[str, str]":
        """How each login reaches root for an elevated ``put``/``get --user``.

        (:func:`~otto.host.elevated_transfer.transfer_elevation`), measured
        once per login and dropped by ``rebuild_connections``. Inside
        :meth:`measuring` it is the block's own, so what the block learns does
        not outlive it.
        """
        scope = self._measuring_scope()
        return self._own_elevated_via if scope is None else scope.elevated_via

    @_elevated_via.setter
    def _elevated_via(self, value: "dict[str, str]") -> None:
        scope = self._measuring_scope()
        if scope is None:
            self._own_elevated_via = value
        else:
            scope.elevated_via = value

    @property
    def _root_login_works(self) -> "bool | None":
        """Whether root's own direct cred logs in, for ``put``/``get --user root``.

        (:func:`~otto.host.elevated_transfer.elevates_now`): ``None`` until
        asked, dropped by ``rebuild_connections``, and the block's own inside
        :meth:`measuring`.
        """
        scope = self._measuring_scope()
        return self._own_root_login_works if scope is None else scope.root_login_works

    @_root_login_works.setter
    def _root_login_works(self, value: "bool | None") -> None:
        scope = self._measuring_scope()
        if scope is None:
            self._own_root_login_works = value
        else:
            scope.root_login_works = value

    def cred(self, *, login: str) -> Cred:
        """Return *login*'s cred as the active term sees it; loud lookup listing known logins."""
        found = cred_for(self.creds, login, self.term)
        if found is None:
            known = ", ".join(cred_identity(c.login, c.protocols) for c in self.creds) or "<none>"
            raise LoginProxyError(f"{self.name}: no cred for login {login!r}. Known: {known}")
        return found

    @property
    def default_cred(self) -> Cred | None:
        """Return the cred the active term logs in as (spec 2026-09-13 cred-scope §3.2).

        ``None`` with no creds at all, and also when the non-empty list has
        nothing that applies to the active term.
        """
        if not self.creds:
            return None
        return cred_for(self.creds, self._connections.login_target, self.term)

    def __post_init__(self) -> None:
        RemoteHost.__post_init__(self)

        self.id = self._generate_id()
        if not self.name:
            self.name = self._generate_name()

        # Lab JSON serializes ``default_dest_dir`` as a string; coerce so
        # ``_resolve_dest`` can use Path arithmetic uniformly.
        if not isinstance(self.default_dest_dir, Path):
            self.default_dest_dir = Path(self.default_dest_dir)

        # Lab JSON declares the frame dialect by name; coerce a string to the
        # registered instance. None is left as-is (SessionManager applies bash).
        if isinstance(self.command_frame, str):
            self.command_frame = build_command_frame(type_name=self.command_frame)

        if isinstance(self.landing_frame, str):
            self.landing_frame = build_command_frame(type_name=self.landing_frame)
        if self.session_setup is not None:
            from .session_setup import session_setup_from_spec  # off the startup graph on purpose

            self.session_setup = session_setup_from_spec(self.session_setup)

        self.power_control = power_control_from_spec(value=self.power_control, host_id=self.id)

        settle_selections(self, family="unix")

        self._connections = self._build_connections()
        self._session_mgr = self._build_session_mgr()
        self._file_transfer = self._build_file_transfer()

    @property
    def _creds(self) -> tuple[str, SecretStr | None]:
        """Provide the (username, password) pair from creds. Delegates to ConnectionManager."""
        return self._connections.credentials

    ####################
    #  Connection
    ####################

    @override
    def _rebuild_connections(self) -> None:
        """Recreate the ConnectionManager and dependents.

        This family's hook for :meth:`~otto.host.host.BaseHost.rebuild_connections`,
        which ``_claim_loop`` reaches when a loop other than the one the
        connection last served claims the host, so the next use dials fresh
        on the loop it runs on.

        The old manager is dropped, not closed (its transports may belong to
        a dead loop or a rebooted device), and everything it holds is
        released at once, with no I/O (``ConnectionManager.abandon``): the
        device's own transports are aborted, a cached console client gives
        its line back, since the console server serves one client and a
        client left holding it would refuse every dial the new manager makes,
        and its hop transports, which nothing else would close, are aborted.
        """
        abandon = getattr(self._connections, "abandon", None)
        if abandon is not None:
            abandon()
        self._connections = self._build_connections()
        self._session_mgr = self._build_session_mgr()
        self._file_transfer = self._build_file_transfer()
        self._user_transfers = {}
        self._own_elevated_via = {}
        self._own_root_login_works = None

    def _build_session_mgr(self) -> SessionManager:
        """Build the session manager over the current connections from this host's session fields.

        The one place a UnixHost's fields become session behavior: both
        ``__post_init__`` and ``_rebuild_connections`` build through it, so a
        session field added here reaches the sessions either way.
        """
        return SessionManager(
            connections=self._connections,
            name=self.name,
            log_command=self._log_command,
            log_output=self._log_output,
            fold_log=self._session_fold(),
            command_frame=self.command_frame,
            creds=self.creds,
            host_id=self.id,
            init_timeout=self.init_timeout,
            shell_history=self.shell_history,
            landing_frame=self.landing_frame,
            session_setup=self.session_setup,
        )

    @override
    def _build_connections(self) -> ConnectionManager:
        """Construct the connection backend for the current ``term`` via the registry seam.

        Shared by ``__post_init__`` / ``rebuild_connections`` (and the override-copy seam, via
        :func:`~otto.host.os_profile.copy_host`) so a custom term backend builds the right
        class. The first call fills :attr:`_profile_fields`; the console prompts come from it.
        """
        if self._profile_fields is None:
            self._profile_fields = construction_fields(self.os_type)
        hop_transport = self._build_hop_transport() if self.hop else None
        term_ctx = TermContext(
            ip=self.ip,
            creds=self.creds,
            term=self.term,
            name=self.name,
            hop=hop_transport,
            ssh_options=self.ssh_options,
            telnet_options=self.telnet_options,
            sftp_options=self.sftp_options,
            ftp_options=self.ftp_options,
            console_options=resolve_console_prompts(self.console_options, self._profile_fields),
            # The bound method, not its result: the server is looked up in
            # the lab on the first console dial, never at construction.
            console_endpoint=self.console_endpoint if self.term == "console" else None,
            host_id=self.id,
            release_quiet=self.release_quiet,
        )
        return build_term_backend(name=self.term, ctx=term_ctx)

    def _build_file_transfer(
        self,
        user: "str | None" = None,
        *,
        name: "str | None" = None,
        scope: "_MeasuringScope | None" = None,
    ) -> UnixFileTransfer:
        """Construct the transfer backend for *name* (default ``transfer``) via the registry seam.

        Uses ``self._connections``. Shared by ``__post_init__`` / ``rebuild_connections``
        (and the override-copy seam, via ``dataclasses.replace``) so a custom
        transfer backend builds the right class.

        When *user* is given the backend is built over a
        :class:`~otto.host.connections._UserConnections` view instead, and its
        ``exec_cmd`` binds ``user=`` — so nc's remote listener/stat commands
        run as *user* too. The backend class itself is unchanged; only the
        identity underneath it is (spec 2026-09-01 §4).

        ``exec_cmd`` is :func:`exec_own` on this host, which on a ``console`` term runs each
        command on the default session (the line serves one client). That
        one session is logged in as one user, so a console transfer for
        anyone else is refused by name (:meth:`_refuse_console_transfer`),
        and one for that user needs no switch at all. So is
        ``transfer="nc"`` on a console.

        The backend reads the host's own resolver (:meth:`_own_userland`),
        unless it is built for a measuring *scope*, whose resolver it reads
        instead. The one place that choice is made: a backend the host caches
        is built with no scope, so it never keeps a measuring resolver.
        """
        name = self.transfer if name is None else name
        if self.term == "console":
            self._refuse_console_transfer(user, name)
            user = None
        connections = (
            self._connections
            if user is None
            else cast("ConnectionManager", _UserConnections(self._connections, user))
        )
        exec_cmd = (
            (lambda *a, **kw: exec_own(self, *a, **kw))
            if user is None
            else (lambda *a, **kw: exec_own(self, *a, user=user, **kw))
        )
        return cast(
            "UnixFileTransfer",
            build_transfer_backend(
                name=name,
                ctx=TransferContext(
                    transfer=name,
                    host_name=self.name,
                    connections=connections,
                    nc_options=self.nc_options,
                    scp_options=self.scp_options,
                    sftp_options=self.sftp_options,
                    userland=self._own_userland() if scope is None else scope.userland,
                    get_local_ip=lambda: self._get_local_ip(),  # noqa: PLW0108 — late-bind self for monkeypatching
                    exec_cmd=exec_cmd,
                    # Only for otto's own `exec`: a project override sees
                    # the listener through `exec_cmd` like every other command.
                    spawn_cmd=(
                        (lambda cmd, **kw: self._exec_spawned(cmd, user=user, **kw))
                        if runs_stock_exec(self)
                        else None
                    ),
                    # Asked of `_exec_plain`, the session mode `exec_cmd`
                    # runs by, with the same effective user: `user=None`
                    # is an enclosing `as_user()`'s identity on both, read
                    # when the budget is asked. Never predicted from
                    # `self.term` alone: whether `exec` types into a terminal
                    # depends on the call (a proxied login, or a user without
                    # a direct cred, takes a session with a terminal on ssh
                    # too), and the framing it subtracts is the session
                    # manager's frame's.
                    exec_line_room=lambda cmd: self._exec_line_room(user=user, cmd=cmd),
                    max_filename_len=self.max_filename_len,
                ),
            ),
        )

    def _exec_line_room(self, *, user: str | None, cmd: str) -> int | None:
        """Room a transfer's *cmd* line has on the session its ``exec`` as *user* would take.

        Which session the ``exec`` takes is the host's (:meth:`_shares_one_line`);
        whether it has a terminal is :meth:`_exec_plain`'s. The line is otto's
        own, so it is sized as the owned line it is sent as.
        """
        return self._session_mgr.line_room(
            cmd=cmd,
            shared=self._shares_one_line(),
            plain=self._exec_plain(user=user, needs_shell=own_exec_needs_shell(self)),
            owned=True,
        )

    def _refuse_console_transfer(self, user: "str | None", name: str) -> None:
        """Refuse a console-term transfer that would need a second session.

        A console serves ONE client, so ``exec`` — and with it a transfer's
        commands — runs on the host's one session (see :meth:`_run_exec`),
        one at a time, as whoever that session is logged in as. Two things need more than that:

        - ``transfer="nc"``: its remote ``nc -l`` listener holds the shell's
          foreground for the whole transfer while nc's control commands
          (the listener-ready probe, the reap) must run BESIDE it. On one
          session they would be typed into the listener's terminal.
        - a *user* other than the session's login: running as them would
          need a second session, or a silent switch of the caller's.

        scp, sftp, ftp and shell move their bytes without a listener in the
        shell and only type single commands, so they are allowed.
        """
        if name == "nc":
            raise ConsoleError(
                f"{self.name}: console is single-client; transfer='nc' runs a remote "
                f"listener alongside its control commands, which needs a second "
                f"session — use transfer='shell' (or scp/sftp/ftp)"
            )
        if user is None:
            return
        login = self._connections.login_target
        if user != login:
            raise ConsoleError(
                f"{self.name}: console is single-client; a transfer runs on its one "
                f"session as {login!r}, so it cannot run as {user!r}"
            )

    def _live_file_transfer(self) -> UnixFileTransfer:
        """Return the shared transfer backend, after claiming the running loop (``_claim_loop``)."""
        return self._transfer_for(None)

    def _transfer_for(self, user: "str | None") -> UnixFileTransfer:
        """Return the transfer backend for *user* — the shared one for ``None``.

        Cached per user: the backend holds a live connection view and, for nc,
        a warmed-up control plane, so rebuilding it per call would re-probe
        the remote on every transfer. Claims the running loop first, so a
        backend bound to a closed loop is rebuilt before it is handed out.
        """
        self._claim_loop()
        scope = self._measuring_scope()
        if scope is not None:
            built = scope.transfers.get(user)
            if built is None:
                built = scope.transfers[user] = self._build_file_transfer(user, scope=scope)
            return built
        if user is None:
            return self._file_transfer
        ft = self._user_transfers.get(user)
        if ft is None:
            ft = self._build_file_transfer(user=user)
            self._user_transfers[user] = ft
        return ft

    def _nc_backend_for(self, user: "str | None") -> UnixFileTransfer:
        """Return a netcat transfer backend for *user*, whatever ``transfer`` is.

        A host whose transfer is ``nc`` hands out its cached backend
        (:meth:`_transfer_for`). Any other host builds one for this call over
        its own connections: not cached, and never warmed up, so the host's own
        transfer and its per-user cache are untouched. The backend is not
        isolated from the host otherwise: it shares the host's connections
        and its resolved userland. Inside :meth:`measuring` it is always
        built fresh, over the measuring resolver, and never cached, whatever
        ``transfer`` is. What the build raises
        (a console, invalid ``nc_options``) is raised.
        """
        self._claim_loop()
        scope = self._measuring_scope()
        if self.transfer == "nc" and scope is None:
            return self._transfer_for(user)
        return self._build_file_transfer(user, name="nc", scope=scope)

    def _get_local_ip(self) -> str:
        """Return the local IP address used to reach this host, via OS routing lookup.

        Opens an unconnected UDP socket and uses the OS routing table to determine
        which local interface would be used to reach ``self.ip``. No packets are sent.
        """
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((self.ip, 80))
            return s.getsockname()[0]

    @override
    async def _release_probe_line(self) -> None:
        """On a ``console`` term, close the cached client so a new dial can take the line.

        The TCP link to the console server outlives a device reboot, so a
        cached client being alive says nothing about the device; the device
        counts as up only when a new client logs in through its login prompt
        again. This is what lets ``reboot(wait=True)`` see a console host go
        down and come back. A line at a running shell is not up: shutdown and
        boot output look the same to a probe, so it reads as down; ``reboot``
        weighs every probe's answer to tell a reboot that did not take. On a
        ``login: false`` console there is no prompt to
        observe, so a fresh dial proves only that the server answers.
        """
        if self.term == "console":
            await self.close()

    @override
    async def _probe_with(self, conns: ConnectionManager) -> None:
        """Open the term channel (ssh, telnet or console) on *conns*; warm FTP when configured.

        On a ``console`` term the probe dials the console server, never the
        device's own address.
        """
        if self.term == "console":
            await conns.console()
        elif self.term == "ssh":
            await conns.ssh()
        else:
            await conns.telnet()

        if self.transfer == "ftp":
            await conns.ftp()

    ####################
    #  Command execution
    ####################

    # TODO: Make sync versions of cmd and file methods that just wraps the async def

    @override
    async def run_login(self, *, user: str | None = None, force: bool = False) -> None:
        """Open an interactive shell on this host, bridged to the local terminal.

        Dispatches on ``self.term``:

        - **ssh**: reuses the cached ``SSHClientConnection`` (asyncssh
          multiplexes channels, so opening a PTY-backed process on an
          existing connection is cheap). Works transparently through
          configured hops because the connection is already tunneled.
        - **telnet**: builds a *dedicated* :class:`~otto.host.telnet.TelnetClient` for
          this session with ``auto_window_resize=True`` and opens it in
          ``interactive=True`` mode so the remote shell echoes the
          user's keystrokes back (the normal connect path sends
          ``DONT ECHO`` to silence echoes for non-interactive capture).
          The cached telnet client, if any, is not reused — it may
          already be in non-echo mode. Hop tunnels are honored via the
          same port-forward helper the regular telnet path uses.
        - **console**: builds a dedicated :class:`~otto.host.console.ConsoleClient`
          on :meth:`ConnectionManager.console_target
          <otto.host.connections.ConnectionManager.console_target>` — after
          closing otto's own session on this host, which would hold the
          single-client line — opens it interactively, runs the bounded
          ``reset()`` first when *force* is set (its outcome is reported as
          an ``[otto]`` status line), then the scripted login (unless
          ``console_options.login`` is false), and bridges it with the
          ``console`` label. The client's
          ``close()`` — on every path out — runs the logout EOF per
          ``console_options.logout`` and frees the single-client line.

        ``force`` is refused with :exc:`ValueError` on any term but
        ``console``, before anything is dialled.

        ``user``: land the interactive session on this login
        instead of ``self._connections.login_target``, replaying any
        login-proxy hops (:func:`~otto.host.login_proxy.resolve_chain`)
        over the bridge after authentication but before the stdin/stdout
        pumps start (see :mod:`otto.host.interact`). Both transports
        authenticate as the resolved DIRECT cred, which must match the
        login the cached SSH connection (or the login_target-derived
        telnet client) already authenticates as — building a fresh
        connection under a different direct login is out of scope, so a
        mismatch raises :class:`~otto.host.login_proxy.LoginProxyError`
        rather than silently proxying from the wrong account.
        """
        if force:
            self._refuse_console_verb("--force")
        if self.term == "console":
            await self._console_login_bridge(user, force=force)
            return

        conns = self._live_connections()
        # Before anything dials: a bad OTTO_INIT_TIMEOUT is refused here, not
        # once a connection is open (see SessionManager._readiness_deadline).
        bridge = self._bridge_setup()
        target = user if user is not None else conns.login_target
        direct, hops = resolve_chain(self.creds, target_login=target, protocol=self.term)

        if self.term == "ssh":
            via_login, _ = conns.credentials
            if direct.login != via_login:
                raise LoginProxyError(
                    f"{self.name}: login is authenticated as {via_login!r}, "
                    f"but --user {target!r} resolves to a direct login of "
                    f"{direct.login!r}; starting a fresh connection as "
                    f"{direct.login!r} is not supported."
                )
            conn = await conns.ssh()
            await run_ssh_login(
                conn=conn,
                host_name=self.name,
                proxy_hops=hops,
                via_login=via_login,
                host_id=self.id,
                bridge_setup=bridge,
            )
            return

        credentials = conns.credentials
        login_user, _ = credentials
        if direct.login != login_user:
            raise LoginProxyError(
                f"{self.name}: login is authenticated as {login_user!r}, but "
                f"--user {target!r} resolves to a direct login of "
                f"{direct.login!r}; starting a fresh connection as "
                f"{direct.login!r} is not supported."
            )
        # otto's own session stays open beside it: closing it would end the
        # named sessions and an enclosing as_user().
        client = conns._new_telnet_client(  # noqa: SLF001 — intra-package: the manager builds its clients
            await conns.telnet_target(),
            credentials=credentials,
            options=replace(self.telnet_options, auto_window_resize=True),
        )
        async with self._opened(client, client.connect, interactive=True):
            await run_telnet_login(
                client=client,
                host_name=self.name,
                proxy_hops=hops,
                via_login=login_user,
                host_id=self.id,
                bridge_setup=bridge,
            )

    def _reset_outcome(self, found: "ConsoleState") -> _ConsoleReset:
        """Say what ``ConsoleClient.reset()`` found: already at the prompt, or restored.

        Its value is the outcome in words; ``already_at_login`` is the same
        answer for a caller that acts on it (``reboot``).
        """
        from .console import ConsoleState  # off the CLI startup import graph on purpose

        opts = self._connections.console_options
        at_login = found is ConsoleState.AT_LOGIN
        what = "already at login prompt" if at_login else "reset: login prompt restored"
        return _ConsoleReset(
            status=Status.Success,
            value=f"{self.name}: console {opts.server}:{opts.port} {what}",
            already_at_login=at_login,
        )

    async def _console_login_bridge(self, user: str | None, *, force: bool) -> None:
        """Bridge an interactive console session: release otto's own, dial, reset, log in, bridge.

        otto's own session on this host is closed first (it would hold the
        single-client line, and a reset would end it anyway); the host
        reconnects lazily on its next command. The cred chain is resolved
        whenever a cred applies — ``login: false`` skips only the TYPED
        login, and a proxied login target's hops are still replayed, as the
        session manager replays them for ``run``. A console with no cred at
        all (and no ``--user``) resolves nothing and bridges as it is.
        """
        conns = self._live_connections()
        opts = conns.console_options
        credentials = conns.credentials
        login_user, _ = credentials
        bridge = self._bridge_setup()  # before the dial, as in run_login
        hops: list[Cred] = []
        target_login = user if user is not None else conns.login_target
        if target_login:
            direct, hops = resolve_chain(self.creds, target_login=target_login, protocol=self.term)
            if direct.login != login_user:
                raise LoginProxyError(
                    f"{self.name}: login is authenticated as {login_user!r}, but "
                    f"--user {target_login!r} resolves to a direct login of "
                    f"{direct.login!r}; starting a fresh connection as "
                    f"{direct.login!r} is not supported."
                )
        async with self._dedicated_line(credentials=credentials, interactive=True) as client:
            notice = None
            if force:
                notice = self._reset_outcome(await client.reset()).value
            if opts.login:
                await client.login_sequence()
            await run_telnet_login(
                client=client,
                host_name=self.name,
                proxy_hops=hops,
                via_login=login_user,
                host_id=self.id,
                bridge_setup=bridge,
                transport_label="console",
                notice=notice,
            )

    @override
    async def run_logout(self) -> Result:
        """Reset this host's serial console to its login prompt (see ``BaseHost.logout``).

        Closes otto's own session on this host first (it holds the
        single-client line, and the reset would end it anyway; the host
        reconnects lazily), then dials a dedicated client, runs the bounded
        ``reset()`` — which never types a credential — and closes it on
        every path. A ``console_options.login: false`` console has no login
        prompt to return to, so nothing is dialled.
        """
        self._refuse_console_verb("logout")
        conns = self._live_connections()
        if not conns.console_options.login:
            return Result(
                status=Status.Success,
                value=self._nothing_to_reset(),
            )
        async with self._dedicated_line(credentials=conns.credentials, interactive=False) as client:
            found = await client.reset()
        return self._reset_outcome(found)

    @override
    def _plans_plain_exec(self, *, user: str | None, needs_shell: bool) -> bool:
        """Whether a pooled ``exec`` as *user* opens its session without a terminal.

        Decided here and nowhere else (asked through ``BaseHost._exec_plain``,
        which resolves *user* first): no terminal when the host does not
        share one line between ``run`` and ``exec`` (:meth:`_shares_one_line`),
        the call needs no shell (``terminal=False`` or a command otto wrote,
        no prompt, no elevation), runs as the login or as a user with a direct credential
        (no switch), and the manager can open a session without a terminal
        at all (ssh, with no proxied login and no ``session_setup`` hook:
        :meth:`~otto.host.session.SessionManager.no_terminal_limitation`).
        Anything else takes the transport's own mode, a terminal. The pooled
        session is opened FOR *user* (over their own ssh login where they
        have a direct credential, else switched to them) and set up as them
        (:meth:`~otto.host.session.SessionManager.open_session`).

        Args:
            user: The effective user of the call, or ``None`` for the login
                target.
            needs_shell: The call needs a shell with a terminal (*expects*,
                *sudo*, ``terminal=True``, or a user's unset ``terminal``).
        """
        mgr = self._live_session_mgr()
        return (
            not self._shares_one_line()
            and not needs_shell
            and (user is None or mgr.can_ssh_as(user=user))
            and mgr._wants_plain(False)  # noqa: SLF001 — the manager's own answer: its sessions are terminals
            and mgr.no_terminal_limitation() is None
        )

    @override
    async def _run_exec(
        self,
        *,
        cmd: str,
        timeout: float,
        log: LogMode,
        user: str | None,
        expects: "list[Expect | CredentialExpect] | None",
        exec_input: "ExecInput | None",
        plain: bool,
        owned: bool = False,
    ) -> CommandResult:
        """Run *cmd* through the session manager; on a console, switch user first.

        A console serves ONE client, so the session ``run`` uses is the only
        one there is (the pool would be a second connection): ``exec`` is a
        special case of ``run`` there, with the same shell state and one
        :class:`~otto.result.CommandResult`. Concurrent calls take turns
        through the line turn ``exec`` already holds (``BaseHost._line_turn``).
        A *user* other than the session's current one switches the session
        for the call and back, as ``run(user=...)`` does, inside that turn, so
        no other call runs while the session is switched; the command then
        runs as the session's user. Either way it runs through
        ``BaseHost._exec_on_manager``, which *owned* (a command otto wrote)
        reaches only when set.
        """
        console = self._shares_one_line()
        switch = console and user is not None and user != self._live_session_mgr().current_user
        async with self.as_user(user=user) if switch else contextlib.nullcontext():
            return await self._exec_on_manager(
                cmd=cmd,
                timeout=timeout,
                log=log,
                user=None if console else user,
                expects=expects,
                exec_input=exec_input,
                plain=plain,
                **_owned_choice(owned),
            )

    @override
    def _shares_one_line(self) -> bool:
        """Answer whether the term is ``console``, where ``run`` and ``exec`` share one session."""
        return self.term == "console"

    ####################
    #  File transfer
    ####################

    @override
    @cli_exposed(success="Download complete.", dry_run_preview=True)
    async def get(
        self,
        src_files: Annotated[
            list[Path] | Path,
            Arg(
                elem_type=Path,
                help="Remote file(s) to download.",
                remote_path="any",
            ),
        ],
        dest_dir: Path,
        *,
        user: Annotated[
            str | None,
            Opt(
                host_user="any",
                help="Read as this user: root, or a user with no direct cred, is reached "
                "by elevating (sudo, else su); any other user is authenticated as them.",
            ),
        ] = None,
        show_progress: Annotated[bool, Exclude] = True,
        recursive: Annotated[bool, Opt(short="-r", help="Recurse into directory sources.")] = False,
        concurrent: Annotated[bool, Opt(help=CONCURRENT_HELP)] = True,
    ) -> Result:
        """Transfer files from remote host to the local machine.

        *user* reads as that user, with their permissions. A user with no
        direct cred, and ``root`` when root's own login is refused or it has
        no cred, are reached by elevating: the user copies each source into a
        private stage, root hands the copy to the login, and the login
        fetches it (:mod:`~otto.host.elevated_transfer`); a relative source
        is read from that user's home. Any other user, root with a working
        login included, is authenticated on a connection of their own (spec
        2026-09-01 §4).

        ``recursive`` transfers each directory among the sources as a tree;
        see :ref:`recursive-transfers`. ``concurrent`` bounds the files in
        flight; see :ref:`concurrent-transfers`.
        """
        self._refuse_establishing("get")
        if user is not None:
            _validate_user(user)
            if self.transfer == "ftp":
                raise NotImplementedError(
                    f"{self.name}: get(user=...) over ftp — the ftp backend "
                    f"authenticates separately with its own creds"
                ) from None
        src_files = self._as_sources(src_files)
        from . import elevated_transfer  # function-local: off the host import path

        if user is not None and await elevated_transfer.elevates_now(self, user):
            return await self._get_elevated(
                src_files,
                dest_dir,
                user=user,
                show_progress=show_progress,
                recursive=recursive,
                concurrent=concurrent,
            )
        if recursive:
            if user is not None:
                from .recursive_transfer import get_tree  # function-local: off the host import path

                # Listed on the user's own connection, as their reads are.
                with SuppressCommandOutput(host=cast("Host", self)):
                    return await get_tree(
                        self,
                        src_files,
                        dest_dir,
                        user=user,
                        show_progress=show_progress,
                        concurrent=concurrent,
                        walk=self._walker_as(user),
                    )
            with SuppressCommandOutput(host=cast("Host", self)):
                return await self._get_tree(
                    src_files,
                    dest_dir,
                    user=user,
                    show_progress=show_progress,
                    concurrent=concurrent,
                )
        if is_dry_run():
            return self._dry_run_transfer("GET", src_files, dest_dir)
        with SuppressCommandOutput(host=cast("Host", self)):
            return await self._transfer_for(user).get_files(
                src_files=src_files,
                dest_dir=dest_dir,
                show_progress=show_progress,
                concurrent=concurrent,
            )

    # TODO: Look into a way to batch a single list of files that goes to different hosts
    # The main use case is lists of products or tools. These are the same binaries, and
    # go to multiple hosts. It would be most efficient if they could all be done in a
    # single asyncio.gather() rather than multiple.
    @override
    @cli_exposed(success="Transfer complete.", dry_run_preview=True)
    async def put(
        self,
        src_files: Annotated[
            list[Path] | Path, Arg(elem_type=Path, help="Local file(s) to upload.")
        ],
        dest_dir: Annotated[Path, Arg(remote_path="dir")],
        *,
        mode: Annotated[
            int | str | None,
            Opt(help="Octal permission bits for the uploaded file(s), e.g. 755, 0644, 0o4755."),
        ] = None,
        user: Annotated[
            str | None,
            Opt(
                host_user="any",
                help="Land the files as this user, owned by them; a relative "
                "destination is in their home. root, or a user with no direct "
                "cred, is reached by elevating (sudo, else su); any other user "
                "is authenticated as them.",
            ),
        ] = None,
        show_progress: Annotated[bool, Exclude] = True,
        recursive: Annotated[bool, Opt(short="-r", help="Recurse into directory sources.")] = False,
        concurrent: Annotated[bool, Opt(help=CONCURRENT_HELP)] = True,
    ) -> Result:
        """Transfer files from local machine to remote host.

        *mode* sets the permission bits on the uploaded files — an ``int``
        (``0o755``) from Python, or a string always read as octal (``"755"``,
        ``"0755"``, ``"0o755"``). It is applied in one batched ``chmod`` after
        the bytes land, whichever unix backend (scp/sftp/ftp/nc) carried them.

        *user* lands the files as that user, with their permissions. A user
        with no direct cred, and ``root`` when root's own login is refused or
        it has no cred, are reached by elevating: the login uploads into a
        private stage, root hands each file to the user, and the user writes
        it into place and applies *mode*; for root, root moves it into place
        (:mod:`~otto.host.elevated_transfer`). A relative *dest_dir* is in
        that user's home, unless ``default_dest_dir`` is set. Any other user,
        root with a working login included, is authenticated on a connection
        of their own (spec 2026-09-01 §4), so the bytes land owned by them
        with no chown step.

        ``recursive`` transfers each directory among the sources as a tree;
        see :ref:`recursive-transfers`. ``concurrent`` bounds the files in
        flight; see :ref:`concurrent-transfers`.
        """
        self._refuse_establishing("put")
        if user is not None:
            _validate_user(user)
            if self.transfer == "ftp":
                raise NotImplementedError(
                    f"{self.name}: put(user=...) over ftp — the ftp backend "
                    f"authenticates separately with its own creds"
                ) from None
        src_files = self._as_sources(src_files)
        dest_dir = self._resolve_dest(dest_dir)
        from . import elevated_transfer  # function-local: off the host import path

        if user is not None and await elevated_transfer.elevates_now(self, user):
            return await self._put_elevated(
                src_files,
                dest_dir,
                mode=mode,
                user=user,
                show_progress=show_progress,
                recursive=recursive,
                concurrent=concurrent,
            )
        if recursive:
            with SuppressCommandOutput(host=cast("Host", self)):
                return await self._put_tree(
                    src_files,
                    dest_dir,
                    mode=mode,
                    user=user,
                    show_progress=show_progress,
                    concurrent=concurrent,
                )
        if is_dry_run():
            return self._dry_run_transfer("PUT", src_files, dest_dir, mode)
        with SuppressCommandOutput(host=cast("Host", self)):
            return await self._transfer_for(user).put_files(
                src_files=src_files,
                dest_dir=dest_dir,
                show_progress=show_progress,
                mode=mode,
                concurrent=concurrent,
            )

    def _walker_as(self, user: str) -> "Callable[[Path], Awaitable[RemoteListing]]":
        """Return a tree walk run as *user* on their own connection: a direct-cred recursive get.

        The login's own walk (:meth:`~otto.host.file_ops.PosixFileOps._walk_remote`)
        would list with the login's permissions, and a relative source from the
        login's home, not *user*'s.
        """
        from .recursive_transfer import (  # function-local: off the host import path
            ListingError,
            parse_listing,
            walk_script,
        )

        async def walk(path: Path) -> "RemoteListing":
            result = await exec_own(self, walk_script(self._q(path)), user=user)
            refuse_declined_fact(result, asked=f"walk({str(path)!r})")
            if not result.status.is_ok:
                raise ListingError(f"{path}: tree listing as {user!r} failed: {result.output}")
            return parse_listing(result.output, path)

        return walk

    async def _put_elevated(
        self,
        src_files: list[Path],
        dest_dir: Path,
        *,
        mode: int | str | None,
        user: str,
        show_progress: bool,
        recursive: bool,
        concurrent: bool,
    ) -> Result:
        """``put(user=...)`` for a user reached by elevating (:mod:`~otto.host.elevated_transfer`).

        A relative *dest_dir* is resolved against *user*'s home here, once,
        so a recursive put's skeleton and every level land under the same
        absolute path. A dry run asks the host nothing.
        """
        from . import elevated_transfer  # function-local: off the host import path

        elevated_transfer.require_login_name(self, user)
        if not is_dry_run() and not dest_dir.is_absolute():
            who = await elevated_transfer.account(self, user)
            dest_dir = elevated_transfer.against_home(dest_dir, who.home)
        if recursive:
            with SuppressCommandOutput(host=cast("Host", self)):
                return await self._put_tree(
                    src_files,
                    dest_dir,
                    mode=mode,
                    user=user,
                    show_progress=show_progress,
                    concurrent=concurrent,
                )
        if is_dry_run():
            return self._dry_run_transfer("PUT", src_files, dest_dir, mode)
        with SuppressCommandOutput(host=cast("Host", self)):
            return await elevated_transfer.put(
                self,
                src_files,
                dest_dir,
                user=user,
                mode=mode,
                show_progress=show_progress,
                concurrent=concurrent,
            )

    async def _get_elevated(
        self,
        src_files: list[Path],
        dest_dir: Path,
        *,
        user: str,
        show_progress: bool,
        recursive: bool,
        concurrent: bool,
    ) -> Result:
        """``get(user=...)`` for a user reached by elevating (:mod:`~otto.host.elevated_transfer`).

        The result is keyed by the sources as passed, a relative one included,
        though it is read from *user*'s home. A recursive get lists each tree as
        *user*, with their permissions.
        """
        from . import elevated_transfer  # function-local: off the host import path
        from .recursive_transfer import get_tree  # function-local: off the host import path

        elevated_transfer.require_login_name(self, user)
        if is_dry_run():
            if recursive:
                return await self._get_tree(
                    src_files,
                    dest_dir,
                    user=user,
                    show_progress=show_progress,
                    concurrent=concurrent,
                )
            return self._dry_run_transfer("GET", src_files, dest_dir)
        # Looked up even when every source is absolute: a --user naming no
        # account is refused, as it is for a put, and the copies are made as them.
        who = await elevated_transfer.account(self, user)
        absolute = [elevated_transfer.against_home(p, who.home) for p in src_files]
        with SuppressCommandOutput(host=cast("Host", self)):
            if recursive:
                result = await get_tree(
                    self,
                    absolute,
                    dest_dir,
                    user=user,
                    show_progress=show_progress,
                    concurrent=concurrent,
                    walk=elevated_transfer.walker(self, user),
                )
            else:
                result = await elevated_transfer.get(
                    self,
                    absolute,
                    dest_dir,
                    user=user,
                    who=who,
                    show_progress=show_progress,
                    concurrent=concurrent,
                )
        by_abs = result.value if isinstance(result.value, dict) else {}
        return aggregate_transfer(
            per_file={
                src: by_abs.get(a, Result(status=result.status, msg=result.msg))
                for src, a in zip(src_files, absolute, strict=True)
            }
        )

    @override
    async def _mkdir_all(self, paths: "list[Path]", *, user: str | None = None) -> Result:
        """Create *paths*; for a user reached by elevating, as that user (root's ``su`` to them).

        A recursive ``put(user=...)`` builds its skeleton here. A user who is
        authenticated as themselves runs ``mkdir -p`` as themselves
        (:meth:`~otto.host.file_ops.PosixFileOps._mkdir_all`).
        """
        from . import elevated_transfer  # function-local: off the host import path

        if user is not None and await elevated_transfer.elevates_now(self, user):
            return await elevated_transfer.mkdir_all(self, paths, user=user)
        # Named, not super(): a slots dataclass is rebuilt, and super()'s cell names the old class.
        return await PosixFileOps._mkdir_all(self, paths, user=user)  # noqa: SLF001 — the inherited hook, named

    ####################
    #  SSH host keys
    ####################

    @cli_exposed(
        output_dir=False,
        help_="Remove this host's SSH host-key entries; the next connection records its new key.",
    )
    async def forget_key(self) -> ForgetResult:
        """Remove this host's entries from its known-hosts file.

        The file is the one :attr:`ssh_options` names, resolved as the
        connection's own check resolves it. The entries removed are the ones
        keyed by this host's ID: the bare ID and ``[id]:<port>`` for any
        port, plus hashed entries for the configured SSH port and 22. Lines
        that also name another host, and ``@cert-authority`` / ``@revoked``
        lines, are left in place and listed. Nothing on the host is
        contacted, and a missing entry is not an error: ``str()`` of the
        result says what was removed, or that there was no entry, and from
        which file.

        Raises:
            ~otto.host.errors.KnownHostsUnwritableError: there is an entry
                to remove and the file cannot be rewritten.
        """
        # Through the module, not a bound name: the resolver is the one place
        # the file is decided, and a test redirects it there.
        from . import known_hosts

        store = known_hosts.KnownHosts(known_hosts.known_hosts_path(self.ssh_options))
        return store.forget(self.id, [self.ssh_options.port])

    ####################
    #  Impairments
    ####################

    @cli_exposed(
        output_dir=False,
        dry_run_preview=True,
        help_="List otto's impairments on this host's interfaces, whoever placed them.",
    )
    async def impairments(self, *, interface: Interface = None) -> HostImpairments:
        """List everything of otto's on this host's interfaces, whoever placed it.

        That is each impairment on what an interface sends or receives, with
        its parameters, and what an interrupted change left. otto knows its own
        by the marks it puts on them, so no lab and no link is needed. It is a
        read: nothing changes on the host, and no command needs sudo. A dry run
        reads nothing.

        A read that fails does not hide the others: the report's ``unread`` says
        what is missing. Only a host that can say nothing at all is an error.

        Args:
            interface: Report only this interface, or this device of otto's.
                Whether the host has it is not checked.

        Raises:
            ~otto.link.ImpairmentRefusedError: this host is not marked
                ``netem_capable``, or its impairer cannot find what it placed.
            ~otto.link.LinkHostUnreachableError: the host could neither list
                what its interfaces send nor otto's own devices, and gave no
                answer to the first of the two.
            ~otto.link.LinkCommandFailedError: the same, but the first of the two
                failed with an answer.
        """
        return await host_form().impairments(self, interface=interface)

    @_prints_errors_unfolded
    @cli_exposed(
        output_dir=False,
        dry_run_preview=True,
        help_="Impair what one interface of this host sends, receives, or both.",
    )
    async def impair(  # noqa: PLR0913 — one parameter per option
        self,
        *,
        delay: Delay = None,
        jitter: Jitter = None,
        loss: Loss = None,
        rate: Rate = None,
        corrupt: Corrupt = None,
        duplicate: Duplicate = None,
        reorder: Reorder = None,
        expire: Expire = None,
        port: ImpairPort = None,
        proto: Proto = None,
        side: Side = None,
        interface: ImpairInterface = None,
        direction: Direction = None,
    ) -> HostImpairReport:
        """Impair one interface of this host: what it sends, what it receives, or both.

        The impairments given are laid over what otto has there already, and a
        zero clears that one. Traffic otto needs to reach this host, and the hosts
        behind it, is kept unimpaired. Every way is changed and read back, or
        the interface is put back as it was, and a warning names what could not
        be. A dry run sends no command and reports what it would do.

        Without *interface* it is the one this host declares. When it declares
        none, it is the one otto logs in through. Only one otto may change an
        interface at a time. Tasks of one program wait for each other.

        Args:
            delay: Delay in milliseconds, or text with a ``us``/``ms``/``s`` suffix.
            jitter: Jitter, spelled as *delay*. It needs a delay.
            loss: Packet loss in percent.
            rate: Rate limit with a tc unit, such as ``"10mbit"``.
            corrupt: Corruption in percent.
            duplicate: Duplication in percent.
            reorder: Reordering in percent. It needs a delay.
            expire: Seconds after which the impairment clears itself.
            port: One port or a ``START:END`` range to scope the impairment to.
            proto: With *port*, ``"tcp"`` or ``"udp"``.
            side: With *port*, ``"dst"`` or ``"src"``.
            interface: The interface to impair.
            direction: ``"out"`` for only what it sends, ``"in"`` for only what
                it receives; both by default. It can be a
                :class:`~otto.link.Way` too: it is the ``way`` of the report's
                entries.

        Raises:
            ~otto.errors.InvalidOptionError: an option cannot be read, or no
                impairment was given.
            ~otto.link.ImpairmentRefusedError: otto declines, for instance
                because this host is not marked ``netem_capable``, because
                somebody else shapes the interface, or because its own session
                could not be kept.
            ~otto.link.LinkCommandFailedError: a command failed, or the
                interface did not take the impairment. Or the message says that
                the interface was impaired and only the clean-up of an older
                timer failed. Then the impairment stands, and :meth:`repair`
                removes it.
            ~otto.link.LinkHostUnreachableError: this host did not answer.
            ~otto.host.errors.UnsupportedOnUserlandError: *expire* was given,
                and this host has no ``bash`` to run the timer.
        """
        request = impair_request(
            delay=delay,
            jitter=jitter,
            loss=loss,
            rate=rate,
            corrupt=corrupt,
            duplicate=duplicate,
            reorder=reorder,
            expire=expire,
            port=port,
            proto=proto,
            side=side,
        )
        return await host_form().impair(
            self, request=request, interface=interface, direction=direction
        )

    @contextlib.asynccontextmanager
    async def impaired(  # noqa: PLR0913 — one parameter per option
        self,
        *,
        delay: Delay = None,
        jitter: Jitter = None,
        loss: Loss = None,
        rate: Rate = None,
        corrupt: Corrupt = None,
        duplicate: Duplicate = None,
        reorder: Reorder = None,
        expire: Expire = None,
        port: ImpairPort = None,
        proto: Proto = None,
        side: Side = None,
        interface: ImpairInterface = None,
        direction: Direction = None,
    ) -> "AsyncGenerator[HostImpairReport, None]":
        """Impair one interface while the body of an ``async with`` runs, then put back what it had.

        It takes what :meth:`impair` takes, impairs what that would, and yields its
        report. When the body ends, also by an exception or a cancellation, the
        interface gets back what it had before, as ``tc`` showed it. That is
        nothing, or an earlier impairment. An expire timer that was to clear that
        one is started again, to end at about the same time. If that time came
        inside the body, the earlier impairment does not come back. A dry run
        yields the plan, and the body runs with nothing impaired.

        With *port* that is about the one port or range. Blocks nest. One
        inside another for the same port ends the outer one's timer while it
        runs, so it needs an *expire* of its own. Blocks for different ports can
        end in any order. Only one otto may change an interface at a time.
        Tasks of one program wait for each other, but not for the body of a block.

        If otto is killed inside the block, only *expire* clears the impairment,
        and it clears an earlier one with it.

        This does not call :meth:`impair`. A class that overrides that one to do
        something more overrides both.

        Args:
            delay: As :meth:`impair` takes it, like everything else here.
            jitter: Jitter. It needs a delay.
            loss: Packet loss in percent.
            rate: Rate limit with a tc unit.
            corrupt: Corruption in percent.
            duplicate: Duplication in percent.
            reorder: Reordering in percent. It needs a delay.
            expire: Seconds after which the impairment clears itself, also inside the
                block. Then the block still puts back what was there.
            port: One port or a ``START:END`` range to scope the impairment to.
            proto: With *port*, ``"tcp"`` or ``"udp"``.
            side: With *port*, ``"dst"`` or ``"src"``.
            interface: The interface to impair.
            direction: ``"out"`` or ``"in"``; both by default.

        Raises:
            ~otto.link.ImpairmentRefusedError: otto declines, as :meth:`impair`
                does, or because it could not put back what is there: an expire
                timer, or an option that otto cannot write. Like every other error
                of :meth:`impair`, it is raised before the body runs.
            ~otto.link.ImpairmentRestoreError: the body returned, and not
                everything is as it was: somebody else changed the
                impairment inside the block, or it could not be put back. A body
                that raised keeps its exception, and a warning says so. A
                cancellation that comes while the impairment is put back takes the
                place of either.
        """
        request = impair_request(
            delay=delay,
            jitter=jitter,
            loss=loss,
            rate=rate,
            corrupt=corrupt,
            duplicate=duplicate,
            reorder=reorder,
            expire=expire,
            port=port,
            proto=proto,
            side=side,
        )
        async with host_form().impaired(
            self, request=request, interface=interface, direction=direction
        ) as report:
            yield report

    @_prints_errors_unfolded
    @cli_exposed(
        output_dir=False,
        dry_run_preview=True,
        help_="Clear otto's impairments on this host's interfaces, whoever placed them.",
    )
    async def repair(
        self,
        *,
        interface: Interface = None,
        direction: Direction = None,
        port: RepairPort = None,
        proto: Proto = None,
        side: Side = None,
    ) -> HostRepairReport:
        """Clear what otto has on this host's interfaces, whoever placed it.

        That is each impairment with otto's mark, its expire timer, and what an
        interrupted change left. What somebody else placed stays as it is. Only one
        otto may change an interface at a time. A dry run sends no command and
        reports what it would do.

        One interface that fails does not stop the others.

        Args:
            interface: Repair only this interface. The lab need not declare it.
            direction: ``"out"`` for only what it sends, ``"in"`` for only what
                it receives; both by default. It can be a
                :class:`~otto.link.Way` too: it is the ``way`` of the report's
                records.
            port: Repair only the impairment of this port or ``START:END`` range.
            proto: With *port*, ``"tcp"`` or ``"udp"``, as it was impaired.
            side: With *port*, ``"dst"`` or ``"src"``, as it was impaired.

        Raises:
            ~otto.errors.InvalidOptionError: an option cannot be read.
            ~otto.link.ImpairmentRefusedError: otto declines, for instance
                because this host is not marked ``netem_capable`` or somebody
                else shapes *interface*, and there was nothing else to do.
            ~otto.link.LinkCommandFailedError: this host has no such
                *interface*, or a command failed, and there was nothing else to do.
            ~otto.link.LinkHostUnreachableError: this host did not answer.
            ~otto.link.HostRepairError: something failed beside what was done.
                Its ``report`` has both.
        """
        selector = repair_selector(port=port, proto=proto, side=side)
        return await host_form().repair(
            self, interface=interface, direction=direction, selector=selector
        )

    ####################
    #  Kernel modules
    ####################

    @cli_exposed(output_dir=False)
    async def lsmod(self) -> Result:
        """List the kernel modules currently loaded on the host.

        ``value`` holds the module names (``list[str]``); a failed read is a
        non-ok :class:`~otto.result.Result` instead of a silent empty list.
        """
        return await self._loaded_modules()

    async def _loaded_modules(self) -> Result:
        """Read loaded module names from ``/proc/modules`` — the source ``lsmod`` formats.

        World-readable (no sudo), no ``lsmod`` binary dependency; column
        one is the module name, already ``-``→``_`` normalized by the kernel.
        ``value`` is the module list, empty (``Error``) when the read fails;
        a dry run DECLINES instead (``Status.NotRun``, ``value`` raises).
        ``log=LogMode.QUIET`` keeps the (potentially long) module dump out of
        the console (still recorded in verbose.log).

        The dry-run arm used to answer ``Result(status=Status.Skipped, value=[])``,
        and that empty list was fabricated device data of the worst kind: a
        caller asking "is module X loaded?" was told **no** by a machine
        nobody contacted, and ``Skipped.is_ok`` is True so nothing downstream
        could tell. It goes through :meth:`~otto.host.host.BaseHost._dry_run_result`
        rather than hand-building a decline, which keeps the ``[DRY RUN]``
        announcement (at the same ``QUIET`` the real read uses) and names the
        exact command that was not issued.
        """
        if is_dry_run():
            return self._dry_run_result("cat /proc/modules", LogMode.QUIET)
        result = await exec_own(self, "cat /proc/modules", log=LogMode.QUIET)
        if not result.status.is_ok:
            return Result(
                status=Status.Error,
                value=[],
                msg=f"reading /proc/modules failed: {result.output.strip()}",
            )
        mods = [line.split()[0] for line in result.output.splitlines() if line.strip()]
        return Result(status=Status.Success, value=mods)

    async def login_home(self) -> Path:
        """Return the login user's home directory, discovered once and cached.

        The fallback every staging directory lands on when neither the entry
        nor the host record names one (:func:`~otto.host.product.resolve_stage_dir`).
        It is asked for rather than assumed because the answer has to be an
        ABSOLUTE path: a relative destination is read by the transfer against
        the login directory and by a command against the SHELL's own, and
        those need not be the same place.

        ``printf %s "$HOME"`` rather than ``echo ~`` or ``pwd``: ``pwd``
        answers where the session happens to BE (a ``session_setup`` hook may
        have moved it, which is exactly the divergence this exists to close),
        and ``printf`` emits no trailing newline of its own on any of the
        measured userlands. Run at ``QUIET`` — it is plumbing, not a step a
        run's log should carry.

        Raises:
            ~otto.result.HostCommandError: if the probe fails or answers
                with anything but an absolute path (an empty ``$HOME``, a
                login shell that prints a banner). The message names the host
                and points at ``default_dest_dir`` as the way to stop asking.
        """
        if self.cached_login_home is not None:
            return self.cached_login_home
        probe = await exec_own(self, 'printf %s "$HOME"', log=LogMode.QUIET)

        def refused(answer: str | None) -> HostCommandError:
            return HostCommandError(
                f"{self.id}: could not read the login user's home directory "
                f'(`printf %s "$HOME"` answered {answer!r}); otto needs an absolute '
                "directory to stage artifacts in. Declare `default_dest_dir` on the host, "
                "or an absolute `stage_dir` on the entry."
            )

        if not probe.status.is_ok:
            raise refused(probe.output)  # whatever it printed, an absolute path included
        try:
            # One absolute path on one line: a banner printed after the value
            # leaves an INTERIOR newline, and `Path("/home/v\nmotd")` is a
            # legal Path that would simply be cached and staged into forever.
            home = read_value(probe.output, AbsolutePath(), what="the login home")
        except CommandValueError as err:
            raise refused(err.text) from err
        self.cached_login_home = Path(home)
        return self.cached_login_home

    @cli_exposed(
        success="Module loaded.",
        help_="Insert a kernel module: copy the .ko to the host, then run `insmod` on it.",
    )
    async def load(
        self,
        file: Annotated[Path, Arg(help="Kernel module .ko to insert.")],
        *,
        name: Annotated[str | None, Opt(help="Module name; defaults to the file stem.")] = None,
        params: Annotated[
            str, Opt(help="insmod parameters (`key=value` tokens), appended verbatim.")
        ] = "",
        delete: Annotated[bool, Opt(help="Remove the .ko after insmod.")] = False,
        dest_dir: Annotated[Path | None, Exclude] = None,
        show_progress: Annotated[bool, Exclude] = False,
    ) -> Result:
        """Insert a kernel module: stage the .ko to the host, then ``insmod`` it.

        ``put`` lands the .ko on the target (as the login/transfer user); the
        ``insmod`` runs in the shell session — under ``sudo`` unless the session
        is already root (Spec A's ``current_user``). The staged file STAYS, unless
        *delete* removes it after the ``insmod`` (the module lives in kernel
        memory once inserted). ``name``
        defaults to the file stem (``-``→``_``) and is used in error text.
        *params* is appended to the ``insmod`` line as given (stripped of surrounding
        whitespace) — ``"cov_dir=/tmp/demo debug=1"`` becomes ``insmod
        <dest_dir>/demo.ko cov_dir=/tmp/demo debug=1``. It is appended UNQUOTED, so
        the caller is responsible for quoting any value that itself contains
        whitespace. *dest_dir* is used EXACTLY as given — a caller that resolved a
        staging directory owns that answer. ``None`` means "resolve it here",
        through :func:`~otto.host.product.resolve_stage_dir`: the host's
        ``default_dest_dir`` when it declares one, else the login user's home
        (read once per host object; see :meth:`login_home`).
        """
        from .product import (
            resolve_stage_dir,
            staged_file,
        )  # local: keeps the product graph off the host import path

        if dest_dir is None:
            # Nobody upstream owns the answer (the CLI verb, a direct call),
            # so this call resolves it — ONCE. A caller that passes a
            # directory has already resolved it and gets it back untouched:
            # applying the rule at both hops is how a fallback answer became
            # `<home>/<home>/x.ko` on a real board.
            dest_dir = await resolve_stage_dir(Path(), self, who=f"host {self.id}")
        dest = staged_file(dest_dir, file)
        put_result = await self.put(file, dest_dir, show_progress=show_progress)
        if not put_result.is_ok:
            return Result(status=put_result.status, msg=f"staging {file} failed: {put_result.msg}")
        inserted = await self.insmod(dest, params=params, name=name)
        if delete:
            await self.rm(dest, force=True)  # best-effort cleanup
        return inserted

    async def insmod(self, path: Path, *, params: str = "", name: str | None = None) -> Result:
        """Run ``insmod`` on the module already on the host at *path*, as root work runs here.

        The insertion step of :meth:`load`, alone: nothing is staged and
        nothing is removed. *params* is appended as given
        (:func:`~otto.host.kmod_tool_kind.insmod_command`). It runs as root
        work does (``otto.host.product.run_root_work``): under ``sudo``
        unless the session is already root. *name* only words the error text
        and defaults to the file stem (``-`` to ``_``). A dry run's decline
        comes back as ``NotRun``.
        """
        from .kmod_tool_kind import (
            insmod_command,
        )  # local: keeps the product graph off the host import path

        resolved = (name or path.stem).replace("-", "_")
        return _module_step(
            await _run_root_work(self, insmod_command(path, params)), f"insmod {resolved}"
        )

    @cli_exposed(
        success="Module unloaded.",
        help_="Remove a kernel module (`rmmod`); succeeds if it is not loaded.",
    )
    async def unload(
        self,
        name: Annotated[str, Arg(help="Module name to remove.")],
    ) -> Result:
        """Remove a kernel module (``rmmod``).

        Idempotent: removing a module that is not resident succeeds without running ``rmmod``
        (mirrors :meth:`~otto.host.embedded_host.EmbeddedHost.unload`). Elevated as
        :meth:`insmod` is; a dry run's decline comes back as ``NotRun``.
        """
        resolved = name.replace("-", "_")
        # A failed module read yields value=[] -> treated as not-resident
        # (old-behavior parity; lsmod carries the failure channel).
        #
        # The `not is_dry_run()` half is what keeps the residency logic from
        # RUNNING AT ALL under a dry run — the third of the three honest
        # behaviours, and the only one available here. Reading `.value` would
        # raise (`_loaded_modules` declines), and before it declined the
        # fabricated empty list made a dry-run unload short-circuit to Success
        # without ever naming an `rmmod`.
        if not is_dry_run() and resolved not in (await self._loaded_modules()).value:
            return Result(status=Status.Success)
        return _module_step(
            await _run_root_work(self, f"rmmod {self._q(resolved)}"), f"rmmod {resolved}"
        )

    ####################
    #  Power / reboot
    ####################

    @override
    async def _soft_reboot(self) -> Result:
        # UNREACHABLE UNDER A DRY RUN, and this method is not safe there: the
        # `Success` below is returned whatever `run` answered, so a dry run's
        # `NotRun` decline becomes a reported reboot. `BaseHost.reboot`'s
        # dry-run arm returns above the only call site, which is why nothing
        # here checks `is_dry_run()` — a future caller that reaches this from a
        # dry run needs its own arm, not a fix here (the tolerance below is
        # deliberate and must not become a decline).
        #
        # Issuing `reboot` races the connection teardown: on a fast host the
        # transport can drop before the command's round-trip completes, and
        # that failure is indistinguishable from the host obeying quickly.
        # Tolerate it — reboot(wait=True)'s down-wait is the loud check for
        # "the command never actually took".
        #
        # `timeout=10.0` bounds the COMMAND, not the call. An elevated run
        # (any session that is not already root: root work, #1699) awaits the
        # host's userland resolution first, above the budget, so on a host
        # that refuses probes this line can take up to 30s + 10s where before
        # the userland layer it took 10s. Once per host object, and again only
        # after `_RETRY_COOLDOWN_S`; the recovery deadline `reboot(wait=True)`
        # applies afterwards is unaffected. See
        # `PosixPrivilege._prepare_elevation`.
        try:
            await _run_root_work(self, "reboot", timeout=10.0)
        except UnsupportedOnUserlandError:
            # NOT the disconnect race, and the difference is the whole point of
            # the refusal. This one is raised BEFORE anything is sent: otto knew
            # the command could not work and declined to emit it. Swallowing it
            # into the Success below would report a reboot on a host that was
            # never rebooted — and `wait` defaults to False, so nothing
            # downstream would ever notice. The generic handler below caught it
            # until this clause was added; enforced tree-wide by
            # `tests/unit/host/test_privilege.py`.
            raise
        except Exception as e:  # noqa: BLE001 — expected issue-race disconnect; the down-wait disambiguates
            logger.debug(f"{self.name}: connection dropped while issuing reboot ({e})")
        return Result(status=Status.Success)

    @override
    async def _uptime(self) -> float | None:
        """Return the uptime from ``/proc/uptime``; ``None`` for a container or odd output."""
        return _uptime_from_proc(await self._uptime_output(_UPTIME_COMMAND))

    @override
    async def _confirm_recovered(self, deadline: float, poll_interval: float, /) -> bool:
        # "Accepts a connection" is not "booted": early-boot sshd (or a
        # socket-activated stub) can accept and then stall immediately after.
        # Recovery = one clean command round-trip on the fresh post-rebuild
        # connection, retried until the deadline; a raising probe (refused,
        # reset mid-handshake) is just "not yet", never an error.
        async def shell_answered() -> bool:
            try:
                result = await exec_own(
                    self, "true", timeout=_RECOVERY_PROBE_TIMEOUT, log=LogMode.QUIET
                )
            except Exception:  # noqa: BLE001 — probe failure means "not booted yet"; the deadline is the arbiter
                return False
            return result.status.is_ok

        # probe_first: a deadline that has already elapsed by the time we get
        # here (e.g. the up-wait consumed the whole budget landing right at
        # the edge) must not fail the gate unprobed — one clean round-trip is
        # a recovery no matter what the clock says.
        loop = asyncio.get_running_loop()
        try:
            await wait_for_async(
                shell_answered,
                max(0.0, deadline - loop.time()),
                interval=poll_interval,
                probe_first=True,
                on_timeout=f"{self.name!r} shell never answered before the recovery deadline",
            )
        except WaitTimeoutError:
            return False
        return True

    @override
    @cli_exposed(
        help_=(
            "Power this host off from its own shell, with `shutdown -h now` or "
            "`poweroff`, whichever the device has."
        )
    )
    async def shutdown(self) -> Result:
        """Power this host off from its own shell, in the spelling it has.

        :func:`shutdown_command` asks the device: ``shutdown -h now`` where that
        applet exists, ``poweroff`` where it does not (every BusyBox matrix row).

        A dropped connection is SUCCESS — issuing a power-off command races the
        transport being torn down — but a completed round trip that exits
        non-zero is :attr:`~otto.utils.Status.Failed`, because the device
        answered and it said no.

        **Under a dry run this reports the plan and sends nothing**, with
        ``is_ok`` False. The status check below reads ``Status.Failed`` alone,
        so a declined round trip — ``Results.collect`` folds the single
        ``NotRunResult`` to ``NotRun`` — fell straight through to
        ``Result(status=Status.Success)``: a FABRICATED POWER-OFF, and the worst place
        in the file for one, because ``shutdown`` has no wait behind it the way
        ``reboot(wait=True)`` does and nothing downstream would ever notice.

        Raises:
            ~otto.host.errors.UnsupportedOnUserlandError: the device has neither
                spelling, or this userland offers no elevation. Nothing was sent
                in either case.
        """
        if is_dry_run():
            # ABOVE the resolution, and the spelling is deliberately named as a
            # CHOICE rather than as a fact. A dry run settles no capability
            # (`Userland._send` declines), so the applets read their assumed
            # defaults and `shutdown_command` would degrade to the GNU spelling
            # — reporting that as the command otto WILL send would be a
            # fabricated measurement about a device nobody contacted.
            return self._dry_run_power_report(
                "SHUTDOWN",
                f"would power the host off from its own shell "
                f"({GNU_SHUTDOWN!r} or {BUSYBOX_POWEROFF!r}, whichever the device "
                f"has). Not done: no command issued, no applet probe, the host "
                f"stays up",
            )
        # THE SPELLING IS THE DEVICE'S, not otto's. `shutdown` is absent on
        # every BusyBox matrix row and `poweroff` is present on all five, so a
        # hard-coded `shutdown -h now` is a command a whole class of device
        # cannot run -- while swapping in a hard-coded `poweroff` would silently
        # re-spell the command on every host otto already works against.
        # `shutdown_command` asks instead.
        #
        # Resolved HERE rather than left to an elevated `run`: that call
        # awaits the same resolution through `PosixPrivilege._prepare_elevation`,
        # but it does so AFTER the command has been chosen, and the choice is
        # what needs the answer. Same round, moved earlier; `resolve()` is
        # idempotent once settled, so the one `run` does costs a lock and
        # nothing on the wire. Root work, so elevated only when the session is
        # not already root (#1699).
        userland = self._userland()
        await userland.resolve()
        command = shutdown_command(userland, host=self.name)
        try:
            result = await _run_root_work(self, command, timeout=10.0)
        except UnsupportedOnUserlandError:
            # NOT the disconnect race, exactly as `_soft_reboot` argues: this
            # is raised BEFORE anything is sent (no elevation on this
            # userland), so swallowing it would report a shutdown on a host
            # that is still running.
            raise
        except Exception as e:  # noqa: BLE001 — expected issue-race disconnect; see below
            logger.debug(f"{self.name}: connection dropped while issuing {command} ({e})")
            return Result(status=Status.Success)
        # THE RESULT IS READ, WHICH `_soft_reboot` DOES NOT DO, and the
        # asymmetry is deliberate rather than shutdown being stricter than
        # reboot. Both tolerate the same race: issuing a power-off command
        # kills the transport under it, and otto reports that as
        # `Status.Error` (a timeout, an EOF or a lost connection --
        # `SessionManager.run_cmd` turns all three into Error, it does not
        # raise) or as the exception caught above. Neither is evidence the
        # device disobeyed, so neither fails the call.
        #
        # `Status.Failed` is a different animal and is the one this reads: the
        # round trip COMPLETED and the shell handed back a non-zero exit
        # (`retcode != 0` is the only thing that produces it). The device
        # answered, and it said no -- `shutdown: not found` at 127, or sudo
        # denied. Reporting that as Success is the silent-success class that
        # cost otto an expire timer and a zeroed destination file, and here it
        # is worse than at `_soft_reboot`: `reboot(wait=True)` has a down-wait
        # that catches a reboot which never took, and `shutdown()` has no wait
        # and no second check at all. Nothing downstream would ever notice.
        if result.status is Status.Failed:
            return Result(
                status=Status.Failed,
                msg=(
                    f"{self.name}: {command!r} exited non-zero and the host is "
                    f"still running: {result.msg}"
                ),
            )
        return Result(status=Status.Success)
