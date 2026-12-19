"""Ordinary commands fill the sub-caches their own bootstrap computed.

A command that bootstrapped holds the registered names and the projects, so it
writes ``registered`` and ``projects`` when either is missing or a day old;
with both fresh it pays one stat of each record and opens neither
(``otto.config.completion_cache.fill_due``). It never writes what it did
not compute whole (``labs_hosts``). A help screen fills nothing: root help,
which loads only when the records cannot answer it, queues the refresher
for them instead.
``otto test`` writes its project's test table, and the write is the table's
check. Each case runs ``otto`` in a subprocess, as a user does.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from otto import subcache
from otto.cli.main import _asks_for_help, _fills
from otto.config import completion_cache as cc
from tests._fixtures.generated_project import generate_project
from tests._fixtures.recorded_tab import settle
from tests._fixtures.shim_project import make_shim_project
from tests._fixtures.subcache_records import warm_subcaches
from tests._fixtures.warm_tab import cli_env, run_otto

FILLED = ("registered", "projects")
"""What a bootstrap computes whole, and so what a command fills."""

RECORDED_ENTRY = """
import json, os, sys
sys.argv = ["otto", *sys.argv[1:]]
watched = set(json.loads(os.environ["WATCHED"]))
ops = {"stats": [], "opens": []}
def hook(event, args):
    if event == "open" and args and str(args[0]) in watched:
        ops["opens"].append(str(args[0]))
sys.addaudithook(hook)
real_stat = os.stat
class CountingStat:  # a callable object, not a function: a class attribute never binds it
    def __call__(self, path, *args, **kwargs):
        if str(path) in watched:
            ops["stats"].append(str(path))
        return real_stat(path, *args, **kwargs)
os.stat = CountingStat()
try:
    from otto.cli.main import entry
    entry()
except SystemExit:
    pass
finally:
    os.stat = real_stat
    ops["modules"] = sorted(m for m in sys.modules if m.startswith("otto"))
    with open(os.environ["RECORDED"], "w") as fh:
        json.dump(ops, fh)
"""
"""``entry()`` with every stat and open of the ``WATCHED`` paths recorded into ``$RECORDED``."""


@pytest.fixture
def cold_ws(tmp_path) -> "dict[str, str]":
    """The shim project's environment, with a home no otto has written."""
    return cli_env(make_shim_project(tmp_path), tmp_path / "home")


@pytest.fixture
def shim_ws(cold_ws) -> "dict[str, str]":
    """The shim project's environment, every sub-cache built by the refresher and settled."""
    warm_subcaches(cold_ws, tables=False)
    return cold_ws


@pytest.fixture
def generated(tmp_path) -> "dict[str, str]":
    """A generated project's environment, with a home no otto has written."""
    return cli_env(generate_project(tmp_path / "gen", files=4, dirs=1), tmp_path / "home")


def _record_file(env: "dict[str, str]", sub_id: str) -> Path:
    directory = subcache.schema_dir(subcache.locate_workspace_dir(env))
    return Path(subcache.record_path(directory, sub_id))


def _record(env: "dict[str, str]", sub_id: str) -> "subcache.Record":
    record = subcache.read_record(str(_record_file(env, sub_id)))
    assert record is not None, f"{sub_id} was written"
    return record


def _ran(env: "dict[str, str]", *argv: str) -> subprocess.CompletedProcess:
    done = run_otto(env, *argv)
    assert "Traceback" not in done.stderr, done.stderr
    return done


COUNTED_HELP = """
import json, os, subprocess, sys
sys.argv = ["otto", "--help"]
started = []
real = subprocess.Popen
class Counted(real):
    def __init__(self, args, *rest, **kwargs):
        if kwargs.get("env", {}).get("_OTTO_REFRESH") == "1":
            started.append(list(args))
        super().__init__(args, *rest, **kwargs)
subprocess.Popen = Counted
try:
    from otto.cli.main import entry
    entry()
except SystemExit:
    pass
finally:
    with open(os.environ["RECORDED"], "w") as fh:
        json.dump({"refreshers": len(started), "modules": sorted(sys.modules)}, fh)
"""
"""Root help, counting the refreshers it starts (``REFRESH_ENV_VAR`` set in the child's env)."""


