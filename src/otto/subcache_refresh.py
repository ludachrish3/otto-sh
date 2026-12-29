"""The one background refresher per workspace: its lock, its requests and how a TAB starts it.

At most one refresher runs per workspace, whatever the installation (maintainer,
2026-12-16: a burst of TABs must not start a process per keypress). A TAB
whose sub-caches are due claims the workspace lock (:func:`workspace_lock`)
before it spawns: only the TAB that made the lock starts a child, and hands
the lock to it (:meth:`DirLock.hand_to`) before it exits; a TAB that finds the
lock held records its sub-caches as requests (:func:`request`) for the running
refresher to drain (:func:`queue`). A TAB that needs a missing sub-cache to
answer waits for it, bounded (:func:`await_build`). The refresher itself is
``otto.config.refresher.refresher_main``.

**The lock** (:class:`DirLock`) is a directory made by ``mkdir``, atomic on
every NFS version, holding an ``owner`` file (``host``, ``pid``, a fresh random
``generation`` per holder, a ``beat`` counter the holder bumps before each
build, and the holder's ``schema``: its installation's store name,
:func:`otto.home_root.store_name`). The same primitive serializes each
record's publication (:func:`publication_lock`). Its staleness is *observed*,
never computed from another host's clock: an observer notes the owner's
``(generation, beat)`` and when it first saw it, on its own clock, in
``observed-<host>.json`` beside the lock; the lock is stale when that pair has
stayed unchanged for the lock's stale time, or, when the owner is on the
observer's host, its pid is gone. A takeover of generation G is serialized by
``mkdir <lock>.takeover-G``, so of two contenders that both judged G stale
exactly one replaces it, and a holder checks its generation before every
publish and before it releases, so a holder wrongly taken over publishes
nothing more.

A leaf on purpose: the completion shim starts the refresher after a TAB's
answer, so this module imports the standard library, :mod:`otto.home_root`,
:mod:`otto.subcache` and :mod:`otto.atomic_file` only, and no ``dataclasses``,
``pathlib``, ``contextlib`` or ``inspect`` (``tests/unit/test_shim.py`` pins
it); ``subprocess`` and ``select`` are imported inside the functions that
spawn or wait.
"""

import json
import os
import sys
import time
from typing import TYPE_CHECKING, Any, TypeGuard

