"""Pins for scripts/gate_retry.py and its record writer, tests/_fixtures/_gate_record.py.

The retry of a red gate lane's failed tests is a DIAGNOSTIC: whatever it finds, the lane
stays red, the run exits 1 and no stamp is written. Every gate-level test here asserts that.
"""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import ClassVar

import pytest

from scripts import gate_retry as gr
from scripts import gate_scope as gs
from scripts import gate_tip as gt
from scripts.gate_stamp_common import tree_hash
from scripts.process_group import UndrainedError
from tests._fixtures import _gate_record as rec
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.scripts.test_gate_tip import BED, FakeRunner, _go, _options, _oracle, _spied

pytestmark = pytest.mark.interpreter_agnostic

LANE = "make coverage-bed"


def _record(directory: Path, outcomes, *, finished=True, name="pytest-a.json", **kw) -> Path:
    data = {
        "format": gr.FORMAT,
        "started_ns": kw.pop("started_ns", 1),
        "prefix": kw.pop("prefix", ["/venv/bin/python", "/venv/bin/pytest"]),
        "args": kw.pop("args", ["-m", "integration", "-n", "5", "--no-cov"]),
        "positional": kw.pop("positional", []),
        "dir": kw.pop("dir", str(directory)),
        "env_set": kw.pop("env_set", {}),
        "env_unset": kw.pop("env_unset", []),
        "finished": finished,
        "outcomes": outcomes,
        "collect_errors": kw.pop("collect_errors", []),
        "rootdir": kw.pop("rootdir", str(directory)),
    }
    assert not kw, kw
    path = directory / name
    path.write_text(json.dumps(data))
    return path


def _records(tmp_path: Path, outcomes, **kw) -> "list[gr.Record]":
    directory = tmp_path / "records"
    directory.mkdir(exist_ok=True)
    _record(directory, outcomes, **kw)
    return gr.read_records(directory)


class FakeRetry:
    """A ``run`` for :func:`gr.retry`: records each line and writes the retry's record."""

    def __init__(self, outcomes: "dict[str, str]") -> None:
        self.outcomes = outcomes
        self.calls: "list[tuple[str, Path, dict[str, str]]]" = []

    def __call__(self, line: str, cwd: Path, env: "dict[str, str]") -> int:
        self.calls.append((line, cwd, dict(env)))
        _record(Path(env[gr.RECORD_ENV]), self.outcomes, name="pytest-retry.json")
        return 0 if all(o == "passed" for o in self.outcomes.values()) else 1


class TestTheTwoSidesAgree:
    def test_the_writer_and_the_reader_spell_the_same_contract(self):
        assert rec.RECORD_ENV == gr.RECORD_ENV
        assert rec.FORMAT == gr.FORMAT
        assert rec.BASELINE == gr.BASELINE
        assert f"{rec.RECORD_PREFIX}*.json" == gr.RECORD_GLOB
        assert rec._digest("x") == gr.digest("x")

    def test_the_record_variable_is_stripped_before_tests_run_and_never_declared_ambient(self):
        from tests._ambient_env import AMBIENT_OPT_INS

        assert gr.RECORD_ENV not in AMBIENT_OPT_INS
        assert gr.RECORD_ENV not in os.environ

    def test_every_excluded_goal_is_a_bed_goal(self):
        assert set(gr.NOT_RETRIED) <= set(gs.BED_GOALS)


class TestNodeIds:
    @pytest.mark.parametrize(
        ("raw", "clean"),
        [
            ("tests/a.py::test_x@console_e2e", "tests/a.py::test_x"),
            ("tests/a.py::T::test_x[p1]@grp", "tests/a.py::T::test_x[p1]"),
            ("tests/a.py::test_x[user@host]", "tests/a.py::test_x[user@host]"),
            ("tests/a.py::test_x", "tests/a.py::test_x"),
            ("tests/a@b.py::test_x", "tests/a@b.py::test_x"),
        ],
    )
    def test_the_loadgroup_suffix_is_stripped_and_a_parameter_s_at_kept(self, raw, clean):
        assert rec.strip_group_suffix(raw) == clean


