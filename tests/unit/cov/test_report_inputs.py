"""resolve_report_inputs is the one resolver otto cov report and run_tests share."""

import asyncio
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from otto.coverage.report_inputs import ReportInputs, resolve_report_inputs
from otto.coverage.store.model import Breakdown, CoverageStore, Thresholds
from tests._fixtures.gitrepo import TmpGitRepo


def _project(cov: dict | None, root):
    project = MagicMock()
    project.root = root
    project.settings = {"coverage": cov} if cov is not None else {}
    return project


def test_no_coverage_table_gives_the_git_less_fallback(tmp_path):
    with patch("otto.config.coverage_settings.get_cov_project", return_value=None):
        inputs = resolve_report_inputs([_project(None, tmp_path)])
    assert inputs == ReportInputs()
    assert inputs.exclusion_rules == []


def test_a_coverage_table_resolves_every_input(tmp_path):
    """A real (empty) tmp_path project root needs no patching at all: no override
    file exists there, so load_override_config returns None without ever
    touching git — only a MagicMock project (never a real git repository) is needed
    to avoid a real git-log walk."""
    project = _project({"tiers": {"e2e": {"kind": "e2e", "precedence": 1}}}, tmp_path)
    inputs = resolve_report_inputs([project])
    assert inputs.project_root == tmp_path
    assert inputs.tier_configs is not None
    assert [t.name for t in inputs.tier_configs] == ["e2e"]
    assert inputs.exclusion_rules == []
    assert inputs.thresholds == Thresholds()
    assert inputs.ticket_spec is None
    assert inputs.overrides is None
    assert inputs.fail_under is None


def test_the_floor_reaches_the_report_inputs(tmp_path):
    cov = {"tiers": {"e2e": {"kind": "e2e", "precedence": 1}}, "report": {"fail_under": 72.5}}
    assert resolve_report_inputs([_project(cov, tmp_path)]).fail_under == 72.5


@pytest.mark.asyncio
async def test_run_coverage_report_refuses_a_non_empty_output_dir(tmp_path):
    from otto.coverage.config import DestinationError
    from otto.coverage.reporter import run_coverage_report

    (tmp_path / "stale.html").write_text("stale")
    with pytest.raises(DestinationError, match=r"output_dir target .* set overwrite=True"):
        await run_coverage_report([], output_dir=tmp_path, inputs=ReportInputs())


@pytest.mark.asyncio
async def test_run_coverage_report_overwrite_clears_and_proceeds(tmp_path, monkeypatch):
    from otto.coverage import reporter as reporter_module

    (tmp_path / "stale.html").write_text("stale")
    ran = MagicMock()

    async def fake_run(self):
        ran()
        return CoverageStore()

    monkeypatch.setattr(reporter_module.CoverageReporter, "run", fake_run)
    await reporter_module.run_coverage_report(
        [], output_dir=tmp_path, inputs=ReportInputs(), overwrite=True
    )
    assert not (tmp_path / "stale.html").exists()
    ran.assert_called_once()


@pytest.mark.asyncio
async def test_run_coverage_report_creates_a_missing_output_dir(tmp_path, monkeypatch):
    """run_coverage_report's own prepare_destination call creates output_dir
    (and any missing parents) before dispatching — the gate's other half,
    alongside the refuse/clear behaviour the two tests above pin."""
    from otto.coverage import reporter as reporter_module

    out = tmp_path / "new" / "report"
    ran = MagicMock()

    async def fake_run(self):
        ran()
        return CoverageStore()

    monkeypatch.setattr(reporter_module.CoverageReporter, "run", fake_run)
    await reporter_module.run_coverage_report([], output_dir=out, inputs=ReportInputs())
    assert out.is_dir()
    ran.assert_called_once()


# ── resolve_report_inputs — [coverage.exclusions].rules wiring ──────────────


