"""Check which Jsonnet binding ``pyproject.toml``'s markers install, per target and Python.

otto declares one binding, the Go ``gojsonnet``, behind a platform marker
(docs/dependencies.md, "Known gaps"). A marker sees the platform, the machine
and the Python, never the libc, so whether a target gets a usable binding is a
question only a resolver answers. :func:`resolve` asks ``uv pip compile`` for
one target and one Python, binary wheels only, and returns whether the
resolution holds the binding. :func:`audit` checks every case the tables below
pin: :data:`EXPECTED` for each supported minor and the documented musl gap in
:data:`NO_WHEEL`, whose binary-only resolve must fail naming the binding the
marker selects. On the next-Python canary (nightly's ``CANARY_PYTHON``, 3.15
today) it only evaluates the markers of ``pyproject.toml`` (:func:`selects`):
resolving otto's whole dependency graph there would fail for any dependency
without a wheel for that Python, which says nothing about the binding.

``--published`` asks a different question, markers aside: does gojsonnet
publish a binary wheel that installs on any :data:`PUBLISHED_315` target on the
canary Python? That is a wheel usable on otto's baseline targets (a current
glibc on Linux, Apple-silicon macOS), not any cp315 wheel: one for musl alone
would not show. The pin says no, so the day an upstream release changes it the
nightly canary says so, and the marker can follow (:func:`published`).

The real resolutions reach the package index (PyPI), so they run here, in
``make check-jsonnet-markers`` and CI's ``lint-python`` job, never in a test
suite: ``tests/unit/test_jsonnet_markers.py`` drives the same logic through a
fake runner.

Usage: python -m scripts.check_jsonnet_markers [--published]
"""

import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import tomli
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from scripts.check_docs_wheel_matrix import supported_minors, target_environment

ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = ROOT / "pyproject.toml"
NIGHTLY = ROOT / ".github" / "workflows" / "nightly.yml"

#: The distribution that carries the Jsonnet binding, by its requirement name.
BINDING = "gojsonnet"

#: Whether each uv ``--python-platform`` target resolves to the binding, for
#: every supported minor: ``gojsonnet`` wherever it ships a wheel (its
#: manylinux2014 wheels also fit a glibc older than 2.28), none on Windows.
EXPECTED: "dict[str, str | None]" = {
    "x86_64-manylinux_2_28": BINDING,
    "x86_64-manylinux2014": BINDING,
    "aarch64-manylinux2014": BINDING,
    "aarch64-apple-darwin": BINDING,
    "x86_64-pc-windows-msvc": None,
}
#: The same on the next-Python canary (:func:`canary_python`, 3.15 today), which
#: otto does not declare yet: gojsonnet publishes no cp315 wheel, so its marker
#: stops at 3.14 and no target gets a binding (``None``).
EXPECTED_315: "dict[str, str | None]" = {
    "x86_64-manylinux_2_28": None,
    "aarch64-manylinux2014": None,
    "aarch64-apple-darwin": None,
    "x86_64-pc-windows-msvc": None,
}
#: The targets where gojsonnet publishes no binary wheel on the canary Python,
#: whatever the markers say (:func:`published`): Linux x86_64, Linux aarch64
#: and macOS arm64, the platforms its marker serves on supported Pythons. Keyed
#: by a target on a current glibc (2.28), so a wheel tagged for any glibc up to
#: it counts. The releases build every platform together, so a cp315 wheel on
#: one means one on all. The day this changes, nightly's canary reds: drop the
#: ``python_version < '3.15'`` clause from the marker in ``pyproject.toml``,
#: raise the canary's expected rungs, and promote 3.15 (#1210). Then update
#: EXPECTED_315 and this pin.
PUBLISHED_315 = (
    "x86_64-manylinux_2_28",
    "aarch64-manylinux_2_28",
    "aarch64-apple-darwin",
)
#: The documented gap: the marker selects the binding where it has no wheel for
#: the target, so a binary-only resolve fails naming it, for every supported
#: minor. musl shares glibc's markers, which do not name the C library, and
#: gojsonnet publishes no musllinux wheel: pip builds it from source, with a Go
#: toolchain and a C++ compiler.
NO_WHEEL = (
    "x86_64-unknown-linux-musl",
    "aarch64-unknown-linux-musl",
)


@dataclass(frozen=True)
class Compiled:
    """What one ``uv pip compile`` run returned."""

    returncode: int
    stdout: str
    stderr: str


Runner = Callable[[list[str]], Compiled]
"""Run a ``uv pip compile`` argv and return what it printed; :func:`uv_compile` by default."""


