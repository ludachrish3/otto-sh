"""The command that starts the module guests and waits for them (``scripts/bed/module_guests.py``).

No ssh runs and no host is asked: the way to a hop is a scripted answerer (:class:`Bed`) that
keeps the commands it was given, and the lease is a real record in a directory of the test's own,
held by this process.
"""

import dataclasses
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

import otto.utils
from scripts import bed_lease
from scripts.bed import kernel_headers, module_guests, runner_bed, ubuntu_ready
from scripts.bed.common import BedError
from scripts.bed.ubuntu_ready import Answer
from scripts.process_group import process_start
from scripts.render_chaos_guest_seed import GUESTS
from scripts.render_chaos_guest_seed import module_guests as module_guest_rows
from tests._fixtures.labdata import lab_data_path

LAB = lab_data_path("tech1")
ME = os.getpid()
ROWS = module_guest_rows()
UNITS = {g.hop: g.unit for g in ROWS}
NOT_HELD = 'the bed\'s lease is not held by this run: take it with make bed-lease PURPOSE="..."'


class Bed:
    """The two hops of the module guests: a unit each, the old-kernel units, the consoles."""

    def __init__(self) -> None:
        self.props = {
            hop: {
                "LoadState": "loaded",
                "UnitFileState": "disabled",
                "ActiveState": "inactive",
                "NRestarts": "0",
                "InvocationID": "",
            }
            for hop in UNITS
        }
        self.old_kernel: "dict[str, str]" = {}
        self.console = {hop: [0] for hop in UNITS}
        self.panic: "dict[str, str]" = {}
        self.seen: "list[tuple[str, list[str]]]" = []
        self.on_console = None
        self.on_panic_look = None
        self.on_show = None
        self.starts: "list[str]" = []
        self.start_answer: "dict[str, Answer]" = {}
        self.start_does_nothing: "set[str]" = set()
        self.console_unreadable: "set[str]" = set()
        self.journal: "dict[str, str]" = {}
        self.tail: "dict[str, str]" = {}
        self.stops: "list[str]" = []
        self.stop_answer: "dict[str, Answer]" = {}
        self.after_stop: "dict[str, str]" = {}
        self.no_id_after_start: "set[str]" = set()
        self.unanswered: "dict[tuple[str, str], tuple[int, Answer]]" = {}
        self.counts: "dict[tuple[str, str], int]" = {}

    def way(self, hop: str):
        return lambda argv: self.answer(hop, list(argv))

    def run_unit(self, hop: str, invocation: str) -> None:
        self.props[hop].update(ActiveState="active", InvocationID=invocation)

    def answer(self, hop: str, argv: "list[str]") -> Answer:
        self.seen.append((hop, argv))
        kind = {"show": "show", "list-units": "list", "start": "start", "stop": "stop"}.get(
            argv[1] if argv[0] == "systemctl" else argv[3] if argv[:2] == ["sudo", "-n"] else "", ""
        )
        if kind:
            self.counts[hop, kind] = self.counts.get((hop, kind), 0) + 1
            skip, said = self.unanswered.get((hop, kind), (0, None))
            if said is not None and self.counts[hop, kind] > skip:
                return said
        if argv[:2] == ["systemctl", "show"]:
            assert argv[-1] == UNITS[hop]
            if self.on_show is not None:
                self.on_show(hop)
            return Answer(0, "".join(f"{k}={v}\n" for k, v in self.props[hop].items()))
        if argv[:2] == ["systemctl", "list-units"]:
            return Answer(0, self.old_kernel.get(hop, ""))
        if argv[:4] == ["sudo", "-n", "systemctl", "start"]:
            assert argv[4] == UNITS[hop]
            self.starts.append(hop)
            if hop not in self.start_does_nothing:
                invocation = (
                    "" if hop in self.no_id_after_start else f"started-{hop}-{len(self.starts)}"
                )
                self.run_unit(hop, invocation)
            return self.start_answer.get(hop, Answer(0, ""))
        if argv[:4] == ["sudo", "-n", "systemctl", "stop"]:
            assert argv[4] == UNITS[hop]
            self.stops.append(hop)
            if hop in self.stop_answer:
                return self.stop_answer[hop]
            self.props[hop].update(ActiveState=self.after_stop.get(hop, "inactive"))
            return Answer(0, "")
        if argv[:2] == ["grep", "-q"]:
            if self.on_console is not None:
                self.on_console(hop)
            codes = self.console[hop]
            return Answer(codes.pop(0) if len(codes) > 1 else codes[0], "")
        if argv[:3] == ["grep", "-m", "1"]:
            if self.on_panic_look is not None:
                self.on_panic_look(hop)
            if hop in self.console_unreadable:
                return Answer(2, "", "No such file")
            panic = self.panic.get(hop, "")
            return Answer(0 if panic else 1, panic)
        said = {
            ("sh", "-c"): self.tail.get(hop, f"the console of {hop}"),
            ("sudo", "-n", "journalctl"): self.journal.get(hop, ""),
        }
        for command, text in said.items():
            if tuple(argv[: len(command)]) == command:
                assert command[0] == "sh" or argv[-2:] == ["-u", UNITS[hop]]
                return Answer(0, text)
        raise AssertionError(f"{hop}: {argv}")

    def asked(self, hop: "str | None" = None) -> "list[list[str]]":
        return [argv for where, argv in self.seen if hop in (None, where)]


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "lease"


@pytest.fixture
def cell(root: Path) -> bed_lease.Cell:
    return bed_lease.load_cell(LAB, root, resources=False)


@pytest.fixture
def bed(monkeypatch) -> Bed:
    scripted = Bed()
    monkeypatch.setattr(module_guests, "reach", lambda cell: scripted.way)
    monkeypatch.setattr(kernel_headers, "ensure", lambda source=None, arch=None: Path("/headers"))
    monkeypatch.setattr(module_guests, "WAIT_S", 5)
    monkeypatch.setattr(module_guests, "POLL_S", 0.01)
    return scripted


