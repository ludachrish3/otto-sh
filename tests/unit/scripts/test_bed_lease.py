"""Pins for scripts/bed_lease.py: one holder per bed cell, dead runs taken over, otto reads it.

The holder in most tests is a real child process in a session of its own (a
run this test process is NOT part of), and the asker is this process: a
child of this process would be a descendant of a holder that is this
process, which is the re-entrant case, tested on its own.
"""

import ast
import contextlib
import json
import os
import shlex
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import pytest

from otto.reservations.identity import resolve_username
from otto.reservations.json_backend import _JsonReservationBackend
from otto.utils import wait_for
from scripts import bed_lease
from scripts.process_group import process_state, signal_group
from tests._fixtures.labdata import lab_data_path, tech1_lab_source
from tests._fixtures.lease_env import LEASE_ENV_PREFIX, lease_free_environ
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.project_scaffold import make_project

pytestmark = pytest.mark.interpreter_agnostic

LAB = lab_data_path("tech1")
ME = os.getpid()


def _run(root: Path, *argv: str, env: "dict[str, str] | None" = None) -> int:
    """Call the script's ``main`` in-process against *root*; return its exit status.

    The process environment is the script's, so for the call it is the lease-free one
    (:mod:`tests._fixtures.lease_env`) plus the root, the drain and *env*; the original
    is restored afterwards.
    """
    full = {"BED_LEASE_ROOT": str(root), "BED_LEASE_DRAIN": "1", **(env or {})}
    with mock.patch.dict(os.environ, lease_free_environ(**full), clear=True):
        return bed_lease.main(["--lab", str(LAB), *argv])


def _record(root: Path) -> dict:
    return json.loads((root / "tech1.json").read_text())


def _rendered(root: Path) -> dict:
    return json.loads((root / "tech1.reservations.json").read_text())


def _write_record(root: Path, record: dict) -> None:
    (root / "tech1.json").write_text(json.dumps(record))


def _sleeper(seconds: float, *, new_session: bool = True) -> "subprocess.Popen[bytes]":
    return subprocess.Popen(
        [sys.executable, "-c", f"import time; time.sleep({seconds})"],
        start_new_session=new_session,
    )


def _gone_pid() -> int:
    proc = _sleeper(0, new_session=False)
    proc.wait()
    return proc.pid


def test_a_pipeline_sibling_of_the_holder_is_not_a_survivor(root):
    """`make lane 2>&1 | tee log`: tee shares make's group, is not the run's, and never ends it."""
    # The run is the inner shell (the lane's make); `cat` is its launcher's other
    # pipeline member, so it shares the group without being the run's.
    done = _run_shell(
        root,
        f"sh -c '{SCRIPT} acquire --pid $$ && {SCRIPT} release --pid $$' | cat; echo DONE",
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "released by pid" in done.stdout, done.stdout
    assert "kept" not in done.stdout
    assert not (root / "tech1.json").exists()


def test_survivors_keeps_a_worker_a_subreaper_adopted(monkeypatch):
    """A sibling is the parent's other child started beside the holder; an adopted worker is not.

    `tee` was started by the shell within the window of the holder's own start;
    `orphan` was adopted by a subreaper above the shell; `adopted` was adopted by
    the shell itself (a launcher that is a subreaper) but long after the holder
    started; `worker` is the holder's own descendant.
    """
    holder, shell, subreaper, tee, orphan, worker, adopted = 100, 90, 80, 101, 102, 103, 104
    parents = {
        holder: shell,
        shell: subreaper,
        subreaper: 1,
        tee: shell,
        orphan: subreaper,
        worker: holder,
        adopted: shell,
    }
    ticks = os.sysconf("SC_CLK_TCK")
    starts = {
        holder: 1000,
        tee: 1000 + ticks,
        orphan: 1000,
        worker: 9000,
        adopted: 1000 + 5 * ticks,
    }

    def ancestors(pid: int) -> list[int]:
        chain: list[int] = []
        while pid in parents:
            pid = parents[pid]
            chain.append(pid)
        return chain

    monkeypatch.setattr(bed_lease, "ancestors", ancestors)
    monkeypatch.setattr(bed_lease, "process_start", starts.get)
    monkeypatch.setattr(
        bed_lease, "running_members", lambda pgid: [holder, tee, orphan, worker, adopted]
    )
    record = bed_lease.Record(
        owner="u@h",
        user="u",
        pid=holder,
        pid_started=1000,
        groups=[bed_lease.Group(pgid=shell, pid=holder, owner="holder")],
        checkout="/x",
        since="2026-01-01T00:00:00+00:00",
        expires="2026-01-01T04:00:00+00:00",
        purpose="",
        resources=[],
    )
    assert bed_lease.survivors(record) == [orphan, worker, adopted]


def test_a_group_registered_during_the_drain_is_counted(root, monkeypatch):
    """The drain waits on the record it read; a group a nested acquire adds meanwhile counts."""
    _run(root, "acquire", "--pid", str(ME))
    cell = bed_lease.load_cell(LAB, root, resources=False)
    record = bed_lease.read_record(cell)
    assert record is not None

    def drain_while_a_group_joins(rec, budget):
        grown = bed_lease.read_record(cell)
        assert grown is not None
        grown.groups.append(bed_lease.Group(pgid=424242, pid=424242, owner="holder"))
        bed_lease.write_record(cell, grown)
        return []

    monkeypatch.setattr(bed_lease, "drain", drain_while_a_group_joins)
    monkeypatch.setattr(bed_lease, "survivors", lambda rec: [4242] if len(rec.groups) >= 2 else [])
    current, left = bed_lease.drained_run(cell, record, 1)
    assert current is not None
    assert len(current.groups) == 2
    assert left == [4242]
    assert bed_lease.release(cell, ME, force=False) == 0
    assert (root / "tech1.json").exists(), "kept: the run grew while it was drained"


def _orphan_sleeper(seconds: float) -> int:
    """Start a sleeper nobody here will reap: a grandchild, its parent gone, in its own session.

    A child this process spawns and never waits for would linger as a zombie, which is
    "gone" to the lease but still a member of its group; a run that really ended has
    its processes reaped by init, which is what the double fork reproduces.
    """
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import os, sys, time\n"
                "pid = os.fork()\n"
                "if pid:\n"
                "    print(pid, flush=True)\n"
                "    sys.exit(0)\n"
                f"time.sleep({seconds})\n"
            ),
        ],
        start_new_session=True,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert proc.stdout is not None
    pid = int(proc.stdout.readline())
    proc.stdout.close()
    proc.wait()
    return pid


SCRIPT = f"{sys.executable} {CHECKOUT_ROOT / 'scripts' / 'bed_lease.py'} --lab {LAB}"