from .atomic_file import write_then_rename
from .home_root import (
    HOME_ENV_VAR,
    SCHEMA_DIRNAME,
    collapse_path_list,
    kept_path_spelling,
    store_name,
)
from .subcache import (
    due,
    poll,
    read_failure,
    read_record,
    record_path,
    schema_dir,
    spec_of,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

LOCK_DIRNAME = "refresh.lock"
"""The workspace refresher lock, under ``<workspace>/completion/``, outside every store dir.

One per workspace whatever the installation, so its layout must stay readable by
every otto version sharing a home."""

REQUESTS_DIRNAME = "requests"
"""The requests directory, under ``<workspace>/completion/``: an empty ``<store>-<id>`` each."""

STATE_FILENAME = "refresher.json"
"""What the last refresher of an installation did, in its store directory (``otto cache info``)."""

LOCK_STALE_SECONDS = 120
"""How long a refresher lock's ``(generation, beat)`` may stay unchanged, observed."""

PUBLISH_LOCK_WAIT_SECONDS = 1.0
"""How long a record's writer waits for its publication lock before it drops the write."""

PUBLISH_LOCK_STALE_SECONDS = 10
"""How long a publication lock's owner may stay unchanged, observed, before it is taken over."""

COOLDOWN_SECONDS = 60
"""How long after a failed build no TAB queues that sub-cache again."""

BUILD_TIMEOUT_SECONDS = 60
"""How long the refresher gives one sub-cache's check and build before abandoning it."""

POLL_INTERVAL_SECONDS = 0.1
"""How often a waiting TAB, or a writer waiting for a publication lock, looks again."""

REFRESH_ENV_VAR = "_OTTO_REFRESH"
"""Set in the refresher's environment, so ``otto.cli.main.entry`` runs the refresher.

Restated as ``otto.config.completion_cache.REFRESH_ENV_VAR``, which every
command reads without loading this module (pinned by
``tests/unit/subcache/test_refresh_lock.py``)."""

REFRESH_IDS_ENV_VAR = "_OTTO_REFRESH_IDS"
"""The comma-separated sub-cache ids the refresher builds first."""

READY_FD_ENV_VAR = "_OTTO_REFRESH_READY_FD"
"""The one descriptor the refresher inherits (:func:`await_build` only): each finished id."""

GENERATION_ENV_VAR = "_OTTO_REFRESH_GENERATION"
"""The lock generation the TAB claimed for the refresher, which exits if the lock is not its."""

_STRIPPED_VARS = (
    "_OTTO_COMPLETE",
    "COMP_WORDS",
    "COMP_CWORD",
    REFRESH_ENV_VAR,
    REFRESH_IDS_ENV_VAR,
    READY_FD_ENV_VAR,
    GENERATION_ENV_VAR,
)
"""What no child a TAB or a refresher starts inherits: the completion request, the hand-off."""

_PATH_VARS = ("OTTOPATH", "OTTO_XDIR", HOME_ENV_VAR)
"""The path-list variables a child is given in their kept spelling (``OTTOPATH`` also collapsed)."""

_OWNER_FILENAME = "owner"
_OWNER_FIELDS = ("host", "pid", "generation", "beat", "schema")


def this_host() -> str:
    """Return this machine's name, as an owner records it (no ``socket`` import)."""
    return os.uname().nodename


def _pid_alive(pid: int) -> bool:
    """Report whether process *pid* exists on this host."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:  # EPERM: it exists, owned by someone else
        return True
    return True


def _read_json(path: str) -> Any:
    """Return the JSON *path* holds; ``None`` when it is absent, unreadable or malformed."""
    try:
        with open(path, "rb") as f:
            return json.loads(f.read())
    except (OSError, ValueError, RecursionError):
        return None


def _write_json(path: str, obj: object, *, dir_fd: "int | None" = None) -> None:
    """Replace the lock bookkeeping file *path* (relative to *dir_fd* when given): no ``fsync``."""
    write_then_rename(path, json.dumps(obj, sort_keys=True).encode(), dir_fd=dir_fd, durable=False)


_DIR_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_DIRECTORY", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_CLOEXEC", 0)
)


def _open_dir(path: str) -> "int | None":
    """Open the real directory *path*, never through a symlink; ``None`` when it is not one."""
    try:
        return os.open(path, _DIR_FLAGS)
    except OSError:
        return None


def _identity(st: "os.stat_result") -> "list[Any]":
    """Return what tells one lock directory (or anything at its name) from the next made there.

    Its inode with the time it was made, which an empty directory keeps: a
    filesystem may give a removed lock's inode to the next. Not a file's
    modification time, which every write of the owner file inside it moves.
    """
    return [st.st_dev, st.st_ino, st.st_ctime_ns]


def _is_lock_file(name: str) -> bool:
    """Whether *name* is a file a lock directory holds: its owner, or a write of it left over."""
    leftover = name.startswith(f".{_OWNER_FILENAME}.") and name.endswith(".tmp")
    return name == _OWNER_FILENAME or leftover


def _remove_tree(path: str) -> None:
    """Remove the lock directory *path* and the lock's own files, never following a link.

    The directory is opened without following a symlink and its files are
    removed relative to that open directory, so a link put at *path* (or
    swapped in) is removed itself and never what it points at; only a lock's
    files go (:func:`_is_lock_file`), and a directory holding anything else
    is left. Best effort.
    """
    fd = _open_dir(path)
    if fd is None:
        try:
            os.unlink(path)  # a link or a file at the name: the name alone goes
        except OSError:
            pass
        return
    try:
        for name in os.listdir(fd):
            if _is_lock_file(name):
                try:
                    os.unlink(name, dir_fd=fd)
                except OSError:
                    pass  # litter in a tombstone harms nothing; the rmdir below just fails
    except OSError:
        pass
    finally:
        os.close(fd)
    try:
        os.rmdir(path)
    except OSError:
        pass


def _is_int(value: object) -> "TypeGuard[int]":
    return isinstance(value, int) and not isinstance(value, bool)


def _token() -> str:
    return os.urandom(8).hex()


# --- the lock ------------------------------------------------------------------------


def _owner_path(lock_dir: str) -> str:
    """Return the path of the owner file in the lock directory *lock_dir*."""
    return os.path.join(lock_dir, _OWNER_FILENAME)


def _is_dir_of(path: str, fd: int) -> bool:
    """Whether *path* names the directory *fd* holds open (never through a link)."""
    try:
        here, held = os.lstat(path), os.fstat(fd)
    except OSError:
        return False
    return (here.st_dev, here.st_ino) == (held.st_dev, held.st_ino)


class Owner:
    """Who holds a :class:`DirLock`: its host, pid, generation, beat and store name.

    ``schema`` is the holder's :func:`otto.home_root.store_name` (the cache
    schema and its installation).

    ``beat_at`` is when the owner file was last written (its mtime: the claim,
    the hand-off or the last beat), set only by :func:`running`; it is not
    part of the file.
    """

    __slots__ = (*_OWNER_FIELDS, "beat_at")

    def __init__(self, host: str, pid: int, generation: str, beat: int, schema: str) -> None:
        self.host = host
        self.pid = pid
        self.generation = generation
        self.beat = beat
        self.schema = schema
        self.beat_at: float | None = None

    def to_json(self) -> "dict[str, Any]":
        """Return the owner as its file's JSON object."""
        return {name: getattr(self, name) for name in _OWNER_FIELDS}

    @classmethod
    def from_json(cls, obj: object) -> "Owner | None":
        """Return the owner *obj* holds; ``None`` when it is malformed."""
        if not isinstance(obj, dict):
            return None
        host, pid, generation = obj.get("host"), obj.get("pid"), obj.get("generation")
        beat, schema = obj.get("beat"), obj.get("schema")
        if not (
            isinstance(host, str)
            and isinstance(generation, str)
            and generation
            and _is_int(pid)
            and _is_int(beat)
            and isinstance(schema, str)
        ):
            return None
        return cls(host, pid, generation, beat, schema)


