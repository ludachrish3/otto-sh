"""The disk cache of a rendered declared list (#2118).

A ``.otto/<seam>.jsonnet`` list renders to JSON text; this module keeps that
text under :func:`otto.config.home.declared_cache_dir` so the next command
reads it back instead of rendering again. One record per :class:`RecordKey`.
The text is the render's JSON, never a parsed or validated value: the caller
decodes and validates what :func:`lookup` returns exactly as it does a render's
output, so a record can never admit what a render would refuse.

A record answers :func:`lookup` only while ALL of these hold: it was written by
this otto version and this packaged library; it is under a day old; every
file a render of its entry reads still has the fingerprint it had when the render
STARTED (:func:`snapshot` is taken before the render, so a file edited during it
leaves a record the next lookup finds stale); and no file the render read is
protected under the caller's catalog now
(:meth:`~otto.inventory.config.ProtectedPaths.contains`, the one identity
rule), so a protected file relinked onto an imported one, which leaves every
path string and stat as it was, is not served. Anything else, a malformed or
unreadable record included, is a miss. The cache is derived state: a failed write is
logged at debug level and ignored, and ``[cache] enabled = false`` neither reads
nor writes it. The caller never stores a list holding a secret
(:func:`otto.config.declared_lists.read_list`): no record holds one.
"""

import hashlib
import json
import logging
import time
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from typing_extensions import final

from .scope import Seam

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ..inventory.config import ProtectedPaths

logger = logging.getLogger(__name__)

MAX_AGE_SECONDS = 86_400
"""A record older than this misses, and ``otto cache prune`` removes it."""


@final
@dataclass(frozen=True)
class RecordKey:
    """What one cached render is identified by; its hash is the record's file name."""

    project_root: Path
    seam: Seam
    entry: Path
    roots: tuple[Path, ...]
    """The import roots in render order, which picks the one of two same-named files served."""
    catalog: str
    """:func:`otto.templating.guarded.catalog_identity` of the render's protected paths."""

    def digest(self) -> str:
        """Return the sha256 of every field, the record's file name stem."""
        material = json.dumps(
            [
                str(self.project_root),
                self.seam,
                str(self.entry),
                [str(r) for r in self.roots],
                self.catalog,
            ]
        )
        return hashlib.sha256(material.encode()).hexdigest()


@cache
def _otto_version() -> str:
    """Return otto's version, read once per process (an uncached metadata lookup otherwise)."""
    from ..version import get_version

    return get_version()


def _record_path(key: RecordKey) -> Path:
    from .home import declared_cache_dir

    return declared_cache_dir() / f"{key.digest()}.json"


def snapshot(key: RecordKey) -> list[str]:
    """Return the fingerprint of every file a render of *key*'s entry may read.

    Taken BEFORE the render, so an edit during it makes the stored record stale.
    """
    from ..models.base import observed_fingerprint
    from ..templating.freshness import rendering_dependencies

    return [
        observed_fingerprint(p)
        for p in rendering_dependencies(entries=[key.entry], roots=list(key.roots))
    ]


def lookup(key: RecordKey, *, protected: "ProtectedPaths") -> str | None:
    """Return *key*'s cached text, or ``None`` on any miss (see the module docstring).

    *protected* is the catalog the caller's render would run under
    (:func:`~otto.templating.guarded.guard`'s): a record that read a file it
    protects misses, so the render runs and refuses that file.
    """
    from importlib.metadata import PackageNotFoundError

    from ..templating.errors import TemplatingError
    from ..templating.imports import library_digest
    from .user_settings import cache_enabled

    if not cache_enabled().on:
        return None
    try:
        record = json.loads(_record_path(key).read_bytes())
        text = record["text"]
        written_at = record["written_at"]
        fingerprints = record["fingerprints"]
        read = record["read"]
        if not (
            isinstance(text, str)
            and isinstance(written_at, (int, float))
            and isinstance(fingerprints, list)
            and isinstance(read, list)
            and all(isinstance(p, str) for p in read)
        ):
            return None
        if record["otto"] != _otto_version() or record["library"] != library_digest():
            return None
    except (
        OSError,
        RuntimeError,
        ValueError,
        KeyError,
        TypeError,
        PackageNotFoundError,
        TemplatingError,
    ):
        return None
    if not 0 <= time.time() - written_at <= MAX_AGE_SECONDS:
        return None
    if fingerprints != snapshot(key):
        return None
    return None if any(protected.contains(Path(p)) for p in read) else text


def store(key: RecordKey, text: str, fingerprints: list[str], *, read: "Sequence[Path]") -> None:
    """Write *text* as *key*'s record, with *fingerprints* from :func:`snapshot`.

    *read* is every file the render read
    (:attr:`~otto.templating.render.RenderResult.read`), which :func:`lookup`
    checks against the catalog of each later hit. Validates nothing: the
    caller stores only text it has decoded and validated, and holding no
    secret. A write that fails is logged at debug level and ignored.
    """
    from importlib.metadata import PackageNotFoundError

    from ..templating.errors import TemplatingError
    from ..templating.imports import library_digest
    from ..utils import atomic_write_bytes
    from .user_settings import cache_enabled

    if not cache_enabled().on:
        return
    try:
        record = {
            "otto": _otto_version(),
            "library": library_digest(),
            "written_at": time.time(),
            "project_root": str(key.project_root),
            "text": text,
            "fingerprints": fingerprints,
            "read": [str(p) for p in read],
        }
        path = _record_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(path, json.dumps(record).encode())
    except (OSError, RuntimeError, PackageNotFoundError, TemplatingError) as e:
        logger.debug(f"could not cache the {key.seam} list of {key.entry}: {e}")