def _run_shell(root: Path, body: str) -> "subprocess.CompletedProcess[str]":
    """Run *body* under ``sh`` in a session of its own, the shell being the holder (``$$``).

    The recipe shape: the lease script runs as a descendant of the holder, so the
    holder's group holds nothing but the script's own ancestry once the lane is done.
    """
    env = lease_free_environ(BED_LEASE_ROOT=str(root), BED_LEASE_DRAIN="1")
    return subprocess.run(
        ["sh", "-c", body],
        start_new_session=True,
        cwd=CHECKOUT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "lease"


@pytest.fixture
def holder():
    """A run of its own holding the lease for 30 s (killed at teardown)."""
    proc = _sleeper(30)
    yield proc
    proc.kill()
    proc.wait()


# --- acquire -------------------------------------------------------------


def test_acquire_on_a_free_cell_writes_both_files_with_the_declared_modes(root, capsys):
    assert _run(root, "acquire", "--pid", str(ME), "--purpose", "t") == 0
    assert "taken" in capsys.readouterr().out
    assert root.stat().st_mode & 0o777 == 0o777
    for name in ("tech1.json", "tech1.reservations.json", ".lock"):
        assert (root / name).stat().st_mode & 0o777 == 0o666, name
    rec = _record(root)
    assert rec["pid"] == ME
    assert rec["pid_started"] == bed_lease.process_start(ME)
    assert rec["purpose"] == "t"
    assert rec["user"] == resolve_username(None).username
    assert rec["owner"].startswith(resolve_username(None).username + "@")
    assert rec["checkout"]
    assert rec["since"] < rec["expires"]
    assert rec["groups"] == [{"pgid": os.getpgid(0), "pid": ME, "owner": bed_lease.group_owner(ME)}]
    assert rec["resources"] == sorted(rec["resources"])


def test_the_rendered_file_is_otto_format_with_every_resolved_resource(root):
    _run(root, "acquire", "--pid", str(ME))
    rendered = _rendered(root)
    assert rendered["version"] == 1
    [entry] = rendered["reservations"]
    assert entry["user"] == resolve_username(None).username
    assert "expires" not in entry, "the backend drops an expired entry; the lease must not"
    backend = _JsonReservationBackend(path=root / "tech1.reservations.json")
    for resource in ("test1-chassis", "test2-console", "test1", "zephyr37_llext", "bb1350"):
        assert [h.user for h in backend.holders(resource)] == [entry["user"]], resource
    assert entry["resources"] == _record(root)["resources"]


def test_a_second_acquire_from_another_run_is_refused_naming_the_holder(root, holder, capsys):
    _run(root, "acquire", "--pid", str(holder.pid), "--purpose", "first")
    assert _run(root, "acquire", "--pid", str(ME)) == 1
    out = capsys.readouterr().out
    assert "held by" in out
    assert "first" in out
    assert "holder running" in out
    assert _record(root)["pid"] == holder.pid, "the record is untouched"


def test_a_waiting_acquire_takes_a_lease_whose_holder_dies(root, capsys):
    """The holder dies while the second acquire waits, and the next poll takes over.

    The holder dies on the waiting acquire's first poll, not on a timer: a holder
    that sleeps a fixed time can be gone before the first acquire reads its group
    on a loaded runner (#2040).
    """
    short = _orphan_sleeper(300)
    polls: list[str | None] = []
    real_try_acquire = bed_lease._try_acquire

    def held_until_the_holder_dies(*args: object) -> "str | None":
        line = real_try_acquire(*args)
        polls.append(line)
        if len(polls) == 1:
            assert line is None, "the first poll finds the lease held"
            os.kill(short, signal.SIGKILL)
            wait_for(
                lambda: process_state(short) in (None, "Z"),
                10.0,
                on_timeout="the killed holder never went",
            )
        return line

    try:
        _run(root, "acquire", "--pid", str(short), "--purpose", "short")
        with mock.patch.object(bed_lease, "_try_acquire", held_until_the_holder_dies):
            assert _run(root, "acquire", "--pid", str(ME), env={"BED_LEASE_WAIT": "20"}) == 0
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(short, signal.SIGKILL)
    assert len(polls) >= 2, "the acquire waited through a held poll before taking over"
    out = capsys.readouterr().out
    assert "taken over" in out
    assert "short" in out
    assert "dead" in out
    assert _record(root)["pid"] == ME


def test_a_zombie_holder_is_dead_even_with_its_own_group_recorded(root, capsys):
    """An exited holder nobody reaped is not running, and its group (itself alone) is empty.

    The kernel still lists a zombie as a group member; the lease reads "alive" as
    running, for the holder and its groups alike, else a launcher that never waits
    would hold the bed through its dead child.
    """
    zombie = _sleeper(0)
    wait_for(lambda: process_state(zombie.pid) == "Z", 10.0, on_timeout="never a zombie")
    _run(root, "acquire", "--pid", str(ME))
    rec = _record(root)
    rec["pid"], rec["pid_started"] = zombie.pid, bed_lease.process_start(zombie.pid)
    rec["groups"] = [{"pgid": zombie.pid, "pid": zombie.pid, "owner": "holder"}]
    _write_record(root, rec)
    assert _run(root, "status") == 0
    out = capsys.readouterr().out
    assert "dead" in out
    assert f"group {zombie.pid} (holder, registered by pid {zombie.pid}): gone" in out
    zombie.wait()


def test_a_waiting_acquire_gives_up_at_its_budget_and_says_held_once(
    root, holder, capsys, monkeypatch
):
    _run(root, "acquire", "--pid", str(holder.pid))
    capsys.readouterr()
    monkeypatch.setattr(bed_lease, "POLL_S", 0.1)  # ~10 attempts in the budget below
    assert _run(root, "acquire", "--pid", str(ME), env={"BED_LEASE_WAIT": "1"}) == 1
    out = capsys.readouterr().out
    assert out.count("is held by") == 1, out


def test_the_runners_wait_budget_never_reaches_the_script_under_test(root, holder, monkeypatch):
    """#819: a gate launched with BED_LEASE_WAIT queues behind another lease, and the lease
    tests ran under that variable, so a refused second acquire waited and succeeded instead.
    Both runners hand the script a lease-free environment: the in-process one and the shell."""
    monkeypatch.setenv("BED_LEASE_WAIT", "7200")
    monkeypatch.setenv("BED_LEASE_TTL", "1")
    _run(root, "acquire", "--pid", str(holder.pid))
    record = _record(root)
    held_for = datetime.fromisoformat(record["expires"]) - datetime.fromisoformat(record["since"])
    assert held_for == timedelta(seconds=bed_lease.DEFAULT_TTL_S), "the runner's TTL never arrived"
    started = time.monotonic()
    assert _run(root, "acquire", "--pid", str(ME)) == 1, "refused at once, no wait inherited"
    assert _run_shell(root, f"{SCRIPT} acquire --pid $$").returncode == 1, "the shell runner too"
    assert time.monotonic() - started < 15, "two refusals, not a wait for the 30 s holder"
    assert os.environ["BED_LEASE_WAIT"] == "7200", "the process environment is restored"
    assert _record(root)["pid"] == holder.pid


def test_every_variable_the_script_reads_is_in_the_scrubbed_namespace():
    """Every ``os.environ`` read in the script names a ``*_ENV`` constant inside the prefix
    (``seconds_from_env`` reads the one its caller passes), so the fixture's scrub and the
    script's reads cannot drift apart."""
    source = (CHECKOUT_ROOT / "scripts" / "bed_lease.py").read_text()
    tree = ast.parse(source)
    constants = {
        node.targets[0].id: node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id.endswith("_ENV")
        and isinstance(node.value, ast.Constant)
    }
    assert constants, "no *_ENV constants: the guard reads nothing"
    assert all(v.startswith(LEASE_ENV_PREFIX) for v in constants.values()), constants
    assert not any(
        isinstance(node, ast.ImportFrom) and node.module == "os" for node in tree.body
    ), "an `from os import …` would hide a read from this walk"
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
    reader = next(node for node in functions if node.name == "seconds_from_env")
    parameter = reader.args.args[0].arg
    exempt = {id(node) for node in ast.walk(reader)}  # the one body that reads its parameter
    reads = []
    for node in ast.walk(tree):
        key = None
        if isinstance(node, ast.Subscript) and ast.unparse(node.value) == "os.environ":
            key = node.slice
        elif isinstance(node, ast.Call) and ast.unparse(node.func) in {
            "os.environ.get",
            "os.getenv",
            "seconds_from_env",
        }:
            key = node.args[0]
        elif isinstance(node, ast.Compare) and any(
            ast.unparse(c) == "os.environ" for c in node.comparators
        ):
            key = node.left
        if key is not None and not (id(node) in exempt and ast.unparse(key) == parameter):
            reads.append(ast.unparse(key))
    assert reads, "the script reads nothing from the environment"
    stray = sorted(set(reads) - set(constants))
    assert not stray, f"environment reads outside the *_ENV constants: {stray}"


def test_a_bad_wait_or_ttl_is_a_usage_error(root):
    assert _run(root, "acquire", "--pid", str(ME), env={"BED_LEASE_WAIT": "soon"}) == 2
    assert _run(root, "acquire", "--pid", str(ME), env={"BED_LEASE_TTL": "-1"}) == 2
    assert not root.exists()


def test_a_pid_that_does_not_exist_is_a_usage_error(root):
    assert _run(root, "acquire", "--pid", str(_gone_pid())) == 2


def test_the_rendered_user_is_the_holders_whoever_runs_a_verb(root, holder, capsys):
    """Another user's `bed-status` (or refused acquire) must not rewrite the lease as theirs."""
    _run(root, "acquire", "--pid", str(ME))
    rec = _record(root)
    rec["user"] = "someone-else"
    _write_record(root, rec)
    assert _run(root, "status") == 0
    assert _rendered(root)["reservations"][0]["user"] == "someone-else"
    assert _run(root, "release", "--pid", str(holder.pid)) == 0  # a non-holder's release
    assert _rendered(root)["reservations"][0]["user"] == "someone-else"
    capsys.readouterr()


def test_a_record_with_unknown_keys_is_still_this_lease(root, capsys):
    """A newer branch's record (an extra field) reads on an older one sharing the root."""
    _run(root, "acquire", "--pid", str(ME))
    rec = _record(root)
    rec["from_the_future"] = 1
    _write_record(root, rec)
    assert _run(root, "status") == 0
    assert "held by" in capsys.readouterr().out


def test_force_release_clears_a_record_it_cannot_read(root, capsys):
    """Garbage in the record jams every verb (exit 2); the documented eviction still works."""
    _run(root, "acquire", "--pid", str(ME))
    (root / "tech1.json").write_text("{not json")
    assert _run(root, "status") == 2
    assert _run(root, "release", "--pid", str(ME)) == 2
    assert _run(root, "release", "--pid", str(ME), "--force") == 0
    assert "unreadable record" in capsys.readouterr().out
    assert not (root / "tech1.json").exists()
    assert _rendered(root) == {"version": 1, "reservations": []}


def test_release_and_status_do_not_load_the_labs(root, tmp_path, capsys):
    """A lab that fails to load must not turn a green lane's release into a red exit."""
    cell = tmp_path / "tech1" / "lab.jsonnet"
    cell.parent.mkdir()
    cell.write_text('{"labs": {"nope": {}}}')  # JSON is Jsonnet: it renders, and loads nothing
    argv = ["--lab", str(cell), "--root", str(root)]
    assert bed_lease.main([*argv, "status"]) == 0
    assert "free" in capsys.readouterr().out
    assert bed_lease.main([*argv, "release", "--pid", str(ME)]) == 0
    assert bed_lease.main([*argv, "acquire", "--pid", str(ME)]) == 2


def test_a_symlinked_root_is_refused(root, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    root.symlink_to(elsewhere)
    assert _run(root, "status") == 2


def test_a_bare_lab_file_name_run_from_its_directory_names_the_same_cell(
    root, tmp_path, monkeypatch
):
    """A bare file name is the cell of its directory; a path through a symlink is named as given."""
    real = tmp_path / "real"
    real.mkdir()
    (real / "lab.jsonnet").write_text("{}")
    link = tmp_path / "link"
    link.symlink_to(real)
    monkeypatch.chdir(real)
    assert bed_lease.load_cell(Path("lab.jsonnet"), root, resources=False).name == "real"
    assert bed_lease.load_cell(real / "lab.jsonnet", root, resources=False).name == "real"
    monkeypatch.chdir(tmp_path)
    assert bed_lease.cell_name(link / "lab.jsonnet") == "link"
    assert bed_lease.cell_name(Path("link/lab.jsonnet")) == "link"


def test_stray_paths_without_the_classifier_are_a_usage_error(root):
    assert _run(root, "acquire", "--pid", str(ME), "tests/unit") == 2
    assert not (root / "tech1.json").exists()


def test_an_unloadable_lab_is_a_usage_error(root, tmp_path):
    """A lab file that declares no lab refuses the acquire; a missing one refuses every verb."""
    bad = tmp_path / "nolab" / "lab.json"
    bad.parent.mkdir()
    bad.write_text("{}")
    assert (
        bed_lease.main(["--lab", str(bad), "--root", str(root), "acquire", "--pid", str(ME)]) == 2
    )
    missing = tmp_path / "nolab" / "lab.jsonnet"
    assert bed_lease.main(["--lab", str(missing), "--root", str(root), "status"]) == 2


def _broken_cell(tmp_path: Path) -> Path:
    """A ``tech1`` cell whose ``lab.jsonnet`` does not render."""
    cell = tmp_path / "tech1" / "lab.jsonnet"
    cell.parent.mkdir()
    cell.write_text("{ labs: { unix: {} }, elements: [ error 'broken on purpose' ] }\n")
    return cell


def _status_and_release_read_only_the_record(root: Path, cell: Path, capsys) -> None:
    """Status and release on *cell*, free then held, name the holder and never read the lab."""
    argv = ["--lab", str(cell), "--root", str(root)]
    assert bed_lease.main([*argv, "status"]) == 0
    assert "tech1: free" in capsys.readouterr().out
    assert bed_lease.main([*argv, "release", "--pid", str(ME)]) == 0
    capsys.readouterr()
    root.mkdir(exist_ok=True)
    held = {
        "owner": "someone@elsewhere",
        "user": "someone",
        "pid": _gone_pid(),
        "pid_started": 1,
        "groups": [],
        "checkout": "/nowhere",
        "since": "2026-11-22T00:00:00+00:00",
        "expires": "2026-11-22T04:00:00+00:00",
        "purpose": "a bed lane",
        "resources": ["test1"],
    }
    _write_record(root, held)
    assert bed_lease.main([*argv, "status"]) == 0
    out = capsys.readouterr().out
    assert "held by someone@elsewhere" in out, out
    assert "resources test1" in out, out
    assert bed_lease.main([*argv, "release", "--pid", str(ME), "--force"]) == 0
    assert "released by force" in capsys.readouterr().out
    assert not (root / "tech1.json").exists()


def test_lease_status_and_release_work_with_a_broken_template(root, tmp_path, capsys):
    """A template that does not render never hides the holder or blocks a release."""
    cell = _broken_cell(tmp_path)
    _status_and_release_read_only_the_record(root, cell, capsys)
    assert (
        bed_lease.main(["--lab", str(cell), "--root", str(root), "acquire", "--pid", str(ME)]) == 2
    )
    assert "broken on purpose" in capsys.readouterr().err


def test_lease_status_and_release_work_without_a_binding(root, capsys, monkeypatch):
    """No Jsonnet binding loads: status and release of the real cell still work; acquire refuses."""
    from otto.templating import binding, render
    from otto.templating.errors import TemplatingError

    def no_binding(*_: object, **__: object) -> object:
        raise TemplatingError("no Jsonnet binding is installed (test)")

    monkeypatch.setattr(binding, "load_binding", no_binding)
    monkeypatch.setattr(render, "load_binding", no_binding)
    _status_and_release_read_only_the_record(root, LAB, capsys)
    assert (
        bed_lease.main(["--lab", str(LAB), "--root", str(root), "acquire", "--pid", str(ME)]) == 2
    )
    assert "no Jsonnet binding" in capsys.readouterr().err


# --- re-entrancy ---------------------------------------------------------


def test_a_descendant_of_the_holder_re_enters_and_registers_a_new_group(root, capsys):
    _run(root, "acquire", "--pid", str(ME))
    before = _record(root)
    same_group = _sleeper(30, new_session=False)
    own_session = _sleeper(30)
    try:
        assert _run(root, "acquire", "--pid", str(same_group.pid)) == 0
        assert "held by this run" in capsys.readouterr().out
        assert _record(root)["groups"] == before["groups"], "same group: nothing new"
        assert _run(root, "acquire", "--pid", str(own_session.pid)) == 0
        rec = _record(root)
        assert rec["pid"] == ME
        assert rec["groups"][-1] == {
            "pgid": own_session.pid,
            "pid": own_session.pid,
            "owner": "holder",
        }
        assert {k: v for k, v in rec.items() if k != "groups"} == {
            k: v for k, v in before.items() if k != "groups"
        }
    finally:
        for proc in (same_group, own_session):
            proc.kill()
            proc.wait()


def test_a_reused_pid_is_not_the_holder(root, capsys):
    _run(root, "acquire", "--pid", str(ME))
    rec = _record(root)
    rec["pid_started"] -= 1  # the record names "an earlier process with this pid"
    rec["groups"] = []
    _write_record(root, rec)
    child = _sleeper(30, new_session=False)
    try:
        assert _run(root, "acquire", "--pid", str(child.pid)) == 0
        out = capsys.readouterr().out
        assert "taken over" in out
        assert "held by this run" not in out
        assert _record(root)["pid"] == child.pid
    finally:
        child.kill()
        child.wait()


# --- liveness by group ---------------------------------------------------


def _dead_record(root: Path, *, groups: list) -> None:
    """Leave a record whose holder pid is gone, with *groups* as its recorded groups."""
    _run(root, "acquire", "--pid", str(ME), "--purpose", "old")
    rec = _record(root)
    rec["pid"] = _gone_pid()
    rec["pid_started"] = 1
    rec["groups"] = groups
    _write_record(root, rec)


def test_a_dead_holder_with_no_survivor_is_taken_over(root, capsys):
    _dead_record(root, groups=[])
    assert _run(root, "acquire", "--pid", str(ME)) == 0
    out = capsys.readouterr().out
    assert "taken over" in out
    assert "old" in out
    assert "dead" in out


def test_a_dead_holder_with_a_surviving_group_is_held(root, capsys):
    survivor = _sleeper(30)
    _dead_record(root, groups=[{"pgid": survivor.pid, "pid": survivor.pid, "owner": "holder"}])
    assert _run(root, "acquire", "--pid", str(ME)) == 1
    assert "holder pid gone, 1 group(s) still running" in capsys.readouterr().out
    assert _run(root, "status") == 0
    assert "group(s) still running" in capsys.readouterr().out
    signal_group(survivor.pid, signal.SIGKILL)
    survivor.wait()
    assert _run(root, "acquire", "--pid", str(ME)) == 0
    assert "taken over" in capsys.readouterr().out


def test_a_foreign_group_counts_as_live_and_is_reported(root, capsys):
    _dead_record(root, groups=[{"pgid": os.getpgid(0), "pid": ME + 1, "owner": "foreign"}])
    assert _run(root, "acquire", "--pid", str(ME)) == 1
    out = capsys.readouterr().out
    assert "foreign" in out
    assert "launcher" in out


def test_group_owner_classifies_holder_ancestor_and_foreign():
    leader = _sleeper(30)
    grandchild = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import subprocess, sys; "
                "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
                "print(p.pid, flush=True); p.wait()"
            ),
        ],
        start_new_session=True,
        stdout=subprocess.PIPE,
        text=True,
    )
    inherited = _sleeper(30, new_session=False)
    try:
        assert grandchild.stdout is not None
        inner = int(grandchild.stdout.readline())
        assert bed_lease.group_owner(leader.pid) == "holder"
        assert bed_lease.group_owner(inner) == "ancestor"
        # This process's group is led by whatever launched pytest (or by this
        # process itself under a job-control shell): the child's group is a
        # launcher's unless that leader is in its ancestry.
        expected = "ancestor" if os.getpgid(0) in bed_lease.ancestors(inherited.pid) else "foreign"
        assert bed_lease.group_owner(inherited.pid) == expected
    finally:
        signal_group(grandchild.pid, signal.SIGKILL)
        grandchild.wait()
        if grandchild.stdout is not None:
            grandchild.stdout.close()
        for proc in (leader, inherited):
            proc.kill()
            proc.wait()


