"""Elevated ``put``/``get --user``: move as the login, reach the named user by elevating.

``put``/``get`` with ``--user root`` whose own login does not work, or with a
user who has no direct cred, never authenticate as that user (issue #1634):
most sshd refuse root (``PermitRootLogin prohibit-password``), and a user
without a direct cred has no ssh login at all. A root cred that DOES log in
is used as it is (:func:`elevates_now`). Otherwise the bytes ride the login's
own connection (through the hop as usual), and the rest is done by elevating:
root's part as root, the named user's part as them (root's ``su`` to them),
so a user other than root reads and lands files with their own permissions,
as direct authentication would.

Every call works in a fresh directory root makes (``mkdir`` without ``-p``,
so never one already there), ``/tmp/otto-xfer-root-<random>``, mode 0711.
In it are an inbox, ``in`` (0700, owned by whoever writes into it), and
``hold`` and ``new`` (root's, 0700):

- ``put``: the login uploads into the inbox. Root renames each upload into
  ``hold`` and keeps it only as a regular file with one link (anything else
  put in the inbox is refused and removed, never renamed back; a directory
  is left for the removal to name). Then:

  - for ``--user root``, root copies it to a fresh file in ``new``, gives
    that root's UID and group (``chown -h``), applies ``--mode`` (after the
    chown, so a setuid mode survives it), and moves it into place (``mv
    -T``: onto the destination name, never into a directory there);
  - for any other user, root makes it theirs, mode 0600, opens ``hold`` for
    traversal, and the user writes it to the destination as themselves,
    with ``--mode``'s owner bits set before the bytes and the full mode
    after them (``_WRITE_WITH_MODE``). Where it lands, and through which
    links, is decided by their permissions, not root's.

- ``get``: the named user copies each source (a regular file only) into the
  inbox under ``umask 077`` and ``chmod 600``, so no copy is ever readable
  by anyone else; root takes it into ``hold`` as ``put`` does, gives it to
  the login's UID with mode 0600, and the login fetches it from there.
  Results are keyed by the sources as passed, as
  :meth:`~otto.host.docker_host.DockerContainerHost.get` keys its own. Two
  sources with the same name (either verb) are refused: both would land on
  one path.

Root never chowns, chmods, moves, copies or removes through a path anyone
else controls, except ``--user root``'s final move, which is root's own
landing, as a root login's would be. The directory is root's, in a
root-owned sticky ``/tmp``, so no other account can rename it or swap what
it holds; the inbox is emptied by its owner, and root removes the rest
without recursing (``_REMOVE_ROOT_DIR``).

**What is trusted.** The login is: it authored the upload. A process
running as the login can change the bytes it uploads until root copies them
(``--user root``) or the user writes them out (any other user), which is no
more than it could do by sending other bytes, and it keeps no handle on what
lands: root's copy and the user's write are new files. It cannot point root
at another file: root renames entries of the inbox only, and keeps a regular
file with one link only. ``--user root``'s final move follows the
destination's parent directories as root, as a root login's own upload
would, and replaces the file at the destination rather than writing through
it.

**Which elevation** (:func:`transfer_elevation`): a declared
``userland_options.elevation`` is used as declared. Otherwise sudo is used
when the login can actually use it to run a command as root, measured once
per host and login (``sudo -n true`` without a password, ``sudo -S true``
answered once with one; without a password every root command then
runs as ``sudo -n``, so none waits on a prompt); otherwise ``su`` with
root's cred password, measured the same way; otherwise the transfer is
refused before anything is sent, saying why each was not usable. A login
that is already root elevates with nothing. The choice applies to these transfers only
(:func:`~otto.host.privilege.elevating_with`): every other elevated command
keeps :attr:`~otto.host.userland.Userland.elevation`.

**Staging** is trusted only when ``/tmp`` is a root-owned sticky directory
(the check docker staging makes,
:func:`~otto.host.docker_host.probe_ownership`). Every file passes through
``/tmp``, so the transfer needs room there for the whole batch (often a
tmpfs), twice a file's size for a moment while ``--user root``'s fresh copy
is made, and the last step is a copy or move across filesystems. Root's directory is removed
when the call ends, once made, success, failure or interrupt, within the
interrupt's teardown deadline; a directory in the inbox that its owner did
not remove is left (root never recurses), and nothing reaps one later.

**A relative destination** (or the default) lands in the named user's home,
or under the host's ``default_dest_dir`` when that is set; a relative
``get`` source is read from the named user's home.
"""

import logging
import math
import re
import shlex
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from ..result import CommandResult, Result
from ..utils import Status
from .connections import teardown_step
from .errors import (
    PasswordRefusedError,
    StagingRefusedError,
    UnsupportedOnUserlandError,
    cause_chain,
)
from .host import DEFAULT_COMMAND_TIMEOUT, exec_own, is_dry_run, refuse_declined_fact, run_own
from .identity import is_root
from .login_proxy import _SU_PROMPT
from .privilege import elevating_with
from .recursive_transfer import _ENTRIES_OF_1, dir_entries
from .shell_quote import path_operand
from .transfer import aggregate_transfer, chmod_command, parse_file_mode
from .transfer.base import mkdir_p_command
from .transfer.registry import connection_protocol

if TYPE_CHECKING:
    from .local_host import LocalHost
    from .recursive_transfer import RemoteListing
    from .unix_host import UnixHost

logger = logging.getLogger(__name__)

ROOT_ALREADY = "root"
""":func:`transfer_elevation`'s answer when the login is root: nothing to elevate."""

_REFUSAL_DEPTH = 8
"""How far down the cause chain a refused root login is looked for."""

_PROBE_TIMEOUT_S = 10.0
"""Seconds each ``sudo``/``su`` usability question may take, its one password answer included."""

_LOGIN_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9._-]*")
"""A login name the shell's ``~name``, ``id`` and ``su`` read as one account, and nothing else."""

_ROOT_DIR_PREFIX = "/tmp/otto-xfer-root-"  # noqa: S108 — deliberate staging path, checked before use

_INBOX = "in"
"""The one directory in root's that another account writes into.

The login's for a put, the named user's for a get."""

_HOLD = "hold"
"""Where root keeps what it took from the inbox.

Opened for traversal (0711) only once all of it is handed over."""

_NEW = "new"
"""Where ``--user root``'s put makes each fresh copy before moving it into place."""

_UNBOUNDED = float("inf")
"""Root's own copy and move of a put take as long as the data is large: no bound.

Only root's steps on root's files get it. A step that runs as another
account is bounded (:func:`_bound_for`), since that account can block it."""

_SLOWEST_COPY_BPS = 512 * 1024
"""The slowest local copy a step as another account is allowed (bytes a second): 512 KiB/s."""

