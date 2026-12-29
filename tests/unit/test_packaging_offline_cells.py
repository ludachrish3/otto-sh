"""The offline-install proof's platforms are one table, and the docs and nightly follow it.

``noxfile.py``'s ``OFFLINE_CELLS`` names, per platform, the ``pip download
--platform`` tags and the uv target docs/installation.md's Step 1 uses, the
target also being the one whose binding ``scripts/check_jsonnet_markers.py``
pins. ``nox -s packaging_offline`` runs on each of nightly's
``packaging-offline`` runners and finds its own row, or, on a host in
``STAGING_ONLY_HOSTS`` (Windows, where people download the wheels), the row it
stages for. These tests keep the four in step: every cell's target has a
pinned binding, the docs' "Common platform tags" list is exactly the cells' uv
targets and tag sets (so each set the docs give is one a nightly cell proves),
the page's loop is the one the session runs, and nightly gives every cell a
runner, and the staging-only host one more, staging a Linux target. Both
sessions that install the built wheel select it through one helper. The page's
air-gapped project ("Creating the project inside the gap"), which every cell
also builds, gives only ``environments`` entries a cell locks for, and its
``requires-python`` is the Step 1 loop's versions (#1588).
"""

import ast
import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts.check_jsonnet_markers import BOUND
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


def _docs_bullets() -> "list[str]":
    text = INSTALLATION.read_text(encoding="utf-8")
    section = text.split("Common platform tags", 1)[1].split("\n\n", 2)[1]
    return re.split(r"\n(?=- )", section.strip())


def _docs_tag_sets() -> "list[tuple[str, ...]]":
    """The ``--platform`` sets of the "Common platform tags" list, one per bullet."""
    return [tuple(re.findall(r"--platform ([a-z0-9_]+)", bullet)) for bullet in _docs_bullets()]


def _staging_only_hosts() -> "dict[str, str]":
    """``noxfile.py``'s ``STAGING_ONLY_HOSTS``: sys_platform -> the cell target it stages."""
    (value,) = [
        node.value
        for node in _tree().body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "STAGING_ONLY_HOSTS"
    ]
    return ast.literal_eval(value)


def test_every_cell_target_has_a_pinned_binding():
    for cell in _cells():
        assert cell["target"] in BOUND, cell


def test_every_host_is_at_most_one_cell():
    hosts = [(c["sys_platform"], c["machine"], c["musl"]) for c in _cells()]
    assert len(hosts) == len(set(hosts)), hosts


def test_the_docs_platform_tags_are_the_cells_tag_sets():
    assert sorted(_docs_tag_sets()) == sorted(c["platforms"] for c in _cells())


def test_the_docs_uv_targets_are_the_cells_targets():
    targets = [tuple(re.findall(r"--python-platform ([A-Za-z0-9_-]+)", b)) for b in _docs_bullets()]
    assert sorted(targets) == sorted((c["target"],) for c in _cells())


def test_the_download_recipes_use_the_x86_64_cells_tags():
    (glibc,) = [
        c
        for c in _cells()
        if c["machine"] == "x86_64" and c["sys_platform"] == "linux" and not c["musl"]
    ]
    flags = " ".join(f"--platform {tag}" for tag in glibc["platforms"])
    assert INSTALLATION.read_text(encoding="utf-8").count(flags) >= 2, flags


def test_nightly_gives_every_cell_a_runner():
    jobs = yaml.safe_load(NIGHTLY.read_text(encoding="utf-8"))["jobs"]
    runners = jobs["packaging-offline"]["strategy"]["matrix"]["runner"]
    assert len(runners) == len(set(runners))
    assert len(runners) == len(_cells()) + len(_staging_only_hosts()), runners


def test_the_windows_runner_stages_for_a_linux_target_and_installs_nothing():
    jobs = yaml.safe_load(NIGHTLY.read_text(encoding="utf-8"))["jobs"]
    assert "windows-latest" in jobs["packaging-offline"]["strategy"]["matrix"]["runner"]
    staged = _staging_only_hosts()
    assert staged == {"win32": "x86_64-manylinux_2_28"}
    (cell,) = [c for c in _cells() if c["target"] == staged["win32"]]
    assert cell["sys_platform"] == "linux"
    assert all(c["sys_platform"] != "win32" for c in _cells()), "Windows is no install cell"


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