def test_a_cold_root_help_queues_the_refresher_and_never_writes_itself(cold_ws, tmp_path):
    """Help is cache or load; one that loaded hands its records to the refresher, after the
    screen, and writes none itself: the help file-op budget (maintainer, 2026-12-18)."""
    from otto import subcache_refresh

    assert subcache_refresh.REFRESH_ENV_VAR == "_OTTO_REFRESH", "COUNTED_HELP's marker"
    out = tmp_path / "recorded.json"
    done = subprocess.run(
        [sys.executable, "-c", COUNTED_HELP],
        env={**cold_ws, "RECORDED": str(out)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert "Traceback" not in done.stderr, done.stderr
    assert "plug" in done.stdout, "the full load rendered the screen"
    ran = json.loads(out.read_text())
    assert ran["refreshers"] == 1, "one refresher, at most"
    assert "otto.config.subcache_store" not in ran["modules"], "help loaded no writer"
    assert "otto.config.subcache_builders" not in ran["modules"], "and built nothing"
    settle(cold_ws)
    for sub_id in FILLED:
        assert _record_file(cold_ws, sub_id).exists(), f"the refresher built {sub_id}"


def test_a_warm_root_help_writes_nothing(shim_ws, tmp_path):
    """Answered from the records: nothing is computed, so nothing is written or loaded."""
    before = {sub_id: _record(shim_ws, sub_id).generation for sub_id in FILLED}
    out = tmp_path / "recorded.json"
    done = subprocess.run(
        [sys.executable, "-c", RECORDED_ENTRY, "--help"],
        env={**shim_ws, "WATCHED": "[]", "RECORDED": str(out)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert "Traceback" not in done.stderr, done.stderr
    assert "plug" in done.stdout
    ops = json.loads(out.read_text())
    assert "otto.config.subcache_store" not in ops["modules"], "no writer is loaded"
    assert {sub_id: _record(shim_ws, sub_id).generation for sub_id in FILLED} == before


@pytest.mark.parametrize(
    ("args", "helps"),
    [
        ([], True),
        (["--help"], True),
        (["-h"], True),
        (["run", "--help"], True),
        (["host", "dut1", "exec", "-h"], True),
        (["lab", "list"], False),
        (["run", "x", "--", "--help"], False),
    ],
)
def test_a_help_screen_is_told_from_a_command(args, helps):
    assert _asks_for_help(args) is helps


@pytest.mark.parametrize(
    ("args", "fills"),
    [
        (["lab", "list"], True),
        (["cache", "info"], False),
        (["cache", "prune", "--dry-run"], False),
        (["-l", "lab", "cache", "clear"], False),
        ([], False),
        (["--help"], False),
        (["-h"], False),
        (["run", "--help"], False),
        (["host", "dut1", "exec", "-h"], False),
        (["run", "x", "--", "cache"], True),
    ],
)
def test_cache_maintenance_and_help_fill_nothing(args, fills):
    """A help screen and ``otto cache`` fill nothing (root help queues the refresher instead)."""
    assert _fills(args) is fills


@pytest.mark.parametrize("argv", [("cache", "info"), ("cache", "prune", "--dry-run")])
def test_cache_maintenance_reports_the_cache_as_it_was(cold_ws, argv):
    """`otto cache info` and a dry-run prune neither create a record nor renew one's age."""
    _ran(cold_ws, *argv)

    for sub_id in FILLED:
        assert not _record_file(cold_ws, sub_id).exists()


def test_a_command_writes_registered_and_projects_when_missing(cold_ws):
    started = time.time()
    _ran(cold_ws, "lab", "list")
    for sub_id in FILLED:
        record = _record(cold_ws, sub_id)
        assert record.built_at >= started
        assert record.checked_at == record.built_at
        assert subcache.unreadable_key(record.payload) is None
        inputs = subcache.read_inputs(str(_record_file(cold_ws, sub_id).parent), sub_id, record)
        assert inputs, f"{sub_id}'s inputs sidecar is this build's"


def test_a_command_fills_what_the_refresher_builds(cold_ws, tmp_path):
    """One builder for both writers: the fill's payloads are the refresher's."""
    _ran(cold_ws, "lab", "list")
    built = cli_env(cold_ws["OTTOPATH"], tmp_path / "other-home")
    warm_subcaches(built, tables=False)
    for sub_id in FILLED:
        assert _record(cold_ws, sub_id).payload == _record(built, sub_id).payload


def test_a_command_with_fresh_subcaches_pays_one_stat_each(shim_ws, tmp_path):
    before = {sub_id: _record(shim_ws, sub_id).generation for sub_id in FILLED}
    watched = [str(_record_file(shim_ws, sub_id)) for sub_id in FILLED]
    out = tmp_path / "recorded.json"
    done = subprocess.run(
        [sys.executable, "-c", RECORDED_ENTRY, "lab", "list"],
        env={**shim_ws, "WATCHED": json.dumps(watched), "RECORDED": str(out)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert "Traceback" not in done.stderr, done.stderr
    ops = json.loads(out.read_text())
    assert sorted(ops["stats"]) == sorted(watched), "one stat of each record"
    assert ops["opens"] == [], "a fresh record is never read"
    assert "otto.config.subcache_store" not in ops["modules"], "no writer is loaded"
    assert "otto.subcache" not in ops["modules"]
    assert {sub_id: _record(shim_ws, sub_id).generation for sub_id in FILLED} == before


def test_a_command_refills_a_record_past_its_ttl(shim_ws):
    path = _record_file(shim_ws, "registered")
    old = _record(shim_ws, "registered")
    stamp = time.time() - subcache.spec_of("registered").ttl_seconds - 60
    record = old.replace(built_at=stamp, checked_at=stamp)
    path.write_text(json.dumps(record.to_json()))
    os.utime(path, (stamp, stamp))
    _ran(shim_ws, "lab", "list")
    assert _record(shim_ws, "registered").generation != old.generation
    settle(shim_ws)


def test_a_command_never_writes_labs_hosts(cold_ws):
    _ran(cold_ws, "-l", "east", "lab", "list")
    assert _record_file(cold_ws, "registered").is_file()
    assert not _record_file(cold_ws, "labs_hosts").exists(), "one lab is not every lab's hosts"


def test_a_command_with_the_cache_off_writes_nothing(cold_ws):
    home = Path(cold_ws["OTTO_HOME"])
    home.mkdir(parents=True)
    user = home / "settings.toml"
    user.write_text("[cache]\nenabled = false\n")  # scaffold-exempt: the USER file is under test
    _ran(cold_ws, "lab", "list")
    assert not _record_file(cold_ws, "registered").exists()


def test_otto_test_writes_its_table_record_and_marks_it_checked(generated):
    started = time.time()
    done = _ran(generated, "test", "--list-tests")
    assert done.returncode == 0, done.stdout + done.stderr
    record = _record(generated, subcache.table_id(generated["OTTOPATH"]))
    assert record.built_at >= started
    assert record.checked_at == record.built_at, "the write is the table's check"
    assert record.ttl_seconds == cc.CACHE_TTL_SECONDS


FAILING_ENTRY = """
import os, sys
sys.argv = ["otto", *sys.argv[1:]]
from otto.config import subcache_builders
def broken(ctx):
    with open(os.environ["BUILT_MARK"], "a") as fh:
        fh.write("built\\n")
    raise RuntimeError("this project's tree does not serialise")
subcache_builders.BUILDERS["registered"] = broken
from otto.cli.main import entry
entry()
"""
"""``entry()`` whose ``registered`` build raises, each attempt noted in ``$BUILT_MARK``."""


def test_a_failing_fill_is_recorded_and_not_retried_within_the_cooldown(cold_ws, tmp_path):
    mark = tmp_path / "built"
    for _ in range(2):
        done = subprocess.run(
            [sys.executable, "-c", FAILING_ENTRY, "lab", "list"],
            env={**cold_ws, "BUILT_MARK": str(mark)},
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0, done.stderr
        assert "serialise" not in done.stderr, "a failed fill is not the command's to report"
    assert mark.read_text().splitlines() == ["built"], "the second command was in the cooldown"
    directory = _record_file(cold_ws, "registered").parent
    failed = json.loads(Path(subcache.failure_path(str(directory), "registered")).read_text())
    assert "serialise" in failed["reason"]
    assert not _record_file(cold_ws, "registered").exists()
    assert _record_file(cold_ws, "projects").is_file(), "the other fill is unaffected"


def test_a_fill_never_replaces_a_record_published_while_it_built(tmp_path):
    """The refresher publishes during the fill's build: the fill's write is dropped."""
    from otto.config.refresher import Built
    from otto.config.subcache_store import fill_if_due, write_record

    directory = tmp_path / "schema"
    payload = cc.projects_payload([])
    assert subcache.unreadable_key(payload) is None, "control: a payload a reader takes"

    def build() -> Built:
        write_record(
            directory,
            "projects",
            payload,
            inputs=[],
            ttl_seconds=subcache.DAY_TTL_SECONDS,
            build_seconds=0.0,
            reason="the refresher's",
            previous=None,
            now=time.time(),
        )
        return Built(payload, [], subcache.DAY_TTL_SECONDS)

    assert fill_if_due(directory, "projects", build, time.time()) is False
    record = subcache.read_record(subcache.record_path(str(directory), "projects"))
    assert record is not None
    assert record.reason == "the refresher's", "the newer record stands"


def test_an_entry_nested_in_another_leaves_the_outer_snapshot(otto_cli, tmp_path):
    """An ``entry()`` run inside another's command (an embedding) restores what it found."""
    from otto.registry import get_completion_names, set_completion_names

    outer = object()
    set_completion_names(outer)
    try:
        assert otto_cli(["--help"], OTTOPATH=str(make_shim_project(tmp_path))).code == 0
        assert get_completion_names() is outer
    finally:
        set_completion_names(None)


def test_in_process_entries_leave_the_snapshot_and_run_app_as_they_found_them(otto_cli, tmp_path):
    """Each ``entry()`` withdraws the snapshot it installed and never stubs the shared ``run_app``.

    Two invocations in one process (an embedding, a test): a command (which
    fills the records), root help (served from them), a TAB on ``otto run``
    (stubs built from them), then a real ``run`` parse.
    """
    from otto.cli.run import run_app
    from otto.registry import get_completion_names
    from tests._fixtures.entry_runner import bash_tab

    env = {"OTTOPATH": str(make_shim_project(tmp_path))}
    groups = list(run_app.registered_groups)
    assert otto_cli(["lab", "list"], **env).code == 0
    assert otto_cli(["--help"], **env).code == 0
    assert get_completion_names() is None, "root help withdrew its snapshot"
    otto_cli([], **env, **bash_tab("otto run "))
    assert get_completion_names() is None, "the TAB withdrew its snapshot"
    assert run_app.registered_groups == groups, "no cached stub was added to run_app"
    assert otto_cli(["run", "--list-instructions"], **env).code == 0
    assert run_app.registered_groups == groups