def _owner_at(fd: int) -> "Owner | None":
    """Return the owner the lock directory *fd* holds; ``None``: none, or malformed."""

    def opener(name: str, flags: int) -> int:
        return os.open(name, flags, dir_fd=fd)

    try:
        with open(_OWNER_FILENAME, "rb", opener=opener) as f:
            return Owner.from_json(json.loads(f.read()))
    except (OSError, ValueError, RecursionError):
        return None


def _gone(owner: Owner, host: str) -> bool:
    """Report whether *owner* is on *host* and its process is gone: its lock is free to take."""
    return owner.host == host and not _pid_alive(owner.pid)


class DirLock:
    """A lock that is a directory, judged stale by observation on the observer's own clock.

    *path* is the lock directory; its parent must be writable. *stale_seconds*
    is how long its owner's ``(generation, beat)`` may stay unchanged, as this
    host observes it, before it is stale. Every method is safe against another
    host doing the same at the same time over NFS: ``mkdir`` and ``rename``
    are the only atomic steps relied on.
    """

    __slots__ = ("path", "stale_seconds")

    def __init__(self, path: str, *, stale_seconds: float) -> None:
        self.path = path
        self.stale_seconds = stale_seconds

    # -- reading

    def owner(self) -> "Owner | None":
        """Return the lock's owner; ``None`` when it is free, made and not yet written, or no lock.

        Read through the lock directory opened without following a link: a
        symlink at the lock's name holds no owner.
        """
        fd = _open_dir(self.path)
        if fd is None:
            return None
        try:
            return _owner_at(fd)
        finally:
            os.close(fd)

    def still_mine(self, generation: str) -> bool:
        """Report whether the lock is held by *generation*; ``False``: this holder was evicted."""
        owner = self.owner()
        return owner is not None and owner.generation == generation

    def _observations_path(self, host: str) -> str:
        return os.path.join(os.path.dirname(self.path), f"observed-{host}.json")

    def _unchanged_for(self, key: str, identity: "list[Any]", now: float, host: str) -> float:
        """Return how long this host has seen *key* hold *identity*: 0 when it is new.

        One read of ``observed-<host>.json``, and one write only when the
        identity is new, which also drops the entries of locks and markers that
        are gone. The times are this host's alone.
        """
        path = self._observations_path(host)
        seen = _read_json(path)
        if not isinstance(seen, dict):
            seen = {}
        entry = seen.get(key)
        if (
            isinstance(entry, list)
            and len(entry) == len(identity) + 1
            and entry[:-1] == identity
            and isinstance(entry[-1], (int, float))
        ):
            return now - entry[-1]
        parent = os.path.dirname(path)
        seen = {k: v for k, v in seen.items() if os.path.lexists(os.path.join(parent, k))}
        seen[key] = [*identity, now]
        try:
            _write_json(path, seen)
        except OSError:
            pass  # unrecorded: the next look starts the observation again
        return 0.0

    def is_stale(self, now: float, host: str) -> bool:
        """Report whether the lock may be taken over, as *host* sees it at *now* (its own clock).

        Stale when its owner is on *host* and that pid is gone, or when its
        ``(generation, beat)`` has stayed unchanged for :attr:`stale_seconds`
        of *host*'s observation. A lock made but not yet written, or anything
        else at its name (a symlink), is judged by the same observation of
        what sits there (``_identity``). A free lock is never stale. No
        time another host wrote is compared with *now*.
        """
        try:
            made = os.lstat(self.path)
        except OSError:
            return False
        owner = self.owner()
        if owner is None:
            identity: list[Any] = ["", *_identity(made)]
        else:
            if _gone(owner, host):
                return True
            identity = [owner.generation, owner.beat]
        name = os.path.basename(self.path)
        return self._unchanged_for(name, identity, now, host) >= self.stale_seconds

    # -- taking

    def claim(self, pid: int) -> "str | None":
        """Make the lock for *pid*; return the new generation, or ``None`` when it is held.

        The parent directory is created as needed. A lock made whose owner
        cannot be written is removed again (``None``).
        """
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            os.mkdir(self.path)
        except OSError:
            return None
        generation = _token()
        fd = _open_dir(self.path)
        written = False
        if fd is not None:
            try:
                owner = Owner(this_host(), pid, generation, 0, store_name())
                _write_json(_OWNER_FILENAME, owner.to_json(), dir_fd=fd)
                written = True
            except OSError:
                pass
            finally:
                os.close(fd)
        if not written:
            try:
                os.rmdir(self.path)
            except OSError:
                pass
            return None
        return generation

    def take_over(self, now: float) -> "str | None":
        """Replace a stale lock with one held by this process; the new generation, or ``None``.

        Serialized per generation: the contender that makes
        ``<lock>.takeover-<generation>`` re-reads the owner (still that
        generation, still stale), removes the lock it judged
        (``_remove_held``: never one made after its look) and makes a
        new one; every other contender gets ``None`` and treats the lock as
        held. A marker left by a winner that died is judged by the same
        observation and broken. ``None`` too when the lock is not stale, or
        a fresh claim won the freed name. Anything but a directory at the
        lock's name (a symlink) is removed itself once stale, never followed.
        """
        host = this_host()
        fd = _open_dir(self.path)  # held open: the directory judged is the one removed
        try:
            owner = None if fd is None else _owner_at(fd)
            generation = "" if owner is None else owner.generation
            if not self.is_stale(now, host):
                return None
            marker = f"{self.path}.takeover-{generation}"
            if not self._make_marker(marker, now, host):
                return None
            try:
                current = self.owner()
                if ("" if current is None else current.generation) != generation or (
                    not self.is_stale(now, host)
                ):
                    return None
                if fd is None:
                    try:
                        os.unlink(self.path)  # a link or a file at the name: never a directory
                    except OSError:
                        return None
                elif not self._remove_held(fd):
                    return None
                return self.claim(os.getpid())
            finally:
                try:
                    os.rmdir(marker)
                except OSError:
                    pass
        finally:
            if fd is not None:
                os.close(fd)

    def _remove_held(self, fd: int) -> bool:
        """Remove the lock if it is still the directory *fd* holds open; ``False``: it was not.

        Renamed to a tombstone first; a tombstone that turns out to be another
        directory (the one judged was removed and the name claimed again after
        the look) is put back. The open *fd* keeps the judged directory's
        inode from being given to a new one meanwhile.
        """
        tombstone = f"{self.path}.tomb-{_token()}"
        try:
            os.rename(self.path, tombstone)
        except OSError:
            return False
        if not _is_dir_of(tombstone, fd):
            try:
                os.rename(tombstone, self.path)
            except OSError:
                _remove_tree(tombstone)  # a third claim holds the name: it is the holder
            return False
        _remove_tree(tombstone)
        return True

    def _make_marker(self, marker: str, now: float, host: str) -> bool:
        """Make the takeover *marker*; break one a dead winner left, observed unchanged, once."""
        for _ in range(2):
            try:
                os.mkdir(marker)
            except FileExistsError:
                try:
                    made = os.lstat(marker)
                except OSError:
                    continue  # its winner just removed it
                name = os.path.basename(marker)
                if self._unchanged_for(name, ["marker", *_identity(made)], now, host) < (
                    self.stale_seconds
                ):
                    return False
                tombstone = f"{marker}.tomb-{_token()}"
                try:
                    os.rename(marker, tombstone)
                    os.rmdir(tombstone)
                except OSError:
                    return False
            except OSError:
                return False
            else:
                return True
        return False

    # -- holding

    def _rewrite(self, generation: str, **changes: Any) -> bool:
        """Rewrite *generation*'s owner with *changes*; ``False`` when it no longer holds the lock.

        Read and written through the lock directory held open, so a holder
        that stalled while another took the lock over writes into the
        directory it held (gone, or a tombstone), never over the new owner.
        """
        fd = _open_dir(self.path)
        if fd is None:
            return False
        try:
            owner = _owner_at(fd)
            if owner is None or owner.generation != generation:
                return False
            for name, value in changes.items():
                setattr(owner, name, value)
            try:
                _write_json(_OWNER_FILENAME, owner.to_json(), dir_fd=fd)
            except OSError:
                return False
            return _is_dir_of(self.path, fd)
        finally:
            os.close(fd)

    def beat(self, generation: str) -> bool:
        """Bump *generation*'s beat, naming this process its holder; ``False`` when evicted.

        The pid too: a TAB's hand-off (:meth:`hand_to`) may interleave with
        its child's first beat, and the beat must not restore the TAB's pid.
        """
        owner = self.owner()
        if owner is None or owner.generation != generation:
            return False
        return self._rewrite(generation, beat=owner.beat + 1, pid=os.getpid())

    def hand_to(self, generation: str, pid: int) -> bool:
        """Name *pid* as *generation*'s holder (the TAB hands its claim to the child it started)."""
        return self._rewrite(generation, pid=pid)

    def release(self, generation: str) -> bool:
        """Remove the lock if *generation* still holds it; ``False`` (nothing removed) if not.

        Checked and removed through the lock directory held open
        (``_remove_held``), so a lock taken over and claimed again
        meanwhile is put back, never removed.
        """
        fd = _open_dir(self.path)
        if fd is None:
            return False
        try:
            held = _owner_at(fd)
            if held is None or held.generation != generation:
                return False
            return self._remove_held(fd)
        finally:
            os.close(fd)


