"""The one runner of the kmod coverage suites (``tests/e2e/cov/_kmod_assertions.py``).

``otto`` is never run here: ``run_otto`` is replaced by a recorder.
"""

import subprocess
from pathlib import Path

import pytest

from otto import layout
from tests._fixtures.module_hosts import module_hosts
from tests.e2e.cov import _kmod_assertions as kmod


class Recorder:
    def __init__(self, returncode: int = 0) -> None:
        self.runs: "list[tuple[list[str], str, int]]" = []
        self.xdirs: "list[Path]" = []
        self.returncode = returncode

    def __call__(self, argv, *, xdir, roots, lab, timeout, **_):
        self.runs.append((list(argv), lab, timeout))
        self.xdirs.append(xdir)
        return subprocess.CompletedProcess(argv, self.returncode, "out", "err")


@pytest.fixture
def recorder(monkeypatch) -> Recorder:
    recorded = Recorder()
    monkeypatch.setattr(kmod, "run_otto", recorded)
    return recorded


def test_a_report_runs_in_the_report_lab_and_everything_else_in_the_modules_lab(recorder, tmp_path):
    hosts = module_hosts()
    kmod.run_otto_in_module_lab(["test", "X"], xdir=tmp_path, timeout=5)
    kmod.run_otto_in_module_lab(["cov", "report", "d"], xdir=tmp_path, timeout=6)
    assert [(argv[0], lab) for argv, lab, _t in recorder.runs] == [
        ("test", hosts.lab),
        ("cov", hosts.report_lab),
    ]


def test_a_run_that_failed_says_its_lab_and_its_output(recorder, tmp_path):
    recorder.returncode = 3
    with pytest.raises(AssertionError, match=r"--lab .* test X exited 3\nout\nerr"):
        kmod.run_otto_in_module_lab(["test", "X"], xdir=tmp_path, timeout=5)


def test_a_host_verb_runs_in_the_modules_lab(recorder, tmp_path):
    kmod.run_on_module_host("ubumod1-qemu", ["is-clean"], xdir=tmp_path)
    [(argv, lab, timeout)] = recorder.runs
    assert argv == ["host", "ubumod1-qemu", "is-clean"]
    assert (lab, timeout) == (module_hosts().lab, 120)


def test_the_demo_suite_is_run_with_coverage_then_reported(recorder, tmp_path):
    xdir, report = tmp_path / "xdir", tmp_path / "report"
    log = layout.command_output_dir(xdir, "test") / "run1"
    log.mkdir(parents=True)
    assert kmod.run_demo_suite("TestKmodDemo", xdir=xdir, report_dir=report) == log
    assert [argv for argv, _l, _t in recorder.runs] == [
        ["test", "--cov", "--cov-clean", "TestKmodDemo"],
        ["cov", "report", str(log), "--dir", str(report)],
    ]


@pytest.mark.parametrize("fails", [False, True])
def test_the_guests_are_cleaned_after_the_run_on_every_path(monkeypatch, tmp_path, fails):
    cleaned: "list[object]" = []
    monkeypatch.setattr(kmod, "leave_guests_clean", lambda run, hosts: cleaned.append(hosts))
    if fails:
        with pytest.raises(RuntimeError), kmod.guests_cleaned_after(tmp_path):
            raise RuntimeError("the run failed")
    else:
        with kmod.guests_cleaned_after(tmp_path):
            pass
    assert cleaned == [module_hosts()]


def test_the_clean_up_runs_the_host_verbs_in_the_run_s_own_output_directory(
    monkeypatch, recorder, tmp_path
):
    def clean(run, hosts):
        run(hosts.ids[0], ["is-clean"])

    monkeypatch.setattr(kmod, "leave_guests_clean", clean)
    with kmod.guests_cleaned_after(Path(tmp_path)):
        pass
    [(argv, _lab, timeout)] = recorder.runs
    assert argv[:2] == ["host", module_hosts().ids[0]]
    assert timeout == 300
    assert recorder.xdirs == [tmp_path]
