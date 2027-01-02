"""
Docker container host.

A :class:`~otto.host.docker_host.DockerContainerHost` satisfies the otto
:class:`~otto.host.host.Host` protocol by
delegating most operations through a *parent* host that runs the docker
daemon. ``exec`` becomes ``parent.exec("docker exec ...")``;
``get`` / ``put`` are two-step ``docker cp`` via the parent's filesystem,
staged under the parent's private staging root, which needs a
:class:`~otto.host.unix_host.UnixHost` parent (its login names the root);
``login`` opens a PTY-backed ``docker exec -it`` over the parent's
existing SSH connection.

``run`` (and ``open_session`` / ``send`` / ``expect``) use a persistent
``docker exec -it <ctr> sh`` session multiplexed on the parent's SSH
connection — shell state (``cd``, env vars, shell vars) persists across
calls, matching :class:`~otto.host.local_host.LocalHost` and
:class:`~otto.host.unix_host.UnixHost`. ``exec`` stays stateless and concurrent-safe.

A container chooses who a command runs as with ``docker exec -u`` when a
channel opens, and otto never types ``su`` or ``sudo`` inside one. Each user
``run`` is asked for has a persistent channel of its own, opened on first use
and kept until :meth:`~otto.host.host.BaseHost.close`; ``sudo=True`` is the
root user's channel. ``as_user`` and ``switch_user`` choose which channel
(and which ``-u``) the host's calls use, typing nothing.

Persistent-shell support requires an SSH-based :class:`~otto.host.unix_host.UnixHost` parent.
Local-host parents and telnet parents are rejected at session-open time —
the per-call ``exec`` path still works against any parent that is not itself a
container (a container is a leaf); ``get`` / ``put`` need a unix host parent.
"""

import asyncio
import re
import shlex
import uuid
from collections.abc import AsyncGenerator, Callable, Collection, Mapping
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import (
    dataclass,
    field,
    replace,
)
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Any, ClassVar, Literal

from pydantic import SecretStr
from typing_extensions import final, override

from ..logger.mode import ExecLogContext, LogMode, effective_mode
from ..result import CommandResult, Result
from ..utils import Arg, Exclude, Opt, Status, cli_exposed
from .capability_grid import HostCapabilities, OptionSupport, SessionIdentity, UserSupport
from .command_frame import ExecInput
from .connections import teardown_step
from .errors import (
    ContainerNotRunningError,
    HostUnreachableError,
    MountNotFoundError,
    SessionNameInUseError,
    StagingRefusedError,
)
from .exit_status import gave_no_exit_status
from .file_ops import PosixFileOps
from .host import (
    _TERMINAL_HELP,
    CONCURRENT_HELP,
    DEFAULT_COMMAND_TIMEOUT,
    BaseHost,
    CredentialExpect,
    Host,
    ShellCommand,
    _RunIdentity,
    _terminal_choice,
    _validate_user,
    exec_own,
    is_dry_run,
    refuse_declined_fact,
    runs_stock_exec,
)
from .identity import ROOT_LOGIN
from .impair_verbs import ImpairVerbs
from .mount import Mount, mount_for, mount_for_parent, translate
from .privilege import PosixPrivilege
from .session import (
    Expect,
    HostSession,
    SessionManager,
    ShellSession,
    _DockerSshSession,
    identity_fold,
)
from .shell_quote import path_operand, shell_operand
from .terminal_mapping import SESSION_TERM
from .transfer.registry import connection_protocol

_ONE_OFF_FILTER = "--filter label=com.docker.compose.oneoff=False"
"""Leaves ``docker compose run`` one-offs out: they carry the project and service labels too."""


def stack_containers_command(
    project: str,
    *,
    all: bool = False,  # noqa: A002 -- docker's flag name
    fmt: str | None = None,
    exclude_one_offs: bool = False,
) -> str:
    """Build the ``docker ps`` command listing compose project *project*'s containers.

    Matches by the compose project label. *all* adds ``-a`` so a stopped
    container is listed too. By default it prints ids (``-q``); *fmt* is a
    ``--format`` template printed instead (docker ignores a custom format
    beside ``-q``, so the two never combine). *exclude_one_offs* leaves
    ``docker compose run`` one-offs out.
    """
    flags = ("a" if all else "") + ("" if fmt is not None else "q")
    listed = f"docker ps -{flags} " if flags else "docker ps "
    command = f"{listed}--filter label=com.docker.compose.project={shlex.quote(project)}"
    if exclude_one_offs:
        command += f" {_ONE_OFF_FILTER}"
    if fmt is not None:
        command += f" --format {shlex.quote(fmt)}"
    return command


def compose_container_probe(
    project: str,
    service: str,
    *,
    all: bool = False,  # noqa: A002 -- docker's flag name
) -> str:
    """Build the ``docker ps`` command that finds one compose service's container id.

    :func:`stack_containers_command`, narrowed by the service label.
    ``oneoff=False`` keeps a ``docker compose run`` one-off, which carries the
    same two labels, from being taken for the service's container. *all* adds
    ``-a`` so a stopped container is found too.
    """
    return (
        f"{stack_containers_command(project, all=all)} "
        f"--filter label=com.docker.compose.service={shlex.quote(service)} "
        f"{_ONE_OFF_FILTER}"
    )


def service_containers_command(services: "Collection[tuple[str, str]]") -> str:
    """Build the ``docker ps`` command that finds the running containers of compose *services*.

    Each is its compose project and its name. For one service this is
    :func:`compose_container_probe`. For several it is one listing of all that compose
    runs, and the caller picks its own by their labels. One-offs are left out of either.
    """
    if len(services) == 1:
        [(project, service)] = services
        return compose_container_probe(project, service)
    return f"docker ps -q --filter label=com.docker.compose.project {_ONE_OFF_FILTER}"


def _caller_pairs(
    expects: "list[Expect | CredentialExpect] | None", host: str
) -> "list[Expect] | None":
    """Return *expects* as the caller's own pairs, refusing an elevation answer.

    A container's ``exec`` never builds one (its ``sudo`` is ``-u root``), and
    the parent's public ``exec`` takes caller pairs only. One arriving here
    means a new route started elevating through the container without a way
    to carry its answer, which must fail loudly rather than drop it.
    """
    if expects is None:
        return None
    pairs: list[Expect] = []
    for item in expects:
        if isinstance(item, CredentialExpect):
            raise TypeError(
                f"{host}: an elevation password answer cannot be forwarded through "
                "the parent's exec; a container elevates with `docker exec -u root`"
            )
        pairs.append(item)
    return pairs


# ---------------------------------------------------------------------------
def _host_label(host: object) -> str:
    """Name *host* in a message: its ``name``, else its type."""
    return str(getattr(host, "name", type(host).__name__))


_SCOPED_USERS: "ContextVar[Mapping[object, str]]" = ContextVar(
    "otto_container_scoped_users", default=MappingProxyType({})
)
"""The user each container's enclosing ``as_user()`` chose, keyed by the host's own scope key.

The key is an object each host makes for itself, never ``id(host)``, so a
host created where a dropped one lived cannot inherit its scope. Task-local,
so a block's choice reaches the calls the block makes (and the tasks it
starts) and no sibling task's. Immutable: each ``as_user()`` sets a new
mapping and restores the previous one on exit, so blocks nest."""


def _identity_label(identity: "str | None") -> str:
    """Name a container identity in a message: the user, or the image's ``USER``."""
    return repr(identity) if identity is not None else "the image's USER"


def _container_identity(*, verb: str, host: str, sudo: bool, user: "str | None") -> _RunIdentity:
    """Return the ``sudo`` and ``user`` a container's *verb* runs with: ``sudo`` is root.

    The one decision for ``run`` and ``exec``: on a container ``sudo=True``
    is the root user's ``docker exec -u root``, so nothing is elevated and
    the user is :data:`~otto.host.identity.ROOT_LOGIN`.

    Raises:
        NotImplementedError: *sudo* and *user* are both given: both choose
            the ``-u``.
    """
    if not sudo:
        return _RunIdentity(sudo=False, user=user)
    if user is not None:
        raise NotImplementedError(
            f"{host}: {verb}(user=..., sudo=True) — on a container both choose the user; pass one"
        ) from None
    return _RunIdentity(sudo=False, user=ROOT_LOGIN)


def _refuse_a_password(host: str, verb: str, password: "str | SecretStr | None") -> None:
    """Refuse a password for a container's ``as_user``/``switch_user``: none is ever typed.

    Raises:
        ValueError: *password* is given.
    """
    if password is not None:
        raise ValueError(
            f"{host}: {verb}(password=...) — a container chooses the user with "
            f"`docker exec -u` and uses no password; leave it out"
        )


# The private docker staging root on a parent
# ---------------------------------------------------------------------------

_STAGING_ROOT_PREFIX = "/tmp/otto-docker-"  # noqa: S108 — deliberate staging path

_TRANSFER_STAGING = ".transfer"
"""The directory under the staging root that holds each container transfer's files.

A leading dot, which no compose project name can start with
(``[a-z0-9][a-z0-9_-]*``), so a project's cleanup never removes a transfer in
flight."""

_PRIVATE_MODE = 0o700
"""The staging root's exact mode: its owner alone may list, read or write it."""

_OWNER_SEARCH = 0o100
"""The mode bit that lets a directory's owner reach what is under it."""


def staging_root(login: str) -> Path:
    """Return *login*'s private docker staging root on a parent: ``/tmp/otto-docker-<login>``.

    Pure, so a dry run can name it without contacting the parent. The one
    place the root's path is spelled: every docker file otto stages on a
    parent lives under it (build contexts and archives, compose files and
    their sidecars, the env launcher, each container transfer), and
    :func:`ensure_private_root` creates or verifies it before anything is
    written there. The root is per account, so two people who share one
    login on a parent share one root.

    Raises:
        ~otto.host.errors.StagingRefusedError: *login* is empty, or holds a
            ``/``, whitespace or a control character, so it cannot be one
            path segment.
    """
    if not login or "/" in login or any(c.isspace() or not c.isprintable() for c in login):
        raise StagingRefusedError(
            f"the login {login!r} cannot name a docker staging directory: it must be "
            "non-empty, with no '/', whitespace or control character"
        )
    return Path(f"{_STAGING_ROOT_PREFIX}{login}")


