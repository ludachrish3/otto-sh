"""Unit tests for the ``otto.suite.run`` library API.

Exercises the test-run engine as a plain library call — no Typer context, no
``ctx.meta``. Covers the public surface (``RunOptions``, ``SuiteRunResult``,
``run_tests``) plus the internal exit-code mapping
(``_final_exit_code``) that folds a stability threshold violation into the
invocation's exit code.
"""

import asyncio
import dataclasses
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from otto import layout
from otto.coverage.config import DestinationError
from otto.params import OptionsValidationError
from otto.result import Result
from otto.suite.run import (
    NoTestsMatchedError,
    ResultsPathError,
    RunOptions,
    SuiteRunResult,
    _final_exit_code,
    run_tests,
)
from otto.utils import Status
from tests._fixtures.bootstrap_seam import fake_bootstrap_result, patch_bootstrap
from tests._fixtures.gitrepo import TmpGitRepo
from tests._fixtures.run_projects import DOUBLE_TEST_NAME as _ALPHA
from tests._fixtures.run_projects import collected, pytest_main_returning
from tests._fixtures.run_projects import project_double as _stub_project
from tests._fixtures.run_state import cleared_run_state, installed_run_state


def _use_project(monkeypatch, project: MagicMock) -> MagicMock:
    """Make *project* the lab's only project."""

    patch_bootstrap(monkeypatch, [project])
    return project


def test_suite_package_reexports_selection_api():
    """otto.suite is the documented library facade — run_tests and both
    selection exceptions must be reachable from it directly, not only from the
    internal otto.suite.run / otto.suite.selection submodules."""
    import otto
    import otto.suite
    from otto.suite.run import NoTestsMatchedError as _NoTestsMatchedError
    from otto.suite.run import run_tests as _run_tests
    from otto.suite.selection import UnknownSelectionError as _UnknownSelectionError

    assert otto.suite.run_tests is _run_tests
    assert otto.run_tests is _run_tests
    assert otto.suite.NoTestsMatchedError is _NoTestsMatchedError
    assert otto.suite.UnknownSelectionError is _UnknownSelectionError
    assert "run_tests" in otto.suite.__all__
    assert "NoTestsMatchedError" in otto.suite.__all__
    assert "UnknownSelectionError" in otto.suite.__all__


def test_run_options_defaults_match_cli():
    o = RunOptions()
    assert o.cov_clean is True
    assert o.threshold == 100.0
    assert o.report_title == "Coverage Report"


@pytest.mark.parametrize("threshold", [-1.0, 100.1, float("nan"), float("inf")])
def test_run_options_reject_an_invalid_stability_threshold(threshold):
    with pytest.raises(OptionsValidationError, match="threshold must be between 0 and 100"):
        RunOptions(threshold=threshold)


@pytest.mark.parametrize("threshold", [0.0, 0.95, 100.0])
def test_run_options_allow_percentages_including_fractional_values(threshold):
    assert RunOptions(threshold=threshold).threshold == threshold


def test_suite_run_result_passed():
    r = SuiteRunResult(
        exit_code=0,
        junit_paths=[Path("j.xml")],
        stability_report=None,
        stability_unstable=False,
        output_dir=Path(),
    )
    assert r.passed
    with pytest.raises(dataclasses.FrozenInstanceError):
        r.exit_code = 1  # type: ignore[misc]


def test_suite_run_result_failed_is_not_passed():
    r = SuiteRunResult(
        exit_code=1,
        junit_paths=[],
        stability_report=None,
        stability_unstable=False,
        output_dir=Path(),
    )
    assert not r.passed


_ERROR = Result(status=Status.Error, msg="").exit_code
_UNSTABLE = Result(status=Status.Unstable, msg="").exit_code


@pytest.mark.parametrize(
    ("rc", "unstable", "iteration_failures_only", "expected"),
    [
        # a run that is not repeated (or a repeated one with every iteration green)
        (0, False, False, 0),
        (1, False, False, 1),  # a failing test; also a setup/teardown error beside iterations
        # a repeated run: the threshold decides; failed iterations alone are not a failure
        (1, False, True, 0),  # failed iterations, every test at or above the threshold
        (1, True, True, _UNSTABLE),  # failed iterations, a test below the threshold
        (0, True, False, _UNSTABLE),  # nothing failed yet below it (iterations were skipped)
        # a setup/teardown error or any other failure beside the iterations stays pytest's 1
        (1, True, False, 1),
        # codes that are not a verdict on the iterations keep their meaning
        (2, False, False, 2),  # interrupted
        (2, True, False, 2),
        (4, False, False, 4),  # usage error
        (5, False, False, 5),  # no tests collected
        # pytest's internal error is 3 too; reported as an error, so 3 is unstable's alone
        (pytest.ExitCode.INTERNAL_ERROR, False, False, _ERROR),
        (pytest.ExitCode.INTERNAL_ERROR, True, False, _ERROR),
        (pytest.ExitCode.INTERNAL_ERROR, True, True, _ERROR),
    ],
)
def test_final_exit_code(rc, unstable, iteration_failures_only, expected):
    """A repeated run's threshold decides its code (#1058); unstable is ``Status.Unstable``'s 3."""
    assert (
        _final_exit_code(rc=rc, unstable=unstable, iteration_failures_only=iteration_failures_only)
        == expected
    )


def test_run_tests_without_output_dir_writes_under_the_default_xdir(tmp_path, monkeypatch):
    """No ``output_dir`` and no run directory: a ``test/<ts>/`` run dir under
    ``$OTTO_HOME/otto-xdir`` (#758), created with otto's marker; the CWD stays empty."""
    import contextvars

    from otto.home_root import default_xdir

    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    _use_project(monkeypatch, _stub_project(tmp_path / "proj"))
    monkeypatch.setattr("pytest.main", pytest_main_returning())

    result = contextvars.Context().run(run_tests, names=[_ALPHA])

    assert result.output_dir.parent == layout.command_output_dir(default_xdir(), "test")
    assert layout.RUN_DIR_NAME_RE.match(result.output_dir.name)
    assert layout.is_run_dir(result.output_dir)
    assert list(work.iterdir()) == []


# ── run_tests: pytest.main argument wiring ───────────────────────────────────


def _capture_pytest_main(monkeypatch, rc=None):
    """Patch pytest.main to record its args list and return *rc* (default OK)."""
    captured: dict = {}

    def fake_main(args, plugins=(), **_kw):
        captured["args"] = args
        collected(plugins)
        return rc if rc is not None else pytest.ExitCode.OK

    monkeypatch.setattr("pytest.main", fake_main)
    return captured


def test_run_tests_targets_the_test_directories_and_passes_no_keyword(tmp_path, monkeypatch):
    """The session's targets are the project's test directories; the names ride on the plugin.

    Never a file or node id argument (it would bypass a conftest's
    ``collect_ignore``), and never ``-k`` (substring semantics).
    """
    _use_project(monkeypatch, _stub_project(tmp_path))
    captured = _capture_pytest_main(monkeypatch)
    plugin_kwargs = _capture_otto_plugin(monkeypatch)

    run_tests(names=[_ALPHA], output_dir=tmp_path)
    args = captured["args"]
    assert [a for a in args if a.startswith(str(tmp_path))] == [str(tmp_path / "tests")]
    assert "-k" not in args
    assert plugin_kwargs["names"] == [_ALPHA]


def test_run_tests_auto_junit_path_under_output_dir(tmp_path, monkeypatch):
    _use_project(monkeypatch, _stub_project(tmp_path))
    captured = _capture_pytest_main(monkeypatch)

    run_tests(names=[_ALPHA], output_dir=tmp_path)
    junit_arg = next((a for a in captured["args"] if "--junitxml" in a), None)
    assert junit_arg is not None
    assert str(tmp_path) in junit_arg


def test_run_tests_passes_markers(tmp_path, monkeypatch):
    _use_project(monkeypatch, _stub_project(tmp_path))
    captured = _capture_pytest_main(monkeypatch)

    run_tests(
        names=[_ALPHA], run_options=RunOptions(markers="not integration"), output_dir=tmp_path
    )
    args = captured["args"]
    assert "-m" in args
    assert args[args.index("-m") + 1] == "not integration"


def _capture_otto_plugin(monkeypatch) -> dict:
    """Make ``OttoPlugin`` record its constructor kwargs (the plugin itself is unchanged)."""
    from otto.suite.plugin import OttoPlugin

    captured: dict = {}

    class _CapturingPlugin(OttoPlugin):
        def __init__(self, **kwargs):
            captured.update(kwargs)
            super().__init__(**kwargs)

    monkeypatch.setattr("otto.suite.plugin.OttoPlugin", _CapturingPlugin)
    return captured


def test_run_tests_monitor_flags_reach_plugin(tmp_path, monkeypatch):
    """--monitor settings flow to OttoPlugin; the output path defaults to monitor.json."""
    _use_project(monkeypatch, _stub_project(tmp_path))
    _capture_pytest_main(monkeypatch)
    captured = _capture_otto_plugin(monkeypatch)

    run_tests(
        names=[_ALPHA],
        run_options=RunOptions(monitor=True, monitor_interval=2.0, monitor_hosts="router"),
        output_dir=tmp_path,
    )
    assert captured["monitor"] is True
    assert captured["monitor_interval"] == 2.0
    assert captured["monitor_hosts"] == "router"
    assert captured["monitor_output"] == tmp_path / "monitor.json"


def test_run_tests_monitor_output_override(tmp_path, monkeypatch):
    _use_project(monkeypatch, _stub_project(tmp_path))
    _capture_pytest_main(monkeypatch)
    captured = _capture_otto_plugin(monkeypatch)

    out = tmp_path / "somewhere.db"
    run_tests(
        names=[_ALPHA],
        run_options=RunOptions(monitor=True, monitor_output=out),
        output_dir=tmp_path,
    )
    assert captured["monitor_output"] == out


@pytest.mark.parametrize(
    ("rc", "expected"),
    [
        (pytest.ExitCode.TESTS_FAILED, 1),
        (pytest.ExitCode.INTERNAL_ERROR, 2),  # never 3: that is an unstable run's code (#1058)
    ],
)
def test_run_tests_exit_code_maps_pytest_rc(tmp_path, monkeypatch, rc, expected):
    """The library result carries the pytest rc; the CLI adapter (not the library) exits."""
    _use_project(monkeypatch, _stub_project(tmp_path))
    _capture_pytest_main(monkeypatch, rc=rc)

    result = run_tests(names=[_ALPHA], output_dir=tmp_path)
    assert result.exit_code == expected
    assert not result.passed


def test_a_listing_maps_pytest_s_internal_error_like_a_run(tmp_path, monkeypatch):
    """#1058: `--list-tests` and a dry run share the run's code mapping, so 3 stays unstable's."""
    from otto.suite.run import selected_tests

    _use_project(monkeypatch, _stub_project(tmp_path))
    # A collection that never finished: nothing reports the plugins as collected.
    monkeypatch.setattr(
        "pytest.main", lambda args, plugins=(), **_kw: pytest.ExitCode.INTERNAL_ERROR
    )

    assert selected_tests([_ALPHA]).exit_code == 2


def test_run_tests_a_session_with_nothing_to_run_is_no_match(tmp_path, monkeypatch):
    """pytest's "no tests collected" (5) from every project is no match, not an exit code."""
    _use_project(monkeypatch, _stub_project(tmp_path))
    _capture_pytest_main(monkeypatch, rc=pytest.ExitCode.NO_TESTS_COLLECTED)

    with pytest.raises(NoTestsMatchedError):
        run_tests(names=[_ALPHA], output_dir=tmp_path)


# ── resolve_coverage: the tri-state --cov/--no-cov decision ──────────────────


def _stub_instrumented_lab(monkeypatch, *, instrumented=True):
    """Stub the local instrumentation scan with a single-product report.

    ``resolve_coverage`` runs ``detect_for_lab`` over the coverage hosts
    before anything executes; every ``RunOptions(cov=True)`` run in this file
    passes through it, so the scan is stubbed rather than pointed at a lab.

    A forced ``--cov`` also refuses a missing ``[coverage]`` table, and these
    tests' project doubles mostly carry no settings — so ``get_cov_config`` is
    wrapped, not replaced: a double that declares a real ``[coverage]`` keeps
    it (the ``[coverage.tickets]`` wiring tests depend on that), and one that
    declares none is handed a minimal stand-in table.
    """
    from otto.config.coverage_settings import get_cov_config as _real_get_cov_config
    from otto.coverage.instrumentation import InstrumentationReport, InstrumentationRow

    rows = [InstrumentationRow("h1", "app", True)] if instrumented else []
    monkeypatch.setattr(
        "otto.coverage.instrumentation.detect_for_lab",
        lambda projects: InstrumentationReport(rows),
    )
    monkeypatch.setattr(
        "otto.config.coverage_settings.get_cov_config",
        lambda projects: _real_get_cov_config(projects) or {"hosts": ".*"},
    )