class TestTheReplay:
    def _rec(self, tmp_path, **kw):
        return _records(tmp_path, {"t.py::a": "failed"}, **kw)[0]

    def test_the_node_ids_replace_the_positional_paths_and_the_options_stay(self, tmp_path):
        record = self._rec(
            tmp_path,
            args=["tests/x.py", "tests/y.py", "-m", "stability", "--count=3", "-p", "no:x"],
            positional=["tests/x.py", "tests/y.py"],
        )
        argv = gr.retry_argv(record, ["tests/x.py::t[1-3]"], serial=False)
        assert argv == [
            "/venv/bin/python",
            "/venv/bin/pytest",
            "-m",
            "stability",
            "--count=3",
            "-p",
            "no:x",
            "tests/x.py::t[1-3]",
            "--no-cov",
            "-p",
            "no:cacheprovider",
        ]

    def test_an_option_value_spelling_a_positional_survives(self, tmp_path):
        record = self._rec(tmp_path, args=["-k", "tests", "tests"], positional=["tests"])
        assert gr.retry_argv(record, ["n"], serial=False)[2:5] == ["-k", "tests", "n"]

    def test_the_lane_s_reports_coverage_and_cache_options_never_reach_the_retry(self, tmp_path):
        args = [
            "--junitxml=reports/junit/coverage-bed/coverage-bed.xml",
            "--junit-xml",
            "j.xml",
            "--cov=otto",
            "--cov-append",
            "--cov-report",
            "html",
            "--cov-fail-under=80",
            "--no-cov",
            "--lf",
            "-m",
            "integration",
        ]
        argv = gr.retry_argv(self._rec(tmp_path, args=args), ["n"], serial=False)
        assert argv[2:] == ["-m", "integration", "n", "--no-cov", "-p", "no:cacheprovider"]

    def test_cov_s_spaced_value_and_the_stop_early_options_are_dropped(self, tmp_path):
        args = ["--cov", "src/otto", "-x", "--maxfail", "2", "--maxfail=3", "--cov", "-q"]
        argv = gr.retry_argv(self._rec(tmp_path, args=args), ["n"], serial=False)
        assert argv[2:] == ["-q", "n", "--no-cov", "-p", "no:cacheprovider"]

    def test_node_ids_are_read_from_the_rootdir_when_the_run_started_elsewhere(self, tmp_path):
        record = self._rec(tmp_path, dir=str(tmp_path / "sub"), rootdir=str(tmp_path))
        argv = gr.retry_argv(record, ["tests/a.py::t[x::y]"], serial=False)
        assert f"{tmp_path / 'tests/a.py'}::t[x::y]" in argv
        same = self._rec(tmp_path, rootdir=str(tmp_path / "records"))
        assert "tests/a.py::t" in gr.retry_argv(same, ["tests/a.py::t"], serial=False)

    def test_a_few_failures_run_serially_and_the_last_n_wins(self, tmp_path):
        record = self._rec(tmp_path)
        assert gr.retry_argv(record, ["n"], serial=True)[-1] == "-n0"
        assert "-n0" not in gr.retry_argv(record, ["n"], serial=False)

    def test_the_env_is_the_gate_s_plus_the_run_s_difference_minus_make_s(self, tmp_path):
        record = self._rec(
            tmp_path,
            env_set={"OTTO_DETECT_ASYNCIO_LEAKS": "1", "MAKEFLAGS": "--jobserver-auth=3,4"},
            env_unset=["GONE"],
        )
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        base = {"PATH": "/bin", "GONE": "x", "MAKELEVEL": "1", "PYTEST_XDIST_WORKER": "gw0"}
        env = gr.retry_env(record, base, scratch)
        assert env == {
            "PATH": "/bin",
            "OTTO_DETECT_ASYNCIO_LEAKS": "1",
            gr.OBSERVATIONS_ENV: str(scratch / "observations"),
            gr.RECORD_ENV: str(scratch),
        }
        assert set(json.loads((scratch / gr.BASELINE).read_text())) == set(env)

    @pytest.mark.parametrize("env_set", [{}, {gr.OBSERVATIONS_ENV: "/elsewhere"}])
    def test_conformance_observations_always_go_to_the_retry_s_scratch(self, tmp_path, env_set):
        record = self._rec(tmp_path, env_set=env_set)
        scratch = tmp_path / "s"
        scratch.mkdir()
        env = gr.retry_env(record, {}, scratch)
        assert env[gr.OBSERVATIONS_ENV] == str(scratch / "observations")