def parent_staging_root(parent: "Host") -> Path:
    """Return the private docker staging root of *parent*'s login, without contacting it.

    The login is the account the parent's commands run as, read from its
    creds. Commands and uploads must run as that one account: the root is
    mode 0700, so a file uploaded as one account into a root another account
    created could be neither written nor read back. A parent reached through
    a login proxy (or with a per-protocol cred for its uploads) is therefore
    refused, naming both accounts.

    Raises:
        ~otto.host.errors.StagingRefusedError: *parent* is not a unix host,
            no cred names its command account, its commands and its
            connection or uploads would run as different accounts, or the
            login cannot name a directory (:func:`staging_root`).
    """
    # Function-scope: unix_host is the heavier module, and only a staging caller needs it.
    from .unix_host import UnixHost

    if not isinstance(parent, UnixHost):
        raise StagingRefusedError(
            f"{parent.id}: docker files are staged only on a unix host parent, whose "
            f"login names its private staging root; this parent is a {type(parent).__name__}"
        )
    connections = parent._connections  # noqa: SLF001 — intra-package: the parent's own creds
    session = connections.login_target
    if not session:
        raise StagingRefusedError(
            f"{parent.id}: no cred names the account its commands run as, so its "
            f"private docker staging root has no name; declare one in its creds"
        )
    # A backend with no connection of its own uploads through the session,
    # whose connection authenticates as the term's cred.
    upload_protocol = connection_protocol(parent.transfer) or parent.term
    for protocol, role in [(parent.term, "it logs in"), (upload_protocol, "it uploads")]:
        cred = connections.transport_cred_for(protocol=protocol)
        login = cred.login if cred is not None else ""
        if login != session:
            raise StagingRefusedError(
                f"{parent.id}: docker staging needs commands and uploads to run as one "
                f"account, but its commands run as {session!r} while {role} as "
                f"{login!r}. Declare {session!r}, the account that runs docker, as a "
                f"direct cred on {parent.id}, with no login proxy."
            )
    return staging_root(session)


@dataclass(frozen=True)
class PathOwnership:
    """One path's type, owner and permission bits, as the parent reported them."""

    kind: str
    """``directory``, ``regular file``, ``symbolic link``, or another file type's name."""

    uid: int
    """The owner's numeric UID."""

    mode: int
    """The permission bits, the setuid, setgid and sticky bits included."""


@dataclass(frozen=True)
class OwnershipProbe:
    """What one :func:`probe_ownership` read: the session's UID and each path's ownership."""

    uid: int
    """The numeric UID the parent's command session runs as."""

    paths: "dict[Path, PathOwnership | None]"
    """Each readable path's ownership; ``None`` for a path that is not there."""

    unreadable: "list[Path]"
    """Paths that are there, or may be, but whose type, owner and mode could not be read.

    Unknown is never read as absent: an unsearchable parent directory hides a
    path exactly as a missing one would, so only a searchable parent that
    lacks the path makes it missing."""

    def missing(self, path: Path) -> bool:
        """Return whether *path* reads as absent (not merely unreadable).

        A path whose parent directory is itself invisible (behind a
        directory the session cannot search) reads absent too, so a caller
        takes a path for absent only after trusting every directory above it
        (:func:`~otto.docker.staging.trusted_legacy_staging`).
        """
        return path not in self.unreadable and self.paths.get(path) is None

    def owned_directory_problem(self, path: Path) -> "str | None":
        """Return why *path* is not a directory this session owns, or ``None`` when it is.

        The same judgement as :meth:`problem` without the mode: its type and
        owner could be read, it is there, it is a directory (a symbolic link
        never is), and the session's UID owns it.
        """
        found = self._owned(path, "directory")
        return found if isinstance(found, str) else None

    def _owned(self, path: Path, kind: str) -> "str | PathOwnership":
        """Return *path*'s ownership when it is a present *kind* this session owns, else why not."""
        if path in self.unreadable:
            return "its type, owner and mode cannot be read"
        found = self.paths.get(path)
        if found is None:
            return "it does not exist"
        if found.kind != kind:
            return f"it is a {found.kind}, not a {kind}"
        if found.uid != self.uid:
            return f"it is owned by UID {found.uid}, not by this session's UID {self.uid}"
        return found

    def problem(self, path: Path, *, kind: str, private: bool) -> "str | None":
        """Return why *path* cannot be trusted, or ``None`` when it can.

        Trusted means its type, owner and mode could be read, it is there, it
        is a *kind* (a symbolic link never is), the session's UID owns it, and
        its mode is exactly 0700 when *private*, otherwise writable by neither
        group nor others and, for a directory, searchable by its owner (an
        unsearchable directory hides what is under it, so nothing below it
        could be read).
        """
        found = self._owned(path, kind)
        if isinstance(found, str):
            return found
        if private and found.mode != _PRIVATE_MODE:
            return f"its mode is {found.mode:04o}, not {_PRIVATE_MODE:04o}"
        if not private and found.mode & 0o022:
            return f"its mode {found.mode:04o} lets group or others write to it"
        if kind == "directory" and not found.mode & _OWNER_SEARCH:
            return f"its mode {found.mode:04o} does not let its owner search it"
        return None


# One line per path. A path that is there (a dangling link included) is read
# by `stat -c`, or by `ls -ldn` where `stat` is missing or refuses `-c` (it is
# optional in a BusyBox build); neither follows a symbolic link, so a link
# reports itself. `missing` only when the parent directory can be searched and
# lacks the path, or is itself absent; an unsearchable parent, or a path
# neither tool can read, is `unreadable`, never `missing`.
_OWNERSHIP_OF_P = (
    'd="${p%/*}/"; '
    'if [ -e "$p" ] || [ -L "$p" ]; then '
    'stat -c \'%F %u %a\' "$p" 2>/dev/null || ls -ldn "$p" 2>/dev/null || echo unreadable; '
    'elif [ -d "$d" ] && [ -x "$d" ]; then echo missing; '
    'elif [ -e "$d" ]; then echo unreadable; '
    "else echo missing; fi"
)
_STAT_ANSWER = re.compile(r"(?P<kind>[a-z][a-z ]*?) (?P<uid>\d+) (?P<mode>[0-7]{1,4})")
_LS_ANSWER = re.compile(r"(?P<type>[-bcdlps])(?P<perms>[-rwxsStT]{9})\S*\s+\d+\s+(?P<uid>\d+)\s")
_LS_KIND = {
    "-": "regular file",
    "d": "directory",
    "l": "symbolic link",
    "b": "block special file",
    "c": "character special file",
    "p": "fifo",
    "s": "socket",
}
_LS_SPECIAL_BITS = [(2, "sS", 0o4000), (5, "sS", 0o2000), (8, "tT", 0o1000)]


def _ownership_command(paths: "list[Path]", create: "Path | None") -> str:
    """Build :func:`probe_ownership`'s command: an optional create, the UID, a line per path."""
    made = f"mkdir -m {_PRIVATE_MODE:04o} {path_operand(create)} 2>/dev/null; " if create else ""
    operands = " ".join(path_operand(p) for p in paths)
    return f"{made}id -u; for p in {operands}; do {_OWNERSHIP_OF_P}; done"


def _read_ownership_line(line: str) -> "PathOwnership | None":
    """Read one ``stat -c '%F %u %a'`` or ``ls -ldn`` line, or ``None`` if it is neither."""
    stat_form = _STAT_ANSWER.fullmatch(line)
    if stat_form is not None:
        kind = stat_form["kind"]
        return PathOwnership(
            kind="regular file" if kind == "regular empty file" else kind,
            uid=int(stat_form["uid"]),
            mode=int(stat_form["mode"], 8),
        )
    ls_form = _LS_ANSWER.match(line)
    if ls_form is None:
        return None
    perms = ls_form["perms"]
    # r, w, x and the lowercase s/t (special bit AND execute) grant the bit at
    # their position; '-' and the uppercase S/T (special bit only) do not.
    mode = sum(1 << (8 - i) for i, mark in enumerate(perms) if mark not in "-ST")
    mode |= sum(bit for i, marks, bit in _LS_SPECIAL_BITS if perms[i] in marks)
    return PathOwnership(kind=_LS_KIND[ls_form["type"]], uid=int(ls_form["uid"]), mode=mode)


def _read_ownership(output: str, paths: "list[Path]") -> "OwnershipProbe | None":
    """Read :func:`_ownership_command`'s answer, or ``None`` when it is not one."""
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if len(lines) != len(paths) + 1 or not lines[0].isdigit():
        return None
    found: "dict[Path, PathOwnership | None]" = {}
    unreadable: "list[Path]" = []
    for path, line in zip(paths, lines[1:], strict=True):
        if line == "missing":
            found[path] = None
            continue
        if line == "unreadable":
            unreadable.append(path)
            continue
        ownership = _read_ownership_line(line)
        if ownership is None:
            return None
        found[path] = ownership
    return OwnershipProbe(uid=int(lines[0]), paths=found, unreadable=unreadable)


async def probe_ownership(
    parent: "Host", paths: "list[Path]", *, create: "Path | None" = None
) -> OwnershipProbe:
    """Read the session's UID and each of *paths*' type, owner and mode, in one command.

    The one stat-and-trust read behind both :func:`ensure_private_root` and
    the read-back of older staging
    (:func:`~otto.docker.staging.trusted_legacy_staging`). *create*, when
    given, is first made with ``mkdir -m 0700``: atomic, its mode exact
    whatever the umask, and a no-op when the path exists, so what is read
    afterwards is the same whether this call made it or found it.

    Raises:
        ~otto.result.CommandNotRunError: this is a dry run.
        ~otto.host.errors.HostUnreachableError: the command gave no exit
            status (``gave_no_exit_status``: it
            timed out, or its session died), so there is no answer to read.
        ~otto.host.errors.StagingRefusedError: the answer is not one otto can
            read, so nothing about the paths is known.
    """
    where = ", ".join(str(p) for p in paths)
    result = await exec_own(parent, _ownership_command(paths, create))
    refuse_declined_fact(result, asked=f"probe_ownership({where})")
    if gave_no_exit_status(result):
        raise HostUnreachableError(
            f"{parent.id}: reading the type, owner and mode of {where} never completed"
        )
    probe = _read_ownership(result.output, paths)
    if probe is None:
        raise StagingRefusedError(
            f"{parent.id}: could not read the type, owner and mode of {where}; "
            f"the parent answered {result.output.strip()!r}"
        )
    return probe