_METADATA_TIMEOUT_S = 120.0
"""Seconds a root ``chown``, ``chmod`` or ``mkdir`` may take: a wedged elevation fails."""


def _bound_for(size: "int | None") -> float:
    """Seconds a step as another account may take to copy *size* bytes (issue #1779).

    :data:`_METADATA_TIMEOUT_S`, plus the time to copy *size* bytes at
    :data:`_SLOWEST_COPY_BPS`. The account could otherwise hold the
    transfer forever (a FIFO at the name, a stopped ``cat``); past the bound
    the step is killed (:data:`_DETACHED_AS`) and that file fails.
    """
    return _METADATA_TIMEOUT_S + (size or 0) / _SLOWEST_COPY_BPS


def _local_size(path: Path) -> "int | None":
    """*path*'s size on this machine, or ``None`` when it cannot be read (gone since the upload)."""
    try:
        return path.stat().st_size
    except OSError:
        return None


def elevates(host: "UnixHost", user: str | None) -> bool:
    """Whether ``put``/``get --user`` *user* MAY elevate instead of authenticating as them.

    True for ``root``, and for a user with no direct cred of their own
    (:meth:`~otto.host.connections.ConnectionManager.has_direct_cred`). Any
    other user keeps an SSH connection authenticated as them. Whether a
    root with a direct cred actually elevates is :func:`elevates_now`'s answer.
    """
    if user is None:
        return False
    return is_root(user) or not host._connections.has_direct_cred(user=user)  # noqa: SLF001 — intra-package: the host's own creds


async def elevates_now(host: "UnixHost", user: str | None) -> bool:
    """Whether this ``put``/``get --user`` *user* elevates: :func:`elevates`, measured for root.

    ``--user root`` with a direct root cred logs in as root when that login
    works, and elevates only when it is refused (``PermitRootLogin
    prohibit-password`` with a password cred, a wrong password). Asked once
    per host, by opening the root connection the direct transfer then uses,
    and remembered until ``rebuild_connections``. A dry run asks nothing and
    previews the elevated path. Only the server refusing the credential
    (``_refused_login``) is read as a refused login; any other failure to
    connect is raised.
    """
    if not elevates(host, user):
        return False
    connections = host._connections  # noqa: SLF001 — intra-package: the host's own creds
    if not is_root(user or "") or not connections.has_direct_cred(user="root") or is_dry_run():
        return True
    host._claim_loop()  # noqa: SLF001 — intra-package: a stale loop's connections are rebuilt first
    works = host._root_login_works  # noqa: SLF001 — intra-package: the host's own cache
    if works is None:
        # Read again: claiming the loop may have rebuilt the connections.
        connections = host._connections  # noqa: SLF001 — intra-package: the host's own creds
        # The hop first, outside the refusal check: a hop refusing its own
        # login raises as itself and is never read as root's being refused.
        await connections.open_tunnel()
        try:
            await connections.ssh_as(user="root")
        except Exception as exc:
            if not _refused_login(exc):
                raise
            logger.info(
                f"{host.name}: root's own login was refused ({exc}); "
                f"elevating through the login for --user root"
            )
            works = False
        else:
            works = True
        host._root_login_works = works  # noqa: SLF001 — intra-package: the host's own cache
    return not works


def _refused_login(exc: BaseException) -> bool:
    """Whether *exc* is the server refusing the credential: asyncssh's ``PermissionDenied``.

    Looked for down the cause chain (:func:`~otto.host.errors.cause_chain`),
    since the connection layer re-raises it wrapped; a context suppressed
    with ``from None`` is not part of it. Nothing else is read as a refused
    login: a reset, a host-key refusal or an unreachable host is raised, and
    nothing is remembered. The hop is already open when this is asked
    (:func:`elevates_now`), so a refusal here is the target's.
    """
    from ._asyncssh import asyncssh  # function-local: off the host import path

    return any(
        isinstance(link, asyncssh.PermissionDenied)
        for link in cause_chain(exc, depth=_REFUSAL_DEPTH)
    )


def require_login_name(host: "UnixHost", user: str) -> None:
    """Refuse a *user* that is not a plain login name: the elevated path looks the account up.

    A UID or ``user:group`` (which ``chown`` would take) has no home to land a
    relative path in, and a shell would expand anything else.
    """
    if not _LOGIN_NAME.fullmatch(user):
        raise ValueError(
            f"{host.name}: --user {user!r} is reached by elevating, which needs a login "
            f"name (letters, digits, '.', '_', '-'), not a UID or a user:group"
        )


@dataclass(frozen=True)
class Account:
    """The named user's UID, primary group and home, as the host reported them."""

    uid: int
    gid: int
    home: Path


async def account(host: "UnixHost", user: str) -> Account:
    """Look *user*'s UID, primary GID and home up on the host, as the login (``id``, ``~user``).

    Raises:
        ~otto.result.CommandNotRunError: this is a dry run.
        ValueError: *user* is not a login name, or the host knows no such account.
    """
    require_login_name(host, user)
    result = await exec_own(host, f"id -u {user} && id -g {user} && printf '%s\\n' ~{user}")
    refuse_declined_fact(result, asked=f"account({user!r})")
    lines = [line.strip() for line in result.output.splitlines() if line.strip()]
    if not result.status.is_ok or len(lines) != 3 or not (lines[0] + lines[1]).isdigit():  # noqa: PLR2004 — the UID, GID and home lines
        raise ValueError(
            f"{host.name}: no account {user!r} to transfer as: {result.output.strip()}"
        )
    home = Path(lines[2])
    if not home.is_absolute():
        raise ValueError(f"{host.name}: account {user!r} has no home directory ({lines[2]!r})")
    return Account(uid=int(lines[0]), gid=int(lines[1]), home=home)


def against_home(path: Path, home: Path) -> Path:
    """Return *path* when absolute, else under *home* (an empty path is *home* itself)."""
    if path.is_absolute():
        return path
    return home if str(path) in ("", ".") else home / path


def _ran_ok(ran: CommandResult) -> "bool | str":
    """Return ``True`` for a zero exit; else what the probe said, for the refusal."""
    if ran.timed_out:
        return "it did not answer in time"
    if ran.retcode == 0:
        return True
    said = ran.output.strip()
    return f"it exited {ran.retcode}" + (f": {said}" if said else "")


