"""
Unit tests for the main CLI entry-point argument parsing.

Tests cover:
  - Eager options that exit before the main callback (--version, --list-labs)
  - Global options forwarded to init_cli_logging (--show-time, --log-level, --log-days, --xdir)
  - Lab-loading arguments (--lab, --show-lab, --list-hosts)
  - Validation of numeric constraints (--log-days min=0, --lab-depth min=0)
  - --field / --debug toggle
"""

import logging
import os
from pathlib import Path
from unittest.mock import ANY, MagicMock, patch

import pytest
import typer
from typer.testing import CliRunner, Result

from otto.cli.main import app
from otto.cli.registry import register_cli_command
from otto.config.env import LOG_LVL_ENV_VAR, is_otto_env_var
from otto.logger import management
from otto.logger.levels import LEVEL_NAMES
from otto.result import CommandResult
from otto.utils import Status
from tests._fixtures.bootstrap_seam import fake_bootstrap_result
from tests._fixtures.bootstrapstub import bootstrap_stub
from tests._fixtures.fake_project import fake_project

runner = CliRunner()


# Task 7: lab loading is now lazy — it runs in the leaf-invoke preamble, not the
# root callback. Tests that assert lab-load / logging side-effects must therefore
# dispatch a real (non-help, non-lab-free) leaf so the preamble fires. This
# scratch command is that leaf: its body is a no-op, but invoking `otto --lab X
# _main_probe` drives ensure_cli_session (logging) + ensure_lab_context
# (lab load + reservation state) + the per-command output dir + the gate.
async def _main_probe() -> CommandResult:
    return CommandResult(status=Status.Success, output="", command="probe", retcode=0)


# gate=False: these tests exercise logging/lab/context, not the reservation
# gate (which has its own coverage); keeping it off avoids building a real
# reservation backend in a mock-lab environment.
register_cli_command("_main_probe", _main_probe, help="internal test probe", gate=False)


def _ingest_variant_entries() -> list[str]:
    """Build two same-name declared entries, one per variant, as ingest does while a lab loads."""
    from types import SimpleNamespace

    from otto.declared import DeclaredEntry, KindBuilder, KindEntry
    from otto.registry import Registry

    kinds: Registry = Registry("toy kind", entry=KindEntry, register_hint="register_toy_kind()")
    kinds.register(
        name="toy",
        entry=KindEntry(
            lambda entry, host: SimpleNamespace(name=entry.name, owner=None, **entry.params)
        ),
    )
    builder = KindBuilder(kinds)

    def entry(variant: str, artifact: str) -> DeclaredEntry:
        return DeclaredEntry(
            name="fw",
            kind="toy",
            seam="products",
            owner="acme",
            base_dir=Path("/project"),
            match={},
            params={"artifact": artifact},
            cls=None,
            variant=variant,
        )

    host = SimpleNamespace(id="h1", source_lab="", element=None)
    built = builder.build([entry("field", "field.bin"), entry("debug", "debug.bin")], host)
    return [b.artifact for b in built]


# ── Shared fixtures ───────────────────────────────────────────────────────────


@pytest.fixture
def main_mocks(tmp_path):
    """
    Create main parser mocks

    Patch every external dependency touched by the main callback so tests
    don't need a real lab file, logger, or config module.
    """
    mock_lab = MagicMock()
    mock_lab.hosts = {}
    mock_config = MagicMock()
    mock_config.lab = mock_lab

    # Clear OTTO_* env vars so Typer envvar= defaults aren't overridden
    # by the user's shell environment; point OTTO_XDIR at tmp_path so logger
    # side-effects land there (--xdir is optional and defaults to
    # $OTTO_HOME/otto-xdir, which these tests should not share).
    clean_env = {k: v for k, v in os.environ.items() if not is_otto_env_var(k)}
    clean_env["OTTO_XDIR"] = str(tmp_path)

    from otto import bootstrap as bs

    bs._reset()
    # The lab / session work is lazy (Task 7) and lives in otto.cli.invoke, which
    # imports get_projects / load_lab from otto.config at call time — patch the
    # source so both the root-callback (--show-lab) and preamble paths see mocks.
    # One project: a lab is built only for a workspace that has one (a lab
    # command with none refuses with the no-project message, #677). It
    # declares no lab sources, so the patched `load_lab` is what answers.
    project = fake_project("p")
    with (
        patch.dict(os.environ, clean_env, clear=True),
        patch("otto.logger.management.init_cli_logging") as p_logger,
        patch("otto.declared.get_projects", return_value=[project]),
        patch("otto.bootstrap.bootstrap", return_value=fake_bootstrap_result([project])),
        patch("otto.labs.loader.load_lab", return_value=mock_lab) as p_getlab,
    ):
        yield {
            "init_cli_logging": p_logger,
            "load_lab": p_getlab,
            "lab": mock_lab,
            "config": mock_config,
        }
    bs._reset()


def _invoke(extra_args: list[str]):
    """
    Invoke the main app, driving a real leaf so the lazy preamble fires.

    ``--lab test_lab`` is pre-filled, and the ``_main_probe`` leaf is appended so
    that ensure_cli_session / ensure_lab_context run (they are lazy since Task 7
    and no longer live in the root callback). Root action flags like ``--show-lab``
    / ``--list-hosts`` still short-circuit in the root callback before the probe
    dispatches, so those tests observe only the lab load, as before.
    """
    return runner.invoke(app, ["--lab", "test_lab", *extra_args, "_main_probe"])


def _entry_invoke(monkeypatch: pytest.MonkeyPatch, argv: "list[str]") -> Result:
    """Run ``otto <argv>`` through the console-script ``entry()``; its argv is ``sys.argv``.

    Through ``CliRunner.invoke`` on a one-command wrapper, as
    ``test_session_differential._entry_command`` does, so the root conftest's
    live-log capture guard covers the run.
    """
    wrapper = typer.Typer()

    @wrapper.command()
    def otto_entry() -> None:
        from otto.cli.main import entry

        entry()

    monkeypatch.setattr("sys.argv", ["otto", *argv])
    return runner.invoke(wrapper, [])


# ── Eager / early-exit options ────────────────────────────────────────────────


