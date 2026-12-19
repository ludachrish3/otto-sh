"""The test suite's caches: one named entry each, switched off and cleared by name.

The caches this module names are the entries of :data:`CACHES`: the ones the
suite itself fills and serves from between or within runs. An entry says what
the cache holds, where all of its state lives and what a run does without it,
so that each one can be

* **switched off for a run**: ``OTTO_TEST_CACHE_OFF=bytecode,<name>`` (or
  ``all``) in the environment. :func:`enabled` is the one reader of that
  variable; a site that serves from a cache asks it, by name, and nothing else
  reads the variable. A name that is not an entry is an error, not a cache
  silently left on;
* **cleared**: ``make test-cache-clear CACHE=<name>`` (or ``CACHE=all``)
  removes exactly the entry's :attr:`SuiteCache.locations`;
* **inspected**: ``make test-cache-status`` prints each entry's state, size
  and location;
* **located**: ``python -m tests._fixtures.suite_caches path <name>`` prints
  the directory a run keeps the entry in under this environment
  (:func:`kept_at`). CI's cache steps ask it, so the directory they restore
  and save is decided here and nowhere else.

Not every mechanism by which a run reuses an earlier one's work is an entry.
The BusyBox artifact cache (``tests/_fixtures/busybox.py``) holds downloaded,
hash-verified inputs, not something a run computed, and keeps its own
``OTTO_BUSYBOX_CACHE``; pytest's ``.pytest_cache`` is pytest's, with its own
``-p no:cacheprovider`` and ``--cache-clear``; the import budget's base
records (``scripts/import_budget_delta.py``) are validated and keyed by that
script.

A cache is added by adding its entry here and asking :func:`enabled` at the
site that serves from it, never by a switch of its own.

Imports only the standard library, :mod:`tests._ambient_env` and
:mod:`scripts.source_mtimes` (both standard library only): ``tests/conftest.py`` imports this module
above its colour block, before anything from otto, typer, click or rich may be
imported (the same constraint as :mod:`tests._fixtures.paths`).
"""

import argparse
import os
import shutil
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from scripts.source_mtimes import RewriterNotFoundError, rewriter_digest
from tests._ambient_env import ambient

OFF_VARIABLE = "OTTO_TEST_CACHE_OFF"
"""The environment variable naming the caches a run goes without, comma-separated."""

ALL = "all"
"""The word that stands for every entry, in :data:`OFF_VARIABLE` and on the command line."""


@dataclass(frozen=True)
class SuiteCache:
    """One cache of the test suite."""

    name: str
    """What the cache is called in :data:`OFF_VARIABLE` and on the command line."""

    holds: str
    """What it stores, and what a run saves by it."""

    when_off: str
    """What a run does in its place."""

    locations: "Callable[[Mapping[str, str]], list[Path]]"
    """Every path that holds the cache's state under an environment: clearing removes these."""

    kept: "Callable[[Mapping[str, str]], Path | None]" = lambda environ: None
    """The directory within :attr:`locations` that a run keeps the cache in; ``None``: memory."""

    redirect: "Callable[[Mapping[str, str]], str | None]" = lambda environ: None
    """Where an environment sends the cache's state in place of :attr:`locations`, if it does.

    A redirect is the caller's directory: a run uses it, and clearing leaves it alone.
    """


def user_cache_base(environ: "Mapping[str, str]") -> Path:
    """The user's cache directory: ``$XDG_CACHE_HOME``, else ``~/.cache``, else the temp dir."""
    try:
        return Path(environ.get("XDG_CACHE_HOME") or "~/.cache").expanduser()
    except RuntimeError:
        # No $HOME and no pwd entry for this uid (scratch container, pruned
        # passwd file). The bytecode prefix is resolved at conftest IMPORT, so
        # an escaping exception would abort the session, not fail a test.
        return Path(tempfile.gettempdir())


def bytecode_root(environ: "Mapping[str, str]") -> Path:
    """The directory that keeps the suite's bytecode between runs: a tree per pytest in it."""
    return user_cache_base(environ) / "otto" / "pytest-pycache"


def bytecode_prefix(environ: "Mapping[str, str]") -> Path:
    """Where the suite's bytecode is kept between runs under the pytest this interpreter imports.

    A tree of its own under :func:`bytecode_root`, named by the digest of that
    pytest's code (:func:`scripts.source_mtimes.rewriter_digest`), the one CI's
    manifest is trusted under too. The root is shared by every checkout and run
    on the machine, and pytest validates a module it rewrote by the test's time
    and size alone: a pytest whose rewriter changed under the same version
    would otherwise run the modules the one before it rewrote. The same code
    installed in two venvs is one pytest, and shares a tree.
    """
    return bytecode_root(environ) / f"pytest-{rewriter_digest()[:16]}"


