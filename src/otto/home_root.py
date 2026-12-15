"""otto's user-level home root and the default xdir: the one reader of ``OTTO_HOME``.

The home is ``$OTTO_HOME`` when that is set and non-empty, else ``~/.otto``,
with ``~`` expanded either way. Every path under the home starts here: the
workspace keying below it is :mod:`otto.config.home`'s, and the default run
tree, :func:`default_xdir`, is ``<home>/otto-xdir``. The amended contract is
that everything under the home is derived state otto may delete and rebuild,
EXCEPT ``otto-xdir/``, which holds run outputs and is pruned only by
``--log-days`` retention, inside itself, and ``tls/``, the per-user location a
``[monitor]`` table's certificate settings point at, which otto never creates.

Below each workspace's directory, every install of otto keeps its own entry
directory, named by :func:`install_dirname` from :func:`install_identity`: the one
derivation the completion cache's writers (``otto.config.completion_cache``)
and the completion shim (``otto._shim_complete``) both call, so the shim
always looks in the directory the writer used. What an entry there was built
from is its code (:func:`code_to_store`: the module files of otto and Typer it
ran, by content), which the shim and the full path check through one
function, :func:`code_is_current`.

A foundation leaf on purpose. The host layer (``Host.log_dest``) needs the
default xdir and sits below the configuration layer, so the owner lives down
here rather than being derived twice. It imports only :mod:`os`, :mod:`sys`
(always loaded) and :mod:`typing` at module level, because the completion shim
calls :func:`home_dir` and :func:`install_identity` on every TAB and must not pay
for :mod:`pathlib` (``.ruff.toml`` exempts this file from ``PTH``); the functions
that return a :class:`~pathlib.Path` import it when they run, and
:func:`install_dirname` and :func:`files_digest` import :mod:`hashlib` when
they run.
"""

import os
import sys
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

HOME_ENV_VAR = "OTTO_HOME"
"""The environment variable that relocates otto's home wholesale."""

XDIR_DIRNAME = "otto-xdir"
"""The directory under the home that is the default xdir (run outputs, never derived state)."""

_DEFAULT_HOME = os.path.join("~", ".otto")


def home_dir(environ: "Mapping[str, str]") -> str:
    """Return the home *environ* names: ``OTTO_HOME``, else ``~/.otto``, ``~`` expanded.

    The one derivation, over an injected environment so the completion shim
    can hand it the environment it was given. An empty ``OTTO_HOME`` counts as
    unset, as an empty ``OTTO_*`` variable does everywhere else in otto.
    """
    return os.path.expanduser(environ.get(HOME_ENV_VAR) or _DEFAULT_HOME)


def home_from_env() -> "Path | None":
    """Return ``$OTTO_HOME`` expanded, or ``None`` when it is unset or empty.

    The answer to "did ``OTTO_HOME`` decide the home", for a caller that labels
    where the home came from.
    """
    from pathlib import Path

    if not os.environ.get(HOME_ENV_VAR):
        return None
    return Path(home_dir(os.environ)).expanduser()


def otto_home() -> "Path":
    """Return otto's user-level home: ``$OTTO_HOME`` if set, else ``~/.otto``.

    PURE -- never creates the directory. Creation belongs to whoever writes
    into it, at the moment it writes, so a read-only code path (completion,
    ``--help``) can ask where the home *would* be without making one.

    Raises:
        RuntimeError: ``~`` cannot be resolved (no ``HOME`` and no passwd
            entry); :meth:`pathlib.Path.expanduser` refuses what
            :func:`os.path.expanduser` would leave unexpanded.
    """
    from pathlib import Path

    return Path(home_dir(os.environ)).expanduser()


def default_xdir() -> "Path":
    """Return the default xdir, ``<home>/otto-xdir``, for the CLI and library calls alike.

    Read per call, so a changed ``OTTO_HOME`` is a new answer. PURE: the
    directory is created by the first run that writes into it.
    """
    return otto_home() / XDIR_DIRNAME