async def sudo_usable(host: "UnixHost | LocalHost") -> "bool | str":
    """Return ``True`` when the login's sudo runs a command as root; else why not.

    The one measurement of "does this login's sudo work": with no password
    held, ``sudo -n true`` (passwordless sudo); with one, ``true`` run
    through sudo and answered once. :func:`transfer_elevation` and
    :func:`~otto.host.privilege.elevation_usable` both ask it.
    """
    if host._elevation_password("sudo") is None:  # noqa: SLF001 — intra-package: the host's own elevation
        ran = await run_own(host, "sudo -n true </dev/null", timeout=_PROBE_TIMEOUT_S)
        verdict = _ran_ok(ran[0])
        return verdict if verdict is True else f"`sudo -n true` {verdict} (no password held)"
    try:
        with elevating_with(host, "sudo"):
            ran = await run_own(host, "true", sudo=True, timeout=_PROBE_TIMEOUT_S)
    except PasswordRefusedError:
        return "sudo refused the login's password"
    verdict = _ran_ok(ran[0])
    return verdict if verdict is True else f"`sudo true` {verdict}"


async def _su_usable(host: "UnixHost") -> "bool | str":
    """Return ``True`` when ``su`` with root's password runs a command as root; else why not."""
    if host._elevation_password("su") is None:  # noqa: SLF001 — intra-package: the host's own elevation
        return "no root cred with a password to answer su"
    with elevating_with(host, "su"):
        ran = await run_own(host, "true", sudo=True, timeout=_PROBE_TIMEOUT_S)
    verdict = _ran_ok(ran[0])
    return verdict if verdict is True else f"`su -c true` with root's password {verdict}"


async def transfer_elevation(host: "UnixHost") -> str:
    """Return how this login reaches root for an elevated transfer: ``root``, ``sudo`` or ``su``.

    Measured once per host and login, then remembered. See the module
    docstring for the order.

    Raises:
        ~otto.host.errors.UnsupportedOnUserlandError: no mechanism works,
            naming why each did not.
    """
    # The enclosing as_user()'s user first: its session may be dead, and it is refused all the same.
    login = host._ambient_user() or host._acting_user(None)  # noqa: SLF001 — intra-package: the session's own identity
    uploads_as = host._connections.login_target  # noqa: SLF001 — intra-package: the host's own creds
    if login != uploads_as:
        raise StagingRefusedError(
            f"{host.name}: an elevated transfer runs its commands as the session's user "
            f"{login!r} (an enclosing as_user()), but moves its bytes as the login "
            f"{uploads_as!r}; run it outside as_user()"
        )
    if is_root(login):
        return ROOT_ALREADY
    cache = host._elevated_via  # noqa: SLF001 — intra-package: the host's own cache
    known = cache.get(login)
    if known is not None:
        return known
    declared = host._userland()._declared("elevation")  # noqa: SLF001 — intra-package: the declared answer, unprobed
    if declared is not None:
        if declared not in ("sudo", "su"):
            raise UnsupportedOnUserlandError(
                f"{host.name}: userland_options.elevation is {declared!r}, so {login!r} "
                f"cannot reach root to transfer as another user"
            )
        # Declared picks the mechanism, not whether it works: a bounded
        # question still comes first, so an unanswerable prompt refuses here
        # instead of waiting out an unbounded move.
        works = await (sudo_usable(host) if declared == "sudo" else _su_usable(host))
        if works is not True:
            raise UnsupportedOnUserlandError(
                f"{host.name}: userland_options.elevation is {declared!r}, but {login!r} "
                f"cannot reach root with it to transfer as another user: {works}"
            )
        cache[login] = declared
        return declared
    sudo = await sudo_usable(host)
    if sudo is True:
        cache[login] = "sudo"
        return "sudo"
    su = await _su_usable(host)
    if su is True:
        cache[login] = "su"
        return "su"
    raise UnsupportedOnUserlandError(
        f"{host.name}: {login!r} cannot reach root to transfer as another user: "
        f"sudo is not usable ({sudo}), and su is not usable ({su}). Grant {login!r} "
        f"sudo, declare a root cred with its password for su, or declare "
        f"userland_options.elevation"
    )


async def run_elevated(
    host: "UnixHost", how: str, command: str, *, timeout: float = _METADATA_TIMEOUT_S
) -> CommandResult:
    """Run ONE simple *command* as root, the way :func:`transfer_elevation` said."""
    if how == ROOT_ALREADY:
        ran = await run_own(host, command, timeout=timeout)
    elif how == "sudo" and host._elevation_password("sudo") is None:  # noqa: SLF001 — intra-package: the host's own elevation
        # Measured usable without a password: never let a prompt wait for one.
        ran = await run_own(host, f"sudo -n {command} </dev/null", timeout=timeout)
    else:
        with elevating_with(host, how):
            ran = await run_own(host, command, sudo=True, timeout=timeout)
        if how == "su" and host._elevation_password("su") is not None:  # noqa: SLF001 — intra-package: the host's own elevation
            return _without_su_prompt(ran[0])
    return ran[0]


_LEADING_SU_PROMPT = re.compile(rf"\A\s*{_SU_PROMPT}[ \t]*(?:\r?\n)?")
"""``su``'s own prompt at the head of an elevated command's output, and the line break after it."""


def _without_su_prompt(ran: CommandResult) -> CommandResult:
    """*ran* without the ``Password:`` that ``su`` printed before otto answered it.

    ``su`` writes its prompt to the terminal, so it heads the output otto reads
    back; the steps that parse that output (sizes, listings) would read it as a
    line of theirs.
    """
    output = _LEADING_SU_PROMPT.sub("", ran.output, count=1)
    return ran if output == ran.output else replace(ran, output=output)


async def run_as(
    host: "UnixHost", how: str, user: str, command: str, *, timeout: float = _METADATA_TIMEOUT_S
) -> CommandResult:
    """Run *command* as *user*: as root itself, else through root's ``su`` to them.

    Root's ``su`` asks no password, and ``-s /bin/sh`` reaches an account
    whose login shell is ``nologin`` all the same. Not an expired or locked
    one where ``su`` runs PAM (util-linux, shadow): PAM's account step
    refuses it even for root, and the transfer then fails with ``su``'s own
    error. BusyBox's ``su`` has no PAM. *command* runs with *user*'s
    permissions, as it would on their own login, and with no terminal
    (``_DETACHED_AS``).
    """
    if is_root(user):
        return await run_elevated(host, how, command, timeout=timeout)
    require_login_name(host, user)
    return await run_elevated(
        host,
        how,
        f"sh -c {shlex.quote(_DETACHED_AS)} sh {user} {shlex.quote(command)} "
        f"{_watchdog_s(timeout)}",
        timeout=timeout,
    )


