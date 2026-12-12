"""otto test: one command, positional names (spec §3, §4.3, §4.6, §5.4)."""

import re
from pathlib import Path
from typing import Annotated

import pydantic
import pytest
import typer

from otto import options
from otto.params import OptionsCollisionError, register_options

_TREE_GLYPHS = "│├└─ "


def _ok():
    """A passing ``SuiteRunResult``, as a faked ``run_tests`` returns it."""
    from otto.suite.run import SuiteRunResult

    return SuiteRunResult(
        exit_code=0,
        junit_paths=[],
        stability_report=None,
        stability_unstable=False,
        output_dir=Path(),
    )


def _lines(output: str) -> list[str]:
    return [line.strip(_TREE_GLYPHS) for line in output.splitlines()]


@pytest.fixture
def captured_run(monkeypatch):
    """Replace ``run_tests`` with a recorder; return what each call received.

    Stands in for ``run_tests`` from its first act, exactly as
    ``tests/unit/cli/test_test.py``'s ``capture_cov`` does: the real preflight
    (:func:`otto.suite.run.prepare_run`) lives inside ``run_tests``, so a test
    asserting on its side effect (e.g. ``--overwrite-cov-dir`` actually
    clearing a directory) needs it to run even with ``run_tests`` faked.
    """
    from otto.params import get_options, verb_option_classes

    calls: list[dict] = []

    def fake(names, **kw):
        from otto.suite.run import prepare_run

        prepare_run(kw["run_options"])
        # What a test of the run reads for each `test` class.
        read = {origin.cls: get_options(origin.cls) for origin in verb_option_classes("test")}
        calls.append({"names": list(names), "read": read, **kw})
        return _ok()

    monkeypatch.setattr("otto.suite.run.run_tests", fake)
    return calls


# ── Names, flags and the usage rule ─────────────────────────────────────────


def test_names_run_and_flags_mix_freely(otto_test_cli, one_project):
    one_project(files={"tests/test_a.py": "def test_one(): pass\ndef test_two(): pass\n"})
    result = otto_test_cli(["test", "test_one", "--no-random", "test_two"])
    assert result.exit_code == 0, result.output


def test_names_and_run_flags_reach_run_tests(otto_test_cli, captured_run):
    result = otto_test_cli(["test", "test_one", "--iterations", "3", "TestB::test_x", "-m", "slow"])
    assert result.exit_code == 0, result.output
    (call,) = captured_run
    assert call["names"] == ["test_one", "TestB::test_x"]
    assert call["run_options"].iterations == 3
    assert call["run_options"].markers == "slow"


def test_markers_alone_select(otto_test_cli, captured_run):
    assert otto_test_cli(["test", "-m", "slow"]).exit_code == 0
    assert captured_run[0]["names"] == []


def test_no_names_and_no_marker_is_a_usage_error(otto_test_cli, captured_run):
    """A bare ``otto test`` runs nothing, and the error names the way to run everything."""
    result = otto_test_cli(["test"])
    assert result.exit_code == 2
    assert "needs a test name, -m EXPR, or --all to run every test" in result.output
    assert captured_run == []


def test_all_alone_asks_run_tests_for_every_test(otto_test_cli, captured_run):
    result = otto_test_cli(["test", "--all", "--iterations", "2"])
    assert result.exit_code == 0, result.output
    (call,) = captured_run
    assert call["names"] == []
    assert call["all_tests"] is True
    assert call["run_options"].markers == ""
    assert call["run_options"].iterations == 2


def test_all_runs_every_test(otto_test_cli, one_project):
    """``--all`` through the real ``run_tests``: every test of every file runs."""
    one_project(
        files={
            "tests/test_a.py": "def test_one(): pass\n",
            "tests/test_b.py": "def test_two(): assert False\n",
        }
    )
    result = otto_test_cli(["test", "--all"])
    # test_two fails: a run that reached it, so every file ran. The run's own
    # exit, not an exception that also exits 1.
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "1 failed, 1 passed" in result.output


def test_a_named_run_does_not_ask_for_every_test(otto_test_cli, captured_run):
    assert otto_test_cli(["test", "test_one"]).exit_code == 0
    assert captured_run[0]["all_tests"] is False


@pytest.mark.parametrize(
    "args",
    [
        ["--all", "test_one"],
        ["--all", "-m", "slow"],
        ["--list-tests", "--all", "test_one"],
        ["--list-tests", "--all", "-m", "slow"],
    ],
    ids=["names", "marker", "list-names", "list-marker"],
)
def test_all_beside_a_selection_is_a_usage_error(otto_test_cli, captured_run, args):
    """``--all`` with names or ``-m`` would ignore them: refused, listing or running."""
    result = otto_test_cli(["test", *args])
    assert result.exit_code == 2, result.output
    assert "--all runs every test: give it no test names and no -m" in result.output
    assert captured_run == []


