"""The workspace refresher lock: one holder under a burst, recovery judged by observation, handoff.

Two hosts sharing one ``OTTO_HOME`` over NFS race this lock, so every rule is
driven here with the observer's clock passed in: a lock owned by another
host is judged only by how long this host has seen its ``(generation,
beat)`` unchanged, never by its pid or any time that host wrote.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from otto import subcache_refresh as sr
from otto.config import completion_cache as cc
from otto.config import refresher
from otto.home_root import store_name
from otto.subcache import failure_path, record_path, schema_dir

HOST = sr.this_host()
NOW = 1_800_000_000.0

OTHER = store_name(version="0.0.1")
"""Another installation's store name: another otto version beside this one."""


def put_owner(lock: sr.DirLock, host: str, pid: int, generation: str = "G", beat: int = 0) -> Path:
    """Make *lock* held by *host*'s *pid*: the owner file another otto would have written."""
    Path(lock.path).mkdir(parents=True, exist_ok=True)
    owner = Path(lock.path) / "owner"
    owner.write_text(
        json.dumps(
            {
                "host": host,
                "pid": pid,
                "generation": generation,
                "beat": beat,
                "schema": store_name(),
            }
        )
    )
    return owner


@pytest.fixture
def lock(tmp_path) -> sr.DirLock:
    return sr.workspace_lock(str(tmp_path))


def test_the_commands_read_the_refresh_variable_the_refresher_is_started_with():
    assert cc.REFRESH_ENV_VAR == sr.REFRESH_ENV_VAR


def test_a_burst_of_claims_leaves_one_holder(lock):
    assert [lock.claim(os.getpid()) is not None for _ in range(5)] == [
        True,
        False,
        False,
        False,
        False,
    ]


def test_a_lock_whose_pid_is_gone_on_this_host_is_stale(lock, dead_pid):
    put_owner(lock, HOST, dead_pid)

    assert lock.is_stale(NOW, HOST)


def test_a_lock_from_another_host_is_judged_by_observation_alone(lock, dead_pid):
    # dead_pid is gone HERE; on "other" it may be a live refresher.
    put_owner(lock, "other", dead_pid)

    assert not lock.is_stale(NOW, HOST)
    assert not lock.is_stale(NOW + 119, HOST)
    assert lock.is_stale(NOW + 121, HOST)


def test_a_beat_restarts_the_observation(lock, dead_pid):
    put_owner(lock, "other", dead_pid)
    assert not lock.is_stale(NOW, HOST)

    assert lock.beat("G")  # at +100, unseen by the observer

    assert not lock.is_stale(NOW + 221, HOST)
    assert lock.is_stale(NOW + 221 + 121, HOST)


def test_a_fresh_lock_from_a_skewed_host_is_not_stolen(lock, dead_pid):
    owner = put_owner(lock, "other", dead_pid)
    for minute in range(10):
        ahead = time.time() + 3600
        os.utime(owner, (ahead, ahead))
        assert not lock.is_stale(NOW + 60 * minute, HOST)
        assert lock.take_over(NOW + 60 * minute) is None
        assert lock.beat("G")


@pytest.mark.parametrize("skew", [-3600, 3600])
def test_a_dead_lock_from_a_skewed_host_is_recovered(lock, dead_pid, skew):
    owner = put_owner(lock, "other", dead_pid)
    dated = time.time() + skew
    os.utime(owner, (dated, dated))

    assert not lock.is_stale(NOW, HOST)
    assert lock.is_stale(NOW + 121, HOST)
    generation = lock.take_over(NOW + 121)

    assert generation is not None
    held = lock.owner()
    assert held is not None
    assert (held.host, held.pid, held.generation) == (HOST, os.getpid(), generation)