def hold(cell: bed_lease.Cell, *, labs: "list[str] | None" = None, pid: int = ME) -> None:
    """Write the lease record of a run held by *pid* (this process) with the view *labs*."""
    view = bed_lease.load_cell(LAB, cell.root, labs=labs) if labs else None
    wanted = ["modules"] if labs is None else labs
    resources = bed_lease.load_cell(LAB, cell.root, labs=wanted).resources
    cell.root.mkdir(parents=True, exist_ok=True)
    bed_lease.write_record(
        cell,
        bed_lease.Record(
            owner="test@here",
            user="test",
            pid=pid,
            pid_started=process_start(pid) or 0,
            groups=[],
            checkout="/checkout",
            since="2026-12-30T00:00:00Z",
            expires="2026-12-30T04:00:00Z",
            purpose="test",
            resources=resources,
            labs=None if view is None else view.labs,
        ),
    )


def noted(cell: bed_lease.Cell) -> "dict[str, str] | None":
    return json.loads(cell.record_path.read_text()).get("module_guests")


def start(cell, pid: int = ME, **kw) -> None:
    module_guests.start(cell, pid, **kw)


@pytest.fixture
def held(cell, bed):
    hold(cell, labs=["modules"])
    return cell


# --- the one decision ------------------------------------------------------------------------


def test_the_runner_and_the_lane_ask_one_function(held, bed, monkeypatch):
    asked: "list[tuple[str, str]]" = []

    def spy(on, guest, errors, **kw):
        asked.append((guest.element, "ready"))
        return True

    monkeypatch.setattr(ubuntu_ready, "ready", spy)
    monkeypatch.setattr(ubuntu_ready, "failure", lambda on, guest, errors, **kw: "")
    start(held)
    from_the_lane = set(asked)
    assert from_the_lane == {("ubumod1", "ready"), ("ubumod2", "ready")}

    asked.clear()
    table = runner_bed.hosts_table.read_hosts()
    view = runner_bed.bed_view(["modules"])
    for guest in view.guests:
        runner_bed.guest_ready(_Shell(), table, guest)
    assert set(asked) == from_the_lane


class _Shell:
    def run(self, argv, **_):
        return subprocess.CompletedProcess(argv, 0, "", "")


# --- the lease -------------------------------------------------------------------------------


def test_a_start_without_the_lease_is_refused_before_anything_is_asked(cell, bed, monkeypatch):
    ensured: "list[object]" = []
    monkeypatch.setattr(kernel_headers, "ensure", lambda *a, **k: ensured.append(1))
    with pytest.raises(BedError) as raised:
        start(cell)
    assert str(raised.value) == NOT_HELD
    assert bed.seen == []
    assert ensured == []


def test_a_lease_of_another_run_is_refused_the_same_way(cell, bed):
    holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        hold(cell, labs=["modules"], pid=holder.pid)
        with pytest.raises(BedError) as raised:
            start(cell)
        assert str(raised.value) == NOT_HELD
        assert bed.seen == []
    finally:
        holder.kill()
        holder.wait()


def test_a_unix_lease_is_refused(cell, bed):
    hold(cell, labs=["unix"])
    with pytest.raises(BedError, match="modules"):
        start(cell)
    assert bed.seen == []


def test_a_lease_of_the_whole_bed_that_does_not_hold_the_modules_hosts_is_refused(cell, bed):
    """The whole bed has no view, which the modules lab is not part of, until the lab is."""
    hold(cell, labs=None)
    cell_record = json.loads(cell.record_path.read_text())
    cell_record["resources"] = ["test1", "test2", "test3"]
    cell.record_path.write_text(json.dumps(cell_record))
    with pytest.raises(BedError, match="ubumod1"):
        start(cell)
    assert bed.seen == []


# --- what is found on the hops ---------------------------------------------------------------


@pytest.mark.parametrize("state", ["active", "activating", "deactivating"])
def test_an_old_kernel_guest_that_runs_refuses_the_start(held, bed, state):
    bed.old_kernel["test1"] = f"kmodcov-guest@kg54-64.service loaded {state} running a guest\n"
    with pytest.raises(BedError) as raised:
        start(held)
    text = str(raised.value)
    assert "kmodcov-guest@kg54-64.service" in text
    assert "make bed-reap" not in text, "the reap does not stop an old-kernel guest"
    assert "ssh test1 sudo -n systemctl stop kmodcov-guest@kg54-64.service" in text
    assert bed.starts == []
    listed = [a for a in bed.asked("test1") if a[:2] == ["systemctl", "list-units"]]
    assert listed
    assert "kmodcov-guest@*.service" in listed[0]


def test_a_unit_that_does_not_exist_names_the_vagrant_command(held, bed):
    bed.props["test2"]["LoadState"] = "not-found"
    with pytest.raises(BedError) as raised:
        start(held)
    assert "vagrant provision test2 --provision-with module-guest" in str(raised.value)
    assert bed.starts == [], "nothing was started"


def test_a_stopped_unit_is_started_and_an_active_one_only_checked(held, bed):
    bed.run_unit("test2", "already-running")
    start(held)
    assert bed.starts == ["test1"]
    assert not [a for a in bed.asked("test2") if a[:4] == ["sudo", "-n", "systemctl", "start"]]
    assert noted(held) == {
        f"test1/{UNITS['test1']}": "started-test1-1",
        f"test2/{UNITS['test2']}": "already-running",
    }


def test_a_guest_that_ended_during_the_run_is_not_started_again(held, bed):
    key = f"test2/{UNITS['test2']}"
    bed_lease.record_module_guests(
        held, {key: "the-start-of-this-run"}, bed_lease.read_record(held)
    )
    bed.run_unit("test1", "up")
    with pytest.raises(BedError, match="ubumod2 ended during this run"):
        start(held)
    assert bed.starts == []


def test_a_guest_in_another_start_than_the_noted_one_is_not_started_again(held, bed):
    bed.run_unit("test1", "up")
    bed.run_unit("test2", "another")
    bed_lease.record_module_guests(
        held, {f"test2/{UNITS['test2']}": "the-noted-one"}, bed_lease.read_record(held)
    )
    with pytest.raises(BedError, match="ubumod2 ended during this run"):
        start(held)


def test_an_enabled_unit_that_is_down_is_never_started(held, bed):
    bed.props["test1"].update(UnitFileState="enabled", ActiveState="failed")
    with pytest.raises(BedError, match="ubumod1 is down: its unit is enabled and failed"):
        start(held)
    assert bed.starts == []


# --- the wait --------------------------------------------------------------------------------


