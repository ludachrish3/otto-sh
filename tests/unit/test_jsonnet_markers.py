"""The Jsonnet binding marker check, offline: ``scripts/check_jsonnet_markers.py``.

Every test drives the check through a fake ``uv pip compile`` runner, so
nothing here reaches the package index. The real resolutions against PyPI
run in ``make check-jsonnet-markers`` (CI's ``lint-python`` job), the check's
one network entry point.
"""

from pathlib import Path

import pytest

from scripts import check_jsonnet_markers as cjm
from scripts.check_docs_wheel_matrix import supported_minors
from scripts.check_jsonnet_markers import Compiled
from tests._fixtures.paths import CHECKOUT_ROOT

MINORS = ["3.10", "3.11"]
NEXT = "3.15"
_PYPROJECT = Path("/checkout/pyproject.toml")


def _failure(binding: str) -> Compiled:
    return Compiled(
        returncode=1,
        stdout="",
        stderr=(
            "error: No solution found when resolving dependencies\n"
            f"  cause: Because {binding}{{platform_machine == 'x86_64'}}==0.22.0 has no "
            "usable wheels ...\n"
            f"hint: Wheels are required for `{binding}` because building from source is disabled"
        ),
    )


def _resolved(binding: "str | None") -> Compiled:
    pins = "pydantic==2.13.4\npyyaml==6.0.3\n"
    if binding is not None:
        pins = f"{binding}==0.22.0\n" + pins
    return Compiled(returncode=0, stdout=pins, stderr="")


class _World:
    """A fake runner that answers every pinned case as the tables say, bar *overrides*."""

    def __init__(self, overrides: "dict[tuple[str, str], Compiled] | None" = None) -> None:
        self.answers = {
            (case.target, case.minor): (
                _failure(case.binding) if case.fails and case.binding else _resolved(case.binding)
            )
            for case in cjm.cases(MINORS)
        }
        self.answers.update(overrides or {})
        self.argvs: list[list[str]] = []

    def __call__(self, argv: list[str]) -> Compiled:
        self.argvs.append(argv)
        target = argv[argv.index("--python-platform") + 1]
        minor = argv[argv.index("--python-version") + 1]
        return self.answers[(target, minor)]


def test_resolve_asks_for_a_binary_only_compile_of_the_project() -> None:
    world = _World()
    cjm.resolve("x86_64-manylinux_2_28", "3.10", pyproject=_PYPROJECT, run=world)
    [argv] = world.argvs
    assert argv[:3] == ["pip", "compile", str(_PYPROJECT)]
    assert argv[argv.index("--only-binary") + 1] == ":all:"
    assert argv[argv.index("--python-platform") + 1] == "x86_64-manylinux_2_28"
    assert argv[argv.index("--python-version") + 1] == "3.10"


def test_resolve_returns_the_binding_the_resolution_holds() -> None:
    def run(_argv: list[str]) -> Compiled:
        return _resolved("gojsonnet")

    assert cjm.resolve("aarch64-manylinux2014", "3.12", run=run) == "gojsonnet"


def test_resolve_returns_none_when_no_binding_is_installed() -> None:
    def run(_argv: list[str]) -> Compiled:
        return _resolved(None)

    assert cjm.resolve("aarch64-manylinux2014", NEXT, run=run) is None


def test_resolve_raises_with_uvs_explanation_when_the_binary_only_resolve_fails() -> None:
    def run(_argv: list[str]) -> Compiled:
        return _failure("gojsonnet")

    with pytest.raises(cjm.ResolveFailedError) as raised:
        cjm.resolve("aarch64-unknown-linux-musl", "3.10", run=run)

    assert raised.value.target == "aarch64-unknown-linux-musl"
    assert raised.value.minor == "3.10"
    assert cjm.names_binding(raised.value.stderr)
    assert not cjm.names_binding(_failure("jsonnet").stderr)