def test_two_takeovers_of_one_stale_lock_leave_one_holder(tmp_path, lock, dead_pid, monkeypatch):
    put_owner(lock, "other", dead_pid)
    first, second = lock, sr.workspace_lock(str(tmp_path))
    assert not first.is_stale(NOW, HOST)
    assert first.is_stale(NOW + 121, HOST)
    assert second.is_stale(NOW + 121, HOST)

    # The second contender runs its whole takeover while the first is between
    # winning the marker and renaming the lock away: both judged G stale.
    rename, raced = os.rename, []

    def interleaved(src, dst, *args, **kwargs):
        if src == lock.path and not raced:
            raced.append(second.take_over(NOW + 121))
        return rename(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "rename", interleaved)
    won = first.take_over(NOW + 121)
    monkeypatch.setattr(os, "rename", rename)

    assert won is not None
    assert raced == [None]
    assert lock.still_mine(won)
    assert not [p for p in tmp_path.rglob("*") if ".takeover-" in p.name or ".tomb-" in p.name]


def test_a_takeover_after_a_takeover_does_not_evict_the_new_holder(tmp_path, lock, dead_pid):
    put_owner(lock, "other", dead_pid)
    first, second = lock, sr.workspace_lock(str(tmp_path))
    assert not second.is_stale(NOW, HOST)
    assert second.is_stale(NOW + 121, HOST)  # B judged G stale

    won = first.take_over(NOW + 121)
    assert won is not None

    assert second.take_over(NOW + 121) is None  # B finds H, not G
    assert lock.still_mine(won)


def test_a_takeover_marker_a_dead_winner_left_is_broken_by_observation(lock, dead_pid):
    put_owner(lock, "other", dead_pid)
    Path(f"{lock.path}.takeover-G").mkdir()
    assert not lock.is_stale(NOW, HOST)

    assert lock.take_over(NOW + 121) is None  # the marker is new to this observer
    assert lock.take_over(NOW + 242) is not None


def test_the_handoff_names_the_child_before_the_tab_exits(tmp_path, popen, dead_pid, monkeypatch):
    workspace = str(tmp_path)
    with monkeypatch.context() as tab:
        tab.setattr(os, "getpid", lambda: dead_pid)  # the TAB, which exits after queue()
        assert sr.queue(workspace, ["registered"], {}, NOW)

    (child,) = popen
    owner = sr.workspace_lock(workspace).owner()
    assert owner is not None
    assert (owner.pid, owner.generation) == (child.pid, child.env[sr.GENERATION_ENV_VAR])
    assert child.env[sr.REFRESH_IDS_ENV_VAR] == "registered"
    assert not sr.workspace_lock(workspace).is_stale(time.time(), HOST)


def test_an_evicted_refresher_neither_publishes_nor_releases(tmp_path, run_refresher):
    workspace = str(tmp_path / "ws")
    lock = sr.workspace_lock(workspace)

    handed = []

    def build_while_taken_over(_ctx):
        owner = lock.owner()
        assert owner is not None
        handed.append(owner.generation)
        put_owner(lock, "other", 1, generation="H")  # another host took it over mid-build
        return refresher.Built({"tree": {}}, [], 86400)

    assert run_refresher(["builtin"], {"builtin": build_while_taken_over}) == 0

    assert not Path(record_path(schema_dir(workspace), "builtin")).exists()
    assert lock.still_mine("H")
    assert not lock.release(handed[0])
    assert lock.still_mine("H")


def test_a_held_lock_turns_due_ids_into_requests(tmp_path, popen):
    workspace = str(tmp_path)
    assert sr.workspace_lock(workspace).claim(os.getpid()) is not None

    assert not sr.queue(workspace, ["registered", "projects"], {}, NOW)

    assert popen == []
    assert sr.pending(workspace, store_name()) == ["projects", "registered"]
    assert (tmp_path / "completion" / "requests" / f"{store_name()}-registered").exists()


def test_a_refresher_drains_only_its_own_installations_requests(tmp_path, run_refresher):
    workspace = str(tmp_path / "ws")
    sr.request(workspace, OTHER, ["registered"])
    sr.request(workspace, store_name(), ["registered"])

    built = []

    def build(_ctx):
        built.append("registered")
        return refresher.Built({"commands": []}, [], 86400)

    assert run_refresher([], {"registered": build}) == 0

    assert built == ["registered"]
    assert Path(record_path(schema_dir(workspace), "registered")).exists()
    assert sr.pending(workspace, store_name()) == []
    assert sr.pending(workspace, OTHER) == ["registered"]