def _shared_tmp_problem(probe: OwnershipProbe, tmp: Path) -> "str | None":
    """Return why *tmp* cannot hold a private root, or ``None`` when it is root-owned and sticky."""
    if tmp in probe.unreadable:
        return "cannot be read (its type, owner and mode)"
    found = probe.paths.get(tmp)
    if found is None:
        return "does not exist"
    if found.kind != "directory":
        return f"is a {found.kind}, not a directory"
    if found.uid != 0:
        return f"is owned by UID {found.uid}, not by root"
    if not found.mode & 0o1000:
        return f"does not have the sticky bit set (its mode is {found.mode:04o})"
    return None


async def ensure_private_root(parent: "Host") -> Path:
    """Create *parent*'s private docker staging root, or verify the one there, and return it.

    Runs before anything is written under the root, and before staging there
    is read back. The root (:func:`parent_staging_root`) is made with
    ``mkdir -m 0700``. Whether this call made it or found it, otto goes on
    only if ``/tmp`` is a root-owned directory with the sticky bit set (so no
    other account can rename or replace the root) and the root is a directory,
    not a symbolic link, owned by the session's UID with mode exactly 0700.
    Anything else is refused, naming the path; otto never repairs or adopts
    it. Interference by the same account or by root is out of scope.

    Raises:
        ~otto.host.errors.StagingRefusedError: the parent or its root cannot
            be trusted (see above and :func:`parent_staging_root`).
        ~otto.host.errors.HostUnreachableError: the check never completed.
        ~otto.result.CommandNotRunError: this is a dry run.
    """
    root = parent_staging_root(parent)
    tmp = root.parent
    probe = await probe_ownership(parent, [tmp, root], create=root)
    shared = _shared_tmp_problem(probe, tmp)
    if shared is not None:
        raise StagingRefusedError(
            f"{parent.id}: {tmp} {shared}, so another account could rename or replace "
            f"{root}; otto stages no docker files there"
        )
    if probe.missing(root):
        raise StagingRefusedError(
            f"{parent.id}: the docker staging root {root} could not be created"
        )
    problem = probe.problem(root, kind="directory", private=True)
    if problem is not None:
        raise StagingRefusedError(
            f"{parent.id}: the docker staging root {root} cannot be trusted: {problem}. "
            f"otto never repairs or adopts it; remove it on {parent.id} (as its owner or "
            f"as root) and run again"
        )
    return root