@pytest.fixture
def no_sleep(monkeypatch):
    """``wait_for``'s clock never reaches the bound: a second round would sleep."""

    def sleeps(seconds):
        raise AssertionError("the wait went on to a second round")

    monkeypatch.setattr(
        otto.utils, "time", type("Clock", (), {"monotonic": time.monotonic, "sleep": sleeps})
    )


def test_a_unit_that_ends_while_it_boots_fails_at_once(held, bed, no_sleep):
    bed.console["test1"] = [1]

    def dies(hop):
        bed.props["test1"]["ActiveState"] = "failed"

    bed.on_console = dies
    with pytest.raises(BedError) as raised:
        start(held)
    text = str(raised.value)
    assert f"ubumod1 (in test1) failed: {UNITS['test1']} is failed" in text
    assert "the console of test1" in text
    assert "passed" not in text


def test_a_kernel_panic_fails_at_once(held, bed, no_sleep):
    bed.console["test2"] = [1]
    bed.panic["test2"] = "Kernel panic - not syncing: VFS"
    with pytest.raises(BedError) as raised:
        start(held)
    assert "ubumod2 (in test2) failed: its console says: Kernel panic" in str(raised.value)


def test_the_console_of_an_earlier_start_is_not_ready(held, bed):
    bed.console["test1"] = [2, 1, 0]
    rounds: "list[str]" = []
    bed.on_console = lambda hop: rounds.append(hop) if hop == "test1" else None
    start(held)
    assert rounds == ["test1"] * 3, "ready only at the last"


def test_a_guest_that_ended_while_the_other_was_asked_is_not_ready(held, bed, no_sleep):
    def the_other_ends(hop):
        if hop == "test2":
            bed.props["test1"]["ActiveState"] = "inactive"

    bed.on_console = the_other_ends
    with pytest.raises(BedError, match=r"ubumod1 \(in test1\) failed: .* is inactive"):
        start(held)


def test_the_time_out_names_the_guest_that_was_not_ready_with_the_end_of_its_console(
    held, bed, monkeypatch
):
    monkeypatch.setattr(module_guests, "WAIT_S", 0.05)
    bed.console["test2"] = [1]
    with pytest.raises(BedError) as raised:
        start(held)
    text = str(raised.value)
    assert "not ready: ubumod2 (in test2)" in text
    assert "the console of test2" in text
    assert next(a for a in bed.asked("test2") if a[:2] == ["sh", "-c"])[4] == "25"


def test_the_wait_is_600_s_every_2_s():
    assert (module_guests.WAIT_S, module_guests.POLL_S) == (600, 2)


# --- the notes -------------------------------------------------------------------------------


def test_the_note_is_written_before_the_wait(held, bed):
    seen: "list[dict[str, str] | None]" = []
    bed.on_console = lambda hop: seen.append(noted(held))
    start(held)
    assert seen[0] == {
        f"test1/{UNITS['test1']}": "started-test1-1",
        f"test2/{UNITS['test2']}": "started-test2-2",
    }


def test_a_second_session_of_the_same_run_finds_the_same_starts(held, bed):
    children = [
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) for _ in range(2)
    ]
    try:
        start(held, children[0].pid)
        first = noted(held)
        start(held, children[1].pid)
        assert noted(held) == first
        assert bed.starts == ["test1", "test2"], "no second start"
        bed.props["test1"]["InvocationID"] = "another"
        with pytest.raises(BedError, match="ubumod1 ended during this run"):
            start(held, children[1].pid)
    finally:
        for child in children:
            child.kill()
            child.wait()


@pytest.mark.parametrize("ends", ["in the start", "after the start"])
def test_a_guest_whose_qemu_wrote_no_console_fails_with_the_journal_of_its_unit(held, bed, ends):
    """A QEMU that refuses its arguments tells only systemd, mostly after the start returned."""
    bed.tail["test1"] = ""
    bed.journal["test1"] = "qemu-system-aarch64: could not load the firmware"
    if ends == "in the start":
        bed.start_answer["test1"] = Answer(1, "", "Job failed")
    else:

        def show(hop: str) -> None:
            if hop == "test1" and bed.counts[hop, "show"] > 2:  # before the start, and after it
                bed.props[hop]["ActiveState"] = "failed"

        bed.on_show = show
    with pytest.raises(BedError) as raised:
        start(held)
    assert f"== the journal of {UNITS['test1']} in test1\n{bed.journal['test1']}" in str(
        raised.value
    )
    assert (f"{UNITS['test1']} is failed" in str(raised.value)) is (ends == "after the start")


# --- the command line ------------------------------------------------------------------------


def test_the_command_line_exits_0_when_the_guests_are_ready_and_1_with_the_reason(
    held, bed, capsys, monkeypatch
):
    argv = ["start", "--lab", str(LAB), "--root", str(held.root), "--pid", str(ME)]
    bed.props["test1"].update(UnitFileState="enabled", ActiveState="failed")
    assert module_guests.main(argv) == 1
    assert "ubumod1 is down" in capsys.readouterr().err
    bed.props["test1"].update(UnitFileState="disabled", ActiveState="inactive")
    assert module_guests.main(argv) == 0
    assert "ready" in capsys.readouterr().out


# --- --if-selected: the lanes that name paths start the guests only for a module test ---------


@pytest.fixture
def starts(monkeypatch) -> "list[int]":
    """The pids :func:`module_guests.start` was asked for: the command line's own work stubbed."""
    asked: "list[int]" = []
    monkeypatch.setattr(module_guests, "start", lambda cell, pid, **kw: asked.append(pid))
    return asked


def _selecting(expression: str, *paths: str, root: "Path | None" = None) -> "list[str]":
    argv = ["start", "--lab", str(LAB), "--pid", str(ME), "--if-selected", expression]
    if root is not None:
        argv += ["--root", str(root)]
    return [*argv, "--unless-all-under", "tests/unit", "--", *paths]


def test_a_run_that_takes_no_lease_starts_nothing_and_collects_nothing(starts, monkeypatch, capsys):
    """`make quick` over tests/unit leases nothing, so its guests are not started either."""

    def refuse(*args, **kwargs):
        raise AssertionError("a child pytest was started")

    monkeypatch.setattr(module_guests.subprocess, "run", refuse)
    assert module_guests.main(_selecting("not x", "tests/unit/test_bed_parts_guard.py")) == 0
    assert starts == []
    assert capsys.readouterr().out.count("\n") == 1