class TestEagerOptions:
    """Options that exit before the main callback body runs."""

    def test_version_exits_zero(self):
        result = runner.invoke(app, ["--version"])
        assert result.exit_code == 0

    def test_version_prints_version_string(self):
        result = runner.invoke(app, ["--version"])
        assert "version" in result.output.lower()

    def test_help_short_flag(self):
        result = runner.invoke(app, ["-h"])
        assert result.exit_code == 0

    def test_help_long_flag(self):
        result = runner.invoke(app, ["--help"])
        assert result.exit_code == 0

    def test_help_mentions_otto(self):
        result = runner.invoke(app, ["-h"])
        assert "otto" in result.output.lower() or "OTTO" in result.output

    def test_root_reservation_flag_untouched(self, monkeypatch: pytest.MonkeyPatch):
        # Task 8 pin: `--holder` on the root command is reservation identity
        # (see otto.reservations.identity) — a different concept from the
        # per-call `user=`/`--user` Tasks 1-7 threaded through host verbs.
        # Task 1 renamed the host-verb flag to `--user`; the root reservation
        # flag keeps its own name and must not be touched by that rename.
        # COLUMNS pinned wide for the same reason as
        # test_lab_help_advertises_the_plus_separator above (GH issue #89):
        # at the default width rich can truncate a long option for display,
        # which would make this substring check width-dependent.
        monkeypatch.setenv("COLUMNS", "300")
        result = runner.invoke(app, ["--help"])
        assert result.exit_code == 0
        assert "--holder" in result.output

    def test_list_labs_with_no_project_exits_1_naming_ottopath(self):
        # get_projects() returns [] in test env: no project, so no labs to list (#677).
        result = runner.invoke(app, ["--list-labs"])
        assert result.exit_code == 1
        assert "no otto project found" in result.output
        assert "OTTOPATH" in result.output

    def test_list_labs_reads_projects_where_they_are_defined(self):
        # `--list-labs` must look `get_projects` up at call time. A module-level
        # `from ..bootstrap import get_projects` in otto.cli.main would bind the real
        # function at import, so this patch — at the defining module, where
        # every other caller sees it — would silently run the real bootstrap.
        from rich.panel import Panel

        def sentinel_panel(
            *, report=None, view=None, listed_labs=frozenset(), absence_provable=False
        ):
            return Panel("sentinel-lab-from-patch")

        project = fake_project(get_lab_panel=sentinel_panel)
        with patch("otto.declared.get_projects", return_value=[project]):
            result = runner.invoke(app, ["--list-labs"])
        assert result.exit_code == 0, result.output
        assert "sentinel-lab-from-patch" in result.output

    def test_lab_help_advertises_the_plus_separator(self, monkeypatch: pytest.MonkeyPatch):
        # Pin the rich console width: under CliRunner (non-tty) rich resolves
        # width from COLUMNS, defaulting to 80. At narrow widths (e.g. 56) rich
        # squeezes the metavar column and folds "LAB[+LAB...]" mid-string,
        # making the substring assertion width-dependent (GH issue #89).
        monkeypatch.setenv("COLUMNS", "300")
        result = runner.invoke(app, ["--help"])
        assert result.exit_code == 0
        assert "LAB[+LAB...]" in result.output
        assert "COMMA SEPARATED LIST" not in result.output


# ── Argument validation ───────────────────────────────────────────────────────


class TestArgumentValidation:
    """Typer/Click constraint enforcement for the main callback options."""

    def test_missing_lab_option_is_rejected(self):
        """--lab is required; without it (and without OTTO_LAB env var) the CLI must fail."""
        result = runner.invoke(app, [], env={"OTTO_LAB": ""})
        assert result.exit_code != 0

    def test_lab_needing_path_without_lab_reports_missing_option(self):
        """A non-lab-free invocation without --lab errors with the clear message."""
        result = runner.invoke(app, ["--show-lab"], env={"OTTO_LAB": ""})
        assert result.exit_code != 0
        # click 8.2+ (Typer 0.26) routes usage errors to stderr, not stdout.
        assert "Missing option '--lab'" in result.stderr

    def test_list_hosts_without_lab_points_at_list_labs(self):
        result = runner.invoke(app, ["--list-hosts"], env={"OTTO_LAB": ""})
        assert result.exit_code == 2
        assert "otto --list-labs" in result.stderr

    def test_negative_log_days_rejected(self, main_mocks):
        result = _invoke(["--log-days", "-1"])
        assert result.exit_code == 2

    def test_zero_log_days_accepted(self, main_mocks):
        result = _invoke(["--log-days", "0"])
        assert result.exit_code == 0

    def test_positive_log_days_accepted(self, main_mocks):
        result = _invoke(["--log-days", "7"])
        assert result.exit_code == 0


class TestMisplacedGlobalOption:
    """A root option typed after the subcommand gets a placement hint (#684)."""

    @staticmethod
    def _flat(args: list[str]) -> tuple[int, str]:
        result = runner.invoke(app, args)
        return result.exit_code, " ".join(result.output.replace("│", " ").split())

    def test_a_global_option_after_the_subcommand_is_hinted(self):
        code, flat = self._flat(["--lab", "test_lab", "_main_probe", "--xdir", "d"])
        assert code == 2
        assert "No such option: --xdir" in flat
        assert "global options go before the subcommand: otto --xdir ... _main_probe" in flat

    def test_the_short_spelling_is_hinted_too(self):
        code, flat = self._flat(["--lab", "test_lab", "_main_probe", "-x", "d"])
        assert code == 2
        assert "No such option: -x" in flat
        assert "global options go before the subcommand: otto -x ... _main_probe" in flat

    def test_an_option_nobody_knows_gets_no_hint(self):
        code, flat = self._flat(["_main_probe", "--bogus"])
        assert code == 2
        assert "No such option: --bogus" in flat
        assert "global option" not in flat

    def test_the_equals_spelling_is_hinted_by_its_name(self):
        code, flat = self._flat(["_main_probe", "--xdir=d"])
        assert code == 2
        assert "No such option: --xdir" in flat
        assert "otto --xdir ... _main_probe" in flat

    def test_a_local_option_sharing_a_root_spelling_is_accepted(self):
        # --dry-run is both a root option and `cache prune`'s own.
        code, flat = self._flat(["cache", "prune", "--dry-run", "--help"])
        assert code == 0
        assert "No such option" not in flat
        assert "global option" not in flat

    def test_an_unknown_option_at_the_root_gets_no_hint(self):
        code, flat = self._flat(["--bogus", "_main_probe"])
        assert code == 2
        assert "No such option: --bogus" in flat
        assert "global option" not in flat


# ── Lab-free subcommands ──────────────────────────────────────────────────────


