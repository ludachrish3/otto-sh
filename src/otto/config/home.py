"""otto's user-level home, and the workspace key that shards it.

``~/.otto`` (relocatable wholesale via ``OTTO_HOME``) sits in a three-line
taxonomy: a project root's ``.otto/`` holds source config, the xdir holds run
outputs (by default ``$OTTO_HOME/otto-xdir/``), and the home holds derived
state. Everything under the home is rebuildable and may be deleted at any time,
otto rebuilding it without complaint, EXCEPT ``otto-xdir/`` (the default run
tree, which only ``--log-days`` retention prunes, inside itself) and ``tls/``
(the per-user certificate location a ``[monitor]`` table points at, which otto
never creates).

The top level is keyed by WORKSPACE -- the normalized ``OTTOPATH`` set --
rather than flat, so per-workspace reset is one ``rm -rf`` and there is one
answer to "where do my otto caches live". The key is two parts with two jobs:
an 8-character hash that makes it CORRECT (distinct workspaces cannot collide,
including two whose directories happen to share basenames), and a slug that
makes it LEGIBLE (an operator running ``ls ~/.otto`` can tell which workspace
is which without decoding a hash). A key starts with eight lowercase hex
characters, so it can never be ``otto-xdir``.

:mod:`otto.home_root` owns the home root and ``otto-xdir`` (it is the one
reader of ``OTTO_HOME``, low enough for the host layer to use); this module
owns the workspace keying below it. Nothing else derives a path under the
home -- a second derivation is how the two completion caches would drift apart
again, which is the wart the relocation exists to remove.
"""

import hashlib
from pathlib import Path

from ..home_root import otto_home

_EMPTY_SLUG = "no-projects"
"""Slug for an empty ``OTTOPATH`` -- the bare-lab-directory case.

Legal, not an error: a lab-only user has a workspace, it just has no projects in
it, and giving them one stable home is better than a special case that refuses.
"""

_HASH_CHARS = 8
_SLUG_CHARS = 40
"""Cap on the slug half, so a ten-project workspace cannot produce a directory
name that breaks ``ls``. The hash carries correctness, so truncating the slug
costs legibility only."""

SNAPSHOT_CACHE_DIRNAME = "inventory-cache"
"""Directory holding the inventory snapshot cache (host-inventory spec §9.5)."""

LAB_NAMES_CACHE_DIRNAME = "lab-names"
"""Directory of each scoped ``jsonnet`` source's last known lab names (``otto.labs.last_good``)."""

DECLARED_CACHE_DIRNAME = "declared-lists"
"""Directory of each rendered declared list's text (``otto.config.declared_cache``)."""

PYCACHE_DIRNAME = "pycache"
"""Workspace directory where every pytest session otto starts writes its bytecode.

Used as ``sys.pycache_prefix`` for the session, unless the user set a prefix
(``PYTHONPYCACHEPREFIX``). Bytecode written beside a test file would add a
``__pycache__`` entry to its directory, moving the stat the
test-names cache keys on."""

PYTEST_CACHE_DIRNAME = "pytest-cache"
"""Workspace directory holding pytest's cache (``-o cache_dir=``) for otto's runs.

pytest otherwise writes ``.pytest_cache/`` into its rootdir, which can be a
test directory."""


DIGEST_SALT_FILENAME = "secret_salt"
"""File under the home holding this install's key for digests of secrets.

32 random bytes, mode 0600, made once by :func:`secret_digest_key`. Derived
state like everything here: deleted, a new one is made, and every digest it
keyed (an inventory snapshot's identity among them) changes once."""

_DIGEST_KEY_BYTES = 32

_PROCESS_DIGEST_KEY: "list[bytes]" = []
"""The key :func:`secret_digest_key` falls back to when the home cannot hold one (one entry)."""


def _read_digest_key(path: Path) -> "bytes | None":
    """Return the key at *path*, or ``None`` when it is absent or not a valid key."""
    try:
        key = path.read_bytes()
    except OSError:
        return None
    return key if len(key) == _DIGEST_KEY_BYTES else None


def secret_digest_key() -> bytes:
    """Return this install's key for digests of secrets, creating it the first time.

    The key :func:`otto.models.base.secret_safe_json_default` HMACs a secret
    under, so a digest stored on disk (an inventory snapshot's identity) is
    stable across processes but cannot be checked against a guessed secret
    without this file. Created if absent through
    :func:`otto.utils.atomic_write_bytes` (``exclusive``): of two processes
    racing to make it, one wins and both return the winner's key. A file that
    is not exactly 32 bytes was not written by otto: it is replaced (a plain
    atomic write, never an unlink, so a valid key another process has just
    written is never deleted) and read back.

    Never raises. A filesystem without hard links (which the exclusive create
    uses) gets a plain atomic write; a home that cannot hold the key at all
    (read-only, a directory or a dangling link in the key's place, no home to
    resolve) gets a random key held for this process only, with one warning,
    so digests then differ from process to process (an inventory snapshot is
    fetched again) but nothing fails.
    """
    import os

    from ..utils import atomic_write_bytes

    if _PROCESS_DIGEST_KEY:
        return _PROCESS_DIGEST_KEY[0]
    where = "otto's home"
    try:
        path = otto_home() / DIGEST_SALT_FILENAME  # RuntimeError: no home to resolve
        where = str(path)
        key = _read_digest_key(path)
        if key is not None:
            return key
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():  # present but not a key otto wrote
            atomic_write_bytes(path, os.urandom(_DIGEST_KEY_BYTES))
        else:
            try:
                atomic_write_bytes(path, os.urandom(_DIGEST_KEY_BYTES), exclusive=True)
            except FileExistsError:
                pass  # another process made it first: its key is the one
            except OSError:
                atomic_write_bytes(path, os.urandom(_DIGEST_KEY_BYTES))  # no hard links here
        key = _read_digest_key(path)
        if key is not None:
            return key
    except (OSError, RuntimeError):
        pass
    import logging

    _PROCESS_DIGEST_KEY.append(os.urandom(_DIGEST_KEY_BYTES))
    logging.getLogger(__name__).warning(
        "cannot keep a key for digests of secrets at %s; using one for this process "
        "only, so those digests (an inventory snapshot's identity) vary per process",
        where,
    )
    return _PROCESS_DIGEST_KEY[0]


