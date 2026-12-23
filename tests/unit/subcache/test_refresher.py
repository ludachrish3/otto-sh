"""The refresher's drain loop: requests, checks, failures, timeouts, deferral and publication races.

Fake builders run in an in-process :func:`otto.config.refresher.refresher_main`
(the ``run_refresher`` fixture claims the workspace lock for it, as the TAB
does); the one case that needs a real process (killed mid-write) runs it in a
subprocess.
"""

import json
import os
import signal
import subprocess
import sys
import textwrap
import time
import types
from pathlib import Path

import pytest

from otto import bootstrap as bs
from otto import subcache_refresh as sr
from otto.config import refresher
from otto.config import subcache_store as store
from otto.errors import RefreshTimeout
from otto.home_root import store_name
from otto.subcache import (
    LIVE_TTL_SECONDS,
    failure_path,
    inputs_path,
    read_failure,
    read_inputs,
    read_record,
    record_ids,
    record_path,
    table_id,
)
from otto.subcache import schema_dir as schema_dir_of
from tests._fixtures.project_scaffold import make_project
from tests._fixtures.subcache_records import write_fake_record

HOST = sr.this_host()


@pytest.fixture
def ws(tmp_path) -> str:
    """The workspace the ``run_refresher`` fixture runs over."""
    return str(tmp_path / "ws")


@pytest.fixture
def directory(ws) -> Path:
    return Path(schema_dir_of(ws))


def built(payload, inputs=(), ttl=86400):
    return refresher.Built(dict(payload), list(inputs), ttl)


def triple(path: Path) -> list:
    st = path.stat()
    return [str(path), st.st_mtime_ns, st.st_size]


def record(directory: Path, sub_id: str):
    return read_record(record_path(str(directory), sub_id))


def lapsed(directory: Path, sub_id: str, payload, inputs=()):
    """A record built an hour ago and checked past its window: due for a check."""
    now = time.time()
    return write_fake_record(
        str(directory),
        sub_id,
        payload,
        built_at=now - 3600,
        checked_at=now - 61,
        inputs=list(inputs),
    )


def expired(directory: Path, sub_id: str, payload):
    """A record past its TTL: due for a build."""
    now = time.time()
    return write_fake_record(
        str(directory), sub_id, payload, built_at=now - 2 * 86400, checked_at=now - 2 * 86400
    )


def state(directory: Path) -> dict:
    return json.loads((directory / sr.STATE_FILENAME).read_text())


def test_a_request_made_while_it_runs_is_built_before_it_exits(ws, directory, run_refresher):
    def build_builtin(_ctx):
        sr.request(ws, store_name(), ["docker_decl"])
        return built({"tree": {}})

    code = run_refresher(
        ["builtin"],
        {
            "builtin": build_builtin,
            "docker_decl": lambda _ctx: built({"docker_images": [], "owners.docker_images": {}}),
        },
    )

    assert code == 0
    assert record(directory, "builtin") is not None
    assert record(directory, "docker_decl") is not None
    assert not Path(sr.workspace_lock(ws).path).exists()
    assert sr.pending(ws, store_name()) == []
    assert state(directory)["handled"] == {"builtin": "rebuilt", "docker_decl": "rebuilt"}


def test_one_input_change_rebuilds_only_that_subcache(tmp_path, directory, run_refresher):
    mine, theirs = tmp_path / "init.py", tmp_path / "settings.toml"
    mine.write_text("a")
    theirs.write_text("b")
    old_registered = lapsed(directory, "registered", {"commands": []}, [triple(mine)])
    old_projects = lapsed(directory, "projects", {"projects": []}, [triple(theirs)])
    mine.write_text("a changed")
    started = time.time()

    run_refresher(
        ["registered", "projects"],
        {
            "registered": lambda _ctx: built({"commands": [{"name": "new"}]}, [triple(mine)]),
            "projects": lambda _ctx: pytest.fail("projects' inputs did not move"),
        },
    )

    registered, projects = record(directory, "registered"), record(directory, "projects")
    assert registered is not None
    assert projects is not None
    assert registered.payload["commands"] == [{"name": "new"}]
    assert registered.generation != old_registered.generation
    assert registered.reason == f"{mine} changed"
    assert projects.to_json() == old_projects.replace(checked_at=projects.checked_at).to_json()
    assert projects.checked_at >= started


def test_a_record_whose_inputs_sidecar_is_missing_is_rebuilt_at_its_check(directory, run_refresher):
    """Inputs unknown: there is nothing to check the record against, so it is built again."""
    old = lapsed(directory, "projects", {"projects": []})
    Path(inputs_path(str(directory), "projects")).unlink()

    run_refresher(["projects"], {"projects": lambda _ctx: built({"projects": ["new"]})})

    rebuilt = record(directory, "projects")
    assert rebuilt is not None
    assert rebuilt.payload["projects"] == ["new"]
    assert rebuilt.generation != old.generation
    assert rebuilt.reason == "inputs unknown"
    assert read_inputs(str(directory), "projects", rebuilt) == []