class TestLabFreeSubcommands:
    """`otto schema` introspects otto itself and must run without a lab."""

    def test_schema_export_runs_without_lab(self, tmp_path):
        out = tmp_path / "schemas"
        result = runner.invoke(
            app,
            ["schema", "export", "--out", str(out), "--builtins-only"],
            env={"OTTO_LAB": ""},
        )
        assert result.exit_code == 0, result.output
        assert (out / "lab.schema.json").is_file()


# ── Lab-free flags: --help and --list-* discovery ────────────────────────────


class TestLabFreeFlags:
    """Subcommand --help and --list-* discovery flags must work without --lab.

    These flags inspect otto itself (collected tests / instructions) and
    touch no host resources, so forcing --lab would be a pointless barrier.

    Boundary: actual command execution (``otto test NAME``) and
    ``otto --list-hosts`` still require --lab because they operate on real
    lab state.
    """

    def test_test_help_exits_zero_without_lab(self):
        """``otto test --help`` must succeed with no --lab."""
        result = runner.invoke(app, ["test", "--help"], env={"OTTO_LAB": ""})
        assert result.exit_code == 0, result.output

    def test_test_short_help_exits_zero_without_lab(self):
        """``otto test -h`` must succeed with no --lab."""
        result = runner.invoke(app, ["test", "-h"], env={"OTTO_LAB": ""})
        assert result.exit_code == 0, result.output

    def test_run_help_exits_zero_without_lab(self):
        """``otto run --help`` must succeed with no --lab."""
        result = runner.invoke(app, ["run", "--help"], env={"OTTO_LAB": ""})
        assert result.exit_code == 0, result.output

    def test_test_list_tests_exits_zero_without_lab(self, tmp_path):
        """``otto test --list-tests`` must succeed with no --lab."""
        result = runner.invoke(
            app,
            ["test", "--list-tests"],
            env={"OTTO_LAB": "", "OTTO_XDIR": str(tmp_path)},
        )
        assert result.exit_code == 0, result.output

    def test_test_list_markers_exits_zero_without_lab(self, tmp_path):
        """``otto test --list-markers`` must succeed with no --lab."""
        result = runner.invoke(
            app,
            ["test", "--list-markers"],
            env={"OTTO_LAB": "", "OTTO_XDIR": str(tmp_path)},
        )
        assert result.exit_code == 0, result.output

    def test_run_list_instructions_exits_zero_without_lab(self, tmp_path):
        """``otto run --list-instructions`` must succeed with no --lab."""
        result = runner.invoke(
            app,
            ["run", "--list-instructions"],
            env={"OTTO_LAB": "", "OTTO_XDIR": str(tmp_path)},
        )
        assert result.exit_code == 0, result.output

    # ── Boundary: these still require --lab ───────────────────────────────────

    def test_an_actual_test_run_still_requires_lab(self):
        """``otto test NAME`` (no --help/--list-*) must still exit 2 without --lab.

        The ``--lab`` requirement is enforced by the leaf-invoke preamble rather
        than the root callback; a name is only resolved after it, so any name
        reaches the preamble, which enforces ``--lab`` and exits 2.
        """
        result = runner.invoke(app, ["test", "test_anything"], env={"OTTO_LAB": ""})
        assert result.exit_code == 2, result.output
        assert "--lab" in result.stderr or "--lab" in result.output

    def test_list_hosts_still_requires_lab(self):
        """``otto --list-hosts`` queries lab state; must still exit 2 without --lab."""
        result = runner.invoke(app, ["--list-hosts"], env={"OTTO_LAB": ""})
        assert result.exit_code == 2
        assert "--lab" in result.stderr or "--lab" in result.output


# ── Logger arguments ──────────────────────────────────────────────────────────


