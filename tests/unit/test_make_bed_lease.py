"""The bed lease through real `make`: the convenience targets, nesting, competition, SIGKILL.

`tests/unit/scripts/test_bed_lease.py` pins the script; this module pins what the
Makefile does with it, with real `$$PPID`s and real process groups. Every run
points `BED_LEASE_ROOT` at a root of its own, so nothing here touches the cell's
lease, and a scratch makefile included beside the real one (`-f Makefile -f
extra.mk`) supplies lane-shaped targets that run no suite.
"""

import json
import os
import shlex
import signal
import subprocess
from pathlib import Path

import pytest

from otto.utils import wait_for
from scripts.process_group import group_alive, signal_group
from tests._fixtures.lane_labs import needed_labs
from tests._fixtures.lease_env import lease_free_environ
from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic

_DROPPED = ("MAKEFLAGS", "MFLAGS", "MAKELEVEL")


def _env(root: Path) -> "dict[str, str]":
    """The lane's environment: make's own variables and every ``BED_LEASE_*`` key dropped (#819)."""
    env = lease_free_environ(BED_LEASE_ROOT=str(root), BED_LEASE_DRAIN="1")
    return {k: v for k, v in env.items() if k not in _DROPPED}


def test_the_lanes_environment_carries_no_inherited_wait_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("BED_LEASE_WAIT", "7200")
    monkeypatch.setenv("MAKEFLAGS", "-j4")
    env = _env(tmp_path)
    assert "BED_LEASE_WAIT" not in env
    assert "MAKEFLAGS" not in env
    assert env["BED_LEASE_ROOT"] == str(tmp_path)


def _make(
    root: Path,
    *args: str,
    extra: "Path | None" = None,
    env: "dict[str, str] | None" = None,
    **kw,
):
    argv = ["make", "--no-print-directory"]
    if extra is not None:
        argv += ["-f", "Makefile", "-f", str(extra)]
    argv += list(args)
    return subprocess.run(
        argv,
        cwd=CHECKOUT_ROOT,
        env={**_env(root), **(env or {})},
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
        **kw,
    )


def _group_has(pgid: int, comm: str) -> bool:
    """Whether a process named *comm* is a member of group *pgid* right now."""
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = stat.read_text().rsplit(")", 1)
        except OSError:
            continue
        if fields[0].endswith(f"({comm}") and int(fields[1].split()[2]) == pgid:
            return True
    return False


def _wait_for_member(pgid: int, comm: str) -> None:
    wait_for(
        lambda: _group_has(pgid, comm),
        30.0,
        interval=0.05,
        on_timeout=f"no {comm} joined group {pgid}",
    )


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "lease"


@pytest.fixture
def extra(tmp_path: Path) -> Path:
    """Lane-shaped targets over the real macros: a hold, and an outer/inner nesting."""
    status = tmp_path / "inner-status.txt"
    makefile = tmp_path / "extra.mk"
    makefile.write_text(
        "hold:\n"
        "\t$(call bed_acquire,hold)\n"
        "\t@sleep $(HOLD)\n"
        "\t$(call bed_release)\n"
        "\n"
        "outer:\n"
        "\t$(call bed_acquire,outer)\n"
        f"\t@setsid $(MAKE) --no-print-directory -f Makefile -f {makefile} inner\n"
        "\t$(call bed_release)\n"
        "\n"
        "red:\n"
        "\t$(call bed_acquire,red)\n"
        "\t@( exit 7 ) $(call bed_fail)\n"
        "\t$(call bed_release)\n"
        "\n"
        "inner:\n"
        "\t$(call bed_acquire,inner)\n"
        f"\t@$(BED_LEASE) status > {status}\n"
        "\t$(call bed_release)\n"
        "\n"
        "view-outer:\n"
        "\t$(call bed_acquire_view,view-outer)\n"
        f"\t@setsid $(MAKE) --no-print-directory -f Makefile -f {makefile} view-inner\n"
        "\t$(call bed_release)\n"
        "\n"
        "whole-suite:\n"
        "\t$(call bed_acquire,whole-suite)\n"
        f"\t@touch {tmp_path / 'whole-ran'}\n"
        "\t$(call bed_release)\n"
        "\n"
        "view-suite:\n"
        "\t$(call bed_acquire_view,view-suite)\n"
        f"\t@touch {tmp_path / 'suite-ran'}\n"
        "\t$(call bed_release)\n"
        "\n"
        "no-labs:\n"
        "\t$(call bed_acquire_lab,no-labs,)\n"
        f"\t@touch {tmp_path / 'no-labs-ran'}\n"
        "\t$(call bed_release)\n"
        "\n"
        "view-inner:\n"
        "\t$(call bed_acquire_view,view-inner)\n"
        f"\t@cp $$BED_LEASE_ROOT/tech1.json {tmp_path / 'inner-record.json'}\n"
        "\t$(call bed_release)\n"
    )
    return makefile