def test_all_lists_every_test(otto_test_cli, one_project):
    one_project(files={"tests/test_a.py": "def test_one(): pass\ndef test_two(): pass\n"})
    result = otto_test_cli(["test", "--list-tests", "--all"])
    assert result.exit_code == 0, result.output
    lines = _lines(result.output)
    assert "test_one" in lines
    assert "test_two" in lines


def test_help_shows_all(otto_test_cli):
    result = otto_test_cli(["test", "--help"])
    assert result.exit_code == 0, result.output
    assert "--all" in result.output
    assert "Run every test" in result.output


@pytest.fixture
def preamble_calls(monkeypatch):
    """Record every ``command_preamble`` / ``ensure_lab_session`` call, calling through."""
    from otto.cli import invoke

    calls: list[str] = []
    for name in ("command_preamble", "ensure_lab_session"):
        real = getattr(invoke, name)

        def spy(*args, _real=real, _name=name, **kwargs):
            calls.append(_name)
            return _real(*args, **kwargs)

        monkeypatch.setattr(invoke, name, spy)
    return calls


def test_the_preamble_spy_sees_a_real_run(otto_test_cli, one_project, captured_run, preamble_calls):
    """The control for the two parse-time tests below: a run DOES reach the preamble.

    (The harness's spec is lab-free, so the preamble itself skips
    ``ensure_lab_session`` here; the preamble call is the one that matters.)
    """
    one_project(files={"tests/test_d.py": "def test_d(): pass\n"})
    assert otto_test_cli(["test", "test_d"]).exit_code == 0
    assert "command_preamble" in preamble_calls


def test_the_usage_error_needs_no_lab(otto_test_cli, preamble_calls):
    """Checked at parse time, before the preamble could load a lab or make a run dir."""
    result = otto_test_cli(["test"], lab=None)
    assert result.exit_code == 2
    assert "needs a test name, -m EXPR, or --all" in result.output
    assert preamble_calls == []


def test_list_tests_never_reaches_the_preamble(otto_test_cli, one_project, preamble_calls):
    one_project(files={"tests/test_d.py": "def test_d(): pass\n"})
    result = otto_test_cli(["test", "--list-tests"], lab=None)
    assert result.exit_code == 0, result.output
    assert preamble_calls == []


def test_seed_with_no_random_is_a_usage_error(otto_test_cli, captured_run):
    result = otto_test_cli(["test", "--no-random", "--seed", "7", "test_x"])
    assert result.exit_code == 2
    assert "--seed" in result.output
    assert "--no-random" in result.output
    assert captured_run == []


def test_out_of_range_stability_threshold_is_a_usage_error(otto_test_cli, captured_run):
    result = otto_test_cli(["test", "--iterations", "2", "--threshold", "-1", "test_x"])
    assert result.exit_code == 2, result.output
    assert "--threshold" in result.output
    assert captured_run == []


def test_no_cov_with_a_coverage_destination_is_a_usage_error(otto_test_cli, captured_run):
    result = otto_test_cli(["test", "--no-cov", "--cov-report", "test_x"])
    assert result.exit_code == 2
    assert "--no-cov" in result.output
    assert captured_run == []


def test_unknown_name_suggests(otto_test_cli, one_project):
    one_project(files={"tests/test_u.py": "def test_reboot(): pass\n"})
    result = otto_test_cli(["test", "test_rebot"])
    assert result.exit_code == 2
    rendered = " ".join(line.strip("│ ") for line in result.output.splitlines())
    assert "did you mean: test_reboot" in rendered
    assert "Invalid value for NAMES" in rendered


def test_no_match_is_a_red_line_and_exit_1(otto_test_cli, monkeypatch):
    from otto.suite.run import NoTestsMatchedError

    def fake(names, **kw):
        raise NoTestsMatchedError("No tests matched the selection.")

    monkeypatch.setattr("otto.suite.run.run_tests", fake)
    result = otto_test_cli(["test", "-m", "nothing"])
    assert result.exit_code == 1
    assert "No tests matched the selection." in result.output


def test_a_failing_run_exits_with_its_code(otto_test_cli, monkeypatch):
    import dataclasses

    monkeypatch.setattr(
        "otto.suite.run.run_tests", lambda names, **kw: dataclasses.replace(_ok(), exit_code=1)
    )
    assert otto_test_cli(["test", "test_x"]).exit_code == 1


def test_a_monitor_refusal_at_run_time_exits_4(otto_test_cli, one_project, monkeypatch):
    """``--monitor`` over a lab with nothing to sample stops the run with pytest's usage code.

    The whole chain is real: the plugin's session fixture refuses through
    ``pytest.exit``, the in-process session returns its code, ``run_tests``
    folds it into the run's exit code and the command hands that to typer.
    Only the fleet walk is stubbed, to an empty lab.
    """
    one_project(files={"tests/test_m.py": "def test_m(): pass\n"})
    monkeypatch.setattr("otto.fleet.all_hosts", lambda *a, **kw: iter([]))
    result = otto_test_cli(["test", "test_m", "--monitor"])
    assert result.exit_code == pytest.ExitCode.USAGE_ERROR == 4, result.output
    assert "--monitor: No hosts available in the active lab" in result.output