class TestLoggerArguments:
    """Verify that parsed CLI values flow through init_cli_logging to real logger state.

    init_cli_logging runs for real here.  Assertions check observable logger
    state (level, xdir, rich_logging) and the I/O-boundary mocks
    (RichHandler constructor args, remove_old_logs call args).
    """

    # One invocation builds the console handler TWICE since spec 2026-08-30
    # §3.1: the root callback installs it as soon as --log-level is parsed, and
    # `ensure_cli_session` re-affirms it idempotently once project settings exist.
    # So these check the latest call and that every call AGREES — the flag must
    # reach both installs, or the second silently undoes the first.
    # TestEarlyConsoleHandler pins that only one handler survives on root.
    def test_show_time_default_is_false(self, real_main_mocks):
        _invoke([])
        rich = real_main_mocks["RichHandler"]
        rich.assert_called_with(
            level=ANY,
            console=ANY,
            show_time=False,
            rich_tracebacks=True,
            tracebacks_max_frames=ANY,
            tracebacks_show_locals=False,
            tracebacks_suppress=ANY,
            markup=ANY,
            highlighter=ANY,
            show_path=ANY,
            enable_link_path=ANY,
            log_time_format=ANY,
            omit_repeated_times=ANY,
        )
        assert {c.kwargs["show_time"] for c in rich.call_args_list} == {False}

    def test_show_time_flag(self, real_main_mocks):
        _invoke(["--show-time"])
        rich = real_main_mocks["RichHandler"]
        rich.assert_called_with(
            level=ANY,
            console=ANY,
            show_time=True,
            rich_tracebacks=True,
            tracebacks_max_frames=ANY,
            tracebacks_show_locals=False,
            tracebacks_suppress=ANY,
            markup=ANY,
            highlighter=ANY,
            show_path=ANY,
            enable_link_path=ANY,
            log_time_format=ANY,
            omit_repeated_times=ANY,
        )
        assert {c.kwargs["show_time"] for c in rich.call_args_list} == {True}

    def test_show_time_flag_replaces_verbose(self):
        result = runner.invoke(app, ["--help"])
        assert "--show-time" in result.output
        assert "--verbose" not in result.output

    def test_show_time_short_flag(self, real_main_mocks):
        _invoke(["-t"])
        rich = real_main_mocks["RichHandler"]
        rich.assert_called_with(
            level=ANY,
            console=ANY,
            show_time=True,
            rich_tracebacks=True,
            tracebacks_max_frames=ANY,
            tracebacks_show_locals=False,
            tracebacks_suppress=ANY,
            markup=ANY,
            highlighter=ANY,
            show_path=ANY,
            enable_link_path=ANY,
            log_time_format=ANY,
            omit_repeated_times=ANY,
        )
        assert {c.kwargs["show_time"] for c in rich.call_args_list} == {True}

    def test_lab_depth_flag_present(self):
        result = runner.invoke(app, ["--help"])
        assert "--lab-depth" in result.output

    def test_rich_log_file_default_is_false(self, real_main_mocks):
        _invoke([])
        assert management._state.rich_log_file is False

    def test_rich_log_file_true(self, real_main_mocks):
        _invoke(["--rich-log-file"])
        assert management._state.rich_log_file is True

    def test_rich_log_file_explicit_false(self, real_main_mocks):
        _invoke(["--no-rich-log-file"])
        assert management._state.rich_log_file is False

    # --log-level sets the ROOT logger to the verbose floor: otto configures
    # root, and the 'otto' logger keeps its library-citizen NOTSET.
    def test_log_level_default_is_info(self, real_main_mocks):
        _invoke([])
        assert logging.getLogger().level == logging.INFO

    def test_log_level_custom(self, real_main_mocks):
        _invoke(["--log-level", "DEBUG"])
        assert logging.getLogger().level == logging.DEBUG

    def test_log_level_custom_lower_case(self, real_main_mocks):
        _invoke(["--log-level", "debug"])
        assert logging.getLogger().level == logging.DEBUG

    def test_bogus_log_level_is_refused_naming_it_and_the_levels(self, real_main_mocks):
        result = _invoke(["--log-level", "bogus"])
        assert result.exit_code == 2
        assert "bogus" in result.output
        for name in LEVEL_NAMES:
            assert name in result.output

    @pytest.mark.parametrize(("typed", "stored"), [("debug", "DEBUG"), ("Warn", "WARN")])
    def test_log_level_is_stored_upper_case(self, real_main_mocks, typed, stored):
        from otto.cli import main

        assert _invoke(["--log-level", typed]).exit_code == 0
        assert main._root_log_level == stored

    def test_bogus_log_level_from_the_environment_is_refused(self, real_main_mocks):
        with patch.dict(os.environ, {LOG_LVL_ENV_VAR: "bogus"}):
            result = _invoke([])
        assert result.exit_code == 2
        assert "bogus" in result.output

    def test_lower_case_log_level_from_the_environment_is_upper_cased(self, real_main_mocks):
        from otto.cli import main

        with patch.dict(os.environ, {LOG_LVL_ENV_VAR: "debug"}):
            assert _invoke([]).exit_code == 0
        assert main._root_log_level == "DEBUG"

    def test_log_days_default(self, real_main_mocks):
        _invoke([])
        assert management._state.keep_seconds == 30 * 24 * 60 * 60

    def test_log_days_custom(self, real_main_mocks):
        _invoke(["--log-days", "14"])
        assert management._state.keep_seconds == 14 * 24 * 60 * 60

    def test_xdir_from_env(self, real_main_mocks):
        # real_main_mocks pre-sets OTTO_XDIR to tmp_path; the callback should
        # pick that up without an explicit --xdir on the command line.
        _invoke([])
        assert management._state.xdir == real_main_mocks["tmp_path"]

    def test_xdir_custom_path(self, real_main_mocks, tmp_path):
        custom_xdir = tmp_path / "custom_xdir"
        custom_xdir.mkdir()
        _invoke(["--xdir", str(custom_xdir)])
        assert management._state.xdir == custom_xdir

    def test_xdir_default_when_neither_flag_nor_env(self, real_main_mocks, monkeypatch):
        """--xdir is optional: with neither flag nor OTTO_XDIR it is ``$OTTO_HOME/otto-xdir``.

        The one default the library calls share (``otto.home_root.default_xdir``),
        read per invocation.
        """
        monkeypatch.delenv("OTTO_XDIR", raising=False)
        monkeypatch.setenv("OTTO_HOME", str(real_main_mocks["tmp_path"] / "home"))
        result = _invoke([])
        assert result.exit_code == 0
        assert management._state.xdir == real_main_mocks["tmp_path"] / "home" / "otto-xdir"


# ── The [logging.levels] noise floor ─────────────────────────────────────────


class TestLoggingLevelsMerge:
    """Design 2026-08-30 §4.2: the CLI session applies every project's table.

    The merge rule itself (union, a disagreement refuses) is
    ``otto.session.merge_logging_levels``'s and is tested beside it.
    """

    def test_a_project_table_reaches_the_live_logger(self, real_main_mocks):
        """The WIRING: ensure_cli_session merges project tables onto otto's floor.

        Without this, the library's merge tests
        (``tests/unit/session/test_logs.py``) would all still pass with the
        call missing from ``ensure_cli_session`` entirely.
        """
        real_main_mocks["project"].logging_levels = {
            "vendor_under_test": "ERROR",
            # An override of an otto default, proving the merge order.
            "asyncssh": "DEBUG",
        }
        result = _invoke([])
        assert result.exit_code == 0
        assert logging.getLogger("vendor_under_test").level == logging.ERROR
        assert logging.getLogger("asyncssh").level == logging.DEBUG


# ── The early console handler ────────────────────────────────────────────────


class TestEarlyConsoleHandler:
    """Design 2026-08-30 §3.1: the console goes up in the ROOT CALLBACK.

    Not in ``ensure_cli_session``, which runs several gates later and not at
    all for a command that exits inside one of them. Everything between the
    two — the ``-I``/``-E`` validator, the bootstrap gate, and every preflight
    and lab probe they lead to — is inside the window this pins.
    """

    def test_a_warning_before_the_session_reaches_the_operator(self, main_mocks, monkeypatch):
        """A logger.warning from a pre-session gate must land in the output.

        ``main_mocks`` patches ``init_cli_logging`` out, so the ONLY thing that
        can put a handler on root in this run is the root callback's own
        ``install_console`` — which is exactly the claim. The warning is
        INJECTED at a real pre-session call site (the bootstrap gate, which
        ``command_preamble`` runs before it opens the session) rather than
        borrowed from a real one: otto's own gates there print instead of
        logging for reasons that survive this change, so inheriting one of
        those would pin nothing.
        """
        import otto.cli.invoke as invoke_mod

        real_gate = invoke_mod.fail_loud_on_bootstrap_errors

        def _warning_gate(ctx=None):
            logging.getLogger("pre_session_gate").warning("a gate spoke before the session")
            real_gate(ctx)

        monkeypatch.setattr(invoke_mod, "fail_loud_on_bootstrap_errors", _warning_gate)

        result = _invoke([])

        assert result.exit_code == 0, result.output
        assert "a gate spoke before the session" in result.output

    def test_the_second_install_leaves_one_handler_on_root(self, real_main_mocks):
        """The callback installs, then the session installs again — idempotently.

        ``real_main_mocks`` lets the real ``init_cli_logging`` run, so this
        invocation calls ``install_console`` twice. Two console handlers on
        root would print every subsequent record twice.
        """
        result = _invoke([])

        assert result.exit_code == 0, result.output
        marked = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, management.OTTO_HANDLER_ATTR, False)
        ]
        assert len(marked) == 1, marked


