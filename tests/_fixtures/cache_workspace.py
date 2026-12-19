"""Shared fixture: a fake `<hash8>-<slug>` workspace directory for cache tests.

Used by both ``tests/unit/config/test_cache_maintenance.py`` (the pure
maintenance layer) and ``tests/unit/cli/test_cache_cli.py`` (the ``otto
cache`` CLI surface over it) -- lives here rather than in either test module
because a helper shared ACROSS test directories is exactly what
``tests/_fixtures/`` is for; a same-directory or cross-module-but-same-tree
import (like ``test_completion_cache_unit.py`` importing a sibling in
``tests/unit/config/``) is a different, narrower case this one is not.
"""

import os
import time
from pathlib import Path

from otto.home_root import record_path, schema_dir, store_name

OLD = 61 * 86400
YOUNG = 59 * 86400

SUBCACHES = Path("completion") / store_name()
"""This installation's directory of sub-cache records, relative to a workspace."""

RECORD_TEXT = "{}"
"""What each fake sub-cache record holds (a record nothing reads; only its age matters)."""


def _mk_subcaches(ws: Path, name: str, age: float, now: float) -> Path:
    """Write the directory of records *name* under *ws*, last written *age* seconds ago."""
    directory = Path(schema_dir(str(ws))).with_name(name)
    directory.mkdir(parents=True)
    record = Path(record_path(str(directory), "builtin"))
    record.write_text(RECORD_TEXT)
    for path in (record, directory):
        os.utime(path, (now - age, now - age))
    return directory


def _mk_workspace(
    home: Path,
    name: str,
    *,
    cache_age: float | None = OLD,
    subcaches: "dict[int | str, float] | None" = None,
    legacy: bool = False,
    sidecar: bool = False,
    sidecar_age: float | None = None,
    env: bool = False,
    session_dirs: bool = False,
) -> Path:
    """Make workspace *name* under *home*.

    *cache_age*: this installation's sub-caches, last written that many
    seconds ago (``None``: none). *subcaches*: more directories of records,
    to their age: an ``int`` *N* is the bare ``vN`` of an otto from before the
    installation hash, a ``str`` the directory's name.
    *legacy*: the one-file cache from before the sub-caches. *sidecar*: the
    remote cache file, *sidecar_age* old.
    """
    ws = home / name
    ws.mkdir(parents=True)
    now = time.time()
    ages = {f"v{k}" if isinstance(k, int) else k: age for k, age in (subcaches or {}).items()}
    if cache_age is not None:
        ages.setdefault(store_name(), cache_age)
    for directory_name, age in ages.items():
        _mk_subcaches(ws, directory_name, age, now)
    if legacy:
        (ws / "completion_cache.json").write_text("{}")
    if sidecar:
        s = ws / "remote_completion_cache.json"
        s.write_text("{}")
        age = OLD if sidecar_age is None else sidecar_age
        os.utime(s, (now - age, now - age))
    if env:
        (ws / "env" / "bin").mkdir(parents=True)
        (ws / "env" / "bin" / "python").write_text("")
    if session_dirs:
        pyc = ws / "pycache" / "home" / "me" / "proj" / "tests"
        pyc.mkdir(parents=True)
        (pyc / "test_a.cpython-310-pytest-9.1.1.pyc").write_bytes(b"x" * 100)
        seed = ws / "pytest-cache" / "v"
        seed.mkdir(parents=True)
        (seed / "randomly_seed").write_text("1234")
    return ws


SESSION_DIR_BYTES = 104
"""What ``session_dirs=True`` puts in the two directories, in bytes."""