def take(lock: DirLock, now: float) -> "str | None":
    """Claim *lock* for this process, or take it over when stale; the generation, or ``None``."""
    return lock.claim(os.getpid()) or lock.take_over(now)


def release_unless_requested(
    lock: DirLock, generation: str, workspace_dir: str, skip: "Iterable[str]" = ()
) -> "str | None":
    """Release the claim *generation*, unless requests wait: then a new claim to build them.

    The one release of a claim that may have drawn requests (the refresher's
    when it is drained, :func:`queue`'s when nothing it came for is still due):
    a TAB that found the lock held filed its ids and may be waiting on them,
    so the holder looks once more after releasing, and takes the lock again
    when any not in *skip* is pending. ``None``: released, nothing waits, or
    another holder took the lock and drains them.
    """
    lock.release(generation)
    excluded = set(skip)
    if not [i for i in pending(workspace_dir, store_name()) if i not in excluded]:
        return None
    return take(lock, time.time())


def acquire(lock: DirLock, timeout: float) -> "str | None":
    """Wait at most *timeout* seconds to :func:`take` *lock*; the generation, or ``None``."""
    taken: list[str] = []

    def got_it() -> bool:
        generation = take(lock, time.time())
        if generation is not None:
            taken.append(generation)
        return generation is not None

    poll(got_it, timeout, interval=POLL_INTERVAL_SECONDS)
    return taken[0] if taken else None