def install_identity() -> dict[str, str]:
    """Return what tells this install of otto from another sharing the same home, by value.

    ``package``: the directory the ``otto`` package is imported from, as
    imported (this module's directory; no file is touched to find it).
    ``prefix``: ``sys.prefix``, the venv. ``python``: the interpreter's
    version. Two worktree venvs, a pipx copy and another otto version differ in
    at least one, and an entry one of them wrote describes ITS command tree and
    ITS test tables, never another's.

    The one decision of "this entry belongs to this install": it names the
    entry's directory (:func:`install_dirname`), is stored in the file by every
    writer (``otto.config.completion_cache.write_sections``) and compared by
    every reader, the full path's and the shim's; the test tables' ``env``
    (``otto.config.collected_tests.current_env``) takes its interpreter
    fields from it.

    It does not see an upgrade made in place (the same directory, venv and
    Python), nor one of Typer: what tells those apart is the code itself,
    which every entry records beside the identity (:func:`code_to_store`,
    checked by :func:`code_is_current`).
    """
    major, minor, micro = sys.version_info[:3]
    return {
        "package": os.path.dirname(__file__),
        "prefix": sys.prefix,
        "python": f"{major}.{minor}.{micro}",
    }


def install_dirname(identity: "dict[str, str] | None" = None) -> str:
    """Return the workspace home's directory for *identity*'s entry (default: this install's).

    ``install-`` and the first eight hex digits of the SHA-256 of the
    identity's fields, one per line, so two installs sharing a home keep
    separate entries instead of overwriting each other's. A collision is
    harmless: the stored identity is compared before anything is served.
    """
    import hashlib

    ident = install_identity() if identity is None else identity
    fields = "\n".join(ident[key] for key in ("package", "prefix", "python"))
    return f"install-{hashlib.sha256(fields.encode()).hexdigest()[:8]}"


CODE_PACKAGES = ("otto", "typer")
"""Each completion entry records the packages that build its command tree.

The cached command tree, every command, flag, default and completion row, is
built by otto's own modules and by Typer from them. Typer vendors click
(``typer._click``), so its modules are the click the tree is built with; otto
never imports the ``click`` distribution
(``tests/unit/shim/test_code_identity.py`` pins that), so a change to it
cannot change an entry."""

CODE_CHECK_SECONDS = 10 * 60
"""How long the ``code`` marker vouches for an entry's code (:func:`code_is_current`).

Between checks a reader reads no file of the code at all, so a TAB pays one
``stat`` of the marker; a check reads every file the entry's code record
lists. A change made in place is seen at most this long after the last check."""


MARKER_FILENAMES = {
    "names": "completion_cache.names.ok",
    "tests": "completion_cache.tests.ok",
    "code": "completion_cache.code.ok",
}


def marker_path(cache_dir: str, which: str) -> str:
    """Locate a completion marker for the shim, cache readers and maintenance."""
    return os.path.join(cache_dir, MARKER_FILENAMES[which])


def touch(path: str) -> bool:
    """Set *path*'s mtime to now, creating it empty if need be; ``False`` when it cannot be written.

    The one way a marker beside the cache is stamped: the shim's, the test
    tables' and the code check's. Not ``Path.touch``, which swallows a
    refused ``utime`` and reports success; not :mod:`contextlib`, which a TAB
    would pay to import.
    """
    try:
        os.utime(path, None)
    except FileNotFoundError:
        try:
            with open(path, "a", encoding="utf-8"):
                pass
        except OSError:
            return False
    except OSError:
        return False
    return True


def loaded_code_files() -> list[str]:
    """Collect the module files reachable from the command tree's packages.

    Python binds imported submodules on their parent package. Walk those
    bindings without invoking lazy attributes or importing unused children.
    Re-exports can lead back to a package already visited.
    """
    from importlib import import_module
    from types import ModuleType

    pending = [import_module(name) for name in CODE_PACKAGES]
    seen: set[ModuleType] = set()
    files: set[str] = set()
    while pending:
        module = pending.pop()
        if module in seen:
            continue
        seen.add(module)
        namespace = vars(module)
        path = namespace.get("__file__")
        if isinstance(path, str):
            files.add(path)
        pending.extend(
            child
            for child in tuple(namespace.values())
            if isinstance(child, ModuleType) and child.__name__.partition(".")[0] in CODE_PACKAGES
        )
    return sorted(files)