def test_resolve_coverage_auto_turns_on_when_instrumented(monkeypatch):
    from otto.coverage.instrumentation import InstrumentationReport, InstrumentationRow
    from otto.suite.run import RunOptions, resolve_coverage

    monkeypatch.setattr(
        "otto.coverage.instrumentation.detect_for_lab",
        lambda projects: InstrumentationReport([InstrumentationRow("h1", "app", True)]),
    )
    monkeypatch.setattr(
        "otto.config.coverage_settings.get_cov_config", lambda projects: {"hosts": ".*"}
    )
    assert resolve_coverage(RunOptions(), [], command="otto test").cov is True


def test_resolve_coverage_auto_stays_off_when_nothing_instrumented(monkeypatch):
    from otto.coverage.instrumentation import InstrumentationReport, InstrumentationRow
    from otto.suite.run import RunOptions, resolve_coverage

    monkeypatch.setattr(
        "otto.coverage.instrumentation.detect_for_lab",
        lambda projects: InstrumentationReport([InstrumentationRow("h1", "app", False)]),
    )
    monkeypatch.setattr(
        "otto.config.coverage_settings.get_cov_config", lambda projects: {"hosts": ".*"}
    )
    assert resolve_coverage(RunOptions(), [], command="otto test").cov is False


def test_resolve_coverage_forced_on_with_nothing_raises(monkeypatch):
    from otto.coverage.errors import CoverageNotInstrumentedError
    from otto.coverage.instrumentation import InstrumentationReport
    from otto.suite.run import RunOptions, resolve_coverage

    monkeypatch.setattr(
        "otto.coverage.instrumentation.detect_for_lab", lambda projects: InstrumentationReport([])
    )
    monkeypatch.setattr(
        "otto.config.coverage_settings.get_cov_config", lambda projects: {"hosts": ".*"}
    )
    with pytest.raises(CoverageNotInstrumentedError):
        resolve_coverage(RunOptions(cov=True), [], command="otto test --cov")


def test_resolve_coverage_forced_off_never_detects(monkeypatch):
    from otto.suite.run import RunOptions, resolve_coverage

    monkeypatch.setattr(
        "otto.coverage.instrumentation.detect_for_lab",
        lambda projects: (_ for _ in ()).throw(AssertionError("must not detect")),
    )
    assert resolve_coverage(RunOptions(cov=False), [], command="otto test").cov is False


def test_resolve_coverage_returns_a_copy_keeping_every_other_field(monkeypatch):
    """The decision is a copy: the caller's RunOptions is frozen and untouched."""
    from otto.suite.run import RunOptions, resolve_coverage

    _stub_instrumented_lab(monkeypatch)
    monkeypatch.setattr(
        "otto.config.coverage_settings.get_cov_config", lambda projects: {"hosts": ".*"}
    )
    opts = RunOptions(markers="smoke", report_title="P")
    resolved = resolve_coverage(opts, [], command="otto test")
    assert opts.cov is None
    assert resolved.cov is True
    assert (resolved.markers, resolved.cov_report, resolved.report_title) == ("smoke", False, "P")


def test_run_tests_forced_cov_with_nothing_instrumented_raises(tmp_path, monkeypatch):
    """``--cov`` against a lab with no instrumented product refuses before the
    tests run — the typed error reaches the caller (the CLI frames it)."""
    from otto.coverage.errors import CoverageNotInstrumentedError

    _use_project(monkeypatch, _stub_project(tmp_path))
    monkeypatch.setattr("pytest.main", pytest_main_returning())
    pre_clean = AsyncMock()
    monkeypatch.setattr("otto.coverage.collect.clean_coverage", pre_clean)
    _stub_instrumented_lab(monkeypatch, instrumented=False)

    with pytest.raises(CoverageNotInstrumentedError):
        run_tests(names=[_ALPHA], run_options=RunOptions(cov=True), output_dir=tmp_path)
    # Refused before any host was touched.
    pre_clean.assert_not_awaited()


def test_resolve_coverage_forced_on_refuses_a_missing_coverage_table(monkeypatch):
    """A forced ``--cov`` with no ``[coverage]`` table refuses up front.

    There is nothing to collect into, and the collection stage's own refusal
    arrives *after* the suite has run, where ``_post_run_coverage`` swallows it
    — so an explicit request must die here, naming the remedy.
    """
    from otto.config.coverage_settings import CoverageConfigError
    from otto.coverage.instrumentation import InstrumentationReport, InstrumentationRow
    from otto.suite.run import RunOptions, resolve_coverage

    monkeypatch.setattr(
        "otto.coverage.instrumentation.detect_for_lab",
        lambda projects: InstrumentationReport([InstrumentationRow("h1", "app", True)]),
    )
    monkeypatch.setattr("otto.config.coverage_settings.get_cov_config", lambda projects: {})
    with pytest.raises(CoverageConfigError) as excinfo:
        resolve_coverage(RunOptions(cov=True), [], command="otto test --cov")
    assert str(excinfo.value) == (
        "otto test --cov: coverage was requested, but "
        "no project declares [coverage]; checked: no settings file. See "
        "https://otto-sh.readthedocs.io/en/stable/setup/coverage.html#switch-coverage-on"
    )


def test_resolve_coverage_forced_on_by_a_destination_names_the_destination(monkeypatch, tmp_path):
    """A coverage destination alone forces coverage on, so the refusal names that option."""
    from otto.config.coverage_settings import CoverageConfigError
    from otto.suite.run import RunOptions, _cov_command_label, resolve_coverage

    monkeypatch.setattr("otto.config.coverage_settings.get_cov_config", lambda projects: {})
    opts = RunOptions(cov_dir=tmp_path / "cov")
    with pytest.raises(CoverageConfigError) as excinfo:
        resolve_coverage(opts, [], command=_cov_command_label(opts, "otto test"))
    assert str(excinfo.value).startswith(
        "otto test --cov-dir: coverage was requested, but no project declares [coverage]"
    )


@pytest.mark.parametrize(
    ("kwargs", "label"),
    [
        ({}, "otto test"),
        ({"cov": False}, "otto test"),
        ({"cov": True}, "otto test --cov"),
        ({"cov_dir": "cov"}, "otto test --cov-dir"),
        ({"cov": True, "cov_dir": "cov"}, "otto test --cov-dir"),
        ({"cov_report": True}, "otto test --cov-report"),
        ({"cov_report_dir": "report"}, "otto test --cov-report-dir"),
        ({"cov_tickets_json": "tickets.json"}, "otto test --cov-tickets-json"),
    ],
)
def test_the_coverage_label_names_an_option_that_was_passed(tmp_path, kwargs, label):
    """The label names the option that turned coverage on, never a ``--cov`` not passed.

    A destination alone sets ``cov``, so ``cov`` being true does not mean ``--cov`` was given.
    """
    from otto.suite.run import RunOptions, _cov_command_label

    paths = {k: tmp_path / v if isinstance(v, str) else v for k, v in kwargs.items()}
    assert _cov_command_label(RunOptions(**paths), "otto test") == label


def test_run_tests_forced_cov_without_coverage_table_refuses_before_the_run(tmp_path, monkeypatch):
    """The refusal reaches the caller before any host is touched."""
    from otto.config.coverage_settings import CoverageConfigError
    from otto.coverage.instrumentation import InstrumentationReport, InstrumentationRow

    _use_project(monkeypatch, _stub_project(tmp_path))
    monkeypatch.setattr("pytest.main", pytest_main_returning())
    pre_clean = AsyncMock()
    monkeypatch.setattr("otto.coverage.collect.clean_coverage", pre_clean)
    monkeypatch.setattr(
        "otto.coverage.instrumentation.detect_for_lab",
        lambda projects: InstrumentationReport([InstrumentationRow("h1", "app", True)]),
    )
    monkeypatch.setattr("otto.config.coverage_settings.get_cov_config", lambda projects: {})

    with pytest.raises(
        CoverageConfigError,
        match=r"^otto test --cov: coverage was requested, but no project declares",
    ):
        run_tests(names=[_ALPHA], run_options=RunOptions(cov=True), output_dir=tmp_path)
    pre_clean.assert_not_awaited()


def test_resolve_coverage_auto_with_no_coverage_table_does_not_raise(monkeypatch):
    """Auto is the sibling of the refusal above: no table, no request, no error
    — retrieval simply stays off (the instrumentation warning is logged)."""
    from otto.coverage.instrumentation import InstrumentationReport, InstrumentationRow
    from otto.suite.run import RunOptions, resolve_coverage

    monkeypatch.setattr(
        "otto.coverage.instrumentation.detect_for_lab",
        lambda projects: InstrumentationReport([InstrumentationRow("h1", "app", True)]),
    )
    monkeypatch.setattr("otto.config.coverage_settings.get_cov_config", lambda projects: {})
    assert resolve_coverage(RunOptions(), [], command="otto test").cov is False


def _raise_empty_selection(_projects):
    from otto.config.scope import EmptySelectionError

    raise EmptySelectionError("sensor", base_size=3)


def test_resolve_coverage_auto_survives_an_empty_hosts_selection(monkeypatch, caplog):
    """A ``[coverage].hosts`` selector matching nothing must not kill a plain
    ``otto test``: it is a coverage-only misconfiguration, so retrieval goes
    off with one warning naming the command."""
    from otto.suite.run import RunOptions, resolve_coverage

    monkeypatch.setattr("otto.coverage.instrumentation.detect_for_lab", _raise_empty_selection)
    monkeypatch.setattr(
        "otto.config.coverage_settings.get_cov_config", lambda projects: {"hosts": "sensor"}
    )

    with caplog.at_level("WARNING"):
        resolved = resolve_coverage(RunOptions(), [], command="otto test")

    assert resolved.cov is False
    messages = [r.getMessage() for r in caplog.records]
    assert any("otto test: coverage stays off" in m for m in messages), messages


def test_resolve_coverage_auto_warning_names_no_membership_keyword(monkeypatch, caplog):
    """No coverage call takes ``include_local``, so the warning cannot advise passing it."""
    from otto.config.scope import EmptySelectionError
    from otto.suite.run import RunOptions, resolve_coverage

    def _raise_hidden(_projects):
        raise EmptySelectionError(
            "local", base_size=4, excluded_by=["include_local"], matched_size=1
        )

    monkeypatch.setattr("otto.coverage.instrumentation.detect_for_lab", _raise_hidden)
    monkeypatch.setattr(
        "otto.config.coverage_settings.get_cov_config", lambda projects: {"hosts": "local"}
    )

    with caplog.at_level("WARNING"):
        resolved = resolve_coverage(RunOptions(), [], command="otto test")

    assert resolved.cov is False
    warned = [r.getMessage() for r in caplog.records if "coverage stays off" in r.getMessage()]
    assert len(warned) == 1
    message = warned[0]
    assert "otto test: coverage stays off" in message
    assert "coverage does not walk the built-in 'local' host" in message
    assert "include_local" not in message


def test_resolve_coverage_auto_survives_a_malformed_hosts_selector(monkeypatch, caplog):
    """The other half of the same guard: a malformed selector warns, not raises.

    Both errors carry a literal bracket (``[coverage].hosts must be a
    string``, or a user regex like ``test[123]`` quoted back by
    ``EmptySelectionError``). The record does not opt in to Rich markup, so
    every sink shows it as written: the logged arg is the error's own text, with
    no escape backslash for the reader to see.
    """
    from otto.config.coverage_settings import CoverageConfigError
    from otto.suite.run import RunOptions, resolve_coverage

    def _raise_config(_projects):
        raise CoverageConfigError("[coverage].hosts must be a string")

    monkeypatch.setattr("otto.coverage.instrumentation.detect_for_lab", _raise_config)
    monkeypatch.setattr(
        "otto.config.coverage_settings.get_cov_config", lambda projects: {"hosts": ["a"]}
    )

    with caplog.at_level("WARNING"):
        resolved = resolve_coverage(RunOptions(), [], command="otto test")

    assert resolved.cov is False
    record = caplog.records[-1]
    assert "coverage stays off" in record.getMessage()
    assert not getattr(record, "markup", False)
    assert record.args[-1] == "[coverage].hosts must be a string"