class TestTheVerdict:
    def test_flaky_reproduced_and_inconclusive_come_from_the_retry_s_own_record(self, tmp_path):
        outcomes = {"t::a": "failed", "t::ok": "passed", "t::b": "failed", "t::c": "failed"}
        records = _records(tmp_path, outcomes)
        run = FakeRetry({"t::a": "passed", "t::b": "failed", "t::c": "skipped"})
        verdict = gr.retry(records, run, base={"PATH": "/bin"}, goals=["coverage-bed"])
        assert verdict is not None
        assert (verdict.flaky, verdict.reproduced, verdict.inconclusive) == (
            ["t::a"],
            ["t::b"],
            ["t::c"],
        )
        ((line, cwd, env),) = run.calls
        assert cwd == tmp_path / "records"
        assert "t::ok" not in line
        assert line.endswith("-n0")
        assert env["PATH"] == "/bin"
        lines = verdict.lines(LANE)
        assert lines[0] == (
            f"RETRY {LANE}: 3 failed → 1 flaky (passed on retry), 1 reproduced, "
            "1 inconclusive (no verdict on retry)"
        )
        assert "  flaky         t::a" in lines
        assert lines[-1] == f"RETRY {LANE}: the lane stays red; the retry is a diagnostic only"

    def test_more_than_the_cap_is_not_retried_and_says_why(self, tmp_path):
        failed = {f"t::{i}": "failed" for i in range(gr.CAP + 1)}
        run = FakeRetry({})
        verdict = gr.retry(_records(tmp_path, failed), run, base={}, goals=["coverage-bed"])
        assert verdict is not None
        assert run.calls == []
        assert verdict.lines(LANE)[0] == (
            f"RETRY {LANE}: 21 failed → not retried (more than 20 failed tests is not a flake)"
        )

    def test_exactly_the_cap_is_retried(self, tmp_path):
        failed = {f"t::{i}": "failed" for i in range(gr.CAP)}
        run = FakeRetry(dict.fromkeys(failed, "passed"))
        verdict = gr.retry(_records(tmp_path, failed), run, base={}, goals=["coverage-bed"])
        assert verdict is not None
        assert len(verdict.flaky) == gr.CAP
        assert not run.calls[0][0].endswith("-n0")  # many failures keep the lane's workers

    @pytest.mark.parametrize(
        ("finished", "why"),
        [
            (True, "no test failed: the lane failed outside its tests"),
            (False, "a pytest run did not finish"),
        ],
    )
    def test_a_lane_with_no_failed_test_has_nothing_to_retry(self, tmp_path, finished, why):
        run = FakeRetry({})
        records = _records(tmp_path, {"t::a": "passed"}, finished=finished)
        verdict = gr.retry(records, run, base={}, goals=["coverage-bed"])
        assert verdict is not None
        assert run.calls == []
        assert why in verdict.not_retried

    def test_a_lane_that_ran_no_pytest_says_nothing(self, tmp_path):
        assert gr.retry([], FakeRetry({}), base={}, goals=["check-python"]) is None

    def test_an_excluded_lane_lists_its_failures_and_runs_nothing(self, tmp_path):
        run = FakeRetry({})
        verdict = gr.retry(_records(tmp_path, {"t::a": "failed"}), run, base={}, goals=["chaos"])
        assert verdict is not None
        assert run.calls == []
        assert verdict.not_retried == gr.NOT_RETRIED["chaos"]

    def test_before_runs_once_ahead_of_the_rerun_and_may_refuse_it(self, tmp_path):
        run = FakeRetry({})
        verdict = gr.retry(
            _records(tmp_path, {"t::a": "failed"}),
            run,
            base={},
            goals=["coverage-bed"],
            before=lambda: "the reap failed",
        )
        assert verdict is not None
        assert run.calls == []
        assert verdict.not_retried == "the reap failed"

    def test_two_runs_of_one_lane_retry_each_with_its_own_invocation(self, tmp_path):
        directory = tmp_path / "records"
        directory.mkdir()
        _record(directory, {"t::a": "failed"}, name="pytest-1.json", started_ns=1, args=["-n", "4"])
        _record(directory, {"t::b": "failed"}, name="pytest-2.json", started_ns=2, args=["-n0"])
        run = FakeRetry({"t::a": "passed", "t::b": "failed"})
        verdict = gr.retry(gr.read_records(directory), run, base={}, goals=["coverage-bed"])
        assert verdict is not None
        assert [c[0].split()[-6:] for c in run.calls] == [
            ["4", "t::a", "--no-cov", "-p", "no:cacheprovider", "-n0"],
            ["-n0", "t::b", "--no-cov", "-p", "no:cacheprovider", "-n0"],
        ]
        assert (verdict.flaky, verdict.reproduced) == (["t::a"], ["t::b"])

    def test_a_node_two_runs_failed_is_reproduced_when_either_retry_fails_it(self, tmp_path):
        directory = tmp_path / "records"
        directory.mkdir()
        _record(directory, {"t::a": "failed"}, name="pytest-1.json", started_ns=1)
        _record(directory, {"t::a": "failed"}, name="pytest-2.json", started_ns=2)
        answers = iter(["passed", "failed"])

        def run(line, cwd, env):
            _record(Path(env[gr.RECORD_ENV]), {"t::a": next(answers)}, name="pytest-r.json")
            return 0

        verdict = gr.retry(gr.read_records(directory), run, base={}, goals=["coverage-bed"])
        assert verdict is not None
        assert (verdict.failed, verdict.flaky, verdict.reproduced) == (["t::a"], [], ["t::a"])

    def test_an_unreadable_record_is_ignored(self, tmp_path):
        directory = tmp_path / "records"
        directory.mkdir()
        (directory / "pytest-x.json").write_text("{not json")
        (directory / "pytest-y.json").write_text(json.dumps({"format": 99}))
        assert gr.read_records(directory) == []