# ── Lab loading ───────────────────────────────────────────────────────────────


class TestLabLoading:
    """Verify lab loading produces real Lab objects with correct hosts.

    load_lab runs for real here, reading lab.json from the tmp_path fixture.
    The fixture data has three hosts across two labs:
      - test_lab: host1, host2
      - lab2: host2, host3
    """

    def test_single_lab_loads_correct_hosts(self, real_main_mocks, contexts_at_close):
        result = _invoke([])
        assert result.exit_code == 0
        [ctx] = contexts_at_close
        lab = ctx.lab
        assert lab.name == "test_lab"
        # `local` is the built-in host injected into every lab by load_lab.
        assert set(lab.hosts.keys()) == {"host1", "host2", "local"}

    def test_multiple_labs_combine_on_plus(self, real_main_mocks, contexts_at_close):
        # Append the probe leaf so the lazy preamble loads the lab (Task 7).
        result = runner.invoke(app, ["--lab", "test_lab+lab2", "_main_probe"])
        assert result.exit_code == 0
        [ctx] = contexts_at_close
        lab = ctx.lab
        assert set(lab.hosts.keys()) == {"host1", "host2", "host3", "local"}

    def test_parse_lab_selection_accumulates_and_splits(self):
        """`--lab a+b --lab c` selects all three: repeats accumulate AND each value splits."""
        from otto.cli.main import parse_lab_selection

        assert parse_lab_selection(["a+b", "c"]) == ["a", "b", "c"]

    def test_parse_lab_selection_passes_none_through(self):
        """Unset --lab (and OTTO_LAB="") arrive as None and must stay None, never []."""
        from otto.cli.main import parse_lab_selection

        assert parse_lab_selection(None) is None

    def test_comma_is_not_a_separator(self, real_main_mocks):
        """The comma lost its meaning: `a,b` is one lab name, and no such lab exists."""
        result = runner.invoke(app, ["--lab", "test_lab,lab2", "_main_probe"])
        assert result.exit_code != 0

    @pytest.mark.parametrize("bad", ["a++b", "+a", "a+", ""])
    def test_malformed_lab_selection_is_a_usage_error(
        self, bad, real_main_mocks, monkeypatch: pytest.MonkeyPatch
    ):
        # Pin the rich console width: Rich renders BadParameter inside a
        # bordered, word-wrapped panel. At COLUMNS=100 the fold lands between
        # "lab" and "name", making the substring assertion below width-dependent
        # (GH issue #89) even though CI's 80-column default happens to pass.
        monkeypatch.setenv("COLUMNS", "300")
        result = runner.invoke(app, ["--lab", bad, "_main_probe"])
        assert result.exit_code == 2, result.output
        assert "empty lab name" in (result.output + (result.stderr or ""))
        # repr("") is `''`, too weak to search for — only pin the echoed value
        # for the non-empty malformed cases.
        if bad:
            assert repr(bad) in (result.output + (result.stderr or ""))

    def test_lab_selection_from_env_var_splits_on_plus(self, real_main_mocks, contexts_at_close):
        result = runner.invoke(app, ["_main_probe"], env={"OTTO_LAB": "test_lab+lab2"})
        assert result.exit_code == 0
        [ctx] = contexts_at_close
        lab = ctx.lab
        assert set(lab.hosts.keys()) == {"host1", "host2", "host3", "local"}

    def test_empty_env_var_still_means_no_lab(self, real_main_mocks):
        """OTTO_LAB="" must still be treated as "no lab selected".

        parse_lab_selection returns None for a falsy value, and the preamble's
        ``if not opts.labs:`` check (otto/cli/invoke.py) raises the same exit-2
        "Missing option '--lab'" usage error for None. This test pins the
        callback's None contract for the empty-string-env-var input; the
        contract itself (None, never []) is pinned directly by
        test_parse_lab_selection_passes_none_through.
        """
        result = runner.invoke(app, ["_main_probe"], env={"OTTO_LAB": ""})
        assert result.exit_code == 2
        assert "--lab" in (result.output + (result.stderr or ""))

    def test_multiple_lab_flags(self, real_main_mocks, contexts_at_close):
        # Append the probe leaf so the lazy preamble loads the lab (Task 7).
        result = runner.invoke(app, ["--lab", "test_lab", "--lab", "lab2", "_main_probe"])
        assert result.exit_code == 0
        [ctx] = contexts_at_close
        lab = ctx.lab
        assert set(lab.hosts.keys()) == {"host1", "host2", "host3", "local"}

    def test_host_objects_have_correct_ip(self, real_main_mocks, contexts_at_close):
        _invoke([])
        [ctx] = contexts_at_close
        lab = ctx.lab
        assert lab.hosts["host1"].ip == "10.0.0.1"
        assert lab.hosts["host2"].ip == "10.0.0.2"

    def test_show_lab_exits_zero(self, real_main_mocks):
        result = _invoke(["--show-lab"])
        assert result.exit_code == 0

    def test_show_lab_draws_the_lab_tree_not_a_repr(self, real_main_mocks, monkeypatch):
        monkeypatch.setenv("COLUMNS", "80")
        result = _invoke(["--show-lab"])
        assert result.exit_code == 0, result.output
        assert "lab test_lab" in result.output
        for host_id in ("host1", "host2", "local"):
            assert host_id in result.output
        assert "address: 10.0.0.1" in result.output
        assert "Lab(" not in result.output

    def test_show_lab_lab_depth_reaches_the_tree(self, real_main_mocks):
        """--lab-depth N reaches the renderer as its depth; 0 is the default (all)."""
        with patch("otto.cli.show_lab.render_lab") as spy:
            assert _invoke(["--show-lab", "--lab-depth", "1"]).exit_code == 0
            assert _invoke(["--show-lab"]).exit_code == 0
        assert [c.kwargs["depth"] for c in spy.call_args_list] == [1, 0]

    def test_list_hosts_exits_zero(self, real_main_mocks):
        result = _invoke(["--list-hosts"])
        assert result.exit_code == 0

    def test_list_hosts_output_contains_host_ids(self, real_main_mocks):
        result = _invoke(["--list-hosts"])
        assert "host1" in result.output
        assert "host2" in result.output