def test_resolve_coverage_auto_warning_renders_its_brackets_literally(monkeypatch):
    """Through a ``RichHandler`` built as otto's console handler is (markup off
    unless a record opts in), the ``[coverage]`` token is in the rendered output."""
    import io
    import logging as _logging

    from rich.console import Console
    from rich.highlighter import NullHighlighter
    from rich.logging import RichHandler

    from otto.config.coverage_settings import CoverageConfigError
    from otto.suite.run import RunOptions, resolve_coverage
    from otto.suite.run import logger as run_logger

    def _raise_config(_projects):
        raise CoverageConfigError("[coverage].hosts must be a string")

    monkeypatch.setattr("otto.coverage.instrumentation.detect_for_lab", _raise_config)
    monkeypatch.setattr(
        "otto.config.coverage_settings.get_cov_config", lambda projects: {"hosts": ["a"]}
    )

    buf = io.StringIO()
    handler = RichHandler(
        console=Console(file=buf, width=200, force_terminal=False),
        markup=False,
        highlighter=NullHighlighter(),
        show_time=False,
        show_path=False,
    )
    monkeypatch.setattr(run_logger, "handlers", [handler])
    monkeypatch.setattr(run_logger, "propagate", False)
    monkeypatch.setattr(run_logger, "level", _logging.WARNING)

    assert resolve_coverage(RunOptions(), [], command="otto test").cov is False

    rendered = buf.getvalue()
    assert "coverage stays off: [coverage].hosts must be a string" in rendered


def test_resolve_coverage_forced_on_refuses_an_empty_hosts_selection(monkeypatch):
    """Forced on, the same selection error is fatal — the user asked for coverage.

    Reframed as the coverage error ``NoCoverageHostsError``, chaining the
    selection error, so the message names the command.
    """
    from otto.config.scope import EmptySelectionError
    from otto.coverage.errors import NoCoverageHostsError
    from otto.suite.run import RunOptions, resolve_coverage

    monkeypatch.setattr("otto.coverage.instrumentation.detect_for_lab", _raise_empty_selection)
    monkeypatch.setattr(
        "otto.config.coverage_settings.get_cov_config", lambda projects: {"hosts": "sensor"}
    )

    with pytest.raises(NoCoverageHostsError) as excinfo:
        resolve_coverage(RunOptions(cov=True), [], command="otto test --cov")
    assert str(excinfo.value).startswith("otto test --cov: pattern 'sensor' fullmatches none")
    assert isinstance(excinfo.value.__cause__, EmptySelectionError)


def test_resolve_coverage_forced_on_names_no_membership_keyword(monkeypatch):
    """A forced ``--cov`` over a ``local``-only selector refuses in the CLI wording."""
    from otto.config.scope import EmptySelectionError
    from otto.coverage.errors import NoCoverageHostsError
    from otto.suite.run import RunOptions, resolve_coverage

    def _raise_hidden(_projects):
        raise EmptySelectionError(
            "local", base_size=4, excluded_by=["include_local"], matched_size=1
        )

    monkeypatch.setattr("otto.coverage.instrumentation.detect_for_lab", _raise_hidden)
    monkeypatch.setattr(
        "otto.config.coverage_settings.get_cov_config", lambda projects: {"hosts": "local"}
    )

    with pytest.raises(NoCoverageHostsError) as excinfo:
        resolve_coverage(RunOptions(cov=True), [], command="otto test --cov")
    text = str(excinfo.value)
    assert "coverage does not walk the built-in 'local' host" in text
    assert "include_local" not in text


# ── run_tests: --cov-report wiring ───────────────────────────────────────────


def _run_tests_report(tmp_path, monkeypatch, *, run_options, log_dir, collect=None):
    """Drive run_tests with a stubbed project and mocked coverage tail; return the report mock."""
    # No [coverage] section → legacy gcda-only report path (what these pin).
    _use_project(monkeypatch, _stub_project(tmp_path, root=log_dir, tests=[log_dir]))
    monkeypatch.setattr("pytest.main", pytest_main_returning())
    monkeypatch.setattr(
        "otto.coverage.collect.collect_coverage", collect if collect is not None else AsyncMock()
    )
    monkeypatch.setattr("otto.coverage.collect.clean_coverage", AsyncMock())
    _stub_instrumented_lab(monkeypatch)

    mock_store = MagicMock()
    mock_store.overall_pct.return_value = 50.0
    mock_store.file_count.return_value = 1
    mock_run_report = AsyncMock(return_value=mock_store)
    monkeypatch.setattr("otto.coverage.reporter.run_coverage_report", mock_run_report)

    run_tests(names=[_ALPHA], run_options=run_options, output_dir=log_dir)
    return mock_run_report


def test_run_tests_no_cov_report_means_no_call(tmp_path, monkeypatch):
    log_dir = tmp_path / "log"
    log_dir.mkdir()
    mock = _run_tests_report(
        tmp_path,
        monkeypatch,
        run_options=RunOptions(cov=True, cov_clean=False, cov_report=False),
        log_dir=log_dir,
    )
    mock.assert_not_called()


def test_run_tests_default_report_dir_under_output_dir(tmp_path, monkeypatch):
    log_dir = tmp_path / "log"
    log_dir.mkdir()
    mock = _run_tests_report(
        tmp_path,
        monkeypatch,
        run_options=RunOptions(cov=True, cov_clean=False, cov_report=True),
        log_dir=log_dir,
    )
    mock.assert_called_once()
    args = mock.call_args.args
    kwargs = mock.call_args.kwargs
    assert args[0] == [layout.cov_dir(log_dir)]
    assert kwargs["output_dir"] == layout.cov_report_dir(log_dir)
    # Directory creation is run_coverage_report's own prepare_destination
    # call; it is mocked out here, so it is proven directly in
    # tests/unit/cov/test_report_inputs.py::test_run_coverage_report_creates_a_missing_output_dir
    # instead.


def test_run_tests_explicit_report_dir_and_report_title(tmp_path, monkeypatch):
    log_dir = tmp_path / "log"
    log_dir.mkdir()
    report_dir = tmp_path / "my_report"
    report_dir.mkdir()
    mock = _run_tests_report(
        tmp_path,
        monkeypatch,
        run_options=RunOptions(
            cov=True,
            cov_clean=False,
            cov_report=True,
            cov_report_dir=report_dir,
            report_title="My App",
        ),
        log_dir=log_dir,
    )
    mock.assert_called_once()
    kwargs = mock.call_args.kwargs
    assert kwargs["output_dir"] == report_dir
    assert mock.call_args.kwargs["report_title"] == "My App"


def test_run_tests_cov_report_into_reused_dir_warns_not_raises(tmp_path, monkeypatch, caplog):
    """A library run_tests(cov_report=True) into a pre-populated report dir warns and skips.

    Regression: _post_run_coverage's report-dir emptiness check used the CLI's
    typer-raising equivalent OUTSIDE the swallow, so a library run into a
    reused output_dir raised typer.BadParameter from a public library entrypoint.
    It now proves the swallow around a DestinationError from
    run_coverage_report itself (whose own prepare_destination call is the
    gate, given the pre-populated default report dir): a collision warns and
    skips the report, matching never-fail-a-successful-run. The warning
    speaks in RunOptions field names (cov_report_dir/overwrite_cov_report_dir),
    not run_coverage_report's own (output_dir/overwrite) — _post_run_coverage
    rebuilds the DestinationError in the caller's field names before logging
    it, the same translation the CLI does for its own flags.
    """
    log_dir = tmp_path / "log"
    log_dir.mkdir()
    report_dir = layout.cov_report_dir(log_dir)
    report_dir.mkdir()
    (report_dir / "stale.html").write_text("stale from a previous run")

    # A [coverage] section: run directories need its project root, so the
    # destination gate is the only refusal left to hit.
    settings = {"coverage": {"tiers": {"system": {"kind": "e2e", "precedence": 1}}}}
    _use_project(
        monkeypatch, _stub_project(tmp_path, root=log_dir, tests=[log_dir], settings=settings)
    )
    monkeypatch.setattr("pytest.main", pytest_main_returning())
    monkeypatch.setattr("otto.coverage.collect.clean_coverage", AsyncMock())
    _stub_instrumented_lab(monkeypatch)
    # cov_report=True now forces cov=True too (construction-time rule), so the
    # fetch machinery runs; stub it out — this test's subject is the report path.
    monkeypatch.setattr("otto.coverage.collect.collect_coverage", AsyncMock())
    # run_coverage_report itself is NOT mocked: its own prepare_destination
    # call is the gate under test. CoverageReporter.run is mocked only to
    # prove it is never reached (the gate raises before it).
    mock_run = AsyncMock()
    monkeypatch.setattr("otto.coverage.reporter.CoverageReporter.run", mock_run)

    with caplog.at_level("WARNING"):
        result = run_tests(
            names=[_ALPHA],
            run_options=RunOptions(cov_clean=False, cov_report=True),
            output_dir=log_dir,
        )
    # Completed with a result — no typer exception escaped.
    assert isinstance(result, SuiteRunResult)
    assert result.passed
    # The report was skipped: the dir collision was swallowed before rendering.
    mock_run.assert_not_called()
    assert any(
        "Coverage report generation failed" in r.getMessage()
        and "cov_report_dir target" in r.getMessage()
        and "overwrite_cov_report_dir" in r.getMessage()
        for r in caplog.records
    )
    # We refused to clear — the stale artifact is preserved.
    assert (report_dir / "stale.html").exists()


def test_run_tests_cov_dir_override_used_as_report_source(tmp_path, monkeypatch):
    log_dir = tmp_path / "log"
    log_dir.mkdir()
    cov_dir = tmp_path / "custom_run"
    mock = _run_tests_report(
        tmp_path,
        monkeypatch,
        run_options=RunOptions(cov=True, cov_clean=False, cov_report=True, cov_dir=cov_dir),
        log_dir=log_dir,
    )
    mock.assert_called_once()
    args = mock.call_args.args
    assert args[0] == [cov_dir / "cov"]


def test_otto_test_cov_dir_and_cov_report_read_one_dir(tmp_path, monkeypatch):
    """``otto test --cov-dir P`` stages into ``P/cov``, the dir ``otto cov report P`` reads."""
    from typer.testing import CliRunner

    from otto.cli.cov import cov_app
    from otto.coverage.report_inputs import ReportInputs

    log_dir = tmp_path / "log"
    log_dir.mkdir()
    run_dir = tmp_path / "e2e"
    collect = AsyncMock()
    mock = _run_tests_report(
        tmp_path,
        monkeypatch,
        run_options=RunOptions(cov=True, cov_clean=False, cov_report=True, cov_dir=run_dir),
        log_dir=log_dir,
        collect=collect,
    )
    host_dir = layout.cov_dir(run_dir) / "host1"
    host_dir.mkdir(parents=True)
    (host_dir / "main.gcda").write_bytes(b"\x00")
    inputs = ReportInputs(project_root=tmp_path / "sut", tier_configs=[])
    monkeypatch.setattr("otto.coverage.report_inputs.resolve_report_inputs", lambda *a, **k: inputs)
    result = CliRunner().invoke(cov_app, ["report", str(run_dir), "--dir", str(tmp_path / "out")])

    assert collect.await_args.args[0] == run_dir / "cov"
    assert mock.call_args_list[0].args[0] == [run_dir / "cov"]
    assert mock.call_args_list[1].args[0] == [run_dir / "cov"]
    assert result.exit_code == 0, result.output


# ── run_tests / _post_run_coverage: [coverage.tickets] wiring ───────────────
#
# Task 7 wired ticket_spec only into `otto cov report`'s path (resolved via
# resolve_report_inputs); `otto test --cov-report` went through
# _post_run_coverage, which never
# called load_ticket_spec, so its store never carried ticket data no matter
# what [coverage.tickets] said — and --cov-tickets-json there would have hit
# build_ticket_export's own loud-fail. These two tests close that gap: one
# pins the settings -> run_coverage_report(inputs.ticket_spec) wiring
# (mirrors TestCovReportCollectionModel.test_ticket_spec_threaded_from_settings
# in tests/unit/cli/test_cov.py); the other proves it end to end with a real
# git commit, a real (non-mocked) run_coverage_report, and a real
# --cov-tickets-json write.