# --- the writer, end to end: a real pytest run records, a real retry replays ------------

_PROJECT_CONFTEST = """
import os
from tests._fixtures import _gate_record
_gate_record.capture_launch_env(os.environ)
os.environ.pop("OTTO_GATE_RECORD", None)  # as the root conftest's strip does

def pytest_configure(config):
    _gate_record.register(config)
"""

_PROJECT_TESTS = """
import os
from pathlib import Path
import pytest

def test_passes():
    pass

def test_fails():
    assert False

def test_flaky():
    flag = Path(os.environ["FLAKE_FLAG"])
    if not flag.exists():
        flag.write_text("x")
        assert False

@pytest.mark.xdist_group("grp")
def test_grouped_flaky():
    flag = Path(os.environ["FLAKE_FLAG"] + ".grp")
    if not flag.exists():
        flag.write_text("x")
        assert False

@pytest.mark.parametrize("who", ["user@host"])
def test_param_fails(who):
    assert False
"""


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "proj"
    project.mkdir()
    (project / "pytest.ini").write_text("[pytest]\n")
    (project / "conftest.py").write_text(_PROJECT_CONFTEST)
    (project / "test_sample.py").write_text(_PROJECT_TESTS)
    return project


def _subprocess_run(line: str, cwd: Path, env: "dict[str, str]") -> int:
    # the gate runs a retry as a shell line, as it runs a lane
    done = subprocess.run(line, shell=True, cwd=cwd, env=env, check=False, timeout=300)  # noqa: S602
    return done.returncode


