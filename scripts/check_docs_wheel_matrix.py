#!/usr/bin/env python3
"""Fail if the docs' air-gap wheel claims drift from uv.lock.

The download recipe is in docs/installation.md, the "Native-extension
dependencies" table in docs/dependencies.md; the gate reads both.

``check_docs_dependency_table.py`` keeps the *direct runtime dependency* table
honest against ``pyproject.toml``. This gate answers the harder, air-gap
question that table cannot: for every non-pure runtime dependency, does a
wheel actually exist for every Python otto claims to support?

It reads three committed sources of truth and cross-checks four claims:

1. The download recipe's Python list covers exactly the minors declared in
   ``[project] classifiers`` -- a recipe that skips 3.12 builds a bundle that
   cannot install on 3.12.
2. Every package in the runtime closure that ships binary wheels appears in
   the "Native-extension dependencies" table, and nothing else does.
3. Each such row's "Wheel matrix" cell matches what the lock's wheel filenames
   actually say (``abi3`` spans versions; ``any Python`` is a platform wheel
   tagged ``py3-none-<platform>``, which serves every version; ``per-version``
   does not).
4. Each such package really has an installable wheel for every supported minor
   on the documented Linux target, wherever the dependency markers select it
   there. A package reached only behind a marker the target does not satisfy
   (``gojsonnet`` is not installed on 3.15) is not installed on it, so it owes the
   target no wheel; the lock records no wheel for it there either.

Claim 4 is the one that matters inside the gap: a missing wheel there does not
surface until ``pip install --no-index`` runs on the isolated host, long after
the media has crossed. Dev dependencies are deliberately out of scope -- they
never enter the wheel bundle.

Usage: python scripts/check_docs_wheel_matrix.py [uv.lock pyproject.toml DOCS...]
       python scripts/check_docs_wheel_matrix.py --minor 3.15 [--arch aarch64] [uv.lock]

``--minor`` asks claim 4 alone of a Python otto does NOT declare yet: does
every binary runtime dependency in the lock have an installable wheel for it
on Linux ``--arch`` (the documented x86_64 target by default)?
It is the next-Python canary's readiness rung (``.github/workflows/nightly.yml``),
so the day the last wheel lands is noticed by the same ratchet that watched
the rest of the climb.
"""

import re
import sys
from pathlib import Path

import tomli
from packaging.markers import Marker

ROOT_PACKAGE = "otto-sh"
SECTION_HEADING = "## Native-extension dependencies"

#: The air-gap recipe's documented default target. The gate checks this one
#: matrix rather than every platform: it is the target the docs actually tell
#: operators to download for, and a gap here is the gap that strands a lab.
TARGET_ARCH = "x86_64"

PURE = "pure"
ABI3 = "abi3"
ANY_PYTHON = "any Python"
PER_VERSION = "per-version"
PER_VERSION_PURE_FALLBACK = "per-version + pure fallback"

# `| `pkg` | pulled in by | wheel matrix | notes |` -- the backticked first
# cell is what distinguishes a data row from the header and separator rows.
ROW = re.compile(r"^\|\s*`([^`]+)`\s*\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|")
RECIPE_LOOP = re.compile(r"for\s+PYVER\s+in\s+([0-9.\s]+);")
CLASSIFIER = re.compile(r"^Programming Language :: Python :: (\d+)\.(\d+)$")
CPYTHON_TAG = re.compile(r"^cp(\d)(\d+)$")


class Tag:
    """One expanded wheel tag triple (interpreter, ABI, platform)."""

    __slots__ = ("abi", "interpreter", "platform")

    def __init__(self, interpreter: str, abi: str, platform: str) -> None:
        self.interpreter = interpreter
        self.abi = abi
        self.platform = platform

    @property
    def is_pure(self) -> bool:
        """True when this tag names a platform-independent, ABI-free wheel."""
        return self.abi == "none" and self.platform == "any"

    @property
    def is_any_python(self) -> bool:
        """True for a platform wheel tagged ``py3-none-<platform>``: binary, any CPython."""
        return self.abi == "none" and self.interpreter == "py3" and self.platform != "any"


