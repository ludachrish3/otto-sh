"""Activation switches end-to-end: refusal, demotion, usage errors (hostless).

Every test drives the real ``otto`` subprocess. None touches a host: the
sample instructions only log, ``otto lab show`` only prints, and the one walk
test excludes EVERY project so the walk has nobody to dial (the with/without
discriminator for the walks lives in the orchestrator unit bed, which fakes
the actions seam).

The ``[project]``-declaring projects are written into ``tmp_path`` rather than
onto the shared ``tests/project1`` / ``tests/project2`` fixtures: a ``[project]``
table on either of those would silently re-scope every other suite that
loads them.
"""

import os
import textwrap

import pytest

from tests._fixtures.project_scaffold import make_project
from tests.e2e._otto_subprocess import PROJECT1, PROJECT2, run_otto

pytestmark = pytest.mark.hostless

_BOTH = f"{PROJECT1}{os.pathsep}{PROJECT2}"


def _run(argv, *, roots=_BOTH, lab=None, xdir=None):
    return run_otto(
        argv,
        xdir=xdir,
        roots=None,
        lab=lab,
        extra_argv_prefix=["-R"],
        extra_env={"OTTOPATH": str(roots)},
    )


class TestDispatchRefusal:
    def test_excluded_owner_is_refused_exit_1(self, tmp_path):
        result = _run(["-E", "project2", "run", "install-project2"], lab="unix_alt", xdir=tmp_path)
        assert result.returncode == 1
        blob = result.stdout + result.stderr
        assert "belongs to project 'project2'" in blob
        assert "--exclude-projects project2" in blob

    def test_without_the_switch_it_runs(self, tmp_path):
        result = _run(["run", "install-project2"], lab="unix_alt", xdir=tmp_path)
        assert result.returncode == 0, result.stderr


class TestUsageErrors:
    def test_conflicting_switches_exit_2(self, tmp_path):
        result = _run(
            ["-I", "project2", "-E", "project2", "run", "install-project2"],
            lab="unix_alt",
            xdir=tmp_path,
        )
        assert result.returncode == 2

    def test_unknown_name_exits_2_with_a_suggestion(self, tmp_path):
        result = _run(["-E", "projectt2", "run", "install-project2"], lab="unix_alt", xdir=tmp_path)
        assert result.returncode == 2
        assert "did you mean 'project2'" in result.stdout + result.stderr


def _write_project(root, name, *, lab_patterns=None, init_body=""):
    """A minimal project: settings + one init package under ``pylib/``.

    Through ``make_project``, never a hand-rolled ``settings.toml`` write —
    tests/unit/test_project_scaffold_policy.py enforces the single builder,
    and it caught the first cut of this helper.
    """
    project = (
        ""
        if lab_patterns is None
        else (
            "[project]\nlab_patterns = ["
            + ", ".join(f'"{p}"' for p in lab_patterns)
            + ']\nhost_patterns = [".*"]\n'
        )
    )
    return make_project(
        root / name,
        name=name,
        version="0.0.1",
        extra=f"libs = [\"pylib\"]\ninit = ['{name}_init']\n{project}",
        files={f"pylib/{name}_init/__init__.py": init_body},
    )


class TestLabInferredRefusal:
    def test_owner_outside_the_loaded_lab_is_refused_and_include_overrides(self, tmp_path):
        instruction = textwrap.dedent("""\
            from otto.cli.run import instruction


            @instruction()
            async def flash_b():
                print("flash-b ran")
        """)
        project = _write_project(
            tmp_path, "sideproj", lab_patterns=["unix_alt"], init_body=instruction
        )

        refused = _run(
            ["run", "flash-b"],
            roots=f"{PROJECT1}{os.pathsep}{project}",
            lab="unix",
            xdir=tmp_path / "x1",
        )
        assert refused.returncode == 1
        blob = refused.stdout + refused.stderr
        assert "belongs to project 'sideproj'" in blob
        assert "inactive for the loaded lab(s) [unix]" in blob
        assert "lab_patterns: unix_alt" in blob

        forced = _run(
            ["-I", "sideproj", "run", "flash-b"],
            roots=f"{PROJECT1}{os.pathsep}{project}",
            lab="unix",
            xdir=tmp_path / "x2",
        )
        assert forced.returncode == 0, forced.stderr


