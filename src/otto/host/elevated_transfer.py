"""Elevated ``put``/``get --user``: move as the login, reach the named user by elevating.

``put``/``get`` with ``--user root``, or with a user who has no direct cred,
never authenticate as that user (issue #1634): most sshd refuse root
(``PermitRootLogin prohibit-password``), and a user without a direct cred has
no ssh login at all. Instead the bytes ride the login's own connection
(through the hop as usual), and ONE simple root command at a time does the
rest, always inside a fresh directory only root can write
(``/tmp/otto-xfer-root-<random>``, ``mkdir`` without ``-p``):

- ``put``: the login uploads into its own private stage; root renames each
  upload into root's directory and keeps it only as a regular file with one
  link (a symlink or hard link swapped into the stage is refused), gives it
  to the named user's UID and primary group (``chown -h``), applies
  ``--mode`` (after the chown, so a setuid mode survives it), and only then
  moves it into place (``mv -f``). Root changes the owner or mode of nothing
  outside its own directory, so neither the login nor a destination the named
  user controls can redirect it, and a failed chown or chmod leaves nothing at
  the destination.
- ``get``: root copies each source into its directory (mode 0711; ``cp``,
  regular files only), gives each copy to the login's UID with mode 0600, and
  the login fetches it from there. Results are keyed by the sources as
  passed, as :meth:`~otto.host.docker_host.DockerContainerHost.get` keys its
  own. Two sources with the same name (either verb) are refused: both would
  land on one path.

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

**The stages** are trusted only when ``/tmp`` is a root-owned sticky
directory (the check docker staging makes,
:func:`~otto.host.docker_host.probe_ownership`); ``put``'s login stage,
``/tmp/otto-xfer-<login>-<random>``, must also be a directory the login owns
with mode 0700. Both are removed when the call ends, success or not.

**A relative destination** (or the default) lands in the named user's home,
or under the host's ``default_dest_dir`` when that is set; a relative
``get`` source is read from the named user's home.
"""

import re
import shlex
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ..result import CommandResult, Result
from ..utils import Status
from .connections import teardown_step
from .errors import PasswordRefusedError, StagingRefusedError, UnsupportedOnUserlandError
from .host import exec_own, refuse_declined_fact, run_own
from .identity import is_root
from .privilege import elevating_with
from .shell_quote import path_operand
from .transfer import aggregate_transfer, chmod_command, parse_file_mode
from .transfer.registry import connection_protocol

if TYPE_CHECKING:
    from .recursive_transfer import RemoteListing
    from .unix_host import UnixHost

ROOT_ALREADY = "root"
""":func:`transfer_elevation`'s answer when the login is root: nothing to elevate."""

_PROBE_TIMEOUT_S = 10.0
"""Seconds each ``sudo``/``su`` usability question may take, its one password answer included."""

_LOGIN_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9._-]*")
"""A login name the shell's ``~name`` and ``id`` read as one account, and nothing else."""

_STAGE_PREFIX = "/tmp/otto-xfer-"  # noqa: S108 — deliberate staging path, checked before use

_UNBOUNDED = float("inf")
"""A move, a copy or a tree walk takes as long as its data is large: no bound means anything."""

_METADATA_TIMEOUT_S = 120.0
"""Seconds a root ``chown``, ``chmod`` or ``mkdir`` may take: a wedged elevation fails."""


def elevates(host: "UnixHost", user: str | None) -> bool:
    """Whether ``put``/``get --user`` *user* elevates instead of authenticating as them.

    True for ``root``, and for a user with no direct cred of their own
    (:meth:`~otto.host.connections.ConnectionManager.has_direct_cred`). Any
    other user keeps an SSH connection authenticated as them.
    """
    if user is None:
        return False
    return is_root(user) or not host._connections.has_direct_cred(user=user)  # noqa: SLF001 — intra-package: the host's own creds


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


