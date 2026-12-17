"""The tools that capture a unit tier's directories: its own setting over the build's stamps.

A unit build is captured on the machine otto runs on, over build trees no lab
host owns, so its tools come from the tier's ``[coverage.tiers.<tier>.toolchain]``
table, and what the table leaves unset from the build itself: the notes' gcov
stamp chooses the counter reader by the rule e2e collection uses
(:func:`~otto.host.toolchain_discovery.gcov_for_stamp`). Everything resolves in
the unit preflight, before the report touches its destination; the harvest only
uses what it resolved.
"""

import logging
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from ..host.errors import CoverageToolMissingError
from ..host.gcovformat import (
    LLVM_COV_STAMPS,
    Gcc48Files,
    gcc4_release,
    gcov_stamp_major,
    is_408_stamp,
    is_llvm_stamp,
    read_gcov_version,
    read_gcov_writer,
    tally_gcc48_files,
)
from ..host.toolchain import Toolchain
from ..host.toolchain_discovery import (
    ReaderScope,
    StampSubject,
    gcov_for_stamp,
    is_llvm_cov,
    toolchain_for,
)
from ..utils import anchor_path
from .errors import CoverageInputError

if TYPE_CHECKING:
    from .tiers import TierConfig

logger = logging.getLogger(__name__)

_GNU_GCOV_NAME = re.compile(r"^(?:.+-)?gcov(?:-(?P<release>\d+(?:\.\d+)*))?$")
"""A reader whose name proves it GNU gcov, and the release the name gives, with any minor and
patch level: ``gcov``, ``gcov-13``, ``gcov-4.8``, ``gcov-4.8.5``, ``arm-none-eabi-gcov``,
``x86_64-linux-gnu-gcov-4.9`` — never one containing ``llvm`` (see :func:`_proves_gnu`)."""

# llvm-cov's stamps as a message names them
_LLVM_COV_STAMPS = "/".join(sorted(LLVM_COV_STAMPS))
# Only LLVM writes ``402*``, so no GNU gcov reads it. gcc 4.8 writes ``408*`` too, and its own
# gcov reads it: a GNU gcov is refused there only when its name gives another release. gcc
# 11.1.0 writes ``B11*``, which gcc 4.8's gcov cannot read, so no one GNU gcov reads both.
_LLVM_ONLY_STAMP = "402*"
_GCC_48_STAMP = "408*"
_GCC_11_STAMP = "B11*"
_GCC_48_RELEASES = frozenset({"4", "4.8"})  # the releases gcc 4.8's own gcov may be named for


def _proves_gnu(name: str) -> bool:
    """Return whether the basename *name* proves a GNU gcov.

    ``llvm-gcov`` is the usual name of a script that runs ``llvm-cov gcov`` for
    clang data, so a name containing ``llvm`` proves nothing.
    """
    return "llvm" not in name and _GNU_GCOV_NAME.match(name) is not None


def _named_release(name: str) -> str | None:
    """Return the release a GNU gcov's basename *name* gives, as written, or ``None``.

    ``"13"``, ``"4.8"``, ``"4.8.5"``; ``None`` for an unversioned name.
    """
    match = _GNU_GCOV_NAME.match(name)
    return None if match is None else match["release"]


def _release_key(release: str) -> str:
    """Return the part of *release* that names a gcc release: two parts for gcc 4, else one.

    ``"4.8.5"`` is ``"4.8"``, ``"13.3.0"`` is ``"13"``, ``"4"`` stays ``"4"``.
    """
    parts = release.split(".")
    return ".".join(parts[:2]) if parts[0] == "4" else parts[0]


def setting_key(tier: str, field_name: str) -> str:
    """Return the full settings key of *tier*'s toolchain field *field_name*."""
    return f"coverage.tiers.{tier}.toolchain.{field_name}"


@dataclass(frozen=True)
class ConfiguredTool:
    """One configured tool: the value as written and the executable it resolved to."""

    written: str
    path: Path