@dataclass(frozen=True)
class Case:
    """One pinned resolution: *binding* on *target* under Python *minor*, or a failure naming it.

    *binding* is the binding, or ``None`` for no binding; a case that *fails*
    is expected to fail naming the binding.
    """

    target: str
    minor: str
    binding: "str | None"
    fails: bool = False


class ResolveFailedError(Exception):
    """The binary-only resolution failed; :attr:`stderr` is uv's own explanation."""

    def __init__(self, target: str, minor: str, stderr: str) -> None:
        super().__init__(
            f"no binary-only resolution for {target} on Python {minor}:\n{stderr.strip()}"
        )
        self.target = target
        self.minor = minor
        self.stderr = stderr


def canary_python(nightly_text: str) -> str:
    """Return the next-Python canary nightly climbs: ``python-canary``'s ``CANARY_PYTHON``."""
    import yaml

    value = yaml.safe_load(nightly_text)["jobs"]["python-canary"]["env"]["CANARY_PYTHON"]
    if not isinstance(value, str) or not re.fullmatch(r"\d+\.\d+", value):
        msg = f"nightly's CANARY_PYTHON must be a quoted MAJOR.MINOR string, not {value!r}"
        raise ValueError(msg)
    return value


def uv_compile(argv: list[str]) -> Compiled:
    """Run *argv* (a ``pip compile`` invocation, uv itself excluded) with otto's uv."""
    from otto.env.backends import uv_bin

    proc = subprocess.run(  # noqa: S603 -- fixed argv, uv from the venv
        [str(uv_bin()), *argv], capture_output=True, text=True, check=False
    )
    return Compiled(returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)


def compile_argv(target: str, minor: str, source: Path) -> list[str]:
    """Spell the binary-only ``uv pip compile`` argv for *target* under Python *minor*.

    *source* is ``pyproject.toml`` or a requirements file.
    """
    return [
        "pip",
        "compile",
        str(source),
        "--python-platform",
        target,
        "--python-version",
        minor,
        "--only-binary",
        ":all:",
        "--no-header",
        "--no-annotate",
        "--quiet",
    ]


def resolve(
    target: str, minor: str, *, pyproject: Path = PYPROJECT, run: Runner = uv_compile
) -> "str | None":
    """Return the binding *pyproject* installs on *target* under Python *minor*, or ``None``.

    *target* is a uv ``--python-platform`` value (``x86_64-manylinux_2_28``,
    ``aarch64-apple-darwin``, ...). Only binary wheels count
    (``--only-binary :all:``), as an air-gapped install has nothing to build
    with. Raises :class:`ResolveFailedError` when no binary-only resolution
    exists.
    """
    compiled = run(compile_argv(target, minor, pyproject))
    if compiled.returncode != 0:
        raise ResolveFailedError(target, minor, compiled.stderr)
    found = re.search(rf"^{BINDING}==", compiled.stdout, flags=re.MULTILINE)
    return BINDING if found else None


def published(target: str, minor: str, workdir: Path, *, run: Runner = uv_compile) -> bool:
    """Return whether the binding has a binary wheel for *target* on Python *minor*, markers aside.

    The binding is resolved alone, from a one-line requirements file in
    *workdir* (any version, binary wheels only), so the answer is what PyPI
    publishes rather than what ``pyproject.toml`` selects. Only uv's "no
    usable wheels" answer counts as unpublished; any other failure (the index
    unreachable, the package gone, a usage error) raises
    :class:`ResolveFailedError`, so a broken probe can never read as "none".
    """
    requirements = workdir / f"{BINDING}.in"
    requirements.write_text(f"{BINDING}\n")
    compiled = run(compile_argv(target, minor, requirements))
    if compiled.returncode == 0:
        return True
    if f"all versions of {BINDING} have no usable wheels" not in compiled.stderr:
        raise ResolveFailedError(target, minor, compiled.stderr)
    return False


def published_drift(next_minor: str, workdir: Path, *, run: Runner = uv_compile) -> list[str]:
    """Return each :data:`PUBLISHED_315` target where the binding now publishes a wheel."""
    return [
        f"{target} on Python {next_minor}: PyPI now publishes a binary {BINDING} wheel for it. "
        f"Drop the `python_version < '3.15'` clause from the {BINDING} line in pyproject.toml, "
        "raise this canary's expected rungs in nightly.yml, and promote the Python "
        "(#1210); then update EXPECTED_315 and PUBLISHED_315"
        for target in PUBLISHED_315
        if published(target, next_minor, workdir, run=run)
    ]


def names_binding(stderr: str) -> bool:
    """Whether *stderr* names the binding, word-bounded."""
    return bool(re.search(rf"\b{BINDING}\b", stderr))


def cases(minors: list[str]) -> list[Case]:
    """Every pinned resolution for the supported *minors*."""
    return [
        *(Case(target, minor, binding) for target, binding in EXPECTED.items() for minor in minors),
        *(Case(target, minor, BINDING, fails=True) for target in NO_WHEEL for minor in minors),
    ]