def test_a_selection_of_nothing_says_so_in_one_line_and_exits_0(starts, monkeypatch, capsys):
    monkeypatch.setattr(
        module_guests.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 5)
    )
    assert module_guests.main(_selecting("not x", "tests/e2e/x.py")) == 0
    out = capsys.readouterr()
    assert out.out.count("\n") == 1
    assert "no module test" in out.out
    assert out.err == ""
    assert starts == []


def test_a_selection_of_a_module_test_starts_the_guests(starts, held, monkeypatch):
    monkeypatch.setattr(
        module_guests.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 0)
    )
    assert module_guests.main(_selecting("not x", "tests/e2e/x.py", root=held.root)) == 0
    assert starts == [ME]


def test_a_collection_that_fails_fails_the_step_and_starts_nothing(starts, monkeypatch, capsys):
    done = subprocess.CompletedProcess([], 2, stdout="boom on stdout", stderr="boom on stderr")
    monkeypatch.setattr(module_guests.subprocess, "run", lambda argv, **kw: done)
    assert module_guests.main(_selecting("not x", "tests/e2e/x.py")) == 1
    message = capsys.readouterr().err
    assert "boom on stdout" in message
    assert "boom on stderr" in message
    assert starts == []


def test_a_collection_that_hangs_fails_the_step(starts, monkeypatch, capsys):
    def hang(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(module_guests.subprocess, "run", hang)
    assert module_guests.main(_selecting("not x", "tests/e2e/x.py")) == 1
    assert "did not finish" in capsys.readouterr().err
    assert starts == []


def test_the_collection_is_a_plain_one_in_the_environment_of_the_leg(monkeypatch):
    """No coverage, no xdist, no random order, no cache: only what the paths and `-m` select."""
    seen: "list[tuple[list[str], dict]]" = []

    def collect(argv, **kwargs):
        seen.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 5)

    monkeypatch.setattr(module_guests.subprocess, "run", collect)
    monkeypatch.setenv("PYTEST_ADDOPTS", "--randomly-seed=7")
    assert (
        module_guests.selects_a_module_test("not busybox", ["tests/e2e/a.py::t", "tests/b"])
        is False
    )
    [(argv, kwargs)] = seen
    assert argv[:3] == [sys.executable, "-m", "pytest"]
    assert argv[3:] == [
        "--collect-only",
        "-q",
        "--no-cov",
        "-n0",
        "-m",
        "bed_modules and (not busybox)",
        "tests/e2e/a.py::t",
        "tests/b",
    ]
    assert kwargs["env"] == dict(os.environ), "the leg's own environment, nothing added or dropped"
    assert kwargs["timeout"] == module_guests.COLLECT_S


@pytest.mark.parametrize("addopts", [None, "--randomly-seed=123", "--lf", "-n 4"])
@pytest.mark.parametrize(("body", "expected"), [("", False), ("@pytest.mark.bed_modules\n", True)])
def test_a_real_collection_selects_what_the_expression_says(
    tmp_path, monkeypatch, body, expected, addopts
):
    """The exit status of a real child pytest is what the answer is read from, whatever
    PYTEST_ADDOPTS the run carries (an option the child refuses would fail the step)."""
    (tmp_path / "test_probe.py").write_text(f"import pytest\n\n\n{body}def test_t():\n    pass\n")
    monkeypatch.chdir(tmp_path)
    if addopts is None:
        monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    else:
        monkeypatch.setenv("PYTEST_ADDOPTS", addopts)
    assert module_guests.selects_a_module_test("not nothing", ["test_probe.py"]) is expected


def test_the_collection_leaves_the_last_failed_list_of_the_leg_as_it_was(tmp_path, monkeypatch):
    """`--lf` reads the cache of the run before; the child collection must not change it."""
    (tmp_path / "test_probe.py").write_text(
        "import pytest\n\n\n@pytest.mark.bed_modules\ndef test_t():\n    assert False\n"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-n0", "-p", "no:randomly", "test_probe.py"],
        check=False,
        capture_output=True,
    )
    cache = tmp_path / ".pytest_cache" / "v" / "cache" / "lastfailed"
    before = cache.read_text()
    assert "test_t" in before
    monkeypatch.setenv("PYTEST_ADDOPTS", "--lf")
    assert module_guests.selects_a_module_test("not nothing", ["test_probe.py"]) is True
    assert cache.read_text() == before


def test_a_start_without_a_selection_is_the_one_it_always_was(held, bed, capsys):
    argv = ["start", "--lab", str(LAB), "--root", str(held.root), "--pid", str(ME)]
    assert module_guests.main(argv) == 0
    assert bed.starts, "the guests were started"


def test_a_start_names_no_other_row_than_the_tables_module_guests():
    assert {g.element for g in ROWS} == {"ubumod1", "ubumod2"}
    assert GUESTS["ubumod1"].hop == "test1"


# --- every start is noted, on every path --------------------------------------------------------


def key_of(hop: str) -> str:
    return f"{hop}/{UNITS[hop]}"


def test_the_second_hop_failing_after_the_first_start_leaves_the_first_noted(held, bed):
    bed.start_answer["test2"] = Answer(1, "", "Unit ubumod2 not found")
    bed.start_does_nothing.add("test2")
    with pytest.raises(BedError) as raised:
        start(held)
    assert "Unit ubumod2 not found" in str(raised.value)
    assert "the console of test2" in str(raised.value)
    assert noted(held) == {key_of("test1"): "started-test1-1", key_of("test2"): ""}
    with pytest.raises(BedError, match="ubumod2 was started by this run and did not come up"):
        start(held)
    assert bed.starts == ["test1", "test2"], "the next call started nothing"


def test_a_start_that_ssh_cut_while_the_unit_came_up_is_noted_with_its_id_and_fails(held, bed):
    bed.start_answer["test1"] = Answer(124, "", "ssh timed out after 25s")
    with pytest.raises(BedError, match="ssh timed out after 25s"):
        start(held)
    assert noted(held) == {key_of("test1"): "started-test1-1"}
    assert bed.starts == ["test1"]


def test_an_empty_id_after_a_start_that_succeeded_fails_with_the_console_and_is_never_started_again(
    held, bed
):
    bed.no_id_after_start.add("test1")
    with pytest.raises(BedError) as raised:
        start(held)
    assert "no InvocationID" in str(raised.value)
    assert "the console of test1" in str(raised.value)
    assert noted(held) == {key_of("test1"): ""}
    with pytest.raises(BedError, match="ubumod1 was started by this run and did not come up"):
        start(held)
    assert bed.starts == ["test1"]