def completion_dir(workspace_dir: str) -> str:
    """Return ``<workspace>/completion``, which holds the lock, the requests and every store."""
    return os.path.join(workspace_dir, SCHEMA_DIRNAME)


def workspace_lock(workspace_dir: str) -> DirLock:
    """Return the workspace's refresher lock (:data:`LOCK_DIRNAME`)."""
    return DirLock(
        os.path.join(completion_dir(workspace_dir), LOCK_DIRNAME), stale_seconds=LOCK_STALE_SECONDS
    )


def running(workspace_dir: str) -> "Owner | None":
    """Return the owner of the workspace's refresher lock; ``None`` when no refresher runs.

    Read only (``otto cache info``, and ``otto cache clear`` / ``prune``,
    which leave a running refresher's lock and requests alone): the owner
    file alone (its mtime is the owner's ``beat_at``), and ``None`` too when
    that owner was this host's and its process is gone. A lock whose owner
    is another host's is taken as running, since its staleness is judged
    only by observing it over time (:meth:`DirLock.is_stale`), which writes.
    """
    lock = workspace_lock(workspace_dir)
    owner = lock.owner()
    if owner is None or _gone(owner, this_host()):
        return None
    try:
        owner.beat_at = os.stat(_owner_path(lock.path)).st_mtime
    except OSError:
        pass  # released meanwhile: when it last beat is unknown
    return owner


def publication_lock(schema_dir: str, sub_id: str) -> DirLock:
    """Return the lock that serializes every write of *sub_id*'s record in *schema_dir*."""
    return DirLock(
        os.path.join(schema_dir, f"{sub_id}.publishing"), stale_seconds=PUBLISH_LOCK_STALE_SECONDS
    )


# --- requests and the cooldown -----------------------------------------------------------


def _requests_dir(workspace_dir: str) -> str:
    return os.path.join(completion_dir(workspace_dir), REQUESTS_DIRNAME)


_REQUEST_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL


def request_name(store: str, sub_id: str) -> str:
    """Return the file name of a request for *sub_id* of the installation *store* (one spelling)."""
    return f"{store}-{sub_id}"


def request(workspace_dir: str, store: str, ids: "Iterable[str]") -> None:
    """Record *ids* as requests for the refresher of the installation *store*: one empty file each.

    *store* is the requesting installation's :func:`otto.home_root.store_name`,
    so a refresher drains only its own installation's requests. Each filing
    makes a new file, one already there replaced. Never raises.
    """
    directory = _requests_dir(workspace_dir)
    try:
        os.makedirs(directory, exist_ok=True)
    except OSError:
        return
    for sub_id in ids:
        name = os.path.join(directory, request_name(store, sub_id))
        try:
            try:
                os.close(os.open(name, _REQUEST_FLAGS, 0o600))
            except FileExistsError:
                # Filed again: a new file, so a pass that listed the old one
                # (``otto cache clear``) tells this filing from that one.
                os.unlink(name)
                os.close(os.open(name, _REQUEST_FLAGS, 0o600))
        except OSError:
            pass  # unrecorded: the next TAB that finds it due asks again


def pending(workspace_dir: str, store: str) -> "list[str]":
    """Return the ids requested of *store*'s refresher, sorted; others' are left alone."""
    prefix = request_name(store, "")
    try:
        names = os.listdir(_requests_dir(workspace_dir))
    except OSError:
        return []
    return sorted(name[len(prefix) :] for name in names if name.startswith(prefix))


def take_requests(workspace_dir: str, store: str) -> "list[str]":
    """Remove *store*'s requests and return the ids whose file this call removed."""
    directory = _requests_dir(workspace_dir)
    taken = []
    for sub_id in pending(workspace_dir, store):
        try:
            os.unlink(os.path.join(directory, request_name(store, sub_id)))
        except OSError:
            continue  # another drain took it
        taken.append(sub_id)
    return taken


def in_cooldown(schema_dir: str, sub_id: str, now: float) -> bool:
    """Report whether a build of *sub_id* failed less than :data:`COOLDOWN_SECONDS` before *now*.

    Judged by the ``at`` the failure recorded (one read); one stamped ahead of
    *now* by more than the cooldown (another host's clock) is ignored.
    """
    failed = read_failure(schema_dir, sub_id)
    if failed is None:
        return False
    return -COOLDOWN_SECONDS <= now - failed["at"] < COOLDOWN_SECONDS