@final
@dataclass(slots=True, kw_only=True)
class DockerContainerHost(PosixPrivilege, PosixFileOps, ImpairVerbs, BaseHost):
    """A Docker container exposed as a first-class otto host.

    Construction is normally done by :mod:`otto.docker.compose` after a
    successful ``docker compose up``; tests instantiate it directly with a
    mocked parent.

    A container host never starts its container. One registered from the
    declared settings before its stack is up (a placeholder, its
    ``container_id`` empty) resolves the running container's id on first
    use, and raises :class:`~otto.host.errors.ContainerNotRunningError` when
    there is none; bring the stack up first (``otto docker compose up``).

    ``impair``, ``impaired``, ``impairments`` and ``repair`` work on the container's own
    network. Its :attr:`parent` runs the commands there, as root for the reads too, so the
    parent has to be marked ``netem_capable``. *interface* can be the name of a docker network
    or of an interface, and without it ``impair`` needs a container in one docker
    network. A port is the one inside the container. Nothing is kept unimpaired: a
    host that otto reaches at a port that this container publishes gets as slow
    as asked. A container that is restarted, stopped or created again has lost its
    impairments. When that happens in the body of ``impaired``, there is nothing to put
    back, and a warning says so.
    """

    capabilities = HostCapabilities(
        sudo=OptionSupport.honoured(),
        expects=OptionSupport.honoured(),
        user_refusal=None,
        run_user=UserSupport.chown,
        exec_user=UserSupport.chown,
        put_user=UserSupport.chown,
        get_user=UserSupport.ignored,
        show_progress=False,
        session_identity=SessionIdentity.bound_at_open,
        transfer=(
            "the parent host's own backend for the staging leg, then `docker cp` "
            "across the container boundary, `--concurrent` governing the "
            "staging leg"
        ),
        note=(
            "`user=` defaults to the service's declared user, and falls back to "
            "the image's own `USER` when neither is set. Each user `run` is asked "
            "for has a channel of its own (`docker exec -u`); `sudo` is `root`'s."
        ),
    )
    """What this family promises. See :class:`~otto.host.capability_grid.HostCapabilities`."""

    parent: "Host"
    """The lab host running the docker daemon. Owns auth, hop chain, and
    the SSH connection used to reach the daemon. Typed as
    :class:`~otto.host.host.Host` (the protocol) so the type-system surface stays narrow,
    but ``run`` / ``open_session`` / ``send`` / ``expect`` / ``login``
    additionally require an SSH-based :class:`~otto.host.unix_host.UnixHost` at runtime —
    they open a persistent ``docker exec`` channel on the parent's
    asyncssh connection. ``exec`` works against any parent that is not
    itself a container: a container is a leaf, and one built on another
    container is refused (``TypeError``), at construction and on any later
    assignment. File transfer needs a unix
    host parent, whose login names the staging root."""

    container_id: str
    """Docker container id or unique name. Resolved by
    :func:`otto.docker.compose.compose_up` via
    ``docker compose -p <proj> ps -q <service>``."""

    project: str
    """Owning project name (the project's settings ``name``). Combined with
    *parent* and *service* to form the host id."""

    service: str
    """Compose service name (e.g. ``api``)."""

    compose_project: str
    """The ``-p`` value passed to ``docker compose`` for this stack. Stored
    so other commands (``logs``, ``ps``, ``down``) can scope correctly."""

    name: str = field(default="", init=False)

    is_virtual: bool = field(default=True, init=False)
    """Containers are always virtual by definition."""

    # An expiry is not available on a container yet: an impair with one is refused, and
    # ``impaired`` or ``repair`` ends an impairment.
    _leaves_expiry_timers: ClassVar[bool] = False

    # Its parent, the docker host, changes its interfaces inside the container's network.
    _interfaces_changed_from_parent: ClassVar[bool] = True

    user: "str | None" = None
    """Declared default access user for this container (``users = {...}`` in
    ``[[docker.composes]]``): the identity ``exec``/``run``/``login``/``put``
    act as when the call doesn't name one. ``None`` defers to the image's
    ``USER``. Values go to docker verbatim (``root``, ``1000``, ``1000:1000``,
    ``name:group``)."""

    mounts: "list[Mount]" = field(default_factory=list, repr=False)
    """Directories this container shares with :attr:`parent`, derived from
    ``docker inspect`` when the stack came up (:mod:`otto.docker.mounts`).

    In-process state: the bring-up that filled this table filled it in ITS
    process. A placeholder registered by a later invocation has an empty one
    even while the stack is up, and nothing re-resolves it the way
    ``_ensure_running`` re-resolves a container id.

    Empty on a placeholder, and empty on a container that genuinely mounts
    nothing -- deliberately not a tri-state. No ordinary caller behaves
    differently between the two, so distinguishing them in the TYPE would
    tax every call site to serve one error path; :meth:`parent_path`'s
    refusal makes the distinction there instead, where it is wanted.
    """

    _identity_mgrs: "dict[str | None, SessionManager]" = field(
        default_factory=dict, init=False, repr=False
    )
    """One session manager per identity a channel was asked for, keyed by the
    ``docker exec -u`` value verbatim (``None``: the image's ``USER``).

    Nothing is canonicalized: ``1000``, ``app`` and ``app:grp`` are three
    keys. Every manager's sessions open as its key, so a channel never changes
    who it runs as. The default identity's manager is :attr:`_session_mgr`."""

    _switched_user: "str | None" = field(default=None, init=False, repr=False)
    """The user ``switch_user()`` made the default, or ``None`` to follow :attr:`user`.

    ``close()`` and ``rebuild_connections()`` put it back to ``None``. While
    it is ``None`` the default identity is :attr:`user` as it is NOW, so
    assigning :attr:`user` moves the default."""

    _scope_key: object = field(default_factory=object, init=False, repr=False)
    """This host's key in :data:`_SCOPED_USERS`: an object of its own, unique for its life."""

    _ensure_lock: asyncio.Lock = field(init=False, repr=False)
    """Serializes :meth:`_ensure_running` so concurrent accesses to a
    placeholder probe for it one at a time and resolve its id once."""

    @override
    def __setattr__(self, name: str, value: object) -> None:
        """Refuse a parent that is itself a container: a container is a leaf.

        The one place the rule is decided. ``parent`` is a plain field, so
        the rule sits on its every write (construction's included) rather
        than on each read: no call can then reach a container through
        another, whatever it does first.

        Raises:
            TypeError: *value* is a :class:`DockerContainerHost` being set
                as ``parent``.
        """
        if name == "parent" and isinstance(value, DockerContainerHost):
            raise TypeError(
                f"a container's parent must be the host that runs the docker daemon, "
                f"never another container: {_host_label(value)} is itself a container"
            )
        # Not ``super()``: a slots dataclass is rebuilt, which strands the
        # zero-argument form's class cell on Python before 3.14.
        object.__setattr__(self, name, value)
        if name == "user" and getattr(self, "_session_mgr", None) is not None:
            # A new declared user is the new default, unless switch_user chose one.
            self._follow_default()

    def __post_init__(self) -> None:
        parent_id = getattr(self.parent, "id", getattr(self.parent, "name", "localhost"))
        self.id = f"{parent_id}.{self.project}.{self.service}".lower()
        self.name = f"{parent_id}:{self.service}"
        self._follow_default()
        self._ensure_lock = asyncio.Lock()

    @property
    def _default_identity(self) -> "str | None":
        """The identity a call that names none runs as, outside an ``as_user()``.

        ``switch_user()``'s user, else the declared :attr:`user` as it is now.
        """
        return self._switched_user if self._switched_user is not None else self.user

    @override
    def _session_fold(self) -> "Callable[[LogMode], LogMode]":
        """Return the identity: a container's named sessions do not fold the standing mode yet.

        A container's ``run``, ``exec``, ``send`` and ``expect`` (its default
        session) fold it on the host side, as every family's do; its named
        sessions, live and declined, keep the mode they are given until the
        container conformance work decides otherwise.
        """
        return identity_fold

    def _build_session_mgr(self, identity: "str | None") -> SessionManager:
        """Build a fresh SessionManager whose every session runs as *identity*.

        The underlying transport is a ``docker exec -it [-u <identity>]``
        channel multiplexed on the parent's SSH connection; opening is lazy
        and gated on the parent being an SSH-based
        :class:`~otto.host.unix_host.UnixHost`. Its sessions report
        *identity* as their ``current_user`` (``""`` for the image's
        ``USER``), and its named sessions open as *identity* too.

        Called through :meth:`_registered_mgr`, the one place a manager is
        registered for its identity.
        """

        def _make_session() -> ShellSession:
            from .unix_host import UnixHost

            if not (isinstance(self.parent, UnixHost) and self.parent.term == "ssh"):
                term = getattr(self.parent, "term", None)
                raise NotImplementedError(
                    f"DockerContainerHost persistent shell requires an SSH-based "
                    f"UnixHost parent; got {type(self.parent).__name__}"
                    + (f" with term={term!r}" if term is not None else "")
                    + ". Use exec() with chained `&&` commands instead, or "
                    "configure an SSH-based parent."
                )
            return _DockerSshSession(
                # Through the parent's claiming accessor: the channel rides the
                # parent's SSH connection, so the parent must own this loop too.
                conn_provider=self.parent._live_connections().ssh,  # noqa: SLF001 — intra-package access to parent host's connection manager
                container_id_getter=lambda: self.container_id,
                user=identity,
                channel_refused=lambda reason: self._channel_refused(identity, reason),
            )

        return SessionManager(
            name=self.name,
            log_command=self._log_command,
            log_output=self._log_output,
            fold_log=self._session_fold(),
            session_factory=_make_session,
            creds=[],
            host_id=self.id,
            # What every session of this manager reports as its user: the
            # `-u` its channel opened with.
            login_user=identity or "",
        )

    def _registered_mgr(self, identity: "str | None") -> SessionManager:
        """Return *identity*'s manager, building and registering it if there is none."""
        mgr = self._identity_mgrs.get(identity)
        if mgr is None:
            mgr = self._build_session_mgr(identity)
            self._identity_mgrs[identity] = mgr
        return mgr

    def _follow_default(self) -> None:
        """Point :attr:`_session_mgr` at the default identity's manager."""
        self._session_mgr = self._registered_mgr(self._default_identity)

    def _identity_session_mgr(self, identity: "str | None") -> SessionManager:
        """Return the session manager whose channels run as *identity*, building it on first use.

        Claims the running loop first (:meth:`_live_session_mgr`), so a
        manager is never handed out for a loop that does not own the host;
        a claim that rebuilds the host's connections drops every other
        manager first. The default identity's manager is
        :attr:`_session_mgr` itself.
        """
        default = self._live_session_mgr()
        if identity == self._default_identity:
            return default
        mgr = self._registered_mgr(identity)
        mgr._host = self  # noqa: SLF001 — intra-package: the host's own manager, as _live_session_mgr does
        return mgr

    def _channel_refused(self, identity: "str | None", reason: str) -> HostUnreachableError:
        """Build the error for a channel the parent's sshd would not open for *identity*.

        A connection carries a bounded number of channels (OpenSSH's
        ``MaxSessions``), and each identity's persistent channel holds one
        until :meth:`close`. Nothing is closed or retried for it: the error
        names who holds channels here and how to free them.
        """
        held = [
            _identity_label(key)
            for key, mgr in self._identity_mgrs.items()
            if mgr.has_live_sessions
        ]
        holders = ", ".join(held) if held else "none"
        return HostUnreachableError(
            f"{self.name}: the parent {_host_label(self.parent)} refused a new ssh channel "
            f"for {_identity_label(identity)} ({reason}); its ssh server limits the channels "
            f"one connection holds. This container holds channels for: {holders}. Free them "
            f"with close(), or run one-off commands with exec(user=...), which holds none."
        )

    ####################
    #  Command execution
    ####################

    async def _ensure_running(self) -> None:
        """Make sure ``self.container_id`` points at a running container.

        When the host was created from declared settings (e.g. by
        :func:`register_declared_container_hosts` at lab-load time of any
        new ``otto`` invocation), ``container_id`` is initially the empty
        placeholder string. The compose-up that registered the *real*
        container id lives in another process's memory and isn't visible
        here.

        Resolve lazily: ask the parent for any container labeled with
        ``com.docker.compose.project={self.compose_project}`` and
        ``com.docker.compose.service={self.service}``. If found, cache the
        id on ``self``. If not, raise: this method never starts anything, and
        the error names the explicit ways to start it. A cached id is not
        probed again, so a container that stopped after its id was cached
        fails from the ``docker exec`` itself.

        The probe has three outcomes that fail, and each raises something
        different (``_resolve_for_use`` maps them): it answered with no id (the
        stack is not up), it ran and failed (docker itself could not answer),
        or the parent could not complete it (the transport, not the container,
        is the problem).

        The probe still asks the docker daemon, **so every caller of this
        method owes a dry run an arm above its own call**, and the list of them
        is the invariant: ``_docker_exec`` (via ``_exec_via_parent``),
        ``put`` and ``get`` return a decline, as do the base's ``_run_one``,
        ``send`` and ``open_session`` above ``_prepare_live_session``;
        ``_expect_one``'s caller (``BaseHost.expect``) raises above it;
        ``login`` announces and returns. A new caller that forgets meets the
        probe's own refusal (``refuse_declined_fact``) instead of a decline,
        but only while the id is unresolved: a cached id is not probed, so once
        it is resolved the caller's own dry-run arm is the only guard.
        This paragraph asserted the invariant before it was true:
        ``open_session`` logged ``[DRY RUN] open_session(...)`` and then called
        this method anyway, and ``login`` had no dry-run arm at all (both fixed
        2026-08-15).

        Raises:
            ~otto.host.errors.ContainerNotRunningError: the probe answered and
                no running container was found for this placeholder, or the
                probe ran on the parent and failed (the message carries
                Docker's own text).
            ~otto.host.errors.HostUnreachableError: the parent could not
                complete the probe. A transport the parent cannot open at all
                raises out of its ``exec`` and propagates unchanged.
            ~otto.result.CommandNotRunError: this is a dry run and the
                container id is not already cached (from the probe).
        """
        # Claimed before the lock: ``_ensure_lock`` is per-loop state, which
        # the rebuild a claim from another loop makes replaces.
        self._claim_loop()
        if self.container_id:
            return

        async with self._ensure_lock:
            # Double-checked: another waiter may have resolved it while we
            # were blocked on the lock.
            if self.container_id:
                return

            cid = await self._resolve_for_use()
            if not cid:
                raise ContainerNotRunningError(
                    f"Container {self.id!r} is not running: no running container was "
                    f"found for service {self.service!r} of compose project "
                    f"{self.compose_project!r}, and otto does not start containers on "
                    f"use. Bring its stack up first: from the shell, "
                    f"`otto docker compose up {self.project}` (a use-case); from Python, "
                    f"`otto.docker.deploy({self.project!r})` (a use-case) or "
                    f"`otto.docker.compose_up(...)` (a project's own compose files), for "
                    f"example in a session-scoped fixture."
                )
            self.container_id = cid

    async def is_running(self) -> bool:
        """Whether the backing container is live right now — side-effect-free.

        Like ``_ensure_running`` it never starts anything; unlike it, it
        answers rather than raising: it is the read-only liveness probe for
        paths that must not require docker at all (tunnel discovery and
        manage — a declared-but-down container trivially carries no
        processes). A placeholder whose container turns out to be running
        caches the resolved id, so subsequent ``exec`` calls skip the probe.

        Side-effect-free is not the same as dry-run-safe: it is a ``bool``
        answering a question about a device, which is exactly the shape a
        dry run has no honest value for, and ``False`` is the actionable
        fiction ("the container is down"). It therefore declines, from
        ``_resolve_container_id``. otto's own two callers no longer
        depend on that — ``otto.tunnel.discovery._device_running`` refuses
        one level above — so this is a LIBRARY-surface backstop, for a caller
        outside otto that has no funnel of its own.

        Raises:
            ~otto.result.CommandNotRunError: this is a dry run and the
                container id is not already cached.
        """
        if self.container_id:
            return True
        cid = await self._resolve_container_id(log=LogMode.QUIET)
        if cid:
            self.container_id = cid
            return True
        return False

    async def _probe_container(self, log: LogMode = LogMode.NORMAL) -> CommandResult:
        """Ask the parent for this service's running container; return its raw answer.

        A dry run's decline cannot be read as any of the probe's answers:
        :meth:`is_running` would report a container down that was never asked
        about, and ``_ensure_running`` would raise an error that says the
        same. The refusal is here rather than in each caller because the
        fabrication would be born here -- one funnel, two callers, no drift.

        Raises:
            ~otto.result.CommandNotRunError: this is a dry run, so nothing
                about this container's state was measured.
        """
        result = await exec_own(
            self.parent, compose_container_probe(self.compose_project, self.service), log=log
        )
        refuse_declined_fact(result, asked=f"is_running({self.id})")
        return result

    async def _resolve_container_id(self, log: LogMode = LogMode.NORMAL) -> str:
        """Return the running container id for this service, or ``""``.

        ``""`` is this method's whole vocabulary for "not running", and every
        probe that is not ok folds into it: :meth:`is_running` answers rather
        than raising, and tunnel discovery relies on a container whose docker
        cannot answer reading as down.

        Raises:
            ~otto.result.CommandNotRunError: this is a dry run (from the probe).
        """
        result = await self._probe_container(log)
        if result.status.is_ok and result.output.strip():
            return result.output.strip().splitlines()[0]
        return ""

    async def _resolve_for_use(self) -> str:
        """Return the running container id, ``""`` when the probe found none, or raise.

        Unlike :meth:`_resolve_container_id`, this tells the probe's failures
        apart, because each has a different remedy. What ``parent.exec``
        reports, and where each lands:

        * an ok status: the probe answered. Its first line is the id; no
          output is ``""``, and ``_ensure_running`` raises "no running
          container was found".
        * ``Status.Failed``: the command RAN and exited non-zero (the
          parent's pooled or default shell session, ``ShellSession.run_cmd``,
          on which every parent ``exec`` runs). The daemon is down, there is no
          docker binary, or there is no permission on the socket:
          :class:`~otto.host.errors.ContainerNotRunningError` carrying the
          probe, its exit and Docker's own text (stderr is merged into it).
        * ``Status.Error`` (always the status when ``timed_out`` is set): the
          command never completed, from a timeout or a session lost
          mid-command on that session: :class:`~otto.host.errors.HostUnreachableError`.
        * A transport the parent cannot open at all RAISES out of its
          ``exec`` (``OSError`` / ``ConnectionError``, the contract
          :func:`~otto.host.errors.exec_or_raise` is written against). It is
          not caught here and reaches the caller unchanged.

        Any other status that is not ok counts as a failure the command
        reported; ``Status.NotRun`` never gets this far, because the probe
        refuses it.

        Raises:
            ~otto.host.errors.ContainerNotRunningError: the probe ran and failed.
            ~otto.host.errors.HostUnreachableError: the parent could not
                complete the probe.
            ~otto.result.CommandNotRunError: this is a dry run (from the probe).
        """
        result = await self._probe_container()
        probe = compose_container_probe(self.compose_project, self.service)
        parent = self.parent.id
        if result.status is Status.Error or result.timed_out:
            raise HostUnreachableError(
                f"Container {self.id!r}: its parent {parent!r} could not complete the "
                f"probe for its running container (`{probe}`): "
                f"{result.output.strip() or result.status.name}"
            )
        if not result.status.is_ok:
            raise ContainerNotRunningError(
                f"Container {self.id!r} could not be checked: the probe for its running "
                f"container failed on parent {parent!r}. `{probe}` exited "
                f"{result.retcode} ({result.status.name}): "
                f"{result.output.strip() or '(no output)'}. otto does not start "
                f"containers on use. Check docker on {parent!r}, then bring the "
                f"stack up: from the shell, `otto docker compose up {self.project}`; "
                f"from Python, `otto.docker.deploy({self.project!r})` or "
                f"`otto.docker.compose_up(...)`."
            )
        if result.output.strip():
            return result.output.strip().splitlines()[0]
        return ""

    def _scoped_user(self) -> "str | None":
        """Return the user an enclosing ``as_user()`` on this container chose, or ``None``."""
        return _SCOPED_USERS.get().get(self._scope_key)

    def _effective_user(self, user: "str | None") -> "str | None":
        """Return the identity a call runs as: *user*, else ``as_user()``'s, else the default.

        The default is a ``switch_user()``'s user, else the declared
        :attr:`user`; ``None`` leaves ``-u`` out, so the image's ``USER``
        applies.
        """
        if user is not None:
            return user
        scoped = self._scoped_user()
        return scoped if scoped is not None else self._default_identity

    def mount_for(self, *, container_path: "str | Path") -> "Mount | None":
        """Return the mount covering *container_path*, or ``None`` if it is not shared.

        The predicate form -- use it to ASK. :meth:`parent_path` is for
        callers that have already established the path is shared.
        """
        return mount_for(mounts=self.mounts, container_path=container_path)

    def parent_path(self, container_path: "str | Path") -> Path:
        """Return where *container_path* lives on :attr:`parent`.

        Raises:
            ~otto.host.errors.MountNotFoundError: the path is not under any
                mount this container is known to have.
        """
        found = mount_for(mounts=self.mounts, container_path=container_path)
        if found is None:
            raise MountNotFoundError(self._no_mount_message(container_path, on_parent=False))
        return translate(found, container_path, to_parent=True)

    def container_path(self, *, parent_path: "str | Path") -> Path:
        """Return where a parent-side *parent_path* appears inside this container.

        Raises:
            ~otto.host.errors.MountNotFoundError: the path is not under any
                mount this container is known to have.
        """
        found = mount_for_parent(self.mounts, parent_path)
        if found is None:
            raise MountNotFoundError(self._no_mount_message(parent_path, on_parent=True))
        return translate(found, parent_path, to_parent=False)

    def _no_mount_message(self, path: "str | Path", *, on_parent: bool = False) -> str:
        """Say which of the three "no match" situations this actually is.

        An empty table reads identically whether otto never looked or the
        container really shares nothing, and the two send a reader to
        completely different places -- so the message, which is the only
        consumer that cares, branches on the one fact that separates them.

        *on_parent* selects which side of each :class:`~otto.host.mount.Mount`
        the non-empty branch names. :meth:`container_path` searches the
        PARENT-side paths (it is translating a parent path INTO the
        container), so it must list those, not the container-side paths
        :meth:`parent_path` searched -- naming the wrong side points a reader
        at directories that were never checked against *path* at all.

        The placeholder branch names TWO causes, not one. An empty
        ``container_id`` says only that no bring-up has run *in this process*:
        the table is in-memory state built by whichever invocation ran the
        compose-up, and a later ``otto`` invocation re-registers the container
        as a placeholder with an empty table even while the stack is up. A
        remedy line reading "run `otto docker compose up` first" would then instruct a
        reader to do the thing they had already done.
        """
        if self.mounts:
            key = (lambda m: m.parent_path) if on_parent else (lambda m: m.container_path)
            named = ", ".join(str(key(m)) for m in self.mounts)
            return (
                f"{self.id}: {path} is not under any of this container's shared "
                f"directories ({named})"
            )
        if not self.container_id:
            return (
                f"{self.id}: {path} cannot be translated -- no mount table has been read "
                f"for this container. Mounts are read from the daemon at bring-up and are "
                f"held in memory by the process that brought the stack up, so either the "
                f"stack is not up, or it was brought up by a different otto invocation. "
                f"Bring it up from this process (`otto docker compose up`, or deploy its use-case) "
                f"to populate the table."
            )
        return (
            f"{self.id}: {path} cannot be translated -- this container reports no shared "
            f"directories. Either its compose service declares no bind or volume mounts, "
            f"or the mount inspection at bring-up failed (a warning would have been "
            f"logged then), or this host was registered as a placeholder and had its "
            f"container id resolved lazily, so no mount inspection ran in this process."
        )

    async def _docker_exec(
        self, cmd: str, *, interactive: bool = False, user: "str | None" = None
    ) -> str:
        """Build the ``docker exec`` invocation that runs *cmd* inside the container.

        Without a terminal the container's shell joins its stderr to its
        stdout before *cmd* runs. Otherwise the command writes two pipes, the
        docker daemon copies each from its own reader, and the value arrives
        in the daemon's order rather than the written order. With a terminal
        (``-it``) the tty already carries both as one stream, and its type is
        :data:`~otto.host.terminal_mapping.SESSION_TERM`.
        """
        await self._ensure_running()
        # A terminal is the one every session gives its programs (SESSION_TERM),
        # not the TERM=xterm `-t` alone sets in the container.
        flags = "-i" if not interactive else f"-it -e TERM={SESSION_TERM}"
        u = f" -u {shlex.quote(user)}" if user is not None else ""
        body = cmd if interactive else f"exec 2>&1; {cmd}"
        return f"docker exec {flags}{u} {self.container_id} sh -c {shlex.quote(body)}"

    @override
    @cli_exposed
    async def exec(  # ty: ignore[incompatible-method-override] — no `_own`: a container's own commands reach its parent through `_exec_delegated`
        self,
        cmd: Annotated[
            "str | ShellCommand",
            Arg(
                name="COMMAND",
                help="One command, quoted as one arg; join steps with && on a POSIX shell.",
            ),
        ],
        *,
        expects: Annotated["Expect | list[Expect] | None", Exclude] = None,
        timeout: Annotated[
            float,
            Opt(help="Seconds before the command is abandoned; use inf for unbounded.", min=0.0),
        ] = DEFAULT_COMMAND_TIMEOUT,
        log: Annotated[LogMode, Exclude] = LogMode.NORMAL,
        sudo: bool = False,
        user: Annotated[
            "str | None",
            Opt(
                help="Run as this user — a direct or proxy login. Which families "
                "accept it, and how, is declared per family in `otto host` docs."
            ),
        ] = None,
        terminal: Annotated["bool | None", Opt(help=_TERMINAL_HELP)] = None,
        parse: Annotated[Any, Exclude] = None,
    ) -> CommandResult:
        """See :meth:`~otto.host.host.BaseHost.exec`.

        On a container ``sudo`` is ``docker exec -u root`` — the parent's
        ``exec`` may run on a session without a terminal, with no pty to
        answer a ``sudo -S`` prompt on, and root
        in the container is what elevation means there. ``user`` and
        ``sudo`` together refuse: both choose the ``-u``. ``run`` makes the
        same decision (its ``_sudo_identity``).

        *terminal* false is what a container's ``exec`` already is: the
        command runs under ``docker exec -i``, with no terminal in the
        container, whatever carries the wrapper on the parent. ``True`` is
        refused (``_terminal_limitation``).

        The command and its output are logged on this container, and so are
        the container's own helpers that run through ``exec`` (a chmod with
        no effective user, a recursive mkdir, a directory listing); the
        probe and the transfer steps it runs on its parent log on the parent
        (:ref:`docker-exec-logging`).

        Explicit two-argument ``super()`` — see ``_mkdir_all`` for why a
        bare ``super()`` raises on this ``@dataclass(slots=True)`` class.

        Mirrors :meth:`~otto.host.host.BaseHost.exec`'s ``@cli_exposed``
        stamp and CLI overlays exactly, so ``otto host <id> exec`` renders
        the same options on the container family (an override is a fresh
        function object; the marker does not inherit through it). See
        ``tests/unit/cli/test_dynamic_host_commands.py`` for the pin.
        """
        identity = _container_identity(verb="exec", host=self.name, sudo=sudo, user=user)
        return await super(DockerContainerHost, self).exec(
            cmd,
            expects=expects,
            timeout=timeout,
            log=log,
            user=identity.user,
            terminal=terminal,
            parse=parse,
        )

    @override
    def _terminal_limitation(
        self, terminal: bool, *, verb: Literal["run", "exec", "open_session"]
    ) -> str | None:
        """Refuse the mode each entry of a container does not have.

        A container's session is ``docker exec -it … sh`` on its parent's
        terminal, and no other kind is built. Its ``exec`` is
        ``docker exec -i``, with no terminal in the container: ``-t`` would
        run the command under a terminal no session has measured, whose
        carriage returns would reach the caller's output.
        """
        if verb == "exec":
            if not terminal:
                return None
            return "is not available for a container's exec() yet; its run() has a terminal"
        if terminal:
            return None
        return "is not available for a container's run() and open_session(); its exec() has none"

    @override
    def _refuse_exec_on_a_terminal(
        self, *, user: str | None, needs_shell: bool, sudo: bool, expects: bool
    ) -> None:
        """Refuse nothing: a container's ``exec`` is ``docker exec -i``, with no terminal.

        Its own session manager's terminal never runs an ``exec``: the
        command goes through the parent (:meth:`_run_exec`). The mode a
        container's ``exec`` refuses is ``terminal=True``
        (:meth:`_terminal_limitation`).
        """

    @override
    async def _run_exec(  # ty: ignore[incompatible-method-override] — no ``owned``, by design: BaseHost._exec_one passes it only to a _run_exec that takes it, and the parent's hop is otto's own
        self,
        *,
        cmd: str,
        timeout: float,
        log: LogMode,
        user: str | None,
        expects: "list[Expect | CredentialExpect] | None",
        exec_input: "ExecInput | None",
        plain: bool,
    ) -> CommandResult:
        """Run a single command in the container via the parent.

        Stateless and concurrent-safe: each call spawns a fresh
        ``docker exec``. ``run()`` is the stateful counterpart that
        preserves shell state across calls. The parent's own ``exec`` decides
        whether it needs a shell to honour *expects*. ``docker exec -i`` keeps stdin
        open, so the parent's pooled shell can answer a prompt across it.
        """
        return await self._exec_via_parent(cmd, timeout, log=log, user=user, expects=expects)

    def _exec_log_mode(self, log: LogMode) -> LogMode:
        """Return the most restrictive mode over this container and its parent.

        This container contributes its fold of *log*; an otto parent its own
        standing fold (its ``log`` and any suppression of it).
        """
        modes = [self._effective_log(log)]
        if isinstance(self.parent, BaseHost):
            modes.append(self.parent._effective_log(LogMode.NORMAL))  # noqa: SLF001 — the parent's own fold
        return effective_mode(*modes)

    async def _exec_via_parent(
        self,
        cmd: str,
        timeout: float,
        log: LogMode = LogMode.NORMAL,
        user: "str | None" = None,
        expects: "list[Expect | CredentialExpect] | None" = None,
    ) -> CommandResult:
        """Wrap *cmd* in ``docker exec`` and dispatch through the parent.

        Declines a dry run HERE rather than relabelling the parent's decline
        below, for three reasons that all point the same way. The parent
        returns a :class:`~otto.result.NotRunResult` whose ``output`` raises by
        contract, and ``dataclasses.replace`` reads every init field — so the
        relabel line, whose only job is cosmetic, would be where the contract
        fired. The parent's decline also names the ``docker exec`` WRAPPER, and
        a decline that names a command the caller never issued is the wrong
        error however it is delivered. And ``_docker_exec`` below calls
        ``_ensure_running``, which resolves the container on the daemon — a
        dry run must reach neither.

        Public ``exec``/``run`` short-circuit above this in ``BaseHost``, so
        today nothing arrives here under a dry run; a seam that dispatches
        to a device still answers for itself. A call without a *user* takes
        the default identity (:meth:`_effective_user`).

        *expects* forwards to the parent's own ``exec``, which answers
        prompts on its pooled shell — ``docker exec -i`` (never ``-t``) keeps
        stdin open across that hop so a response written there reaches the
        container. They are the caller's own pairs only: a container elevates
        with ``docker exec -u root`` (see :meth:`exec`), so no elevation
        password answer exists for this host to forward.

        When the parent is an otto host whose public ``exec`` is otto's own,
        it runs the wrapper through its private delegated entry with a log
        context: the command as issued and each output line live are this
        container's records, under the most restrictive mode of the two hosts
        (``_exec_log_mode``), and the parent logs only the wrapper, at DEBUG.
        Any other parent gets its public ``exec``, as before: a structural
        stand-in folds and logs as it always did, and a project override of
        ``exec`` keeps seeing every command.

        """
        if is_dry_run():
            return self._dry_run_result(cmd, log)
        pairs = _caller_pairs(expects, self.name)
        wrapped = await self._docker_exec(cmd, user=self._effective_user(user))
        if runs_stock_exec(self.parent):
            exec_log = ExecLogContext(
                command=cmd,
                mode=self._exec_log_mode(log),
                log_command=self._log_command,
                log_output=self._log_output,
            )
            result = await self.parent._exec_delegated(  # noqa: SLF001 — the delegated entry
                wrapped, exec_log=exec_log, expects=pairs, timeout=timeout
            )
        else:
            result = await exec_own(
                self.parent, wrapped, timeout=timeout, log=self._effective_log(log), expects=pairs
            )
        # Replace the wrapped command in the result so callers see what they
        # asked for, not the docker-exec wrapper. `replace` rather than a field
        # list so new CommandResult fields are carried through automatically.
        return replace(result, command=cmd)

    @override
    def _sudo_identity(self, *, sudo: bool, user: "str | None") -> _RunIdentity:
        """Return ``run``'s identity: ``sudo`` is the root user's channel, as on :meth:`exec`.

        Nothing is typed to elevate: ``run(sudo=True)``, its sequences and
        otto's own commands run on the channel opened with
        ``docker exec -u root``.

        Raises:
            NotImplementedError: *sudo* and *user* are both given.
        """
        return _container_identity(verb="run", host=self.name, sudo=sudo, user=user)

    @override
    def _run_session_mgr(self, user: "str | None") -> SessionManager:
        """Return the manager of the identity this ``run`` runs as (:meth:`_effective_user`).

        Each identity's channel opens with its own ``docker exec -u`` on
        first use and is kept, so ``run(user="a")`` then ``run(user="b")``
        holds two channels, each with its own working directory and
        environment. ``send`` and ``expect`` stay on the default identity's.
        """
        return self._identity_session_mgr(self._effective_user(user))

    @override
    def _ambient_user(self) -> "str | None":
        """Return the user an enclosing ``as_user()`` on this container chose, or ``None``.

        What lets ``exec`` inside ``async with container.as_user(X)`` run as
        ``X``, as ``run`` does there.
        """
        return self._scoped_user()

    @property
    @override
    def current_user(self) -> str:
        """The user this container's calls run as right now; ``""`` for the image's ``USER``.

        An enclosing ``as_user()``'s user, else the default identity's
        (:meth:`switch_user`'s, else the declared :attr:`user`).
        """
        scoped = self._scoped_user()
        return scoped if scoped is not None else self._live_session_mgr().current_user

    @override
    def _acting_user(self, user: "str | None") -> str:
        """Return *user*, else :attr:`current_user`: who a command runs as."""
        return user or self.current_user

    @override
    async def switch_user(
        self, *, user: str = "", password: "str | SecretStr | None" = None
    ) -> None:
        """Make *user* (default root) this container's default identity, typing nothing.

        ``run``, ``send``, ``expect``, ``exec``, ``login``, ``put`` and
        ``open_session`` that name no user then run as *user*, on its own
        channel (``docker exec -u``), until :meth:`~otto.host.host.BaseHost.close` or
        :meth:`~otto.host.host.BaseHost.rebuild_connections` puts the declared
        :attr:`user` back.
        Channels already open keep the user they opened as.

        Raises:
            ValueError: *password* is given: a container uses none.
        """
        _refuse_a_password(self.name, "switch_user", password)
        identity = user or ROOT_LOGIN
        _validate_user(identity)
        self._identity_session_mgr(identity)  # claims the loop: a rebuild there resets first
        self._make_default(identity)

    def _make_default(self, switched: "str | None") -> None:
        """Make *switched* the default identity (``None``: follow :attr:`user`)."""
        self._switched_user = switched
        self._follow_default()

    @override
    def _release_failed_session_mgr(self, mgr: SessionManager) -> None:
        """Drop *mgr* when it holds no session and is not the default's: its open failed.

        An unknown user's ``docker exec -u`` ends at once, so its manager
        never held a session; dropping it leaves nothing registered for that
        user. A manager holding any session, live or dead, is kept for
        :meth:`~otto.host.host.BaseHost.close`.
        """
        if mgr is self._session_mgr or not mgr._holds_no_session:  # noqa: SLF001 — intra-package: the host's own manager
            return
        for identity, held in list(self._identity_mgrs.items()):
            if held is mgr:
                del self._identity_mgrs[identity]

    @override
    @asynccontextmanager
    async def as_user(
        self, *, user: str = ROOT_LOGIN, password: "str | SecretStr | None" = None
    ) -> AsyncGenerator["DockerContainerHost", None]:
        """Run a block's calls on this container as *user*, typing nothing.

        Inside the block ``run`` uses *user*'s own channel, and ``exec``,
        ``login``, ``put`` and ``open_session`` pass ``-u <user>``, unless a
        call names its own user. The choice is task-local and nests: the
        previous one is back when the block exits.

        Raises:
            ValueError: *password* is given: a container uses none.
        """
        _refuse_a_password(self.name, "as_user", password)
        identity = user or ROOT_LOGIN
        _validate_user(identity)
        previous = _SCOPED_USERS.get()
        scoped = dict(previous)
        scoped[self._scope_key] = identity
        token = _SCOPED_USERS.set(MappingProxyType(scoped))
        try:
            yield self
        finally:
            try:
                _SCOPED_USERS.reset(token)
            except ValueError:
                # Left in another context than the one it was entered in
                # (a generator finalized elsewhere): put the previous one back.
                _SCOPED_USERS.set(previous)

    @override
    async def _open_session(
        self, name: str, *, user: "str | None" = None, terminal: "bool | None"
    ) -> HostSession:
        """Open *name* on the channel of the identity it runs as; see :meth:`open_session`.

        The identity is *user*, else an enclosing ``as_user()``'s, else the
        default one. A name is one session per host, whichever identity
        holds it: a name live on any of this container's channels is refused.
        """
        if user is not None:
            _validate_user(user)
        self._refuse_terminal(terminal, verb="open_session")
        identity = self._effective_user(user)
        if is_dry_run():
            return self._dry_run_session(name, user=identity)
        await self._prepare_live_session()
        mgr = self._identity_session_mgr(identity)
        self._refuse_a_name_held_elsewhere(name, mgr)
        try:
            session = await mgr.open_session(name=name, **_terminal_choice(terminal))
        except BaseException:
            self._release_failed_session_mgr(mgr)
            raise
        try:
            # Checked again: an open of the name for another identity may have
            # run while this one connected.
            self._refuse_a_name_held_elsewhere(name, mgr)
        except SessionNameInUseError:
            await session.close()
            raise
        return session

    def _refuse_a_name_held_elsewhere(self, name: str, mgr: SessionManager) -> None:
        """Refuse *name* when a live session of it is on another identity's manager.

        Raises:
            ~otto.host.errors.SessionNameInUseError: one is.
        """
        for other in self._identity_mgrs.values():
            if other is not mgr:
                other._claim_name(name)  # noqa: SLF001 — the manager's own name check

    @override
    async def _prepare_live_session(self) -> None:
        """Resolve the container before any live session arm touches it.

        The base's dry-run arm runs first, which is the whole point of the
        hook: the previous shape logged the ``[DRY RUN]`` line and then ran
        ``_ensure_running()`` anyway, so a dry run could ask the daemon for
        the container's id (and, while otto still started containers on use,
        START ONE).
        """
        await self._ensure_running()

    ####################
    #  Interactive shell
    ####################

    @override
    def _refuse_console_verb(self, verb: str) -> None:
        raise ValueError(
            f"{self.name}: {verb} applies to console hosts only (a container has no console)"
        )

    @override
    async def run_login(self, *, user: "str | None" = None, force: bool = False) -> None:
        """Open an interactive shell inside the container via the parent's SSH conn.

        ``user`` lands the shell as that identity (``docker exec -u``); when
        the call names none, an enclosing ``as_user()``'s user applies, else
        the default identity (a ``switch_user()``'s, else the declared
        per-service user), and the image's ``USER`` when none is set. ``force`` is a console
        reset, and a container has no console: it raises :exc:`ValueError`
        before anything else runs.
        """
        if force:
            self._refuse_console_verb("--force")
        # Importing here to keep this module importable without asyncssh.
        from .interact import run_ssh_login
        from .unix_host import UnixHost

        if not isinstance(self.parent, UnixHost):
            raise NotImplementedError(
                f"DockerContainerHost.login() requires an SSH-based parent host; "
                f"got parent of type {type(self.parent).__name__}."
            )
        if self.parent.term != "ssh":
            raise NotImplementedError(
                f"DockerContainerHost.login() requires parent.term == 'ssh'; "
                f"got {self.parent.term!r}. Telnet parents cannot tunnel an "
                f"interactive docker exec."
            )
        await self._ensure_running()

        conn = await self.parent._live_connections().ssh()  # noqa: SLF001 — intra-package access to parent host's connection manager
        effective = self._effective_user(user)
        u = f" -u {shlex.quote(effective)}" if effective is not None else ""
        # /bin/sh is universal in Linux containers; users can override by
        # running `docker exec` directly if they want bash.
        cmd = f"docker exec -it{u} {shlex.quote(self.container_id)} /bin/sh"
        await run_ssh_login(conn=conn, host_name=self.name, command=cmd)

    ####################
    #  File transfer
    ####################

    @staticmethod
    def _stage_dir(root: Path, container_id: str) -> Path:
        """Per-CALL staging directory on the parent filesystem, named for its container.

        Under the parent's private staging root (:func:`staging_root`), which
        :func:`ensure_private_root` verifies first. Two overlapping transfers
        to one container must not remove each other's files in ``finally``.
        Each is a direct child of one shared directory, so removing it removes
        everything the call staged: a per-container parent left one empty
        directory behind per container ever transferred to (#698), and
        removing that parent once empty raced a second transfer between its
        two ``mkdir`` steps.
        """
        return root / _TRANSFER_STAGING / f"{container_id}-{uuid.uuid4().hex}"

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
                help="chown landed files to this user inside the container "
                "(defaults to the declared service user)."
            ),
        ] = None,
        show_progress: Annotated[bool, Exclude] = True,
        recursive: Annotated[bool, Opt(short="-r", help="Recurse into directory sources.")] = False,
        concurrent: Annotated[bool, Opt(help=CONCURRENT_HELP)] = True,
    ) -> Result:
        """Upload local files into the container.

        *show_progress* governs the STAGING leg — the ``parent.put`` to the
        parent host, an ordinary transfer that renders per-file bars — and is
        forwarded there untouched; the ``docker cp`` step is opaque and has
        no progress of its own. Declared on the
        :class:`~otto.host.host.Host` protocol: without the keyword a caller
        suppressing bars for a bulk transfer through the protocol (the
        coverage fetcher does) raised ``TypeError`` on this family alone.

        Two-step: ``parent.put`` to a per-call staging dir under the parent's
        private staging root, then ``docker cp`` from there into the
        container. The root is verified first (:func:`ensure_private_root`),
        and one otto cannot trust raises
        :class:`~otto.host.errors.StagingRefusedError` before anything is
        sent. The staging dir is cleaned up
        unconditionally so a failed transfer doesn't leak. Every file whose
        staging leg succeeded is copied into the container; a file that failed
        staging keeps that verdict and its siblings still land.

        *mode* is applied with a ``chmod`` **inside the container** after the
        copies land — deliberately not by stamping the staging copy and
        trusting ``docker cp`` to preserve it, which would put undocumented
        third-party behaviour in the trust path.

        *user*, once resolved through ``_effective_user`` (falling back to
        the declared service :attr:`user` when omitted), chowns the landed
        files to that identity after they land — ``chown`` itself runs as
        root, since the image's default user may not own what ``docker cp``
        just placed. ``chown <user>`` accepts every form ``chown`` itself
        accepts, verbatim: a name, a UID, or the ``UID:GID``/``name:group``
        owner:group spelling. A chown failure never fails silently: every
        landed file flips to an error entry naming the file, the user, and
        the reason.

        Returns a :class:`~otto.result.Result` whose ``value`` maps each source
        path (as passed) to its per-file outcome, matching
        :meth:`~otto.host.host.BaseHost.put`.

        ``recursive`` transfers each directory among the sources as a tree;
        see :ref:`recursive-transfers`. *concurrent* is forwarded to the
        staging leg; the ``docker cp`` leg runs one command per file --
        see :ref:`concurrent-transfers`.
        """
        from .transfer import aggregate_transfer, chmod_command, parse_file_mode

        files = self._as_sources(src_files)
        if user is not None:
            _validate_user(user)
        if recursive:
            return await self._put_tree(
                files,
                dest_dir,
                mode=mode,
                user=user,
                show_progress=show_progress,
                concurrent=concurrent,
            )
        if is_dry_run():
            return self._dry_run_transfer("PUT", files, dest_dir, mode)
        mode_check = parse_file_mode(value=mode)
        if not mode_check.is_ok:
            return aggregate_transfer(
                per_file={f: Result(status=Status.Error, msg=mode_check.msg) for f in files}
            )
        resolved_mode: int | None = mode_check.value  # ty: ignore[unsound-assignment] — Result.value is Any by design (payload slot); retired by the Result[T] workstream
        effective = self._effective_user(user)
        await self._ensure_running()

        stage = self._stage_dir(await ensure_private_root(self.parent), self.container_id)
        # Bound before the try: nothing evaluated inside the finally may
        # raise ahead of the teardown guard and mask the body's exception.
        host_name = self.name
        try:
            mkdir = await exec_own(self.parent, f"mkdir -p {path_operand(stage)}")
            if not mkdir.status.is_ok:
                msg = f"failed to create staging dir on parent: {mkdir.output}"
                return aggregate_transfer(
                    per_file={f: Result(status=Status.Error, msg=msg) for f in files}
                )

            stage_result = await self.parent.put(
                files, stage, show_progress=show_progress, concurrent=concurrent
            )
            staged_entries = stage_result.value if isinstance(stage_result.value, dict) else {}
            per_file: dict[Path, Result] = {}
            for f in files:
                staged_entry = staged_entries.get(
                    f, Result(status=Status.Error, msg=stage_result.msg or "staging failed")
                )
                if staged_entry.status is not Status.Success:
                    # The staging leg's own verdict IS this file's entry --
                    # Error and Skipped alike; its siblings that DID stage are
                    # still copied below. Tested against Success rather than
                    # `is_ok` deliberately: `Skipped.is_ok` is True, and the
                    # one Skipped a transfer still produces (the sibling of a
                    # directory source refused by a non-recursive put) names a
                    # file whose bytes never reached the staging dir, so an
                    # `is_ok` test would docker cp a path that does not exist.
                    per_file[f] = staged_entry
                    continue
                staged = stage / f.name
                # Unbounded on purpose: this command's duration IS the
                # transfer into the container, which scales with the file's
                # size — a wall-clock bound here is meaningless (see nc.py).
                cp = await exec_own(
                    self.parent,
                    f"docker cp {path_operand(staged)} "
                    f"{shell_operand(f'{self.container_id}:{dest_dir}')}",
                    timeout=float("inf"),
                )
                if not cp.status.is_ok:
                    per_file[f] = Result(status=Status.Error, msg=f"docker cp failed: {cp.output}")
                else:
                    per_file[f] = Result(status=Status.Success, value=dest_dir / f.name)
            # chown BEFORE chmod: chown-ing an already-chmod'd file clears
            # setuid/setgid (S_ISUID/S_ISGID) on most filesystems, which
            # would silently defeat a `mode="4755"` + `user=...` put. Running
            # chown first means the mode landed last is the one that sticks.
            # A side effect, still loud: a file whose chown just failed is no
            # longer Status.Success, so the chmod pass below skips it rather
            # than setting a mode on a file with admittedly-wrong ownership.
            if effective is not None:
                await self._chown_landed_as_root(per_file, effective)
            if resolved_mode is not None:
                landed = [
                    r.value for r in per_file.values() if r.status is Status.Success and r.value
                ]
                if landed:
                    if effective is not None:
                        # The effective user may not own what docker cp landed;
                        # only root can be relied on to chmod it.
                        wrapped = await self._docker_exec(
                            chmod_command(mode=resolved_mode, paths=landed), user=ROOT_LOGIN
                        )
                        chmod = await exec_own(self.parent, wrapped, timeout=float("inf"))
                    else:
                        # On self this runs INSIDE the container (on the parent it would
                        # chmod the staging copy, about to be deleted).
                        chmod = await exec_own(
                            self, chmod_command(mode=resolved_mode, paths=landed)
                        )
                    if not chmod.status.is_ok:
                        for f, r in per_file.items():
                            if r.status is Status.Success:
                                per_file[f] = Result(
                                    status=Status.Error,
                                    value=r.value,
                                    msg=(
                                        f"{f}: transferred, but setting mode "
                                        f"0o{resolved_mode:o} failed: "
                                        f"{chmod.output or f'chmod exited {chmod.retcode}'}"
                                    ),
                                )
            return aggregate_transfer(per_file=per_file)
        finally:
            with teardown_step(host_name, "staging-dir removal"):
                await exec_own(self.parent, self._unstage_command(stage))

    async def _chown_landed_as_root(self, per_file: "dict[Path, Result]", effective: str) -> None:
        """Chown every landed file to *effective*, run as root inside the container.

        Root performs the chown because the effective user may not own what
        ``docker cp`` just placed. Mutates *per_file* in place: a failed
        chown is never silent — every still-``Success`` entry flips to
        ``Error``, naming the file, the user, and the reason.
        """
        landed = [r.value for r in per_file.values() if r.status is Status.Success and r.value]
        if not landed:
            return
        paths = " ".join(path_operand(p) for p in landed)
        wrapped = await self._docker_exec(
            f"chown {shell_operand(effective)} {paths}", user=ROOT_LOGIN
        )
        chown = await exec_own(self.parent, wrapped, timeout=float("inf"))
        if chown.status.is_ok:
            return
        for f, r in per_file.items():
            if r.status is Status.Success:
                per_file[f] = Result(
                    status=Status.Error,
                    value=r.value,
                    msg=(
                        f"{f}: transferred, but chown to {effective!r} failed: "
                        f"{chown.output or f'chown exited {chown.retcode}'}"
                    ),
                )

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
                help="Accepted for interface uniformity; reads are ownership-indifferent, "
                "so containers ignore it."
            ),
        ] = None,
        show_progress: Annotated[bool, Exclude] = True,
        recursive: Annotated[bool, Opt(short="-r", help="Recurse into directory sources.")] = False,
        concurrent: Annotated[bool, Opt(help=CONCURRENT_HELP)] = True,
    ) -> Result:
        """Download files from the container to the local machine.

        *show_progress* is forwarded to the staging leg (``parent.get`` from
        the parent host to the local machine) — see :meth:`put`.

        Two-step: ``docker cp`` from the container into a per-call staging dir
        under the parent's private staging root (verified first, as
        :meth:`put` does), then ``parent.get`` to the local dir. Every file
        ``docker cp`` staged is fetched; one file's ``docker cp`` failure is
        its own entry.

        *user* is accepted and validated but otherwise ignored: a read never
        changes what owns anything, so there is nothing to chown (spec §4).

        Returns a :class:`~otto.result.Result` whose ``value`` maps each source
        path (as passed) to its per-file outcome, matching
        :meth:`~otto.host.host.BaseHost.get`.

        ``recursive`` transfers each directory among the sources as a tree;
        see :ref:`recursive-transfers`. *concurrent* is forwarded to the
        staging leg; the ``docker cp`` leg runs one command per file --
        see :ref:`concurrent-transfers`.
        """
        from .transfer import aggregate_transfer

        files = self._as_sources(src_files)
        if user is not None:
            _validate_user(user)
        if recursive:
            return await self._get_tree(
                files, dest_dir, user=user, show_progress=show_progress, concurrent=concurrent
            )
        if is_dry_run():
            return self._dry_run_transfer("GET", files, dest_dir)
        await self._ensure_running()

        stage = self._stage_dir(await ensure_private_root(self.parent), self.container_id)
        # Bound before the try: nothing evaluated inside the finally may
        # raise ahead of the teardown guard and mask the body's exception.
        host_name = self.name
        try:
            mkdir = await exec_own(self.parent, f"mkdir -p {path_operand(stage)}")
            if not mkdir.status.is_ok:
                msg = f"failed to create staging dir on parent: {mkdir.output}"
                return aggregate_transfer(
                    per_file={f: Result(status=Status.Error, msg=msg) for f in files}
                )

            per_file: dict[Path, Result] = {}
            staged_paths: list[Path] = []
            for f in files:
                staged = stage / f.name
                # Unbounded on purpose: this command's duration IS the
                # transfer out of the container, which scales with the file's
                # size — a wall-clock bound here is meaningless (see nc.py).
                cp = await exec_own(
                    self.parent,
                    f"docker cp {shell_operand(f'{self.container_id}:{f}')} {path_operand(staged)}",
                    timeout=float("inf"),
                )
                if not cp.status.is_ok:
                    # One file's docker cp failure is that file's own entry;
                    # the files that DID stage are still fetched below.
                    per_file[f] = Result(status=Status.Error, msg=f"docker cp failed: {cp.output}")
                else:
                    staged_paths.append(staged)

            # parent.get keys its per-file dict by the staged paths; re-key it
            # back to the container source paths (as passed) so the caller sees
            # the keys it handed in.
            if staged_paths:
                parent_result = await self.parent.get(
                    staged_paths, dest_dir, show_progress=show_progress, concurrent=concurrent
                )
                staged_map = parent_result.value if isinstance(parent_result.value, dict) else {}
                fallback = Result(status=parent_result.status, msg=parent_result.msg)
                for f in files:
                    if f not in per_file:
                        per_file[f] = staged_map.get(stage / f.name, fallback)
            return aggregate_transfer(per_file={f: per_file[f] for f in files})
        finally:
            with teardown_step(host_name, "staging-dir removal"):
                await exec_own(self.parent, self._unstage_command(stage))

    @staticmethod
    def _unstage_command(stage: Path) -> str:
        """Remove one call's staging dir, and with it everything the call staged."""
        # A plain removal: `docker cp` writes here as the client user, never a container.
        return f"rm -rf {path_operand(stage)}"

    @override
    async def _mkdir_all(self, paths: "list[Path]", *, user: str | None = None) -> Result:
        """Create the tree's directories as root inside the container.

        *user* is accepted for interface uniformity but ignored — like
        :meth:`get`'s *user*, spec §4: ``docker cp`` lands files as root
        regardless of the declared service user, so a directory the service
        user could not create would still be the one ``docker cp`` writes
        into, and mkdir must run as root for the same reason the
        post-transfer chmod does.

        Explicit two-argument ``super()``, not the zero-argument form: this
        class is ``@dataclass(slots=True)``, which rebuilds the class object
        to add ``__slots__`` and leaves this method's compiled ``__class__``
        cell pointing at the pre-rebuild class — a bare ``super()`` here
        raises ``TypeError: super(type, obj): obj must be an instance or
        subtype of type`` at call time. Naming the class explicitly resolves
        it fresh through the module's own name, which is the rebuilt one.
        """
        return await super(DockerContainerHost, self)._mkdir_all(paths, user=ROOT_LOGIN)

    @override
    def _rebuild_connections(self) -> None:
        """Drop any persistent session so the next call reopens it.

        This family's override of the ``_rebuild_connections`` hook that
        :meth:`~otto.host.host.BaseHost.rebuild_connections` calls: how the
        host moves to another event loop (``_claim_loop`` reaches it when a
        loop other than the one its managers last served claims it). The container
        host doesn't own any raw transport (the parent does), but its
        ``_session_mgr`` may hold a ``ShellSession`` whose ``asyncssh``
        process is bound to the old loop. Replacing the managers forces lazy
        re-opens against the parent's SSH connection, which the parent
        claims (and rebuilds, if stale) on the same loop. ``_ensure_lock``
        is replaced too, for the same reason.

        Every identity's manager is dropped, and the default identity goes
        back to the declared :attr:`user`: a ``switch_user()`` ends here.
        """
        self._identity_mgrs = {}
        self._make_default(None)
        # A lock binds to the loop that first contends it; a rebuild is how
        # a host moves to a fresh loop, so it starts a fresh lock.
        self._ensure_lock = asyncio.Lock()

    ####################
    #  Cleanup
    ####################

    @override
    async def _close(self) -> None:
        """Tear down every identity's persistent sessions.

        The parent's underlying connection is owned by the parent and is not
        closed here — but this host *must* close before its parent so the
        sessions' docker exec channels can drain cleanly.

        Each identity's manager is closed on its own, so one that fails does
        not keep the others open; the first failure is raised after all were
        tried. Only a manager whose close finished is let go: one whose close
        raised or was cancelled, and one a concurrent call added meanwhile,
        stay registered, so a later ``close()`` closes them. The default
        identity is the declared :attr:`user` again either way — in a
        ``finally``, so a close that fails half-way still ends every
        ``switch_user()``. A close that finishes after the host reconnected
        (a rebuild or an abandonment since it started) leaves the new
        managers alone. After a cancelled close the managers it kept are
        closed only by an explicit second ``close()``: the host is unowned and
        unregistered all the same, so no loop's cleanup closes them.
        """
        generation = self._generation
        # The default manager first, then every other identity's, each once.
        managers = list(dict.fromkeys([self._session_mgr, *self._identity_mgrs.values()]))
        closed: list[SessionManager] = []
        failure: Exception | None = None
        try:
            for mgr in managers:
                try:
                    await mgr.close_all()
                except Exception as exc:  # noqa: BLE001, PERF203 — one manager never keeps the rest open; the first failure is raised below
                    failure = failure or exc
                else:
                    closed.append(mgr)
        finally:
            if self._generation == generation:  # a later connection's managers are not this close's
                self._forget_closed(closed)
        if failure is not None:
            raise failure

    def _forget_closed(self, closed: "list[SessionManager]") -> None:
        """Let go of the *closed* managers, keep the rest, and make the declared user the default.

        The declared user's manager is kept even when closed: a closed
        manager opens afresh on its next use. So is a closed one a concurrent
        call opened a session on again (or is opening one) while a later
        manager drained.
        """
        for identity, mgr in list(self._identity_mgrs.items()):
            if (
                identity != self.user
                and any(mgr is done for done in closed)
                and mgr._holds_no_session  # noqa: SLF001 — intra-package: the host's own manager
            ):
                del self._identity_mgrs[identity]
        self._make_default(None)


__all__ = ["DockerContainerHost"]