def test_run_tests_ticket_spec_threaded_from_settings(tmp_path, monkeypatch):
    """[coverage.tickets] on the project's settings must reach
    run_coverage_report's ReportInputs.ticket_spec via the otto-test path,
    exactly as it already does via otto cov report's resolve_report_inputs."""
    log_dir = tmp_path / "log"
    log_dir.mkdir()

    settings = {
        "coverage": {
            "tiers": {"system": {"kind": "e2e", "precedence": 1}},
            "tickets": {"pattern": r"[A-Z]{2,10}-[0-9]+"},
        }
    }
    _use_project(
        monkeypatch, _stub_project(tmp_path, root=log_dir, tests=[log_dir], settings=settings)
    )
    monkeypatch.setattr("pytest.main", pytest_main_returning())
    monkeypatch.setattr("otto.coverage.collect.collect_coverage", AsyncMock())
    monkeypatch.setattr("otto.coverage.collect.clean_coverage", AsyncMock())
    _stub_instrumented_lab(monkeypatch)

    mock_store = MagicMock()
    mock_store.overall_pct.return_value = 50.0
    mock_store.file_count.return_value = 1
    mock_run_report = AsyncMock(return_value=mock_store)
    monkeypatch.setattr("otto.coverage.reporter.run_coverage_report", mock_run_report)

    run_tests(
        names=[_ALPHA],
        run_options=RunOptions(cov=True, cov_clean=False, cov_report=True),
        output_dir=log_dir,
    )

    mock_run_report.assert_called_once()
    ticket_spec = mock_run_report.call_args.kwargs["inputs"].ticket_spec
    assert ticket_spec is not None
    assert ticket_spec.extract("fix PROJ-7") == ["PROJ-7"]


def test_run_tests_no_coverage_section_leaves_ticket_spec_none(tmp_path, monkeypatch):
    """A project with no [coverage] section resolves ticket_spec=None (the
    feature-absent default) rather than raising — mirrors the legacy
    gcda-only report path staying unchanged."""
    log_dir = tmp_path / "log"
    log_dir.mkdir()
    mock = _run_tests_report(
        tmp_path,
        monkeypatch,
        run_options=RunOptions(cov=True, cov_clean=False, cov_report=True),
        log_dir=log_dir,
    )
    assert mock.call_args.kwargs["inputs"].ticket_spec is None


def test_post_run_coverage_populates_ticket_data_end_to_end(tmp_path, monkeypatch):
    """A real git repository whose sole commit names PROJ-7, harvested through a
    real (non-mocked) run_coverage_report and written via --cov-tickets-json,
    must produce a tickets.json naming PROJ-7 — proving the otto-test path
    now populates ticket data, not just that a mock received a kwarg."""
    import asyncio
    import json

    from otto.coverage.capture import gcov_capture as capture_mod
    from otto.suite.run import _post_run_coverage

    sut = TmpGitRepo(tmp_path / "sut")
    project_root = sut.root
    sut.write("f.c", "int a;\nint b;\n")
    sut.commit("fix PROJ-7")

    from tests.unit.cov._unit_lab import own_files, stub_unit_tools, unit_build

    stub_unit_tools(monkeypatch, tmp_path / "stub-bin")
    own_files(monkeypatch, project_root, ["f.c"], owner="project")
    hdir = tmp_path / "unit_build"
    unit_build(hdir, project_root, ["f.c"])

    async def fake_capture(self, directory, output, toolchain=None, notes=None):
        output.write_text(f"TN:\nSF:{project_root / 'f.c'}\nDA:1,5\nend_of_record\n")
        return output

    monkeypatch.setattr(capture_mod.GcovCapture, "capture_dir", fake_capture)
    # cov_tickets_json now forces cov=True too (construction-time rule), so the
    # fetch machinery runs; stub it out — this test's subject is ticket harvesting
    # from the report path, not collection.
    monkeypatch.setattr("otto.coverage.collect.collect_coverage", AsyncMock())

    project = MagicMock()
    project.root = project_root
    project.name = "project"
    project.settings = {
        "coverage": {
            "tiers": {"unit": {"kind": "unit", "precedence": 1, "products": {"core": [str(hdir)]}}},
            "tickets": {"pattern": r"[A-Z]{2,10}-[0-9]+"},
        }
    }

    log_dir = tmp_path / "log"
    log_dir.mkdir()
    tickets_json = tmp_path / "tickets.json"

    opts = RunOptions(
        cov_clean=False,
        cov_report=True,
        cov_tickets_json=tickets_json,
        report_title="Firmware",
    )
    asyncio.run(_post_run_coverage([project], log_dir, opts, None))

    assert tickets_json.exists(), (
        "tickets.json was not written — ticket_spec never reached the store"
    )
    payload = json.loads(tickets_json.read_text())
    assert [t["id"] for t in payload["tickets"]] == ["PROJ-7"]
    assert payload["tickets"][0]["lines"]["owned"] >= 1
    assert payload["project"] == "Firmware"  # the title rides tickets.json's key "project"
    assert "report_title" not in payload


def test_post_run_coverage_warns_on_an_unresolvable_unit_toolchain(tmp_path, monkeypatch, caplog):
    """A unit tier's configured tool that is not installed is the usual report warning under
    ``otto test --cov-report``: the inline report is skipped, the run is not failed."""
    from otto.suite.run import _post_run_coverage
    from tests.unit.cov._unit_lab import own_files, stub_unit_tools, unit_build

    stub_unit_tools(monkeypatch, tmp_path / "stub-bin")
    sut = TmpGitRepo(tmp_path / "sut")
    sut.write("f.c", "int a;\n")
    sut.commit("init")
    own_files(monkeypatch, sut.root, ["f.c"], owner="project")
    hdir = tmp_path / "unit_build"
    unit_build(hdir, sut.root, ["f.c"])
    monkeypatch.setattr("otto.coverage.collect.collect_coverage", AsyncMock())

    project = MagicMock()
    project.root = sut.root
    project.name = "project"
    project.settings = {
        "coverage": {
            "tiers": {
                "unit": {
                    "kind": "unit",
                    "precedence": 1,
                    "products": {"core": [str(hdir)]},
                    "toolchain": {"coverage_tool": "no-such-reader"},
                }
            }
        }
    }
    log_dir = tmp_path / "log"
    log_dir.mkdir()

    with caplog.at_level("WARNING"):
        asyncio.run(_post_run_coverage([project], log_dir, RunOptions(cov_report=True), None))

    assert any(
        "Coverage report generation failed" in r.getMessage()
        and "coverage.tiers.unit.toolchain.coverage_tool = 'no-such-reader'" in r.getMessage()
        for r in caplog.records
    )
    assert not layout.cov_report_dir(log_dir).exists()


# ── run_tests / _post_run_coverage: overrides wiring ─────────────────────────
#
# Task 7 wired the override file into `otto cov report`'s path (resolved via
# resolve_report_inputs) and into `otto test --cov-report`'s
# _post_run_coverage — but that second wiring had
# no dedicated test, exactly the gap the [coverage.tickets] comment block
# above once described for ticket_spec. These two mirror that pair: one pins
# the settings -> run_coverage_report(inputs.overrides) wiring for a
# well-formed file; the other proves a malformed file logs a warning and
# never fails an otherwise-successful run — the entire reason
# resolve_report_inputs was placed inside _post_run_coverage's existing
# try/except swallow.


def test_run_tests_overrides_threaded_from_settings(tmp_path, monkeypatch):
    """A well-formed override file on the project's settings must reach
    run_coverage_report's ReportInputs.overrides via the otto-test path,
    exactly as it already does via otto cov report's resolve_report_inputs."""
    log_dir = tmp_path / "log"
    log_dir.mkdir()
    sut = TmpGitRepo(tmp_path / "sut")
    project_root = sut.root
    sut.write("f.c", "int a;\n")
    sha = sut.commit("fix #1")

    overrides_dir = project_root / ".otto"
    overrides_dir.mkdir()
    (overrides_dir / "coverage-overrides.toml").write_text(
        f'[[bench]]\ncommit = "{sha}"\nreason = "manual pass"\n'
    )

    settings = {
        "coverage": {
            "tiers": {
                "system": {"kind": "e2e", "precedence": 1},
                "bench": {"kind": "manual", "precedence": 2},
            },
            "tickets": {"pattern": "#(?P<n>[0-9]+)"},
        }
    }
    _use_project(
        monkeypatch, _stub_project(tmp_path, root=project_root, tests=[log_dir], settings=settings)
    )
    monkeypatch.setattr("pytest.main", pytest_main_returning())
    monkeypatch.setattr("otto.coverage.collect.collect_coverage", AsyncMock())
    monkeypatch.setattr("otto.coverage.collect.clean_coverage", AsyncMock())
    _stub_instrumented_lab(monkeypatch)

    mock_store = MagicMock()
    mock_store.overall_pct.return_value = 50.0
    mock_store.file_count.return_value = 1
    mock_run_report = AsyncMock(return_value=mock_store)
    monkeypatch.setattr("otto.coverage.reporter.run_coverage_report", mock_run_report)

    run_tests(
        names=[_ALPHA],
        run_options=RunOptions(cov=True, cov_clean=False, cov_report=True),
        output_dir=log_dir,
    )

    mock_run_report.assert_called_once()
    overrides = mock_run_report.call_args.kwargs["inputs"].overrides
    assert overrides is not None
    assert [e.key for e in overrides.asserted] == [f"commit:{sha}"]


def test_run_tests_malformed_overrides_file_warns_and_run_still_succeeds(
    tmp_path, monkeypatch, caplog
):
    """A malformed override file must not fail an otherwise-successful test
    run: load_override_config sits inside _post_run_coverage's existing
    try/except swallow (moved there specifically for this reason), so a bad
    file warns and the run still passes — the same never-fail-a-successful-
    run contract test_run_tests_cov_report_into_reused_dir_warns_not_raises
    pins for the report-dir collision case."""
    log_dir = tmp_path / "log"
    log_dir.mkdir()
    project_root = tmp_path / "sut"
    project_root.mkdir()
    overrides_dir = project_root / ".otto"
    overrides_dir.mkdir()
    (overrides_dir / "coverage-overrides.toml").write_text("not valid toml {{{")

    settings = {
        "coverage": {
            "tiers": {"bench": {"kind": "manual", "precedence": 1}},
            "tickets": {"pattern": "#(?P<n>[0-9]+)"},
        }
    }
    _use_project(
        monkeypatch, _stub_project(tmp_path, root=project_root, tests=[log_dir], settings=settings)
    )
    monkeypatch.setattr("pytest.main", pytest_main_returning())
    monkeypatch.setattr("otto.coverage.collect.collect_coverage", AsyncMock())
    monkeypatch.setattr("otto.coverage.collect.clean_coverage", AsyncMock())
    _stub_instrumented_lab(monkeypatch)
    mock_run_report = AsyncMock()
    monkeypatch.setattr("otto.coverage.reporter.run_coverage_report", mock_run_report)

    with caplog.at_level("WARNING"):
        result = run_tests(
            names=[_ALPHA],
            run_options=RunOptions(cov=True, cov_clean=False, cov_report=True),
            output_dir=log_dir,
        )

    assert isinstance(result, SuiteRunResult)
    assert result.passed
    mock_run_report.assert_not_called()
    assert any("not valid TOML" in r.getMessage() for r in caplog.records)


def test_run_tests_raises_value_error_when_nothing_matches(monkeypatch):
    """A name selection that matches nothing raises ValueError, not typer.Exit.

    No projects means no test universe to search: there is nothing to suggest,
    so run_tests() raises its "nothing to run" error (a ValueError) rather
    than a did-you-mean UnknownSelectionError, matching the library's
    no-typer contract.
    """

    patch_bootstrap(monkeypatch, [])

    with pytest.raises(ValueError, match="No tests matched"):
        run_tests(names=["test_nonexistent_zzz"])


def test_run_tests_no_match_raises_no_tests_matched_error(monkeypatch):
    """The no-match case raises the specific NoTestsMatchedError, not a bare ValueError.

    The dedicated subclass lets the CLI adapter catch *only* the no-match case,
    so an unrelated pipeline ValueError can never be misreported as "No tests
    matched the selection."
    """

    patch_bootstrap(monkeypatch, [])

    with pytest.raises(NoTestsMatchedError, match="No tests matched"):
        run_tests(names=["test_nonexistent_zzz"])


def test_run_tests_empty_options_raises(monkeypatch):
    """No names, no markers and no ``all_tests`` must refuse, not run every test.

    The CLI guards this (it refuses at parse time without a name, -m or
    --all); the library must guard it too so a bare run_tests() can never
    silently match every test in every project.
    """

    # Guard fires before any project read, but stub the root so a regression can't run pytest.
    patch_bootstrap(monkeypatch, [])

    with pytest.raises(
        ValueError, match=r"at least one test name, run_options\.markers, or all_tests=True"
    ):
        run_tests()


@pytest.mark.parametrize(
    "selection",
    [{"names": ["test_alpha"]}, {"run_options": RunOptions(markers="slow")}],
    ids=["names", "markers"],
)
def test_run_tests_all_tests_refuses_a_selection_it_would_override(monkeypatch, selection):
    """``all_tests`` runs every test, so a name or marker beside it would be ignored."""
    patch_bootstrap(monkeypatch, [])

    with pytest.raises(ValueError, match="all_tests runs every test"):
        run_tests(all_tests=True, **selection)


