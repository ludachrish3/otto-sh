"""Expand a unit tier's product build-dir entries, which may be glob patterns.

An entry is a pattern if it, as written, contains ``*``, ``?`` or ``[``
(:func:`is_dir_pattern`); anything else is a literal directory, kept whether
or not it exists. The dialect is Python's filesystem glob, not bash's:

- ``*`` and ``?`` match within one path segment;
- ``[abc]``, ``[a-z]`` and ``[!abc]`` are classes; ``[^abc]`` is not
  negation, and there are no ``[[:digit:]]`` POSIX classes;
- a whole ``**`` segment matches zero or more directory levels;
- a segment starting with ``.`` is matched only by a pattern segment
  starting with a literal ``.``;
- there are no backslash escapes: a literal is written ``[*]``, ``[?]``
  or ``[[]``;
- directory symlinks are followed, by plain segments and by ``**``. A
  ``**`` walk never visits the same real directory twice in one descent
  (it tracks the ``(st_dev, st_ino)`` of each directory on the current
  path), so a symlink cycle ends.

The anchor (the project root, an expanded ``~``) is never pattern text: only
the part of the entry from its first pattern segment on is matched, under
the anchored literal prefix. Matches are directories only.

A match keeps its anchored path as written (a literal) or as walked (a
pattern), never a normalized one. Two keys compare matches:

- between products, the lexical key (``..`` collapsed by
  :func:`posixpath.normpath`, symlinks not resolved) decides overlap;
- within one product, the physical key (:func:`otto.utils.resolved_path`,
  the kernel's reading of the path) decides the one fold rule: a dir equal
  to, or inside, another of the product's dirs is counted once, under the
  outermost. The physical key of a listable directory is also where it is
  captured (:attr:`Candidate.capture`), since the capture's walk follows no
  directory symlink. A path that names no listable directory has no
  physical key: its lexical key stands in, and its written path is kept.
"""

from __future__ import annotations

import dataclasses
import fnmatch
import logging
import os
import posixpath
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

from otto.config.corpus_snapshot import Unreadable, classify, identity
from otto.config.coverage_settings import tier_config_error
from otto.layout import product_label
from otto.utils import anchor_path, is_under, resolved_path

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

_PATTERN_CHARS = frozenset("*?[")
_RECURSIVE = "**"


def is_dir_pattern(written: str) -> bool:
    """Return whether *written* is a glob pattern: it contains ``*``, ``?`` or ``[``.

    An unmatched ``[`` still makes a pattern.
    """
    return any(c in _PATTERN_CHARS for c in written)


@dataclass(frozen=True)
class DirMatch:
    """One directory an entry expanded to."""

    path: Path
    """Anchored, as written (a literal) or as walked (a pattern); never normalized."""
    lexical: Path
    """*path* with ``..`` folded lexically: the key overlap between products compares."""
    problem: str | None
    """Why *path* is not a listable directory (:func:`_dir_problem`); None when it is."""


@dataclass(frozen=True)
class EntryExpansion:
    """What one product entry expanded to."""

    product: str
    written: str
    from_pattern: bool
    matches: tuple[DirMatch, ...]
    """Sorted as strings. A literal entry has exactly one, existing or not."""


def _match(path: Path, problem: str | None) -> DirMatch:
    return DirMatch(path, Path(posixpath.normpath(path)), problem)


def _is_dir(entry: os.DirEntry[str]) -> bool:
    try:
        return entry.is_dir()
    except OSError:
        return False


def _dir_problem(path: Path) -> str | None:
    """Return why *path* is not a directory that can be listed, or None when it is one.

    The one test of "is a dir" for the walk, the within-product fold, the
    capture path and the planner's warning, which quotes the reason:
    ``does not exist``, ``cannot be read (<error>)`` (``EACCES``, ``ELOOP``, or
    a directory that cannot be listed) or ``is not a directory``. Symlinks
    are followed.
    """
    found = classify(path)
    if found is None:
        return "does not exist"
    if isinstance(found, Unreadable):
        logger.debug("cannot stat %s: %s", path, found.error)
        return f"cannot be read ({found.error.strerror or found.error})"
    if not stat.S_ISDIR(found.st_mode):
        return "is not a directory"
    try:
        with os.scandir(path):
            pass
    except OSError as e:
        logger.debug("cannot list %s: %s", path, e)
        return f"cannot be read ({e.strerror or e})"
    return None


def _subdirs(directory: Path) -> list[str]:
    """Return the names of *directory*'s subdirectories (symlinks followed), [] if unreadable."""
    try:
        with os.scandir(directory) as it:
            return [e.name for e in it if _is_dir(e)]
    except OSError as e:
        logger.debug("cannot scan %s: %s", directory, e)
        return []