def test_a_fresh_record_a_reader_refuses_is_rebuilt(directory, run_refresher):
    """Inside its window and its inputs unmoved, but holding a value every reader refuses:
    it vouches for nothing, as an absent record does (``completion_cache.unreadable_key``)."""
    now = time.time()
    old = write_fake_record(
        str(directory), "registered", {"commands": ["plug", 3]}, built_at=now, checked_at=now
    )

    run_refresher(["registered"], {"registered": lambda _ctx: built({"commands": []})})

    got = record(directory, "registered")
    assert got is not None
    assert got.generation != old.generation
    assert got.payload["commands"] == []
    assert got.reason == "unreadable: commands"


def test_a_build_a_reader_would_refuse_is_never_published(directory, run_refresher):
    """Published, every TAB would refuse it and ask again: a failure, with its cooldown."""
    old = expired(directory, "registered", {"commands": [{"name": "kept"}]})

    run_refresher(["registered"], {"registered": lambda _ctx: built({"commands": ["plug", 3]})})

    got = record(directory, "registered")
    assert got is not None
    assert got.payload == old.payload
    assert got.reason == "failed: built an unreadable commands"
    assert sr.in_cooldown(str(directory), "registered", time.time())


def test_a_failed_rebuild_keeps_the_old_file_and_records_why(directory, run_refresher):
    old = expired(directory, "registered", {"commands": [{"name": "kept"}]})

    def broken(_ctx):
        raise RuntimeError("init exploded")

    run_refresher(["registered"], {"registered": broken})

    got = record(directory, "registered")
    assert got is not None
    assert (got.payload, got.generation) == (old.payload, old.generation)
    assert got.reason == "failed: RuntimeError: init exploded"
    assert Path(failure_path(str(directory), "registered")).exists()
    assert sr.in_cooldown(str(directory), "registered", time.time())
    assert state(directory)["handled"] == {"registered": "failed: RuntimeError: init exploded"}


def test_a_build_past_its_timeout_is_abandoned_and_the_next_id_still_runs(
    directory, run_refresher, monkeypatch
):
    from otto.config import collected_tests

    asked: list[float] = []
    real_deadline = collected_tests._deadline

    def recorded(seconds, on_expiry):
        asked.append(seconds)
        return real_deadline(seconds, on_expiry)

    monkeypatch.setattr(collected_tests, "_deadline", recorded)

    def hangs(_ctx):
        # Only this build's running deadline is cut short: the next id keeps the full one,
        # however slow the machine is.
        signal.setitimer(signal.ITIMER_REAL, 0.2)
        time.sleep(30)

    run_refresher(
        ["builtin", "projects"],
        {"builtin": hangs, "projects": lambda _ctx: built({"projects": []})},
    )

    assert asked == [sr.BUILD_TIMEOUT_SECONDS, sr.BUILD_TIMEOUT_SECONDS]
    assert record(directory, "builtin") is None
    failed = json.loads(Path(failure_path(str(directory), "builtin")).read_text())
    assert failed["reason"] == "failed: timed out"
    assert record(directory, "projects") is not None
    assert state(directory)["handled"] == {"builtin": "failed: timed out", "projects": "rebuilt"}


_KILLED_MID_WRITE = textwrap.dedent(
    """
    import os, signal, sys
    from pathlib import Path

    from otto.config import completion_cache, refresher

    completion_cache.workspace_cache_home = lambda home=None: Path(sys.argv[1])
    os.nice = lambda increment: 0
    replace = Path.replace

    def killed_before_the_rename(self, target):
        if str(target).endswith("builtin.json"):
            os.kill(os.getpid(), signal.SIGKILL)  # the temporary is written, not renamed
        return replace(self, target)

    Path.replace = killed_before_the_rename
    new = {"tree": {"name": "new"}, "builtin_markers": []}
    refresher.BUILDERS["builtin"] = lambda ctx: refresher.Built(new, [], 86400)
    sys.exit(refresher.refresher_main(lambda: None, lambda projects: None))
    """
)


def test_a_refresher_killed_mid_write_leaves_the_old_record_and_a_recoverable_lock(
    ws, directory, tmp_path
):
    old = expired(directory, "builtin", {"tree": {"name": "old"}})
    lock = sr.workspace_lock(ws)
    generation = lock.claim(os.getpid())
    assert generation is not None
    env = {**os.environ, sr.GENERATION_ENV_VAR: generation, sr.REFRESH_IDS_ENV_VAR: "builtin"}
    env.pop(sr.READY_FD_ENV_VAR, None)

    child = subprocess.Popen([sys.executable, "-c", _KILLED_MID_WRITE, ws], env=env, cwd=tmp_path)
    assert lock.hand_to(generation, child.pid)  # as the TAB does, right after Popen
    assert child.wait(timeout=60) == -signal.SIGKILL

    got = record(directory, "builtin")
    assert got is not None
    assert got.to_json() == old.to_json()
    assert record_ids(str(directory)) == ["builtin"]
    # Killed between the pair: the new build's sidecar landed, its record did not. The old
    # record's inputs read as unknown, so its next check rebuilds instead of trusting them.
    assert read_inputs(str(directory), "builtin", got) is None
    assert lock.is_stale(time.time(), HOST)  # at first look: same host, pid gone
    assert sr.take(lock, time.time()) is not None
    # the publication lock it died holding is recovered by the next writer
    assert store.mark_checked(directory, "builtin", got, time.time())