def test_the_air_gap_project_names_only_environments_a_cell_locks_for():
    section = _air_gap_project_section()
    named = set(
        re.findall(r"\"(sys_platform == '[a-z0-9]+' and platform_machine == '\w+')\"", section)
    )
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


def _recipe_block(language: str) -> str:
    text = INSTALLATION.read_text(encoding="utf-8")
    step = text.split("(air-gap-download)=", 1)[1].split("### Step 2", 1)[0]
    (block,) = re.findall(rf"```{language}\n(.*?)```", step, flags=re.DOTALL)
    return block


def _command(block: str, head: str) -> "list[str]":
    """The tokens after *head* in the recipe's command, its line continuations joined."""
    joined = re.sub(r"\s*(\\|`)\n\s*", " ", block)
    (line,) = [ln for ln in joined.splitlines() if head in ln]
    return shlex.split(line.split(head, 1)[1], posix=True)


@pytest.mark.parametrize("language", ["bash", "powershell"])
def test_the_page_runs_the_commands_the_session_runs(language):
    from noxfile import OFFLINE_CELLS, download_argv, pin_argv

    (cell,) = [c for c in OFFLINE_CELLS if c.target == "x86_64-manylinux_2_28"]
    block = _recipe_block(language)
    pins = "pins-$PYVER.txt"
    # The session spells a tag `--platform=a`; the page, `--platform a`.
    wanted_download = [
        part
        for arg in download_argv(cell, "$PYVER", pins, "./wheels")
        for part in (arg.split("=", 1) if arg.startswith("--platform=") else [arg])
    ]
    assert _command(block, "uv pip compile ") == pin_argv(cell, "$PYVER", "otto.in", pins)
    assert _command(block, "uvx pip download ") == wanted_download


def test_the_powershell_loop_stages_the_same_pythons_as_the_bash_loop():
    (bash,) = re.findall(r"for PYVER in ([0-9. ]+); do", _recipe_block("bash"))
    versions = re.findall(r"'(3\.\d+)'", _recipe_block("powershell"))
    assert versions == bash.split() == _python_versions()


# The sys_platform each nightly runner reports: GitHub's image names, which nothing in the
# checkout derives.
_RUNNER_PLATFORM = {
    "ubuntu-latest": "linux",
    "ubuntu-24.04-arm": "linux",
    "macos-15": "darwin",
    "windows-latest": "win32",
}


def test_nightly_runs_every_cell_on_every_python_with_no_exclusion():
    """Each platform's one job runs every Python of PYTHON_VERSIONS, and no cell is excluded.

    One job for each platform, because a job for each Python waited for a runner of its own,
    and GitHub cancelled the macOS ones that got none (#2427). The nox session runs every
    Python when it is named without one, and the job installs exactly those.

    A cell renders a template under the installed binding, so it could not run where the
    markers install none: every cell's target must resolve to the binding on every
    supported Python. The day a Python or a platform loses it, the exclusion must be
    written, not forgotten.
    """
    from noxfile import OFFLINE_CELLS, packaging_offline

    assert packaging_offline.python == _python_versions()  # ty: ignore[unresolved-attribute]
    job = yaml.safe_load(NIGHTLY.read_text(encoding="utf-8"))["jobs"]["packaging-offline"]
    matrix = job["strategy"]["matrix"]
    assert set(matrix) == {"runner"}
    runs = [str(step.get("run", "")) for step in job["steps"]]
    (installed,) = [run for run in runs if run.startswith("uv python install ")]
    assert installed.split()[3:] == _python_versions()
    for step in _nightly_nox_steps():
        assert str(step["run"]).endswith("nox -s packaging_offline"), step["run"]
    assert set(matrix["runner"]) == set(_RUNNER_PLATFORM)
    assert {c.sys_platform for c in OFFLINE_CELLS} | set(_staging_only_hosts()) == set(
        _RUNNER_PLATFORM.values()
    )
    assert all(c.target in BOUND for c in OFFLINE_CELLS)
    assert not matrix.get("exclude")