class TestBootstrapDemotion:
    _BROKEN = "import does_not_exist_anywhere  # noqa: F401\n"

    def test_inactive_broken_project_demotes_to_a_warning(self, tmp_path):
        project = _write_project(
            tmp_path, "brokenproj", lab_patterns=["never_loaded"], init_body=self._BROKEN
        )
        result = _run(
            ["lab", "show"],
            roots=f"{PROJECT1}{os.pathsep}{project}",
            lab="unix",
            xdir=tmp_path / "x",
        )
        assert result.returncode == 0, result.stderr
        assert "inactive for this run" in result.stdout + result.stderr

    def test_active_broken_project_stays_fatal(self, tmp_path):
        project = _write_project(tmp_path, "brokenproj", init_body=self._BROKEN)
        result = _run(
            ["lab", "show"],
            roots=f"{PROJECT1}{os.pathsep}{project}",
            lab="unix",
            xdir=tmp_path / "x",
        )
        assert result.returncode == 1
        assert "Cannot run commands while a project fails to load" in result.stdout + result.stderr


class TestWalkWithEverythingExcluded:
    """Every declaring project switched off: nothing is in play, so the scope is empty."""

    def test_status_refuses_the_empty_scope_without_dialing(self, tmp_path):
        """``status`` refuses up front with the switch text, and nobody is dialed (R-EMPTY).

        It used to print one skip line per switched-off project and exit 1 as
        "fully uninstalled"; the one refusal replaces those lines.
        """
        result = _run(["-E", "project1,project2", "run", "status"], lab="unix_alt", xdir=tmp_path)
        blob = result.stdout + result.stderr
        assert result.returncode == 1, blob
        assert "no host is in play" in blob
        assert "switched off: project1" in blob
        assert "skipping it for status" not in blob

    def test_cleanup_dry_run_previews_the_declined_steps(self, tmp_path):
        """``-n run cleanup`` runs under the empty scope and previews what the real run declines."""
        result = _run(
            ["-E", "project1,project2", "-n", "run", "cleanup"], lab="unix_alt", xdir=tmp_path
        )
        blob = result.stdout + result.stderr
        assert result.returncode == 0, blob
        assert "debug-log sweep skipped: no host is in play" in blob
        assert "toolchain removal skipped: no host is in play" in blob
        assert "project 'project1' switched off for this run" in blob

    def test_lab_show_warns_and_lists_only_the_runner(self, tmp_path):
        """``otto lab show`` warns with the refusal on stderr and lists the runner alone."""
        import re

        result = _run(
            ["-E", "project1,project2", "lab", "show", "--depth", "1"],
            lab="unix_alt",
            xdir=tmp_path,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        # project1 keeps its [[products]] array until #2119 (the deprecated path's
        # coverage), so bootstrap's deprecation line comes first, then the refusal.
        deprecation, refusal = result.stderr.splitlines()[:2]
        assert deprecation == (
            f"warning: {PROJECT1 / '.otto' / 'settings.toml'}: [[products]] is deprecated "
            "and will be removed in otto 0.26.0; move it to .otto/products.jsonnet "
            "(or .json) with `otto init --migrate-declared`"
        )
        assert refusal.startswith("warning: no host is in play")
        assert re.findall(r"── (\S+)  ", result.stdout) == ["local"]


class TestListLabsScope:
    def test_e2e_list_labs_omits_unmatched_lab(self, tmp_path):
        """``otto lab list`` lists the lab a project's ``lab_patterns`` admit and no other."""
        import json

        from tests._fixtures.labdata import lab_json_v2

        document = lab_json_v2(
            [
                {"ip": "10.0.0.1", "element": "a", "labs": ["scoped_lab"]},
                {"ip": "10.0.0.2", "element": "b", "labs": ["unmatched_lab"]},
            ]
        )
        project = make_project(
            tmp_path / "scopedproj",
            name="scopedproj",
            version="0.0.1",
            extra=(
                '[[lab.sources]]\nbackend = "json"\npaths = ["labdata"]\n'
                '[project]\nlab_patterns = ["scoped_lab"]\n'
            ),
            files={"labdata/lab.json": json.dumps(document)},
        )
        result = _run(["lab", "list"], roots=str(project), xdir=tmp_path / "x")
        assert result.returncode == 0, result.stderr
        assert "scoped_lab" in result.stdout
        assert "unmatched_lab" not in result.stdout