def test_the_refresher_lowers_its_priority(directory, run_refresher, niced):
    run_refresher(["builtin"], {"builtin": lambda _ctx: built({"tree": {}})})

    assert niced == [10]


def _bootstrapped(errors):
    return lambda: types.SimpleNamespace(projects=[], errors=list(errors))


def test_a_contained_bootstrap_error_build_is_written_with_its_reason(directory, run_refresher):
    def build_registered(ctx):
        assert ctx.projects == []
        return built({"commands": []})

    run_refresher(
        ["registered"],
        {"registered": build_registered},
        load=_bootstrapped(["project 'p': init module 'broken' failed: boom"]),
    )

    got = record(directory, "registered")
    assert got is not None
    assert got.retry is True
    assert got.reason == "project 'p': init module 'broken' failed: boom"
    assert got.ttl_seconds == LIVE_TTL_SECONDS == 300


@pytest.fixture
def sleeping_init_project(tmp_path, monkeypatch):
    module = f"sleeps_{os.getpid()}_{time.monotonic_ns()}"
    root = make_project(
        tmp_path / "sleepy",
        name="sleepy",
        extra=f'libs = ["lib"]\ninit = ["{module}"]\n',
        # The running build's deadline is cut short here, so only this build times out.
        files={
            f"lib/{module}.py": (
                "import signal, time\nsignal.setitimer(signal.ITIMER_REAL, 0.2)\ntime.sleep(30)\n"
            )
        },
    )
    monkeypatch.setenv("OTTOPATH", str(root))
    bs._reset()
    yield root
    bs._reset()
    sys.modules.pop(module, None)


def test_a_timeout_inside_an_init_module_is_not_contained_by_bootstrap(
    directory, run_refresher, sleeping_init_project
):
    old = expired(directory, "registered", {"commands": [{"name": "kept"}]})
    raised: list[type[BaseException]] = []

    def build_registered(ctx):
        try:
            assert ctx.projects is not None
        except BaseException as exc:
            raised.append(type(exc))
            raise
        return built({"commands": []})

    def build_projects(ctx):
        try:
            assert ctx.projects is not None
        except BaseException as exc:
            raised.append(type(exc))
            raise
        return built({"projects": []})

    run_refresher(
        ["registered", "projects", "builtin"],
        {
            "registered": build_registered,
            "projects": build_projects,
            "builtin": lambda _ctx: built({"tree": {}}),
        },
        load=bs.bootstrap,
    )

    # projects (no record) is built first: its read bootstraps, and bootstrap()
    # re-raises the timeout; registered's read is refused without a second try.
    assert raised[0] is RefreshTimeout
    assert len(raised) == 2
    assert not issubclass(raised[1], RefreshTimeout)
    got = record(directory, "registered")
    assert got is not None
    assert got.payload == old.payload
    assert got.reason == "failed: timed out"
    assert record(directory, "builtin") is not None
    assert json.loads(Path(failure_path(str(directory), "projects")).read_text())["reason"] == (
        "failed: timed out"
    )


def _fill(directory: Path, sub_id: str, payload, now: float):
    assert store.write_record(
        directory,
        sub_id,
        payload,
        inputs=[],
        ttl_seconds=86400,
        build_seconds=0,
        reason=None,
        previous=record(directory, sub_id),
        now=now,
    )
    return record(directory, sub_id)


def test_a_check_that_loses_a_race_to_a_fill_never_restores_the_old_payload(directory):
    r1 = _fill(directory, "projects", {"projects": ["old"]}, 1.0)
    r2 = _fill(directory, "projects", {"projects": ["new"]}, 2.0)

    assert not store.mark_checked(directory, "projects", r1, 3.0)

    got = record(directory, "projects")
    assert got is not None
    assert got.to_json() == r2.to_json()
    assert got.checked_at == 2.0


def test_a_failure_that_loses_a_race_to_a_build_is_discarded(directory):
    r1 = _fill(directory, "projects", {"projects": ["old"]}, 1.0)
    r2 = _fill(directory, "projects", {"projects": ["new"]}, 2.0)

    assert not store.record_failure(directory, "projects", "failed: late", 3.0, previous=r1)

    assert record(directory, "projects").to_json() == r2.to_json()
    # The newer build won: no cooldown is started for a record that no longer exists.
    assert not Path(failure_path(str(directory), "projects")).exists()