def _descend(directory: Path, seen: frozenset[tuple[int, int]]) -> list[Path]:
    """Return *directory* and each non-hidden directory under it, no repeat on one path."""
    found = [directory]
    for name in _subdirs(directory):
        if name.startswith("."):
            continue
        child = directory / name
        ident = identity(child)
        if ident is None or ident in seen:
            continue
        found.extend(_descend(child, seen | {ident}))
    return found


def _walk(directory: Path, segments: tuple[str, ...]) -> list[Path]:
    """Return the listable directories *segments* match under *directory*."""
    if not segments:
        return [directory] if _dir_problem(directory) is None else []
    head, rest = segments[0], segments[1:]
    if head == _RECURSIVE:
        ident = identity(directory)
        if ident is None:
            return []
        out: list[Path] = []
        for base in _descend(directory, frozenset({ident})):
            out.extend(_walk(base, rest))
        return out
    if not is_dir_pattern(head):
        return _walk(directory / head, rest)
    out = []
    for name in _subdirs(directory):
        if name.startswith(".") and not head.startswith("."):
            continue
        if fnmatch.fnmatchcase(name, head):
            out.extend(_walk(directory / name, rest))
    return out


def expand_entry(product: str, written: Path, project_root: Path) -> EntryExpansion:
    """Expand one product entry to the directories it names, anchored at *project_root*.

    A literal entry yields exactly one match, existing or not. A pattern
    yields every matching listable directory, none if nothing matches or its
    literal prefix is missing, not a directory or unreadable.

    Raises:
        ValueError: the entry's ``~`` cannot be expanded (from
            :func:`otto.utils.anchor_path`).
    """
    text = str(written)
    if not is_dir_pattern(text):
        path = anchor_path(written, project_root)
        return EntryExpansion(product, text, False, (_match(path, _dir_problem(path)),))
    parts = written.parts
    first = next(i for i, p in enumerate(parts) if is_dir_pattern(p))
    prefix = anchor_path(Path(*parts[:first]), project_root) if first else project_root
    found = sorted({str(p) for p in _walk(prefix, parts[first:])})
    # The walk returns listable directories only, so each match's problem is None.
    return EntryExpansion(product, text, True, tuple(_match(Path(p), None) for p in found))


@dataclass(frozen=True)
class Candidate:
    """One directory of one product: the matches that share a physical key."""

    path: Path
    """The first match's path, as written or walked."""
    key: Path
    """The physical key the within-product fold compares; the lexical key for a non-dir."""
    problem: str | None
    """Why the path is not a listable directory (:func:`_dir_problem`); None when it is.

    One that is not never covers or replaces one that is, and keeps its
    path as written.
    """
    literal: bool
    """Whether any entry that reached the dir is a literal."""
    under: Path | None = None
    """The capture dir of the root this one is folded under; None for a root."""

    @property
    def is_dir(self) -> bool:
        """Whether the path names a directory that can be listed."""
        return self.problem is None

    @property
    def capture(self) -> Path:
        """The directory captured for this one: its physical key, or its path if not a dir."""
        return self.key if self.is_dir else self.path


@dataclass(frozen=True)
class ViewDirs:
    """One product's dirs after expansion and the within-product collapse."""

    product: str
    roots: tuple[Candidate, ...]
    """The capture roots, in first-appearance order (written entry, then match)."""
    folded: tuple[Candidate, ...]
    """Candidates covered by a root (:attr:`Candidate.under`), still assessed for warnings."""


def _refuse_shared(
    tier: str, first: tuple[str, str, DirMatch], second: tuple[str, str, DirMatch]
) -> None:
    """Raise the one error for a unit dir that two products both reach."""
    (p1, w1, m1), (p2, w2, m2) = first, second
    raise tier_config_error(
        tier,
        f"unit views {p1!r} ({w1}: {m1.path}) "
        f"and {p2!r} ({w2}: {m2.path}): one unit build directory equals "
        "or sits inside another, so its counters would be counted twice; declare each "
        "unit build directory under one product",
    )


def _at_or_above(index: dict[Path, list[_T]], path: Path) -> list[_T]:
    """Return what *index* holds at *path* or any ancestor of it, outermost first.

    The one containment lookup of the cross-product check and the fold: a
    path's ancestors, looked up in an index of keys, so either costs the
    number of paths times their depth, never a comparison of every pair.
    """
    return [item for anc in (*reversed(path.parents), path) for item in index.get(anc, ())]


def _check_shared(tier: str, expanded: dict[str, list[EntryExpansion]]) -> None:
    """Refuse two products whose matches are equal or nested by lexical key.

    Near-linear: each match looks its own lexical key and its ancestors up in
    an index of every match, so a tier of thousands of dirs costs thousands
    of lookups times the path depth, not millions of comparisons.
    """
    flat = [
        (product, entry.written, match)
        for product, entries in expanded.items()
        for entry in entries
        for match in entry.matches
    ]
    index: dict[Path, list[int]] = {}
    for i, (_, _, match) in enumerate(flat):
        index.setdefault(match.lexical, []).append(i)
    for j, (product, _, match) in enumerate(flat):
        for i in _at_or_above(index, match.lexical):
            if flat[i][0] != product:
                first, second = sorted((i, j))
                _refuse_shared(tier, flat[first], flat[second])