@pytest.mark.timeout(300)
def test_bed_lease_status_and_release_from_a_shell(root):
    """`make bed-lease` holds for the shell that ran it; `bed-release` evicts and names it."""
    shell = subprocess.Popen(
        ["sh", "-c", 'make --no-print-directory bed-lease PURPOSE="by hand"; sleep 60'],
        cwd=CHECKOUT_ROOT,
        env=_env(root),
        stdout=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        assert shell.stdout is not None
        first = shell.stdout.readline()
        assert f"(pid {shell.pid})" in first, first
        status = _make(root, "bed-status")
        assert status.returncode == 0, status.stderr
        assert f"pid {shell.pid} (holder running)" in status.stdout, status.stdout
        assert "'by hand'" in status.stdout
        released = _make(root, "bed-release")
        assert released.returncode == 0, released.stderr
        assert "evicted" in released.stdout
        assert "'by hand'" in released.stdout
        assert "free" in _make(root, "bed-status").stdout
    finally:
        signal_group(shell.pid, signal.SIGKILL)
        shell.wait()
        if shell.stdout is not None:
            shell.stdout.close()


@pytest.mark.timeout(300)
def test_a_nested_make_re_enters_the_outer_hold(root, extra, tmp_path):
    """The gate-tip shape: the outer make holds, the inner (own session) registers its group."""
    done = _make(root, "outer", extra=extra, start_new_session=True)
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.count("taken by") == 1, done.stdout
    assert "held by this run" in done.stdout, done.stdout
    status = (tmp_path / "inner-status.txt").read_text()
    assert "for 'outer'" in status, status
    assert status.count("group ") == 2, status
    assert "released by pid" in done.stdout
    assert "free" in _make(root, "bed-status").stdout


@pytest.mark.timeout(300)
def test_a_nested_make_inherits_the_view_and_re_enters_the_hold(root, extra, tmp_path):
    """`BED_LABS=unix` on the outer make reaches the inner one: one record, one view."""
    done = _make(root, "view-outer", "BED_LABS=unix", extra=extra, start_new_session=True)
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.count("taken by") == 1, done.stdout
    assert "held by this run" in done.stdout, done.stdout
    record = json.loads((tmp_path / "inner-record.json").read_text())
    assert record["labs"] == ["unix"]
    assert record["purpose"] == "view-outer"
    assert "test4" not in record["resources"]
    assert "free" in _make(root, "bed-status").stdout


@pytest.mark.timeout(300)
@pytest.mark.parametrize("labs", ["unix --help", "un'ix", "unix;touch {hacked}"])
def test_a_view_that_is_not_one_word_of_lab_names_stops_the_recipe_before_the_suite(
    root, extra, tmp_path, labs
):
    """The value reaches the script as one argument: refused, not read as options or commands."""
    hacked = tmp_path / "hacked"  # absolute: make runs in the checkout, not in tmp_path
    labs = labs.format(hacked=hacked)
    done = _make(root, "view-suite", f"BED_LABS={labs}", extra=extra, start_new_session=True)
    assert done.returncode != 0, done.stdout
    assert "bed-lease:" in done.stderr, done.stderr
    assert not (tmp_path / "suite-ran").exists(), "the suite step ran without a lease"
    assert not hacked.exists()
    assert "usage:" not in done.stdout, "no help text was printed as if it were the answer"
    assert "free" in _make(root, "bed-status").stdout


@pytest.mark.timeout(300)
@pytest.mark.parametrize("how", ["exported", "command line"])
def test_a_suite_lane_refuses_a_view_before_taking_any_lease(root, extra, tmp_path, how):
    """The suite lanes need hosts outside any view: refused, exported or on the command line."""
    args = ["BED_LABS=unix"] if how == "command line" else []
    env = {"BED_LABS": "unix"} if how == "exported" else None
    done = _make(root, "whole-suite", *args, extra=extra, env=env, start_new_session=True)
    assert done.returncode != 0, done.stdout
    assert "bed-lease:" in done.stderr, done.stderr
    assert "make bed-reap" in done.stderr, "the commands that accept a view are named"
    assert not (tmp_path / "whole-ran").exists(), "the suite step ran"
    assert not (root / "tech1.json").exists(), "a lease was taken"
    assert "free" in _make(root, "bed-status").stdout


@pytest.mark.timeout(300)
def test_a_suite_lane_without_a_view_still_runs(root, extra, tmp_path):
    done = _make(root, "whole-suite", extra=extra, start_new_session=True)
    assert done.returncode == 0, done.stdout + done.stderr
    assert (tmp_path / "whole-ran").exists()


@pytest.mark.timeout(300)
def test_the_hand_hold_refuses_a_view_too(root):
    """A narrow hold taken by hand could be re-entered by an older checkout that ignores it."""
    done = _make(root, "bed-lease", "BED_LABS=unix", "PURPOSE=x")
    assert done.returncode != 0
    assert "make bed-reap" in done.stderr
    assert not (root / "tech1.json").exists()


@pytest.mark.timeout(300)
def test_the_lease_tools_still_accept_a_view(root):
    status = _make(root, "bed-status", "BED_LABS=unix")
    assert status.returncode == 0, status.stderr
    assert "free" in status.stdout
    released = _make(root, "bed-release", "BED_LABS=unix")
    assert released.returncode == 0, released.stderr


@pytest.mark.timeout(300)
def test_the_lab_file_is_one_shell_word_and_the_cell_is_named_as_given(root, tmp_path):
    """A path with a space and a quote reaches the script whole; a symlinked directory keeps
    the name it was given, so it names the same lease as the real one."""
    real = tmp_path / "real-name"
    real.mkdir()
    (real / "lab.jsonnet").write_text("{}\n")
    links = tmp_path / "it's a link dir"
    links.mkdir()
    (links / "tech1").symlink_to(real, target_is_directory=True)
    done = _make(root, "bed-status", f"LAB_FILE={links / 'tech1' / 'lab.jsonnet'}")
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.strip() == "tech1: free", done.stdout
    dry = _make(root, "-n", "bed-status", f"LAB_FILE={links / 'tech1' / 'lab.jsonnet'}")
    words = shlex.split(dry.stdout.splitlines()[-1])
    assert words[words.index("--lab") + 1] == str(links / "tech1" / "lab.jsonnet")


@pytest.mark.timeout(300)
def test_a_failing_step_releases_the_lease_and_keeps_its_status(root, extra, tmp_path):
    """#1011: a failing step still frees the lease, and the recipe fails with the step's status.

    Before the release it asks the reap for the guest units that restarted (#1389). The
    reap here is a stand-in that notes its arguments: the real one asks the lab's hops
    over SSH, which no unit test may do.
    """
    asked = tmp_path / "reap-args.txt"
    reap = tmp_path / "reap-stub"
    reap.write_text(f'#!/bin/sh\necho "$*" >> "{asked}"\n', encoding="utf-8")
    reap.chmod(0o755)
    red = _make(root, "red", f"BED_REAP={reap}", extra=extra, start_new_session=True)
    assert red.returncode == 2, red.stdout + red.stderr  # make's own status for a failed recipe
    assert "Error 7" in red.stderr, red.stderr  # the step's status is the recipe's
    (line,) = asked.read_text(encoding="utf-8").splitlines()
    assert line.endswith("--guests-only"), line
    assert "released by pid" in red.stdout, red.stdout
    assert "free" in _make(root, "bed-status").stdout


@pytest.mark.timeout(300)
def test_two_competing_lanes_the_second_fails_then_succeeds(root, extra):
    first = subprocess.Popen(
        ["make", "--no-print-directory", "-f", "Makefile", "-f", str(extra), "hold", "HOLD=60"],
        cwd=CHECKOUT_ROOT,
        env=_env(root),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    try:
        assert first.stdout is not None
        assert "taken by" in first.stdout.readline()
        second = _make(root, "hold", "HOLD=0", extra=extra, start_new_session=True)
        assert second.returncode == 2, second.stdout + second.stderr
        assert f"pid {first.pid}," in second.stdout, second.stdout
        assert "'hold'" in second.stdout
        assert "holder running" in second.stdout
        signal_group(first.pid, signal.SIGKILL)  # the first run ends (no release ran)
        first.wait(timeout=60)
        wait_for(lambda: not group_alive(first.pid), 10.0, on_timeout="the hold outlived its kill")
        third = _make(root, "hold", "HOLD=0", extra=extra, start_new_session=True)
        assert third.returncode == 0, third.stdout + third.stderr
        assert "taken over" in third.stdout, third.stdout
        assert "released by pid" in third.stdout
    finally:
        if first.poll() is None:
            signal_group(first.pid, signal.SIGKILL)
            first.wait()
        if first.stdout is not None:
            first.stdout.close()


@pytest.mark.timeout(300)
def test_a_killed_lane_keeps_the_bed_while_its_group_survives(root, extra):
    lane = subprocess.Popen(
        ["make", "--no-print-directory", "-f", "Makefile", "-f", str(extra), "hold", "HOLD=60"],
        cwd=CHECKOUT_ROOT,
        env=_env(root),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    try:
        assert lane.stdout is not None
        assert "taken by" in lane.stdout.readline()
        _wait_for_member(lane.pid, "sleep")  # the acquire said so before make forked it
        os.kill(lane.pid, signal.SIGKILL)
        lane.wait()
        assert group_alive(lane.pid), "the sleep survived its make"
        refused = _make(root, "hold", "HOLD=0", extra=extra, start_new_session=True)
        assert refused.returncode == 2, refused.stdout
        assert "holder pid gone, 1 group(s) still running" in refused.stdout, refused.stdout
        signal_group(lane.pid, signal.SIGKILL)
        wait_for(lambda: not group_alive(lane.pid), 10.0, on_timeout="the group outlived SIGKILL")
        taken = _make(root, "hold", "HOLD=0", extra=extra, start_new_session=True)
        assert taken.returncode == 0, taken.stdout + taken.stderr
        assert "taken over" in taken.stdout, taken.stdout
    finally:
        signal_group(lane.pid, signal.SIGKILL)
        if lane.stdout is not None:
            lane.stdout.close()


@pytest.mark.timeout(300)
@pytest.mark.parametrize(
    ("lane", "labs"),
    [
        ("conformance-bed-guests", needed_labs("GUESTS_LABS")),
        ("coverage-bed-guests", needed_labs("GUESTS_LABS")),
        ("stability-unix", needed_labs("STABILITY_UNIX_LABS")),
        ("stability-embedded", needed_labs("STABILITY_EMBEDDED_LABS")),
        ("conformance-bed-unix", ["unix"]),
    ],
)
def test_a_lane_asks_the_lease_for_one_needs_lab_per_lab_it_touches(root, lane, labs):
    """The Makefile's space-separated list reaches the script as one ``--needs-lab`` each."""
    dry = _make(root, "-n", lane)
    assert dry.returncode == 0, dry.stderr
    [acquire] = [ln for ln in dry.stdout.splitlines() if "bed_lease.py" in ln and " acquire " in ln]
    words = shlex.split(acquire)
    assert words[words.index("acquire") + 1 :] == [
        *[arg for lab in labs for arg in ("--needs-lab", lab)],
        "--pid",
        "$PPID",
        "--purpose",
        lane,
    ]


_NEEDS_VARIABLES = {
    "conformance-bed-guests": ("GUESTS_LABS", needed_labs("GUESTS_LABS")),
    "coverage-bed-guests": ("GUESTS_LABS", needed_labs("GUESTS_LABS")),
    "stability-unix": ("STABILITY_UNIX_LABS", needed_labs("STABILITY_UNIX_LABS")),
    "stability-embedded": ("STABILITY_EMBEDDED_LABS", needed_labs("STABILITY_EMBEDDED_LABS")),
    "chaos": ("CHAOS_LABS", needed_labs("CHAOS_LABS")),
    "chaos-embedded": ("CHAOS_EMBEDDED_LABS", needed_labs("CHAOS_EMBEDDED_LABS")),
    "console-release-bed": ("CONSOLE_RELEASE_LABS", needed_labs("CONSOLE_RELEASE_LABS")),
}


def _needs_of(dry: "subprocess.CompletedProcess[str]") -> "list[str]":
    assert dry.returncode == 0, dry.stderr
    [acquire] = [ln for ln in dry.stdout.splitlines() if "bed_lease.py" in ln and " acquire " in ln]
    words = shlex.split(acquire)
    return [words[i + 1] for i, word in enumerate(words) if word == "--needs-lab"]


@pytest.mark.timeout(300)
@pytest.mark.parametrize("value", ["", "unix", "other busybox"])
@pytest.mark.parametrize("how", ["command line", "environment", "make -e"])
@pytest.mark.parametrize("lane", list(_NEEDS_VARIABLES))
def test_a_lanes_needed_labs_cannot_be_narrowed_from_outside(root, lane, how, value):
    """A value for the list's variable, however given, changes no ``--needs-lab``."""
    variable, labs = _NEEDS_VARIABLES[lane]
    args = ["-n", lane, f"{variable}={value}"] if how == "command line" else ["-n", lane]
    if how == "make -e":
        args.insert(0, "-e")
    env = {variable: value} if how != "command line" else None
    assert _needs_of(_make(root, *args, env=env)) == labs


@pytest.mark.timeout(300)
def test_a_lane_that_names_no_lab_stops_before_the_lease_and_the_suite(root, extra, tmp_path):
    done = _make(root, "no-labs", extra=extra)
    assert done.returncode != 0, done.stdout
    assert "no-labs names no lab" in done.stderr, done.stderr
    assert not (tmp_path / "no-labs-ran").exists()
    assert not (root / "tech1.json").exists(), "a lease was taken"
