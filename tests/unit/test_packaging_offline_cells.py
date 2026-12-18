"""The offline-install proof's platforms are one table, and the docs and nightly follow it.

``noxfile.py``'s ``OFFLINE_CELLS`` names, per platform, the ``pip download
--platform`` tags docs/installation.md's Step 1 uses and the uv target whose
binding ``scripts/check_jsonnet_markers.py`` pins. ``nox -s
packaging_offline`` runs on each of nightly's ``packaging-offline`` runners and
finds its own row. These tests keep the three in step: every cell's target has
a pinned binding, the docs' "Common platform tags" list is exactly the cells'
tag sets (so each set the docs give is one a nightly cell proves), and nightly
gives every cell a runner. Both sessions that install the built wheel select
it through one helper. The page's air-gapped project ("Creating the project
inside the gap"), which every cell also builds, gives only ``environments``
entries a cell locks for, and its ``requires-python`` is the Step 1 loop's
versions (#1588).
"""

import ast
import re

import pytest
import tomli
import yaml
from packaging.markers import Marker

from scripts.check_jsonnet_markers import EXPECTED
from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic

NOXFILE = CHECKOUT_ROOT / "noxfile.py"
NIGHTLY = CHECKOUT_ROOT / ".github" / "workflows" / "nightly.yml"
INSTALLATION = CHECKOUT_ROOT / "docs" / "installation.md"


def _tree() -> ast.Module:
    return ast.parse(NOXFILE.read_text(encoding="utf-8"))


def _cells() -> "list[dict[str, object]]":
    """Each ``OfflineCell(...)`` row of ``OFFLINE_CELLS``, as its keyword values."""
    (value,) = [
        node.value
        for node in _tree().body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "OFFLINE_CELLS"
    ]
    assert isinstance(value, ast.Tuple)
    rows = []
    for call in value.elts:
        assert isinstance(call, ast.Call)
        rows.append({kw.arg: ast.literal_eval(kw.value) for kw in call.keywords})
    return rows


def _docs_tag_sets() -> "list[tuple[str, ...]]":
    """The ``--platform`` sets of the "Common platform tags" list, one per bullet."""
    text = INSTALLATION.read_text(encoding="utf-8")
    section = text.split("Common platform tags", 1)[1].split("\n\n", 2)[1]
    bullets = re.split(r"\n(?=- )", section.strip())
    return [tuple(re.findall(r"--platform ([a-z0-9_]+)", bullet)) for bullet in bullets]


def test_every_cell_target_has_a_pinned_binding():
    for cell in _cells():
        assert cell["target"] in EXPECTED, cell


def test_every_host_is_at_most_one_cell():
    hosts = [(c["sys_platform"], c["machine"], c["musl"]) for c in _cells()]
    assert len(hosts) == len(set(hosts)), hosts


def test_the_docs_platform_tags_are_the_cells_tag_sets():
    assert sorted(_docs_tag_sets()) == sorted(c["platforms"] for c in _cells())


def _example_cell():
    """Step 1 and the air-gapped project example both target Linux x86-64."""
    from noxfile import OFFLINE_CELLS

    (glibc,) = [
        c
        for c in OFFLINE_CELLS
        if c.machine == "x86_64" and c.sys_platform == "linux" and not c.musl
    ]
    return glibc


def test_the_download_recipes_use_the_x86_64_cells_tags():
    flags = " ".join(f"--platform {tag}" for tag in _example_cell().platforms)
    assert INSTALLATION.read_text(encoding="utf-8").count(flags) >= 2, flags


def test_nightly_gives_every_cell_a_runner():
    jobs = yaml.safe_load(NIGHTLY.read_text(encoding="utf-8"))["jobs"]
    runners = jobs["packaging-offline"]["strategy"]["matrix"]["runner"]
    assert len(runners) == len(set(runners))
    assert len(runners) == len(_cells()), runners


