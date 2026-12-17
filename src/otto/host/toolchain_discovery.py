"""Resolve the gcov that reads a build's counters from the data's own stamp.

A ``.gcno``/``.gcda`` embeds no compiler path, but its header carries the
gcov *format version stamp* its writer chose: GCC stamps its own release
(``B33*`` for 13.3, ``504*`` for 5.4); ``clang --coverage`` stamps the GCC 4.8-era ``408*``
(``402*`` before clang 11) up to clang 19 and gcc 11.1.0's ``B11*`` from
clang 20. The stamp chooses the reader
(:func:`~otto.host.gcovformat.is_llvm_stamp`), and for gcc 4.8's ``408``
stamps who wrote the files too:

* **llvm-cov's stamps** (``402*``, ``408*``, ``B11*``) are read by
  ``llvm-cov gcov``, resolved from ``PATH`` here. GNU gcov refuses or
  crashes on clang's ``402*``/``408*``, and a gcov 12 or later reads
  ``B11*`` as empty. gcc 4.8 stamps ``408*`` too (Red Hat's ``408R``), and
  llvm-cov reports each call in its data as two extra branches, so a set of
  files gcc 4.8 positively wrote, every one
  (:func:`~otto.host.gcovformat.read_gcov_writer`), is read by gcov 4.8
  when one is found (``gcov-4.8`` on ``PATH``, or a system ``gcov`` 4.8).
  Any other set stays with the stamp's reader, and a warning names the gcc
  4.8 files it holds. gcc 11.1.0 stamps
  ``B11*`` too, and llvm-cov loses counts on its data, so that build names
  its ``gcov-11`` by hand;
* **every other stamp** names a GCC major, and gcov reads only its own
  major's record format, so a stamp from another major than the system
  gcov's is read by that major's ``gcov-<major>`` from ``PATH`` (gcc 5 and 6
  stamp a digit-led ``5NN*``/``6NN*``, gcc 7 on a letter-led word); gcc 4.7's
  ``407*`` and gcc 4.9's ``409*`` are read by ``gcov-4.7`` and ``gcov-4.9``.

A cross toolchain cannot be *located* from a stamp (it names a compiler,
never a target) and must be named by hand: in the host's ``toolchain`` for a
product, in the tier's own ``toolchain`` for a unit capture. The rule
(:func:`gcov_for_stamp`) names whichever subject its caller gives it.
"""