def test_run_tests_all_tests_runs_every_test(one_project, tmp_path):
    """``all_tests=True`` runs every collected test, in every file and class."""
    import xml.etree.ElementTree as ET

    one_project(
        files={
            "tests/test_all_a.py": "def test_one():\n    pass\n\ndef test_two():\n    pass\n",
            "tests/test_all_b.py": "class TestB:\n    def test_three(self):\n        pass\n",
        }
    )
    out = tmp_path / "out"
    out.mkdir()
    result = run_tests(all_tests=True, output_dir=out)
    assert result.passed, f"exit_code={result.exit_code}"
    junit = ET.parse(out / "junit.xml")  # noqa: S314 — written by this run's own session
    ran = {case.get("name") for case in junit.iter("testcase")}
    assert ran == {"test_one", "test_two", "test_three"}


def test_run_tests_marker_alone_raises_when_no_project_matches(monkeypatch):
    """The -m-alone path funnels through the same "nothing matched" ValueError."""

    patch_bootstrap(monkeypatch, [])

    with pytest.raises(ValueError, match="No tests matched"):
        run_tests(run_options=RunOptions(markers="not-a-real-marker"))


def test_run_tests_typo_raises_unknown_selection_error(one_project, tmp_path):
    """A typo against a real test universe raises the library's own exception.

    UnknownSelectionError (never typer.BadParameter — the library speaks
    library exceptions) propagates from run_tests, carrying the did-you-mean
    message and the param_hint the CLI adapter needs to reconstruct an
    identical typer.BadParameter.
    """
    from otto.suite.selection import UnknownSelectionError

    one_project(files={"tests/test_t.py": "def test_alpha():\n    pass\n"})

    with pytest.raises(UnknownSelectionError, match="did you mean: test_alpha") as excinfo:
        run_tests(names=["test_alpah"], output_dir=tmp_path / "out")
    assert excinfo.value.param_hint == "NAMES"


def test_run_tests_returns_result_single_project(tmp_path, monkeypatch):
    """A single project runs one pytest session and returns its junit path."""
    _use_project(monkeypatch, _stub_project(tmp_path))
    monkeypatch.setattr("pytest.main", pytest_main_returning())

    result = run_tests(names=[_ALPHA], output_dir=tmp_path)
    assert isinstance(result, SuiteRunResult)
    assert result.exit_code == 0
    assert result.junit_paths == [tmp_path / "junit.xml"]


def _captured_layouts(monkeypatch: pytest.MonkeyPatch) -> list:
    """Stub ``pytest.main`` to return OK; record each running session's fixtures-plugin layout.

    ``plugins`` is a keyword pytest.main receives from ``_run_pytest_session`` --
    one ``OttoFixturesPlugin`` per session -- so its ``_layout`` is exactly what
    that session's ``module_dir``/``test_dir`` fixtures will resolve against:
    ``.root`` for where artifacts land, ``.test_roots`` for the directories a
    module's path is mirrored from. A ``--collect-only`` session runs no
    test and is left out. The stub's sessions record no file: several cold
    projects asked for a name would each be collected first, and find none.
    Returns the list the stub appends to, in call order.
    """
    from otto.suite.pytest_plugin import OttoFixturesPlugin

    layouts: list = []

    def _fake_main(args: list[str], plugins: tuple = (), **kwargs: object) -> object:
        del kwargs
        collected(plugins)
        if "--collect-only" not in args:
            layouts.extend(p._layout for p in plugins if isinstance(p, OttoFixturesPlugin))
        return pytest.ExitCode.OK

    monkeypatch.setattr("pytest.main", _fake_main)
    return layouts


def test_run_tests_multi_project_junit_fan_out(tmp_path, monkeypatch):
    """Two searched projects fan the default junit name out to junit_<project>.xml each, and each
    session's ArtifactLayout root gets the project layer (spec §5.3) and mirrors module paths
    from THAT project's own test roots, never the other project's."""

    projects = [
        _stub_project(
            tmp_path,
            name=name,
            root=tmp_path / name,
            tests=[tmp_path / name / "tests", tmp_path / name / "more_tests"],
        )
        for name in ("projectA", "projectB")
    ]
    patch_bootstrap(monkeypatch, projects)
    layouts = _captured_layouts(monkeypatch)

    # A marker run: each project's one session, with no collection before it.
    result = run_tests(run_options=RunOptions(markers="smoke"), output_dir=tmp_path)
    assert result.exit_code == 0
    assert result.junit_paths == [
        tmp_path / "junit_projectA.xml",
        tmp_path / "junit_projectB.xml",
    ]
    assert [layout.root for layout in layouts] == [tmp_path / "projectA", tmp_path / "projectB"]
    assert [layout.test_roots for layout in layouts] == [
        [tmp_path / "projectA" / "tests", tmp_path / "projectA" / "more_tests"],
        [tmp_path / "projectB" / "tests", tmp_path / "projectB" / "more_tests"],
    ]


def test_a_directory_at_one_projects_fanned_out_results_is_refused_before_any_session(
    tmp_path, monkeypatch
):
    """``--results out/r.xml`` over two projects writes ``r_projectA.xml`` and
    ``r_projectB.xml``. The preflight checks only ``r.xml``, so a directory at
    ``r_projectB.xml`` must be refused before projectA's session runs, not
    after it, when the rename onto it crashes (#1661)."""
    projects = [
        _stub_project(tmp_path, name=name, root=tmp_path / name, tests=[tmp_path / name / "tests"])
        for name in ("projectA", "projectB")
    ]
    patch_bootstrap(monkeypatch, projects)
    layouts = _captured_layouts(monkeypatch)
    (tmp_path / "out" / "r_projectB.xml").mkdir(parents=True)

    with pytest.raises(ValueError, match=r"r_projectB\.xml is a directory"):
        run_tests(
            run_options=RunOptions(markers="smoke", results=str(tmp_path / "out" / "r.xml")),
            output_dir=tmp_path,
        )
    assert layouts == [], "no session may run before the refusal"


def test_a_directory_at_the_unsuffixed_results_does_not_refuse_a_multi_project_run(
    tmp_path, monkeypatch
):
    """Over two projects only ``r_<project>.xml`` is written, so a directory
    at ``r.xml`` itself refuses nothing, and each session writes its own file (#1661)."""
    projects = [
        _stub_project(tmp_path, name=name, root=tmp_path / name, tests=[tmp_path / name / "tests"])
        for name in ("projectA", "projectB")
    ]
    patch_bootstrap(monkeypatch, projects)
    _captured_layouts(monkeypatch)
    (tmp_path / "out" / "r.xml").mkdir(parents=True)

    result = run_tests(
        run_options=RunOptions(markers="smoke", results=str(tmp_path / "out" / "r.xml")),
        output_dir=tmp_path,
    )
    assert result.exit_code == 0
    assert result.junit_paths == [
        tmp_path / "out" / "r_projectA.xml",
        tmp_path / "out" / "r_projectB.xml",
    ]


def test_a_refused_multi_project_results_clears_no_overwrite_destination(tmp_path, monkeypatch):
    """The fanned-out ``results`` files are checked before ``prepare_run``
    clears an ``overwrite_cov_dir``/``overwrite_cov_report_dir`` destination,
    so a refused run leaves both as they were (#1661)."""
    projects = [
        _stub_project(tmp_path, name=name, root=tmp_path / name, tests=[tmp_path / name / "tests"])
        for name in ("projectA", "projectB")
    ]
    patch_bootstrap(monkeypatch, projects)
    layouts = _captured_layouts(monkeypatch)
    (tmp_path / "out" / "r_projectB.xml").mkdir(parents=True)
    cov_dir, report_dir = tmp_path / "covrun", tmp_path / "report"
    (cov_dir / "cov").mkdir(parents=True)
    (cov_dir / "cov" / "stale").write_text("x")
    report_dir.mkdir()
    (report_dir / "stale").write_text("x")

    with pytest.raises(ResultsPathError, match=r"r_projectB\.xml is a directory"):
        run_tests(
            run_options=RunOptions(
                markers="smoke",
                results=str(tmp_path / "out" / "r.xml"),
                cov_dir=cov_dir,
                overwrite_cov_dir=True,
                cov_report_dir=report_dir,
                overwrite_cov_report_dir=True,
            ),
            output_dir=tmp_path,
        )
    assert layouts == []
    assert (cov_dir / "cov" / "stale").read_text() == "x"
    assert (report_dir / "stale").read_text() == "x"


def test_a_failure_in_one_project_is_not_hidden_by_another_projects_unstable_run(
    tmp_path, monkeypatch
):
    """#1058: unstable is 3 and a failure is 1, so a max over per-project codes said "unstable"."""
    projects = [
        _stub_project(tmp_path, name=name, root=tmp_path / name, tests=[tmp_path / name / "tests"])
        for name in ("projectA", "projectB")
    ]
    patch_bootstrap(monkeypatch, projects)
    codes = iter([pytest.ExitCode.TESTS_FAILED, pytest.ExitCode.OK])
    verdicts = iter([False, True])

    def fake_main(args, plugins=(), **_kw):
        collected(plugins)
        return next(codes)

    monkeypatch.setattr("pytest.main", fake_main)
    monkeypatch.setattr("otto.suite.run._print_stability_report", lambda *a, **k: next(verdicts))

    result = run_tests(run_options=RunOptions(markers="smoke", iterations=2), output_dir=tmp_path)

    assert result.stability_unstable
    assert result.exit_code == 1


def test_run_tests_single_project_layout_keeps_the_plain_output_dir(tmp_path, monkeypatch):
    """A run searching only ONE project keeps the shorter layout: no project layer."""
    _use_project(monkeypatch, _stub_project(tmp_path))
    layouts = _captured_layouts(monkeypatch)

    result = run_tests(names=[_ALPHA], output_dir=tmp_path)
    assert result.exit_code == 0
    assert [layout.root for layout in layouts] == [tmp_path]


def test_run_tests_a_project_with_no_test_directory_is_not_searched(tmp_path, monkeypatch):
    """Only a project with a test directory on disk counts toward the project layer.

    No other project gets a session.
    """

    searched = _stub_project(
        tmp_path,
        name="projectA",
        root=tmp_path / "projectA",
        tests=[tmp_path / "projectA" / "tests"],
    )
    bare = _stub_project(tmp_path, name="projectB", root=tmp_path / "projectB", tests=[])
    bare.tests = [tmp_path / "projectB" / "tests"]
    patch_bootstrap(monkeypatch, [searched, bare])
    layouts = _captured_layouts(monkeypatch)

    result = run_tests(names=[_ALPHA], output_dir=tmp_path)
    assert result.junit_paths == [tmp_path / "junit.xml"]
    assert [layout.root for layout in layouts] == [tmp_path]


# ── run_tests: context installation for library callers ─────────────────────
#
# Otto's own ctx fixture calls get_context() (module_dir/test_dir read their
# ArtifactLayout from the session's plugins instead); only the CLI preamble
# ever installs an OttoContext, so run_tests installs one for a library caller
# that has none. The first three tests run a REAL inner session over a
# generated project, through run_tests itself.

_PROBE = """\
def test_marker(test_dir):
    # test_dir comes from the session's ArtifactLayout
    (test_dir / "marker.txt").write_text("ok")
"""


def test_run_tests_installs_minimal_context_when_none_active(one_project, tmp_path):
    """The documented library path works with NO active context (the CLI-preamble gap).

    run_tests must install a minimal lab-less OttoContext for the session so
    otto's own get_context()-backed fixtures work, and restore the prior
    (no-context) state afterwards.
    """
    one_project(files={"tests/test_ctx_probe_a.py": _PROBE})
    out = tmp_path / "out"
    out.mkdir()
    with cleared_run_state():  # hermetic: guarantee the no-context precondition
        result = run_tests(names=["test_marker"], output_dir=out)
        assert result.passed, f"exit_code={result.exit_code}"
        assert (out / "junit.xml").exists()
        # The per-test dir was created under output_dir via the run's
        # ArtifactLayout (module_dir = <output_dir>/<module stem>).
        assert (out / "test_ctx_probe_a" / "test_marker" / "marker.txt").exists()
        # The temporary context, its policy and its resolver never leak out.
        assert installed_run_state() == [None, None, None]


