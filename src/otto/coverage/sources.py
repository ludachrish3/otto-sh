"""Resolve each source path a capture names to the file in the project.

Each ``SF:`` path is resolved on its own, in this order: a path under the
staging tree (clang records relative names against the ``.gcda``'s directory)
has the staging prefix removed, then is tail-matched;
an absolute path that exists is used as is; an absolute path that does not
exist, or a relative one, is tail-matched component-wise against the
project's files, the longest match winning. A tail match normalises ``..``
first (``src/a/../b.h`` is ``src/b.h``) and drops only the leading ``..``
left over. A path with no match keeps its raw value and is
logged once: a WARNING when project files share its name but none ends with
it, INFO when no project file is even named like it.
:meth:`SourceResolver.lookup` resolves the same way and logs nothing, for a
caller that explains a miss itself (the unit tier, whose notes name system and
gtest headers by the dozen).
"""

import logging
import posixpath
from dataclasses import dataclass
from pathlib import Path

from .merge.tracefile import open_info, write_info_text

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Lookup:
    """One path's resolution: the project file it names, or the near misses."""

    path: Path | None
    same_named: tuple[Path, ...] = ()
    """When *path* is None: the project files that share the name but whose path does not end
    the same way."""


class SourceResolver:
    """Per-file source resolution for one capture.

    The project's files are walked once, on the first tail match.
    *index_from* shares another resolver's walk instead (same project root),
    so a report whose resolvers differ only in how loudly they log walks the
    tree once.
    """

    def __init__(
        self,
        project_root: Path,
        staging: Path | None = None,
        *,
        index_from: "SourceResolver | None" = None,
    ) -> None:
        self.project_root = project_root
        self.staging = staging
        self._index_from = index_from
        self._by_name: dict[str, list[Path]] | None = None
        self._warned: set[str] = set()

    def resolve(self, raw: str) -> Path | None:
        """Return the project file *raw* names, or ``None`` (logged once) when none matches."""
        found = self.lookup(raw)
        if found.path is None:
            self._warn_unresolved(raw, found.same_named)
        return found.path

    def lookup(self, raw: str) -> Lookup:
        """Resolve *raw* as :meth:`resolve` does, logging nothing: a caller explains a miss."""
        if self.staging is not None and raw.startswith(f"{self.staging}/"):
            return self._tail_match(raw[len(str(self.staging)) + 1 :])
        if Path(raw).is_absolute() and Path(raw).exists():
            return Lookup(Path(raw))
        return self._tail_match(raw)

    def _tail_match(self, path: str) -> Lookup:
        """Match *path*'s components, ``..`` normalised first, against the project's files.

        An inner ``..`` steps out of the component before it (clang records
        ``#include "../b.h"`` from ``src/a/x.c`` as ``src/a/../b.h``, which is
        ``src/b.h``); only the leading ``..`` that normalising leaves are
        dropped, since they climb above anything the path names.
        """
        normal = posixpath.normpath(path).split("/")
        parts = tuple(p for p in normal if p not in ("", ".", ".."))
        candidates = self.files_by_name().get(parts[-1], []) if parts else []
        top = [c for c in candidates if self._is_suffix(c, parts)]
        if top:
            # Every match is a whole project-relative path ending *parts*, so two
            # matches never share a length: the longest one is unique.
            return Lookup(max(top, key=lambda c: len(c.relative_to(self.project_root).parts)))
        return Lookup(None, tuple(candidates))

    def _is_suffix(self, candidate: Path, parts: tuple[str, ...]) -> bool:
        """Report whether the candidate's whole project-relative path ends *parts*."""
        cparts = candidate.relative_to(self.project_root).parts
        return len(cparts) <= len(parts) and parts[len(parts) - len(cparts) :] == cparts

    def files_by_name(self) -> dict[str, list[Path]]:
        """Return the project's files by basename, walking the tree once (``.git`` excluded)."""
        if self._index_from is not None:
            return self._index_from.files_by_name()
        if self._by_name is None:
            self._by_name = {}
            for p in self.project_root.rglob("*"):
                if p.is_file() and ".git" not in p.relative_to(self.project_root).parts:
                    self._by_name.setdefault(p.name, []).append(p)
        return self._by_name

    def _warn_unresolved(self, raw: str, candidates: tuple[Path, ...]) -> None:
        """Log *raw* once: a WARNING when project files share its name, else INFO.

        A path no project file is even named like — a relocated build's
        system header, one per header — is ordinary and stays at INFO; a
        same-named file that does not match may be the one meant.
        """
        if raw not in self._warned:
            self._warned.add(raw)
            found = ", ".join(map(str, candidates)) if candidates else "none"
            logger.log(
                logging.WARNING if candidates else logging.INFO,
                "%s: no source under %s ends with this path (candidates: %s); keeping the raw path",
                raw,
                self.project_root,
                found,
            )


def write_resolved_info(raw_info: Path, resolved_info: Path, resolver: SourceResolver) -> None:
    """Copy *raw_info* to *resolved_info* with each ``SF:`` line resolved."""
    out: list[str] = []
    with open_info(raw_info) as f:
        raw_lines = f.read().splitlines(keepends=True)
    for line in raw_lines:
        if line.startswith("SF:"):
            raw = line[3:].rstrip("\n")
            resolved = resolver.resolve(raw)
            out.append(f"SF:{resolved if resolved is not None else raw}\n")
        else:
            out.append(line)
    write_info_text(resolved_info, "".join(out))