def test_overwrite_cov_dir_reaches_run_options(otto_test_cli, captured_run, tmp_path):
    run = tmp_path / "run"
    (run / "cov").mkdir(parents=True)
    (run / "cov" / "old").write_text("x")
    (run / "keep.txt").write_text("x")
    result = otto_test_cli(["test", "--cov-dir", str(run), "--overwrite-cov-dir", "test_c"])
    assert result.exit_code == 0, result.output
    assert captured_run[0]["run_options"].overwrite_cov_dir is True
    assert list((run / "cov").iterdir()) == []
    assert (run / "keep.txt").exists()


@pytest.mark.parametrize("alias", ["to-run-dir", "to-report-dir"])
def test_a_symlinked_cov_leaf_is_a_usage_error_and_clears_nothing(
    otto_test_cli, captured_run, tmp_path, alias
):
    run = tmp_path / "e2e"
    run.mkdir()
    args = ["test", "--cov-dir", str(run), "--overwrite-cov-dir", "test_c"]
    if alias == "to-run-dir":
        planted = run / "keep.txt"
        (run / "cov").symlink_to(run)
    else:
        (run / "report").mkdir()
        planted = run / "report" / "index.html"
        (run / "cov").symlink_to(run / "report")
        args += ["--cov-report-dir", str(run / "report"), "--overwrite-cov-report-dir"]
    planted.write_text("original")
    result = otto_test_cli(args)
    flat = " ".join(result.output.replace("│", " ").split())
    assert result.exit_code == 2
    assert "--cov-dir target" in flat
    assert "is a symlink" in flat
    assert captured_run == []
    assert planted.exists()


def test_the_run_goes_to_the_contexts_output_dir(otto_test_cli, captured_run, tmp_path):
    assert otto_test_cli(["test", "test_x"]).exit_code == 0
    assert captured_run[0]["output_dir"] == tmp_path / "otto-out"


# ── Test-verb options ────────────────────────────────────────────────────────


def test_a_verb_option_is_a_flag_and_reaches_ctx_options(otto_test_cli, one_project):
    @options
    class FirmwareOpts:
        firmware: str = "latest"

    register_options(FirmwareOpts, verbs=["test"])
    one_project(
        files={
            "tests/test_f.py": (
                "from otto.params import verb_option_classes\n"
                "def test_f(ctx):\n"
                "    (o,) = verb_option_classes('test')\n"
                "    assert ctx.options(o.cls).firmware == '2.1'\n"
            )
        }
    )
    assert "--firmware" in otto_test_cli(["test", "--help"]).output
    result = otto_test_cli(["test", "--firmware", "2.1", "test_f"])
    assert result.exit_code == 0, result.output


def test_the_prepared_instances_are_what_run_tests_reads(otto_test_cli, monkeypatch):
    """The ``run_tests`` double reads the class and gets the prepared instance; no ``options=``."""
    import otto

    @options
    class FirmwareOpts:
        firmware: str = "latest"

    register_options(FirmwareOpts, verbs=["test"])
    calls: list[dict] = []

    def fake(names, **kw):
        calls.append({"names": list(names), "read": otto.get_options(FirmwareOpts), **kw})
        return _ok()

    monkeypatch.setattr("otto.suite.run.run_tests", fake)
    assert otto_test_cli(["test", "test_x", "--firmware", "2.1"]).exit_code == 0
    (call,) = calls
    assert "options" not in call
    assert isinstance(call["read"], FirmwareOpts)
    assert call["read"].firmware == "2.1"


def test_a_bad_verb_option_value_is_a_usage_error(otto_test_cli, captured_run):
    """A value click accepts but the options class's constraint refuses: exit 2, nothing run."""

    @options
    class CountOpts:
        count: int = pydantic.Field(default=1, gt=0)

    register_options(CountOpts, verbs=["test"])
    result = otto_test_cli(["test", "test_x", "--count", "0"])
    assert result.exit_code == 2
    assert "greater than 0" in " ".join(result.output.replace("│", " ").split())
    assert captured_run == []


def _collision(otto_test_cli) -> str:
    """The collision ``otto test --help`` stops on, from its own parse."""
    result = otto_test_cli(["test", "--help"])
    assert isinstance(result.exception, OptionsCollisionError), result.output
    return str(result.exception)


def test_a_verb_option_named_like_a_run_flag_fails_before_any_test(otto_test_cli):
    @options
    class Clash:
        seed: int = 0

    register_options(Clash, verbs=["test"])
    assert "otto test's --seed" in _collision(otto_test_cli)


def test_a_collision_names_the_flag_actually_typed(otto_test_cli):
    """``random_order`` is the ``--random`` flag, not a ``--random-order``."""

    @options
    class Clash:
        random_order: bool = False

    register_options(Clash, verbs=["test"])
    assert "otto test's --random;" in _collision(otto_test_cli)