def wheel_filename(wheel: dict) -> str:
    """Return the bare ``.whl`` filename for one uv.lock wheel entry."""
    return (wheel.get("url") or wheel.get("path") or "").rsplit("/", maxsplit=1)[-1]


def wheel_tags(filename: str) -> list[Tag]:
    """Expand a wheel filename's compressed tag set into individual tags.

    Parsed by hand rather than via ``packaging.utils.parse_wheel_filename``:
    the last three hyphen-separated fields are the tag sets regardless of how
    the project name or an optional build number is spelled, so splitting from
    the right cannot be tripped by an exotic name, and the gate keeps working
    if the resolver ever locks a distribution packaging refuses to parse.
    """
    if not filename.endswith(".whl"):
        return []
    parts = filename[: -len(".whl")].split("-")
    if len(parts) < 5:  # noqa: PLR2004 -- name, version, and three tag fields
        return []
    interpreters, abis, platforms = parts[-3], parts[-2], parts[-1]
    return [
        Tag(interpreter, abi, platform)
        for interpreter in interpreters.split(".")
        for abi in abis.split(".")
        for platform in platforms.split(".")
    ]


def classify(wheels: list[dict]) -> str:
    """Describe the wheel matrix a package ships: pure, abi3, any Python, or per-version."""
    tags = [tag for wheel in wheels for tag in wheel_tags(wheel_filename(wheel))]
    binary = [tag for tag in tags if not tag.is_pure]
    if not binary:
        return PURE
    if any(tag.abi == "abi3" for tag in binary):
        return ABI3
    if all(tag.is_any_python for tag in binary):
        return ANY_PYTHON
    return PER_VERSION_PURE_FALLBACK if len(binary) != len(tags) else PER_VERSION


def target_environment(
    minor: tuple[int, int], arch: str = TARGET_ARCH, system: str = "Linux"
) -> dict[str, str]:
    """Return the PEP 508 marker environment of CPython *minor* on *system*, *arch*."""
    major, minor_number = minor
    version = f"{major}.{minor_number}"
    return {
        "implementation_name": "cpython",
        "implementation_version": f"{version}.0",
        "os_name": "posix",
        "platform_machine": arch,
        "platform_python_implementation": "CPython",
        "platform_release": "",
        "platform_system": system,
        "platform_version": "",
        "python_full_version": f"{version}.0",
        "python_version": version,
        "sys_platform": system.lower(),
    }


def runtime_closure(
    lock: dict, environment: "dict[str, str] | None" = None
) -> dict[str, list[dict]]:
    """Map every transitively-reachable runtime package to its lock entries.

    Walks ``dependencies`` only. ``dev-dependencies`` are excluded by
    construction: they are not installed by ``pip install otto-sh`` and never
    belong in an air-gap bundle, so letting them reach the docs table would
    make the gate demand rows for packages operators never download.

    With an *environment* (a PEP 508 marker environment, such as
    :func:`target_environment`), the walk follows an edge only when its
    ``marker`` (if any) holds there, so a package reached only behind markers
    the environment does not satisfy is left out, transitively.
    """
    entries: dict[str, list[dict]] = {}
    for package in lock["package"]:
        entries.setdefault(package["name"], []).append(package)

    def followed(dependency: dict) -> bool:
        marker = dependency.get("marker")
        return environment is None or marker is None or Marker(marker).evaluate(environment)

    reached: dict[str, list[dict]] = {}
    root = entries.get(ROOT_PACKAGE, [{}])[0].get("dependencies", [])
    queue = [dep["name"] for dep in root if followed(dep)]
    while queue:
        name = queue.pop()
        if name in reached or name not in entries:
            continue
        reached[name] = entries[name]
        for entry in entries[name]:
            queue.extend(dep["name"] for dep in entry.get("dependencies", []) if followed(dep))
    return reached