_DETACHED_AS = (
    "command -v setsid >/dev/null 2>&1 || "
    '{ echo "setsid is not installed: a step as another account runs in a session '
    'of its own, away from the terminal of the login" >&2; exit 127; }; '
    "kids() { for s in /proc/[0-9]*/status; do while read -r k v; do "
    '[ "$k" = PPid: ] || continue; [ "$v" = "$1" ] && { c=${s#/proc/}; echo "${c%/status}"; }; '
    'break; done 2>/dev/null <"$s"; done; }; '
    'stop() { for c in $(kids "$1"); do kill -s KILL -- -$c 2>/dev/null; '
    "kill -s KILL $c 2>/dev/null; done; kill -s KILL -- -$1 2>/dev/null; "
    "kill -s KILL $1 2>/dev/null; }; "
    'unwatch() { [ -z "$w" ] || { for c in $(kids "$w"); do kill -s KILL $c 2>/dev/null; done; '
    "kill -s KILL $w 2>/dev/null; }; "
    'if [ -f "$d/s" ]; then kill -s KILL $(cat -- "$d/s") 2>/dev/null; fi; }; '
    "p=; d=; w=; "
    'trap \'unwatch; [ -z "$p" ] || stop "$p"; [ -z "$d" ] || rm -rf -- "$d"; exit 130\' '
    "INT TERM HUP; "
    "d=$(mktemp -d /tmp/otto-as.XXXXXX) || exit; "
    'setsid su -s /bin/sh "$1" -c "$2" </dev/null >"$d/o" 2>&1 & p=$!; '
    'if [ "$3" -gt 0 ]; then ( sleep "$3" & echo $! > "$d/s"; wait $!; rm -f -- "$d/s"; '
    'stop "$p" ) </dev/null >/dev/null 2>&1 & w=$!; fi; '
    "wait $p; r=$?; unwatch; "
    'cat -- "$d/o"; rm -rf -- "$d"; exit $r'
)
"""Run ``$2`` as ``$1`` (root's ``su``) in a session of its own, with no terminal (issue #1776).

``$3`` is the step's own bound in whole seconds (``0``: none), past which it
is killed whatever reaches root's shell.

The login's session reads a pty. A process of the other account's holding
it, as its controlling terminal or any descriptor, could push bytes the
login's shell then reads (``TIOCSTI``), or write where otto parses its end
marker. So, as root:

- ``setsid``: the step starts a new session, with no controlling terminal;
- stdin is ``/dev/null``, and stdout and stderr go to a file in a directory
  only root can enter (``mktemp -d`` under ``/tmp``, named: BusyBox 1.16's
  bare ``mktemp -d`` makes it in the working directory), printed once the
  step has ended;
- the step runs in the background and is waited for, so an interrupt or
  timeout reaching root's shell (the pty's ^C) kills the step rather than
  leaving it running, stopped or blocked, to finish later. The trap is set
  before the step starts. It kills ``su``'s own process group (its PID:
  ``setsid`` runs in place, never as a group leader in a shell without job
  control) and, found first through ``/proc``, the process group of each
  child of ``su``'s: util-linux and shadow ``su`` run the account's shell in
  a child that calls ``setsid()`` itself, so it leads a group of its own;
- a watchdog kills the step the same way once ``$3`` seconds have passed,
  and root's shell, waiting on it, then ends as usual. The ^C reaches root's
  shell only through the elevation: util-linux ``su -c`` runs it in a
  session of its own and passes on a signal to its child alone, which may
  be a shell between ``su`` and this one; a dropped connection hangs up no
  terminal of root's; and BusyBox 1.21's ``ash`` can lose a trapped signal
  that lands while it waits. The watchdog relies on none of them: it signals
  no shell. otto's own bound on the command (:func:`_watchdog_s`) ends
  first. Root's shell kills the watchdog, and its ``sleep``, when the step
  ends.

The exit status is the step's own: 130 when an interrupt killed it, 137
when the watchdog did."""

_WATCHDOG_GRACE_S = 30
"""Seconds :data:`_DETACHED_AS`'s watchdog waits past otto's own bound on the step."""


def _watchdog_s(timeout: float) -> int:
    """:data:`_DETACHED_AS`'s ``$3`` for a step otto bounds at *timeout* seconds (``0``: none)."""
    if math.isinf(timeout):
        return 0
    return math.ceil(timeout) + _WATCHDOG_GRACE_S


def _failure(ran: CommandResult) -> str:
    return ran.output.strip() or f"exited {ran.retcode}"


def _refuse_split_accounts(host: "UnixHost") -> None:
    """Refuse a host whose uploads would run as another account than its commands."""
    connections = host._connections  # noqa: SLF001 — intra-package: the host's own creds
    login = connections.login_target
    protocol = connection_protocol(host.transfer) or host.term
    cred = connections.transport_cred_for(protocol=protocol)
    uploads_as = cred.login if cred is not None else ""
    if not login or uploads_as != login:
        raise StagingRefusedError(
            f"{host.name}: an elevated transfer stages files as the login, but its commands "
            f"run as {login!r} while {host.transfer} uploads as {uploads_as!r}"
        )


async def _trusted_tmp_uid(host: "UnixHost") -> int:
    """Refuse an untrusted ``/tmp``, or split upload accounts; return the login's UID."""
    from .docker_host import (  # function-local: off the host import path
        _shared_tmp_problem,
        probe_ownership,
    )

    _refuse_split_accounts(host)
    tmp = Path(_ROOT_DIR_PREFIX).parent
    probe = await probe_ownership(host, [tmp])
    shared = _shared_tmp_problem(probe, tmp)
    if shared is not None:
        raise StagingRefusedError(
            f"{host.name}: {tmp} {shared}, so another account could replace the staging "
            f"directory root moves files through; otto stages nothing there"
        )
    return probe.uid


_MAKE_ROOT_DIR = (
    "umask 077; "
    'mkdir -- "$1" || exit; '
    'if chmod 0700 -- "$1" && [ -z "$(ls -A "$1")" ] '
    '&& mkdir -- "$1/in" && mkdir -- "$1/hold" && mkdir -- "$1/new" '
    '&& chmod 0700 -- "$1/in" "$1/hold" "$1/new" && chown -h "$2" -- "$1/in" '
    '&& chmod 0711 -- "$1"; then exit 0; fi; '
    'rmdir -- "$1/in" "$1/hold" "$1/new" "$1" 2>/dev/null; '
    'echo "$1: could not be made private to root, so nothing is staged in it" >&2; exit 1'
)
"""Make root's directory ``$1`` (0711): ``in`` (0700, owned by UID ``$2``), ``hold`` and ``new``.

``mkdir`` without ``-p``: a path already there is refused, never reused.
Private from the first moment, on every ``mkdir``: under ``umask 077``, and
with no ``-m`` (BusyBox creates with ``0777 & ~umask`` and applies ``-m``
only afterwards, issue #1777). The ``chmod 0700`` then also sets the ACL
mask, which a default ACL on ``/tmp`` would otherwise leave open, and
anything another account wrote into ``$1`` before it refuses the directory
(``ls -A``). The layout is built while ``$1`` is 0700 and opened for
traversal (0711) last. A half-made directory is taken apart with ``rmdir``
only, never a recursive ``rm``: what another account put there stays, in a
directory only root can enter."""