def snapshot_cache_dir() -> Path:
    """Return ``<otto home>/inventory-cache`` — where inventory snapshots live (§9.5).

    Lives here, not in :mod:`otto.inventory.cache`, because this module is the
    one owner of every path under the home; a second deriver is how the two
    completion caches drifted apart before the relocation.

    Deliberately NOT under a workspace key, which is the one place this differs
    from :func:`workspace_home`. A snapshot is identified by the inventory's own
    configuration (backend, normalized URL, filter), and §8 gives a process
    exactly one inventory however many projects it spans, so two workspaces
    pointing at one NetBox SHOULD share one snapshot and one refresh schedule.
    Sharding by workspace would give them one file each, refreshing
    independently and neither ever seeing the other's fetch.

    PURE -- never creates the directory, same as :func:`otto_home`.
    """
    return otto_home() / SNAPSHOT_CACHE_DIRNAME


def lab_names_cache_dir() -> Path:
    """Return ``<otto home>/lab-names``: each scoped ``jsonnet`` source's last known lab names.

    ``otto.labs.last_good`` keeps one file per source there, holding lab
    names only, so a source that fails later can still show which labs it
    declared (each unavailable). Not under a workspace key, as
    :func:`snapshot_cache_dir` is not: a record is identified by its
    source's project root, label and configuration, which already separate
    two workspaces' sources. Derived state like the rest of the home: deleted,
    a failed source lists no names until its next complete read.

    PURE -- never creates the directory, same as :func:`otto_home`.
    """
    return otto_home() / LAB_NAMES_CACHE_DIRNAME


def declared_cache_dir() -> Path:
    """Return ``<otto home>/declared-lists``: one record per rendered declared list.

    ``otto.config.declared_cache`` keeps each ``.otto/<seam>.jsonnet`` render's
    text there, named by a hash of the project, seam, entry, ordered import roots
    and catalog. Derived state like the rest of the home: deleted, the next
    command renders again.

    PURE -- never creates the directory, same as :func:`otto_home`.
    """
    return otto_home() / DECLARED_CACHE_DIRNAME


def _normalized(roots: "list[Path]") -> "list[Path]":
    """Kept spelling, then the cached :func:`otto.utils.root_key`, sorted, de-duplicated.

    All four matter to the key. The kept spelling makes a relative or ``~``
    root absolute, and :func:`~otto.utils.root_key` resolves it, so the same
    workspace reached by a relative path or through a symlink is the SAME
    workspace; sorted so the order the operator happened to type does not shard
    the home; de-duplicated so a repeated root cannot key differently from the
    set it denotes.
    """
    from ..utils import kept_path_spelling, root_key

    return sorted({Path(root_key(kept_path_spelling(str(d)))) for d in roots})


def workspace_key(roots: "list[Path]") -> str:
    """Return the ``<hash8>-<slug>`` directory name for *roots*.

    The hash is over the resolved paths, one per line -- the newline matters,
    because concatenating them bare would let ``/a/bc`` + ``/d`` and ``/a`` +
    ``/bc/d`` hash alike. The slug is over their basenames only, PEP-503
    normalized through the same ``normalize_name`` the ``-I``/``-E`` switches
    and inter-project dependency matching already use, so otto keeps ONE
    normalization rule rather than growing a second regex.
    """
    from ..models.dependencies import normalize_name

    resolved = _normalized(roots)
    digest = hashlib.sha256("\n".join(str(p) for p in resolved).encode()).hexdigest()
    slug = normalize_name("-".join(p.name for p in resolved)) if resolved else _EMPTY_SLUG
    return f"{digest[:_HASH_CHARS]}-{slug[:_SLUG_CHARS]}"


def workspace_roots() -> "list[Path]":
    """Return the roots this run's workspace is keyed on: the live ``OTTOPATH`` reading.

    Empty when ``OTTOPATH`` names no root, the project-free workspace, whose
    home is the empty set's (``_EMPTY_SLUG``).
    """
    from ..models.settings import OttoEnvSettings

    return OttoEnvSettings().ottopath


def workspace_home(roots: "list[Path] | None" = None) -> Path:
    """Return this workspace's home directory under :func:`otto_home`.

    *roots* defaults to the live ``OTTOPATH`` reading (:func:`workspace_roots`),
    so ordinary callers ask for "this run's workspace home" with no arguments
    and tests can pin a set explicitly. PURE -- never creates.
    """
    dirs = workspace_roots() if roots is None else roots
    return otto_home() / workspace_key(dirs)