def supported_minors(pyproject_text: str) -> list[tuple[int, int]]:
    """Return the Python minors declared in ``[project] classifiers``."""
    minors = []
    for classifier in tomli.loads(pyproject_text)["project"].get("classifiers", []):
        match = CLASSIFIER.match(classifier)
        if match:
            minors.append((int(match.group(1)), int(match.group(2))))
    return sorted(minors)


def parse_native_table(docs_text: str) -> dict[str, str]:
    """Map package -> declared wheel matrix from the native-extension table."""
    rows: dict[str, str] = {}
    in_section = False
    for line in docs_text.splitlines():
        if line.startswith("#"):
            in_section = line.strip() == SECTION_HEADING
            continue
        if not in_section:
            continue
        match = ROW.match(line)
        if match:
            rows[match.group(1)] = match.group(3)
    return rows


def parse_download_minors(docs_text: str) -> list[tuple[int, int]]:
    """Return the Python minors the air-gap download recipe loops over."""
    match = RECIPE_LOOP.search(docs_text)
    if match is None:
        return []
    minors = []
    for token in match.group(1).split():
        major, _, minor = token.partition(".")
        minors.append((int(major), int(minor)))
    return sorted(minors)


def _tag_supports(tag: Tag, minor: tuple[int, int], arch: str) -> bool:
    """Return True when one wheel tag installs on CPython ``minor`` for ``arch``."""
    if tag.is_pure:
        return True
    if arch not in tag.platform or "linux" not in tag.platform:
        return False
    if tag.is_any_python:
        # A platform wheel with no interpreter or ABI dependence (`uv` ships
        # `py3-none-<platform>`) installs on every CPython of this platform.
        return True
    match = CPYTHON_TAG.match(tag.interpreter)
    if match is None:  # pypy / graalpy / other non-CPython binary wheels
        return False
    wheel_version = (int(match.group(1)), int(match.group(2)))
    if tag.abi == "abi3":
        # Stable ABI is forward-compatible only: cp39-abi3 runs on 3.9+.
        return wheel_version <= minor
    # An exact-ABI wheel matches its own minor. `cp314t` (free-threaded) is a
    # distinct ABI and deliberately does NOT satisfy a stock interpreter.
    return tag.abi == tag.interpreter and wheel_version == minor


def wheel_gaps(
    name: str, wheels: list[dict], minors: list[tuple[int, int]], arch: str
) -> list[str]:
    """Report each supported minor with no installable wheel for ``arch``."""
    tags = [tag for wheel in wheels for tag in wheel_tags(wheel_filename(wheel))]
    return [
        f"{name}: no wheel for Python {major}.{minor} on {arch} "
        f"-- an air-gap bundle built for that interpreter would be incomplete"
        for major, minor in minors
        if not any(_tag_supports(tag, (major, minor), arch) for tag in tags)
    ]


def binary_closure(lock: dict) -> dict[str, list[dict]]:
    """Map each binary-wheel runtime dependency to every wheel the lock records for it."""
    return {
        name: wheels
        for name, entries in runtime_closure(lock).items()
        if classify(wheels := [w for entry in entries for w in entry.get("wheels", [])]) != PURE
    }


def closure_wheel_gaps(
    lock: dict, minors: list[tuple[int, int]], arch: str = TARGET_ARCH
) -> list[str]:
    """Claim 4: each binary runtime dependency with no installable wheel for a minor.

    A minor counts for a package only where the markers select the package on
    Linux *arch* under that minor (:func:`runtime_closure` with that minor's
    :func:`target_environment`). *arch* is the documented target by default;
    the next-Python canary passes the architecture its leg runs on.
    """
    selected = {
        minor: runtime_closure(lock, target_environment(minor, arch)).keys() for minor in minors
    }
    return [
        gap
        for name, wheels in sorted(binary_closure(lock).items())
        for gap in wheel_gaps(
            name, wheels, [minor for minor in minors if name in selected[minor]], arch
        )
    ]