_EMPTY_DIR = f'cd -- "$1" 2>/dev/null || exit 0; rm -rf -- {dir_entries(".")}; exit 0'
"""Remove everything in ``$1``, run as the directory's own owner: their permissions, not root's."""

_LS_FIELDS = 'fields() { set -f; set -- $(ls -ldn "$1"); set +f; echo "$2 $3"; }; '
"""``fields PATH`` prints PATH's link count and owning UID, from ``ls -ldn``: never followed.

``ls`` is in every userland otto drives; ``find -user``/``-links`` and
``stat`` are BusyBox build options (issue #1783). Both fields come before
the name, so no name can shift them, and globbing is off while they are
split."""

_IS_ROOTS_DIR = (
    _LS_FIELDS + 'roots_dir() { [ -d "$1" ] && [ ! -L "$1" ] || return 1; '
    'set -- $(fields "$1"); [ "$2" = 0 ]; }; '
)
"""``roots_dir PATH``: true only for a directory (not a link to one) owned by UID 0."""

_REMOVE_ROOT_DIR = (
    _IS_ROOTS_DIR + '[ -e "$1" ] || [ -L "$1" ] || exit 0; '
    'roots_dir "$1" || { echo "$1 is not a directory owned by root, so it was left as it is" >&2; '
    "exit 1; }; "
    'chown -h 0:0 -- "$1/in" 2>/dev/null; chmod 0700 -- "$1/in" 2>/dev/null; '
    "left=; "
    f"unlink_all() {{ for e in {_ENTRIES_OF_1}; do "
    '[ -e "$e" ] || [ -L "$e" ] || continue; '
    'if [ -d "$e" ] && [ ! -L "$e" ]; then left="$left $e"; else rm -f -- "$e"; fi; '
    "done; }; "
    'for d in in hold new; do unlink_all "$1/$d"; rmdir -- "$1/$d" 2>/dev/null; done; '
    'rmdir -- "$1" && exit 0; '
    'echo "left behind:${left:- (unknown)}" >&2; exit 1'
)
"""Remove root's directory ``$1`` as root, never recursing into anything another account made.

Touches nothing unless ``$1`` is a directory root owns, and says so (a
failure the caller warns about) when it is there but is not. The inbox is taken
back first (root's, 0700), so its owner can change nothing in it from then
on; each remaining entry is unlinked, a symbolic link as itself, and a
directory someone else made is left in place and named rather than
walked: a recursive ``rm`` as root could be steered out of the tree by its
owner (BusyBox's walks by path)."""


def _new_root_dir() -> Path:
    """Name a fresh root directory: a random name no other account can predict."""
    return Path(f"{_ROOT_DIR_PREFIX}{uuid.uuid4().hex}")


async def _make_root_dir(host: "UnixHost", how: str, root_dir: Path, *, inbox_owner: int) -> None:
    """Create *root_dir* as root, with an inbox only *inbox_owner* (a UID) can write.

    Root's chown, chmod, rename, copy and move name only paths inside it, so
    no other account can swap what they reach.

    Returns only once the directory is made: its caller removes it only
    then. A directory this call did not make (one another account planted at
    the name first, so ``mkdir`` failed) is never cleaned up: emptying its
    inbox would act on whatever that account put there, as the inbox's owner,
    who is root for ``get --user root``. A call interrupted while the
    directory is being made leaves it in place, empty.

    Raises:
        ~otto.host.errors.StagingRefusedError: the directory was not made.
    """
    made = await run_elevated(
        host,
        how,
        f"sh -c {shlex.quote(_MAKE_ROOT_DIR)} sh {path_operand(root_dir)} {inbox_owner}",
    )
    if not made.status.is_ok:
        raise StagingRefusedError(
            f"{host.name}: creating root's private directory {root_dir} failed: {_failure(made)}"
        )


async def _remove_root_dir(
    host: "UnixHost", how: str, root_dir: Path, *, inbox_owner: str | None
) -> None:
    """Remove *root_dir*, held through an interrupt: a ``get``'s copies must not stay.

    The inbox is emptied first as its owner (*inbox_owner*, ``None`` for the
    login), then root removes what is left without recursing
    (``_REMOVE_ROOT_DIR``). Only for a directory :func:`_make_root_dir`
    made: the inbox step acts on what is in it as the inbox's owner. A
    directory that cannot be removed is a warning, naming what is left.
    """
    from ..lifecycle import compensate  # function-local: off the host import path

    inbox = f"sh -c {shlex.quote(_EMPTY_DIR)} sh {path_operand(root_dir / _INBOX)}"
    remove = f"sh -c {shlex.quote(_REMOVE_ROOT_DIR)} sh {path_operand(root_dir)}"

    async def cleanup() -> None:
        # Two steps, each guarded on its own: an inbox that could not be
        # emptied (a refused su password, say) still has root's removal
        # attempted, so a get's copies in hold/ do not stay.
        with teardown_step(host.name, "staging inbox emptying"):
            if inbox_owner is None:
                await exec_own(host, inbox)
            else:
                await run_as(host, how, inbox_owner, inbox)
        with teardown_step(host.name, "root staging-dir removal"):
            removed = await run_elevated(host, how, remove)
            if not removed.status.is_ok:
                logger.warning(
                    f"{host.name}: root's staging directory {root_dir} was not removed: "
                    f"{_failure(removed)}"
                )

    await compensate(cleanup(), what=f"{host.name}: removing {root_dir}")


def _flip_landed(per_file: "dict[Path, Result]", why: Callable[[Path], str]) -> None:
    """Turn every still-``Success`` entry into an ``Error`` saying *why* (per file)."""
    for f, r in per_file.items():
        if r.status is Status.Success:
            per_file[f] = Result(status=Status.Error, msg=why(f))


def _held(per_file: "dict[Path, Result]") -> list[Path]:
    """Return the path of every entry still ``Success`` (each one's ``value``)."""
    return [r.value for r in per_file.values() if r.status is Status.Success]


def _same_names(files: list[Path], dest_dir: Path, verb: str) -> "dict[Path, Result]":
    """Return an error for each of *files* whose name an earlier one already has."""
    first: dict[str, Path] = {}
    clashes: dict[Path, Result] = {}
    for f in files:
        if f.name in first:
            clashes[f] = Result(
                status=Status.Error,
                msg=f"{f}: has the same name as {first[f.name]}, and both would land at "
                f"{dest_dir / f.name}; {verb} them in separate calls",
            )
        else:
            first[f.name] = f
    return clashes


async def _take(host: "UnixHost", how: str, root_dir: Path, name: str) -> CommandResult:
    """Rename the inbox's *name* into ``hold``, keeping a regular file with one link only."""
    return await run_elevated(
        host,
        how,
        f"sh -c {shlex.quote(_TAKE_OWN_FILE)} sh "
        f"{path_operand(root_dir / _INBOX / name)} {path_operand(root_dir / _HOLD / name)}",
    )


