"""Give unchanged sources the modification times a restored bytecode cache was written under.

Python and pytest both decide whether a cached ``.pyc`` still stands for its
source by the source's modification time and size. A fresh checkout stamps
every file with the time of the checkout, so a bytecode cache restored into it
(CI's: the test suite's ``bytecode`` cache directory, see
``tests/_fixtures/suite_caches.py``) misses on every file
and collection pays the cold cost. :func:`sync` closes that gap without
reading or writing a single ``.pyc``: the validation stays Python's and
pytest's own.

A manifest kept INSIDE the cache directory records, for each tracked Python
source, the SHA-256 of its content and the modification time it had when the
cache's bytecode was written. :func:`sync` then, for every tracked source:

* content equal to the manifest's: the file gets the recorded time back, so
  bytecode compiled from this same content is found current;
* content changed, or a file the manifest does not know: the file gets the
  next time of a counter (:data:`HIGH_WATER`) that only goes up, so no
  bytecode already in the cache can match it, whatever its size, and it is
  compiled afresh.

The manifest is rewritten at once to describe the tree as it now stands, which
is the tree every ``.pyc`` written from here on is stamped against.

**Why a stale hit cannot happen.** A ``.pyc`` stamped with time *t* is only
ever served to a source whose time is *t*, and:

* *One time, one content.* The counter hands each time out once, a whole
  second apart, so no two files and no two contents of one file ever carry
  the same time. A copy of a source that keeps its time (``shutil.copy2``
  into a temporary directory, say) therefore cannot be mistaken for a copy of
  another source of the same size made at the same path.
* *No clock writes these times.* The counter starts at :data:`EPOCH_NS`, in
  2001, and stays at least :data:`CLOCK_MARGIN_NS` behind the clock. A file
  written during the job, by an editor, a test or a generator, carries the
  clock's time and so never one the manifest records.
* *No sum reaches them either.* Each sync that hands out new times first
  skips :data:`SYNC_GAP_NS`, so a recorded time moved by a test (a second
  added to make a file look newer, then taken off again) lands on a time the
  counter never gives to that file.
* *The record comes first.* The manifest is written before any file's time
  is set, so a sync that dies part-way leaves files with the clock's time
  and a counter that has already moved on; no time is handed out twice.
* *Bytecode stands only under its manifest.* A manifest that is missing,
  unreadable, of another :data:`VERSION` or too close to the clock is not
  trusted: every bytecode file in the cache directory (``.pyc``, and the
  ``.pyo`` pytest writes under ``python -O``) is deleted and the counter
  starts again. Under a trusted one, every such file that is not the bytecode
  of a tracked source is deleted too: a generated or untracked file, a test's
  scratch copy and an installed package get their times from elsewhere, and
  nothing here can answer for them. The cache directory travels as one unit (manifest and
  bytecode together), and clearing the ``bytecode`` cache removes both.
* *Only bytecode validated by time is carried.* A hash-based ``.pyc``
  (PEP 552) is deleted, a tracked source's too, checked or unchecked: Python
  compares no time for it, so a new time cannot retire it. Nothing here
  writes one; the default compile and pytest's rewriter both stamp the time.

What is left is what Python's own check cannot see either: a source given
another content AND the recorded time by hand (``touch -d``), compiled with
no sync in between, and then put back. Every job syncs before it compiles.

:func:`prune` is for the other end of a job, before the cache directory is
saved: it deletes what the next :func:`sync` would delete, by the same rule,
so a saved cache holds no bytecode that is thrown away on arrival.

Standard library only, so CI can run it before anything is installed.
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

VERSION = 2
"""The manifest's layout; a manifest of another version is not trusted."""

MANIFEST_NAME = "source-mtimes.json"
"""The manifest's file name, directly under the bytecode cache directory."""

HIGH_WATER = "high_water_ns"
"""The manifest key holding the counter: the latest time this cache has handed out."""

_SECOND_NS = 1_000_000_000

EPOCH_NS = 1_000_000_000 * _SECOND_NS
"""Where the counter starts (September 2001): no clock of today writes such a time."""

CLOCK_MARGIN_NS = 24 * 60 * 60 * _SECOND_NS
"""How far behind the clock the counter must stay for its manifest to be trusted."""

SYNC_GAP_NS = 60 * 60 * _SECOND_NS
"""What the counter skips before a sync's first new time, out of reach of a small sum."""