def test_both_wheel_installing_sessions_select_the_wheel_through_one_helper():
    functions = {n.name: n for n in _tree().body if isinstance(n, ast.FunctionDef)}
    for name in ("_smoke_wheel", "packaging_offline"):
        called = {
            node.func.id
            for node in ast.walk(functions[name])
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        }
        assert "_built_wheel" in called, name


def _python_versions() -> "list[str]":
    """``noxfile.py``'s ``PYTHON_VERSIONS``, the Pythons every cell runs on."""
    (value,) = [
        node.value
        for node in _tree().body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "PYTHON_VERSIONS" for t in node.targets)
    ]
    return ast.literal_eval(value)


def _air_gap_project_section() -> str:
    text = INSTALLATION.read_text(encoding="utf-8")
    return text.split("(air-gap-create-project)=", 1)[1].split("\n### ", 1)[0]


def test_offline_cells_lock_only_for_the_staged_cpython_platform():
    from noxfile import OFFLINE_CELLS

    for cell in OFFLINE_CELLS:
        marker = Marker(cell.environment)
        host = {
            "sys_platform": cell.sys_platform,
            "platform_machine": cell.machine,
            "platform_python_implementation": "CPython",
        }
        assert marker.evaluate(host), cell.target
        for key, other in (
            ("platform_python_implementation", "PyPy"),
            ("sys_platform", "other"),
            ("platform_machine", "other"),
        ):
            assert not marker.evaluate({**host, key: other}), (cell.target, key)


def test_the_air_gap_project_names_only_environments_a_cell_locks_for():
    section = _air_gap_project_section()
    project = tomli.loads(section.split("```toml\n", 1)[1].split("```", 1)[0])
    assert project["tool"]["uv"]["environments"] == [_example_cell().environment]

    named = set(re.findall(r'"([^"\n]+ == [^"\n]+)"', section))
    assert named, "no environments entry found in the air-gapped project section"
    from noxfile import OFFLINE_CELLS

    assert named <= {cell.environment for cell in OFFLINE_CELLS}, named


def test_the_air_gap_project_requires_the_step_1_loops_pythons():
    text = INSTALLATION.read_text(encoding="utf-8")
    loops = {loop.strip() for loop in re.findall(r"for PYVER in ([0-9. ]+); do", text)}
    assert len(loops) == 1, loops
    versions = loops.pop().split()
    assert versions == _python_versions()
    last_minor = int(versions[-1].split(".")[1])
    expected = f'requires-python = ">={versions[0]},<3.{last_minor + 1}"'
    assert expected in _air_gap_project_section(), expected


# The cell each nightly runner is: GitHub's image names, which nothing in the checkout
# derives, matched to the OFFLINE_CELLS row (sys_platform, machine) that runner reports.
_RUNNER_CELL = {
    "ubuntu-latest": ("linux", "x86_64"),
    "ubuntu-24.04-arm": ("linux", "aarch64"),
    "macos-15": ("darwin", "arm64"),
    "windows-latest": ("win32", "AMD64"),
}


def test_nightly_runs_every_cell_on_every_python_that_installs_a_binding_there():
    """The matrix's Pythons are PYTHON_VERSIONS, and it excludes exactly the binding-less pairs.

    A cell renders a template under the installed binding, so it cannot run where the
    markers install none (`expected_for` is None); everywhere else it must. The day a
    binding starts publishing there and the markers move, the exclusion must go too.
    """
    from noxfile import OFFLINE_CELLS
    from scripts.check_jsonnet_markers import expected_for

    matrix = yaml.safe_load(NIGHTLY.read_text(encoding="utf-8"))["jobs"]["packaging-offline"][
        "strategy"
    ]["matrix"]
    assert matrix["python"] == _python_versions()
    assert set(matrix["runner"]) == set(_RUNNER_CELL)
    cell_of = {(c.sys_platform, c.machine): c for c in OFFLINE_CELLS}
    binding_less = {
        (runner, python)
        for runner, key in _RUNNER_CELL.items()
        for python in _python_versions()
        if expected_for(python).get(cell_of[key].target) is None
    }
    excluded = {(e["runner"], e["python"]) for e in matrix.get("exclude", [])}
    assert excluded == binding_less