def test_a_cooldown_starts_nothing(tmp_path, popen):
    workspace = str(tmp_path)
    directory = Path(schema_dir(workspace))
    directory.mkdir(parents=True)
    Path(failure_path(str(directory), "registered")).write_text(
        json.dumps({"reason": "failed: boom", "at": NOW - 10})
    )

    assert not sr.queue(workspace, ["registered"], {}, NOW)

    assert popen == []
    assert sr.pending(workspace, store_name()) == []
    assert sr.workspace_lock(workspace).owner() is None
    # once the cooldown has passed, it is queued again
    assert sr.queue(workspace, ["registered"], {}, NOW + sr.COOLDOWN_SECONDS)


def test_a_spawn_failure_releases_the_claim(tmp_path, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise OSError("no otto")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    workspace = str(tmp_path)

    assert not sr.queue(workspace, ["registered"], {}, NOW)

    assert not Path(sr.workspace_lock(workspace).path).exists()


def test_the_child_is_detached_with_null_streams_and_one_ready_fd(tmp_path, popen):
    workspace = str(tmp_path)
    assert sr.queue(workspace, ["registered"], {"_OTTO_COMPLETE": "complete_bash"}, NOW)
    (queued,) = popen
    owner = sr.workspace_lock(workspace).owner()
    assert owner is not None
    assert sr.workspace_lock(workspace).release(owner.generation)

    sr._started.clear()  # the next TAB: a process of its own, which starts its own refresher
    sr.await_build(workspace, ["projects"], {}, time.monotonic() + 5)
    _, waited = popen

    for child in (queued, waited):
        assert child.kwargs["start_new_session"] is True
        assert child.kwargs["close_fds"] is True
        assert [child.kwargs[s] for s in ("stdin", "stdout", "stderr")] == [subprocess.DEVNULL] * 3
        assert child.kwargs["cwd"] == str(Path(workspace).resolve())
        assert child.env[sr.REFRESH_ENV_VAR] == "1"
        assert "_OTTO_COMPLETE" not in child.env
    assert queued.kwargs["pass_fds"] == ()
    assert sr.READY_FD_ENV_VAR not in queued.env
    assert waited.kwargs["pass_fds"] == (int(waited.env[sr.READY_FD_ENV_VAR]),)


def test_a_tab_waits_on_the_readiness_pipe_until_its_ids_are_reported(tmp_path, monkeypatch):
    """The real pipe: a child that reports each id ends the wait well before the deadline."""
    real_popen = subprocess.Popen

    def reporting_child(_args, **kwargs):
        fd = kwargs["env"][sr.READY_FD_ENV_VAR]
        script = (
            f"import os; os.write({fd}, b'projects\\nregistered\\n'); import time; time.sleep(30)"
        )
        child = real_popen([sys.executable, "-c", script], pass_fds=kwargs["pass_fds"])
        reporting.append(child)
        return child

    reporting: list[subprocess.Popen] = []
    monkeypatch.setattr(subprocess, "Popen", reporting_child)
    started = time.monotonic()
    try:
        sr.await_build(str(tmp_path), ["registered", "projects"], {}, started + 20)
        assert time.monotonic() - started < 10
    finally:
        for child in reporting:
            child.kill()
            child.wait()


def test_a_lock_released_between_the_take_and_the_owner_read_is_taken_again(
    tmp_path, popen, monkeypatch
):
    """The refresher of a TAB's last build lets the lock go just after the TAB found it held:
    the TAB claims it and starts the build, instead of giving up on an ownerless lock."""
    workspace = str(tmp_path)
    lock = sr.workspace_lock(workspace)
    put_owner(lock, HOST, os.getpid())
    owner = lock.owner()
    assert owner is not None
    real_owner = sr.DirLock.owner
    reads: list[int] = []

    def released_on_first_read(self):
        if not reads:
            reads.append(1)
            assert lock.release(owner.generation)  # the holder lets it go, just now
            return None
        return real_owner(self)

    monkeypatch.setattr(sr.DirLock, "owner", released_on_first_read)
    sr.await_build(workspace, ["registered"], {}, time.monotonic() + 5)

    assert len(popen) == 1, "the TAB took the free lock and started the build"
    assert sr.pending(workspace, store_name()) == []


def test_a_tab_finding_another_installations_refresher_returns_at_once(tmp_path, popen):
    workspace = str(tmp_path)
    lock = sr.workspace_lock(workspace)
    put_owner(lock, HOST, os.getpid())
    owner_file = Path(lock.path) / "owner"
    held = json.loads(owner_file.read_text())
    owner_file.write_text(json.dumps({**held, "schema": OTHER}))

    started = time.monotonic()
    sr.await_build(workspace, ["registered"], {}, started + 5)

    assert time.monotonic() - started < 1
    assert popen == []
    assert sr.pending(workspace, store_name()) == ["registered"]


def test_a_wanted_id_in_its_cooldown_is_not_waited_for(tmp_path):
    """Another refresher holds the lock: the wait polls the reader's check over the ids it can
    build, so a wanted id in its cooldown (never built now) does not hold the TAB to its deadline.
    """
    workspace = str(tmp_path)
    directory = Path(schema_dir(workspace))
    directory.mkdir(parents=True)
    Path(failure_path(str(directory), "labs_hosts")).write_text(
        json.dumps({"reason": "failed: boom", "at": time.time()})
    )
    Path(record_path(str(directory), "registered")).write_text("{}")
    asked: list[list[str]] = []

    def ready(ids=("registered", "labs_hosts")) -> bool:  # the reader's check: no wanted id missing
        asked.append(list(ids))
        return all(Path(record_path(str(directory), i)).exists() for i in ids)

    held = sr.workspace_lock(workspace)
    generation = held.claim(os.getpid())  # a refresher of this schema holds it
    assert generation is not None
    begun = time.monotonic()
    try:
        sr.await_build(workspace, ["registered", "labs_hosts"], {}, begun + 5, ready=ready)
    finally:
        held.release(generation)
    assert time.monotonic() - begun < 2, "answered at once, not at the deadline"
    assert asked == [["registered"]]


# --- a lock that is not what its holder left: links, resumed holders, three parties ---


def _lock_of(kind: str, root: Path) -> sr.DirLock:
    """The workspace lock, or a record's publication lock, under *root*."""
    if kind == "workspace":
        return sr.workspace_lock(str(root))
    directory = Path(schema_dir(str(root)))
    directory.mkdir(parents=True, exist_ok=True)
    return sr.publication_lock(str(directory), "registered")


def _outside(tmp_path: Path) -> Path:
    """A directory outside every lock, holding files a lock's cleanup must never touch."""
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "keep").write_text("mine")
    (target / "owner").write_text("{}")
    return target