def test_a_guest_up_without_a_note_is_noted_before_anything_is_started(held, bed):
    bed.run_unit("test2", "already-running")
    seen: "list[object]" = []
    original = bed.answer

    def watching(hop, argv):
        if argv[:4] == ["sudo", "-n", "systemctl", "start"]:
            seen.append(noted(held))
        return original(hop, argv)

    bed.answer = watching
    start(held)
    assert seen == [{key_of("test2"): "already-running", key_of("test1"): ""}]


def test_a_note_that_is_an_id_is_never_replaced_by_another_id(held, bed):
    record = bed_lease.read_record(held)

    def another_session(hop):
        if bed.counts.get((hop, "show")) == 2 and hop == "test1":
            bed_lease.record_module_guests(held, {key_of("test1"): "someone-elses"}, record)

    bed.on_show = another_session
    with pytest.raises(BedError, match="ubumod1 ended during this run"):
        start(held)
    assert noted(held)[key_of("test1")] == "someone-elses"


def test_a_reap_that_dropped_the_reservation_meanwhile_is_said_and_no_id_is_noted(held, bed):
    record = bed_lease.read_record(held)
    original = bed.answer

    def reaped_during_the_start(hop, argv):
        answer = original(hop, argv)
        if hop == "test1" and argv[:4] == ["sudo", "-n", "systemctl", "start"]:
            bed_lease.record_module_guests(held, None, record)
        return answer

    bed.answer = reaped_during_the_start
    with pytest.raises(BedError, match=r"a reap ran meanwhile.*running.*make bed-reap"):
        start(held)
    assert not noted(held)


# --- the lease is this run's when the guests are started -----------------------------------------


def test_a_lease_that_vanished_while_the_headers_were_made_starts_nothing(held, bed, monkeypatch):
    monkeypatch.setattr(kernel_headers, "ensure", lambda *a, **k: held.record_path.unlink())
    with pytest.raises(BedError, match="lease changed"):
        start(held)
    assert bed.seen == []
    assert bed.starts == []


def test_a_lease_another_run_took_while_the_headers_were_made_is_left_alone(held, bed, monkeypatch):
    holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])

    def another_run_takes_it(*a, **k):
        hold(held, labs=["modules"], pid=holder.pid)

    monkeypatch.setattr(kernel_headers, "ensure", another_run_takes_it)
    try:
        with pytest.raises(BedError, match="lease changed"):
            start(held)
        assert bed.starts == []
        assert noted(held) is None
    finally:
        holder.kill()
        holder.wait()


def test_a_lease_that_goes_while_the_units_are_read_starts_nothing(held, bed):
    bed.on_show = lambda hop: held.record_path.unlink(missing_ok=True)
    with pytest.raises(BedError, match="lease changed"):
        start(held)
    assert bed.starts == []


# --- the ssh way and a hop that does not answer --------------------------------------------------


def test_the_way_to_a_hop_is_ssh_with_the_labs_credentials_and_a_quoted_command(cell, monkeypatch):
    from scripts import lab_health
    from scripts._lab_document import cell_hosts

    hosts = lab_health._hop_index(cell_hosts(LAB, ["modules"]))
    user, password = lab_health._ssh_user_pass(hosts["test2"]["creds"])
    calls: "list[tuple[str, str, str, str]]" = []

    def ssh(ip, login, secret, command, timeout=25.0):
        calls.append((ip, login, secret, command))
        return 3, "out", "err"

    monkeypatch.setattr(lab_health, "_run_ssh", ssh)
    on = module_guests.reach(cell)("test2")
    answer = on(["grep", "-q", ubuntu_ready.CLOUD_INIT_DONE, "/home/x y/console.log"])
    on(ubuntu_ready.console_command(UBUMOD2, 25))
    assert answer == Answer(3, "out", "err")
    assert calls[0] == (
        hosts["test2"]["ip"],
        user,
        password,
        "grep -q 'Cloud-init v\\. .* finished at' '/home/x y/console.log'",
    )
    assert calls[1][3].startswith("sh -c ")
    assert calls[1][3].endswith(f" sh 25 {UBUMOD2.home}/console.log")
    with pytest.raises(BedError, match="nohop is not a host of the lab modules"):
        module_guests.reach(cell)("nohop")


UBUMOD2 = GUESTS["ubumod2"]


def test_the_old_kernel_units_that_cannot_be_read_refuse_the_start(held, bed):
    bed.unanswered["test1", "list"] = (0, Answer(255, ""))
    with pytest.raises(BedError, match="old-kernel guests could not be read in test1"):
        start(held)
    assert bed.starts == []


def test_a_unit_that_cannot_be_read_refuses_the_start(held, bed):
    bed.unanswered["test2", "show"] = (0, Answer(255, ""))
    with pytest.raises(BedError, match="could not be read in test2"):
        start(held)
    assert bed.starts == []


def test_a_start_that_no_hop_answers_fails_with_the_reason_and_is_noted(held, bed):
    bed.unanswered["test1", "start"] = (0, Answer(255, "", "ssh: connect refused"))
    with pytest.raises(BedError, match=r"status 255.*ssh: connect refused"):
        start(held)
    assert bed.starts == []
    assert noted(held) == {key_of("test1"): ""}


def test_a_unit_that_cannot_be_read_after_its_start_fails_and_the_next_is_not_started(held, bed):
    bed.unanswered["test1", "show"] = (1, Answer(255, ""))
    with pytest.raises(BedError, match="could not be read in test1"):
        start(held)
    assert bed.starts == ["test1"]
    assert noted(held) == {key_of("test1"): ""}


@pytest.mark.parametrize("state", list(module_guests.STOPPED))
def test_an_old_kernel_unit_that_is_stopped_does_not_refuse_the_start(held, bed, state):
    bed.old_kernel["test1"] = f"kmodcov-guest@kg54-64.service loaded {state} dead a guest\n"
    start(held)
    listed = next(a for a in bed.asked("test1") if a[:2] == ["systemctl", "list-units"])
    assert "--all" in listed, "a unit that is not active is listed too, and judged by its state"


