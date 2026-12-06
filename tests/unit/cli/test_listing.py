"""
Tests for the --list-* options on otto test and otto run.

Unit tests exercise panel methods directly on tmp_path-backed Project
instances; the listings pytest collects are pinned in
``tests/unit/cli/test_test_listings.py``.
"""

import io
from pathlib import Path
from unittest.mock import patch

import pytest
from rich.console import Console
from typer.testing import CliRunner

from otto.config.project import Project
from tests._fixtures.bootstrap_seam import fake_bootstrap_result
from tests._fixtures.labdata import write_lab_json
from tests._fixtures.project_scaffold import make_project
from tests.unit.cli.conftest import _flat

runner = CliRunner()


def _test_app():
    """``otto test``'s app, read at call time so it carries the current verb flags."""
    from otto.cli import test as cli_test

    return cli_test.test_app


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _render(renderable) -> str:
    """Render a Rich renderable to a plain string for assertion."""
    buf = io.StringIO()
    Console(file=buf, width=300, highlight=False).print(renderable)
    return buf.getvalue()


def _make_project_root(
    base: Path,
    name: str = "myrepo",
    version: str = "1.0.0",
    extra_toml: str = "",
) -> Path:
    """Create a minimal project root with .otto/settings.toml."""
    return make_project(base / name, name=name, version=version, tests=["tests"], extra=extra_toml)


def _add_test_file(
    root: Path, filename: str = "test_example.py", content: str | None = None
) -> Path:
    """Write a test file into the project's tests/ directory."""
    tests_dir = root / "tests"
    tests_dir.mkdir(exist_ok=True)
    if content is None:
        content = "def test_pass():\n    assert True\n\ndef test_another():\n    assert True\n"
    p = tests_dir / filename
    p.write_text(content)
    return p


# ---------------------------------------------------------------------------
# get_lab_panel — host-source-backed lab listing + graceful failure
# ---------------------------------------------------------------------------


class TestGetLabPanel:
    def test_lists_lab_names_from_host_source(self, tmp_path):
        """The default json backend's lab names render as bulleted entries."""
        root = _make_project_root(
            tmp_path, extra_toml='[[lab.sources]]\nbackend = "json"\npaths = ["labdata"]\n'
        )
        labdata = root / "labdata"
        labdata.mkdir()
        write_lab_json(
            labdata / "lab.json",
            [{"ip": "10.0.0.1", "element": "a", "labs": ["alpha", "beta"]}],
        )
        project = Project(root=root)
        text = _render(project.get_lab_panel())
        assert "alpha" in text
        assert "beta" in text

    def test_declaring_no_source_says_so_instead_of_rendering_blank(self, tmp_path):
        """A project with no host source names the missing declaration.

        The empty composite lists no labs, so the bulleted branch would render
        an empty panel — indistinguishable from a source that answered with
        zero labs. The two are different problems and must read differently.
        """
        project = Project(root=_make_project_root(tmp_path))
        assert project.lab_sources == []
        assert "no [[lab.sources]] declared" in _render(project.get_lab_panel())

    def test_unknown_backend_renders_error_not_traceback(self, tmp_path):
        """A misconfigured [[lab.sources]] backend surfaces in-panel instead of crashing."""
        root = _make_project_root(
            tmp_path, extra_toml='[[lab.sources]]\nbackend = "does-not-exist"\n'
        )
        project = Project(root=root)
        # Must not raise — get_lab_panel catches the build failure.
        text = _render(project.get_lab_panel())
        assert "host source unavailable" in text
        assert "does-not-exist" in text


class TestListLabsHelp:
    def test_list_labs_help_text(self):
        from otto.cli.main import app

        result = runner.invoke(app, ["--help"])
        assert result.exit_code == 0
        # Help wraps at the runner's width, so compare single-spaced text.
        assert "List the labs each project applies to." in _flat(result.output)


# ---------------------------------------------------------------------------
# get_markers_panel
# ---------------------------------------------------------------------------


class TestGetMarkersPanel:
    def test_populated_panel_shows_markers(self, tmp_path):
        project = Project(root=_make_project_root(tmp_path))
        text = _render(project.get_markers_panel(markers=["slow", "smoke"]))
        assert "slow" in text
        assert "smoke" in text

    def test_empty_panel_shows_placeholder(self, tmp_path):
        project = Project(root=_make_project_root(tmp_path))
        text = _render(project.get_markers_panel(markers=[]))
        assert "none of its own" in text


# ---------------------------------------------------------------------------
# --list-markers CLI flag
# ---------------------------------------------------------------------------