def _physical_key(match: DirMatch) -> Path:
    """Return the directory *match* names, symlinks resolved; its lexical key if not a dir."""
    if match.problem is not None:
        return match.lexical
    return resolved_path(match.path) or match.lexical


def _group(tier: str, expansions: list[EntryExpansion]) -> list[Candidate]:
    """Group one product's matches by physical key, in first-appearance order; log equal folds.

    A match that names no directory never groups with one that does, even on
    an equal key: it is left to :func:`_collapse` to fold into that one.
    """
    groups: dict[tuple[Path, bool], Candidate] = {}
    for expansion in expansions:
        label = product_label(tier, expansion.product)
        for match in expansion.matches:
            key = _physical_key(match)
            group = (key, match.problem is None)
            seen = groups.get(group)
            if seen is None:
                groups[group] = Candidate(
                    match.path, key, match.problem, not expansion.from_pattern
                )
                continue
            logger.info(
                "unit %s: %s (%s) is the same directory as %s; counted once",
                label,
                match.path,
                expansion.written,
                seen.path,
            )
            if not expansion.from_pattern and not seen.literal:
                groups[group] = dataclasses.replace(seen, literal=True)
    return list(groups.values())


def _covers(outer: Candidate, inner: Candidate, listable: Callable[[Path], bool]) -> bool:
    """Return whether *inner* folds into *outer*: the one within-product fold rule.

    *outer*'s key equals or contains *inner*'s; a dir never folds into a
    non-dir (equal keys reach here only for a non-dir *inner* and a dir
    *outer*, :func:`_group` merged the rest, so the dir's spelling is kept);
    and every directory between them can be listed, or *outer*'s sweep
    would not reach *inner*.
    """
    if outer is inner or not is_under(inner.key, outer.key):
        return False
    if inner.is_dir and not outer.is_dir:
        return False
    depth = len(inner.key.parts) - len(outer.key.parts)
    between = inner.key.parents[: max(depth - 1, 0)]
    return all(listable(p) for p in between)


def _collapse(
    tier: str, product: str, candidates: list[Candidate]
) -> tuple[list[Candidate], list[Candidate]]:
    """Split *candidates* into roots and the ones a root covers; log each nested fold.

    A candidate folds into the outermost candidate that covers it
    (:func:`_covers`); among equally deep covers a dir wins, the one
    retained. Near-linear: each candidate looks up only its own key's
    ancestors in an index of keys.
    """
    by_key: dict[Path, list[Candidate]] = {}
    for cand in candidates:
        by_key.setdefault(cand.key, []).append(cand)
    seen_listable: dict[Path, bool] = {}

    def listable(path: Path) -> bool:
        if path not in seen_listable:
            seen_listable[path] = _dir_problem(path) is None
        return seen_listable[path]

    roots: list[Candidate] = []
    folded: list[Candidate] = []
    for cand in candidates:
        outer = None
        covering = [o for o in _at_or_above(by_key, cand.key) if _covers(o, cand, listable)]
        if covering:
            depth = len(covering[0].key.parts)
            outer = min(
                (o for o in covering if len(o.key.parts) == depth), key=lambda o: not o.is_dir
            )
        if outer is None:
            roots.append(cand)
            continue
        folded.append(dataclasses.replace(cand, under=outer.capture))
        logger.info(
            "unit %s: %s is %s %s; counted once",
            product_label(tier, product),
            cand.path,
            "the same directory as" if outer.key == cand.key else "inside",
            outer.path,
        )
    return roots, folded


def expand_tier(tier: str, products: dict[str, list[Path]], project_root: Path) -> list[ViewDirs]:
    """Expand every product's entries, then apply the one overlap rule over the tier.

    Equal or nested dirs within one product, compared by the directory each
    path really names, collapse to the outermost (INFO). A dir shared between
    products, equal or nested by lexical path, is refused.

    Raises:
        CoverageConfigError: two products reach overlapping dirs.
        ValueError: an entry's ``~`` cannot be expanded.
    """
    expanded: dict[str, list[EntryExpansion]] = {}
    for product, written in products.items():
        label = product_label(tier, product)
        entries = [expand_entry(product, w, project_root) for w in written]
        for entry in entries:
            if entry.from_pattern:
                logger.debug(
                    "unit %s: %s matched %d directories",
                    label,
                    entry.written,
                    len(entry.matches),
                )
                for match in entry.matches:
                    logger.debug("unit %s: %s matches %s", label, entry.written, match.path)
        expanded[product] = entries
    _check_shared(tier, expanded)
    views = []
    for product, entries in expanded.items():
        roots, folded = _collapse(tier, product, _group(tier, entries))
        views.append(ViewDirs(product, tuple(roots), tuple(folded)))
    return views