# --- the refusal of a start that was asked and never read ----------------------------------------


def test_a_start_asked_and_never_read_is_refused_and_names_the_command_that_clears_it(held, bed):
    bed_lease.record_module_guests(held, {key_of("test1"): ""}, bed_lease.read_record(held))
    with pytest.raises(BedError, match=r"ubumod1 was started by this run.*make bed-reap"):
        start(held)
    assert bed.starts == []


def test_a_record_of_another_run_is_the_lease_that_changed_never_a_guest_that_ended(held, bed):
    """The note is judged against the record of the run that asked, under the lease's lock."""
    stale = bed_lease.read_record(held)
    holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        hold(held, labs=["modules"], pid=holder.pid)
        other = bed_lease.read_record(held)
        bed_lease.record_module_guests(held, {key_of("test1"): "noted-by-the-other"}, other)
        with pytest.raises(BedError, match="lease changed"):
            module_guests._note(held, stale, ROWS[0], "mine")
        assert noted(held) == {key_of("test1"): "noted-by-the-other"}
    finally:
        holder.kill()
        holder.wait()


# --- settle: judge the guests against the lease and stop them ------------------------------------

K1, K2 = key_of("test1"), key_of("test2")


def note(cell, **notes: str) -> None:
    """Note on the held lease: ``K1=`` / ``K2=`` keyed values."""
    named = {K1: notes["k1"]} if "k1" in notes else {}
    named |= {K2: notes["k2"]} if "k2" in notes else {}
    assert bed_lease.record_module_guests(cell, named, bed_lease.read_record(cell))


def names(guests) -> "list[str]":
    return [g.element for g in guests]


def test_a_guest_on_demand_that_is_not_running_and_has_no_note_is_left_alone(held, bed):
    settled = module_guests.settle(held)
    assert (settled.lost, settled.stopped, settled.unread) == ([], [], [])
    assert names(settled.down) == ["ubumod1", "ubumod2"]
    assert bed.stops == []


def test_a_guest_running_in_its_noted_start_is_stopped_read_back_and_its_note_cleared(held, bed):
    bed.run_unit("test1", "the-start")
    note(held, k1="the-start")
    settled = module_guests.settle(held)
    assert names(settled.stopped) == ["ubumod1"]
    assert settled.lost == []
    assert bed.stops == ["test1"]
    assert noted(held) in (None, {})
    shown = [a for hop, a in bed.seen if hop == "test1" and a[:2] == ["systemctl", "show"]]
    assert len(shown) == 2, "read, then read back after the stop"


def test_the_console_is_looked_at_before_the_unit_and_a_qemu_that_ends_between_is_lost(held, bed):
    bed.run_unit("test1", "the-start")
    note(held, k1="the-start")
    bed.on_panic_look = lambda hop: bed.props[hop].update(ActiveState="inactive")
    settled = module_guests.settle(held, stop=False)
    assert names(settled.lost) == ["ubumod1"], "judged by the unit as it is after the console"
    calls = [a[0] if a[0] != "grep" else "console" for hop, a in bed.seen if hop == "test1"]
    assert [c for c in calls if c in ("console", "systemctl")] == ["console", "systemctl"]


def test_a_noted_guest_that_is_not_running_is_lost(held, bed):
    note(held, k1="the-start")
    settled = module_guests.settle(held)
    assert names(settled.lost) == ["ubumod1"]
    assert bed.stops == [], "it is stopped already"
    assert noted(held) in (None, {})


def test_a_noted_guest_in_another_start_is_stopped_and_lost(held, bed):
    bed.run_unit("test1", "another")
    note(held, k1="the-start")
    settled = module_guests.settle(held)
    assert names(settled.lost) == ["ubumod1"]
    assert names(settled.stopped) == ["ubumod1"]


def test_a_guest_running_with_no_note_is_stopped_and_not_lost(held, bed):
    bed.run_unit("test1", "by-hand")
    settled = module_guests.settle(held)
    assert names(settled.stopped) == ["ubumod1"]
    assert settled.lost == []


@pytest.mark.parametrize(
    ("note_of", "lost"),
    [
        pytest.param(None, False, id="no note: nothing was started"),
        pytest.param("", False, id="empty note: the start failed and said so, no test ran"),
        pytest.param("the-start", True, id="an id: tests ran in that start"),
    ],
)
def test_only_an_id_is_a_start_whose_loss_counts(held, bed, note_of, lost):
    """A guest in a start the note does not name: with no id, no test ran in the noted one."""
    bed.run_unit("test1", "another")
    if note_of is not None:
        note(held, k1=note_of)
    settled = module_guests.settle(held)
    assert (names(settled.lost) == ["ubumod1"]) is lost
    assert names(settled.stopped) == ["ubumod1"], "stopped like any other"
    assert noted(held) in (None, {}), "and the note is cleared"


def test_an_enabled_guest_is_left_running_and_its_note_is_cleared(held, bed):
    bed.props["test1"].update(UnitFileState="enabled")
    bed.run_unit("test1", "the-start")
    note(held, k1="the-start")
    settled = module_guests.settle(held)
    assert (settled.lost, settled.stopped) == ([], [])
    assert "ubumod1" not in names(settled.down)
    assert bed.stops == []
    assert noted(held) in (None, {})


def test_an_enabled_guest_that_is_dead_is_not_down_and_is_lost_when_noted(held, bed):
    bed.props["test1"].update(UnitFileState="enabled", ActiveState="failed")
    settled = module_guests.settle(held)
    assert "ubumod1" not in names(settled.down)
    assert settled.lost == []
    note(held, k1="the-start")
    assert names(module_guests.settle(held).lost) == ["ubumod1"]


def test_a_unit_that_does_not_exist_is_passed_over_and_lost_only_when_noted(held, bed):
    bed.props["test1"].update(LoadState="not-found", ActiveState="inactive", UnitFileState="")
    settled = module_guests.settle(held)
    assert settled.lost == []
    assert "ubumod1" in names(settled.down)
    note(held, k1="the-start")
    assert names(module_guests.settle(held).lost) == ["ubumod1"]
    assert bed.stops == []


@pytest.mark.parametrize(
    "gone", [{"LoadState": "not-found", "UnitFileState": ""}, {"LoadState": "masked"}]
)
def test_a_guest_that_still_runs_in_its_noted_start_is_not_lost_whatever_its_unit_file_says(
    held, bed, gone
):
    bed.run_unit("test1", "the-start")
    bed.props["test1"].update(gone)
    note(held, k1="the-start")
    assert module_guests.settle(held, stop=False).lost == []