def test_the_cases_cover_every_table_entry() -> None:
    expected = len(cjm.BOUND) * len(MINORS) + len(cjm.NO_WHEEL) * len(MINORS)
    all_cases = cjm.cases(MINORS)
    assert len(all_cases) == expected
    assert {c.minor for c in all_cases} == set(MINORS)
    assert {c.target for c in all_cases if c.fails} == set(cjm.NO_WHEEL)


def test_the_audit_is_clean_when_every_case_holds() -> None:
    world = _World()
    assert cjm.audit(MINORS, NEXT, pyproject=CHECKOUT_ROOT / "pyproject.toml", run=world) == []
    assert len(world.argvs) == len(cjm.cases(MINORS))


def test_the_audit_never_resolves_the_canary_python() -> None:
    """The next Python gets a marker evaluation: a whole-graph resolve there fails on any gap."""
    world = _World()
    cjm.audit(MINORS, NEXT, pyproject=CHECKOUT_ROOT / "pyproject.toml", run=world)
    assert all(argv[argv.index("--python-version") + 1] != NEXT for argv in world.argvs)


def _pyproject_with(tmp_path: Path, binding_line: str) -> Path:
    path = tmp_path / "pyproject.toml"
    path.write_text(
        f'[project]\nname = "x"\ndependencies = [\n  "pyyaml>=6",\n  "{binding_line}",\n]\n'
    )
    return path


def test_the_markers_of_the_checkouts_pyproject_select_no_binding_on_the_canary() -> None:
    pyproject = CHECKOUT_ROOT / "pyproject.toml"
    assert cjm.canary_problems(NEXT, pyproject=pyproject) == []
    for target in cjm.NO_BINDING_315:
        assert not cjm.selects(target, NEXT, pyproject=pyproject)
        assert cjm.selects(target, "3.14", pyproject=pyproject)


def test_a_marker_that_selects_the_binding_on_the_canary_is_named(tmp_path: Path) -> None:
    pyproject = _pyproject_with(
        tmp_path,
        "gojsonnet>=0.22.0,<0.23; sys_platform == 'linux' and platform_machine == 'x86_64'",
    )
    problems = cjm.canary_problems(NEXT, pyproject=pyproject)
    assert len(problems) == 1
    assert problems[0].startswith(f"x86_64-manylinux_2_28 on Python {NEXT}: expected no binding")


def test_a_marker_that_serves_no_target_selects_nothing(tmp_path: Path) -> None:
    pyproject = _pyproject_with(tmp_path, "gojsonnet>=0.22.0,<0.23; sys_platform == 'win32'")
    assert not any(cjm.selects(t, "3.14", pyproject=pyproject) for t in cjm.BOUND)


@pytest.mark.parametrize(
    ("override", "fragment"),
    [
        pytest.param(
            {("x86_64-manylinux_2_28", "3.11"): _resolved(None)},
            "expected gojsonnet, resolved no binding",
            id="binding-missing",
        ),
        pytest.param(
            {("aarch64-apple-darwin", "3.10"): _failure("gojsonnet")},
            "expected gojsonnet, but no binary-only resolution",
            id="expected-binding-fails",
        ),
        pytest.param(
            {("x86_64-unknown-linux-musl", "3.10"): _resolved("gojsonnet")},
            "expected the binary-only resolve to fail naming gojsonnet",
            id="gap-resolves",
        ),
        pytest.param(
            {("aarch64-unknown-linux-musl", "3.11"): _failure("jsonnet")},
            "without naming gojsonnet",
            id="gap-fails-without-naming-the-binding",
        ),
    ],
)
def test_the_audit_names_each_contradiction(
    override: "dict[tuple[str, str], Compiled]", fragment: str
) -> None:
    pyproject = CHECKOUT_ROOT / "pyproject.toml"
    problems = cjm.audit(MINORS, NEXT, pyproject=pyproject, run=_World(override))
    assert len(problems) == 1, problems
    assert fragment in problems[0]


def test_main_takes_no_arguments(capsys: pytest.CaptureFixture[str]) -> None:
    assert cjm.main(["x86_64-manylinux_2_28"]) == 2
    assert "python -m scripts.check_jsonnet_markers" in capsys.readouterr().err