def marker_environment(target: str, minor: str) -> dict[str, str]:
    """Return the marker variables of a host that *target* names, running CPython *minor*."""
    major, minor_number = minor.split(".")
    machine = target.split("-", 1)[0]
    if "apple-darwin" in target:
        return target_environment(
            (int(major), int(minor_number)), "arm64" if machine == "aarch64" else machine, "Darwin"
        )
    return target_environment((int(major), int(minor_number)), machine)


def selects(target: str, minor: str, *, pyproject: Path = PYPROJECT) -> bool:
    """Return whether *pyproject*'s dependency markers select the binding on *target* under *minor*.

    Only the markers are read; nothing is resolved and no index is asked.
    """
    environment = marker_environment(target, minor)
    for spec in tomli.loads(pyproject.read_text())["project"]["dependencies"]:
        requirement = Requirement(spec)
        if canonicalize_name(requirement.name) != canonicalize_name(BINDING):
            continue
        if requirement.marker is None or requirement.marker.evaluate(environment):
            return True
    return False


def canary_problems(next_minor: str, *, pyproject: Path = PYPROJECT) -> list[str]:
    """Return each :data:`PUBLISHED_315` target where the markers select the binding."""
    return [
        f"{target} on Python {next_minor}: expected no binding, but the markers select {BINDING}"
        for target in PUBLISHED_315
        if selects(target, next_minor, pyproject=pyproject)
    ]


def check(case: Case, *, pyproject: Path = PYPROJECT, run: Runner = uv_compile) -> "str | None":
    """Return what is wrong with *case* on the real resolution, or ``None`` when it holds."""
    where = f"{case.target} on Python {case.minor}"
    try:
        found = resolve(case.target, case.minor, pyproject=pyproject, run=run)
    except ResolveFailedError as exc:
        if not case.fails:
            return f"{where}: expected {case.binding or 'no binding'}, but {exc}"
        if not names_binding(exc.stderr):
            return (
                f"{where}: the binary-only resolve failed without naming "
                f"{BINDING}:\n{exc.stderr.strip()}"
            )
        return None
    if case.fails:
        return (
            f"{where}: expected the binary-only resolve to fail naming {case.binding}, "
            f"but it resolved {found or 'no binding'}"
        )
    if found != case.binding:
        return f"{where}: expected {case.binding or 'no binding'}, resolved {found or 'no binding'}"
    return None


def audit(
    minors: list[str], next_minor: str, *, pyproject: Path = PYPROJECT, run: Runner = uv_compile
) -> list[str]:
    """Return every pinned case the resolution or the markers contradict; empty when all hold."""
    return [
        *(
            problem
            for case in cases(minors)
            if (problem := check(case, pyproject=pyproject, run=run)) is not None
        ),
        *canary_problems(next_minor, pyproject=pyproject),
    ]


def main(argv: list[str], *, run: Runner = uv_compile) -> int:
    """Resolve every pinned case against PyPI; print each contradiction and return 1 on any."""
    if argv not in ([], ["--published"]):
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    if argv == ["--published"]:
        import tempfile

        next_minor = canary_python(NIGHTLY.read_text())
        with tempfile.TemporaryDirectory() as workdir:
            try:
                drift = published_drift(next_minor, Path(workdir), run=run)
            except ResolveFailedError as exc:
                print(f"::error::the published-binding probe could not ask PyPI: {exc}")
                return 2
        for problem in drift:
            print(f"::error::{problem}")
        if not drift:
            print(f"{BINDING} published wheels: as pinned ({len(PUBLISHED_315)} targets)")
        return 1 if drift else 0
    minors = [f"{major}.{minor}" for major, minor in supported_minors(PYPROJECT.read_text())]
    if not minors:
        print(f"no Python minor classifiers in {PYPROJECT}", file=sys.stderr)
        return 1
    next_minor = canary_python(NIGHTLY.read_text())
    if next_minor in minors:
        print(
            f"{next_minor} is now supported, but EXPECTED pins one binding per target for every "
            f"supported minor, and EXPECTED_315 pins {next_minor}'s apart: move {next_minor} to "
            "gojsonnet in the markers (#1210) so it matches EXPECTED, then re-pin EXPECTED_315 "
            "for the next canary minor",
            file=sys.stderr,
        )
        return 1
    problems = audit(minors, next_minor, run=run)
    for problem in problems:
        print(problem)
    if not problems:
        print(
            f"jsonnet markers: OK ({len(cases(minors))} resolutions, "
            f"{len(PUBLISHED_315)} marker evaluations on Python {next_minor})"
        )
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