def _bytecode_redirect(environ: "Mapping[str, str]") -> "str | None":
    """An inherited ``PYTHONPYCACHEPREFIX``, unless it names the suite's own directory."""
    inherited = environ.get("PYTHONPYCACHEPREFIX")
    if not inherited or Path(inherited) == bytecode_prefix(environ):
        return None
    return inherited


BYTECODE = SuiteCache(
    name="bytecode",
    holds=(
        "compiled test and product modules and pytest's rewritten test modules, "
        "kept between runs (collection is about four times faster warm)"
    ),
    when_off="compiles into a private directory that is removed when the run ends",
    locations=lambda environ: [bytecode_root(environ)],
    kept=bytecode_prefix,
    redirect=_bytecode_redirect,
)

VERB_MENU = SuiteCache(
    name="verb-menu",
    holds=(
        "each class's exposed methods (the host verb menu is built from them), "
        "for one completion-cache write of the shim tests (tests/_fixtures/verb_menu.py); "
        "checked against live discovery when the block ends"
    ),
    when_off="discovers the verbs on every request, as the product does",
    locations=lambda environ: [],
)

CACHES: "dict[str, SuiteCache]" = {cache.name: cache for cache in [BYTECODE, VERB_MENU]}
"""Every cache of the suite, by name."""


class UnknownCacheError(ValueError):
    """A name that is not an entry of :data:`CACHES`."""

    def __init__(self, names: "Sequence[str]", where: str) -> None:
        known = ", ".join([*CACHES, ALL])
        super().__init__(f"{where} names no test cache: {', '.join(names)} (known: {known})")


def _resolved(names: "Sequence[str]", where: str) -> "list[str]":
    """*names* as entry names, ``all`` expanded; an unknown one raises."""
    unknown = [name for name in names if name not in CACHES and name != ALL]
    if unknown:
        raise UnknownCacheError(unknown, where)
    if ALL in names:
        return list(CACHES)
    return list(dict.fromkeys(names))


def switched_off(environ: "Mapping[str, str] | None" = None) -> "list[str]":
    """The caches *environ* switches off, in the order it names them.

    With no *environ*, the session's: read through :func:`tests._ambient_env.ambient`,
    because the root conftest strips every ``OTTO_*`` variable that module does not
    declare, in the controller before its workers start. Undeclared, the switch
    reached the conftest's import and nothing after it.
    """
    value = ambient(OFF_VARIABLE, "") if environ is None else environ.get(OFF_VARIABLE, "")
    names = [word.strip() for word in value.split(",") if word.strip()]
    return _resolved(names, OFF_VARIABLE)


def enabled(name: str, environ: "Mapping[str, str] | None" = None) -> bool:
    """Whether the cache called *name* serves this run."""
    if name not in CACHES:
        raise UnknownCacheError([name], "enabled()")
    return name not in switched_off(environ)


def kept_at(name: str, environ: "Mapping[str, str] | None" = None) -> "Path | None":
    """The directory a run keeps the cache called *name* in; ``None`` for one kept in memory.

    Where *environ* redirects the cache (an inherited ``PYTHONPYCACHEPREFIX``
    for ``bytecode``), that is the directory: it is the one runs use.
    """
    if name not in CACHES:
        raise UnknownCacheError([name], "kept_at()")
    environ = os.environ if environ is None else environ
    cache = CACHES[name]
    redirected = cache.redirect(environ)
    if redirected:
        return Path(redirected)
    return cache.kept(environ)


def session_bytecode_prefix(
    environ: "Mapping[str, str] | None" = None,
) -> "tuple[str, bool]":
    """The ``PYTHONPYCACHEPREFIX`` for this session, and whether it is this session's to remove.

    A prefix already in the environment wins in either state: it is a caller's
    redirect, or the one this session's controller exported to its workers and
    children (the two cannot be told apart, so a caller who sets one chooses
    the directory, switch or no switch). Otherwise the kept cache, or with
    ``bytecode`` switched off a
    new private directory, which the process that made it removes when the
    session ends.
    """
    environ = os.environ if environ is None else environ
    off = switched_off(environ)  # first: a misspelt name stops the run in either case
    inherited = environ.get("PYTHONPYCACHEPREFIX")
    if inherited:
        # Before any home lookup, which kept_at needs to tell a redirect from
        # the suite's own directory: a session with no home still honours it.
        # kept_at gives the same directory (tests/unit/test_cache_registry.py).
        return inherited, False
    if BYTECODE.name not in off:
        return str(kept_at(BYTECODE.name, environ)), False
    return tempfile.mkdtemp(prefix="otto-pytest-pycache-off-"), True