@pytest.mark.parametrize("workers", [["-n0"], ["-n", "2", "--dist", "loadgroup"]])
def test_a_real_run_records_and_a_real_retry_tells_flaky_from_reproduced(tmp_path, workers):
    project, records = _project(tmp_path), tmp_path / "records"
    records.mkdir()
    base = {**os.environ, "PYTHONPATH": str(CHECKOUT_ROOT), "FLAKE_FLAG": str(tmp_path / "flag")}
    env = gr.prepare(records, base)
    env["LANE_ONLY"] = "1"
    argv = [sys.executable, "-m", "pytest", "test_sample.py", "-p", "no:randomly", *workers]
    lane = subprocess.run(
        argv, cwd=project, env=env, capture_output=True, text=True, timeout=300, check=False
    )
    assert lane.returncode == 1, lane.stdout + lane.stderr

    (record,) = gr.read_records(records)
    assert record.finished
    assert record.prefix == [sys.executable, "-m", "pytest"]
    assert record.positional == ["test_sample.py"]
    assert record.env_set == {"LANE_ONLY": "1"}  # the gate's own variables are never written
    assert sorted(record.failed) == [
        "test_sample.py::test_fails",
        "test_sample.py::test_flaky",
        "test_sample.py::test_grouped_flaky",
        "test_sample.py::test_param_fails[user@host]",
    ]
    assert record.outcomes["test_sample.py::test_passes"] == "passed"

    verdict = gr.retry([record], _subprocess_run, base=base, goals=["coverage-bed"])
    assert verdict is not None
    assert sorted(verdict.flaky) == [
        "test_sample.py::test_flaky",
        "test_sample.py::test_grouped_flaky",
    ]
    assert sorted(verdict.reproduced) == [
        "test_sample.py::test_fails",
        "test_sample.py::test_param_fails[user@host]",
    ]
    assert verdict.inconclusive == []


def test_a_second_configure_in_one_process_writes_no_second_record(tmp_path, monkeypatch):
    records = tmp_path / "records"
    records.mkdir()
    monkeypatch.setitem(rec._state, "launch_env", {gr.RECORD_ENV: str(records)})
    monkeypatch.setitem(rec._state, "consumed", False)
    registered = []

    class Config:
        invocation_params = type("P", (), {"args": ("-q",), "dir": tmp_path})()
        option = type("O", (), {"file_or_dir": []})()
        rootpath = tmp_path
        pluginmanager = type("M", (), {"register": lambda self, p, name: registered.append(p)})()

    rec.register(Config())
    rec.register(Config())
    assert len(registered) == 1
    assert len(list(records.glob(gr.RECORD_GLOB))) == 1


def test_an_xdist_worker_writes_no_record(tmp_path, monkeypatch):
    monkeypatch.setitem(rec._state, "launch_env", {gr.RECORD_ENV: str(tmp_path)})
    monkeypatch.setitem(rec._state, "consumed", False)

    class Worker:
        workerinput: ClassVar[dict[str, str]] = {}

    rec.register(Worker())
    assert list(tmp_path.iterdir()) == []


# --- the gate: the retry never changes the verdict -----------------------------------------


class LaneThenRetry(FakeRunner):
    """The lane leaves a record with one failed test and exits 1; the retry's line passes it."""

    def __init__(self, retry_outcome="passed", effect=None):
        super().__init__(statuses={LANE: 1})
        self.retry_outcome = retry_outcome
        self.effect = effect
        self.retry_lines: "list[str]" = []

    def __call__(self, cmd, cwd, env):
        if cmd == LANE:
            _record(Path(env[gr.RECORD_ENV]), {"tests/i.py::test_x": "failed"}, dir=str(cwd))
        elif isinstance(cmd, str) and "tests/i.py::test_x" in cmd:
            self.retry_lines.append(cmd)
            if self.effect is not None:
                self.effect()
            _record(
                Path(env[gr.RECORD_ENV]),
                {"tests/i.py::test_x": self.retry_outcome},
                name="pytest-retry.json",
            )
            return gt.RunOutcome(0 if self.retry_outcome == "passed" else 1, "")
        return super().__call__(cmd, cwd, env)


def _raise(exc: BaseException):
    raise exc


def _marker(repo: Path) -> "dict[str, object]":
    path = gt.stamp_path(gt.stamps_root(repo, gt.STORE), tree_hash(repo), LANE)
    return json.loads(path.read_text())