def parse_minor(text: str) -> tuple[int, int]:
    """Read ``3.15`` as ``(3, 15)``; refuse anything that is not MAJOR.MINOR."""
    match = re.fullmatch(r"(\d+)\.(\d+)", text)
    if match is None:
        msg = f"--minor wants MAJOR.MINOR (e.g. 3.15), not {text!r}"
        raise SystemExit(msg)
    return int(match.group(1)), int(match.group(2))


def audit(lock: dict, pyproject_text: str, docs_text: str) -> list[str]:
    """Return every drift between the docs' air-gap claims and the lock."""
    problems: list[str] = []
    minors = supported_minors(pyproject_text)
    recipe = parse_download_minors(docs_text)
    table = parse_native_table(docs_text)

    problems.extend(
        f"Python {major}.{minor} is a supported classifier but the air-gap "
        f"download recipe never downloads for it"
        for major, minor in minors
        if (major, minor) not in recipe
    )
    problems.extend(
        f"the air-gap download recipe downloads for Python {major}.{minor}, "
        f"which pyproject.toml does not declare as supported"
        for major, minor in recipe
        if (major, minor) not in minors
    )

    actual = {name: classify(wheels) for name, wheels in binary_closure(lock).items()}

    problems.extend(
        f"{name}: ships binary wheels but is missing from {SECTION_HEADING!r}"
        for name in sorted(actual.keys() - table.keys())
    )
    problems.extend(
        f"{name}: listed under {SECTION_HEADING!r} but is not a binary-wheel runtime dependency"
        for name in sorted(table.keys() - actual.keys())
    )
    problems.extend(
        f"{name}: docs table says {table[name]}, uv.lock says {actual[name]}"
        for name in sorted(actual.keys() & table.keys())
        if table[name] != actual[name]
    )

    problems.extend(closure_wheel_gaps(lock, minors))
    return problems


def main(argv: list[str]) -> int:
    """Print each drift line; return 1 when the docs and the lock disagree."""
    root = Path(__file__).resolve().parent.parent
    if argv[:1] == ["--minor"]:
        minor = parse_minor(argv[1] if len(argv) > 1 else "")
        rest = argv[2:]
        arch = TARGET_ARCH
        if rest[:1] == ["--arch"]:
            if len(rest) < 2:  # noqa: PLR2004
                msg = "--arch wants a machine name (e.g. aarch64)"
                raise SystemExit(msg)
            arch, rest = rest[1], rest[2:]
        if len(rest) > 1:
            msg = f"--minor takes [--arch ARCH] [uv.lock], in that order; got {' '.join(rest)!r}"
            raise SystemExit(msg)
        lock_path = Path(rest[0]) if rest else root / "uv.lock"
        gaps = closure_wheel_gaps(tomli.loads(lock_path.read_text()), [minor], arch)
        for gap in gaps:
            print(gap)
        return 1 if gaps else 0
    lock_path = Path(argv[0]) if argv else root / "uv.lock"
    pyproject_path = Path(argv[1]) if len(argv) > 1 else root / "pyproject.toml"
    docs_paths = [Path(arg) for arg in argv[2:]] or [
        root / "docs" / "installation.md",
        root / "docs" / "dependencies.md",
    ]

    docs_text = "\n".join(path.read_text() for path in docs_paths)
    problems = audit(tomli.loads(lock_path.read_text()), pyproject_path.read_text(), docs_text)
    if not parse_native_table(docs_text):
        names = ", ".join(str(path) for path in docs_paths)
        problems.append(f"no rows found under {SECTION_HEADING!r} in {names}")
    for problem in problems:
        print(problem)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