async def _hand_over(
    host: "UnixHost", how: str, root_dir: Path, held: list[Path], owner: str
) -> CommandResult:
    """Make each *held* file *owner*'s (a UID, or ``uid:gid``), mode 0600; then open ``hold``.

    Mode first, so a file is never another account's with a mode that lets
    others read it; ``hold`` is opened for traversal (0711) only once every
    file in it is handed over.
    """
    ops = " ".join(path_operand(p) for p in held)
    handed = await run_elevated(host, how, f"chmod 600 -- {ops}")
    if handed.status.is_ok:
        handed = await run_elevated(host, how, f"chown -h {owner} -- {ops}")
    if handed.status.is_ok:
        handed = await run_elevated(host, how, f"chmod 0711 -- {path_operand(root_dir / _HOLD)}")
    return handed


async def put(
    host: "UnixHost",
    files: list[Path],
    dest_dir: Path,
    *,
    user: str,
    mode: "int | str | None",
    show_progress: bool,
    concurrent: bool,
) -> Result:
    """Upload *files* as the login, then land them in *dest_dir* as *user*, elevated.

    *dest_dir* is absolute (the caller resolved it against *user*'s home).
    """
    check = parse_file_mode(value=mode)
    if not check.is_ok:
        return aggregate_transfer(
            per_file={f: Result(status=Status.Error, msg=check.msg) for f in files}
        )
    resolved_mode: int | None = check.value  # ty: ignore[unsound-assignment] — Result.value is Any by design
    per_file = _same_names(files, dest_dir, "upload")
    sending = [f for f in files if f not in per_file]
    how = await transfer_elevation(host)
    who = await account(host, user)
    login_uid = await _trusted_tmp_uid(host)
    root_dir = _new_root_dir()
    made = False
    try:
        await _make_root_dir(host, how, root_dir, inbox_owner=login_uid)
        made = True
        staged = await host.put(
            sending, root_dir / _INBOX, show_progress=show_progress, concurrent=concurrent
        )
        entries = staged.value if isinstance(staged.value, dict) else {}
        for f in sending:
            entry = entries.get(f, Result(status=Status.Error, msg=staged.msg or "staging failed"))
            if entry.status is not Status.Success:
                per_file[f] = entry
                continue
            # A rename, so nothing is read; only a regular file with no other
            # link is kept, so a link put in the inbox reaches nothing root
            # changes next.
            taken = await _take(host, how, root_dir, f.name)
            per_file[f] = (
                Result(status=Status.Success, value=root_dir / _HOLD / f.name)
                if taken.status.is_ok
                else Result(
                    status=Status.Error,
                    msg=f"{f}: uploaded, but root did not take it from the staging "
                    f"directory, so it was not moved into {dest_dir}: {_failure(taken)}",
                )
            )
        if is_root(user):
            await _land_as_root(
                host, how, per_file, root_dir, dest_dir, who=who, mode=resolved_mode
            )
        else:
            await _land_as_user(
                host, how, per_file, root_dir, dest_dir, user=user, who=who, mode=resolved_mode
            )
        return aggregate_transfer(per_file={f: per_file[f] for f in files})
    finally:
        if made:
            await _remove_root_dir(host, how, root_dir, inbox_owner=None)


async def _land_as_root(
    host: "UnixHost",
    how: str,
    per_file: "dict[Path, Result]",
    root_dir: Path,
    dest_dir: Path,
    *,
    who: Account,
    mode: int | None,
) -> None:
    """Copy each held file to a fresh root file, own it, mode it, then move it into *dest_dir*.

    The fresh copy is a file the login never had a handle on: a descriptor it
    kept open on its upload, or a link it made to it, reaches only the old
    file, which is removed.

    The landing is ``mv -T``, onto the destination name and never into a
    directory there, so first root asks whether this host's ``mv`` has
    ``-T`` (BusyBox before 1.33 does not), in its own empty ``new``; without
    it nothing is copied or moved, and each file says why.
    """
    if _held(per_file):
        probe = await run_elevated(
            host, how, f"sh -c {shlex.quote(_MV_T_PROBE)} sh {path_operand(root_dir / _NEW)}"
        )
        if not probe.status.is_ok and probe.retcode == _PROBE_FILE_NOT_MADE:
            _flip_landed(
                per_file,
                lambda f: (
                    f"{f}: uploaded, but root could not make a file in its own staging "
                    f"directory ({_failure(probe)}), so it was not moved into {dest_dir}"
                ),
            )
        elif not probe.status.is_ok:
            _flip_landed(
                per_file,
                lambda f: (
                    f"{f}: uploaded, but this host's mv has no -T (BusyBox before 1.33), "
                    f"which --user root needs to land a file onto its name rather than into "
                    f"a directory there, so it was not moved into {dest_dir}"
                ),
            )
    for f, r in list(per_file.items()):
        if r.status is not Status.Success:
            continue
        fresh = root_dir / _NEW / f.name
        copied = await run_elevated(
            host,
            how,
            f"sh -c {shlex.quote(_FRESH_COPY)} sh {path_operand(r.value)} {path_operand(fresh)}",
            timeout=_UNBOUNDED,
        )
        per_file[f] = (
            Result(status=Status.Success, value=fresh)
            if copied.status.is_ok
            else Result(
                status=Status.Error,
                msg=f"{f}: uploaded, but copying it to a file of root's failed, so it was "
                f"not moved into {dest_dir}: {_failure(copied)}",
            )
        )
    # Owner, then mode, in root's own directory: a chown clears setuid/setgid
    # on most filesystems, so the mode set last is the one that sticks.
    owner = f"{who.uid}:{who.gid}"
    held = _held(per_file)
    if held:
        ops = " ".join(path_operand(p) for p in held)
        chown = await run_elevated(host, how, f"chown -h {owner} -- {ops}")
        if not chown.status.is_ok:
            _flip_landed(
                per_file,
                lambda f: (
                    f"{f}: uploaded, but chown to 'root' ({owner}) failed, so it was "
                    f"not moved into {dest_dir}: {_failure(chown)}"
                ),
            )
    held = _held(per_file)
    if held and mode is not None:
        chmod = await run_elevated(host, how, chmod_command(mode=mode, paths=held))
        if not chmod.status.is_ok:
            _flip_landed(
                per_file,
                lambda f: (
                    f"{f}: uploaded, but setting mode 0o{mode:o} failed, so "
                    f"it was not moved into {dest_dir}: {_failure(chmod)}"
                ),
            )
    for f, r in list(per_file.items()):
        if r.status is not Status.Success:
            continue
        target = dest_dir / f.name
        moved = await run_elevated(
            host,
            how,
            f"mv -f -T -- {path_operand(r.value)} {path_operand(target)}",
            timeout=_UNBOUNDED,
        )
        per_file[f] = (
            Result(status=Status.Success, value=target)
            if moved.status.is_ok
            else Result(
                status=Status.Error,
                msg=f"{f}: uploaded, but moving it into {dest_dir} as root failed: "
                f"{_failure(moved)}",
            )
        )