def test_a_writer_that_cannot_get_the_publication_lock_drops_its_update(directory):
    r1 = _fill(directory, "projects", {"projects": []}, 1.0)
    held = sr.publication_lock(str(directory), "projects")
    generation = held.claim(os.getpid())
    assert generation is not None

    started = time.monotonic()
    assert not store.mark_checked(directory, "projects", r1, 5.0)

    assert time.monotonic() - started < sr.PUBLISH_LOCK_WAIT_SECONDS + 1
    assert record(directory, "projects").to_json() == r1.to_json()
    assert held.release(generation)


def test_deferred_requests_do_not_keep_the_refresher_running(
    tmp_path, ws, directory, run_refresher, popen
):
    edited = tmp_path / "init.py"
    edited.write_text("before")
    lapsed(directory, "registered", {"commands": []}, [triple(edited)])
    sr.request(ws, store_name(), ["registered"])

    def build_projects(ctx):
        assert ctx.projects == []  # the bootstrap happens here, before the edit below
        edited.write_text("edited while the refresher was building")
        return built({"projects": []})

    code = run_refresher(
        ["projects"],
        {"projects": build_projects, "registered": lambda _ctx: pytest.fail("built stale")},
        load=_bootstrapped([]),
    )

    assert code == 0
    (successor,) = popen
    assert successor.env[sr.REFRESH_IDS_ENV_VAR] == "registered"
    assert sr.pending(ws, store_name()) == []
    assert state(directory)["handled"] == {"projects": "rebuilt", "registered": "deferred"}
    owner = sr.workspace_lock(ws).owner()
    assert owner is not None
    assert (owner.pid, owner.generation) == (
        successor.pid,
        successor.env[sr.GENERATION_ENV_VAR],
    )


def test_a_tab_that_exits_before_the_first_notification_does_not_stop_the_drain(
    ws, directory, run_refresher
):
    read_end, write_end = os.pipe()
    os.close(read_end)  # the TAB passed its deadline and exited

    code = run_refresher(
        ["builtin", "projects"],
        {
            "builtin": lambda _ctx: built({"tree": {}}),
            "projects": lambda _ctx: built({"projects": []}),
        },
        ready_fd=write_end,
    )

    assert code == 0
    assert record(directory, "builtin") is not None
    assert record(directory, "projects") is not None
    assert state(directory)["error"] is None
    with pytest.raises(OSError, match="Bad file descriptor"):
        os.fstat(write_end)  # the refresher closed it when the write failed


def test_the_refresher_reports_each_finished_id_on_the_readiness_pipe(ws, run_refresher):
    read_end, write_end = os.pipe()
    try:
        run_refresher(
            ["builtin", "projects"],
            {
                "builtin": lambda _ctx: built({"tree": {}}),
                "projects": lambda _ctx: built({"projects": []}),
            },
            ready_fd=write_end,
        )
        reported = os.read(read_end, 4096)
    finally:
        os.close(read_end)

    assert sorted(reported.decode().split()) == ["builtin", "projects"]


_HANDOFF_VARS = (
    sr.REFRESH_ENV_VAR,
    sr.GENERATION_ENV_VAR,
    sr.REFRESH_IDS_ENV_VAR,
    sr.READY_FD_ENV_VAR,
)


