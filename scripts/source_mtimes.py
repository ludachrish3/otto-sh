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
* content changed, or a file the manifest does not know: the file gets a time
  later than every time any manifest in this cache's history has recorded
  (:data:`HIGH_WATER`), so no bytecode already in the cache can match it,
  whatever its size, and it is compiled afresh.

The manifest is rewritten at once to describe the tree as it now stands, which
is the tree every ``.pyc`` written from here on is stamped against.

**Why a stale hit cannot happen.** A ``.pyc`` for path *p* stamped with time
*t* is only ever served to a source at *p* whose time is *t*. Times are handed
out by this function alone, and for one path a time is handed to one content
only: an equal content gets its old time, any other content gets a time above
the high-water mark, which never goes down. A manifest that is missing,
unreadable or of another :data:`VERSION` is ignored, and every file then
counts as changed. The cache directory travels as one unit (manifest and
bytecode together), and clearing the ``bytecode`` cache removes both.

Standard library only, so CI can run it before anything is installed.
"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

VERSION = 1
"""The manifest's layout; a manifest of another version is ignored."""

MANIFEST_NAME = "source-mtimes.json"
"""The manifest's file name; CI keeps it directly under the bytecode cache directory."""

HIGH_WATER = "high_water_ns"
"""The manifest key holding the latest time any manifest of this cache has recorded."""

_SECOND_NS = 1_000_000_000


def tracked_sources(root: Path) -> "list[str]":
    """Return the Python sources git tracks under *root*, relative to it."""
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--", "*.py"],  # noqa: S607 -- `git` via PATH
        cwd=root,
        capture_output=True,
        check=True,
    ).stdout
    return sorted(os.fsdecode(name) for name in listed.split(b"\0") if name)


def _read(manifest: Path) -> "tuple[dict[str, list], int]":
    """Return the manifest's file records and high-water mark; empty when it cannot be trusted."""
    try:
        data = json.loads(manifest.read_text())
        if data["version"] != VERSION:
            return {}, 0
        files, high_water = data["files"], data[HIGH_WATER]
        if not isinstance(files, dict) or not isinstance(high_water, int):
            return {}, 0
    except (OSError, ValueError, KeyError, TypeError):
        return {}, 0
    return files, high_water


def sync(root: Path, manifest: Path, now_ns: "int | None" = None) -> "tuple[int, int]":
    """Restore or renew each tracked source's time under *root*; ``(restored, renewed)``.

    *now_ns* is the clock reading, for a test to fix.
    """
    recorded, high_water = _read(manifest)
    now_ns = time.time_ns() if now_ns is None else now_ns
    # Whole seconds: a .pyc records the source's time in seconds, so a renewed
    # time must differ from every recorded one in its seconds.
    renewed_ns = (max(now_ns, high_water) // _SECOND_NS + 1) * _SECOND_NS
    files: "dict[str, list]" = {}
    restored = renewed = 0
    for name in tracked_sources(root):
        path = root / name
        try:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            continue  # tracked but absent from the work tree
        known = recorded.get(name)
        if (
            isinstance(known, list)
            and len(known) == len(("digest", "time"))
            and known[0] == digest
            and isinstance(known[1], int)
        ):
            mtime_ns = known[1]
            restored += 1
        else:
            mtime_ns = renewed_ns
            renewed += 1
        os.utime(path, ns=(mtime_ns, mtime_ns))
        files[name] = [digest, mtime_ns]
    manifest.parent.mkdir(parents=True, exist_ok=True)
    scratch = manifest.with_name(manifest.name + ".tmp")
    scratch.write_text(
        json.dumps(
            {"version": VERSION, HIGH_WATER: max(high_water, renewed_ns), "files": files},
            sort_keys=True,
        )
    )
    scratch.replace(manifest)
    return restored, renewed


def main(argv: "Sequence[str] | None" = None) -> int:
    """``sync --manifest FILE``: apply the manifest to the checkout and rewrite it."""
    parser = argparse.ArgumentParser(prog="scripts/source_mtimes.py")
    parser.add_argument("command", choices=["sync"])
    parser.add_argument(
        "--manifest",
        type=Path,
        required=True,
        help=f"the manifest, {MANIFEST_NAME} in the bytecode cache directory",
    )
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="the checkout")
    args = parser.parse_args(argv)
    manifest = args.manifest.expanduser()
    restored, renewed = sync(args.root.resolve(), manifest)
    print(
        f"{restored} unchanged sources given their recorded time, "
        f"{renewed} changed or new given a fresh one ({manifest})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