class TestListMarkers:
    def test_a_project_with_no_tests_shows_the_placeholder(self, tmp_path):
        root = _make_project_root(tmp_path)
        with patch("otto.declared.get_projects", return_value=[Project(root=root)]):
            result = runner.invoke(_test_app(), ["--list-markers"])
        assert result.exit_code == 0
        assert "none of its own" in result.stdout

    def test_each_project_lists_only_its_own_markers_and_the_shared_ones_once(self, tmp_path):
        """#1541: a project lists what it registered or applies; pytest's are listed once."""
        conftest_owner = _make_project_root(tmp_path, name="alpha")
        (conftest_owner / "tests").mkdir(exist_ok=True)
        (conftest_owner / "tests" / "conftest.py").write_text(
            "def pytest_configure(config):\n"
            '    config.addinivalue_line("markers", "alpha_hw: needs alpha hardware")\n'
        )
        # Each project's test module has a name of its own: the three are
        # collected in one process, where pytest imports a basename once.
        _add_test_file(
            conftest_owner,
            "test_alpha.py",
            "import pytest\n@pytest.mark.alpha_hw\ndef test_a():\n    pass\n",
        )
        ini_owner = _make_project_root(tmp_path, name="beta")
        (ini_owner / "pytest.ini").write_text("[pytest]\nmarkers =\n    beta_slow: slow\n")
        _add_test_file(ini_owner, "test_beta.py")
        bare = _make_project_root(tmp_path, name="gamma")
        _add_test_file(bare, "test_gamma.py")
        projects = [Project(root=r) for r in (conftest_owner, ini_owner, bare)]

        # Four panels side by side: wide enough that no name or title is cut.
        wide = Console(width=400, highlight=False)
        with (
            patch("otto.declared.get_projects", return_value=projects),
            patch("rich.get_console", return_value=wide),
        ):
            result = runner.invoke(_test_app(), ["--list-markers"])

        assert result.exit_code == 0, result.output
        out = _flat(result.stdout)
        for own in ("alpha_hw", "beta_slow"):
            assert out.count(f"• {own}") == 1, out
        # pytest's and its plugins' are listed once, in their own panel.
        assert "pytest and plugins" in out
        for shared in ("parametrize", "skipif", "asyncio"):
            assert out.count(f"• {shared}") == 1, out
        # otto's own two stay apart, in the panel above.
        assert "otto (built in)" in out
        assert out.count("• ensure") == 1, out
        # The project that registers nothing says so in one line.
        assert out.count("none of its own") == 1, out

    def test_list_markers_includes_otto_builtins(self, tmp_path):
        """`ensure` and `retry` are otto's, not the project's — they get their own panel."""
        root = _make_project_root(tmp_path)
        with patch("otto.declared.get_projects", return_value=[Project(root=root)]):
            result = runner.invoke(_test_app(), ["--list-markers"])
        assert result.exit_code == 0
        assert "ensure(*steps)" in result.stdout
        assert "retry(n)" in result.stdout
        assert "otto (built in)" in result.stdout


# ---------------------------------------------------------------------------
# get_instructions_panel
# ---------------------------------------------------------------------------


class TestGetInstructionsPanel:
    """The panel renders the names the listing hands it; which names is not its decision.

    Who lists what is ``otto.cli.run.listed_instructions``'s
    (``tests/unit/cli/test_project_instruction_commands.py`` drives it).
    """

    def test_shows_the_names_it_is_given(self, tmp_path):
        root = _make_project_root(tmp_path, extra_toml='init = ["my_instructions"]\n')
        project = Project(root=root)
        text = _render(project.get_instructions_panel(names=["do-something", "explicit-name"]))
        assert "• do-something" in text
        assert "• explicit-name" in text
        assert "no instructions found" not in text

    def test_empty_when_given_no_names(self, tmp_path):
        root = _make_project_root(tmp_path, extra_toml='init = ["my_instructions"]\n')
        project = Project(root=root)
        text = _render(project.get_instructions_panel(names=[]))
        assert "no instructions found" in text


# ---------------------------------------------------------------------------
# --list-tests CLI flag
# ---------------------------------------------------------------------------


class TestListTests:
    def _project_with_tests(self, tmp_path: Path) -> Project:
        root = _make_project_root(tmp_path)
        _add_test_file(
            root,
            "test_device.py",
            "import pytest\n"
            "class TestDevice:\n"
            "    def test_alpha(self):\n        assert True\n"
            "    @pytest.mark.slow\n    def test_beta(self):\n        assert True\n",
        )
        (root / "tests" / "conftest.py").write_text(
            "def pytest_configure(config):\n    config.addinivalue_line('markers','slow: x')\n"
        )
        return Project(root=root)

    def test_list_tests_lists_all_and_exits(self, tmp_path: Path) -> None:
        project = self._project_with_tests(tmp_path)
        with patch("otto.bootstrap.bootstrap", return_value=fake_bootstrap_result([project])):
            result = runner.invoke(_test_app(), ["--list-tests"])
        assert result.exit_code == 0
        assert "test_alpha" in result.stdout
        assert "test_beta" in result.stdout

    def test_list_tests_filters_by_marker(self, tmp_path: Path) -> None:
        project = self._project_with_tests(tmp_path)
        with patch("otto.bootstrap.bootstrap", return_value=fake_bootstrap_result([project])):
            result = runner.invoke(_test_app(), ["--list-tests", "--markers", "slow"])
        assert result.exit_code == 0
        assert "test_beta" in result.stdout
        assert "test_alpha" not in result.stdout

    def test_no_names_and_no_flags_is_a_usage_error(self) -> None:
        result = runner.invoke(_test_app(), [])
        assert result.exit_code == 2
        assert "needs a test name, -m EXPR, or --all" in result.output


# ---------------------------------------------------------------------------
# --list-hosts reads the scoped lab (spec 4.6)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("argv", [["--list-hosts"], ["host", "--list-hosts"]], ids=["root", "host"])
def test_list_hosts_targetable_only(monkeypatch, tmp_path: Path, argv: list[str]) -> None:
    """Both spellings list the targetable hosts, not ``a-jump`` (in the lab, no project's)."""
    from tests._fixtures.fleet import dispatch_root, scope_workspace

    ws = scope_workspace(tmp_path)
    assert "a-jump" in ws.lab.hosts

    result = dispatch_root(monkeypatch, argv, lab=ws.lab, projects=[ws.inscope, ws.outscope])

    assert result.exit_code == 0, (result.output, repr(result.exception))
    listed = [line for line in result.stdout.splitlines() if line.startswith("\u2022")]
    # inscope targets a-dut; local is always targetable; a-jump is in the lab
    # and no project's, and beta's hosts are not loaded.
    assert listed == ["\u2022 a-dut", "\u2022 local"]