@pytest.mark.parametrize("kind", ["workspace", "publication"])
def test_a_symlinked_lock_is_recovered_without_touching_its_target(tmp_path, kind):
    lock = _lock_of(kind, tmp_path / "ws")
    target = _outside(tmp_path)
    Path(lock.path).parent.mkdir(parents=True, exist_ok=True)
    Path(lock.path).symlink_to(target)

    assert lock.take_over(NOW) is None  # first seen now
    generation = lock.take_over(NOW + lock.stale_seconds + 1)

    assert sorted(p.name for p in target.iterdir()) == ["keep", "owner"]
    assert (target / "keep").read_text() == "mine"
    assert generation is not None
    assert not Path(lock.path).is_symlink()
    assert lock.still_mine(generation)


@pytest.mark.parametrize("kind", ["workspace", "publication"])
def test_a_link_swapped_in_before_the_cleanup_is_never_followed(
    tmp_path, kind, dead_pid, monkeypatch
):
    lock = _lock_of(kind, tmp_path / "ws")
    target = _outside(tmp_path)
    put_owner(lock, HOST, dead_pid)
    rename = os.rename

    def swapped(src, dst, *args, **kwargs):
        rename(src, dst, *args, **kwargs)
        tombstone = Path(dst)
        if src == lock.path and ".tomb-" in tombstone.name and tombstone.is_dir():
            (tombstone / "owner").unlink()
            tombstone.rmdir()
            tombstone.symlink_to(target)  # someone put a link where the tombstone was

    monkeypatch.setattr(os, "rename", swapped)
    lock.take_over(NOW)
    monkeypatch.setattr(os, "rename", rename)

    assert sorted(p.name for p in target.iterdir()) == ["keep", "owner"]