def test_a_stop_that_reads_back_deactivating_is_recorded_not_raised_and_the_other_is_settled(
    held, bed
):
    bed.run_unit("test1", "the-start")
    bed.run_unit("test2", "two")
    bed.after_stop["test1"] = "deactivating"
    note(held, k1="the-start", k2="two")
    settled = module_guests.settle(held)
    [(guest, why)] = settled.not_stopped
    assert guest.element == "ubumod1"
    assert f"{UNITS['test1']} in test1 is deactivating after its stop" in why
    assert names(settled.stopped) == ["ubumod2"]
    assert "ubumod1" not in names(settled.down)
    assert noted(held) in (None, {}), "a note is dropped before its guest is stopped"


def test_a_stop_that_asks_for_a_password_fails_at_once_with_its_reason(held, bed):
    bed.run_unit("test1", "x")
    bed.stop_answer["test1"] = Answer(1, "", "sudo: a password is required")
    [(guest, why)] = module_guests.settle(held).not_stopped
    assert guest.element == "ubumod1"
    assert "sudo: a password is required" in why


def test_a_loss_is_named_before_the_guest_is_stopped_and_before_its_note_is_dropped(held, bed):
    bed.run_unit("test1", "another")
    note(held, k1="the-start")
    seen: "list[tuple[str, list[str], object]]" = []
    settled = module_guests.settle(
        held, on_lost=lambda guest, why: seen.append((guest.element, list(bed.stops), noted(held)))
    )
    assert seen == [("ubumod1", [], {K1: "the-start"})]
    assert names(settled.lost) == ["ubumod1"]


def test_every_sudo_is_sudo_n(held, bed):
    bed.run_unit("test1", "a")
    module_guests.settle(held)
    start(held)
    sudos = [a for _hop, a in bed.seen if a[0] == "sudo"]
    assert sudos
    assert all(a[:2] == ["sudo", "-n"] for a in sudos)


def test_a_unit_is_down_only_when_it_is_not_running_whatever_its_file_says(held, bed):
    for props in (
        {"LoadState": "not-found", "UnitFileState": ""},
        {"LoadState": "masked", "UnitFileState": "masked"},
    ):
        bed.props["test1"].update(props, ActiveState="active", InvocationID="x")
        bed.stops.clear()
        look = module_guests.settle(held, stop=False)
        assert "ubumod1" not in names(look.down)
        settled = module_guests.settle(held)
        assert names(settled.stopped) == ["ubumod1"]
        assert "ubumod1" in names(settled.down), "stopped now"


def test_a_lease_that_is_no_longer_this_runs_stops_the_settling_and_keeps_what_was_found(held, bed):
    bed.run_unit("test1", "another")
    note(held, k1="the-start")
    bed.on_show = lambda hop: held.record_path.unlink(missing_ok=True)
    said: "list[str]" = []
    settled = module_guests.settle(held, on_lost=lambda guest, why: said.append(guest.element))
    assert names(settled.lost) == ["ubumod1"] == said
    assert settled.lease_changed
    assert bed.stops == [], "nothing is stopped under a lease that is not this run's"
    assert [a for _h, a in bed.seen if a[:2] == ["systemctl", "show"]][1:] == [], "no guest after"


def test_a_hop_that_does_not_answer_is_unread_and_keeps_its_notes_while_the_other_is_settled(
    held, bed
):
    bed.unanswered["test1", "show"] = (0, Answer(255, "", "ssh: refused"))
    bed.run_unit("test2", "two")
    note(held, k1="one", k2="two")
    settled = module_guests.settle(held)
    assert [(u.guest.element, u.noted) for u in settled.unread] == [("ubumod1", True)]
    assert settled.unread[0].why.startswith("the state of")
    assert names(settled.stopped) == ["ubumod2"]
    assert noted(held) == {K1: "one"}
    assert "ubumod1" not in names(settled.down)


def test_an_unread_guest_with_no_note_says_so(held, bed):
    bed.unanswered["test2", "show"] = (0, Answer(255, ""))
    settled = module_guests.settle(held)
    assert [(u.guest.element, u.noted) for u in settled.unread] == [("ubumod2", False)]


def test_a_view_without_the_modules_lab_looks_at_no_guest_and_keeps_every_note(held, bed):
    bed.run_unit("test1", "one")
    note(held, k1="one")
    narrow = dataclasses.replace(held, view=["unix"])
    settled = module_guests.settle(narrow)
    assert (settled.lost, settled.stopped, settled.down, settled.unread) == ([], [], [], [])
    assert bed.seen == []
    assert bed.stops == []
    assert noted(held) == {K1: "one"}


@pytest.mark.parametrize("metadata", [None, {"requested_only": True}])
def test_the_whole_bed_of_a_lab_file_without_the_modules_lab_looks_at_no_guest(
    held, monkeypatch, tmp_path, metadata
):
    """No view is the whole bed of that file: one with no such lab, or one that leaves it out."""
    lab_file = tmp_path / "other" / "lab.json"
    lab_file.parent.mkdir()
    labs = {"plain": {}} if metadata is None else {"plain": {}, "modules": {"metadata": metadata}}
    lab_file.write_text(json.dumps({"labs": labs, "elements": []}))

    def no_way(cell):
        raise AssertionError("the hops of the module guests were looked up")

    monkeypatch.setattr(module_guests, "reach", no_way)
    settled = module_guests.settle(dataclasses.replace(held, lab_file=lab_file))
    assert settled.failures() == []
    assert (settled.lost, settled.stopped, settled.unread) == ([], [], [])


def test_only_the_notes_of_the_guests_looked_at_are_cleared(held, bed):
    note(held, k1="one")
    assert bed_lease.record_module_guests(
        held, {"test9/other.service": "kept"}, bed_lease.read_record(held)
    )
    module_guests.settle(held)
    assert noted(held) == {"test9/other.service": "kept"}


def test_without_stop_nothing_is_stopped_and_no_note_is_cleared(held, bed):
    bed.run_unit("test1", "another")
    note(held, k1="one")
    settled = module_guests.settle(held, stop=False)
    assert names(settled.lost) == ["ubumod1"]
    assert settled.stopped == []
    assert bed.stops == []
    assert noted(held) == {K1: "one"}
    assert bed.props["test1"]["ActiveState"] == "active"