@dataclass(frozen=True)
class ConfiguredTools:
    """A unit tier's configured tools, each resolved; ``None`` where the table is silent."""

    tier: str
    coverage_tool: ConfiguredTool | None = None


def resolve_configured(tier: "TierConfig", project_root: Path) -> ConfiguredTools:
    """Resolve *tier*'s configured ``coverage_tool`` to an absolute executable.

    A value without a ``/`` is a command looked up on ``PATH``; one with a
    ``/`` is a path, ``~`` expanded and a relative one anchored at
    *project_root*.

    Raises:
        otto.coverage.errors.CoverageInputError: a configured tool is not on
            ``PATH`` or is not an executable file (``field=None``).
    """
    configured = tier.toolchain
    if configured is None:
        return ConfiguredTools(tier=tier.name)
    return ConfiguredTools(
        tier=tier.name,
        coverage_tool=_resolve_value(
            tier.name, "coverage_tool", configured.coverage_tool, project_root
        ),
    )


def _resolve_value(
    tier: str, field_name: str, value: str | None, project_root: Path
) -> ConfiguredTool | None:
    if value is None:
        return None
    key = setting_key(tier, field_name)
    if "/" in value:
        try:
            path = anchor_path(Path(value), project_root)
        except ValueError as e:
            raise CoverageInputError(f"{key} = {value!r}: {e}", field=None) from e
        if not (path.is_file() and os.access(path, os.X_OK)):
            raise CoverageInputError(
                f"{key} = {value!r}: {path} is not an executable file. Install the tool there, "
                "or correct the setting (a path is anchored at the project root; a bare name "
                "is looked up on PATH).",
                field=None,
            )
    else:
        found = shutil.which(value)
        if found is None:
            raise CoverageInputError(
                f"{key} = {value!r}: no `{value}` command is on PATH. Install it, or correct "
                "the setting.",
                field=None,
            )
        path = Path(found).absolute()
    return ConfiguredTool(written=value, path=path)


class _Unreadable(NamedTuple):
    """A stamp a configured GNU gcov cannot read, and why."""

    stamp: str
    reason: str
    two_readers: bool = False
    """The directory needs two readers, so no setting reads it whole."""


@dataclass(frozen=True)
class _Family:
    """The reader a directory's known stamps need, and every one of those stamps."""

    name: str
    """The reader the stamps name: ``llvm-cov``, ``gcc 4.8`` (``408`` notes gcc 4.8 wrote,
    every one of them) or ``gcc <release>``."""
    stamps: dict[str, Path]
    """Each known stamp, in notes order, with the first notes file carrying it."""
    gcc48: Gcc48Files | None = None
    """Who wrote the directory's notes, when they hold a ``408`` file and no reader is
    configured; ``None`` otherwise. The reader is then chosen for a ``408`` set."""

    @property
    def stamp(self) -> str:
        return next(iter(self.stamps))

    @property
    def notes(self) -> Path:
        return self.stamps[self.stamp]

    @property
    def is_llvm(self) -> bool:
        """Whether llvm-cov is the reader the stamps name (never for the ``gcc 4.8`` family)."""
        return self.name == _LLVM_COV

    @property
    def routing_stamp(self) -> str:
        """The stamp the reader is chosen by: a ``408`` one for a ``408`` set."""
        if self.gcc48 is not None:
            return next(s for s in self.stamps if is_408_stamp(s))
        return self.stamp

    def gnu_unreadable(self, name: str) -> _Unreadable | None:
        """Return a stamp the GNU gcov named *name* cannot read, and why; ``None`` when none.

        ``402*`` (LLVM's alone) for any GNU gcov; ``408*`` for one whose name gives a
        release other than gcc 4.8's, since only gcc 4.8's own gcov reads it; ``408*``
        with ``B11*``, which no one GNU gcov reads. ``B11*`` alone names gcc 11, so a
        GNU gcov reads it: the remedy for a gcc 11.1.0 build, as gcc 4.8's gcov is for
        a gcc 4.8 build.
        """
        if _LLVM_ONLY_STAMP in self.stamps:
            return _Unreadable(
                _LLVM_ONLY_STAMP, f"a GNU gcov cannot read gcov stamp {_LLVM_ONLY_STAMP}"
            )
        if _GCC_48_STAMP not in self.stamps:
            return None
        release = _named_release(name)
        if release is not None and _release_key(release) not in _GCC_48_RELEASES:
            return _Unreadable(
                _GCC_48_STAMP,
                f"its name gives release {release}, not gcc 4.8's, and only gcc 4.8's own gcov "
                f"reads gcov stamp {_GCC_48_STAMP}",
            )
        if _GCC_11_STAMP in self.stamps:
            return _Unreadable(
                _GCC_48_STAMP,
                f"no single GNU gcov reads both gcov stamps {_GCC_48_STAMP} and {_GCC_11_STAMP}",
                two_readers=True,
            )
        return None