async def _land_as_user(
    host: "UnixHost",
    how: str,
    per_file: "dict[Path, Result]",
    root_dir: Path,
    dest_dir: Path,
    *,
    user: str,
    who: Account,
    mode: int | None,
) -> None:
    """Hand each held file to *user*, who writes it into *dest_dir* and sets *mode*."""
    held = _held(per_file)
    if held:
        owner = f"{who.uid}:{who.gid}"
        handed = await _hand_over(host, how, root_dir, held, owner)
        if not handed.status.is_ok:
            _flip_landed(
                per_file,
                lambda f: (
                    f"{f}: uploaded, but handing it to {user!r} ({owner}) failed, so it "
                    f"was not written into {dest_dir}: {_failure(handed)}"
                ),
            )
    # With a mode, each file gets it in its own write, before any byte lands
    # (issue #1778): a batched chmod after the last file left the earlier
    # ones readable under the umask until then.
    script, modes = (
        (_WRITE_ONTO, "")
        if mode is None
        else (_WRITE_WITH_MODE, f" {_mode_while_written(mode):o} {mode:o}")
    )
    for f, r in list(per_file.items()):
        if r.status is not Status.Success:
            continue
        target = dest_dir / f.name
        wrote = await run_as(
            host,
            how,
            user,
            f"sh -c {shlex.quote(script)} sh {path_operand(r.value)} {path_operand(target)}{modes}",
            timeout=_bound_for(_local_size(f)),
        )
        if wrote.status.is_ok:
            per_file[f] = Result(status=Status.Success, value=target)
        elif mode is not None and wrote.retcode == _MODE_NOT_SET:
            per_file[f] = Result(
                status=Status.Error,
                msg=f"{f}: written into {dest_dir} as {user!r}, but setting mode "
                f"0o{mode:o} failed: {_failure(wrote)}",
            )
        else:
            per_file[f] = Result(
                status=Status.Error,
                msg=f"{f}: uploaded, but writing it into {dest_dir} as {user!r} failed: "
                f"{_failure(wrote)}",
            )


async def get(
    host: "UnixHost",
    files: list[Path],
    dest_dir: Path,
    *,
    user: str,
    who: Account,
    show_progress: bool,
    concurrent: bool,
) -> Result:
    """Copy *files* (absolute) as *user* into root's directory, hand them to the login, fetch them.

    *user* (*who*) reads each source with their own permissions, into an
    inbox only they can write, under ``umask 077`` and then ``chmod 600``.
    Root takes each copy out of the inbox into ``hold`` and gives it to the
    login, mode 0600, so the login fetches it straight from there and never
    writes anywhere root then reads. The result is keyed by *files* as
    passed.
    """
    how = await transfer_elevation(host)
    login_uid = await _trusted_tmp_uid(host)
    per_file = _same_names(files, dest_dir, "fetch")
    root_dir = _new_root_dir()
    made = False
    try:
        await _make_root_dir(host, how, root_dir, inbox_owner=who.uid)
        made = True
        staged: list[Path] = []
        # Bounded for root too: a source root reads can sit under another
        # account's directory, which can swap a FIFO in after the check.
        sizes = await _sizes(host, how, root_dir, [f for f in files if f not in per_file])
        for f in files:
            if f in per_file:
                continue
            ran = await run_as(
                host,
                how,
                user,
                f"sh -c {shlex.quote(_COPY_REGULAR)} sh "
                f"{path_operand(f)} {path_operand(root_dir / _INBOX / f.name)}",
                timeout=_bound_for(sizes.get(f)),
            )
            if not ran.status.is_ok:
                per_file[f] = Result(
                    status=Status.Error,
                    msg=f"{f}: copying it as {user!r} failed: {_failure(ran)}",
                )
                continue
            taken = await _take(host, how, root_dir, f.name)
            if taken.status.is_ok:
                staged.append(root_dir / _HOLD / f.name)
            else:
                per_file[f] = Result(
                    status=Status.Error,
                    msg=f"{f}: copied as {user!r}, but root did not take the copy: "
                    f"{_failure(taken)}",
                )
        if staged:
            # The copy keeps the source's mode, which may deny even its owner
            # (a 0000 /etc/shadow): the login must be able to read its copy.
            handed = await _hand_over(host, how, root_dir, staged, str(login_uid))
            if not handed.status.is_ok:
                for f in files:
                    per_file.setdefault(
                        f,
                        Result(
                            status=Status.Error,
                            msg=f"{f}: copied, but handing it to the login "
                            f"(UID {login_uid}) failed: {_failure(handed)}",
                        ),
                    )
                staged = []
        if staged:
            fetched = await host.get(
                staged, dest_dir, show_progress=show_progress, concurrent=concurrent
            )
            by_copy = fetched.value if isinstance(fetched.value, dict) else {}
            fallback = Result(status=fetched.status, msg=fetched.msg)
            for f in files:
                if f not in per_file:
                    per_file[f] = by_copy.get(root_dir / _HOLD / f.name, fallback)
        return aggregate_transfer(per_file={f: per_file[f] for f in files})
    finally:
        if made:
            await _remove_root_dir(host, how, root_dir, inbox_owner=user)


_TAKE_OWN_FILE = (
    _LS_FIELDS + 'mv -f -- "$1" "$2" || exit; '
    'if [ -f "$2" ] && [ ! -L "$2" ]; then set -- "$1" "$2" $(fields "$2"); '
    '[ "$3" = 1 ] && exit 0; fi; '
    'echo "$1 is not a regular file with one link" >&2; '
    '[ -d "$2" ] && [ ! -L "$2" ] || rm -f -- "$2"; exit 3'
)
"""Rename ``$1`` (in the inbox) to ``$2`` (in ``hold``), keeping it only as a regular file.

``$2`` is a fresh name in root's own ``hold``, so a plain ``mv`` renames
onto it (no ``mv -T``, which BusyBox has only from 1.33). The rename moves
a symbolic link itself, never what it names; ``[ ! -L ]`` and a link count
of 1 refuse a symbolic link and a hard link to some other file. A refused
entry is never renamed back: the inbox's owner could by then have put a
link to a directory at that name, and root's ``mv`` would land in it. It is
unlinked where it is instead, or, a directory, left for
:data:`_REMOVE_ROOT_DIR` to name."""

