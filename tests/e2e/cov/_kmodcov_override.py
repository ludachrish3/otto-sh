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

SOURCES = ("kmodcov.c", "kmodcov_gcc.c", "kmodcov_gcc_abi.c")
"""The files a gcc build of the library compiles."""

FAIL_AT = "/sys/module/otto_kmodcov/parameters/fail_at"

_CALL = re.compile(r"\bKMODCOV_(ALLOC_ARRAY|ALLOC|STRDUP|MEMDUP|ASPRINTF|BIG_ALLOC)\(")

_HOME_LINE = "CFLAGS_kmodcov.o += -DKMODCOV_OVERRIDE_HOME\n"


@dataclass(frozen=True)
class Site:
    """One allocation call in the library: the *order*-th *operation* of *file* (from 1)."""

    file: str
    operation: str
    order: int


REGISTRATION_SITES = (
    Site("kmodcov.c", "ALLOC", 1),
    Site("kmodcov.c", "ALLOC_ARRAY", 1),
    Site("kmodcov.c", "STRDUP", 2),
    Site("kmodcov_gcc.c", "MEMDUP", 1),
    Site("kmodcov_gcc.c", "STRDUP", 1),
    Site("kmodcov_gcc.c", "ALLOC_ARRAY", 1),
    Site("kmodcov_gcc.c", "ALLOC", 1),
    Site("kmodcov_gcc.c", "BIG_ALLOC", 1),
)
COUNTER_STORAGE = Site("kmodcov_gcc.c", "BIG_ALLOC", 1)
SEED_BUFFER = Site("kmodcov.c", "BIG_ALLOC", 1)
OUTPUT_BUFFER = Site("kmodcov.c", "BIG_ALLOC", 2)
DUMP_SITES = (
    Site("kmodcov.c", "STRDUP", 1),
    SEED_BUFFER,
    Site("kmodcov.c", "ASPRINTF", 1),
    OUTPUT_BUFFER,
)


def site_lines(library: Path) -> "dict[Site, tuple[int, int]]":
    """Every allocation call in the gcc build of *library*, with its first and last line."""
    found: "dict[Site, tuple[int, int]]" = {}
    for name in SOURCES:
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

    The copy's own ``build.sh`` then builds it like the committed one.
    """
    shutil.rmtree(out, ignore_errors=True)
    shutil.copytree(library, out, ignore=shutil.ignore_patterns("__pycache__", "*.o", "*.ko"))
    shutil.copy(OVERRIDE_HEADER, out / OVERRIDE_HEADER.name)
    with (out / "Kbuild").open("a") as kbuild:
        kbuild.write(_HOME_LINE)
    return out