# ── Field / debug product mode ────────────────────────────────────────────────


class TestFieldDebugMode:
    """--field/--debug is a boolean toggle; verify both flags are accepted."""

    def test_default_mode_exits_zero(self, main_mocks):
        result = _invoke([])
        assert result.exit_code == 0

    def test_field_flag_accepted(self, main_mocks):
        result = _invoke(["--field"])
        assert result.exit_code == 0

    def test_debug_flag_accepted(self, main_mocks):
        result = _invoke(["--debug"])
        assert result.exit_code == 0


# ── Dry-run mode ─────────────────────────────────────────────────────────────


class TestDryRunMode:
    """Verify --dry-run flag is accepted and propagates to hosts."""

    def test_dry_run_flag_accepted(self, main_mocks):
        result = _invoke(["--dry-run"])
        assert result.exit_code == 0

    def test_dry_run_short_flag_accepted(self, main_mocks):
        result = _invoke(["-n"])
        assert result.exit_code == 0

    def test_dry_run_sets_context_flag(self, main_mocks, contexts_at_close):
        """--dry-run enables dry_run on the context the invocation installed.

        Read as Click's close resets it: once the invocation returns, the context
        it installed is gone. ``is_dry_run()`` reads exactly this field.
        """
        result = _invoke(["--dry-run"])
        assert result.exit_code == 0, result.output
        [ctx] = contexts_at_close
        assert ctx.dry_run is True


# ── Per-invocation resets ────────────────────────────────────────────────────


class TestInvocationResets:
    """An invocation resets the policy and context it installed when Click closes it.

    Spec docs/superpowers/specs/2026-10-06-run-state-contracts-design.md §5. Each
    test runs its invocations inside its own body and asserts between them, so
    the root conftest's ``_reset_otto_context``, which restores only at
    teardown, cannot hide a leak. The baseline is whatever was installed before
    (the CLI conftest's stub context): an invocation must leave exactly that.
    """

    def test_two_clirunner_invocations_each_leave_the_state_they_found(
        self, main_mocks, contexts_at_close
    ):
        from otto import context

        baseline = context.try_get_context()
        first = _invoke(["--field"])
        assert first.exit_code == 0, first.output
        assert (context.variant(), context.try_get_context()) == ("debug", baseline)
        second = _invoke([])
        assert second.exit_code == 0, second.output
        assert (context.variant(), context.try_get_context()) == ("debug", baseline)
        # Each invocation really installed one, and its reset ran on it.
        assert len(contexts_at_close) == 2
        assert all(ctx is not baseline for ctx in contexts_at_close)

    def test_an_invocation_that_raises_still_resets(self, main_mocks, monkeypatch):
        """A failure after the context and variant are installed still undoes both."""
        from otto import context

        def _fail(*_args: object) -> None:
            raise RuntimeError("the leaf's value could not be rendered")

        # Called after the leaf ran, so the context and the variant are both in place.
        monkeypatch.setattr("otto.cli.invoke.render_leaf_value", _fail)
        baseline = context.try_get_context()
        result = _invoke(["--field"])
        assert isinstance(result.exception, RuntimeError), result.output
        assert (context.variant(), context.try_get_context()) == ("debug", baseline)

    def test_an_interrupted_deadline_discovery_restores_the_prior_policy(
        self, main_mocks, monkeypatch
    ):
        """An interrupt between installing the root policy and its deadline still resets it.

        Discovery swallows ``Exception`` only, so ``KeyboardInterrupt`` escapes
        it; the policy installed just before must not outlive the invocation.
        """
        from otto.invocation import RunPolicy, install_policy, installed_policy, reset_binding

        def _interrupt() -> None:
            raise KeyboardInterrupt

        monkeypatch.setattr("otto.config.project.discovered_teardown_deadline", _interrupt)
        outer = RunPolicy(dry_run=True)  # an embedding caller's dry run
        binding = install_policy(outer)
        try:
            result = _invoke([])
            assert result.exit_code != 0, result.output  # the interrupt aborted the invocation
            assert installed_policy() is outer
        finally:
            reset_binding(binding)

    def test_two_entry_invocations_each_leave_the_state_they_found(
        self, main_mocks, monkeypatch, contexts_at_close
    ):
        """The console-script path: ``entry()`` resets nothing itself; Click's close does."""
        from otto import context

        monkeypatch.setattr("otto.bootstrap.bootstrap", lambda: bootstrap_stub([fake_project("p")]))
        baseline = context.try_get_context()
        first = _entry_invoke(monkeypatch, ["--field", "--lab", "test_lab", "_main_probe"])
        assert first.exit_code == 0, (first.output, first.exception)
        assert (context.variant(), context.try_get_context()) == ("debug", baseline)
        second = _entry_invoke(monkeypatch, ["--lab", "test_lab", "_main_probe"])
        assert second.exit_code == 0, (second.output, second.exception)
        assert (context.variant(), context.try_get_context()) == ("debug", baseline)
        assert len(contexts_at_close) == 2

    def test_the_context_resets_before_the_policy(self, main_mocks, monkeypatch):
        """Spec 2 §5: the context's binding resets before the root policy's (LIFO close).

        Both go through ``otto.invocation.reset_binding``; each reset is named by
        what it changed: the installed context, or (the context unchanged) the
        installed policy.
        """
        import otto.context as context_mod
        import otto.invocation as invocation_mod

        order: "list[str]" = []
        real_reset_binding = invocation_mod.reset_binding

        def _spy(binding):
            before = (context_mod.try_get_context(), invocation_mod.installed_policy())
            real_reset_binding(binding)
            after = (context_mod.try_get_context(), invocation_mod.installed_policy())
            if before[0] is not after[0]:
                order.append("context")
            elif before[1] is not after[1]:
                order.append("policy")
            else:
                order.append("neither")

        monkeypatch.setattr("otto.invocation.reset_binding", _spy)
        result = _invoke(["--field"])
        assert result.exit_code == 0, result.output
        assert order == ["context", "policy"]

    @pytest.mark.parametrize(
        ("flags", "picked"), [(["--field"], ["field.bin"]), ([], ["debug.bin"])]
    )
    def test_lab_loading_ingests_under_the_runs_variant(
        self, main_mocks, contexts_at_close, flags, picked
    ):
        built: list[list[str]] = []

        def load_lab_and_ingest(*args, **kwargs):
            built.append(_ingest_variant_entries())  # ingest runs while the lab loads
            return main_mocks["lab"]

        main_mocks["load_lab"].side_effect = load_lab_and_ingest
        result = runner.invoke(app, ["--lab", "test_lab", *flags, "_main_probe"])
        assert result.exit_code == 0, result.output
        assert built, "the lab never loaded: the probe did not reach ingest"
        assert all(b == picked for b in built)
        assert [ctx.policy.variant for ctx in contexts_at_close] == [picked[0].split(".")[0]]

    def test_the_root_callback_fills_the_teardown_deadline_from_discovery(
        self, main_mocks, contexts_at_close
    ):
        result = runner.invoke(
            app, ["--lab", "test_lab", "_main_probe"], env={"OTTO_TEARDOWN_DEADLINE": "7.5"}
        )
        assert result.exit_code == 0, result.output
        assert [ctx.policy.teardown_deadline for ctx in contexts_at_close] == [7.5]

    def test_the_inline_lab_load_resets_too(self, real_main_mocks, contexts_at_close):
        """The root callback's inline lab load (``--show-lab``) registers one reset.

        ``real_main_mocks`` serves ``test_lab`` as ``TestLabLoading`` uses it;
        ``_invoke`` already selects it. ``--field`` moves the variant off its
        ``debug`` baseline, so a missing variant reset shows here too.
        """
        from otto import context

        baseline = (context.variant(), context.try_get_context())
        result = _invoke(["--field", "--show-lab"])
        assert result.exit_code == 0, result.output
        assert (context.variant(), context.try_get_context()) == baseline
        assert len(contexts_at_close) == 1