def _remove_by_hand(lock: sr.DirLock) -> None:
    """Remove *lock*'s directory and its files, as its holder's release or a takeover would."""
    for entry in Path(lock.path).iterdir():
        entry.unlink()
    Path(lock.path).rmdir()


def test_a_holder_resumed_after_a_takeover_never_writes_over_the_new_owner(
    tmp_path, lock, monkeypatch
):
    """G read its owner to beat, then stalled; H took the lock over; G's write lands nowhere."""
    generation = lock.claim(os.getpid())
    assert generation is not None
    write = sr.write_then_rename
    stalled: list[str] = []

    def taken_over_meanwhile(path, data, **kwargs):
        if not stalled:
            stalled.append(path)
            _remove_by_hand(lock)
            put_owner(lock, "other", 1, generation="H")
        return write(path, data, **kwargs)

    monkeypatch.setattr(sr, "write_then_rename", taken_over_meanwhile)
    assert not lock.beat(generation)
    assert not lock.hand_to(generation, 12345)

    assert stalled
    assert lock.still_mine("H")


def test_a_lock_released_and_claimed_after_the_takers_last_look_is_left_to_its_new_holder(
    tmp_path, lock, dead_pid, monkeypatch
):
    """T judged G stale; G let it go and H claimed the name before T renamed it: H keeps it."""
    put_owner(lock, "other", dead_pid, generation="G")
    assert lock.take_over(NOW) is None
    rename = os.rename
    raced: list[str] = []

    def released_and_claimed(src, dst, *args, **kwargs):
        if src == lock.path and not raced:
            raced.append(src)
            _remove_by_hand(lock)  # G releases
            put_owner(lock, "third", 2, generation="H")  # H claims the freed name
        return rename(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "rename", released_and_claimed)
    won = lock.take_over(NOW + 121)
    monkeypatch.setattr(os, "rename", rename)

    assert raced
    assert won is None
    assert lock.still_mine("H")


def test_a_lock_made_again_on_a_reused_inode_is_a_new_lock(tmp_path, lock, monkeypatch):
    """An ownerless lock is told from the next by more than its inode, which a filesystem reuses."""
    made = Path(lock.path)
    made.mkdir(parents=True)
    assert not lock.is_stale(NOW, HOST)
    first = made.stat()
    made.rmdir()
    made.mkdir()
    real_stat, real_lstat = os.stat, os.lstat

    def same_inode(path, *args, **kwargs):
        st = (real_lstat if path == lock.path else real_stat)(path, *args, **kwargs)
        if path != lock.path:
            return st
        fields = list(st)
        fields[1] = first.st_ino
        return os.stat_result((*fields,), {"st_ctime_ns": st.st_ctime_ns + 1})

    monkeypatch.setattr(os, "stat", same_inode)
    monkeypatch.setattr(os, "lstat", same_inode)

    assert not lock.is_stale(NOW + 121, HOST)


def test_every_beat_names_the_beating_process(lock, dead_pid):
    """The TAB's hand-off and the child's first beat may interleave: the beat names the child."""
    generation = lock.claim(dead_pid)  # the TAB, which has since exited
    assert generation is not None

    assert lock.beat(generation)

    owner = lock.owner()
    assert owner is not None
    assert owner.pid == os.getpid()
    assert not lock.is_stale(NOW, HOST)


def test_a_holder_that_lets_go_before_a_tabs_request_never_leaves_it_waiting(
    tmp_path, popen, monkeypatch
):
    """The holder releases after the TAB found the lock held, before its request was filed.

    The holder's last look at the requests found none, so it exits; the TAB
    looks at the lock once more after filing, finds it free and starts the
    refresher itself, instead of waiting its deadline out on a request no one
    will drain.
    """
    workspace = str(tmp_path)
    lock = sr.workspace_lock(workspace)
    held = lock.claim(os.getpid())
    assert held is not None
    monkeypatch.setattr(sr, "_readiness", None)  # no refresher of this process's
    real_owner = sr.DirLock.owner
    released: list[object] = []

    def released_after_the_look(self):
        owner = real_owner(self)
        if not released:
            released.append(sr.release_unless_requested(lock, held, workspace))
        return owner

    monkeypatch.setattr(sr.DirLock, "owner", released_after_the_look)
    sr.await_build(workspace, ["registered"], {}, time.monotonic() + 5, ready=lambda _ids: False)

    assert released == [None], "the holder found no request and let the lock go"
    (child,) = popen
    assert child.env[sr.REFRESH_IDS_ENV_VAR] == "registered"