async def _sudo_usable(host: "UnixHost") -> "bool | str":
    """Return ``True`` when the login's sudo runs a command as root; else why not."""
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
    login = host._acting_user(None)  # noqa: SLF001 — intra-package: the session's own identity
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
        works = await (_sudo_usable(host) if declared == "sudo" else _su_usable(host))
        if works is not True:
            raise UnsupportedOnUserlandError(
                f"{host.name}: userland_options.elevation is {declared!r}, but {login!r} "
                f"cannot reach root with it to transfer as another user: {works}"
            )
        cache[login] = declared
        return declared
    sudo = await _sudo_usable(host)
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
    return ran[0]


def _failure(ran: CommandResult) -> str:
    return ran.output.strip() or f"exited {ran.retcode}"


def _refuse_split_accounts(host: "UnixHost") -> str:
    """Return the login, refusing a host whose uploads would run as another account."""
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
    return login


async def make_stage(host: "UnixHost") -> Path:
    """Create this call's private stage as the login and verify it; return it.

    Raises:
        ~otto.host.errors.StagingRefusedError: ``/tmp`` or the stage cannot be
            trusted, or uploads and commands run as different accounts.
    """
    from .docker_host import (  # function-local: off the host import path
        _shared_tmp_problem,
        probe_ownership,
    )

    login = _refuse_split_accounts(host)
    stage = Path(f"{_STAGE_PREFIX}{login}-{uuid.uuid4().hex}")
    tmp = stage.parent
    probe = await probe_ownership(host, [tmp, stage], create=stage)
    shared = _shared_tmp_problem(probe, tmp)
    problem = probe.problem(stage, kind="directory", private=True)
    if shared is None and problem is None:
        return stage
    if not probe.missing(stage) and probe.owned_directory_problem(stage) is None:
        # The probe made it, and it is the login's own: take it away again.
        await _remove_stage(host, stage)
    if shared is not None:
        raise StagingRefusedError(_untrusted_tmp(host, tmp, shared))
    raise StagingRefusedError(f"{host.name}: the staging directory {stage}: {problem}")


def _untrusted_tmp(host: "UnixHost", tmp: Path, why: str) -> str:
    return (
        f"{host.name}: {tmp} {why}, so another account could replace the staging "
        f"directory root moves files through; otto stages nothing there"
    )


async def _trusted_tmp_uid(host: "UnixHost") -> int:
    """Refuse an untrusted ``/tmp``; return the login's UID (``get`` makes no login stage)."""
    from .docker_host import (  # function-local: off the host import path
        _shared_tmp_problem,
        probe_ownership,
    )

    _refuse_split_accounts(host)
    tmp = Path(_STAGE_PREFIX).parent
    probe = await probe_ownership(host, [tmp])
    shared = _shared_tmp_problem(probe, tmp)
    if shared is not None:
        raise StagingRefusedError(_untrusted_tmp(host, tmp, shared))
    return probe.uid


async def _make_root_dir(host: "UnixHost", how: str, mode: str) -> Path:
    """Create a fresh directory as root (``mkdir -m``, no ``-p``: never one already there).

    Root's chown, chmod, move and copy name only paths inside it, so no
    other account can swap what they reach.
    """
    root_dir = Path(f"{_STAGE_PREFIX}root-{uuid.uuid4().hex}")
    made = await run_elevated(host, how, f"mkdir -m {mode} -- {path_operand(root_dir)}")
    if not made.status.is_ok:
        raise StagingRefusedError(
            f"{host.name}: creating root's private directory {root_dir} failed: {_failure(made)}"
        )
    return root_dir


async def _remove_stage(host: "UnixHost", stage: Path) -> None:
    with teardown_step(host.name, "staging-dir removal"):
        await exec_own(host, f"rm -rf {path_operand(stage)}")


async def _remove_root_dir(host: "UnixHost", how: str, root_dir: Path) -> None:
    with teardown_step(host.name, "root staging-dir removal"):
        await run_elevated(host, how, f"rm -rf -- {path_operand(root_dir)}")