# ── --clear-autocomplete-cache (removed, 0.10.0 breaking) ────────────────────


class TestClearAutocompleteCacheRemoved:
    """The root escape hatch is gone -- cache management lives at `otto cache`."""

    def test_flag_no_longer_exists(self):
        """The removed flag is an unknown option to Typer, not a silent no-op."""
        result = runner.invoke(app, ["--clear-autocomplete-cache"])
        assert result.exit_code != 0
        assert "no such option" in result.output.lower()


# ── Project activation switches: the WIRING (-I / -E) ────────────────────────


class TestProjectSwitchWiring:
    """That -I/-E are CONNECTED, not merely that the parse helpers are correct.

    ``test_project_switches.py`` covers the three pure functions. Nothing there
    can tell whether the option is spelled ``-I``, whether Typer was actually
    given ``callback=parse_project_list``, whether the conflict check is still
    called, or whether the tuples reach the runtime context — every one of those
    can be deleted with that file still fully green. These drive the REAL root
    callback and the REAL ``ensure_lab_context`` through the ``_main_probe``
    leaf, so each of those seams has a witness.
    """

    @pytest.fixture(autouse=True)
    def _world_knows_these_names(self, main_mocks):
        """Let discovery find every project name these tests type.

        The preamble validates ``-I``/``-E`` against the discovered project set
        and exits 2 on a name nothing declares
        (``otto.cli.invoke.validate_project_switches``). ``main_mocks`` leaves
        that set empty, so without this every test below would stop at the
        validator with exit 2 and witness none of the wiring it exists for.
        Names are the NORMALIZED spellings the validator compares against.
        """
        del main_mocks  # set up first, so this world replaces its one project
        projects = [fake_project(n) for n in ("proj-a", "other-project", "a", "b", "c")]
        with patch("otto.bootstrap.bootstrap", lambda: bootstrap_stub(projects)):
            yield

    def _capture_root_options(self, monkeypatch):
        """Spy RootOptions, returning a dict that fills in with the built instance."""
        import otto.cli.invoke as invoke_mod

        captured: dict = {}
        real = invoke_mod.RootOptions

        # A SUBCLASS, not a wrapper function: the typed meta accessors
        # (invoke.root_options) isinstance-check the stash against this same
        # module global at call time, and a plain function there would make
        # isinstance raise TypeError inside the preamble.
        class _SpyOptions(real):
            def __init__(self, **kwargs):
                super().__init__(**kwargs)
                captured["opts"] = self

        # main() imports RootOptions from .invoke inside its body, so the
        # attribute is resolved at call time and patching the source works.
        monkeypatch.setattr("otto.cli.invoke.RootOptions", _SpyOptions)
        return captured

    def test_switches_reach_root_options_normalized(self, main_mocks, monkeypatch):
        """`-I`/`-E` are parsed by the callback and stored PEP-503-normalized.

        A user spelling is used on purpose: raw passthrough (a missing
        ``callback=``) and a renamed short option both fail here, and both are
        otherwise invisible.
        """
        captured = self._capture_root_options(monkeypatch)

        result = _invoke(["-I", "Proj.A", "-E", "other_project"])

        assert result.exit_code == 0, result.output
        opts = captured["opts"]
        assert opts.include_projects == ("proj-a",)
        assert opts.exclude_projects == ("other-project",)

    def test_long_spellings_reach_root_options_too(self, main_mocks, monkeypatch):
        captured = self._capture_root_options(monkeypatch)

        result = _invoke(["--include-projects", "a,b", "--exclude-projects", "c"])

        assert result.exit_code == 0, result.output
        assert captured["opts"].include_projects == ("a", "b")
        assert captured["opts"].exclude_projects == ("c",)

    def test_absent_switches_store_empty_tuples(self, main_mocks, monkeypatch):
        """The default is (), not None — Task 3 compares these tuples directly."""
        captured = self._capture_root_options(monkeypatch)

        result = _invoke([])

        assert result.exit_code == 0, result.output
        assert captured["opts"].include_projects == ()
        assert captured["opts"].exclude_projects == ()

    def test_switches_reach_the_runtime_context(self, main_mocks, contexts_at_close):
        """ensure_lab_context must thread both tuples onto the installed OttoContext.

        This is the seam where everything the parse layer produced actually
        meets ``otto.config.scope.active``. Dropping the two kwargs leaves every
        other test in the suite green.
        """
        result = _invoke(["-I", "Proj.A", "-E", "other_project"])

        assert result.exit_code == 0, result.output
        [ctx] = contexts_at_close
        assert ctx.include_projects == ("proj-a",)
        assert ctx.exclude_projects == ("other-project",)

    def test_the_context_sees_the_switches_through_the_predicate(
        self, main_mocks, contexts_at_close
    ):
        """End to end: a name typed at -E makes scope.active() say False.

        Asserts the CONSEQUENCE rather than the field, so the wiring is pinned
        to the thing it exists for.
        """
        from otto.config import scope

        result = _invoke(["-E", "other_project"])

        assert result.exit_code == 0, result.output
        [ctx] = contexts_at_close
        assert scope.active("other-project", ctx) is False
        assert scope.switched_off("other-project", ctx) is True
        assert scope.active("some-other-project", ctx) is True

    def test_an_unknown_name_stops_the_real_cli_at_two(self, main_mocks):
        """The preamble really calls the validator — not just a fake ctx in a unit test.

        Every other test in this class only needs the validator to PASS, so
        deleting ``validate_project_switches(ctx)`` from ``command_preamble``
        leaves them all green. This one needs it to have RUN.
        """
        result = _invoke(["-E", "ghost"])

        assert result.exit_code == 2
        assert "no project 'ghost'" in result.output

    def test_show_lab_validates_the_names_too(self, main_mocks):
        """``--show-lab`` short-circuits in the root callback and gets the same check.

        It never reaches ``command_preamble``, so the branch carries its own
        call; without it a typo'd name would surface as a confusing lab dump.
        """
        result = runner.invoke(app, ["--lab", "test_lab", "-E", "ghost", "--show-lab"])

        assert result.exit_code == 2
        assert "no project 'ghost'" in result.output

    def _world_with_one_broken_project(self, monkeypatch):
        """Install a discovered world where ``proj-a`` failed to load."""
        from otto.bootstrap import BootstrapError

        broken = fake_project("proj-a", root=Path("/projects/proj-a"), project_scope=None)
        monkeypatch.setattr(
            "otto.bootstrap.bootstrap",
            lambda: bootstrap_stub(
                [broken],
                errors=[
                    BootstrapError(
                        broken.root, source="project_a_init", cause=ImportError("paramiko")
                    )
                ],
            ),
        )

    def test_an_excluded_projects_bootstrap_error_does_not_fail_the_run(
        self, main_mocks, monkeypatch
    ):
        """The preamble hands *ctx* to the gate — otherwise this run would exit 1.

        Dropping the argument at that call site leaves every direct unit test
        of the gate green, because they pass their own ctx.
        """
        self._world_with_one_broken_project(monkeypatch)

        result = _invoke(["-E", "proj-a"])

        assert result.exit_code == 0, result.output

    def test_show_lab_demotes_an_excluded_projects_error_as_well(self, main_mocks, monkeypatch):
        """The ``--show-lab`` branch passes *ctx* to the gate too, not just to the validator."""
        self._world_with_one_broken_project(monkeypatch)

        result = runner.invoke(app, ["--lab", "test_lab", "-E", "proj-a", "--show-lab"])

        assert result.exit_code == 0, result.output

    def test_contradictory_switches_exit_two(self, main_mocks):
        """The conflict check still runs in the root callback (usage error = 2)."""
        result = _invoke(["-I", "proj-a", "-E", "proj-a"])

        assert result.exit_code == 2
        assert "proj-a" in result.output + result.stderr

    def test_whitespace_contradiction_exits_two_through_the_real_cli(self, main_mocks):
        """`-I "proj-a" -E " proj-a"` is one name twice — the CLI must refuse it.

        Only true while the parse callback strips before the check compares.
        """
        result = _invoke(["-I", "proj-a", "-E", " proj-a"])

        assert result.exit_code == 2
        assert "proj-a" in result.output + result.stderr