def _run_the_bash_loop(tmp_path, fail_on: "str | None") -> "tuple[int, list[str]]":
    """Run the page's bash loop against stub ``uv`` and ``uvx``; return its status and their calls.

    A stub appends its first two arguments to ``calls`` and fails when they are *fail_on*.
    """
    stubs = tmp_path / "bin"
    stubs.mkdir()
    for name in ("uv", "uvx"):
        stub = stubs / name
        stub.write_text(
            f'#!/bin/sh\necho "{name} $1 $2" >> "{tmp_path}/calls"\n'
            f'[ "{name} $1 $2" = "{fail_on}" ] && exit 1\nexit 0\n'
        )
        stub.chmod(0o755)
    env = {**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}"}
    done = subprocess.run(["bash", "-c", _recipe_block("bash")], cwd=tmp_path, env=env, check=False)
    calls = (tmp_path / "calls").read_text().splitlines() if (tmp_path / "calls").exists() else []
    return done.returncode, calls


def test_the_bash_loop_runs_every_pass_when_every_command_succeeds(tmp_path):
    status, calls = _run_the_bash_loop(tmp_path, fail_on=None)
    assert status == 0
    assert len(calls) == 2 * len(_python_versions())


@pytest.mark.parametrize("failing", ["uv pip compile", "uvx pip download"])
def test_the_bash_loop_stops_at_the_first_failed_command_and_fails(tmp_path, failing):
    status, calls = _run_the_bash_loop(tmp_path, fail_on=failing)
    assert status != 0
    assert calls[-1] == failing
    assert len(calls) <= 2, calls


def test_the_powershell_loop_stops_at_the_first_failed_command():
    """PowerShell keeps going after a failed program unless the script checks its exit code."""
    block = _recipe_block("powershell")
    commands = [i for i, ln in enumerate(block.splitlines()) if re.match(r"\s+(uv|uvx) ", ln)]
    assert len(commands) == 2
    checks = re.findall(r"if \(\$LASTEXITCODE -ne 0\) \{ throw \"[^\"]+\" \}", block)
    assert len(checks) == 2, block
    lines = block.splitlines()
    # Each command's last continued line is followed by its own check.
    check_lines = [i for i, ln in enumerate(lines) if "LASTEXITCODE" in ln]
    for command, check in zip(commands, check_lines, strict=True):
        assert check > command
        assert not any(re.match(r"\s+(uv|uvx) ", ln) for ln in lines[command + 1 : check]), (
            "a second command runs before the first one's exit code is read"
        )


def test_the_powershell_checksum_file_is_written_to_an_absolute_path():
    """.NET resolves a relative path against the process's directory, not PowerShell's."""
    text = INSTALLATION.read_text(encoding="utf-8")
    (call,) = re.findall(r"\[IO\.File\]::WriteAllText\((.*)\)", text)
    assert call.startswith('(Join-Path $PWD "wheels.tar.gz.sha256")'), call


def _nightly_nox_steps() -> "list[dict[str, object]]":
    jobs = yaml.safe_load(NIGHTLY.read_text(encoding="utf-8"))["jobs"]
    return [
        step
        for step in jobs["packaging-offline"]["steps"]
        if "nox -s packaging_offline" in str(step.get("run", ""))
    ]


def test_the_staging_only_runner_never_installs_otto_into_noxs_environment():
    """Every runner has one nox step, and only the staging-only host's omits otto's wheel."""
    by_condition = {step["if"]: step for step in _nightly_nox_steps()}
    assert set(by_condition) == {"runner.os != 'Windows'", "runner.os == 'Windows'"}
    assert "--with ./dist/otto_sh-*.whl" in by_condition["runner.os != 'Windows'"]["run"]
    assert "otto_sh" not in by_condition["runner.os == 'Windows'"]["run"]
    assert set(_staging_only_hosts()) == {"win32"}


def test_the_noxfile_imports_otto_only_after_a_staging_only_host_has_returned():
    """The session needs no otto on a host that only stages: its imports come after the return."""
    (session,) = [
        n for n in _tree().body if isinstance(n, ast.FunctionDef) and n.name == "packaging_offline"
    ]
    imports_otto = [
        n
        for n in ast.walk(session)
        if isinstance(n, ast.ImportFrom) and (n.module or "").split(".")[0] == "otto"
    ]
    (early_return,) = [
        n for n in session.body if isinstance(n, ast.If) and isinstance(n.body[-1], ast.Return)
    ]
    assert imports_otto
    assert all(n.lineno > early_return.end_lineno for n in imports_otto)
    module_level = [
        n
        for n in _tree().body
        if (isinstance(n, ast.ImportFrom) and (n.module or "").split(".")[0] == "otto")
        or (isinstance(n, ast.Import) and any(a.name.split(".")[0] == "otto" for a in n.names))
    ]
    assert not module_level, "noxfile.py imports otto at module level"