import itertools
import logging
import os
import re
import shutil
import subprocess
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from ..host.toolchain import Toolchain
from ..layout import product_label
from .errors import CoverageToolMissingError
from .gcovformat import (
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

logger = logging.getLogger(__name__)

# llvm-cov binary names: plain, or Debian/Ubuntu's versioned `llvm-cov-18`.
_LLVM_COV_NAME = re.compile(r"^llvm-cov(-\d+)?$")

# Files sampled for a stamp per directory; one readable header decides.
_GCNO_SAMPLE_LIMIT = 5

# llvm-cov's stamps as a message names them: ``402*/408*/B11*``.
_LLVM_COV_STAMPS = "/".join(sorted(LLVM_COV_STAMPS))

_GCOV_VERSION_RE = re.compile(r"\b(\d+)\.(\d+)(?:\.\d+)?\b")

# The gcov that reads gcc 4.8's files, and its release.
_GCOV_48 = "gcov-4.8"
_GCC_48_MAJOR, _GCC_48_MINOR = 4, 8


def read_gcno_version(gcno: Path) -> str | None:
    """:func:`~otto.host.gcovformat.read_gcov_version` under the name the ``.gcno`` callers use."""
    return read_gcov_version(gcno)


def _probe(argv: list[str]) -> str | None:
    """Return the stdout of *argv* run to a zero exit, or ``None``.

    ``None`` when the program is missing, cannot run, times out or exits
    non-zero. The one synchronous run of a gcov for what it says about itself.
    """
    try:
        proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
            argv, capture_output=True, text=True, check=False, timeout=30
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def system_gcov_major(gcov: str = "gcov") -> int | None:
    """Return the major *gcov* reports for ``--version``, or ``None``.

    ``gcov (Ubuntu 13.3.0-6ubuntu2~24.04.1) 13.3.0`` is 13. The LAST
    version-like token on the line is the one that matters — a packager's
    parenthesized build string can carry one of its own, and it comes first:
    ``gcov (crosstool-NG 1.25.0.196_227d99d) 12.2.0`` is 12, not 1. ``None``
    when the tool is missing, exits non-zero, or prints no version on its
    first line; the caller then treats every GCC stamp as another major.
    """
    version = system_gcov_version(gcov)
    return None if version is None else version.major


@dataclass(frozen=True)
class GcovRelease:
    """The major and minor a gcov reports for ``--version``."""

    major: int
    minor: int


def system_gcov_version(gcov: str = "gcov") -> GcovRelease | None:
    """Return the release *gcov* reports for ``--version``, read as :func:`system_gcov_major` does.

    ``gcov (Ubuntu 4.8.4-2ubuntu1~14.04.4) 4.8.4`` is major 4, minor 8. ``None``
    when the tool is missing, exits non-zero, or prints no version on its first line.
    """
    stdout = _probe([gcov, "--version"])
    if stdout is None:
        return None
    first = stdout.splitlines()[0] if stdout else ""
    matches = list(_GCOV_VERSION_RE.finditer(first))
    if not matches:
        return None
    return GcovRelease(major=int(matches[-1].group(1)), minor=int(matches[-1].group(2)))


def _first_stamp(files: Iterable[Path]) -> tuple[str, Path] | tuple[None, None]:
    """Return the stamp of the first readable gcov file among the first few of *files*."""
    for path in itertools.islice(files, _GCNO_SAMPLE_LIMIT):
        stamp = read_gcov_version(path)
        if stamp is not None:
            return stamp, path
    return None, None


def toolchain_for(gcov: Path | None) -> Toolchain:
    """Build the toolchain of a discovered reader: *gcov* at the root, or the default gcov.

    The one constructor for a toolchain otto finds on its own, a product's
    and a unit tier's alike; ``None`` keeps :class:`Toolchain`'s default.
    """
    return Toolchain(sysroot=Path("/")) if gcov is None else Toolchain(sysroot=Path("/"), gcov=gcov)


@dataclass(frozen=True)
class StampSubject:
    """Whose coverage data a stamp came from, as the stamp rule's diagnostics name it."""

    name: str
    """The subject in a sentence, such as ``product 'app' on host 'test1'``."""
    log: str
    """The subject's short label at the head of a log line, such as ``test1/app``."""
    remedy: str
    """How to name the reader by hand, as an imperative clause."""
    where: Path
    """The directory whose data it is, as a warning about its stamp names it."""
    unit: str = "product"
    """``product`` or ``directory``, what a build keeps apart to change its reader."""


def _product_subject(gcda_dir: Path) -> StampSubject:
    """Return the subject of one ``<cov>/<host>/<product>`` directory."""
    host, product = gcda_dir.parent.name, gcda_dir.name
    return StampSubject(
        name=f"product '{product}' on host '{host}'",
        log=product_label(host, product),
        remedy="name the gcov to use in the host's `toolchain.gcov`",
        where=gcda_dir,
    )


def _build_subject(gcno_dir: Path) -> StampSubject:
    """Return the subject of one embedded build directory, read at collection."""
    return StampSubject(
        name=f"the build in {gcno_dir}",
        log=str(gcno_dir),
        remedy="name the gcov to use in the host's `toolchain.gcov`",
        where=gcno_dir,
        unit="build directory",
    )


def _missing_tool(
    subject: StampSubject, stamp: str, release: str | None, tool: str, package: str | None
) -> CoverageToolMissingError:
    """Name the stamp and the reader it needs: gcc *release*'s ``gcov-<release>``, or llvm-cov.

    *release* is a GCC major (``"12"``) or, for gcc 4, major and minor
    (``"4.7"``); ``None`` names an llvm-cov stamp. *package* is the one to
    install for *tool*, or ``None`` when otto names none (a gcc older than 7).
    """
    if release is None:
        needs = f"has gcov stamp {stamp!r}, read by `{tool}`,"
    else:
        needs = (
            f"was written by gcc {release} (gcov stamp {stamp!r}) and needs `{tool}` to read it,"
        )
    if package is None:
        way_out = f"No current distribution packages it: {subject.remedy}."
    else:
        way_out = f"Install it (`apt install {package}`), or {subject.remedy}."
    return CoverageToolMissingError(
        f"Coverage data for {subject.name} {needs} but no `{tool}` is on PATH. {way_out}"
    )


class ReaderScope:
    """What one reader resolution shares across its directories: one probe, one notice.

    A resolution (one unit report's directories; one collection's embedded
    builds and product captures together; one report's captures) makes one and
    hands it to every :func:`gcov_for_stamp` call, so the system gcov's
    ``--version`` runs at most once and the gcc 4.8 warning is logged at most once.
    """

    def __init__(self) -> None:
        self._probed = False
        self._version: GcovRelease | None = None
        self._warned = False

    def _system_version(self) -> GcovRelease | None:
        if not self._probed:
            self._version = system_gcov_version()
            self._probed = True
        return self._version

    def system_major(self) -> int | None:
        """Return the system gcov's major, from this scope's one probe."""
        version = self._system_version()
        return None if version is None else version.major

    def system_is_48(self) -> bool:
        """Return whether the system gcov is 4.8, from this scope's one probe."""
        version = self._system_version()
        return version is not None and (version.major, version.minor) == (
            _GCC_48_MAJOR,
            _GCC_48_MINOR,
        )

    def claim_gcc48_warning(self) -> bool:
        """Return ``True`` the first time only: the gcc 4.8 warning is logged once per scope."""
        claimed = not self._warned
        self._warned = True
        return claimed


def count_gcc48_files(files: Iterable[Path]) -> Gcc48Files:
    """Count who wrote *files* (:func:`~otto.host.gcovformat.tally_gcc48_files`).

    Opens each file once, and reads past its 12-byte header only for a ``408`` stamp.
    """
    return tally_gcc48_files(read_gcov_writer(path) for path in files)


def gcov_for_stamp(
    stamp: str,
    sample: Path,
    *,
    system_major: int | None,
    subject: StampSubject,
    files: Gcc48Files | None = None,
    scope: ReaderScope | None = None,
) -> Path | None:
    """Return the reader a gcov *stamp* needs, or ``None`` for the default ``gcov``.

    A ``408`` stamp (:func:`~otto.host.gcovformat.is_408_stamp`: ``408*``, or
    Red Hat's ``408R``) names a set whose writers decide (*files*, the set the
    reader is for; *sample* alone when ``None``). When gcc 4.8 positively wrote
    every file of it that counts, it resolves ``gcov-4.8`` from ``PATH``, else
    ``None`` when the system gcov is 4.8 (probed once per *scope*). Any other
    ``408`` set, and a gcc 4.8 set with no gcov 4.8, resolves ``llvm-cov`` from
    ``PATH``, never the default gcov; when gcc 4.8 wrote any of its files, one
    warning per *scope*, after ``llvm-cov`` is found, says each call in them
    counts as two extra branches. Any other stamp ignores *files*: one of
    llvm-cov's (``402*``, ``B11*``) resolves ``llvm-cov`` from ``PATH``; gcc
    4.7's ``407*`` and gcc 4.9's ``409*`` resolve ``gcov-4.7`` and
    ``gcov-4.9`` from ``PATH``, whatever *system_major* is; a GCC stamp whose
    major is *system_major* (the system gcov's, or ``None`` when it could not
    be probed) returns ``None``; any other GCC major resolves ``gcov-<major>``
    from ``PATH``; a stamp that decodes to no major returns ``None`` with one
    warning naming the subject's directory and *sample*, the file it came
    from. Every diagnostic names *subject*.

    Raises:
        CoverageToolMissingError: the tool the data needs is not on ``PATH``.
    """
    if not is_408_stamp(stamp):
        return _stamp_reader(stamp, sample, system_major=system_major, subject=subject)
    scope = ReaderScope() if scope is None else scope
    files = count_gcc48_files([sample]) if files is None else files
    if files.all_gcc:
        gcov_48 = shutil.which(_GCOV_48)
        if gcov_48 is not None:
            _log_gcc48_reader(subject, files, gcov_48)
            return Path(gcov_48)
        if system_major in (None, _GCC_48_MAJOR) and scope.system_is_48():
            _log_gcc48_reader(subject, files, "the system gcov 4.8")
            return None
    llvm_cov = _llvm_cov_reader(subject, stamp)
    if files.gcc and scope.claim_gcc48_warning():
        _warn_gcc48(subject, files)
    return llvm_cov


def _stamp_reader(
    stamp: str, sample: Path, *, system_major: int | None, subject: StampSubject
) -> Path | None:
    """Apply the stamp rule of :func:`gcov_for_stamp`, without gcc 4.8's routing."""
    if is_llvm_stamp(stamp):
        return _llvm_cov_reader(subject, stamp)
    if (release := gcc4_release(stamp)) is not None:
        return _gcc_gcov(subject, stamp, release)
    major = gcov_stamp_major(stamp)
    if major is None:
        logger.warning(
            "%s: gcov stamp %r (from %s) decodes to no GCC major; using the default gcov",
            subject.where,
            stamp,
            sample.name,
        )
        return None
    if major == system_major:
        return None
    return _gcc_gcov(subject, stamp, str(major))


def _llvm_cov_reader(subject: StampSubject, stamp: str) -> Path:
    """Resolve ``llvm-cov`` from ``PATH`` for *stamp*'s data."""
    llvm_cov = _find_llvm_cov()
    if llvm_cov is None:
        raise _missing_tool(subject, stamp, None, "llvm-cov", "llvm")
    logger.info(
        "%s: gcov stamp %r is llvm-cov's (stamps %s); reading counters with %s",
        subject.log,
        stamp,
        _LLVM_COV_STAMPS,
        llvm_cov,
    )
    return llvm_cov


def _files(count: int) -> str:
    return f"{count} coverage file" if count == 1 else f"{count} coverage files"


def _log_gcc48_reader(subject: StampSubject, files: Gcc48Files, reader: str) -> None:
    logger.info(
        "%s: gcc 4.8 wrote the %s in %s; reading counters with %s",
        subject.log,
        _files(files.gcc),
        subject.where,
        reader,
    )


def _warn_gcc48(subject: StampSubject, files: Gcc48Files) -> None:
    """Tell the user llvm-cov reads gcc 4.8's files, counting each call as two extra branches."""
    if files.all_gcc:
        why = (
            f"gcc 4.8 wrote the {_files(files.gcc)} in {subject.where}, but no gcov 4.8 is "
            f"found (`{_GCOV_48}` on PATH, or a system `gcov` 4.8), so llvm-cov reads them"
        )
        fix = (
            f"Install gcov 4.8 as `{_GCOV_48}` on PATH, or name a gcov 4.8 yourself: "
            f"{subject.remedy}"
        )
    else:
        why = (
            f"{subject.where} holds {_files(files.gcc + files.others)}: {files.gcc} written "
            f"by gcc 4.8, {files.others} not recognised as gcc 4.8's, so gcov 4.8 is not used "
            "and llvm-cov reads them all"
        )
        fix = f"Keep the gcc 4.8 objects in a {subject.unit} of their own"
    logger.warning(
        "%s: %s; each call in the gcc 4.8 files counts as two extra branches. %s.",
        subject.log,
        why,
        fix,
    )


# The oldest gcc major otto names a package for when its gcov is missing.
_FIRST_PACKAGED_GCC = 7


def _major_of(release: str) -> int:
    """Return the major of gcc *release* (``"4.9"`` is 4, ``"12"`` 12)."""
    return int(release.split(".", 1)[0])


def _gcc_gcov(subject: StampSubject, stamp: str, release: str) -> Path:
    """Resolve ``gcov-<release>`` from ``PATH`` for gcc *release*'s *stamp*."""
    tool = f"gcov-{release}"
    found = shutil.which(tool)
    if found is None:
        # otto names a package for gcc 7 and later only; an older gcc's gcov is
        # named in the setting the message gives.
        package = f"gcc-{release}" if _major_of(release) >= _FIRST_PACKAGED_GCC else None
        raise _missing_tool(subject, stamp, release, tool, package)
    logger.info(
        "%s: gcov stamp %r is gcc %s's; reading counters with %s",
        subject.log,
        stamp,
        release,
        found,
    )
    return Path(found)


def discover_toolchain_from_gcda(
    gcda_dir: Path, *, system_major: int | None, scope: ReaderScope | None = None
) -> Toolchain | None:
    """Return the gcov the ``.gcda`` files under *gcda_dir* need, or ``None`` for the default.

    *gcda_dir* is one ``<cov>/<host>/<product>`` directory; the stamp of its
    first readable ``.gcda`` decides, by :func:`gcov_for_stamp`; a ``408``
    stamp first counts who wrote every ``.gcda`` of the directory, so gcov 4.8
    reads it only when gcc 4.8 wrote them all. A directory with no readable
    ``.gcda`` returns ``None`` and is left to gcov.

    Raises:
        CoverageToolMissingError: the tool the data needs is not on ``PATH``.
    """
    data = sorted(gcda_dir.rglob("*.gcda"))
    stamp, sample = _first_stamp(data)
    if stamp is None or sample is None:
        logger.debug("No readable .gcda under %s; leaving the choice to the default gcov", gcda_dir)
        return None
    gcov = gcov_for_stamp(
        stamp,
        sample,
        system_major=system_major,
        subject=_product_subject(gcda_dir),
        files=_gcc48_files(stamp, lambda: data),
        scope=scope,
    )
    return None if gcov is None else toolchain_for(gcov)


def discover_toolchain_from_gcno(
    gcno_dir: Path, *, scope: ReaderScope | None = None
) -> Toolchain | None:
    """Return a toolchain reading with the reader the ``.gcno`` files under *gcno_dir* need.

    ``None`` when they need none.

    The collect-time rule for an embedded build directory: one of llvm-cov's
    stamps resolves an ``llvm-cov`` from ``PATH``, by :func:`gcov_for_stamp`
    (gcov 4.8 when gcc 4.8 wrote every ``408`` notes file and one is found);
    a GCC stamp returns ``None`` (the host's configured or default cross gcov
    applies, and a mismatch fails loudly at capture with
    :class:`~otto.coverage.errors.CoverageToolVersionError`), as does a
    directory with no readable ``.gcno``.

    Args:
        gcno_dir: Directory tree containing the build's ``.gcno`` files.
        scope: The resolution this build belongs to, for one gcc 4.8 warning
            across its build directories; a fresh one when ``None``.

    Raises:
        CoverageToolMissingError: the stamp is llvm-cov's and no ``llvm-cov``
            is on ``PATH``.
    """
    stamp, sample = _first_stamp(gcno_dir.rglob("*.gcno"))
    if stamp is None or sample is None:
        logger.debug("No readable .gcno files under %s", gcno_dir)
        return None
    if not is_llvm_stamp(stamp) and not is_408_stamp(stamp):
        logger.debug(
            "%s carries GCC-family gcov stamp %r; leaving the default gcov in place",
            sample,
            stamp,
        )
        return None
    reader = gcov_for_stamp(
        stamp,
        sample,
        system_major=None,
        subject=_build_subject(gcno_dir),
        files=_gcc48_files(stamp, lambda: gcno_dir.rglob("*.gcno")),
        scope=scope,
    )
    return None if reader is None else toolchain_for(reader)


def _gcc48_files(stamp: str, files: Callable[[], Iterable[Path]]) -> Gcc48Files | None:
    """Count who wrote *files* (listed only then) when the sampled *stamp* is a ``408`` one."""
    return count_gcc48_files(files()) if is_408_stamp(stamp) else None


def is_llvm_cov(tool: str) -> bool:
    """Return whether *tool*'s basename is an ``llvm-cov`` (``llvm-cov`` or ``llvm-cov-<N>``)."""
    return _LLVM_COV_NAME.match(Path(tool).name) is not None


def gcov_argv(gcov: str) -> list[str]:
    """Return the argv prefix that runs *gcov* as gcov.

    ``llvm-cov`` reads coverage only through its ``gcov`` subcommand.
    """
    return [gcov, "gcov"] if is_llvm_cov(gcov) else [gcov]


# Short options a gcov ``--help`` line may offer without a long name (llvm-cov
# lists only short ones), and the capability each one names.
_SHORT_CAPABILITY = {
    "a": "all-blocks",
    "b": "branch-probabilities",
    "c": "branch-counts",
    "i": "intermediate-format",
    "p": "preserve-paths",
    "t": "stdout",
    "x": "hash-filenames",
}
_LONG_OPTION = re.compile(r"--([a-z][a-z-]*)")
_SHORT_OPTION = re.compile(r"\s*-([a-z])\b")


def gcov_help_capabilities(help_text: str) -> frozenset[str]:
    """Return the capabilities a gcov ``--help`` text offers.

    Per line: the first ``--<word>`` names the capability; else a line
    opening with ``-<letter>`` names the capability that letter stands for
    in ``_SHORT_CAPABILITY``, and any other letter names nothing.
    """
    found: set[str] = set()
    for line in help_text.splitlines():
        long = _LONG_OPTION.search(line)
        if long is not None:
            found.add(long.group(1))
            continue
        short = _SHORT_OPTION.match(line)
        if short is not None and short.group(1) in _SHORT_CAPABILITY:
            found.add(_SHORT_CAPABILITY[short.group(1)])
    return frozenset(found)


def gcov_help_argv(gcov: str) -> list[str]:
    """Return the argument list that asks *gcov* (or ``llvm-cov gcov``) for its ``--help``."""
    return [*gcov_argv(gcov), "--help"]


def _find_llvm_cov() -> Path | None:
    """Find ``llvm-cov`` on ``PATH``: the plain name, else the highest ``llvm-cov-<N>``."""
    plain = shutil.which("llvm-cov")
    if plain:
        return Path(plain)

    candidates: list[tuple[int, Path]] = []
    for path_dir in os.get_exec_path():
        for exe in Path(path_dir).glob("llvm-cov-*"):
            match = re.fullmatch(r"llvm-cov-(\d+)", exe.name)
            if match and os.access(exe, os.X_OK):
                candidates.append((int(match.group(1)), exe))
    if not candidates:
        return None
    return max(candidates)[1]