_LLVM_COV = "llvm-cov"
_GCC_48 = "gcc 4.8"


def _family_of(stamp: str) -> str | None:
    if is_llvm_stamp(stamp):
        return _LLVM_COV
    if (release := gcc4_release(stamp)) is not None:
        return f"gcc {release}"
    major = gcov_stamp_major(stamp)
    return None if major is None else f"gcc {major}"


class UnitToolchains:
    """Resolve each unit directory's capture toolchain; one per report.

    It probes the system gcov's major at most once, on the first directory
    whose stamps need it, as the e2e resolver does, and logs the gcc 4.8
    warning at most once per report (one :class:`ReaderScope`).
    """

    def __init__(self) -> None:
        self._scope = ReaderScope()

    def resolve(
        self, configured: ConfiguredTools, label: str, directory: Path, notes: list[Path]
    ) -> Toolchain:
        """Return the toolchain that captures *directory*, a directory of the view *label*.

        *notes* are the directory's kept notes files (those naming a product
        source); their stamps choose the reader. A configured field wins over
        what the stamps choose.

        Raises:
            otto.coverage.errors.CoverageInputError: the kept notes' stamps
                need two readers, or the configured ``coverage_tool``'s name
                proves it cannot read one of them (``field=None``).
            otto.host.errors.CoverageToolMissingError: the default tool the data
                needs is not on ``PATH``.
        """
        tool = configured.coverage_tool
        family = _one_family(label, directory, notes, by_writer=tool is None)
        if tool is not None:
            _check_family(configured.tier, tool, directory, family)
            gcov = tool.path
        else:
            gcov = self._discover(configured.tier, label, directory, family)
        return toolchain_for(gcov)

    def _discover(self, tier: str, label: str, directory: Path, family: _Family | None) -> Path:
        key = setting_key(tier, "coverage_tool")
        found: Path | None = None
        if family is not None:
            stamp = family.routing_stamp
            gnu = family.gcc48 is None and not family.is_llvm
            found = gcov_for_stamp(
                stamp,
                family.stamps[stamp],
                system_major=self._scope.system_major() if gnu else None,
                subject=StampSubject(
                    name=f"unit tier {label} (directory {directory})",
                    log=f"unit {label}",
                    remedy=f"set `{key}`",
                    where=directory,
                    unit="directory",
                ),
                files=family.gcc48,
                scope=self._scope,
            )
        if found is None:
            return _default_tool("gcov", "coverage_tool", tier, label, directory)
        return found