class TestEntryBoundaryRendersTheCoverageRefusal:
    """`entry()`'s OttoError frame routes a refusal through the table renderer.

    WHY A STRUCTURAL CHECK. The behaviour lives OUTSIDE `app()` -- the frame
    wraps the `app()` call in `entry()`, after bootstrap -- so no `CliRunner`
    invoke can reach it, and driving `entry()` for real would mean standing up
    a workspace and a lab just to provoke one error path. What the reader
    actually sees (the table, then one error line, with the plain listing not
    repeated under it) is pinned on real captured output in
    `tests/unit/cli/test_error_render.py`; this pins the one thing that file
    cannot -- that the frame is WIRED to it.

    It is honest about being a wiring check. It reddens when the call or its
    import is removed or renamed, which is the regression it exists for
    (`otto test NAMES --cov` refusing with a bare line and no table, because
    the refusal is raised from inside `run_tests`, which no leaf handler
    catches); it cannot redden for a rendering bug, and does not claim to.
    """

    _HELPER = "render_instrumentation_refusal"

    @staticmethod
    def _entry_tree():
        import ast
        import inspect
        import textwrap

        from otto.cli import main as main_module

        return ast.parse(textwrap.dedent(inspect.getsource(main_module.entry)))

    def test_the_ottoerror_frame_renders_through_the_refusal_helper(self):
        import ast

        handlers = [
            h
            for node in ast.walk(self._entry_tree())
            if isinstance(node, ast.Try)
            for h in node.handlers
            if isinstance(h.type, ast.Name) and h.type.id == "OttoError"
        ]
        assert handlers, "entry() no longer has an `except OttoError` frame to check"
        called = {
            node.func.id
            for handler in handlers
            for node in ast.walk(handler)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        }
        assert self._HELPER in called, (
            f"entry()'s OttoError frame no longer calls {self._HELPER}() -- "
            "a coverage refusal would print its headline with no verdict table"
        )
        assert "print_error" in called

    def test_the_helper_is_imported_inside_entry_and_still_exists(self):
        """A frame that calls a name it never imported is a NameError at the boundary.

        Both halves, because the import is function-local (the boundary is on
        the import-budget surface) and nothing else in the module would catch
        its loss.
        """
        import ast

        imported = {
            alias.name
            for node in ast.walk(self._entry_tree())
            if isinstance(node, ast.ImportFrom)
            for alias in node.names
        }
        assert self._HELPER in imported
        from otto.cli import invoke

        assert callable(getattr(invoke, self._HELPER, None))


class TestNoProjectFound:
    """A lab command with no project discovered at all says so, not "no [[lab.sources]]" (#677)."""

    def test_a_lab_command_with_no_project_exits_1_naming_ottopath(self, main_mocks, monkeypatch):
        monkeypatch.delenv("OTTOPATH", raising=False)
        monkeypatch.setattr("otto.bootstrap.bootstrap", lambda: bootstrap_stub([]))
        result = _invoke([])
        assert result.exit_code == 1, (result.output, result.exception)
        assert "error: no otto project found: OTTOPATH is unset" in result.output
        assert "[[lab.sources]]" not in result.output
        main_mocks["load_lab"].assert_not_called()