def _size(path: Path) -> "tuple[int, int]":
    """The files under *path* and their bytes; ``(0, 0)`` when it is absent."""
    files = size = 0
    for dirpath, _, names in os.walk(path):
        for name in names:
            try:
                size += (Path(dirpath) / name).lstat().st_size
            except OSError:
                continue
            files += 1
    return files, size


def status_lines(environ: "Mapping[str, str] | None" = None) -> "list[str]":
    """One block per cache: its state, what it holds, and each location with its size."""
    environ = os.environ if environ is None else environ
    off = switched_off(environ)
    lines = []
    for cache in CACHES.values():
        lines.append(f"{cache.name}: {'off' if cache.name in off else 'on'}")
        lines.append(f"  holds: {cache.holds}")
        lines.append(f"  when off: {cache.when_off}")
        paths = cache.locations(environ)
        for path in paths:
            files, size = _size(path)
            lines.append(f"  {path}: {files} files, {size / 1e6:.1f} MB")
        if not paths:
            lines.append("  kept in memory only: nothing on disk to clear")
        redirected = cache.redirect(environ)
        kept = cache.kept(environ)
        if redirected:
            lines.append(
                f"  this environment sends it to {redirected}: "
                "runs use that directory, and clearing leaves it alone"
            )
        elif kept is not None and kept not in paths:
            lines.append(f"  runs under this interpreter's pytest keep it in {kept}")
    return lines


def clear(names: "Sequence[str]", environ: "Mapping[str, str] | None" = None) -> "list[Path]":
    """Remove the state of each cache in *names* (``all`` for every one); the paths removed.

    A location is shared by every run on the machine, so another run may be
    writing into it meanwhile, and a directory that gained a file during its
    removal cannot be removed. That is not an error here: everything that can
    go is removed, the location is left out of the result, and :func:`left`
    names it.
    """
    environ = os.environ if environ is None else environ
    removed = []
    for name in _resolved(names, "clear"):
        for path in CACHES[name].locations(environ):
            if path.is_symlink() or path.is_file():
                path.unlink()
            elif path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
                if path.exists():
                    continue
            else:
                continue
            removed.append(path)
    return removed


def left(names: "Sequence[str]", environ: "Mapping[str, str] | None" = None) -> "list[Path]":
    """The locations of the caches in *names* that hold state: after :func:`clear`, what it left."""
    environ = os.environ if environ is None else environ
    return [
        path
        for name in _resolved(names, "left")
        for path in CACHES[name].locations(environ)
        if path.is_symlink() or path.exists()
    ]


def main(argv: "Sequence[str] | None" = None) -> int:
    """``status`` and ``clear NAME...`` (the two make targets), and ``path NAME``."""
    parser = argparse.ArgumentParser(prog="python -m tests._fixtures.suite_caches")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="each cache's state, size and location")
    clearing = commands.add_parser("clear", help="remove the named caches' state")
    clearing.add_argument("names", nargs="+", metavar="NAME", help=f"a cache, or {ALL!r}")
    locating = commands.add_parser("path", help="the directory a run keeps the named cache in")
    locating.add_argument("name", metavar="NAME", help="a cache")
    args = parser.parse_args(argv)
    try:
        if args.command == "status":
            print("\n".join(status_lines()))  # noqa: T201 — a command's output
            return 0
        if args.command == "path":
            kept = kept_at(args.name)
            if kept is None:
                print(f"{args.name} keeps nothing on disk", file=sys.stderr)  # noqa: T201
                return 1
            print(kept)  # noqa: T201 — a command's output
            return 0
        removed = clear(args.names)
        remaining = left(args.names)
    except (UnknownCacheError, RewriterNotFoundError) as error:
        print(error, file=sys.stderr)  # noqa: T201 — a command's output
        return 2
    for path in removed:
        print(f"removed {path}")  # noqa: T201 — a command's output
    for path in remaining:
        print(  # noqa: T201 — a command's output
            f"could not remove {path}: {_size(path)[0]} files left. They were written "
            "during the clear (another run is compiling there) or are not yours to "
            "delete; clear again when no test run is going.",
            file=sys.stderr,
        )
    if remaining:
        return 1
    if not removed:
        print("nothing to remove")  # noqa: T201 — a command's output
    return 0


if __name__ == "__main__":
    sys.exit(main())