def test_a_verb_option_spelled_like_a_run_flag_fails_before_any_test(otto_test_cli):
    """``shuffle`` spelled ``--random`` would shadow ``otto test``'s ``--random/--no-random``."""

    @options
    class Clash:
        shuffle: Annotated[bool, typer.Option("--random")] = False

    register_options(Clash, verbs=["test"])
    said = _collision(otto_test_cli)
    assert re.search(r"flag --random of field 'shuffle'.*collides with otto test's --random", said)


def test_a_verb_option_flagged_all_collides_with_otto_test_s_all(otto_test_cli):
    """A field ``all`` is typed ``--all``, the flag that runs every test."""

    @options
    class Clash:
        all: bool = False

    register_options(Clash, verbs=["test"])
    said = _collision(otto_test_cli)
    assert re.search(r"flag --all of field 'all'.*collides with otto test's --all", said)


def test_a_verb_option_named_names_collides(otto_test_cli):
    @options
    class Clash:
        names: str = ""

    register_options(Clash, verbs=["test"])
    assert "otto test's NAMES" in _collision(otto_test_cli)


# ── --list-tests ─────────────────────────────────────────────────────────────


def test_list_tests_groups_and_needs_no_lab(otto_test_cli, one_project, tmp_path):
    one_project(
        files={
            "tests/test_g.py": "class TestG:\n    def test_1(self): pass\ndef test_plain(): pass\n"
        }
    )
    result = otto_test_cli(["test", "--list-tests"], lab=None)
    assert result.exit_code == 0, result.output
    lines = _lines(result.output)
    assert lines.index("test_g.py") < lines.index("TestG") < lines.index("test_1")
    assert "test_plain" in lines
    assert not list(tmp_path.glob("**/test/*"))


def test_list_tests_keeps_nested_directories_and_classes(otto_test_cli, one_project):
    one_project(
        files={
            "tests/router/test_basic.py": (
                "class TestOuter:\n    class TestInner:\n        def test_deep(self): pass\n"
            )
        }
    )
    result = otto_test_cli(["test", "--list-tests"], lab=None)
    assert result.exit_code == 0, result.output
    lines = _lines(result.output)
    order = [
        lines.index(x) for x in ("router/test_basic.py", "TestOuter", "TestInner", "test_deep")
    ]
    assert order == sorted(order)


def test_list_tests_with_an_unknown_name_suggests_like_a_run(otto_test_cli, one_project):
    """A typo'd name is refused with the run's did-you-mean, not answered with an empty tree."""
    one_project(files={"tests/test_h.py": "def test_alpha(): pass\ndef test_beta(): pass\n"})
    result = otto_test_cli(["test", "--list-tests", "test_alhpa", "test_beta"], lab=None)
    assert result.exit_code == 2
    flat = " ".join(result.output.replace("│", " ").split())
    assert "'test_alhpa' (did you mean: test_alpha" in flat
    assert "test_h.py" not in _lines(result.output)


def test_list_tests_filters_by_names_and_markers(otto_test_cli, one_project):
    one_project(
        files={
            "tests/test_h.py": (
                "import pytest\n"
                "class TestH:\n"
                "    @pytest.mark.slow\n"
                "    def test_a(self): pass\n"
                "    def test_b(self): pass\n"
                "def test_c(): pass\n"
            ),
            "pyproject.toml": "[tool.pytest.ini_options]\nmarkers = ['slow']\n",
        }
    )
    named = _lines(otto_test_cli(["test", "--list-tests", "TestH"], lab=None).output)
    assert "test_a" in named
    assert "test_b" in named
    assert "test_c" not in named
    marked = _lines(otto_test_cli(["test", "--list-tests", "-m", "slow"], lab=None).output)
    assert "test_a" in marked
    assert "test_b" not in marked
    assert "test_c" not in marked


def test_list_tests_never_reaches_run_tests(otto_test_cli, one_project, captured_run):
    one_project(files={"tests/test_l.py": "def test_l(): pass\n"})
    assert otto_test_cli(["test", "--list-tests", "test_l"]).exit_code == 0
    assert captured_run == []


# ── The dry run ──────────────────────────────────────────────────────────────


def test_dry_run_never_reaches_run_tests(otto_test_cli, one_project, captured_run):
    one_project(files={"tests/test_d.py": "def test_d(): pass\n"})
    result = otto_test_cli(["-n", "test", "test_d"])
    assert result.exit_code == 0, result.output
    assert captured_run == []
    assert "would run: otto test test_d" in result.output


def test_a_dry_run_of_all_shows_every_test(otto_test_cli, one_project, captured_run):
    one_project(files={"tests/test_d.py": "def test_d(): pass\ndef test_e(): pass\n"})
    result = otto_test_cli(["-n", "test", "--all"])
    assert result.exit_code == 0, result.output
    assert captured_run == []
    assert "would run: otto test --all" in result.output
    lines = _lines(result.output)
    assert "test_d" in lines
    assert "test_e" in lines