# --- starting the refresher ---------------------------------------------------------------


def spawn_environ(environ: "Mapping[str, str]") -> "dict[str, str]":
    """Return the environment of a child a TAB or a command starts, from *environ*.

    The completion request and any refresh hand-off are removed, so the child
    runs its own mode instead of answering a TAB, and the path-list variables
    are given their kept spelling (``~`` expanded, a relative entry joined to
    this process's cwd, ``OTTOPATH``'s repeats collapsed), ``PYTHONPATH``'s
    entries too (the child runs in the workspace home, not this directory), as
    ``otto.utils.kept_path_spelling`` and ``collapse_path_list`` spell them.
    The one spelling of every child's environment: :func:`child_environ`
    (the refresher) and ``otto.config.completion_cache``'s live collect child.
    """
    env = dict(environ)
    for var in _STRIPPED_VARS:
        env.pop(var, None)
    for var in _PATH_VARS:
        if env.get(var):
            paths = [kept_path_spelling(p) for p in env[var].split(os.pathsep) if p]
            if var == "OTTOPATH":
                paths = collapse_path_list(paths)
            env[var] = os.pathsep.join(paths)
    if env.get("PYTHONPATH"):
        # The child runs in another directory: each entry made absolute, an empty
        # one (Python's "the current directory") the cwd it meant.
        env["PYTHONPATH"] = os.pathsep.join(
            kept_path_spelling(p) for p in env["PYTHONPATH"].split(os.pathsep)
        )
    return env


def child_environ(
    environ: "Mapping[str, str]", ids: "Iterable[str]", generation: str
) -> "dict[str, str]":
    """Return the refresher's environment: :func:`spawn_environ`, then *ids* and *generation*."""
    env = spawn_environ(environ)
    env[REFRESH_ENV_VAR] = "1"
    env[REFRESH_IDS_ENV_VAR] = ",".join(ids)
    env[GENERATION_ENV_VAR] = generation
    return env


_started: "list[Any]" = []
"""The refreshers this process started, held so none is reported as a leak: each outlives it."""


def started_one() -> bool:
    """Whether this process started a refresher: a TAB's process starts one at most.

    A TAB is a process of its own; its shim pass, the full CLI it hands
    over to and the queue after its answer are one TAB, so once any of them
    started a refresher the rest only file requests (maintainer, 2026-12-16:
    no burst of processes). It answers for the whole process, not one call:
    repeated in-process ``entry()`` calls (an embedding, a test) start one
    refresher between them, and file requests after it.
    """
    return bool(_started)


def spawn(
    workspace_dir: str,
    ids: "Iterable[str]",
    environ: "Mapping[str, str]",
    generation: str,
    *,
    ready_fd: "int | None" = None,
) -> "Any | None":
    """Start the refresher detached for *ids* under the lock *generation*; ``Popen`` or ``None``.

    The venv's ``otto`` in the workspace home, in its own session, with
    ``/dev/null`` for every stream and no inherited descriptor but
    *ready_fd* (the readiness pipe's write end, :func:`await_build` only).
    ``None`` when it could not start. Never raises.
    """
    import subprocess

    otto_bin = os.path.join(os.path.dirname(sys.executable), "otto")
    env = child_environ(environ, ids, generation)
    if ready_fd is not None:
        env[READY_FD_ENV_VAR] = str(ready_fd)
    try:
        os.makedirs(workspace_dir, exist_ok=True)
        child = subprocess.Popen(  # noqa: S603 - the venv's otto, fixed argv, no shell
            [otto_bin],
            env=env,
            cwd=os.path.abspath(workspace_dir),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
            pass_fds=() if ready_fd is None else (ready_fd,),
        )
    except (subprocess.SubprocessError, OSError, ValueError):
        return None
    _started.append(child)
    return child


def start(
    workspace_dir: str,
    ids: "list[str]",
    environ: "Mapping[str, str]",
    generation: str,
    ready_fd: "int | None" = None,
) -> "int | None":
    """Spawn the refresher under the claimed *generation* and hand it the lock; its pid.

    A spawn that fails releases the claim (``None``); a hand-off that finds the
    claim gone (taken over meanwhile) records *ids* as requests for the new
    holder.
    """
    lock = workspace_lock(workspace_dir)
    child = spawn(workspace_dir, ids, environ, generation, ready_fd=ready_fd)
    if child is None:
        lock.release(generation)
        return None
    if not lock.hand_to(generation, child.pid):
        request(workspace_dir, store_name(), ids)
    return child.pid


def _due_now(workspace_dir: str, ids: "Iterable[str]", now: float) -> "list[str]":
    directory = schema_dir(workspace_dir)
    return [i for i in dict.fromkeys(ids) if not in_cooldown(directory, i, now)]