def files_digest(files: "list[str]") -> str:
    """Return the sha256 of *files*' paths and contents, in order: the code's one digest.

    Content, never a stat or a version: an upgrade, a downgrade or a patch
    made in place, in the same venv with the same Python
    (:func:`install_identity` unchanged), moves it however the files' mtimes
    and sizes come out, and a reinstall of the same files does not. A file
    that is gone, or cannot be read, is folded in by name, so its coming back
    moves the digest too. One ``open`` per file and no ``stat``: a network
    filesystem charges for each.
    """
    import hashlib

    h = hashlib.sha256()
    for path in files:
        try:
            fd = os.open(path, os.O_RDONLY)
        except FileNotFoundError:
            h.update(f"missing:{path}\n".encode())
            continue
        except OSError:
            h.update(f"unreadable:{path}\n".encode())
            continue
        try:
            chunks = []
            while chunk := os.read(fd, 1 << 20):
                chunks.append(chunk)
        except OSError:
            h.update(f"unreadable:{path}\n".encode())
            continue
        finally:
            os.close(fd)
        content = b"".join(chunks)
        h.update(f"{path}\0{len(content)}\0".encode())
        h.update(content)
    return h.hexdigest()


def code_on_disk() -> bool:
    """Whether otto runs from module files on disk, so a change to it can be read.

    False for otto imported from a zip archive: no file of it can be opened,
    and an entry it wrote would never go stale.
    """
    return os.path.isfile(__file__)


def _code_record(stored: object) -> "tuple[list[str], str] | None":
    """Return ``(files, digest)`` when *stored* is a code record, else ``None``."""
    if not isinstance(stored, dict):
        return None
    files, digest = stored.get("files"), stored.get("digest")
    if not isinstance(digest, str) or not isinstance(files, list):
        return None
    if not all(isinstance(path, str) for path in files):
        return None
    return files, digest


def code_is_current(stored: object, marker: str, now: float) -> bool:
    """Whether *stored*, an entry's code record, still describes the code on disk.

    The one decision every reader of a completion entry makes about its
    code: the shim (``otto._shim_complete``, in its ``names`` stat leg), the
    full path (``otto.config.completion_cache``, before trusting a byte of
    the file) and the writer, before it keeps what the file holds. *stored*
    is the file's ``"code"`` (:func:`code_to_store`); *marker* the ``code``
    marker beside it. A marker younger than :data:`CODE_CHECK_SECONDS` at
    *now* (not dated after it) vouches for the record with no file of the
    code read. Otherwise the record's files are digested again
    (:func:`files_digest`), and the marker is stamped when the digest
    matches: a check is recorded only when it vouches for the entry. A
    missing or malformed record is never current.
    """
    record = _code_record(stored)
    if record is None:
        return False
    try:
        age = now - os.stat(marker).st_mtime
    except OSError:
        age = -1.0
    if 0 <= age < CODE_CHECK_SECONDS:
        return True
    files, digest = record
    if files_digest(files) != digest:
        return False
    touch(marker)
    return True


# Class syntax evaluates annotations through annotationlib on Python 3.15,
# importing ast on every TAB even though only writers build this result.
CodeToStore = NamedTuple("CodeToStore", [("record", dict[str, object]), ("read", bool)])  # noqa: UP014
"""A completion entry's code record and whether the writer read its files."""


def code_to_store(kept: object) -> CodeToStore:
    """Return the code record a writer stores, and whether it read the code to make it.

    *kept* is the record of the entry the writer keeps sections of, already
    found current (:func:`code_is_current`), or ``None`` when it keeps
    nothing. The record covers the code that built every section the file
    will hold: this process's (:func:`loaded_code_files`) and the kept
    record's, so ``{"files": <sorted union>, "digest": <its digest>}``. When
    this process ran no file the kept record lacks, the kept record is
    returned as it is: nothing is read, and the marker's window is left as
    it was, so rebuilds coming faster than the window never put the next
    check off. Otherwise the union is read, and the caller stamps the marker
    after writing it.
    """
    files = loaded_code_files()
    record = _code_record(kept)
    if record is not None:
        known, digest = record
        if set(known).issuperset(files):
            return CodeToStore({"files": known, "digest": digest}, False)
        files = sorted(set(known).union(files))
    return CodeToStore({"files": files, "digest": files_digest(files)}, True)