def test_an_expired_lease_with_a_live_holder_is_held_and_still_read_by_otto(root, holder, capsys):
    _run(root, "acquire", "--pid", str(holder.pid), env={"BED_LEASE_TTL": "0"})
    time.sleep(1.1)
    assert _run(root, "acquire", "--pid", str(ME)) == 1
    assert "overran its budget" in capsys.readouterr().out
    backend = _JsonReservationBackend(path=root / "tech1.reservations.json")
    assert backend.holders("test1")


# --- release -------------------------------------------------------------


def test_release_by_a_non_holder_keeps_the_lease(root, holder, capsys):
    _run(root, "acquire", "--pid", str(holder.pid))
    assert _run(root, "release", "--pid", str(ME)) == 0
    assert "kept" in capsys.readouterr().out
    assert (root / "tech1.json").exists()


def test_release_by_the_holder_frees_the_cell_and_renders_the_empty_file(root):
    """The recipe shape: the shell is the holder, the script its descendant."""
    done = _run_shell(
        root, f"{SCRIPT} acquire --pid $$ --purpose t && {SCRIPT} release --pid $$ && echo DONE"
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "released by pid" in done.stdout, done.stdout
    assert done.stdout.rstrip().endswith("DONE")
    assert not (root / "tech1.json").exists()
    assert _rendered(root) == {"version": 1, "reservations": []}


def test_release_of_a_free_cell_is_fine(root, capsys):
    assert _run(root, "release", "--pid", str(ME)) == 0
    assert "free" in capsys.readouterr().out
    assert _run(root, "status") == 0
    assert "free" in capsys.readouterr().out


def test_release_keeps_the_lease_while_the_run_has_survivors(root, capsys):
    """A worker the lane left behind keeps the lease past the drain; `--force` evicts."""
    done = _run_shell(
        root,
        f"{SCRIPT} acquire --pid $$ && {{ sleep 30 >/dev/null 2>&1 & }}; "
        f"{SCRIPT} release --pid $$; echo DONE",
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "kept: 1 process(es) of this run still running" in done.stdout, done.stdout
    assert (root / "tech1.json").exists()
    rec = _record(root)
    try:
        assert _run(root, "status") == 0
        assert "group(s) still running" in capsys.readouterr().out
        assert _run(root, "release", "--pid", str(ME), "--force") == 0
        assert "evicted" in capsys.readouterr().out
        assert not (root / "tech1.json").exists()
    finally:
        for group in rec["groups"]:
            signal_group(group["pgid"], signal.SIGKILL)


def test_release_keeps_the_lease_after_a_failed_reap_until_a_clean_one(root, capsys):
    """A failed reap is on the record, so the release reads it wherever the reap ran.

    A reap that fails in a nested `$(MAKE)` lane reaches the outer lane only as
    a failed step, whose `bed_fail` releases: the record is what stops it.
    """
    mark = "import sys; sys.path.insert(0, '.'); from scripts import bed_lease as b; "
    mark += (
        f"b.record_reap(b.load_cell(b.Path('{LAB}'), b.Path('{root}'), resources=False), clean=%s)"
    )
    done = _run_shell(
        root,
        f'{SCRIPT} acquire --pid $$ && {sys.executable} -c "{mark % False}" && '
        f"{SCRIPT} release --pid $$ && echo KEPT && "
        f'{sys.executable} -c "{mark % True}" && {SCRIPT} release --pid $$ && echo DONE',
    )
    assert done.returncode == 0, done.stdout + done.stderr
    kept, _, freed = done.stdout.partition("KEPT")
    assert "kept: this run's last reap failed" in kept, done.stdout
    assert "released by pid" not in kept, done.stdout
    assert "released by pid" in freed, done.stdout
    assert not (root / "tech1.json").exists()


def test_a_record_written_before_the_reap_flag_reads_as_not_failed(root):
    """Worktrees share the lease root, so an older branch's record must still load."""
    _run(root, "acquire", "--pid", str(ME))
    data = _record(root)
    del data["reap_failed"]
    assert bed_lease.Record.from_json(data).reap_failed is False


def test_force_release_evicts_and_names_the_holder(root, holder, capsys):
    _run(root, "acquire", "--pid", str(holder.pid), "--purpose", "theirs")
    assert _run(root, "release", "--pid", str(ME), "--force") == 0
    out = capsys.readouterr().out
    assert "evicted" in out
    assert "theirs" in out
    assert not (root / "tech1.json").exists()
    assert _rendered(root) == {"version": 1, "reservations": []}


def test_any_verb_repairs_a_missing_or_stale_rendered_file(root):
    _run(root, "acquire", "--pid", str(ME))
    (root / "tech1.reservations.json").unlink()
    assert _run(root, "status") == 0
    assert _rendered(root)["reservations"][0]["resources"]
    (root / "tech1.reservations.json").write_text('{"version": 1, "reservations": []}')
    assert _run(root, "acquire", "--pid", str(ME)) == 0
    assert _rendered(root)["reservations"], "re-entrant acquire re-rendered"


# --- quick's classifier --------------------------------------------------


@pytest.mark.parametrize(
    ("paths", "needs"),
    [
        (["tests/unit/x"], False),
        (["./tests/unit/x", "tests/unit/../unit/y"], False),
        (["tests"], True),
        (["."], True),
        (["tests/unit/../e2e"], True),
        ([str(CHECKOUT_ROOT / "tests" / "integration")], True),
        (["tests/unit", "tests/integration/cov"], True),
        ([], True),  # no selection is the whole tree
    ],
)
def test_paths_need_bed_normalises_before_classifying(paths, needs):
    assert bed_lease.paths_need_bed(CHECKOUT_ROOT, "tests/unit", paths) is needs


def test_unless_all_under_skips_the_lease_for_a_unit_only_quick(root, capsys):
    unit_only = ["--unless-all-under", "tests/unit", "--", "tests/unit/scripts", "./tests/unit/x"]
    assert _run(root, "acquire", "--pid", str(ME), *unit_only) == 0
    assert "no bed path" in capsys.readouterr().out
    assert not root.exists()
    mixed = ["--unless-all-under", "tests/unit", "--", "tests/unit/scripts", "tests/e2e/cli"]
    assert _run(root, "acquire", "--pid", str(ME), *mixed) == 0
    assert (root / "tech1.json").exists()


# --- otto reads it -------------------------------------------------------


def _check(project: Path) -> "subprocess.CompletedProcess[str]":
    env = {k: v for k, v in os.environ.items() if not k.startswith("OTTO")}
    env["OTTOPATH"] = str(project)
    return subprocess.run(
        [sys.executable, "-m", "otto", "--lab", "unix+busybox+embedded", "reservation", "check"],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


@pytest.fixture
def project(tmp_path: Path, root: Path) -> Path:
    """A scratch project whose settings name the cell's lab and the rendered file."""
    return make_project(
        tmp_path / "proj",
        name="bedlease",
        version="0.0.0",
        extra=(
            f'libs = ["{CHECKOUT_ROOT / "tests" / "custom_hosts"}"]\n'
            'init = ["custom_hosts"]\n'
            "\n"
            f"{tech1_lab_source()}"
            "\n"
            "[reservations]\n"
            'backend = "json"\n'
            "\n"
            "[reservations.json]\n"
            f'path = "{root / "tech1.reservations.json"}"\n'
        ),
    )


@pytest.mark.timeout(300)
def test_otto_reservation_check_reports_the_lease(root, project):
    _run(root, "acquire", "--pid", str(ME))
    done = _check(project)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "OK" in done.stdout, done.stdout
    assert done.stdout.count("yes") >= 10, done.stdout

    rendered = _rendered(root)
    rendered["reservations"][0]["user"] = "someone-else"
    (root / "tech1.reservations.json").write_text(json.dumps(rendered))
    done = _check(project)
    assert done.returncode != 0, done.stdout + done.stderr
    assert "someone-else" in done.stdout + done.stderr, done.stdout + done.stderr

    _run(root, "release", "--pid", str(ME), "--force")
    done = _check(project)
    assert done.returncode != 0
    assert "nobody" in done.stdout + done.stderr, done.stdout + done.stderr


# --- the view: the labs a run's bed has -------------------------------------------


def test_a_view_leases_only_its_labs_resources_and_the_record_keeps_it(root):
    assert _run(root, "--labs", "unix", "acquire", "--pid", str(ME)) == 0
    rec = _record(root)
    assert rec["labs"] == ["unix"]
    assert set(rec["resources"]) == {"test1", "test2", "test3", "test1-chassis", "test2-console"}
    assert _rendered(root)["reservations"][0]["resources"] == rec["resources"]


def test_no_view_leases_every_declared_lab_as_it_always_did(root):
    """The differential: no ``--labs`` reserves what the whole table requires, and no view.

    The whole table is every declared lab; the pinned set below holds the two module guests.
    """
    from scripts._lab_document import resolve_labs

    declared = resolve_labs(LAB, None)
    assert _run(root, "acquire", "--pid", str(ME)) == 0
    rec = _record(root)
    assert rec.get("labs") is None
    assert rec["resources"] == bed_lease.cell_resources(LAB, declared)
    # pinned from tests/_fixtures/lab_data/tech1/lab.jsonnet: the labs' resources, then the hosts'
    assert set(rec["resources"]) == {
        "test1", "test2", "test3", "test4",
        "test1-chassis", "test2-console",
        "bb1161", "bb1211", "bb1281", "bb1310", "bb1350",
        "zephyr37_fat", "zephyr37_lfs", "zephyr37_nofs", "zephyr27_fat",
        "zephyr44_lfs", "zephyr37_llext", "zephyr44_llext",
        "ubu2404", "ubumod1", "ubumod2",
        "kg2616-64", "kg2616-32", "kg2625-64", "kg2625-32", "kg2632-64",
        "kg313-64", "kg313-64-gcov", "kg44-64", "kg44-64-gcov", "kg54-64", "kg54-64-gcov",
        "kg515-64", "kg515-64-gcov", "kg515-32", "kg515-32-gcov", "kg617-64", "kg617-64-gcov",
        "kg2616-64-plain", "kg2616-32-plain", "kg2625-64-plain", "kg2625-32-plain",
        "kg2632-64-plain", "kg313-64-plain", "kg44-64-plain", "kg54-64-plain",
        "kg515-64-plain", "kg515-32-plain", "kg617-64-plain",
    }  # fmt: skip
    cell = bed_lease.load_cell(LAB, root)
    assert cell.labs == declared
    assert getattr(cell, "view", None) is None


def test_no_view_reserves_the_module_guests_and_their_view_reserves_them_too(root):
    assert _run(root, "acquire", "--pid", str(ME)) == 0
    assert {"ubumod1", "ubumod2"} <= set(_record(root)["resources"])
    # A run that holds the whole bed holds them, so a nested view of them is its own.
    assert _run(root, "--labs", "modules", "acquire", "--pid", str(ME)) == 0
    assert _run(root, "release", "--pid", str(ME), "--force") == 0
    assert _run(root, "--labs", "modules", "acquire", "--pid", str(ME)) == 0
    rec = _record(root)
    assert rec["labs"] == ["modules"]
    assert {"test1", "test2", "ubumod1", "ubumod2"} <= set(rec["resources"])


@pytest.mark.parametrize("labs", ["nope", "unix,nope", ""])
def test_an_unknown_or_empty_view_is_refused_and_takes_no_lease(root, capsys, labs):
    assert _run(root, "--labs", labs, "acquire", "--pid", str(ME)) == bed_lease.EXIT_USAGE
    err = capsys.readouterr().err
    assert "bed-lease:" in err
    if labs:
        assert "'nope'" in err
        assert "unix" in err, "the declared labs are named"
    assert not (root / "tech1.json").exists()


def test_a_nested_run_may_take_the_held_view_or_a_smaller_one(root, capsys):
    assert _run(root, "--labs", "unix,embedded", "acquire", "--pid", str(ME)) == 0
    held = _record(root)
    assert _run(root, "--labs", "unix,embedded", "acquire", "--pid", str(ME)) == 0
    assert _run(root, "--labs", "unix", "acquire", "--pid", str(ME)) == 0
    assert "held by this run" in capsys.readouterr().out
    assert _record(root)["labs"] == held["labs"], "the outer run's view stays the record's"


@pytest.mark.parametrize("asked", ["unix,chaos", "chaos"])
def test_a_nested_run_asking_for_a_wider_view_is_refused_naming_both(root, capsys, asked):
    assert _run(root, "--labs", "unix,embedded", "acquire", "--pid", str(ME)) == 0
    capsys.readouterr()
    assert _run(root, "--labs", asked, "acquire", "--pid", str(ME)) == bed_lease.EXIT_USAGE
    err = capsys.readouterr().err
    assert "chaos" in err
    assert "unix, embedded" in err, "the held view is named too"


def test_a_nested_run_without_a_view_under_a_held_view_is_refused(root, capsys):
    """No ``--labs`` means every lab: wider than a held view, never read as 'the held one'."""
    assert _run(root, "--labs", "unix", "acquire", "--pid", str(ME)) == 0
    capsys.readouterr()
    assert _run(root, "acquire", "--pid", str(ME)) == bed_lease.EXIT_USAGE
    err = capsys.readouterr().err
    assert "names no view, which is the whole bed, while its run holds only the view unix" in err


def test_a_record_from_before_views_holds_the_whole_bed_and_still_releases(root):
    code = (
        "import json,sys; p=sys.argv[1]; d=json.load(open(p)); d.pop('labs', None); "
        "json.dump(d, open(p, 'w'))"
    )
    rec = root / "tech1.json"
    done = _run_shell(
        root,
        f"{SCRIPT} acquire --pid $$ && {sys.executable} -c {shlex.quote(code)} {rec} "
        f"&& {SCRIPT} --labs unix acquire --pid $$ && {SCRIPT} release --pid $$ && echo DONE",
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.rstrip().endswith("DONE")
    assert "released by pid" in done.stdout, done.stdout
    assert not rec.exists()


def test_release_and_status_take_a_view_and_read_none_of_it(root, capsys):
    """The Makefile's lease macro carries ``--labs`` into release: it must not need the lab."""
    assert _run(root, "--labs", "nope", "release", "--pid", str(ME)) == 0
    assert _run(root, "--labs", "nope", "status") == 0
    assert "free" in capsys.readouterr().out


def test_a_record_with_an_unknown_extra_key_still_loads_and_releases(root):
    """A newer branch's record (an unknown key) stays one lease across worktrees."""
    code = (
        "import json,sys; p=sys.argv[1]; d=json.load(open(p)); d['from_the_future']=1; "
        "json.dump(d, open(p, 'w'))"
    )
    rec = root / "tech1.json"
    done = _run_shell(
        root,
        f"{SCRIPT} acquire --pid $$ && {sys.executable} -c {shlex.quote(code)} {rec} "
        f"&& {SCRIPT} release --pid $$ && echo DONE",
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "released by pid" in done.stdout, done.stdout
    assert not rec.exists()


def _held_by_me(root: Path) -> "bed_lease.Cell":
    assert _run(root, "acquire", "--pid", str(ME)) == 0
    return bed_lease.load_cell(LAB, root, resources=False)


def test_a_record_without_the_module_guests_note_reads_as_none(root):
    """A record an older checkout wrote has no ``module_guests``."""
    cell = _held_by_me(root)
    data = _record(root)
    data.pop("module_guests", None)
    _write_record(root, data)
    record = bed_lease.read_record(cell)
    assert record is not None
    assert record.module_guests is None


def test_a_note_replaces_only_the_keys_of_the_guests_looked_at(root):
    cell = _held_by_me(root)
    me = bed_lease.read_record(cell)
    assert bed_lease.record_module_guests(cell, {"test1/a.service": "", "test2/b.service": "2"}, me)
    assert bed_lease.record_module_guests(cell, {"test1/a.service": "3"}, me)
    assert _record(root)["module_guests"] == {"test1/a.service": "3", "test2/b.service": "2"}
    assert bed_lease.record_module_guests(cell, None, me)
    assert _record(root)["module_guests"] is None


def test_a_note_that_is_an_id_is_never_replaced_by_another_id_or_by_an_empty_one(root):
    cell = _held_by_me(root)
    me = bed_lease.read_record(cell)
    bed_lease.record_module_guests(cell, {"test1/a.service": "3"}, me)
    for value in ("4", ""):
        with pytest.raises(bed_lease.NoteReplacedError) as caught:
            bed_lease.record_module_guests(
                cell, {"test1/a.service": value, "test2/b.service": "9"}, me
            )
        assert (caught.value.key, caught.value.noted, caught.value.now) == (
            "test1/a.service",
            "3",
            value,
        )
    assert bed_lease.record_module_guests(cell, {"test1/a.service": "3"}, me), "the same id is fine"
    assert _record(root)["module_guests"] == {"test1/a.service": "3"}, "nothing else was written"


def test_the_record_of_another_run_gives_false_before_any_note_is_compared(root):
    """A stale run asking to replace an id is told the lease changed, not that a guest ended."""
    cell = _held_by_me(root)
    me = bed_lease.read_record(cell)
    bed_lease.record_module_guests(cell, {"test1/a.service": "3"}, me)
    other = _record(root)
    other["pid_started"] += 1
    _write_record(root, other)
    assert bed_lease.record_module_guests(cell, {"test1/a.service": "4"}, me) is False


def test_drop_clears_the_keys_it_names_and_no_other_under_the_same_lock(root):
    cell = _held_by_me(root)
    me = bed_lease.read_record(cell)
    bed_lease.record_module_guests(cell, {"test1/a.service": "1", "test2/b.service": "2"}, me)
    assert bed_lease.record_module_guests(cell, {}, me, drop=["test1/a.service", "test9/none"])
    assert _record(root)["module_guests"] == {"test2/b.service": "2"}
    other = _record(root)
    other["pid_started"] += 1
    _write_record(root, other)
    assert bed_lease.record_module_guests(cell, {}, me, drop=["test2/b.service"]) is False
    assert _record(root)["module_guests"] == {"test2/b.service": "2"}


def test_the_other_notes_of_the_lease_keep_the_module_guests(root):
    cell = _held_by_me(root)
    bed_lease.record_module_guests(cell, {"test1/a.service": "1"}, bed_lease.read_record(cell))
    bed_lease.record_guest_restarts(cell, {"test1/b.service": 0})
    bed_lease.record_reap(cell, clean=False)
    assert _record(root)["module_guests"] == {"test1/a.service": "1"}


def test_a_note_on_a_lease_nobody_holds_is_dropped_and_says_so(root):
    cell = _held_by_me(root)
    me = bed_lease.read_record(cell)
    (root / "tech1.json").unlink()
    assert bed_lease.record_module_guests(cell, {"test1/a.service": "1"}, me) is False
    assert not (root / "tech1.json").exists()


def test_a_note_is_written_only_into_the_record_of_the_run_that_asked(root):
    cell = _held_by_me(root)
    me = bed_lease.read_record(cell)
    other = _record(root)
    other["pid_started"] += 1  # another run holds the cell now
    _write_record(root, other)
    assert bed_lease.record_module_guests(cell, {"test1/a.service": "1"}, me) is False
    assert _record(root).get("module_guests") is None


def test_a_held_view_that_names_every_lab_still_refuses_a_nested_run_with_no_view(root, capsys):
    """No view means the whole bed: a named view never holds it, even when it lists every lab."""
    from scripts._lab_document import resolve_labs

    every = ",".join(resolve_labs(LAB, None))
    assert _run(root, "--labs", every, "acquire", "--pid", str(ME)) == 0
    capsys.readouterr()
    assert _run(root, "acquire", "--pid", str(ME)) == bed_lease.EXIT_USAGE
    err = capsys.readouterr().err
    assert "names no view, which is the whole bed" in err
    assert f"holds only the view {every.replace(',', ', ')}" in err


def test_a_hold_whose_view_an_older_script_dropped_still_refuses_a_run_that_needs_more(
    root, capsys
):
    """Another checkout's older script rewrites the record without ``labs``: the narrow
    resources it was taken with are what still say how much of the bed this run holds."""
    assert _run(root, "--labs", "unix", "acquire", "--pid", str(ME)) == 0
    held = _record(root)
    held.pop("labs")
    _write_record(root, held)
    capsys.readouterr()
    assert _run(root, "acquire", "--pid", str(ME)) == bed_lease.EXIT_USAGE
    err = capsys.readouterr().err
    assert "needs resources its run does not hold" in err
    for missing in ("test4", "bb1350", "zephyr37_llext"):
        assert missing in err, missing
    assert _run(root, "--labs", "unix", "acquire", "--pid", str(ME)) == 0
    assert "held by this run" in capsys.readouterr().out


def test_a_whole_bed_hold_from_an_older_script_is_re_entered_by_a_whole_bed_run(root, capsys):
    """What an older script wrote for the whole bed: no ``labs`` key, every lab's resources."""
    assert _run(root, "acquire", "--pid", str(ME)) == 0
    held = _record(root)
    held.pop("labs")
    _write_record(root, held)
    capsys.readouterr()
    assert _run(root, "acquire", "--pid", str(ME)) == 0
    assert _run(root, "--labs", "unix", "acquire", "--pid", str(ME)) == 0
    assert "held by this run" in capsys.readouterr().out


def test_a_whole_bed_lane_refuses_a_named_view_and_takes_no_lease(root, capsys):
    assert (
        _run(root, "--labs", "unix", "acquire", "--whole-bed", "--pid", str(ME))
        == bed_lease.EXIT_USAGE
    )
    err = capsys.readouterr().err
    assert "names a view of the bed" in err
    for command in bed_lease.VIEW_COMMANDS:
        assert command in err, command
    assert not (root / "tech1.json").exists()


@pytest.mark.parametrize("labs", ["unix", "unix,embedded", "embedded,unix"])
def test_a_lane_that_needs_a_lab_takes_a_view_that_holds_it(root, labs):
    assert _run(root, "--labs", labs, "acquire", "--needs-lab", "unix", "--pid", str(ME)) == 0
    assert _record(root)["labs"] == labs.split(",")


@pytest.mark.parametrize("labs", ["modules", "unix,modules"])
def test_the_modules_lane_takes_a_runners_view_with_the_lab_of_the_module_guests(root, labs):
    """A requested-only lab is a lab like any other to the lease once the view names it."""
    argv = ["--labs", labs, "acquire", "--needs-lab", "modules", "--pid", str(ME)]
    assert _run(root, *argv) == 0
    assert _record(root)["labs"] == labs.split(",")


def test_the_modules_lane_refuses_a_view_that_holds_neither_of_its_labs(root, capsys):
    """`unix` (the local bed's lab for it) and `modules` (a runner's) are what the Makefile asks
    for; `embedded` holds neither, and the lease is never taken."""
    argv = ["--labs", "embedded", "acquire", "--needs-lab", "unix", "--pid", str(ME)]
    assert _run(root, *argv) == bed_lease.EXIT_USAGE
    argv = ["--labs", "embedded", "acquire", "--needs-lab", "modules", "--pid", str(ME)]
    assert _run(root, *argv) == bed_lease.EXIT_USAGE
    assert "the view lacks modules" in capsys.readouterr().err
    assert not (root / "tech1.json").exists()


@pytest.mark.parametrize("labs", ["embedded", "busybox", "embedded,busybox"])
def test_a_lane_that_needs_a_lab_refuses_a_view_without_it_and_takes_no_lease(root, capsys, labs):
    argv = ["--labs", labs, "acquire", "--needs-lab", "unix", "--pid", str(ME)]
    assert _run(root, *argv) == bed_lease.EXIT_USAGE
    err = capsys.readouterr().err
    assert f"BED_LABS names {labs.replace(',', ', ')}" in err
    assert "hosts of the labs unix" in err
    assert "the view lacks unix" in err
    assert not (root / "tech1.json").exists()


GUESTS_NEEDS = ["unix", "busybox", "embedded", "chaos"]
STABILITY_UNIX_NEEDS = ["unix", "busybox"]


def _needs(labs: "list[str]") -> "list[str]":
    return [arg for lab in labs for arg in ("--needs-lab", lab)]


@pytest.mark.parametrize("needs", [GUESTS_NEEDS, STABILITY_UNIX_NEEDS, ["embedded"]])
@pytest.mark.parametrize("how", ["no view", "its own list", "a wider one", "another order"])
def test_a_lane_that_needs_several_labs_takes_no_view_its_own_list_and_a_wider_one(
    root, needs, how
):
    view = {
        "no view": None,
        "its own list": needs,
        "a wider one": [*needs, "kmodcov"],
        "another order": list(reversed(needs)),
    }[how]
    args = ["--labs", ",".join(view)] if view is not None else []
    assert _run(root, *args, "acquire", *_needs(needs), "--pid", str(ME)) == 0
    assert _record(root)["labs"] == view


_MISSING_ONE = [
    pytest.param(needs, missing, id=f"{'+'.join(needs)}-without-{missing}")
    for needs in (GUESTS_NEEDS, STABILITY_UNIX_NEEDS, ["embedded"])
    for missing in needs
]


@pytest.mark.parametrize(("needs", "missing"), _MISSING_ONE)
def test_a_lane_that_needs_several_labs_refuses_a_view_missing_any_one_naming_it(
    root, capsys, needs, missing
):
    """The view is the list less one lab; for a one-lab list, an unrelated lab instead."""
    view = [lab for lab in needs if lab != missing] or ["kmodcov"]
    argv = ["--labs", ",".join(view), "acquire", *_needs(needs), "--pid", str(ME)]
    assert _run(root, *argv) == bed_lease.EXIT_USAGE
    err = capsys.readouterr().err
    assert f"the view lacks {missing}:" in err
    assert not (root / "tech1.json").exists()


def test_a_lane_that_needs_several_labs_names_every_lab_a_view_lacks(root, capsys):
    argv = ["--labs", "unix", "acquire", *_needs(GUESTS_NEEDS), "--pid", str(ME)]
    assert _run(root, *argv) == bed_lease.EXIT_USAGE
    assert "the view lacks busybox, embedded, chaos:" in capsys.readouterr().err


def test_a_lane_that_needs_a_lab_with_no_view_takes_the_whole_bed(root):
    assert _run(root, "acquire", "--needs-lab", "unix", "--pid", str(ME)) == 0
    assert _record(root)["labs"] is None


def test_a_lane_that_needs_a_lab_refuses_an_empty_view(root, capsys):
    argv = ["--labs", "", "acquire", "--needs-lab", "unix", "--pid", str(ME)]
    assert _run(root, *argv) == bed_lease.EXIT_USAGE
    assert not (root / "tech1.json").exists()


def test_needs_lab_and_whole_bed_cannot_be_asked_together(root):
    with pytest.raises(SystemExit) as raised:
        _run(root, "acquire", "--whole-bed", "--needs-lab", "unix", "--pid", str(ME))
    assert raised.value.code == bed_lease.EXIT_USAGE


def test_a_whole_bed_lane_with_no_view_takes_the_lease_as_before(root):
    assert _run(root, "acquire", "--whole-bed", "--pid", str(ME)) == 0
    assert _record(root)["labs"] is None


def test_a_unit_only_quick_takes_no_lease_even_with_a_view_and_the_whole_bed_flag(root, capsys):
    """The classifier that skips a lane with no bed path runs first: nothing to refuse."""
    argv = [
        "--labs", "unix", "acquire", "--whole-bed", "--pid", str(ME),
        "--unless-all-under", "tests/unit", "--", "tests/unit/x.py",
    ]  # fmt: skip
    assert _run(root, *argv) == 0
    assert "no bed path in PATHS, no lease" in capsys.readouterr().out
    assert not (root / "tech1.json").exists()
    bed_path = [*argv[:-1], "tests/integration/x.py"]
    assert _run(root, *bed_path) == bed_lease.EXIT_USAGE


def test_the_first_note_is_a_reservation_a_second_empty_one_is_refused(root):
    cell = _held_by_me(root)
    me = bed_lease.read_record(cell)
    assert bed_lease.record_module_guests(cell, {"test1/a.service": ""}, me)
    with pytest.raises(bed_lease.NoteReplacedError):
        bed_lease.record_module_guests(cell, {"test1/a.service": ""}, me)
    assert bed_lease.record_module_guests(cell, {"test1/a.service": "id-1"}, me), "an id over ''"
    assert _record(root)["module_guests"] == {"test1/a.service": "id-1"}


def test_the_reaps_last_update_is_made_only_for_the_run_that_holds(root):
    cell = _held_by_me(root)
    me = bed_lease.read_record(cell)
    other = _record(root)
    other["pid_started"] += 1
    _write_record(root, other)
    bed_lease.record_reap(cell, clean=False, expected=me)
    assert _record(root).get("reap_failed") in (None, False)
    bed_lease.record_reap(cell, clean=False)
    assert _record(root)["reap_failed"] is True


def test_an_id_over_a_reservation_that_is_gone_is_refused_and_writes_nothing(root):
    cell = _held_by_me(root)
    me = bed_lease.read_record(cell)
    reserved = ("test1/a.service",)
    with pytest.raises(bed_lease.ReservationGoneError) as caught:
        bed_lease.record_module_guests(
            cell, {"test1/a.service": "id-1", "test2/b.service": "9"}, me, reserved=reserved
        )
    assert caught.value.key == "test1/a.service"
    assert _record(root)["module_guests"] is None, "nothing was written"
    assert bed_lease.record_module_guests(cell, {"test1/a.service": ""}, me)
    assert bed_lease.record_module_guests(cell, {"test1/a.service": "id-1"}, me, reserved=reserved)
    assert bed_lease.record_module_guests(cell, {"test2/b.service": "9"}, me), "a found start"