def test_run_tests_sets_and_restores_output_dir_on_active_context(one_project, tmp_path):
    """An active context with output_dir=None gets log_dir for the session, then restored."""
    from otto.context import OttoContext, reset_context, set_context
    from otto.labs.loader import Lab

    one_project(files={"tests/test_ctx_probe_b.py": _PROBE})
    out = tmp_path / "out"
    out.mkdir()
    ctx = OttoContext(lab=Lab(name="test"))
    assert ctx.output_dir is None
    token = set_context(ctx)
    try:
        result = run_tests(names=["test_marker"], output_dir=out)
        assert result.passed, f"exit_code={result.exit_code}"
        assert list(out.rglob("marker.txt")), f"no per-test marker under {out}"
        # The session-scoped assignment is rolled back afterwards.
        assert ctx.output_dir is None
    finally:
        reset_context(token)


def test_run_tests_leaves_active_context_output_dir_untouched(one_project, tmp_path):
    """A context that already has an output_dir is never mutated by run_tests."""
    from otto.context import OttoContext, reset_context, set_context
    from otto.invocation import RunPolicy
    from otto.labs.loader import Lab

    one_project(files={"tests/test_ctx_probe_c.py": _PROBE})
    ctx_dir = tmp_path / "ctx_dir"
    ctx_dir.mkdir()
    out = tmp_path / "out"
    out.mkdir()
    ctx = OttoContext(lab=Lab(name="test"), policy=RunPolicy(output_dir=ctx_dir))
    token = set_context(ctx)
    try:
        result = run_tests(names=["test_marker"], output_dir=out)
        assert result.passed, f"exit_code={result.exit_code}"
        # junit and the artifact layout honor the explicit output_dir; the
        # context's own output_dir is left exactly as the caller set it.
        assert (out / "junit.xml").exists()
        assert ctx.output_dir == ctx_dir
    finally:
        reset_context(token)


def test_run_tests_installs_and_restores_minimal_context(tmp_path, monkeypatch):
    """The installed context is the LIBRARY_LAB_NAME sentinel lab, pointed at the output dir."""
    from otto.run_context import LIBRARY_LAB_NAME, try_get_context

    _use_project(monkeypatch, _stub_project(tmp_path))
    captured: dict = {}

    def fake_main(_args, plugins=(), **_kw):
        collected(plugins)
        ctx = try_get_context()
        captured["lab_name"] = ctx.lab.name if ctx is not None else None
        captured["output_dir"] = ctx.output_dir if ctx is not None else None
        return pytest.ExitCode.OK

    monkeypatch.setattr("pytest.main", fake_main)

    with cleared_run_state():  # hermetic: guarantee the no-context precondition
        result = run_tests(names=[_ALPHA], output_dir=tmp_path)
        assert result.passed, f"exit_code={result.exit_code}"
        # A context WAS installed for the duration of the session...
        assert captured["lab_name"] == LIBRARY_LAB_NAME
        assert captured["output_dir"] == tmp_path
        # ...and torn down afterwards, with its policy and its resolver.
        assert installed_run_state() == [None, None, None]


@pytest.mark.parametrize("session_raises", [False, True], ids=["returns", "raises"])
def test_run_tests_restores_the_callers_verb_binding(tmp_path, monkeypatch, session_raises):
    """``run_tests`` binds ``test`` on the caller's active context for the run only.

    An enclosing ``otto run`` bound ``run``; after ``run_tests`` returns -- or
    raises out of its session -- the context still answers for ``run``: the
    same verb, the same built instances, the same parsed flags.
    """
    from otto import options
    from otto.context import OttoContext, reset_context, set_context
    from otto.labs.loader import Lab
    from otto.params import register_options

    @options
    class RunOpts:
        lab_env: str = "staging"

    @options
    class FirmwareOpts:
        fw: str = "latest"

    register_options(RunOpts, verbs=["run"])
    register_options(FirmwareOpts, verbs=["test"])
    project = _stub_project(tmp_path)
    seen: list = []

    def fake_main(_args, plugins=(), **_kwargs):
        from otto.context import get_context

        collected(plugins)
        seen.append(get_context().options(FirmwareOpts))
        if session_raises:
            raise RuntimeError("session blew up")
        return pytest.ExitCode.OK

    monkeypatch.setattr("pytest.main", fake_main)

    ctx = OttoContext(lab=Lab(name="test"), bootstrap=fake_bootstrap_result([project]))
    ctx.bind_verb_options(verb="run", kwargs={"lab_env": "prod"})
    before = ctx.options(RunOpts)
    token = set_context(ctx)
    try:
        if session_raises:
            with pytest.raises(RuntimeError, match="session blew up"):
                run_tests(
                    names=["test_alpha"], options=[FirmwareOpts(fw="2.1")], output_dir=tmp_path
                )
        else:
            run_tests(names=["test_alpha"], options=[FirmwareOpts(fw="2.1")], output_dir=tmp_path)
    finally:
        reset_context(token)
    # The run itself saw the test verb's options...
    assert [o.fw for o in seen] == ["2.1"]
    # ...and the caller gets its own binding back, untouched.
    assert ctx.verb == "run"
    assert ctx.options(RunOpts) is before
    assert ctx.verb_option_source().build(RunOpts).lab_env == "prod"


# ── _session_context hardening: restore on exception ─────────────────────────
#
# _run_pytest_session raising mid-session must not leak the temporary state
# _session_context installs — the finally in each branch must still run.


def _raising_session(monkeypatch) -> None:
    def _raise(*_a, **_k):
        raise RuntimeError("boom")

    monkeypatch.setattr("otto.suite.run._run_pytest_session", _raise)


def test_run_tests_restores_no_context_state_on_exception(tmp_path, monkeypatch):
    """No-active-context branch: an exception mid-session still resets what
    the session installed, leaving no context, policy or resolver behind."""
    _use_project(monkeypatch, _stub_project(tmp_path))
    _raising_session(monkeypatch)
    with cleared_run_state():  # hermetic: guarantee the no-context precondition
        with pytest.raises(RuntimeError, match="boom"):
            run_tests(names=[_ALPHA], output_dir=tmp_path)
        assert installed_run_state() == [None, None, None]


def test_run_tests_restores_prior_output_dir_on_exception(tmp_path, monkeypatch):
    """Active-context-with-no-output_dir branch: an exception mid-session still
    rolls back the session-scoped output_dir assignment to its prior value."""
    from otto.context import OttoContext, reset_context, set_context
    from otto.labs.loader import Lab

    project = _stub_project(tmp_path)
    _raising_session(monkeypatch)
    ctx = OttoContext(lab=Lab(name="test"), bootstrap=fake_bootstrap_result([project]))
    assert ctx.output_dir is None
    token = set_context(ctx)
    try:
        with pytest.raises(RuntimeError, match="boom"):
            run_tests(names=[_ALPHA], output_dir=tmp_path)
        assert ctx.output_dir is None
    finally:
        reset_context(token)


# ── run_tests: cov_dir empty/overwrite guard ─────────────────────────────────


def test_run_tests_nonempty_cov_dir_without_overwrite_raises(tmp_path, monkeypatch):
    """A non-empty ``cov_dir`` without ``overwrite_cov_dir`` raises before any
    host I/O — the same guard the CLI's ``--cov-dir``/``--overwrite-cov-dir``
    pair already enforces, applied to a library caller that hands
    ``RunOptions.cov_dir`` straight to ``run_tests``."""
    log_dir = tmp_path / "log"
    log_dir.mkdir()
    cov_dir = tmp_path / "cov_dir"
    (cov_dir / "cov").mkdir(parents=True)
    (cov_dir / "cov" / "stale.txt").write_text("stale")

    _use_project(monkeypatch, _stub_project(tmp_path))
    monkeypatch.setattr("pytest.main", pytest_main_returning())
    clean_mock = AsyncMock()
    monkeypatch.setattr("otto.coverage.collect.clean_coverage", clean_mock)
    _stub_instrumented_lab(monkeypatch)

    with pytest.raises(DestinationError, match="cov_dir target"):
        run_tests(
            names=[_ALPHA], run_options=RunOptions(cov=True, cov_dir=cov_dir), output_dir=log_dir
        )
    # Failed before the pre-run remote clean ever ran, and the stale contents
    # were never touched.
    clean_mock.assert_not_awaited()
    assert (cov_dir / "cov" / "stale.txt").exists()


def test_run_tests_refuses_a_bad_report_dir_before_the_instrumentation_scan(tmp_path, monkeypatch):
    """``prepare_run``'s check-only call runs ahead of ``resolve_coverage``: a bad
    ``cov_report_dir`` must fail before the instrumentation scan, not after it.

    The project double is given a real ``[coverage]`` table so ``resolve_coverage``
    would genuinely reach ``detect_for_lab`` next (rather than refusing earlier
    on its own "no [coverage] table" guard) — otherwise the scan mock would be
    unreachable for a reason that has nothing to do with preflight ordering,
    and ``scan.assert_not_called()`` could never fail even if the order regressed.
    """
    log_dir = tmp_path / "log"
    log_dir.mkdir()
    report_dir = tmp_path / "report"
    report_dir.mkdir()
    (report_dir / "stale.html").write_text("stale")
    _use_project(
        monkeypatch,
        _stub_project(
            tmp_path,
            settings={"coverage": {"tiers": {"system": {"kind": "e2e", "precedence": 1}}}},
        ),
    )
    scan = MagicMock(side_effect=AssertionError("the scan must not run"))
    monkeypatch.setattr("otto.coverage.instrumentation.detect_for_lab", scan)
    with pytest.raises(DestinationError, match="cov_report_dir target"):
        run_tests(
            names=["test_x"], run_options=RunOptions(cov_report_dir=report_dir), output_dir=log_dir
        )
    scan.assert_not_called()


def test_run_tests_overwrite_cov_dir_true_clears_and_proceeds(tmp_path, monkeypatch):
    """``overwrite_cov_dir=True`` clears a non-empty ``cov_dir`` and the run proceeds."""
    log_dir = tmp_path / "log"
    log_dir.mkdir()
    cov_dir = tmp_path / "cov_dir"
    (cov_dir / "cov").mkdir(parents=True)
    (cov_dir / "cov" / "stale.txt").write_text("stale")
    (cov_dir / "stale.txt").write_text("stale")

    _use_project(monkeypatch, _stub_project(tmp_path))
    monkeypatch.setattr("pytest.main", pytest_main_returning())
    monkeypatch.setattr("otto.coverage.collect.clean_coverage", AsyncMock())
    _stub_instrumented_lab(monkeypatch)
    monkeypatch.setattr("otto.coverage.collect.collect_coverage", AsyncMock())

    result = run_tests(
        names=[_ALPHA],
        run_options=RunOptions(cov=True, cov_dir=cov_dir, cov_clean=False, overwrite_cov_dir=True),
        output_dir=log_dir,
    )
    assert result.passed
    assert not (cov_dir / "cov" / "stale.txt").exists()
    assert (cov_dir / "stale.txt").read_text() == "stale"


def test_run_tests_a_refused_coverage_run_leaves_an_overwrite_dir_untouched(tmp_path, monkeypatch):
    """``overwrite_cov_dir`` clears only once coverage is decided on.

    A destination forces coverage, so ``resolve_coverage`` either keeps it on
    or refuses; here it refuses (no ``[coverage]`` table). The destination
    the user asked to overwrite must still hold its contents: the preflight
    before the decision only checks, and the clear comes after it. Proven red
    by moving the clearing ``prepare_run(opts)`` back ahead of
    ``resolve_coverage``: ``stale.txt`` is gone.
    """
    from otto.config.coverage_settings import CoverageConfigError

    log_dir = tmp_path / "log"
    log_dir.mkdir()
    cov_dir = tmp_path / "cov_dir"
    (cov_dir / "cov").mkdir(parents=True)
    (cov_dir / "cov" / "stale.txt").write_text("stale")
    _use_project(monkeypatch, _stub_project(tmp_path))
    monkeypatch.setattr("pytest.main", pytest_main_returning())
    monkeypatch.setattr("otto.config.coverage_settings.get_cov_config", lambda projects: {})

    with pytest.raises(
        CoverageConfigError,
        match=r"^otto test --cov-dir: coverage was requested, but no project declares",
    ):
        run_tests(
            names=[_ALPHA],
            run_options=RunOptions(cov_dir=cov_dir, overwrite_cov_dir=True),
            output_dir=log_dir,
        )
    assert (cov_dir / "cov" / "stale.txt").read_text() == "stale"


# ── run_tests / _pre_run_cov_clean, _post_run_coverage: a failed clear fails the run ──
#
# Chris's ruling: ANY inability to clear coverage counters is a failure, never
# a warning — including the clean after collection in an otherwise-passing
# ``otto test --cov`` run. The pre-run clean's failure is raised from inside
# ``_Sessions._before_tests``, a real pytest hook (``pytest_runtestloop``) a
# stubbed ``pytest.main`` never fires, so that one test below runs a real
# nested session (``one_project`` + ``real_shell_bytecode``) rather than this
# file's usual ``pytest_main_returning()`` stub.