def test_the_canary_python_is_read_from_nightlys_python_canary_job() -> None:
    nightly = (CHECKOUT_ROOT / ".github" / "workflows" / "nightly.yml").read_text()
    canary = cjm.canary_python(nightly)
    supported = [
        f"{major}.{minor}"
        for major, minor in supported_minors((CHECKOUT_ROOT / "pyproject.toml").read_text())
    ]
    assert canary not in supported, "the canary is one past the supported minors"
    major, minor = (int(part) for part in canary.split("."))
    assert f"{major}.{minor - 1}" == supported[-1]


@pytest.mark.parametrize(
    ("value", "accepted"),
    [('"3.16"', True), ("3.16", False), ('"3"', False), ('"next"', False)],
)
def test_the_canary_python_must_be_a_quoted_minor(value: str, *, accepted: bool) -> None:
    nightly = f"jobs:\n  python-canary:\n    env:\n      CANARY_PYTHON: {value}\n"
    if accepted:
        assert cjm.canary_python(nightly) == "3.16"
    else:
        with pytest.raises(ValueError, match=r"quoted MAJOR\.MINOR"):
            cjm.canary_python(nightly)


# --------------------------------------------------------------------------
# --published: what PyPI publishes for a binding-less canary target, markers aside
# --------------------------------------------------------------------------


def _no_usable_wheels(name: str) -> Compiled:
    """uv's answer, verbatim in shape, for a package with no wheel for the target."""
    return Compiled(
        returncode=1,
        stdout="",
        stderr=(
            "error: No solution found when resolving dependencies\n"
            f"  cause: Because all versions of {name} have no usable wheels and you require "
            f"{name}, we can conclude that your requirements are unsatisfiable.\n"
        ),
    )


class _Index:
    """A fake runner that resolves a one-binding requirements file iff *wheels* names it."""

    def __init__(self, wheels: "set[str]") -> None:
        self.wheels = wheels
        self.sources: list[str] = []
        self.targets: list[str] = []

    def __call__(self, argv: list[str]) -> Compiled:
        source = Path(argv[2])
        self.sources.append(source.read_text())
        self.targets.append(argv[argv.index("--python-platform") + 1])
        (name,) = source.read_text().split()
        return _resolved(name) if name in self.wheels else _no_usable_wheels(name)


def test_published_resolves_the_binding_alone_markers_aside(tmp_path: Path) -> None:
    index = _Index({"gojsonnet"})
    assert cjm.published("aarch64-manylinux_2_28", NEXT, tmp_path, run=index) is True
    assert index.sources == ["gojsonnet\n"]
    assert cjm.published("aarch64-manylinux_2_28", NEXT, tmp_path, run=_Index(set())) is False


def test_the_published_pin_names_the_platforms_the_marker_serves() -> None:
    assert set(cjm.NO_BINDING_315) == {
        "x86_64-manylinux_2_28",
        "aarch64-manylinux_2_28",
        "aarch64-apple-darwin",
    }


def test_the_published_probe_asks_for_a_current_glibc(tmp_path: Path) -> None:
    # A manylinux2014 (glibc 2.17) target would never see a wheel tagged for a
    # newer glibc, and the watcher would stay green the day it ships.
    index = _Index(set())
    cjm.published_drift(NEXT, tmp_path, run=index)
    assert set(index.targets) == set(cjm.NO_BINDING_315)
    assert {t for t in index.targets if "manylinux" in t} == {
        "x86_64-manylinux_2_28",
        "aarch64-manylinux_2_28",
    }