def _one_family(
    label: str, directory: Path, notes: list[Path], *, by_writer: bool
) -> _Family | None:
    """Return the one reader the known stamps of *notes* need; ``None`` when none is known.

    With *by_writer* (no configured reader), reading each notes file once, a
    directory holding a ``408`` file (:func:`~otto.host.gcovformat.is_408_stamp`)
    and no GNU family's stamp is a ``408`` set, whatever the order: its family
    carries who wrote the notes (:func:`~otto.host.gcovformat.tally_gcc48_files`),
    named ``gcc 4.8`` when gcc 4.8 wrote every one that counts, ``llvm-cov``
    otherwise; ``408`` stamps no family names (``408R``) belong to it too.
    """
    families: dict[str, dict[str, Path]] = {}
    four_08: dict[str, Path] = {}
    writers = []
    for path in notes:
        found = read_gcov_writer(path) if by_writer else None
        stamp = found.stamp if found is not None else read_gcov_version(path)
        if stamp is None:
            continue  # an unreadable stamp proves nothing
        if found is not None:
            writers.append(found)
            if is_408_stamp(stamp):
                four_08.setdefault(stamp, path)
        if (name := _family_of(stamp)) is not None:
            families.setdefault(name, {}).setdefault(stamp, path)
    found_families = [_Family(name=name, stamps=stamps) for name, stamps in families.items()]
    if len(found_families) > 1:
        first, second = found_families[:2]
        raise CoverageInputError(
            f"unit tier {label}: {directory} holds notes for more than one reader — "
            f"{first.notes} is {first.name}'s (gcov stamp {first.stamp!r}) and {second.notes} "
            f"is {second.name}'s (gcov stamp {second.stamp!r}). No single reader decodes both; "
            "build them into separate directories.",
            field=None,
        )
    family = next(iter(found_families), None)
    if not four_08 or (family is not None and not family.is_llvm):
        return family
    counted = tally_gcc48_files(writers)
    stamps = {**(family.stamps if family is not None else {}), **four_08}
    return _Family(name=_GCC_48 if counted.all_gcc else _LLVM_COV, stamps=stamps, gcc48=counted)


def _check_family(tier: str, tool: ConfiguredTool, directory: Path, family: _Family | None) -> None:
    """Refuse a configured reader whose name proves it cannot read one of the stamps."""
    if family is None:
        return
    name = tool.path.name
    stamp = family.stamp
    if is_llvm_cov(name) and not family.is_llvm:
        reads = f"an llvm-cov reads only gcov stamps {_LLVM_COV_STAMPS}"
    elif _proves_gnu(name) and family.is_llvm and (unread := family.gnu_unreadable(name)):
        stamp, reads = unread.stamp, unread.reason
        if unread.two_readers:
            key = setting_key(tier, "coverage_tool")
            raise CoverageInputError(
                f"{key} = {tool.written!r} cannot read {directory}: {reads}, and "
                f"{family.stamps[_GCC_48_STAMP]} is gcov stamp {_GCC_48_STAMP!r} while "
                f"{family.stamps[_GCC_11_STAMP]} is gcov stamp {_GCC_11_STAMP!r}. Build the "
                "two into separate directories, or leave the reader to llvm-cov if clang "
                "wrote both.",
                field=None,
            )
    else:
        return
    key = setting_key(tier, "coverage_tool")
    raise CoverageInputError(
        f"{key} = {tool.written!r} cannot read {directory}: {reads}, and "
        f"{family.stamps[stamp]} is {family.name}'s (gcov stamp {stamp!r}). Name a reader for "
        f"gcov stamp {stamp!r}, or leave the setting unset to let the stamp choose.",
        field=None,
    )


def _default_tool(tool: str, field_name: str, tier: str, label: str, directory: Path) -> Path:
    """Return *tool* from ``PATH``, the default when *field_name* is not configured."""
    key = setting_key(tier, field_name)
    found = shutil.which(tool)
    if found is None:
        raise CoverageToolMissingError(
            f"unit tier {label}: capturing {directory} needs `{tool}`, but no `{tool}` is on "
            f"PATH. Install it, or set `{key}`."
        )
    return Path(found).absolute()