def test_a_waiting_tab_builds_what_it_waits_for_when_the_lock_is_let_go(
    tmp_path, popen, monkeypatch
):
    """The lock is free and the id not built: the TAB starts the refresher, never answers without.

    A holder that lets go looks at the requests once more a moment later (#2448); a TAB that
    looks in between must not take the free lock for the end of the build.
    """
    workspace = str(tmp_path)
    lock = sr.workspace_lock(workspace)
    held = lock.claim(os.getpid())
    assert held is not None
    monkeypatch.setattr(sr, "_readiness", None)

    def let_go(_ids) -> bool:
        lock.release(held)
        return False

    assert sr.await_build(workspace, ["registered"], {}, time.monotonic() + 30, ready=let_go)

    (child,) = popen
    assert child.env[sr.REFRESH_IDS_ENV_VAR] == "registered"


def test_a_waiting_tab_waits_on_when_the_holder_takes_the_lock_back(tmp_path, popen, monkeypatch):
    """The holder is back before the TAB takes the lock: the wait goes on until it has built."""
    workspace = str(tmp_path)
    lock = sr.workspace_lock(workspace)
    held = lock.claim(os.getpid())
    assert held is not None
    monkeypatch.setattr(sr, "_readiness", None)
    real_take = sr.take
    back: list[object] = []

    def take_after_the_holder(taken_lock, now):
        if lock.owner() is None:
            back.append(lock.claim(os.getpid()))
        return real_take(taken_lock, now)

    monkeypatch.setattr(sr, "take", take_after_the_holder)

    def built_once_it_is_back(_ids) -> bool:
        lock.release(held)
        return bool(back)

    ready = built_once_it_is_back
    assert not sr.await_build(workspace, ["registered"], {}, time.monotonic() + 30, ready=ready)

    assert len(back) == 1
    assert popen == []


def test_a_tab_that_sees_its_holder_taking_the_lock_back_waits_for_it(tmp_path, popen, monkeypatch):
    """The lock was held, and is now made again with its owner not yet written: no end of the build.

    Seen right after the TAB filed its request, before its wait began.
    """
    workspace = str(tmp_path)
    lock = sr.workspace_lock(workspace)
    held = lock.claim(os.getpid())
    assert held is not None
    monkeypatch.setattr(sr, "_readiness", None)
    real_request = sr.request

    def filed_while_the_holder_takes_it_back(workspace_dir, store, ids):
        real_request(workspace_dir, store, ids)
        lock.release(held)
        Path(lock.path).mkdir()  # claimed again, its owner not yet written

    monkeypatch.setattr(sr, "request", filed_while_the_holder_takes_it_back)
    asked: list[int] = []

    def ready(_ids) -> bool:
        asked.append(1)
        return len(asked) > 2

    assert not sr.await_build(workspace, ["registered"], {}, time.monotonic() + 30, ready=ready)

    assert len(asked) > 2, "it waited"
    assert popen == []


def test_a_tab_that_takes_a_free_lock_builds_neither_the_built_nor_the_failed(
    tmp_path, popen, monkeypatch
):
    """The last holder built one of the two ids and failed the other: nothing is left to build."""
    workspace = str(tmp_path)
    lock = sr.workspace_lock(workspace)
    held = lock.claim(os.getpid())
    assert held is not None
    monkeypatch.setattr(sr, "_readiness", None)
    ended: list[int] = []
    monkeypatch.setattr(
        sr, "in_cooldown", lambda _dir, sub_id, _now: bool(ended) and sub_id == "labs_hosts"
    )
    monkeypatch.setattr(sr, "_still_due", lambda _dir, ids, _now, _read_at=None: [])

    def ready(ids) -> bool:
        sr.take_requests(workspace, sr.store_name())  # the holder's, before it let go
        lock.release(held)
        ended.append(1)
        return ids == ["registered"]

    ids = ["registered", "labs_hosts"]
    assert not sr.await_build(workspace, ids, {}, time.monotonic() + 30, ready=ready)

    assert popen == []
    assert lock.owner() is None