def test_a_failed_pre_clean_stops_the_run_before_any_test(
    tmp_path, monkeypatch, one_project, real_shell_bytecode
):
    """A failed pre-run clean raises before any test, naming the host and product.

    A stubbed ``pytest.main`` (this file's usual harness) never calls
    ``OttoPlugin.pytest_runtestloop``, so ``_before_tests`` — and the pre-clean
    it drives — would never run under it; this test runs a real nested session
    instead, over a project whose one test writes a marker file if it runs.
    """
    from otto.coverage.errors import CoverageCleanError
    from otto.coverage.instrumentation import InstrumentationReport, InstrumentationRow
    from otto.coverage.reports import CleanReport
    from otto.result import Result
    from otto.utils import Status

    marker = tmp_path / "ran.marker"
    one_project(
        files={
            "tests/test_a.py": (
                "import pathlib\n\n\n"
                f"def {_ALPHA}():\n"
                f"    pathlib.Path({str(marker)!r}).write_text('ran')\n"
            )
        }
    )
    monkeypatch.setattr(
        "otto.coverage.instrumentation.detect_for_lab",
        lambda projects: InstrumentationReport([InstrumentationRow("h1", "app", True)]),
    )
    monkeypatch.setattr(
        "otto.config.coverage_settings.get_cov_config", lambda projects: {"hosts": ".*"}
    )
    bad = CleanReport(hosts={"t1": {"app": Result(status=Status.Error, msg="denied")}})
    monkeypatch.setattr("otto.coverage.collect.clean_coverage", AsyncMock(return_value=bad))

    with pytest.raises(CoverageCleanError, match="t1/app: denied"):
        run_tests(
            names=[_ALPHA],
            run_options=RunOptions(cov=True, cov_clean=True),
            output_dir=tmp_path / "out",
        )
    # The session stopped inside _before_tests, before any test body ran.
    assert not marker.exists()


def test_a_failed_clean_after_collection_fails_a_passing_run(tmp_path, monkeypatch):
    """A failed clean after collection fails an otherwise-passing run.

    Collection itself succeeded — the captures are already written — but
    clearing after collection is never best-effort: stale counters would mix
    into the next run's coverage, so a failed post-collection clean alone
    must still fail the run.
    """
    from otto.coverage.capture.produce import ProduceResult
    from otto.coverage.collect import CollectResult
    from otto.coverage.errors import CoverageCleanError
    from otto.coverage.reports import CleanReport
    from otto.result import Result
    from otto.utils import Status

    log_dir = tmp_path / "log"
    log_dir.mkdir()
    _use_project(monkeypatch, _stub_project(tmp_path))
    monkeypatch.setattr("pytest.main", pytest_main_returning())
    _stub_instrumented_lab(monkeypatch)
    bad = CleanReport(hosts={"t1": {"app": Result(status=Status.Error, msg="denied")}})
    collected_result = CollectResult(
        cov_dir=layout.cov_dir(log_dir), product_dirs={}, produce=ProduceResult([]), clean=bad
    )
    monkeypatch.setattr(
        "otto.coverage.collect.collect_coverage", AsyncMock(return_value=collected_result)
    )

    with pytest.raises(CoverageCleanError, match="t1/app: denied"):
        run_tests(
            names=[_ALPHA], run_options=RunOptions(cov=True, cov_clean=False), output_dir=log_dir
        )


def test_a_failed_clean_after_collection_still_writes_the_inline_report(tmp_path, monkeypatch):
    """``--cov --cov-report`` with a failed post-collection clean: report first, then fail.

    The captures are written and the report is best-effort by policy, so the
    clean's failure is held until the report block has run; the run still
    fails with the clean's error.
    """
    from otto.coverage.capture.produce import ProduceResult
    from otto.coverage.collect import CollectResult
    from otto.coverage.errors import CoverageCleanError
    from otto.coverage.reports import CleanReport
    from otto.result import Result
    from otto.utils import Status

    log_dir = tmp_path / "log"
    log_dir.mkdir()
    _use_project(monkeypatch, _stub_project(tmp_path, root=log_dir, tests=[log_dir]))
    monkeypatch.setattr("pytest.main", pytest_main_returning())
    _stub_instrumented_lab(monkeypatch)
    bad = CleanReport(hosts={"t1": {"app": Result(status=Status.Error, msg="denied")}})
    collected_result = CollectResult(
        cov_dir=layout.cov_dir(log_dir), product_dirs={}, produce=ProduceResult([]), clean=bad
    )
    monkeypatch.setattr(
        "otto.coverage.collect.collect_coverage", AsyncMock(return_value=collected_result)
    )
    mock_store = MagicMock()
    mock_store.overall_pct.return_value = 50.0
    mock_store.file_count.return_value = 1
    mock_run_report = AsyncMock(return_value=mock_store)
    monkeypatch.setattr("otto.coverage.reporter.run_coverage_report", mock_run_report)

    with pytest.raises(CoverageCleanError, match="t1/app: denied"):
        run_tests(
            names=[_ALPHA],
            run_options=RunOptions(cov=True, cov_clean=False, cov_report=True),
            output_dir=log_dir,
        )
    mock_run_report.assert_awaited_once()
    assert mock_run_report.call_args.args[0] == [layout.cov_dir(log_dir)]


def test_a_successful_clean_after_collection_logs_one_summary_line(tmp_path, monkeypatch, caplog):
    """The run log keeps an audit trail of the clean: one INFO line, counted from the report."""
    from otto.coverage.capture.produce import ProduceResult
    from otto.coverage.collect import CollectResult
    from otto.coverage.reports import CleanReport
    from otto.result import Result
    from otto.utils import Status

    log_dir = tmp_path / "log"
    log_dir.mkdir()
    _use_project(monkeypatch, _stub_project(tmp_path))
    monkeypatch.setattr("pytest.main", pytest_main_returning())
    _stub_instrumented_lab(monkeypatch)
    ok = Result(status=Status.Success)
    good = CleanReport(hosts={"t1": {"app": ok, "lib": ok}, "t2": {"app": ok}})
    collected_result = CollectResult(
        cov_dir=layout.cov_dir(log_dir), product_dirs={}, produce=ProduceResult([]), clean=good
    )
    monkeypatch.setattr(
        "otto.coverage.collect.collect_coverage", AsyncMock(return_value=collected_result)
    )

    with caplog.at_level("INFO", logger="otto.suite.run"):
        result = run_tests(
            names=[_ALPHA], run_options=RunOptions(cov=True, cov_clean=False), output_dir=log_dir
        )
    assert result.passed
    summaries = [r.getMessage() for r in caplog.records if "counters cleared" in r.getMessage()]
    assert summaries == [
        "coverage counters cleared after collection on 3 product(s) across 2 host(s)"
    ]


def test_capture_failure_and_clean_failure_both_surface(tmp_path, monkeypatch, caplog):
    """One product fails capture and the clean of the other fails: both surface.

    The capture failure is warned about, one line for the product (the run
    stays green over it), and the clean the collection ran before re-raising
    it is enforced exactly as on success: the run fails with its error.
    """
    from otto.coverage.capture.produce import ProduceResult, ProductCapture
    from otto.coverage.errors import CoverageCaptureError, CoverageCleanError
    from otto.coverage.reports import CleanReport
    from otto.coverage.tree import ProductKey
    from otto.result import Result
    from otto.utils import Status

    log_dir = tmp_path / "log"
    log_dir.mkdir()
    _use_project(monkeypatch, _stub_project(tmp_path))
    monkeypatch.setattr("pytest.main", pytest_main_returning())
    _stub_instrumented_lab(monkeypatch)
    outcome = ProduceResult(
        [
            ProductCapture(ProductKey("t1", "app"), log_dir / "cov/t1/app/capture.json", None),
            ProductCapture(ProductKey("t1", "lib"), None, "gcov capture failed: boom"),
        ]
    )
    bad = CleanReport(hosts={"t1": {"app": Result(status=Status.Error, msg="denied")}})
    monkeypatch.setattr(
        "otto.coverage.collect.collect_coverage",
        AsyncMock(side_effect=CoverageCaptureError(outcome, clean=bad)),
    )

    with caplog.at_level("WARNING"), pytest.raises(CoverageCleanError, match="t1/app: denied"):
        run_tests(
            names=[_ALPHA], run_options=RunOptions(cov=True, cov_clean=False), output_dir=log_dir
        )
    warned = [r.getMessage() for r in caplog.records if "Coverage not collected" in r.getMessage()]
    assert warned == [
        "Coverage not collected: t1/lib: failed to capture: gcov capture failed: boom"
    ]


def test_a_collection_failure_after_a_passing_run_still_only_warns(tmp_path, monkeypatch, caplog):
    """A coverage-collection failure still only warns — never-fail-a-successful-run.

    Distinguishes the two outcomes outside the collection's own try/except: a
    collection failure (caught inside it) leaves ``result`` ``None`` and stays
    swallowed exactly as before; only a failed *clean* after a successful
    collection (the sibling test above) fails the run.
    """
    log_dir = tmp_path / "log"
    log_dir.mkdir()
    _use_project(monkeypatch, _stub_project(tmp_path))
    monkeypatch.setattr("pytest.main", pytest_main_returning())
    _stub_instrumented_lab(monkeypatch)
    monkeypatch.setattr(
        "otto.coverage.collect.collect_coverage", AsyncMock(side_effect=ValueError("no .gcda"))
    )

    with caplog.at_level("WARNING"):
        result = run_tests(
            names=[_ALPHA], run_options=RunOptions(cov=True, cov_clean=False), output_dir=log_dir
        )
    assert result.passed
    assert any("no .gcda" in r.getMessage() for r in caplog.records)


def test_a_post_run_empty_selection_warning_names_no_membership_keyword(
    tmp_path, monkeypatch, caplog
):
    """The post-run collection's warning uses the CLI wording for a flag-emptied selection."""
    from otto.config.scope import EmptySelectionError

    log_dir = tmp_path / "log"
    log_dir.mkdir()
    _use_project(monkeypatch, _stub_project(tmp_path))
    monkeypatch.setattr("pytest.main", pytest_main_returning())
    _stub_instrumented_lab(monkeypatch)
    error = EmptySelectionError("local", base_size=4, excluded_by=["include_local"], matched_size=1)
    monkeypatch.setattr("otto.coverage.collect.collect_coverage", AsyncMock(side_effect=error))

    with caplog.at_level("WARNING"):
        result = run_tests(
            names=[_ALPHA], run_options=RunOptions(cov=True, cov_clean=False), output_dir=log_dir
        )
    assert result.passed
    warned = [
        r.getMessage() for r in caplog.records if "Coverage collection failed" in r.getMessage()
    ]
    assert len(warned) == 1
    assert "coverage does not walk the built-in 'local' host" in warned[0]
    assert "include_local" not in warned[0]


def test_run_tests_abandons_hosts_left_on_the_inner_sessions_closed_loops(tmp_path, monkeypatch):
    """A host that connected on one of pytest's loops, which then closed unswept,
    holds state no loop can drive. After the session run_tests drops it
    (``abandon_closed_loops``) and never attempts a cross-loop close."""
    from otto.context import OttoContext, reset_context, set_context
    from otto.labs.loader import Lab
    from tests._fixtures.registry import DuckHost

    project = _stub_project(tmp_path)
    host = DuckHost("bed1")

    def fake_pytest_main(args, plugins=(), **_kw):
        collected(plugins)
        # A test connects the host on pytest's loop, which closes with nobody sweeping it.
        loop = asyncio.new_event_loop()
        host.claim(loop)
        loop.close()
        return pytest.ExitCode.OK

    monkeypatch.setattr("pytest.main", fake_pytest_main)

    token = set_context(
        OttoContext(lab=Lab(name="test"), bootstrap=fake_bootstrap_result([project]))
    )
    try:
        run_tests(names=[_ALPHA], output_dir=tmp_path)
    finally:
        reset_context(token)

    assert host.abandoned == [1], "a host on a closed loop is abandoned"
    assert host.closes_started == 0, "never closed cross-loop"
    assert host.owner is None


# ── One session-wide event loop (spec §6.6) ──────────────────────────────────
#
# These run REAL inner sessions through run_tests, i.e. through
# _run_pytest_session's base_args — the only thing that proves the loop-scope
# defaults `otto test` sets are the ones in effect. Each probe writes the id of
# the running loop, tagged, into a file the outer test reads back.

