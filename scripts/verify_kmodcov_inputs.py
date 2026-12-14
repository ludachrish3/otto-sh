#!/usr/bin/env python3
"""Check a downloaded kmodcov inputs release against the committed pins.

Usage::

    python3 scripts/verify_kmodcov_inputs.py PINS SERVED DEST

*PINS* is ``tests/_fixtures/kmodcov_guest_pins.json``, whose ``inputs`` maps
each input's name to its sha256. *SERVED* is the directory the release was
downloaded into. GitHub may rename an asset whose name has a character such
as ``+``, so each served file is matched to its pinned name by sha256 and
copied into *DEST* under that name. Any missing, extra or unmatched file, or
two served files with the same bytes, is refused and nothing is trusted.
"""

import hashlib
import json
import shutil
import sys
from pathlib import Path


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def mismatches(pins: "dict[str, str]", served: Path) -> "tuple[dict[str, Path], list[str]]":
    """Return the pinned name of each served file, and every reason to refuse them."""
    by_sha: "dict[str, list[Path]]" = {}
    for path in sorted(served.iterdir()):
        by_sha.setdefault(_sha256(path), []).append(path)
    wanted = {sha: name for name, sha in pins.items()}
    problems = [f"missing: {name}" for name, sha in pins.items() if sha not in by_sha]
    problems += [
        f"extra: {path.name}"
        for sha, paths in by_sha.items()
        if sha not in wanted
        for path in paths
    ]
    problems += [
        f"same bytes served more than once: {', '.join(p.name for p in paths)}"
        for paths in by_sha.values()
        if len(paths) > 1
    ]
    found = {wanted[sha]: paths[0] for sha, paths in by_sha.items() if sha in wanted}
    return found, problems


def main(argv: "list[str] | None" = None) -> int:
    """Verify, then copy each input into DEST under its pinned name."""
    pins_path, served, dest = (Path(a) for a in (argv or sys.argv[1:]))
    pins = json.loads(pins_path.read_text())["inputs"]
    found, problems = mismatches(pins, served)
    if problems:
        print("inputs do not match the pins:\n  " + "\n  ".join(problems), file=sys.stderr)
        return 1
    dest.mkdir(parents=True)
    for name, path in found.items():
        shutil.copyfile(path, dest / name)
    print(f"{len(pins)} inputs match their committed pins")
    return 0


if __name__ == "__main__":
    sys.exit(main())