def test_a_tab_that_cannot_open_its_pipe_leaves_no_claim(tmp_path, popen, monkeypatch):
    """No descriptor is left for the readiness pipe: the lock is free for the next TAB."""
    workspace = str(tmp_path)

    def no_pipe():
        raise OSError(24, "Too many open files")

    monkeypatch.setattr(os, "pipe", no_pipe)
    assert not sr.await_build(workspace, ["registered"], {}, time.monotonic() + 5)

    assert sr.workspace_lock(workspace).owner() is None
    assert popen == []


def test_what_was_built_just_before_the_lock_was_let_go_is_not_built_again(tmp_path, popen):
    """Published after the TAB's look at the records, before its look at the lock."""
    workspace = str(tmp_path)
    lock = sr.workspace_lock(workspace)
    held = lock.claim(os.getpid())
    assert held is not None
    asked: list[int] = []

    def built_and_let_go(_ids) -> bool:
        asked.append(1)
        lock.release(held)
        return len(asked) > 1

    ready = built_and_let_go
    assert not sr.await_build(workspace, ["registered"], {}, time.monotonic() + 30, ready=ready)

    assert popen == []
    assert lock.owner() is None


def test_queue_starts_the_refresher_for_a_request_filed_under_its_claim(
    tmp_path, popen, monkeypatch
):
    """Nothing it came for is still due, but a TAB filed its request and may be waiting on it."""
    workspace = str(tmp_path)

    def none_left(workspace_dir, _ids, _now, _read_at=None):
        sr.request(workspace_dir, sr.store_name(), ["registered"])
        return []

    monkeypatch.setattr(sr, "_still_due", none_left)
    assert sr.queue(workspace, ["projects"], {}, time.time())

    (child,) = popen
    assert child.env[sr.REFRESH_IDS_ENV_VAR] == "registered"


def test_a_waiting_tab_stops_when_the_lock_is_let_go(tmp_path, popen):
    """A TAB that may start no refresher has no one to wait for once the holder exits."""
    workspace = str(tmp_path)
    lock = sr.workspace_lock(workspace)
    held = lock.claim(os.getpid())
    assert held is not None
    asked: list[int] = []

    def never_ready(_ids) -> bool:
        asked.append(1)
        lock.release(held)
        return False

    sr.await_build(
        workspace, ["registered"], {}, time.monotonic() + 30, spawn=False, ready=never_ready
    )

    assert len(asked) <= 2


def test_a_child_is_given_its_python_path_absolute(tmp_path, monkeypatch):
    """The refresher runs in the workspace home: a relative entry is the TAB directory's."""
    monkeypatch.chdir(tmp_path)
    env = sr.spawn_environ({"PYTHONPATH": os.pathsep.join(["libs", "/abs/lib", ""])})

    assert env["PYTHONPATH"].split(os.pathsep) == [
        str(tmp_path / "libs"),
        "/abs/lib",
        f"{tmp_path}{os.sep}",
    ]


@pytest.mark.parametrize("second", ["queue", "await_build"])
def test_one_tab_starts_one_refresher_even_when_the_lock_comes_free(tmp_path, popen, second):
    """The first refresher let go before the hand-over's (or the queue's) look: the second
    look files a request for the next refresher instead of starting another process."""
    workspace = str(tmp_path)
    assert sr.queue(workspace, ["registered"], {}, NOW)
    owner = sr.workspace_lock(workspace).owner()
    assert owner is not None
    assert sr.workspace_lock(workspace).release(owner.generation)

    if second == "queue":
        assert not sr.queue(workspace, ["projects"], {}, NOW)
    else:
        sr.await_build(workspace, ["projects"], {}, time.monotonic())

    assert len(popen) == 1
    assert sr.pending(workspace, store_name()) == ["projects"]