def queue(
    workspace_dir: str,
    ids: "Iterable[str]",
    environ: "Mapping[str, str]",
    now: float,
    *,
    read_at: "float | None" = None,
) -> bool:
    """Have the refresher build *ids*, after a TAB's answer; ``True`` when this call started it.

    Ids in their cooldown are dropped. The lock is claimed (or a stale one
    taken over) and the refresher started under it; when the lock is held,
    or this TAB started a refresher already (:func:`started_one`: one TAB,
    one refresher, its hand-over to the full CLI included), the ids are
    recorded as requests for whoever holds it, or for the next TAB. Under the claimed
    lock an id whose record is no longer due is dropped too: a refresher that
    ran between the answer's read and this call refreshed it, and no second
    one is started for it; with *read_at* (when the reader read the records)
    one untouched since then is kept, since a reader found it missing or
    unreadable (:meth:`otto.subcache.NamesView.mark_unreadable`), not stale.
    With none left the claim is released through :func:`release_or_drain`,
    so a request another TAB filed while this held it starts the refresher
    instead of waiting for the next TAB.
    Never raises.
    """
    due_ids = _due_now(workspace_dir, ids, now)
    if not due_ids:
        return False
    lock = workspace_lock(workspace_dir)
    generation = None if started_one() else take(lock, now)
    if generation is None:
        request(workspace_dir, store_name(), due_ids)
        return False
    due_ids = _still_due(workspace_dir, due_ids, now, read_at)
    if not due_ids:
        return release_or_drain(lock, generation, workspace_dir, environ)
    return start(workspace_dir, due_ids, environ, generation) is not None


def release_or_drain(
    lock: DirLock, generation: str, workspace_dir: str, environ: "Mapping[str, str]"
) -> bool:
    """Release the claim *generation* of a holder that builds nothing; ``True``: refresher started.

    The release of a claim held for other work (:func:`queue` with nothing
    left due, ``otto cache clear`` while it removes): through
    :func:`release_unless_requested`, and when requests were filed while it
    was held, the refresher is started for them under the new claim, so none
    waits for the next TAB.
    """
    generation_or_none = release_unless_requested(lock, generation, workspace_dir)
    if generation_or_none is None:
        return False
    # Filed while this held the claim.
    return (
        start(workspace_dir, pending(workspace_dir, store_name()), environ, generation_or_none)
        is not None
    )


def _still_due(
    workspace_dir: str, ids: "list[str]", now: float, read_at: "float | None" = None
) -> "list[str]":
    """Return the *ids* whose record is absent or due at *now* (:func:`otto.subcache.due`).

    With *read_at*, also those whose record no build or check touched since
    then: the reader refused it, and only a rebuild renews it.
    """
    directory = schema_dir(workspace_dir)
    kept = []
    for sub_id in ids:
        record = read_record(record_path(directory, sub_id))
        try:
            spec = spec_of(sub_id)
        except KeyError:
            spec = None
        if (
            record is None
            or spec is None
            or due(record, spec, now) is not None
            or (read_at is not None and max(record.built_at, record.checked_at) <= read_at)
        ):
            kept.append(sub_id)
    return kept