@pytest.mark.parametrize("flag", ["--cov-dir", "--cov-report-dir"])
def test_a_dry_run_neither_clears_nor_creates_a_destination(
    otto_test_cli, one_project, tmp_path, flag
):
    """`-n` validates a destination as a run would, and never touches it."""
    one_project(files={"tests/test_d.py": "def test_d(): pass\n"})
    full = tmp_path / "full"
    held = full / "cov" if flag == "--cov-dir" else full
    held.mkdir(parents=True)
    (held / "keep.txt").write_text("keep")
    overwrite = f"--overwrite-{flag.lstrip('-')}"
    result = otto_test_cli(["-n", "test", "test_d", flag, str(full), overwrite])
    assert result.exit_code == 0, result.output
    assert (held / "keep.txt").read_text() == "keep"

    missing = tmp_path / "missing" / "deeper"
    result = otto_test_cli(["-n", "test", "test_d", flag, str(missing)])
    assert result.exit_code == 0, result.output
    assert not (tmp_path / "missing").exists()


@pytest.mark.parametrize("flag", ["--cov-dir", "--cov-report-dir"])
def test_a_dry_run_refuses_a_full_destination_like_a_run(
    otto_test_cli, one_project, tmp_path, flag
):
    one_project(files={"tests/test_d.py": "def test_d(): pass\n"})
    full = tmp_path / "full"
    held = full / "cov" if flag == "--cov-dir" else full
    held.mkdir(parents=True)
    (held / "keep.txt").write_text("keep")
    result = otto_test_cli(["-n", "test", "test_d", flag, str(full)])
    assert result.exit_code == 2
    assert f"--overwrite-{flag.lstrip('-')}" in " ".join(result.output.replace("│", " ").split())
    assert (held / "keep.txt").exists()


@pytest.mark.parametrize("dry", [False, True], ids=["run", "dry-run"])
def test_a_directory_as_results_is_a_usage_error_before_any_test(
    otto_test_cli, one_project, captured_run, tmp_path, dry
):
    """``--results DIR`` exits 2 naming the flag, from the run and the dry run (#1661)."""
    one_project(files={"tests/test_d.py": "def test_d(): pass\n"})
    target = tmp_path / "resdir"
    target.mkdir()
    argv = ["test", "test_d", "--results", str(target)]
    result = otto_test_cli(["-n", *argv] if dry else argv)
    flat = " ".join(result.output.replace("│", " ").split())
    assert result.exit_code == 2, result.output
    assert "--results" in flat
    assert "is a directory" in flat
    assert captured_run == []  # the preflight refused before run_tests recorded a run
    assert list(target.iterdir()) == []


def test_a_dry_run_refuses_a_directory_at_a_projects_fanned_out_results(
    otto_test_cli, two_projects, captured_run, tmp_path
):
    """Over two projects ``--results out/r.xml`` writes ``r_project_a.xml`` and
    ``r_project_b.xml``, never ``r.xml``; ``-n`` checks the files the run would
    write, so a directory at one of them is refused there too (#1661)."""
    test = {"tests/test_d.py": "def test_d(): pass\n"}
    two_projects(a=test, b=test)
    (tmp_path / "out" / "r_project_b.xml").mkdir(parents=True)
    results = str(tmp_path / "out" / "r.xml")
    result = otto_test_cli(["-n", "test", "--all", "--results", results])
    flat = " ".join(result.output.replace("│", " ").split())
    assert result.exit_code == 2, result.output
    assert "r_project_b.xml is a directory" in flat
    assert captured_run == []


def test_a_directory_at_the_unsuffixed_results_is_no_refusal_over_two_projects(
    otto_test_cli, two_projects, tmp_path
):
    """A multi-project run never writes ``PATH`` itself, so a directory there
    is none of its business (#1661); test_run_api covers the run itself."""
    test = {"tests/test_d.py": "def test_d(): pass\n"}
    two_projects(a=test, b=test)
    (tmp_path / "out" / "r.xml").mkdir(parents=True)
    results = str(tmp_path / "out" / "r.xml")
    result = otto_test_cli(["-n", "test", "--all", "--results", results])
    assert result.exit_code == 0, result.output


def test_only_the_results_refusal_becomes_a_usage_error(otto_test_cli, one_project, monkeypatch):
    """Another field refusal raised during the run (a reused cov dir's
    CoverageInputError) is the run's own error, not exit 2 "Invalid value"."""
    from otto.coverage.errors import CoverageInputError

    def fake(names, **kw):
        raise CoverageInputError("cov dir holds another run's capture", field="cov_dirs")

    monkeypatch.setattr("otto.suite.run.run_tests", fake)
    one_project(files={"tests/test_d.py": "def test_d(): pass\n"})
    result = otto_test_cli(["test", "test_d"])
    assert result.exit_code != 2, result.output
    assert "Invalid value" not in result.output