def test_the_session_and_the_marker_check_resolve_a_target_the_same_way():
    """Both ask uv for the same binary-only compile; what each adds is its own.

    ``noxfile.py`` cannot import the checker (nox's tool environment holds neither
    ``scripts`` on its path nor the checker's dependencies), so the two spellings
    are held together here, on one input.
    """
    from noxfile import OFFLINE_CELLS, pin_argv
    from scripts.check_jsonnet_markers import compile_argv

    (cell,) = [c for c in OFFLINE_CELLS if c.target == "x86_64-manylinux_2_28"]

    def flags(argv: "list[str]") -> "dict[str, str | None]":
        """The argv's flags, each with the one value after it, if the next word is not a flag."""
        return {
            word: (argv[i + 1] if i + 1 < len(argv) and not argv[i + 1].startswith("-") else None)
            for i, word in enumerate(argv)
            if word.startswith("--")
        }

    pin = flags(pin_argv(cell, "3.12", "otto.in", "pins.txt"))
    check = flags(compile_argv(cell.target, "3.12", Path("otto.in")))
    own = {"--upgrade", "--quiet"}
    assert {k: v for k, v in pin.items() if k not in own} == {
        k: v for k, v in check.items() if k not in own
    }


def test_the_two_offline_project_steps_share_one_spelling_of_the_offline_flags():
    functions = {n.name: n for n in _tree().body if isinstance(n, ast.FunctionDef)}
    for name in ("_air_gap_project", "_lock_air_gap_project"):
        called = {
            node.func.id
            for node in ast.walk(functions[name])
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        }
        assert "_uv_offline" in called, name
        assert not any(
            isinstance(node, ast.Constant) and node.value == "--no-index"
            for node in ast.walk(functions[name])
        ), name


def test_each_documented_target_comes_with_its_cells_tags():
    """Each bullet pairs a uv target with tags: the pair is one row of ``OFFLINE_CELLS``."""
    from noxfile import OFFLINE_CELLS

    pairs = sorted(
        (
            re.findall(r"--python-platform ([A-Za-z0-9_-]+)", bullet)[0],
            tuple(re.findall(r"--platform ([a-z0-9_]+)", bullet)),
        )
        for bullet in _docs_bullets()
    )
    assert pairs == sorted((c.target, tuple(c.platforms)) for c in OFFLINE_CELLS)


def test_a_staging_only_host_stages_the_linux_target_and_neither_installs_nor_renders(
    monkeypatch, tmp_path
):
    import noxfile

    ran: "list[str]" = []

    class Session:
        name = "packaging_offline"
        python = "3.12"

        def log(self, *_args):
            pass

        def run(self, *args, **_kw):
            ran.append(" ".join(str(a) for a in args))

    staged: "list[str]" = []
    locked: "list[str]" = []
    monkeypatch.setattr(noxfile.sys, "platform", "win32")
    monkeypatch.setattr(noxfile, "_built_wheel", lambda _s: tmp_path / "otto_sh-1-py3-none-any.whl")
    monkeypatch.setattr(noxfile, "_sha256", lambda _p: "0" * 64)
    monkeypatch.setattr(noxfile, "_scratch", lambda _s, name: tmp_path / name)
    monkeypatch.setattr(noxfile, "_stage_wheels", lambda _s, cell, *_a: staged.append(cell.target))
    monkeypatch.setattr(
        noxfile, "_lock_air_gap_project", lambda _s, cell, *_a: locked.append(cell.target)
    )
    noxfile.packaging_offline.func(Session())  # ty: ignore[unresolved-attribute]
    assert staged == locked == [noxfile.STAGING_ONLY_HOSTS["win32"]]
    assert ran == [], f"a staging-only host ran {ran}: it installs and renders nothing"


def test_the_powershell_loop_stops_on_any_error_without_changing_the_readers_session():
    """A failed `Set-Content` or a missing `uvx` stops it; the setting stays in its scope."""
    lines = _recipe_block("powershell").splitlines()
    assert lines[0] == "& {", lines[0]
    assert lines[-1] == "}", lines[-1]
    assert lines[1].strip() == "$ErrorActionPreference = 'Stop'", lines[1]
    assert "Set-Content" in lines[2]