class TestTheGateStaysRed:
    def test_a_flaky_retry_leaves_the_lane_red_exit_1_no_stamp_and_records_the_verdict(
        self, monkeypatch, tmp_path
    ):
        runner = LaneThenRetry("passed")
        repo, spy = _spied(monkeypatch, tmp_path, runner=runner)
        status, out, _ = _go(monkeypatch, repo, [LANE], spy.runner, gh=spy.gh)
        assert status == 1  # the retry passed, and the gate is still red
        root = gt.stamps_root(repo, gt.STORE)
        assert gt.exact_stamp(root, tree_hash(repo), LANE) is None
        marker = _marker(repo)
        assert marker["red"] is True
        assert marker["retry"]["flaky"] == ["tests/i.py::test_x"]
        assert marker["retry"]["reproduced"] == []
        entry = gt.read_entry(gt.stamp_path(root, tree_hash(repo), LANE))
        assert isinstance(entry, gt.Red)
        assert entry.retry == marker["retry"]
        assert f"gate-tip: [1/1] {LANE} … RED (exit 1" in out
        assert (
            f"gate-tip: RETRY {LANE}: 1 failed → 1 flaky (passed on retry), 0 reproduced\n"
            "gate-tip:   flaky         tests/i.py::test_x\n"
            f"gate-tip: RETRY {LANE}: the lane stays red; the retry is a diagnostic only\n"
        ) in out
        assert "0 stamped, 0 already stamped, 0 live at push, 1 red" in out
        assert "red (1 flaky, 0 reproduced)" in out
        timings = gt.timings(repo, root, "HEAD")
        assert any("red (1 flaky, 0 reproduced)" in line for line in timings)

    def test_the_retry_runs_inside_the_lease_between_two_reaps_and_before_the_release(
        self, monkeypatch, tmp_path
    ):
        runner = LaneThenRetry("failed")
        repo, spy = _spied(monkeypatch, tmp_path, runner=runner)
        status, out, _ = _go(monkeypatch, repo, [LANE], spy.runner, gh=spy.gh)
        assert status == 1
        (retry_line,) = runner.retry_lines
        assert spy.events[:6] == [
            "acquire",
            f"run {LANE}",
            "reap",
            f"run {retry_line}",
            "reap",
            "release",
        ]
        assert spy.events.count("acquire") == 1
        assert spy.events.count("release") == 1
        assert _marker(repo)["retry"]["reproduced"] == ["tests/i.py::test_x"]
        assert "1 failed → 0 flaky (passed on retry), 1 reproduced" in out

    @pytest.mark.parametrize(
        ("reap", "why"),
        [
            (lambda cell, pid: 1, "the bed reap before the retry exited 1"),
            (lambda cell, pid: _raise(OSError("ssh down")), "did not finish (OSError('ssh down'))"),
            (lambda cell, pid: _raise(KeyboardInterrupt()), "did not finish (KeyboardInterrupt())"),
        ],
    )
    def test_a_reap_that_is_not_clean_runs_no_retry_and_keeps_the_lease(
        self, monkeypatch, tmp_path, reap, why
    ):
        runner = LaneThenRetry("passed")
        repo, spy = _spied(monkeypatch, tmp_path, runner=runner)
        monkeypatch.setattr("scripts.bed_reap.reap", reap)
        status, out, _ = _go(monkeypatch, repo, [LANE], spy.runner, gh=spy.gh)
        assert status == 1  # red, never interrupted: the failure path runs
        assert runner.retry_lines == []
        assert why in out
        assert "the lease is kept — run `make bed-reap`" in out
        assert "release" not in spy.events
        assert "gh api" in spy.events

    def test_an_interrupted_reap_after_the_retry_keeps_the_verdict_and_the_lease(
        self, monkeypatch, tmp_path
    ):
        runner = LaneThenRetry("passed")
        repo, spy = _spied(monkeypatch, tmp_path, runner=runner)
        reaps = iter([0])

        def reap(cell, pid):
            for status in reaps:
                return status
            raise KeyboardInterrupt

        monkeypatch.setattr("scripts.bed_reap.reap", reap)
        status, out, _ = _go(monkeypatch, repo, [LANE], spy.runner, gh=spy.gh)
        assert status == 1
        assert _marker(repo)["retry"]["flaky"] == ["tests/i.py::test_x"]
        assert "the bed reap after the retry did not finish" in out
        assert "release" not in spy.events

    def test_a_replaced_marker_is_said_not_silently_skipped(self, monkeypatch, tmp_path):
        runner = LaneThenRetry("passed")
        repo, spy = _spied(monkeypatch, tmp_path, runner=runner)
        monkeypatch.setattr(gt, "add_retry", lambda *a: False)
        status, out, _ = _go(monkeypatch, repo, [LANE], spy.runner, gh=spy.gh)
        assert status == 1
        assert "another run replaced the red marker; the verdict is not stored" in out

    def test_an_interrupted_retry_ends_the_retry_alone_and_the_run_is_red_exit_1(
        self, monkeypatch, tmp_path
    ):
        def interrupt():
            raise KeyboardInterrupt

        runner = LaneThenRetry("passed", effect=interrupt)
        repo, spy = _spied(monkeypatch, tmp_path, runner=runner)
        status, out, _ = _go(monkeypatch, repo, [LANE], spy.runner, gh=spy.gh)
        assert status == 1  # not EXIT_INTERRUPTED: the lane was red before the retry began
        assert _marker(repo)["red"] is True
        assert "retry" not in _marker(repo)
        assert f"RETRY {LANE}: interrupted; the lane stays red" in out
        (retry_line,) = runner.retry_lines
        assert spy.events[:6] == [
            "acquire",
            f"run {LANE}",
            "reap",
            f"run {retry_line}",
            "reap",
            "release",
        ]
        assert "gh api" in spy.events  # the red run's failure path reads the head's status

    def test_an_undrained_retry_propagates_with_the_lease_kept(self, monkeypatch, tmp_path):
        def undrained():
            raise UndrainedError(4242, [4243])

        runner = LaneThenRetry("passed", effect=undrained)
        repo, spy = _spied(monkeypatch, tmp_path, runner=runner)
        _oracle(monkeypatch, repo, [LANE])
        with pytest.raises(UndrainedError):
            gt.run(_options(repo, spy.runner, gh=spy.gh))
        assert "release" not in spy.events
        assert _marker(repo)["red"] is True

    def test_a_retry_that_breaks_is_reported_and_the_gate_is_red_as_before(
        self, monkeypatch, tmp_path
    ):
        def broken():
            raise OSError("disk full")

        runner = LaneThenRetry("passed", effect=broken)
        repo, spy = _spied(monkeypatch, tmp_path, runner=runner)
        status, out, _ = _go(monkeypatch, repo, [LANE], spy.runner, gh=spy.gh)
        assert status == 1
        assert f"RETRY {LANE}: the retry failed (OSError('disk full')); the lane stays red" in out
        assert "retry" not in _marker(repo)

    def test_a_green_lane_is_never_retried_and_its_records_are_gone(self, monkeypatch, tmp_path):
        seen: "list[Path]" = []

        def green(cmd, cwd, env):
            seen.append(Path(env[gr.RECORD_ENV]))
            _record(Path(env[gr.RECORD_ENV]), {"t::a": "passed"})
            return gt.RunOutcome(0, "")

        repo, spy = _spied(monkeypatch, tmp_path, runner=green)
        status, out, _ = _go(monkeypatch, repo, BED, spy.runner, gh=spy.gh)
        assert status == 0
        assert "RETRY" not in out
        assert seen
        assert not any(p.exists() for p in seen)

    def test_a_marker_a_peer_replaced_is_not_annotated(self, tmp_path):
        root = tmp_path / "store"
        path = gt.write_red(root, tree="t" * 40, key=LANE, checkout="c")
        written = json.loads(path.read_text())["written_at"]
        assert not gt.add_retry(path, "not-the-time-it-was-written", "c", {"failed": 1})
        assert not gt.add_retry(path, written, "a-peer-checkout", {"failed": 1})
        assert "retry" not in json.loads(path.read_text())
        assert gt.add_retry(path, written, "c", {"failed": 1})
        assert gt.read_entry(path).retry == {"failed": 1}

    def test_a_malformed_retry_field_leaves_the_marker_readable(self, tmp_path):
        root = tmp_path / "store"
        path = gt.write_red(root, tree="t" * 40, key=LANE, checkout="c")
        data = json.loads(path.read_text())
        data["retry"] = {"failed": "many"}
        path.write_text(json.dumps(data))
        entry = gt.read_entry(path)
        assert isinstance(entry, gt.Red)
        assert entry.retry is None
        assert gr.summary(entry.retry) == "red"


def test_the_bed_goals_this_module_knows_are_the_oracle_s():
    assert gs.is_bed(LANE)