def test_a_dry_run_writes_no_results_or_monitor_file(otto_test_cli, one_project, tmp_path):
    one_project(files={"tests/test_d.py": "def test_d(): pass\n"})
    results = tmp_path / "out" / "junit.xml"
    monitor = tmp_path / "mon" / "m.json"
    result = otto_test_cli(
        ["-n", "test", "test_d", "--results", str(results), "--monitor-output", str(monitor)]
    )
    assert result.exit_code == 0, result.output
    assert not (tmp_path / "out").exists()
    assert not (tmp_path / "mon").exists()


def test_dry_run_echoes_an_off_switch(otto_test_cli, one_project):
    """`--no-random` turns a default-on flag off; the echo must say so, not drop it."""
    one_project(files={"tests/test_d.py": "def test_d(): pass\n"})
    result = otto_test_cli(["-n", "test", "test_d", "--no-random"])
    assert result.exit_code == 0, result.output
    assert "would run: otto test test_d --no-random" in result.output


def test_dry_run_shows_every_resolved_verb_option(otto_test_cli, one_project):
    @options
    class FirmwareOpts:
        firmware: str = "latest"
        retries: int = 3

    register_options(FirmwareOpts, verbs=["test"])
    one_project(files={"tests/test_d.py": "def test_d(): pass\n"})
    result = otto_test_cli(["-n", "test", "test_d", "--firmware", "2.1"])
    assert result.exit_code == 0, result.output
    assert "options:" in result.output
    assert "FirmwareOpts: firmware='2.1', retries=3" in result.output


def test_dry_run_validates_verb_options_as_a_run_would(otto_test_cli, one_project):
    """The options class's own constraint, not click's type check, refuses under -n too."""

    @options
    class CountOpts:
        count: int = pydantic.Field(default=1, gt=0)

    register_options(CountOpts, verbs=["test"])
    one_project(files={"tests/test_d.py": "def test_d(): pass\n"})
    result = otto_test_cli(["-n", "test", "test_d", "--count", "0"])
    assert result.exit_code == 2
    assert "greater than 0" in " ".join(result.output.replace("│", " ").split())
    assert "pytest collected these tests" not in result.output


def test_dry_run_masks_secret_and_repr_false_fields(otto_test_cli, one_project):

    @options
    class Creds:
        token: Annotated[pydantic.SecretStr, typer.Option()] = pydantic.SecretStr("")
        note: Annotated[str, typer.Option()] = pydantic.Field(default="", repr=False)

    register_options(Creds, verbs=["test"])
    one_project(files={"tests/test_d.py": "def test_d(): pass\n"})
    result = otto_test_cli(["-n", "test", "test_d", "--token", "hunter2", "--note", "sekrit"])
    assert result.exit_code == 0, result.output
    assert "hunter2" not in result.output
    assert "sekrit" not in result.output
    assert "token=<hidden>" in result.output
    assert "note=<hidden>" in result.output
    assert "--token <hidden>" in result.output
    assert "--note <hidden>" in result.output


def _secret_default_class():

    @options
    class Vault:
        token: Annotated[pydantic.SecretStr, typer.Option()] = pydantic.SecretStr("dflt")

    return Vault


def test_a_secret_default_reaches_the_test_as_its_value(otto_test_cli, one_project, captured_run):
    """Typer used to render the default through str(): the test got '**********'."""
    vault = _secret_default_class()
    register_options(vault, verbs=["test"])
    one_project(files={"tests/test_d.py": "def test_d(): pass\n"})
    result = otto_test_cli(["test", "test_d"])
    assert result.exit_code == 0, result.output
    [call] = captured_run
    assert call["read"][vault].token.get_secret_value() == "dflt"

    captured_run.clear()
    result = otto_test_cli(["test", "test_d", "--token", "typed"])
    assert result.exit_code == 0, result.output
    assert captured_run[0]["read"][vault].token.get_secret_value() == "typed"


def test_an_untyped_secret_flag_is_not_echoed(otto_test_cli, one_project):
    register_options(_secret_default_class(), verbs=["test"])
    one_project(files={"tests/test_d.py": "def test_d(): pass\n"})
    result = otto_test_cli(["-n", "test", "test_d"])
    assert result.exit_code == 0, result.output
    assert "would run: otto test test_d\n" in result.output
    assert "dflt" not in result.output
    assert "token=<hidden>" in result.output
    help_text = otto_test_cli(["test", "--help"], lab=None).output
    assert "dflt" not in help_text
    assert "*****" not in help_text


def test_cov_help_says_what_auto_looks_for(otto_test_cli, monkeypatch):
    """`test --help` explains what `--cov` auto-detects, whole, in an 80-column terminal.

    Rendered, not read off the option: the help column is about 19 cells wide,
    and a long hyphenated token there is cut to an ellipsis.
    """
    monkeypatch.setenv("COLUMNS", "80")
    out = otto_test_cli(["test", "--help"], lab=None).output
    flat = " ".join(out.replace("│", " ").split())
    assert "on when a product built with coverage counters is detected" in flat