BYTECODE_SUFFIXES = (".pyc", ".pyo")
"""What a cached module's file ends in: the interpreter's, and pytest's for a
module it rewrote under ``python -O`` (it names those ``.pyo``)."""


def tracked_sources(root: Path) -> "list[str]":
    """Return the Python sources git tracks under *root*, relative to it."""
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--", "*.py"],  # noqa: S607 -- `git` via PATH
        cwd=root,
        capture_output=True,
        check=True,
    ).stdout
    return sorted(os.fsdecode(name) for name in listed.split(b"\0") if name)


def _read(manifest: Path) -> "tuple[dict[str, list], int] | None":
    """Return the manifest's file records and counter; ``None`` when it cannot be trusted."""
    try:
        data = json.loads(manifest.read_text())
        if data["version"] != VERSION:
            return None
        files, high_water = data["files"], data[HIGH_WATER]
        if not isinstance(files, dict) or not isinstance(high_water, int):
            return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if high_water < EPOCH_NS:
        return None
    return files, high_water


_CACHED_NAME = re.compile(
    r"(?P<stem>.+?)"
    r"\.[^.]+?"  # the interpreter's cache tag, which holds no dot
    r"(?:-pytest-[^-]+)?"  # pytest's, for a module it rewrote: its version, dots and all
    r"(?:\.opt-[^.]+)?"  # an optimisation level
    r"(?:" + "|".join(re.escape(suffix) for suffix in BYTECODE_SUFFIXES) + r")"
)
"""A cached module's file name: ``<stem>.<tag>[-pytest-<version>][.opt-<level>].pyc``."""


def source_name(cached: str) -> "str | None":
    """Return the source file name a cache file named *cached* is the bytecode of.

    Only the tag and the suffix are taken off, so ``a.b.cpython-310.pyc`` is
    ``a.b.py``'s and never ``a.py``'s. ``None`` for a name no compiler gives
    a cache file: nothing can say whose bytecode that is.
    """
    named = _CACHED_NAME.fullmatch(cached)
    return named["stem"] + ".py" if named else None


def hash_based(cached: Path) -> bool:
    """Whether the cache file *cached* is validated by its source's hash, or by nothing.

    PEP 552: the four bytes after the magic number are a flags word, and its
    lowest bit marks a pyc that carries a hash of its source where another
    carries the source's time and size. Python reads no time for such a file:
    it serves an unchecked one whatever the source says, and a checked one as
    well under ``--check-hash-based-pycs never``. A file too short to hold
    the word is no bytecode Python would load, and is not one of these.
    """
    try:
        with cached.open("rb") as file:
            header = file.read(8)
    except OSError:
        return False
    return len(header) == len(bytes(8)) and bool(int.from_bytes(header[4:], "little") & 1)


def _prune(cache: Path, governed: "set[Path]") -> int:
    """Delete every bytecode file under *cache* that the times of *governed* do not validate.

    That is the bytecode of any source not in *governed*, and every
    :func:`hash_based` file, which no time validates.

    A cache directory mirrors absolute source paths: ``<cache>/a/b/m.<tag>.pyc``
    is the bytecode of ``/a/b/m.py``, whatever the tag (the interpreter's, or
    pytest's for a rewritten test module) and whichever of
    :data:`BYTECODE_SUFFIXES` it ends in. Returns how many were deleted.
    """
    deleted = 0
    for dirpath, _, names in os.walk(cache):
        mirrored = Path(os.sep) / Path(dirpath).relative_to(cache)
        for name in names:
            if not name.endswith(BYTECODE_SUFFIXES):
                continue
            source = source_name(name)
            if (
                source is None
                or mirrored / source not in governed
                or hash_based(Path(dirpath, name))
            ):
                Path(dirpath, name).unlink(missing_ok=True)
                deleted += 1
    return deleted