def test_a_builder_and_what_it_starts_inherit_no_hand_off(directory, run_refresher, monkeypatch):
    monkeypatch.setenv(sr.REFRESH_ENV_VAR, "1")
    read_end, write_end = os.pipe()
    seen = {}

    def build(_ctx):
        seen["builder"] = [v for v in _HANDOFF_VARS if v in os.environ]
        printed = subprocess.run(  # a process the builder starts, as an init module might
            [
                sys.executable,
                "-c",
                "import os, sys; print(sorted(set(sys.argv[1:]) & set(os.environ)))",
                *list(_HANDOFF_VARS),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        seen["child"] = printed.stdout.strip()
        return built({"tree": {}})

    try:
        run_refresher(["builtin"], {"builtin": build}, ready_fd=write_end)
    finally:
        os.close(read_end)

    assert seen == {"builder": [], "child": "[]"}
    assert record(directory, "builtin") is not None


def test_a_refresher_started_inside_a_build_cannot_drain_or_release_the_lock(
    ws, directory, run_refresher
):
    lock = sr.workspace_lock(ws)
    nested = {}

    def build(_ctx):
        # A second refresher started from within the first, with the parent's
        # environment as the build sees it: it was never handed the lock.
        sr.request(ws, store_name(), ["projects"])
        owner = lock.owner()
        assert owner is not None
        nested["code"] = refresher.refresher_main(_never, lambda _projects: None)
        nested["still_held"] = lock.still_mine(owner.generation)
        nested["pending"] = sr.pending(ws, store_name())
        return built({"tree": {}})

    run_refresher(["builtin"], {"builtin": build, "projects": lambda _ctx: built({"projects": []})})

    assert nested == {"code": 0, "still_held": True, "pending": ["projects"]}
    # the parent, which holds the lock, drained the request
    assert state(directory)["handled"] == {"builtin": "rebuilt", "projects": "rebuilt"}


def _never():
    raise AssertionError("a refresher without the lock never bootstraps")


def test_otto_cache_clear_mid_build_leaves_a_consistent_directory(
    ws, directory, run_refresher, monkeypatch
):
    """`otto cache clear` while a build publishes, between its sidecar and its record.

    The refresher finishes, frees its lock, and leaves no sidecar without its
    record: the clear took the build's publication lock with the records, so
    the build is dropped (clear means clear), and no failure or cooldown is
    recorded for it.
    """
    from otto.config import completion_cache as cc
    from otto.config.cache_maintenance import clear_workspace
    from otto.subcache import INPUTS_SUFFIX

    real_write = cc._atomic_write_json
    cleared: list[object] = []

    def write(path, obj):
        real_write(path, obj)
        if str(path).endswith(INPUTS_SUFFIX) and not cleared:
            cleared.append(clear_workspace(Path(ws)))

    monkeypatch.setattr(cc, "_atomic_write_json", write)

    code = run_refresher(["builtin"], {"builtin": lambda _ctx: built({"tree": {}})})

    assert cleared, "the clear ran mid-publish"
    assert code == 0
    assert sr.workspace_lock(ws).owner() is None, "the refresher freed its lock"
    assert not Path(sr.publication_lock(str(directory), "builtin").path).exists()
    assert record(directory, "builtin") is None
    assert not Path(inputs_path(str(directory), "builtin")).exists(), "no sidecar alone"
    assert not Path(failure_path(str(directory), "builtin")).exists()
    assert state(directory)["handled"] == {"builtin": "failed: not published"}


def test_a_metadata_update_whose_record_was_cleared_is_dropped(directory, monkeypatch):
    """A check that finds its record cleared under it writes nothing back: clear means clear."""
    from otto.config import completion_cache as cc
    from otto.config.cache_maintenance import clear_workspace

    previous = lapsed(directory, "builtin", {"tree": {}})
    workspace = directory.parent.parent
    real_write = cc._atomic_write_json

    def write(path, obj):
        clear_workspace(workspace)  # cleared after the record was read, before it is rewritten
        real_write(path, obj)

    monkeypatch.setattr(cc, "_atomic_write_json", write)

    assert store.mark_checked(directory, "builtin", previous, time.time()) is False
    assert record(directory, "builtin") is None
    assert not Path(inputs_path(str(directory), "builtin")).exists()


def test_a_request_filed_while_otto_cache_clear_holds_the_lock_is_built(
    ws, directory, popen, niced, monkeypatch
):
    """A TAB that finds the lock held by `otto cache clear` files its request; the clear
    removes only the requests filed before it, and its release starts the refresher for
    the new one, which builds it."""
    from otto.config import cache_maintenance as cm
    from otto.config import completion_cache as cc

    expired(directory, "builtin", {"tree": {}})
    sr.request(ws, store_name(), ["docker_decl"])  # filed before the clear: cleared with it
    real_remove_tree = cm._remove_tree
    queued: list[bool] = []

    def remove_tree(path):
        if not queued:  # a TAB, while the clear holds the lock
            queued.append(sr.queue(ws, ["holders"], os.environ, time.time()))
        return real_remove_tree(path)

    monkeypatch.setattr(cm, "_remove_tree", remove_tree)

    cm.clear_workspace(Path(ws))

    assert queued == [False], "the TAB found the lock held and filed a request"
    [child] = popen
    assert child.env[sr.REFRESH_IDS_ENV_VAR] == "holders"
    owner = sr.workspace_lock(ws).owner()
    assert owner is not None
    assert owner.pid == child.pid, "the lock is handed to the refresher"
    assert record(directory, "builtin") is None

    # The refresher it started, run in this process, builds the request.
    monkeypatch.setattr(cc, "workspace_cache_home", lambda home=None: Path(ws))
    monkeypatch.setitem(refresher.BUILDERS, "holders", lambda _ctx: built({"usernames": []}))
    for var in (sr.GENERATION_ENV_VAR, sr.REFRESH_IDS_ENV_VAR):
        monkeypatch.setenv(var, child.env[var])
    monkeypatch.delenv(sr.READY_FD_ENV_VAR, raising=False)

    assert refresher.refresher_main(_never_bootstrap, lambda _projects: None) == 0

    assert record(directory, "holders") is not None
    assert sr.pending(ws, store_name()) == []
    assert sr.workspace_lock(ws).owner() is None


def _never_bootstrap():
    raise AssertionError("holders needs no bootstrap")


# --- a test table is built from the bootstrapped projects ---------------------------------

_TABLE = table_id("/projects/acme")
"""A test table's sub-cache id: built by the run's refresh, after the bootstrap."""


def test_a_table_and_only_the_fixed_ones_listed_are_bootstrap_built():
    assert refresher.bootstrap_built(_TABLE)
    assert all(refresher.bootstrap_built(i) for i in refresher.BOOTSTRAP_BUILT)
    assert not refresher.bootstrap_built("builtin")


def test_a_table_built_under_contained_bootstrap_errors_is_written_for_a_retry(
    directory, run_refresher
):
    def build_table(ctx):
        assert ctx.projects == []  # the collection runs after the bootstrap
        return built({"root": "/projects/acme", "table": None})

    run_refresher(
        [_TABLE],
        {_TABLE: build_table},
        load=_bootstrapped(["project 'acme': init module 'broken' failed: boom"]),
    )

    got = record(directory, _TABLE)
    assert got is not None
    assert got.retry is True
    assert got.reason == "project 'acme': init module 'broken' failed: boom"
    assert got.ttl_seconds == LIVE_TTL_SECONDS


def test_a_failed_bootstrap_fails_the_table_and_builtin_goes_on(directory, run_refresher):
    def failed_bootstrap():
        raise RuntimeError("settings.toml does not parse")

    def build_table(ctx):
        assert ctx.projects is not None
        return built({"root": "/projects/acme", "table": None})

    run_refresher(
        [_TABLE, "builtin"],
        {_TABLE: build_table, "builtin": lambda _ctx: built({"tree": {}})},
        load=failed_bootstrap,
    )

    assert record(directory, _TABLE) is None
    failure = read_failure(str(directory), _TABLE)
    assert failure is not None
    assert "settings.toml does not parse" in failure["reason"]
    assert record(directory, "builtin") is not None


def test_a_table_built_by_root_and_by_id_reaches_the_same_project():
    """One mapping from a table's id to its project (``table_project``), for either entry."""
    from otto.config import subcache_builders as sb

    acme = types.SimpleNamespace(root=Path("/projects/acme"))
    other = types.SimpleNamespace(root=Path("/projects/other"))
    asked: list[object] = []
    ctx = types.SimpleNamespace(
        projects=[other, acme],
        cli=types.SimpleNamespace(refresh_tables=lambda ps: asked.extend(ps) or [None]),
    )
    assert sb.table_project(ctx.projects, _TABLE) is acme
    for build in (
        lambda: sb.build_table(ctx, "/projects/acme"),
        lambda: sb.build_table_by_id(ctx, _TABLE),
    ):
        with pytest.raises(LookupError, match="could not be brought up to date"):
            build()
    assert asked == [acme, acme]
    with pytest.raises(LookupError, match="no project's test table"):
        sb.build_table_by_id(ctx, table_id("/projects/gone"))


# --- publication races, cooldowns and exits ----------------------------------------------


def _newer(directory: Path, sub_id: str, payload) -> None:
    """Publish a record of *sub_id* as another writer would (a command's fill, a successor)."""
    store.write_record(
        directory,
        sub_id,
        payload,
        inputs=[],
        ttl_seconds=86400,
        build_seconds=0.0,
        reason="the other writer's",
        previous=None,
        now=time.time(),
    )


def test_a_refreshers_build_never_replaces_a_record_published_while_it_built(
    directory, run_refresher
):
    expired(directory, "projects", {"projects": ["old"]})

    def slow(_ctx):
        _newer(directory, "projects", {"projects": ["filled"]})  # a command's fill, meanwhile
        return built({"projects": ["refreshed"]})

    run_refresher(["projects"], {"projects": slow})

    got = record(directory, "projects")
    assert got is not None
    assert got.payload == {"projects": ["filled"]}
    assert got.reason == "the other writer's"


def test_a_fill_never_builds_over_a_record_written_after_its_stat(tmp_path, monkeypatch):
    """The stat finds the record missing; the refresher publishes before the fill reads it."""
    from otto.config import completion_cache as cc

    directory = tmp_path / "schema"
    real = cc.fill_due
    builds: list[int] = []

    def published_just_after_the_stat(*args):
        reason = real(*args)
        _newer(directory, "projects", {"projects": ["refreshed"]})
        return reason

    monkeypatch.setattr(cc, "fill_due", published_just_after_the_stat)

    def build():
        builds.append(1)
        return built({"projects": ["filled"]})

    assert store.fill_if_due(directory, "projects", build, time.time()) is False
    assert builds == []
    assert record(directory, "projects").payload == {"projects": ["refreshed"]}


def test_a_failure_is_dated_when_its_build_ended(directory, monkeypatch):
    """A build that ran out most of its time still waits out a whole cooldown after it."""
    clock = [1_000.0]
    monkeypatch.setattr(
        refresher, "time", types.SimpleNamespace(time=lambda: clock[0], monotonic=time.monotonic)
    )

    def slow_then_broken(_ctx):
        clock[0] += 59
        raise RuntimeError("boom")

    ctx = refresher.BuildContext(_no_load, lambda _projects: None)
    outcome = refresher.check_and_build(
        directory, "registered", ctx, 1_000.0, builders={"registered": slow_then_broken}
    )

    assert outcome == "failed: RuntimeError: boom"
    failed = read_failure(str(directory), "registered")
    assert failed is not None
    assert failed["at"] == 1_059.0
    assert sr.in_cooldown(str(directory), "registered", 1_059.0 + sr.COOLDOWN_SECONDS - 1)


def _no_load():
    raise AssertionError("no bootstrap")


def test_a_request_filed_during_a_failing_build_waits_out_the_cooldown(
    ws, directory, run_refresher
):
    attempts: list[int] = []

    def broken(_ctx):
        attempts.append(1)
        sr.request(ws, store_name(), ["registered"])  # a TAB asked while it built
        raise RuntimeError("init exploded")

    run_refresher(["registered"], {"registered": broken})

    assert attempts == [1], "built once: the request is in its cooldown when it is drained"
    assert sr.pending(ws, store_name()) == []


def test_a_successful_build_ends_an_earlier_failures_cooldown(directory, run_refresher):
    Path(directory).mkdir(parents=True)
    Path(failure_path(str(directory), "projects")).write_text(
        json.dumps({"reason": "failed: boom", "at": time.time() - 3600})
    )

    run_refresher(["projects"], {"projects": lambda _ctx: built({"projects": []})})

    assert record(directory, "projects") is not None
    assert read_failure(str(directory), "projects") is None


def test_an_evicted_writer_records_no_failure(directory):
    assert not store.record_failure(
        directory, "projects", "failed: late", time.time(), previous=None, still_owner=lambda: False
    )

    assert not Path(failure_path(str(directory), "projects")).exists()


def test_a_writer_evicted_between_its_sidecar_and_its_record_writes_no_record(directory):
    asked: list[int] = []

    def evicted_after_the_first_look() -> bool:
        asked.append(1)
        return len(asked) == 1

    published = store.write_record(
        directory,
        "projects",
        {"projects": []},
        inputs=[],
        ttl_seconds=86400,
        build_seconds=0.0,
        reason=None,
        previous=None,
        now=time.time(),
        still_owner=evicted_after_the_first_look,
    )

    assert published is False
    assert len(asked) == 2
    assert record(directory, "projects") is None


def test_a_timeout_as_a_build_publishes_never_marks_the_new_record_failed(
    directory, run_refresher, monkeypatch
):
    expired(directory, "projects", {"projects": ["old"]})
    real = store.publish_built

    def published_then_timed_out(*args, **kwargs):
        real(*args, **kwargs)
        raise RefreshTimeout  # the alarm fires as the publication returns

    monkeypatch.setattr(store, "publish_built", published_then_timed_out)

    run_refresher(["projects"], {"projects": lambda _ctx: built({"projects": ["new"]})})

    got = record(directory, "projects")
    assert got is not None
    assert got.payload["projects"] == ["new"]
    assert got.reason != "failed: timed out"
    assert read_failure(str(directory), "projects") is None


def test_a_build_that_exits_frees_the_lock_and_records_the_run(ws, directory, run_refresher):
    def exits(_ctx):
        raise SystemExit(130)  # an interrupted collection, or sys.exit in an init module

    with pytest.raises(SystemExit):
        run_refresher(["projects"], {"projects": exits})

    assert sr.workspace_lock(ws).owner() is None
    assert state(directory)["error"] == "SystemExit: 130"
    assert read_failure(str(directory), "projects") is not None


def test_a_refresher_taken_over_before_it_began_requests_its_ids(ws, run_refresher, monkeypatch):
    monkeypatch.setattr(refresher._Drain, "still_owner", lambda _self: False)

    assert run_refresher(["projects", "registered"], {}) == 0

    assert sr.pending(ws, store_name()) == ["projects", "registered"]


def test_a_request_the_drain_cannot_take_ends_it(ws, directory, run_refresher, monkeypatch):
    """A request file it may not remove (another user's, in a shared home): no endless retake."""
    sr.request(ws, store_name(), ["projects"])
    takes: list[int] = []

    def cannot_remove(_workspace, _store):
        takes.append(1)
        if len(takes) > 20:
            raise AssertionError("the drain retook the lock for it again and again")
        return []

    monkeypatch.setattr(sr, "take_requests", cannot_remove)

    assert run_refresher([], {}) == 0

    assert sr.workspace_lock(ws).owner() is None
    assert len(takes) <= 3


def test_the_state_file_is_the_latest_runs(directory, run_refresher):
    Path(directory).mkdir(parents=True)
    later = {"pid": 1, "host": "h", "started": time.time() + 3600, "finished": 0, "handled": {}}
    (directory / sr.STATE_FILENAME).write_text(json.dumps({**later, "error": None}))

    run_refresher(["projects"], {"projects": lambda _ctx: built({"projects": []})})

    assert state(directory)["started"] == later["started"]


def test_two_observers_updating_one_namespace_keep_both_changes(tmp_path, monkeypatch):
    from otto.config import completion_cache as cc

    directory = tmp_path / "schema"
    monkeypatch.setattr(cc, "subcache_dir", lambda home=None: directory)
    monkeypatch.setattr(cc, "_fingerprint_is_ephemeral", lambda _projects: False)
    real = sr.acquire
    raced: list[int] = []

    def other_first(lock, timeout):
        if not raced:
            raced.append(1)
            cc.record_docker_containers(["p"], "dut1", names=["web"], ids=["c1"])
        return real(lock, timeout)

    monkeypatch.setattr(sr, "acquire", other_first)
    cc.record_docker_images(["p"], "dut1", refs=["alpine:3"], ids=["i1"])

    hosts = cc._read_observed_namespace("docker_observed", cc.DOCKER_OBSERVED_KEY)["hosts"]
    assert set(hosts["dut1"]) == {"containers", "images"}


# --- otto cache clear and prune beside TABs and publishers -----------------------------


def test_a_request_filed_as_otto_cache_clear_takes_the_lock_is_built(
    ws, directory, popen, monkeypatch
):
    """Filed after the clear took the lock, before it listed the requests: it is not cleared."""
    from otto.config import cache_maintenance as cm

    expired(directory, "builtin", {"tree": {}})
    real_take = sr.take
    filed: list[str] = []

    def a_tab_files_now(lock, now):
        taken = real_take(lock, now)
        if not filed:
            filed.append("holders")
            sr.request(ws, store_name(), ["holders"])  # the TAB found the lock held
        return taken

    monkeypatch.setattr(sr, "take", a_tab_files_now)
    cm.clear_workspace(Path(ws))

    [child] = popen
    assert child.env[sr.REFRESH_IDS_ENV_VAR] == "holders"


def test_a_request_filed_again_while_otto_cache_clear_holds_the_lock_is_built(
    ws, directory, popen, monkeypatch
):
    """Listed before the lock was taken, then filed again by a TAB: the new filing stays."""
    from otto.config import cache_maintenance as cm

    expired(directory, "builtin", {"tree": {}})
    sr.request(ws, store_name(), ["docker_decl"])
    listed = Path(ws, "completion", "requests", sr.request_name(store_name(), "docker_decl"))
    os.utime(listed, ns=(1, 1))  # filed long ago
    real_take = sr.take
    filed: list[int] = []

    def a_tab_files_again(lock, now):
        taken = real_take(lock, now)
        if not filed:
            filed.append(1)
            sr.request(ws, store_name(), ["docker_decl"])
        return taken

    monkeypatch.setattr(sr, "take", a_tab_files_again)
    cm.clear_workspace(Path(ws))

    [child] = popen
    assert child.env[sr.REFRESH_IDS_ENV_VAR] == "docker_decl"


def test_prune_starts_no_refresher_for_another_workspace(tmp_path, popen, monkeypatch):
    """A request filed in another workspace during the pass waits for that workspace's TAB."""
    from otto.config import cache_maintenance as cm

    home = tmp_path / "home"
    own, other = home / "0123abcd-own", home / "4567cdef-other"  # workspace_key's shape
    for workspace in (own, other):
        expired(Path(schema_dir_of(str(workspace))), "builtin", {"tree": {}})
    monkeypatch.setattr("otto.config.home.workspace_home", lambda roots=None: own)
    real_take = sr.take

    def a_tab_in_the_other_files(lock, now):
        taken = real_take(lock, now)
        if lock.path.startswith(str(other)):
            sr.request(str(other), store_name(), ["holders"])
        return taken

    monkeypatch.setattr(sr, "take", a_tab_in_the_other_files)
    cm.prune(home, age_blind=True)

    assert popen == []
    assert sr.pending(str(other), store_name()) == ["holders"]
    assert sr.workspace_lock(str(other)).owner() is None


def test_a_publisher_whose_records_were_cleared_never_writes_over_the_next_ones(directory):
    """A wrote its sidecar; `otto cache clear` removed the store; B published; A must not."""
    from otto.config import completion_cache as cc
    from otto.config.cache_maintenance import clear_workspace
    from otto.subcache import INPUTS_SUFFIX

    workspace = directory.parent.parent
    real_write = cc._atomic_write_json
    raced: list[int] = []

    def cleared_and_republished(path, obj):
        real_write(path, obj)
        if str(path).endswith(INPUTS_SUFFIX) and not raced:
            raced.append(1)
            clear_workspace(workspace)
            _newer(directory, "projects", {"projects": ["B"]})

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cc, "_atomic_write_json", cleared_and_republished)
        store.write_record(
            directory,
            "projects",
            {"projects": ["A"]},
            inputs=[],
            ttl_seconds=86400,
            build_seconds=0.0,
            reason=None,
            previous=None,
            now=time.time(),
        )

    assert raced
    assert record(directory, "projects").payload == {"projects": ["B"]}