def test_dry_run_probe_announces_even_with_no_hosts(otto_test_cli, one_project, monkeypatch):
    """A previewing leaf never drops ``--probe``: its announcement prints, no hosts included."""
    from otto.cli.probe import PROBE_NO_HOSTS

    monkeypatch.setattr("otto.cli.invoke.probe_requested", lambda ctx: True)
    one_project(files={"tests/test_d.py": "def test_d(): pass\n"})
    result = otto_test_cli(["-n", "test", "test_d"])
    assert result.exit_code == 0, result.output
    assert PROBE_NO_HOSTS in result.output
    assert result.output.index(PROBE_NO_HOSTS) < result.output.index("would run:")


def test_the_leaf_previews_and_finishes_its_own_dry_run():
    from otto.cli import test as cli_test
    from otto.cli.invoke import DRY_RUN_PREVIEW_ATTR, OWN_OPTIONS_ATTR

    leaf = cli_test.test_app.registered_commands[0].callback
    assert getattr(leaf, DRY_RUN_PREVIEW_ATTR) is True
    assert getattr(leaf, OWN_OPTIONS_ATTR).finishes_dry_run is True


# ── The command's shape ──────────────────────────────────────────────────────


def test_the_command_is_one_leaf_with_the_documented_help():
    import typer.main

    from otto.cli import test as cli_test
    from otto.cli.builtin_commands import register_builtin_commands
    from otto.cli.registry import CLI_COMMANDS

    register_builtin_commands()
    spec = CLI_COMMANDS.get("test")
    assert spec.loader == "otto.cli.test:test_app"
    assert spec.help == "Run tests by name, by marker expression, or all of them."
    assert not spec.async_leaves
    command = typer.main.get_command(cli_test.test_app)
    assert isinstance(command, cli_test._OttoTestCommand)
    assert not hasattr(command, "commands")


def test_test_app_is_built_on_each_access():
    from otto.cli import test as cli_test

    assert cli_test.test_app is not cli_test.test_app


def test_help_lists_names_and_run_flags(otto_test_cli):
    result = otto_test_cli(["test", "--help"], lab=None)
    assert result.exit_code == 0
    for flag in ("NAMES", "--markers", "--iterations", "--list-tests", "--cov", "--monitor"):
        assert flag in result.output
    for gone in ("--tests", "--list-suites"):
        assert gone not in result.output


def test_help_states_the_interval_floor_as_the_errors_do(otto_test_cli, monkeypatch):
    """``1.0s``, as ``otto monitor --help`` and the refusal both spell it — never ``1s``."""
    from tests.unit.cli.conftest import _flat

    monkeypatch.setenv("COLUMNS", "300")
    result = otto_test_cli(["test", "--help"], lab=None)
    assert result.exit_code == 0
    assert "Sampling interval for --monitor (at least 1.0s)." in _flat(result.output)


def test_the_cache_records_a_test_classs_flags_and_the_fast_path_offers_them(monkeypatch):
    """A class covering ``otto test`` is a recorded candidate, offered again from the cache.

    The fast path reads the recorded rows (``completion_candidates`` with a
    snapshot that holds them); nothing is resolved.
    """
    from otto.cli import test as cli_test
    from otto.cli.invoke import OWN_OPTIONS_ATTR, completion_candidates
    from otto.cli.registry import collect_option_candidates
    from otto.params import options_key

    @options
    class Firmware:
        firmware: str = "latest"
        retries: Annotated[int, typer.Option("--retries", help="How often.")] = 3

    register_options(Firmware, verbs=["test"])
    recorded = collect_option_candidates()
    key = options_key(Firmware)
    assert {"key": key, "project": None, "entries": ["test"]} in recorded["uses"]
    rows = {row["name"]: row for row in recorded["rows"][key]}
    assert (rows["firmware"]["flags"], rows["retries"]["flags"]) == (["--firmware"], ["--retries"])
    monkeypatch.setattr(
        "otto.registry.get_completion_names", lambda: {"option_candidates": recorded}
    )
    monkeypatch.setattr(
        "otto.cli.invoke.resolve_registration", lambda r: pytest.fail("resolved on a warm TAB")
    )
    own = getattr(cli_test.test_app.registered_commands[0].callback, OWN_OPTIONS_ATTR)
    (candidate,) = [c for c in completion_candidates(["test"], own, covered=True) if c.key == key]
    assert {opt for p in candidate.params for opt in p.opts} == {"--firmware", "--retries"}


def test_a_colliding_test_class_is_still_recorded_and_stops_the_command(otto_test_cli):
    """A TAB may over-offer; only ``otto test``'s own parse reports the clash."""
    from otto.cli.registry import collect_option_candidates
    from otto.params import options_key

    @options
    class Clash:
        seed: int = 1

    register_options(Clash, verbs=["test"])
    rows = collect_option_candidates()["rows"][options_key(Clash)]
    assert [row["name"] for row in rows] == ["seed"]
    assert "otto test's --seed" in _collision(otto_test_cli)