def await_build(
    workspace_dir: str,
    ids: "Iterable[str]",
    environ: "Mapping[str, str]",
    deadline_at: float,
    *,
    wait_for: "Iterable[str] | None" = None,
    ready: "Callable[[list[str]], bool] | None" = None,
    spawn: bool = True,
) -> bool:
    """Have the refresher build *ids*; wait until *deadline_at* for *wait_for*; ``True``: started.

    *deadline_at* is a ``time.monotonic()`` instant; *wait_for* (default
    *ids*) is what the TAB needs now, the rest is built behind it. When this
    TAB takes the lock (*spawn* lets it: one TAB starts one refresher at
    most) it starts the refresher with *ids* and one readiness pipe, and
    waits on it (``select``) until every *wait_for* id is reported, the
    refresher exits or the deadline passes. When a refresher of this installation
    holds the lock, the ids are requested and *ready* polled every
    :data:`POLL_INTERVAL_SECONDS` with the *wait_for* ids not in their
    cooldown: the reader's own "would I accept these records now" (default:
    each record exists), so a record that
    exists but vouches for nothing (a test table another venv wrote) is
    waited for until it is rebuilt. A holder lets the lock go for an instant
    before it looks at the requests once more (:func:`release_unless_requested`),
    or for good, having died or handed nothing on: a free lock says nothing of
    who builds the ids next, so this TAB takes it and starts the refresher
    itself, unless the holder is back first, and then it waits on. One of
    another installation never builds
    them, so this returns at once. A lock found with no owner record is not
    waited on: after one more look (it may have been released between the
    two reads) the ids are requested and this returns; the stale-lock rule
    recovers a claimer that died. So does a TAB that may not spawn and finds
    the lock free. Ids in their cooldown are dropped. Never raises: the
    caller answers with whatever is there when this returns.
    """
    build = _due_now(workspace_dir, ids, time.time())
    if not build:
        return False
    waiting = [i for i in (build if wait_for is None else wait_for) if i in build]
    lock = workspace_lock(workspace_dir)
    store = store_name()
    spawn = spawn and not started_one()
    generation = take(lock, time.time()) if spawn else None
    owner = None if generation is not None else lock.owner()
    if spawn and generation is None and owner is None:
        generation = take(lock, time.time())  # released between the two reads: one more look
        owner = None if generation is not None else lock.owner()
    held = spawn and owner is not None
    if generation is None:
        if _readiness is not None and _readiness.serves(owner):
            # This TAB started the refresher: what it did not hand it is requested,
            # and the pipe says when each id is done, so no pass is polled.
            request(workspace_dir, store, [i for i in build if i not in _readiness.ids])
            _readiness.ids.update(build)
            _wait_ready(_readiness, set(waiting), deadline_at)
            return False
        request(workspace_dir, store, build)
        if held:
            # One more look: a holder that let the lock go before the request was
            # filed never saw it (release_unless_requested reads them after releasing).
            owner = lock.owner()
            if owner is None:
                generation = take(lock, time.time())
                owner = None if generation is not None else lock.owner()
    if generation is None:
        if not waiting or (owner.schema != store if owner is not None else not held):
            return False
        # Held a moment ago and now without an owner: its holder is taking it back.
        directory = schema_dir(workspace_dir)
        accepts = ready or (lambda ids: all(os.path.exists(record_path(directory, i)) for i in ids))

        taken: list[str] = []

        def settled() -> bool:
            # Built, or each id still wanted failed and is in its cooldown, or the lock is
            # free and this TAB took it (one that may not spawn has no one left to wait for).
            if accepts(waiting) or not _due_now(workspace_dir, waiting, time.time()):
                return True
            holder = lock.owner()
            if holder is not None:
                return holder.schema != store
            if not spawn or accepts(waiting):  # asked again: built just before it was let go
                return True
            claimed = take(lock, time.time())
            if claimed is not None:
                taken.append(claimed)
            return claimed is not None

        poll(settled, deadline_at - time.monotonic(), interval=POLL_INTERVAL_SECONDS)
        if not taken:
            return False
        generation = taken[0]
        try:
            # What the last holder built meanwhile, or failed to, is not built again.
            build = _due_now(workspace_dir, build, time.time())
            still = _still_due(workspace_dir, build, time.time())
            build = [i for i in build if i in still or (i in waiting and not accepts([i]))]
        except BaseException:
            lock.release(generation)
            raise
        waiting = [i for i in waiting if i in build]
        if not waiting:
            release_or_drain(lock, generation, workspace_dir, environ)
            return False
    try:
        read_end, write_end = os.pipe()
    except OSError:
        lock.release(generation)
        return False
    try:
        child_pid = start(workspace_dir, build, environ, generation, ready_fd=write_end)
    finally:
        os.close(write_end)  # the child holds the only write end now
    if child_pid is None:
        os.close(read_end)
        return False
    readiness = _Readiness(child_pid, read_end, build)
    _set_readiness(readiness)
    _wait_ready(readiness, set(waiting), deadline_at)
    return True


class _Readiness:
    """The readiness pipe of the refresher this process started: what it was handed and reported.

    Kept open across the passes of one TAB (:func:`otto.subcache.answer_with_builds`),
    so a later pass that needs an id waits on the pipe for it, as the first did,
    and never polls the records (each poll re-runs the answer). Closed at EOF,
    when the refresher exits, or when this process starts another.
    """

    __slots__ = ("buffered", "fd", "ids", "pid", "reported")

    def __init__(self, pid: int, fd: int, ids: "Iterable[str]") -> None:
        self.pid = pid
        self.fd: int | None = fd
        self.ids = set(ids)
        self.reported: set[str] = set()
        self.buffered = b""

    def serves(self, owner: "Owner | None") -> bool:
        """Whether this pipe is open and its refresher is *owner*, the lock's holder."""
        return (
            self.fd is not None
            and owner is not None
            and owner.pid == self.pid
            and owner.host == this_host()
        )

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


_readiness: "_Readiness | None" = None
"""The readiness pipe of the refresher this process started last, while it is open."""


def _set_readiness(readiness: "_Readiness | None") -> None:
    global _readiness  # noqa: PLW0603 - one per process: the TAB that started the refresher
    if _readiness is not None:
        _readiness.close()
    _readiness = readiness


def _wait_ready(readiness: _Readiness, waiting: "set[str]", deadline_at: float) -> None:
    """Read finished ids from the readiness pipe until *waiting* is reported, EOF or *deadline_at*.

    Every id the pipe reports is kept (:attr:`_Readiness.reported`), so one a
    later pass needs that finished meanwhile is not waited for again.
    """
    import select

    waiting = waiting - readiness.reported
    while waiting and readiness.fd is not None:
        remaining = deadline_at - time.monotonic()
        if remaining <= 0:
            return
        readable, _, _ = select.select([readiness.fd], [], [], remaining)
        if not readable:
            return
        chunk = os.read(readiness.fd, 4096)
        if not chunk:
            readiness.close()  # the refresher exited
            return
        readiness.buffered += chunk
        *lines, readiness.buffered = readiness.buffered.split(b"\n")
        done = {line.decode(errors="replace") for line in lines}
        readiness.reported |= done
        waiting -= done