class TestResolveReportInputsExclusionRules:
    @staticmethod
    def _project(coverage_cfg, root=None):
        project = MagicMock()
        project.settings = {"coverage": coverage_cfg} if coverage_cfg is not None else {}
        project.root = root or Path("/sut")
        return project

    def test_reads_exclusion_rules_from_settings(self):
        project = self._project(
            {
                "tiers": {"system": {"kind": "e2e", "precedence": 1}},
                "exclusions": {"rules": [{"kind": "marker", "name": "MYPROJ_NO_COV"}]},
            }
        )
        inputs = resolve_report_inputs([project])
        assert inputs.project_root == project.root
        assert inputs.tier_configs is not None
        assert [r.name for r in inputs.exclusion_rules] == ["MYPROJ_NO_COV"]
        assert inputs.thresholds == Thresholds()
        assert inputs.ticket_spec is None

    def test_no_exclusions_table_yields_no_rules(self):
        project = self._project({"tiers": {"system": {"kind": "e2e", "precedence": 1}}})
        inputs = resolve_report_inputs([project])
        assert inputs.exclusion_rules == []

    def test_no_cov_project_yields_no_rules(self):
        inputs = resolve_report_inputs([])
        assert inputs.project_root is None
        assert inputs.tier_configs is None
        assert inputs.exclusion_rules == []
        assert inputs.thresholds is None
        assert inputs.ticket_spec is None

    def test_reads_ticket_spec_from_settings(self):
        """[coverage.tickets] (via load_ticket_spec) reaches resolve_report_inputs's
        return value — the feature-absent None default is exercised above."""
        project = self._project(
            {
                "tiers": {"system": {"kind": "e2e", "precedence": 1}},
                "tickets": {"pattern": r"[A-Z]{2,10}-[0-9]+"},
            }
        )
        inputs = resolve_report_inputs([project])
        assert inputs.ticket_spec is not None
        assert inputs.ticket_spec.extract("fix PROJ-7") == ["PROJ-7"]

    def test_reads_overrides_from_settings_with_matching_manual_tier(self, tmp_path):
        """[coverage.overrides] must resolve using the SAME tier list
        load_tiers produced for this settings tree, not an empty or wrong
        one — load_override_config rejects a top-level table whose name
        isn't a declared kind="manual" tier, so passing the wrong list here
        would make a well-formed [[bench]] entry look like an unknown
        table."""
        sut = TmpGitRepo(tmp_path / "sut")
        root = sut.root
        sut.write("f.c", "int a;\n")
        sha = sut.commit("work")

        (root / ".otto").mkdir()
        (root / ".otto" / "coverage-overrides.toml").write_text(
            f'[[bench]]\ncommit = "{sha}"\nreason = "manual pass"\n'
        )

        project = self._project(
            {
                "tiers": {
                    "system": {"kind": "e2e", "precedence": 1},
                    "bench": {"kind": "manual", "precedence": 2},
                },
                "tickets": {"pattern": "#(?P<n>[0-9]+)"},
            },
            root=root,
        )
        inputs = resolve_report_inputs([project])
        assert inputs.overrides is not None
        assert [e.key for e in inputs.overrides.asserted] == [f"commit:{sha}"]
        assert inputs.overrides.asserted[0].tier == "bench"


# ── the contexts / products switches ────────────────────────────────────────

_TIERS = {"tiers": {"e2e": {"kind": "e2e", "precedence": 1}}}


def test_the_switches_default_on_and_come_from_settings(tmp_path):
    assert resolve_report_inputs([_project(_TIERS, tmp_path)]).breakdown == Breakdown()
    cov = {**_TIERS, "report": {"contexts": False}}
    got = resolve_report_inputs([_project(cov, tmp_path)])
    assert got.breakdown == Breakdown(False, True)


def test_a_flag_override_wins_over_settings(tmp_path):
    cov = {**_TIERS, "report": {"contexts": False, "products": True}}
    got = resolve_report_inputs([_project(cov, tmp_path)], contexts=True, products=False)
    assert got.breakdown == Breakdown(True, False)


def test_overrides_apply_when_no_coverage_table_declares_a_project(tmp_path):
    with patch("otto.config.coverage_settings.get_cov_project", return_value=None):
        got = resolve_report_inputs([_project(None, tmp_path)], contexts=False)
    assert got.breakdown == Breakdown(False, True)


def test_library_and_cli_entry_points_resolve_the_same_breakdown(tmp_path, monkeypatch):
    """One input, both entry points: the library call shape (suite/run.py) and
    ``otto cov report`` reach the store with the same value."""
    from typer.testing import CliRunner

    from otto.cli.cov import cov_app
    from otto.coverage import reporter as reporter_module

    seen: list[Breakdown] = []

    async def fake_run(self):
        seen.append(self.breakdown)
        return CoverageStore()

    monkeypatch.setattr(reporter_module.CoverageReporter, "run", fake_run)
    cov = {**_TIERS, "report": {"contexts": False, "products": True}}
    project = _project(cov, tmp_path)

    asyncio.run(
        reporter_module.run_coverage_report(
            [], output_dir=tmp_path / "lib", inputs=resolve_report_inputs([project])
        )
    )
    with (
        patch("otto.declared.get_projects", return_value=[project]),
        patch("otto.config.coverage_settings.get_cov_project", return_value=project),
    ):
        result = CliRunner().invoke(cov_app, ["report", "--dir", str(tmp_path / "cli")])
    # The fake store holds no data, so the CLI exits 1 after the report ran;
    # what is under test is the Breakdown each entry point built it with.
    assert seen == [Breakdown(False, True)] * 2, result.output


@pytest.mark.asyncio
async def test_the_reporter_hands_its_breakdown_to_the_store_it_builds(tmp_path):
    from otto.coverage.reporter import CoverageReporter

    reporter = CoverageReporter(tmp_path, tmp_path / "out", breakdown=Breakdown(False, True))
    store = await reporter.run()
    assert store.breakdown == Breakdown(False, True)
    default = await CoverageReporter(tmp_path, tmp_path / "out2").run()
    assert default.breakdown == Breakdown()