_MV_T_PROBE = (
    ': > "$1/a" || exit 2; mv -f -T -- "$1/a" "$1/b" 2>/dev/null; r=$?; '
    'rm -f -- "$1/a" "$1/b"; [ "$r" = 0 ] || exit 1; exit 0'
)
"""Exit 0 only when ``mv -T`` renames a file in ``$1`` (root's empty ``new``), as landing needs.

Exit 1 when ``mv`` refuses ``-T``; exit 2, with the shell's own error, when
the probe's file could not even be made (a full or read-only ``/tmp``)."""

_PROBE_FILE_NOT_MADE = 2
""":data:`_MV_T_PROBE`'s exit status when its file could not be made: ``mv`` was not asked."""

_FRESH_COPY = 'cp -- "$1" "$2" || exit; exec rm -f -- "$1"'
"""Copy ``$1`` to a new file ``$2`` (both in root's directory), then remove ``$1``."""

_NOT_REGULAR = (
    'if [ -e "$2" ] && [ ! -f "$2" ]; then '
    'echo "$2 is there and is not a regular file, so nothing is written onto it" >&2; exit 3; fi; '
)
"""Refuse a destination that exists and is not a regular file: a FIFO there would block forever."""

_WRITE_ONTO = _NOT_REGULAR + 'exec cat -- "$1" > "$2"'
"""Write ``$1``'s bytes onto ``$2``, as the user: only onto a regular file or a new name.

An existing file keeps its owner and mode, as an upload onto it would. A
directory, FIFO or device at ``$2`` is refused before anything is opened
(issue #1779); one swapped in after that check is cut off by the step's
bound (:func:`_bound_for`)."""

_SIZES = (
    'avail() { set -f; set -- $(df -k "$1" 2>/dev/null | tail -n 1); set +f; '
    'if [ $# -ge 5 ]; then shift $(($# - 3)); echo "$1"; else echo -; fi; }; '
    'avail "$1"; shift; '
    'for f do s=$(ls -lnLd -- "$f" 2>/dev/null) || { echo -; continue; }; '
    'set -f; set -- $s; set +f; echo "$5"; done'
)
"""Print the KiB free on ``$1``'s filesystem, then each further argument's size in bytes.

One line each, ``-`` for one not read. The free space is ``df -k``'s
third field from the end of its last line (a long device name wraps onto a
line of its own); the size is ``ls -lnLd``'s fifth field."""


async def _sizes(
    host: "UnixHost", how: str, root_dir: Path, files: "list[Path]"
) -> "dict[Path, int | None]":
    """Each of *files*' size as a bound may count it, as root reads it, else ``None``.

    Root's view, not the named account's: the step it bounds is the
    account's, and the account cannot hold this one. A size is never more
    than the space free on *root_dir*'s filesystem, where the copy lands: a
    sparse file the account makes as large as it likes could otherwise give
    its own copy a bound of weeks, and no copy can outgrow that space.
    """
    if not files:
        return {}
    ops = " ".join(path_operand(f) for f in files)
    ran = await run_elevated(
        host, how, f"sh -c {shlex.quote(_SIZES)} sh {path_operand(root_dir)} {ops}"
    )
    lines = ran.output.split() if ran.status.is_ok else []
    if len(lines) != len(files) + 1:
        logger.warning(
            f"{host.name}: the sources' sizes could not be read "
            f"({_failure(ran)}), so each copy is bounded at "
            f"{_METADATA_TIMEOUT_S:.0f} seconds"
        )
        return dict.fromkeys(files)
    free, *each = lines
    room = int(free) * 1024 if free.isdigit() else None
    sizes: dict[Path, int | None] = {}
    for f, n in zip(files, each, strict=True):
        size = int(n) if n.isdigit() else None
        sizes[f] = size if size is None or room is None else min(size, room)
    return sizes


_MODE_NOT_SET = 4
""":data:`_WRITE_WITH_MODE`'s exit status when the bytes landed but the final ``chmod`` failed."""

_WRITE_WITH_MODE = (
    _NOT_REGULAR + "umask 077; "
    'if [ -e "$2" ]; then chmod "$3" -- "$2" || exit; fi; '
    'exec 3>"$2" || exit; chmod "$3" -- "$2" || exit; '
    'cat -- "$1" >&3 || exit; exec 3>&-; '
    f'chmod "$4" -- "$2" || exit {_MODE_NOT_SET}'
)
"""Write ``$1``'s bytes onto ``$2`` as the user, never readable beyond mode ``$4`` (issue #1778).

``$3`` is ``$4``'s owner bits plus owner write, set before any byte is
written: on an existing file before it is opened, so its old bytes are
never opened up to others either (and a file the user may write but not
chmod is refused untouched), and on a new one, made under ``umask 077``,
right after. ``$4``, the mode asked for, is set last: a write by anyone but
root clears setuid and setgid, so set earlier they would not survive it.

The file is written in place, so a reader that opened it before the put
still reads the new bytes through that descriptor: the mode guards opens,
not ones already made."""


def _mode_while_written(mode: int) -> int:
    """:data:`_WRITE_WITH_MODE`'s ``$3``: *mode*'s owner bits plus owner write, no more."""
    return (mode & 0o700) | 0o200


_COPY_REGULAR = (
    "umask 077; "
    'if [ ! -f "$1" ]; then echo "$1 is not a regular file" >&2; exit 3; fi; '
    'cp -- "$1" "$2" || exit; exec chmod 600 -- "$2"'
)
"""Copy ``$1`` to ``$2`` only when it is a regular file: no device or FIFO is read forever.

``umask 077``, then ``chmod 600`` (which also sets the ACL mask, where a
default ACL made ``umask`` moot): the copy is never readable by anyone but
its maker, whatever the source's mode."""


async def mkdir_all(host: "UnixHost", paths: list[Path], *, user: str) -> Result:
    """Create *paths* (absolute) as *user*: a recursive put's skeleton (``mkdir -p``).

    Run with *user*'s permissions, so the directories otto creates, missing
    parents included, are theirs, and one already there keeps its owner, as
    when a direct-cred user runs ``mkdir -p``.
    """
    if not paths:
        return Result(status=Status.Success)
    how = await transfer_elevation(host)
    made = await run_as(host, how, user, mkdir_p_command(paths))
    return Result(status=made.status, msg=made.output)


def walker(host: "UnixHost", user: str) -> "Callable[[Path], Awaitable[RemoteListing]]":
    """Return a tree walk that lists as *user*: a recursive get's listing of their tree."""
    from .recursive_transfer import walk_with  # function-local: off the host import path

    async def walk(path: Path) -> "RemoteListing":
        how = await transfer_elevation(host)
        return await walk_with(
            lambda script: run_as(
                host, how, user, f"sh -c {shlex.quote(script)}", timeout=DEFAULT_COMMAND_TIMEOUT
            ),
            path,
            who=user,
        )

    return walk