_LOOP_PROBE_HEADER = '''"""Loop-identity probe (real otto test args)."""

import asyncio
import pathlib

import pytest
import pytest_asyncio

LOOPS = pathlib.Path({loops!r})


def _record(tag: str) -> None:
    with LOOPS.open("a") as f:
        f.write(f"{{tag}} {{id(asyncio.get_running_loop())}}\\n")
'''

_ONE_LOOP_SUITE = (
    _LOOP_PROBE_HEADER
    + """

class TestLoopProbe:
    @pytest_asyncio.fixture(scope="class", autouse=True)
    @classmethod
    async def suite_loop(cls):
        _record("class-setup")
        yield
        _record("class-teardown")

    @pytest_asyncio.fixture
    async def per_test(self):
        _record("function-fixture")

    async def test_one(self, per_test) -> None:
        _record("test_one")

    async def test_two(self) -> None:
        _record("test_two")
"""
)

_ESCAPE_HATCH_SUITE = (
    _LOOP_PROBE_HEADER
    + """

@pytest.mark.asyncio(loop_scope="function")
class TestLoopProbe:
    @pytest_asyncio.fixture(scope="class", autouse=True)
    @classmethod
    async def suite_loop(cls):
        _record("class-setup")
        yield
        _record("class-teardown")

    async def test_one(self) -> None:
        _record("test_one")

    async def test_two(self) -> None:
        _record("test_two")
"""
)

_PINNED_SESSION_SUITE = (
    _LOOP_PROBE_HEADER
    + """

@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def pinned_session():
    yield "ok"


class TestLoopProbe:
    async def test_uses_it(self, pinned_session) -> None:
        assert pinned_session == "ok"
"""
)

_UNPINNED_SESSION_SUITE = (
    _LOOP_PROBE_HEADER
    + """

@pytest_asyncio.fixture(scope="session")
async def unpinned_session():
    _record("session-fixture")
    yield "ok"


class TestLoopProbe:
    async def test_uses_it(self, unpinned_session) -> None:
        _record("test")
        assert unpinned_session == "ok"
"""
)


def _loop_ids(loops_file: Path) -> dict[str, set[int]]:
    """``{tag: {loop ids}}`` from a probe's LOOPS file."""
    out: dict[str, set[int]] = {}
    for line in loops_file.read_text().splitlines():
        tag, loop_id = line.split()
        out.setdefault(tag, set()).add(int(loop_id))
    return out


def _run_loop_probe(one_project, tmp_path: Path, src: str):
    """Run *src* (as tests/test_loop_probe.py) through run_tests; return (result, loops, out)."""
    out = tmp_path / "out"
    out.mkdir()
    loops = tmp_path / "loops.txt"
    one_project(files={"tests/test_loop_probe.py": src.format(loops=str(loops))})
    return run_tests(names=["TestLoopProbe"], output_dir=out), loops, out


def test_run_tests_shares_one_loop_across_class_fixture_tests_and_function_fixture(
    one_project, tmp_path
):
    """Spec §6.6: class fixture (setup AND teardown), both tests and an unpinned
    function fixture report ONE loop id, the session's. Red if either
    ASYNCIO_LOOP_ARGS entry is dropped from _run_pytest_session's base args."""
    result, loops, _ = _run_loop_probe(one_project, tmp_path, _ONE_LOOP_SUITE)
    assert result.passed, f"exit_code={result.exit_code}"
    ids = _loop_ids(loops)
    expected_tags = {"class-setup", "class-teardown", "function-fixture", "test_one", "test_two"}
    assert set(ids) == expected_tags, ids
    assert len(set().union(*ids.values())) == 1, f"more than one loop: {ids}"


def test_run_tests_escape_hatch_gives_each_test_its_own_loop(one_project, tmp_path):
    """Spec §3.4: `@pytest.mark.asyncio(loop_scope="function")` on the class opts out.

    Comparing id(test_one's loop) to id(test_two's loop) directly is unsound:
    their loops don't overlap in time, and CPython can hand the second one the
    first one's now-freed address, so the test could go red on correct
    behaviour. The class's own autouse class fixture is unpinned, so under
    ASYNCIO_LOOP_ARGS it still runs on the SESSION loop, alive for the whole
    run — a live anchor whose id neither test's (closed before the next
    opens) function loop can ever recycle. Each test's loop must differ from
    that live session loop.
    """
    result, loops, _ = _run_loop_probe(one_project, tmp_path, _ESCAPE_HATCH_SUITE)
    assert result.passed, f"exit_code={result.exit_code}"
    ids = _loop_ids(loops)
    class_loop = ids["class-setup"]
    assert ids["test_one"].isdisjoint(class_loop), f"expected distinct loops: {ids}"
    assert ids["test_two"].isdisjoint(class_loop), f"expected distinct loops: {ids}"


def test_run_tests_pinned_session_fixture_is_usable_from_a_class_test(one_project, tmp_path):
    """A session-scoped async fixture that pins loop_scope="session" still works."""
    result, _, _ = _run_loop_probe(one_project, tmp_path, _PINNED_SESSION_SUITE)
    assert result.passed, f"exit_code={result.exit_code}"


def test_run_tests_unpinned_session_fixture_is_usable_from_a_class_test(one_project, tmp_path):
    """Spec §6.6: a session-scoped async fixture needs no loop_scope: it runs on the session loop.

    Under the old class-loop default this errored at setup with a ScopeMismatch
    on pytest-asyncio's ``_class_scoped_runner``."""
    result, loops, out = _run_loop_probe(one_project, tmp_path, _UNPINNED_SESSION_SUITE)
    assert result.passed, f"exit_code={result.exit_code}"
    assert "ScopeMismatch" not in (out / "junit.xml").read_text()
    ids = _loop_ids(loops)
    assert set(ids) == {"session-fixture", "test"}, ids
    assert ids["session-fixture"] == ids["test"], f"fixture and test on different loops: {ids}"


# ── ctx.cov: the resolved coverage decision is visible to the tests ─────────
#
# A test or fixture reads `ctx.cov` (or `get_context().cov`) to change
# behavior under coverage — e.g. keep .gcda files on a remote for the
# post-run fetch. It must carry the RESOLVED decision (auto mode included),
# hold for the whole session, and never leak past the run.


def _record_ctx_cov_during_session(monkeypatch, *, decision: bool) -> list[bool]:
    """Force resolve_coverage to *decision*; record ctx.cov as pytest.main sees it."""
    from otto.context import get_context

    seen: list[bool] = []

    def fake_main(_args, plugins=(), **_k):
        collected(plugins)
        seen.append(get_context().cov)
        return pytest.ExitCode.OK

    monkeypatch.setattr("pytest.main", fake_main)
    monkeypatch.setattr(
        "otto.suite.run.resolve_coverage",
        lambda opts, _projects, *, command: dataclasses.replace(opts, cov=decision),
    )
    monkeypatch.setattr("otto.suite.run._pre_run_cov_clean", AsyncMock())
    monkeypatch.setattr("otto.suite.run._post_run_coverage", AsyncMock())
    return seen


@pytest.mark.parametrize("decision", [True, False])
def test_run_tests_exposes_resolved_cov_on_context(tmp_path, monkeypatch, decision):
    """Auto mode (cov=None) resolved to *decision* is what the session reads."""
    from otto.context import try_get_context

    _use_project(monkeypatch, _stub_project(tmp_path))
    seen = _record_ctx_cov_during_session(monkeypatch, decision=decision)

    run_tests(names=[_ALPHA], output_dir=tmp_path)
    assert seen == [decision]
    assert try_get_context() is None  # hermetic default: the library context is gone


def test_run_tests_restores_prior_cov_on_an_active_context(tmp_path, monkeypatch):
    """A caller's own context gets its cov back after the run."""
    from otto.context import OttoContext, reset_context, set_context
    from otto.invocation import RunPolicy
    from otto.labs.loader import Lab

    project = _stub_project(tmp_path)
    seen = _record_ctx_cov_during_session(monkeypatch, decision=True)

    ctx = OttoContext(
        lab=Lab(name="test"),
        policy=RunPolicy(output_dir=tmp_path),
        bootstrap=fake_bootstrap_result([project]),
    )
    token = set_context(ctx)
    try:
        run_tests(names=[_ALPHA], output_dir=tmp_path)
    finally:
        reset_context(token)
    assert seen == [True]
    assert ctx.cov_decision is None  # back to undecided: detection applies again


# ── Option values: run_tests lays a layer over the caller's ──────────────────


def _context_with(tmp_path):
    """An active context whose bootstrap holds one stub project."""
    from otto.context import OttoContext
    from otto.labs.loader import Lab

    return OttoContext(
        lab=Lab(name="test"), bootstrap=fake_bootstrap_result([_stub_project(tmp_path)])
    )


@pytest.mark.asyncio
async def test_nested_calls_keep_what_they_did_not_set_and_restore_on_the_way_out(
    tmp_path, monkeypatch
):
    """run_instruction -> run_tests -> a block in a test body: each keeps what it does not set."""
    from otto import get_options, options, use_options
    from otto.instruction_catalog import STANDALONE_INSTRUCTIONS
    from otto.instructions import instruction, run_instruction

    @options
    class Acme:
        debug_level: int = 0
        other: int = 0

    @options
    class Install:
        variant: str = "field"

    reads: dict = {}

    def fake_main(_args, plugins=(), **_kwargs):
        collected(plugins)
        with use_options(Acme(other=7)):
            reads["block"] = (get_options(Acme).other, get_options(Install).variant)
        reads["after_block"] = get_options(Acme).debug_level
        return pytest.ExitCode.OK

    monkeypatch.setattr("pytest.main", fake_main)
    # The post-run coverage step runs its own event loop, and this run is
    # called from inside an instruction's: nothing is collected here anyway.
    monkeypatch.setattr("otto.suite.run._post_run_coverage_beside", lambda *_a, **_k: None)

    @instruction()
    async def nested_tests() -> None:
        run_tests(names=[_ALPHA], options=[Install(variant="debug")], output_dir=tmp_path)
        reads["after_run_tests"] = (get_options(Install).variant, get_options(Acme).debug_level)

    ctx = _context_with(tmp_path)
    try:
        await run_instruction(ctx, name="nested-tests", opts=[Acme(debug_level=1)])
    finally:
        STANDALONE_INSTRUCTIONS.unregister(name="nested-tests")
    assert reads["block"] == (7, "debug")
    assert reads["after_block"] == 1
    assert reads["after_run_tests"] == ("field", 1)
    assert get_options(Acme).debug_level == 0


@pytest.mark.parametrize("bad", [object(), RunOptions], ids=["non-dataclass", "class"])
def test_a_non_dataclass_in_options_is_still_a_registration_error(tmp_path, monkeypatch, bad):
    from otto.params import OptionsRegistrationError

    _use_project(monkeypatch, _stub_project(tmp_path))
    monkeypatch.setattr("pytest.main", pytest_main_returning())
    with pytest.raises(OptionsRegistrationError, match="expected an options instance"):
        run_tests(names=[_ALPHA], options=[bad], output_dir=tmp_path)


def test_run_tests_keeps_the_callers_values_and_its_verb(tmp_path, monkeypatch):
    """A context bound for ``run``: inside the session the run's values and verb still hold."""
    from otto import options
    from otto.context import get_context, reset_context, set_context
    from otto.params import register_options

    @options
    class RunOpts:
        lab_env: str = "staging"

    register_options(RunOpts, verbs=["run"])
    seen: list = []

    def fake_main(_args, plugins=(), **_kwargs):
        collected(plugins)
        seen.append((get_context().options(RunOpts).lab_env, get_context().verb))
        return pytest.ExitCode.OK

    monkeypatch.setattr("pytest.main", fake_main)
    ctx = _context_with(tmp_path)
    ctx.bind_verb_options(verb="run", kwargs={"lab_env": "prod"})
    token = set_context(ctx)
    try:
        run_tests(names=[_ALPHA], output_dir=tmp_path)
    finally:
        reset_context(token)
    assert seen == [("prod", "run")]


def test_a_handed_instance_is_the_object_a_test_reads(tmp_path, monkeypatch):
    from otto import get_options, options

    @options
    class Firmware:
        fw: str = "latest"

    handed = Firmware(fw="2.1")
    seen: list = []

    def fake_main(_args, plugins=(), **_kwargs):
        collected(plugins)
        seen.append(get_options(Firmware))
        return pytest.ExitCode.OK

    _use_project(monkeypatch, _stub_project(tmp_path))
    monkeypatch.setattr("pytest.main", fake_main)
    run_tests(names=[_ALPHA], options=[handed], output_dir=tmp_path)
    assert len(seen) == 1
    assert seen[0] is handed
