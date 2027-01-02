"""A copy of otto_kmodcov whose allocations fail on request, and the call sites it can fail.

``kmodcov_override/kmodcov_local.h`` replaces the library's allocation names; the
library's own files are never changed. A scenario selects one call site for one
task through the module parameter ``fail_at`` and reads the header's log line back.
"""

import re
import shutil
from dataclasses import dataclass
from pathlib import Path

OVERRIDE_HEADER = Path(__file__).parent / "kmodcov_override" / "kmodcov_local.h"

FAIL_AT = "/sys/module/otto_kmodcov/parameters/fail_at"

_CALL = re.compile(r"\bKMODCOV_(ALLOC_ARRAY|ALLOC|STRDUP|MEMDUP|ASPRINTF|BIG_ALLOC)\(")

_HOME, _HOME_FLAG = "kmodcov", "-DKMODCOV_OVERRIDE_HOME"
"""The one source file of the library that defines the selector, and what tells the header so."""


@dataclass(frozen=True)
class Site:
    """One allocation call in the library: the *order*-th *operation* of *file* (from 1)."""

    file: str
    operation: str
    order: int


@dataclass(frozen=True)
class Sites:
    """Where one compiler's build of the library allocates: every call, and no other's."""

    sources: "tuple[str, ...]"
    """The files that build compiles."""
    registration: "tuple[Site, ...]"
    dump: "tuple[Site, ...]"
    counter_storage: Site
    """Where a registration copies a function's counters to."""
    seed_buffer: Site
    """Where a dump reads the old file into."""
    output_buffer: Site
    """Where a dump builds the new file."""

    @property
    def numbered(self) -> "tuple[tuple[str, Site], ...]":
        """Each call site with its operation; the guest's script knows them by their place here."""
        return (*(("load", s) for s in self.registration), *(("dump", s) for s in self.dump))


_SEED_BUFFER = Site("kmodcov.c", "BIG_ALLOC", 1)
_OUTPUT_BUFFER = Site("kmodcov.c", "BIG_ALLOC", 2)


def _sites(*backend: str, registration: "tuple[Site, ...]", counter_storage: Site) -> Sites:
    """Return the sites of ``kmodcov.c``, which every build has, and those of a *backend*.

    Nothing in a backend allocates in a dump.
    """
    return Sites(
        sources=("kmodcov.c", *backend),
        registration=(
            Site("kmodcov.c", "ALLOC", 1),
            Site("kmodcov.c", "ALLOC_ARRAY", 1),
            Site("kmodcov.c", "STRDUP", 2),
            *registration,
        ),
        dump=(
            Site("kmodcov.c", "STRDUP", 1),
            _SEED_BUFFER,
            Site("kmodcov.c", "ASPRINTF", 1),
            _OUTPUT_BUFFER,
        ),
        counter_storage=counter_storage,
        seed_buffer=_SEED_BUFFER,
        output_buffer=_OUTPUT_BUFFER,
    )


_SITES = {
    "gcc": _sites(
        "kmodcov_gcc.c",
        "kmodcov_gcc_abi.c",
        registration=(
            Site("kmodcov_gcc.c", "MEMDUP", 1),
            Site("kmodcov_gcc.c", "STRDUP", 1),
            Site("kmodcov_gcc.c", "ALLOC_ARRAY", 1),
            Site("kmodcov_gcc.c", "ALLOC", 1),
            Site("kmodcov_gcc.c", "BIG_ALLOC", 1),
        ),
        counter_storage=Site("kmodcov_gcc.c", "BIG_ALLOC", 1),
    ),
    "clang21": _sites(
        "kmodcov_clang.c",
        registration=(
            # What LLVM's calls describe: a record of the unit, and one of each function.
            Site("kmodcov_clang.c", "ALLOC", 1),
            Site("kmodcov_clang.c", "ALLOC", 2),
            # The copy the counts are added up in: the unit, its name, each function.
            Site("kmodcov_clang.c", "MEMDUP", 2),
            Site("kmodcov_clang.c", "STRDUP", 1),
            Site("kmodcov_clang.c", "MEMDUP", 1),
            Site("kmodcov_clang.c", "BIG_ALLOC", 1),
        ),
        counter_storage=Site("kmodcov_clang.c", "BIG_ALLOC", 1),
    ),
}


def sites(compiler: str) -> Sites:
    """Return the call sites of the library as *compiler* (a name of ``ROUTES``) builds it.

    The one list of them: what the guest's script is given, what the judge expects and how
    many loads the scenario needs all come from here.
    """
    return _SITES[compiler]


def site_lines(library: Path, own: Sites) -> "dict[Site, tuple[int, int]]":
    """Every allocation call in *own*'s sources of *library*, with its first and last line."""
    found: "dict[Site, tuple[int, int]]" = {}
    for name in own.sources:
        text = (library / name).read_text()
        seen: "dict[str, int]" = {}
        for match in _CALL.finditer(text):
            operation = match.group(1)
            seen[operation] = seen.get(operation, 0) + 1
            first = text.count("\n", 0, match.start()) + 1
            last = first + text.count("\n", match.start(), _call_end(text, match.end()))
            found[Site(name, operation, seen[operation])] = (first, last)
    return found


def _call_end(text: str, inside: int) -> int:
    """The offset of the parenthesis that closes the call whose arguments start at *inside*."""
    depth = 1
    for offset in range(inside, len(text)):
        depth += {"(": 1, ")": -1}.get(text[offset], 0)
        if not depth:
            return offset
    raise ValueError("a KMODCOV_ call never closes")


def fail_at(pid: "int | str", site: Site, lines: "dict[Site, tuple[int, int]]") -> str:
    """The ``fail_at`` value that fails *site* for *pid* (a number, or a shell's ``$$``)."""
    first, last = lines[site]
    return f"{pid}:{first}-{last}:{site.file}"


def stage_override_library(library: Path, out: Path) -> Path:
    """Copy the library at *library* to *out* with the failing allocations; answer *out*.

    The copy's own ``build.sh`` then builds it like the committed one, and the script that
    builds without kbuild does with :func:`nokbuild_options`.
    """
    shutil.rmtree(out, ignore_errors=True)
    shutil.copytree(library, out, ignore=shutil.ignore_patterns("__pycache__", "*.o", "*.ko"))
    shutil.copy(OVERRIDE_HEADER, out / OVERRIDE_HEADER.name)
    with (out / "Kbuild").open("a") as kbuild:
        kbuild.write(f"CFLAGS_{_HOME}.o += {_HOME_FLAG}\n")
    return out


def nokbuild_options(staged: Path) -> "list[str]":
    """What tells the script that builds without kbuild what the *staged* Kbuild file says."""
    return ["--local", str(staged / OVERRIDE_HEADER.name), "--cflag", f"{_HOME}.c:{_HOME_FLAG}"]