def _flip_landed(per_file: "dict[Path, Result]", why: Callable[[Path], str]) -> None:
    """Turn every still-``Success`` entry into an ``Error`` saying *why* (per file)."""
    for f, r in per_file.items():
        if r.status is Status.Success:
            per_file[f] = Result(status=Status.Error, msg=why(f))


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
    stage = await make_stage(host)
    root_dir: Path | None = None
    try:
        root_dir = await _make_root_dir(host, how, "0700")
        staged = await host.put(sending, stage, show_progress=show_progress, concurrent=concurrent)
        entries = staged.value if isinstance(staged.value, dict) else {}
        for f in sending:
            entry = entries.get(f, Result(status=Status.Error, msg=staged.msg or "staging failed"))
            if entry.status is not Status.Success:
                per_file[f] = entry
                continue
            # Root takes the upload out of the login's stage first (a rename,
            # so nothing is read), and only a regular file with no other link
            # is kept: a symlink or hard link swapped into the stage reaches
            # nothing root changes next.
            taken = await run_elevated(
                host,
                how,
                f"sh -c {shlex.quote(_TAKE_OWN_FILE)} sh "
                f"{path_operand(stage / f.name)} {path_operand(root_dir / f.name)}",
            )
            per_file[f] = (
                Result(status=Status.Success, value=root_dir / f.name)
                if taken.status.is_ok
                else Result(
                    status=Status.Error,
                    msg=f"{f}: uploaded, but root did not take it from the staging "
                    f"directory, so it was not moved into {dest_dir}: {_failure(taken)}",
                )
            )
        # Owner, then mode, in root's own directory: a chown clears
        # setuid/setgid on most filesystems, so the mode set last is the one
        # that sticks.
        owner = f"{who.uid}:{who.gid}"
        held = [r.value for r in per_file.values() if r.status is Status.Success]
        if held:
            ops = " ".join(path_operand(p) for p in held)
            chown = await run_elevated(host, how, f"chown -h {owner} -- {ops}")
            if not chown.status.is_ok:
                _flip_landed(
                    per_file,
                    lambda f: (
                        f"{f}: uploaded, but chown to {user!r} ({owner}) failed, so it was "
                        f"not moved into {dest_dir}: {_failure(chown)}"
                    ),
                )
        held = [r.value for r in per_file.values() if r.status is Status.Success]
        if held and resolved_mode is not None:
            chmod = await run_elevated(host, how, chmod_command(mode=resolved_mode, paths=held))
            if not chmod.status.is_ok:
                _flip_landed(
                    per_file,
                    lambda f: (
                        f"{f}: uploaded, but setting mode 0o{resolved_mode:o} failed, so "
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
                f"sh -c {shlex.quote(_MOVE_ONTO)} sh "
                f"{path_operand(root_dir / f.name)} {path_operand(target)}",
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
        return aggregate_transfer(per_file={f: per_file[f] for f in files})
    finally:
        if root_dir is not None:
            await _remove_root_dir(host, how, root_dir)
        await _remove_stage(host, stage)


async def get(
    host: "UnixHost",
    files: list[Path],
    dest_dir: Path,
    *,
    show_progress: bool,
    concurrent: bool,
) -> Result:
    """Copy *files* (absolute) into root's own directory, hand them to the login, fetch them.

    The copies sit in a directory only root can list (mode 0711), each
    owned by the login with mode 0600, so the login fetches them straight from
    there and never writes anywhere root then reads. The result is keyed by
    *files* as passed.
    """
    how = await transfer_elevation(host)
    login_uid = await _trusted_tmp_uid(host)
    per_file = _same_names(files, dest_dir, "fetch")
    root_dir = await _make_root_dir(host, how, "0711")
    try:
        staged: list[Path] = []
        for f in files:
            if f in per_file:
                continue
            copy = root_dir / f.name
            ran = await run_elevated(
                host,
                how,
                f"sh -c {shlex.quote(_COPY_REGULAR)} sh {path_operand(f)} {path_operand(copy)}",
                timeout=_UNBOUNDED,
            )
            if ran.status.is_ok:
                staged.append(copy)
            else:
                per_file[f] = Result(
                    status=Status.Error, msg=f"{f}: copying it as root failed: {_failure(ran)}"
                )
        if staged:
            ops = " ".join(path_operand(p) for p in staged)
            handed = await run_elevated(host, how, f"chown -h {login_uid} -- {ops}")
            if handed.status.is_ok:
                # cp keeps the source's mode, which may deny even its owner (a
                # 0000 /etc/shadow): the login must be able to read its copy.
                handed = await run_elevated(host, how, f"chmod 600 -- {ops}")
            if not handed.status.is_ok:
                for f in files:
                    per_file.setdefault(
                        f,
                        Result(
                            status=Status.Error,
                            msg=f"{f}: copied as root, but handing it to the login "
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
                    per_file[f] = by_copy.get(root_dir / f.name, fallback)
        return aggregate_transfer(per_file={f: per_file[f] for f in files})
    finally:
        await _remove_root_dir(host, how, root_dir)


_EXISTS_EACH = (
    'for p in "$@"; do if [ -L "$p" ]; then echo l; '
    'elif [ -e "$p" ]; then echo y; else echo n; fi; done'
)
"""Prints ``l`` (a symbolic link), ``y`` (there) or ``n`` (absent) per argument, asked as root."""

_TAKE_OWN_FILE = (
    'mv -f -- "$1" "$2" || exit; '
    'if [ -z "$(find "$2" -prune -type f -links 1)" ]; then '
    'echo "$1 is not a regular file with one link" >&2; exit 3; fi'
)
"""Rename ``$1`` (in the login's stage) to ``$2`` (in root's), keeping it only as a regular file.

``find -type f`` never follows a symbolic link, and ``-links 1`` refuses a
hard link to some other file; whatever was refused is removed with root's
directory."""

_MOVE_ONTO = (
    'if [ -d "$2" ]; then echo "$2 is a directory" >&2; exit 3; fi; exec mv -f -- "$1" "$2"'
)
"""Move ``$1`` onto ``$2``, never INTO a directory (or a link to one) already at ``$2``."""

_COPY_REGULAR = (
    'if [ ! -f "$1" ]; then echo "$1 is not a regular file" >&2; exit 3; fi; exec cp -- "$1" "$2"'
)
"""Copy ``$1`` to ``$2`` only when it is a regular file: no device or FIFO is read forever."""


async def mkdir_all(host: "UnixHost", paths: list[Path], *, user: str) -> Result:
    """Create *paths* (absolute) as root and give the ones it created to *user*.

    A recursive put's skeleton. A directory that was already there keeps its
    owner, as it does when a direct-cred user runs ``mkdir -p``.
    """
    if not paths:
        return Result(status=Status.Success)
    how = await transfer_elevation(host)
    ops = " ".join(path_operand(p) for p in paths)
    seen = await run_elevated(host, how, f"sh -c {shlex.quote(_EXISTS_EACH)} sh {ops}")
    answers = seen.output.split()
    if not seen.status.is_ok or len(answers) != len(paths):
        return Result(
            status=Status.Error,
            msg=f"could not tell which directories already exist: {_failure(seen)}",
        )
    linked = [p for p, there in zip(paths, answers, strict=True) if there == "l"]
    if linked:
        return Result(
            status=Status.Error,
            msg=f"{linked[0]} is a symbolic link; root does not build a tree through one",
        )
    fresh = [p for p, there in zip(paths, answers, strict=True) if there == "n"]
    made = await run_elevated(host, how, f"mkdir -p -- {ops}")
    if not made.status.is_ok or is_root(user) or not fresh:
        return Result(status=made.status, msg=made.output)
    who = await account(host, user)
    owned = await run_elevated(
        host, how, f"chown -h {who.uid}:{who.gid} -- {' '.join(path_operand(p) for p in fresh)}"
    )
    return Result(status=owned.status, msg=owned.output)


def walker(host: "UnixHost") -> "Callable[[Path], Awaitable[RemoteListing]]":
    """Return a tree walk that lists as root: a recursive get's listing of a root-only tree."""
    from .recursive_transfer import (  # function-local: off the host import path
        ListingError,
        parse_listing,
        walk_script,
    )

    async def walk(path: Path) -> "RemoteListing":
        how = await transfer_elevation(host)
        script = walk_script(path_operand(path))
        ran = await run_elevated(host, how, f"sh -c {shlex.quote(script)}", timeout=_UNBOUNDED)
        refuse_declined_fact(ran, asked=f"walk({str(path)!r})")
        if not ran.status.is_ok:
            raise ListingError(f"{path}: tree listing as root failed: {ran.output}")
        return parse_listing(ran.output, path)

    return walk