@pytest.mark.parametrize(
    "answer",
    [
        Compiled(returncode=2, stdout="", stderr="error: unexpected argument '--bogus'"),
        Compiled(
            returncode=1,
            stdout="",
            stderr="error: Failed to fetch: `https://pypi.org/simple/gojsonnet/`",
        ),
        _failure("gojsonnet"),
    ],
    ids=["usage-error", "index-unreachable", "other-resolve-failure"],
)
def test_a_probe_that_fails_for_any_other_reason_raises(tmp_path: Path, answer: Compiled) -> None:
    with pytest.raises(cjm.ResolveFailedError):
        cjm.published("aarch64-manylinux_2_28", NEXT, tmp_path, run=lambda _argv: answer)


def test_published_drift_is_quiet_while_pypi_matches_the_pin(tmp_path: Path) -> None:
    assert cjm.published_drift(NEXT, tmp_path, run=_Index(set())) == []


def test_published_drift_names_each_target_that_starts_publishing(tmp_path: Path) -> None:
    problems = cjm.published_drift(NEXT, tmp_path, run=_Index({"gojsonnet"}))
    assert len(problems) == len(cjm.NO_BINDING_315)
    first = problems[0]
    assert first.startswith(f"x86_64-manylinux_2_28 on Python {NEXT}: PyPI now publishes ")
    for step in (
        "Drop the",
        "uv lock --upgrade-package gojsonnet",
        "raise this canary's expected rungs",
        "promote",
        "#1210",
    ):
        assert step in first


def test_main_accepts_only_the_published_flag(capsys: pytest.CaptureFixture[str]) -> None:
    assert cjm.main(["--published", "extra"]) == 2
    assert "[--published]" in capsys.readouterr().err


class _OnePlatformPublishes(_Index):
    """A fake index where only the one *target* has a wheel."""

    def __init__(self, target: str) -> None:
        super().__init__(set())
        self.target = target

    def __call__(self, argv: list[str]) -> Compiled:
        target = argv[argv.index("--python-platform") + 1]
        self.wheels = {"gojsonnet"} if target == self.target else set()
        return super().__call__(argv)


def test_main_published_exits_0_while_pypi_matches_the_pin(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cjm.main(["--published"], run=_Index(set())) == 0
    assert "as pinned" in capsys.readouterr().out


def test_main_published_exits_1_naming_the_drift(capsys: pytest.CaptureFixture[str]) -> None:
    assert cjm.main(["--published"], run=_Index({"gojsonnet"})) == 1
    out = capsys.readouterr().out
    assert out.count("PyPI now publishes") == len(cjm.NO_BINDING_315)


def test_main_published_exits_1_when_only_one_platform_has_published(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = _OnePlatformPublishes("aarch64-apple-darwin")
    assert cjm.main(["--published"], run=run) == 1
    out = capsys.readouterr().out
    assert out.count("PyPI now publishes") == 1
    assert f"aarch64-apple-darwin on Python {NEXT}: PyPI now publishes" in out
    assert "as pinned" not in out


def test_main_published_exits_2_when_the_index_cannot_be_asked(
    capsys: pytest.CaptureFixture[str],
) -> None:
    unreachable = Compiled(
        returncode=1,
        stdout="",
        stderr="error: Failed to fetch: `https://pypi.org/simple/gojsonnet/`",
    )
    assert cjm.main(["--published"], run=lambda _argv: unreachable) == 2
    out = capsys.readouterr().out
    assert "could not ask PyPI" in out
    assert "as pinned" not in out


def test_the_target_decides_every_marker_variable_not_the_machine_running_the_check(
    tmp_path: Path,
) -> None:
    """A clause on ``platform_system`` is seen as the target's own, whatever hosts the check."""
    pyproject = _pyproject_with(tmp_path, "gojsonnet>=0.22.0,<0.23; platform_system == 'Darwin'")
    assert cjm.selects("aarch64-apple-darwin", "3.14", pyproject=pyproject)
    assert not cjm.selects("x86_64-manylinux_2_28", "3.14", pyproject=pyproject)
    (tmp_path / "b").mkdir()
    pyproject = _pyproject_with(tmp_path / "b", "gojsonnet>=0.22.0,<0.23; os_name == 'nt'")
    assert not any(cjm.selects(t, "3.14", pyproject=pyproject) for t in cjm.BOUND)