def test_a_second_request_for_the_first_note_is_refused_as_a_start_already_asked(held, bed):
    bed_lease.record_module_guests(held, {K1: ""}, bed_lease.read_record(held))
    with pytest.raises(BedError, match=r"ubumod1.*asked"):
        module_guests._note(held, bed_lease.read_record(held), ROWS[0], "")


def test_a_guest_whose_console_says_panic_is_lost_and_named_with_the_line(held, bed):
    bed.run_unit("test1", "the-start")
    bed.panic["test1"] = "Kernel panic - not syncing: Fatal exception"
    note(held, k1="the-start")
    said: "list[str]" = []
    settled = module_guests.settle(held, on_lost=lambda guest, why: said.append(why))
    assert names(settled.lost) == ["ubumod1"]
    assert said == ["its console says: Kernel panic - not syncing: Fatal exception"]
    assert names(settled.stopped) == ["ubumod1"], "and it is stopped as any other"


def test_a_healthy_noted_guest_is_not_lost_and_an_unnoted_one_is_not_looked_at(held, bed):
    bed.run_unit("test1", "the-start")
    bed.run_unit("test2", "two")
    bed.panic["test2"] = "Kernel panic - left over"
    note(held, k1="the-start")
    assert module_guests.settle(held).lost == []


def test_a_console_that_cannot_be_read_is_unread_keeps_the_note_and_stops_nothing(held, bed):
    bed.run_unit("test1", "the-start")
    bed.console_unreadable.add("test1")
    note(held, k1="the-start")
    settled = module_guests.settle(held)
    [unread] = settled.unread
    assert unread.guest.element == "ubumod1"
    assert "could not be read" in unread.why
    assert bed.stops == []
    assert noted(held) == {K1: "the-start"}


def test_a_settling_for_a_lease_that_is_another_runs_touches_nothing(held, bed):
    bed.run_unit("test1", "the-start")
    mine = bed_lease.read_record(held)
    note(held, k1="the-start")
    other = dataclasses.replace(
        bed_lease.read_record(held), pid_started=mine.pid_started + 1, module_guests={K1: "x"}
    )
    bed_lease.write_record(held, other)
    settled = module_guests.settle(held, held=mine)
    assert settled.lease_changed
    assert bed.seen == []
    assert bed.stops == []
    assert noted(held) == {K1: "x"}


# --- running: what an old-kernel guest asks before it starts ------------------------------------

BOTH = ("test1", "test2")


def test_nothing_runs_when_both_units_are_down(cell, bed):
    assert module_guests.running(cell, BOTH) == []


def test_a_guest_that_runs_is_named_by_its_unit(cell, bed):
    bed.run_unit("test2", "two")
    assert module_guests.running(cell, BOTH) == [UNITS["test2"]]


def test_only_the_hops_asked_for_are_asked(cell, bed):
    bed.run_unit("test2", "two")
    assert module_guests.running(cell, ["test1"]) == []
    assert {hop for hop, _argv in bed.seen} == {"test1"}


def test_a_hop_that_is_not_asked_may_fail_to_answer(cell, bed):
    bed.unanswered["test2", "show"] = (0, Answer(255, "", "ssh: refused"))
    assert module_guests.running(cell, ["test1"]) == []
    assert bed.seen
    assert all(hop == "test1" for hop, _argv in bed.seen)


@pytest.mark.parametrize("state", ["activating", "deactivating", "reloading"])
def test_a_guest_that_is_not_stopped_runs_too(cell, bed, state):
    bed.props["test1"].update(ActiveState=state)
    bed.run_unit("test2", "two")
    assert module_guests.running(cell, BOTH) == [UNITS["test1"], UNITS["test2"]]


@pytest.mark.parametrize("state", list(module_guests.STOPPED))
def test_a_guest_that_is_stopped_does_not_run(cell, bed, state):
    bed.props["test1"].update(ActiveState=state)
    assert module_guests.running(cell, BOTH) == []


def test_a_hop_that_does_not_answer_is_an_error_naming_it_never_nothing_running(cell, bed):
    bed.unanswered["test2", "show"] = (0, Answer(255, "", "ssh: refused"))
    with pytest.raises(BedError, match="test2"):
        module_guests.running(cell, BOTH)


def test_running_asks_through_the_one_way_to_a_hop(cell, bed):
    module_guests.running(cell, BOTH)
    assert {hop for hop, _argv in bed.seen} == set(UNITS)
    assert all(argv[:2] == ["systemctl", "show"] for _hop, argv in bed.seen)


# --- leave: a test process ends its use of the guests ------------------------------------------


def test_a_process_that_holds_no_lease_cannot_leave(cell, bed):
    with pytest.raises(BedError, match="make bed-lease"):
        module_guests.leave(cell, ME)
    assert bed.seen == []


def test_leaving_stops_the_guests_that_run_on_demand(held, bed):
    bed.run_unit("test1", "one")
    bed.run_unit("test2", "two")
    note(held, k1="one", k2="two")
    module_guests.leave(held, ME)
    assert sorted(bed.stops) == ["test1", "test2"]
    assert noted(held) in (None, {})


def test_leaving_leaves_an_enabled_guest_running(held, bed):
    bed.props["test1"].update(UnitFileState="enabled")
    bed.run_unit("test1", "one")
    module_guests.leave(held, ME)
    assert bed.stops == []


def test_a_guest_that_ended_during_the_run_fails_the_leaving_and_is_named(held, bed):
    note(held, k1="one")
    with pytest.raises(BedError, match="ubumod1 on test1 ended DURING THIS RUN"):
        module_guests.leave(held, ME)


def test_a_stop_that_did_not_take_fails_the_leaving(held, bed):
    bed.run_unit("test1", "one")
    bed.after_stop["test1"] = "deactivating"
    with pytest.raises(BedError, match="ubumod1 on test1 was not stopped"):
        module_guests.leave(held, ME)


def test_a_hop_that_does_not_answer_fails_the_leaving(held, bed):
    bed.unanswered["test1", "show"] = (0, Answer(255, ""))
    with pytest.raises(BedError, match="ubumod1 on test1 not read"):
        module_guests.leave(held, ME)