def _carry_on(
    root: Path, cache: Path, names: "list[str]", now_ns: int
) -> "tuple[tuple[dict[str, list], int] | None, int]":
    """Leave in *cache* only the bytecode its manifest accounts for.

    That is none when the manifest is not trusted, and otherwise the bytecode
    of the tracked sources *names* under *root*. Returns the trusted
    manifest's records and counter (``None`` when it is not trusted) and how
    many bytecode files were deleted. :func:`sync` and :func:`prune` both
    decide here, so what one keeps the other keeps.
    """
    trusted = _read(cache / MANIFEST_NAME)
    # Every tracked source may need a new time: the counter must be able to
    # hand them all out and still be a clear margin behind the clock.
    room_ns = SYNC_GAP_NS + len(names) * _SECOND_NS
    if trusted is not None and trusted[1] + room_ns > now_ns - CLOCK_MARGIN_NS:
        trusted = None
    deleted = _prune(cache, set() if trusted is None else {root / name for name in names})
    return trusted, deleted


def prune(root: Path, cache: Path, now_ns: "int | None" = None) -> int:
    """Delete from *cache* the bytecode the next :func:`sync` would delete; how many files.

    For the end of a job, before the cache directory is saved: the run has by
    then compiled the standard library, the installed packages and its own
    scratch files into the directory, and none of that survives the sync of
    the job that restores it. The manifest and the sources' times are left as
    they are.
    """
    now_ns = time.time_ns() if now_ns is None else now_ns
    return _carry_on(root, cache, tracked_sources(root), now_ns)[1]


def sync(root: Path, cache: Path, now_ns: "int | None" = None) -> "tuple[int, int]":
    """Restore or renew each tracked source's time under *root*; ``(restored, renewed)``.

    *cache* is the bytecode cache directory, which holds the manifest; *root*
    must be the path the sources are imported by (the action passes none, so
    the working directory);
    *now_ns* is the clock reading, for a test to fix.
    """
    manifest = cache / MANIFEST_NAME
    now_ns = time.time_ns() if now_ns is None else now_ns
    names = tracked_sources(root)
    trusted, _ = _carry_on(root, cache, names, now_ns)
    if trusted is None:
        trusted = {}, EPOCH_NS
    recorded, high_water = trusted
    next_ns = high_water + SYNC_GAP_NS
    files: "dict[str, list]" = {}
    restored = renewed = 0
    for name in names:
        try:
            digest = hashlib.sha256((root / name).read_bytes()).hexdigest()
        except OSError:
            continue  # tracked but absent from the work tree
        known = recorded.get(name)
        if (
            isinstance(known, list)
            and len(known) == len(("digest", "time"))
            and known[0] == digest
            and isinstance(known[1], int)
            and EPOCH_NS < known[1] <= high_water
        ):
            mtime_ns = known[1]
            restored += 1
        else:
            # Whole seconds: a .pyc records the source's time in seconds.
            next_ns += _SECOND_NS
            mtime_ns = next_ns
            renewed += 1
        files[name] = [digest, mtime_ns]
    if renewed:
        high_water = next_ns
    # The record first, the times after: see "The record comes first" above.
    cache.mkdir(parents=True, exist_ok=True)
    scratch = manifest.with_name(manifest.name + ".tmp")
    scratch.write_text(
        json.dumps({"version": VERSION, HIGH_WATER: high_water, "files": files}, sort_keys=True)
    )
    scratch.replace(manifest)
    for name, (_, mtime_ns) in files.items():
        os.utime(root / name, ns=(mtime_ns, mtime_ns))
    return restored, renewed


def main(argv: "Sequence[str] | None" = None) -> int:
    """``sync --cache DIR`` before a run, ``prune --cache DIR`` before the cache is saved."""
    parser = argparse.ArgumentParser(prog="scripts/source_mtimes.py")
    parser.add_argument(
        "command",
        choices=["sync", "prune"],
        help="sync: apply the cache's manifest to the checkout and rewrite it; "
        "prune: delete the bytecode the next sync would delete, and nothing else",
    )
    parser.add_argument(
        "--cache",
        type=Path,
        required=True,
        help=f"the bytecode cache directory; its manifest is {MANIFEST_NAME}, and "
        "its bytecode files are deleted when that manifest cannot be trusted",
    )
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="the checkout")
    args = parser.parse_args(argv)
    cache = args.cache.expanduser()
    root = args.root.resolve()
    if args.command == "prune":
        print(f"{prune(root, cache)} bytecode files of no tracked source deleted from {cache}")
        return 0
    restored, renewed = sync(root, cache)
    print(
        f"{restored} unchanged sources given their recorded time, "
        f"{renewed} changed or new given a fresh one ({cache / MANIFEST_NAME})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