@pytest.mark.parametrize(
    "argv",
    [
        ["test"],
        ["test", "--no-random", "--seed", "7", "test_x"],
        ["test", "--no-cov", "--cov-report", "test_x"],
        ["test", "--list-tests", "test_nope"],
    ],
    ids=["no-name", "seed-no-random", "no-cov-contradiction", "list-unknown"],
)
def test_a_parse_time_usage_error_prints_usage_and_try(otto_test_cli, one_project, argv):
    """Like click's own usage errors: the Usage line and the Try-help hint, not the panel alone."""
    one_project(files={"tests/test_d.py": "def test_d(): pass\n"})
    result = otto_test_cli(argv, lab=None)
    assert result.exit_code == 2
    flat = " ".join(result.output.replace("│", " ").split())
    assert "Usage: otto test" in flat
    assert "Try 'otto test -h' for help" in flat


def _probe_options():
    """The reviewer's probe shape: a plain flag, a SecretStr, and two ``repr=False`` defaults."""

    @options
    class Probe:
        firmware: Annotated[str, typer.Option(help="Firmware.")] = "latest"
        token: Annotated[pydantic.SecretStr, typer.Option()] = pydantic.SecretStr("S3CR3T-TOKEN")
        note: Annotated[str, typer.Option(help="Hidden note.")] = pydantic.Field(
            default_factory=lambda: "S3CR3T-FROM-FACTORY", repr=False
        )
        plain: str = pydantic.Field(default="S3CR3T-PLAIN", repr=False)

    return Probe


def test_no_sensitive_default_reaches_the_cache_or_the_help(otto_test_cli):
    """A repr=False or secret default is never written to the cache file, nor shown by --help."""
    import json

    from otto.cli.registry import collect_option_candidates

    register_options(_probe_options(), verbs=["test"])
    cached = collect_option_candidates()
    assert "S3CR3T" not in json.dumps(cached)
    help_text = otto_test_cli(["test", "--help"], lab=None).output
    assert "S3CR3T" not in help_text
    assert "latest" in help_text, "a plain default still shows"


def test_a_secret_flag_keeps_every_other_flag_cached():
    """One SecretStr field used to drop the verb's whole flag list."""
    from otto.cli.registry import collect_option_candidates
    from otto.params import options_key

    probe = _probe_options()
    register_options(probe, verbs=["test"])
    cached = {row["name"]: row for row in collect_option_candidates()["rows"][options_key(probe)]}
    assert set(cached) == {"firmware", "token", "note", "plain"}
    assert cached["token"]["takes_value"] is True


def test_a_rewriting_validator_runs_once_under_otto_test(otto_test_cli, one_project):
    """The class is built once per command: a validator that rewrites its value is not reapplied."""

    @options
    class Scaled:
        level: int = 1

        def __post_init__(self) -> None:
            type(self).built.append(self.level)
            self.level = self.level * 10

    Scaled.built = []  # ty: ignore[unresolved-attribute]
    register_options(Scaled, verbs=["test"])
    one_project(
        files={
            "tests/test_s.py": (
                "import otto\n"
                "from otto.params import verb_option_classes\n"
                "def test_s():\n"
                "    (o,) = verb_option_classes('test')\n"
                "    assert otto.get_options(o.cls).level == 20\n"
            )
        }
    )
    result = otto_test_cli(["test", "--level", "2", "test_s"])
    assert result.exit_code == 0, result.output
    assert Scaled.built == [2]  # ty: ignore[unresolved-attribute]


def test_otto_tests_own_flags_never_enter_the_values(otto_test_cli, monkeypatch):
    """``--iterations`` is a run flag: an unregistered class with that field keeps its default."""
    import otto

    @options
    class Iter:
        iterations: int = 1

    reads: list[int] = []

    def fake(names, **kw):
        del names, kw
        reads.append(otto.get_options(Iter).iterations)
        return _ok()

    monkeypatch.setattr("otto.suite.run.run_tests", fake)
    assert otto_test_cli(["test", "test_x", "--iterations", "3"]).exit_code == 0
    assert reads == [1]


def test_completion_prepares_nothing(monkeypatch):
    """Under resilient parsing (TAB) the leaf returns before any class is built."""
    import typer.main

    from otto.cli import test as cli_test

    @options
    class Counted:
        level: int = 1

        def __post_init__(self) -> None:
            type(self).built.append(self.level)

    Counted.built = []  # ty: ignore[unresolved-attribute]
    register_options(Counted, verbs=["test"])
    command = typer.main.get_command(cli_test._build_test_app())
    ctx = command.make_context("test", ["test_x", "--level", "2"], resilient_parsing=True)
    with ctx:
        command.invoke(ctx)
    assert Counted.built == []  # ty: ignore[unresolved-attribute]
