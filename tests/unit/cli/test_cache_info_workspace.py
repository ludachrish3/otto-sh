"""``otto cache info``'s closing block: what completion offers HERE, and what it dropped.

The read side of completion's outlet (``otto.labs.drops``). Driven through
``cache_app`` with ``CliRunner`` like the rest of ``test_cache_cli.py``, but
against a REAL parsed project under ``OTTOPATH`` — the block runs
discovery, reads the workspace's ``labs_hosts`` sub-cache record and
describes the inventory as completion resolves it, so a stand-in would test
nothing.
"""

import json
import re
import time
from pathlib import Path
from types import SimpleNamespace

from typer.testing import CliRunner

import otto.config.completion_cache as cc
import otto.config.project as config_project
from otto.inventory.config import BuiltBinding
from tests._fixtures.labdata import write_lab_json
from tests._fixtures.project_scaffold import make_project
from tests._fixtures.subcache_records import write_fake_record

runner = CliRunner()

_CREDS = [{"login": "u", "password": "p"}]

SETTINGS = """\
[[lab.sources]]
name = "local"
backend = "json"
paths = ["lab", "hosts.json"]

[inventory]
backend = "json"
path = "inventory.json"
supplies = ["ip"]
"""


SETTINGS_BROKEN = """\
[[lab.sources]]
name = "local"
backend = "json"
paths = ["lab", "hosts.json"]

[inventory]
backend = "json"
"""


def _workspace(tmp_path, monkeypatch, *, references: list[str], settings: str = SETTINGS):
    """A parsed project whose ``hosts.json`` supplement references *references*."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("OTTO_HOME", str(home))
    project = make_project(tmp_path / "invsut", name="invsut", extra=settings)
    (project / "inventory.json").write_text(json.dumps({"dut-1": {"ip": "10.0.0.1"}}))
    write_lab_json(
        project / "lab" / "lab.json",
        [{"ip": "10.0.0.9", "element": "plain", "creds": _CREDS, "labs": ["site"]}],
        declare_labs=True,
    )
    write_lab_json(
        project / "hosts.json",
        [
            {"inventory": key, "element": f"dut{i}", "creds": _CREDS, "labs": ["site"]}
            for i, key in enumerate(references, start=1)
        ],
        declare_labs=False,
    )
    monkeypatch.setenv("OTTOPATH", str(project))
    return project


def _write_labs_hosts(
    payload: "dict", *, built_at: "float | None" = None, ttl_seconds: int = 86400
) -> None:
    """Write this workspace's ``labs_hosts`` record carrying *payload*."""
    directory = cc.subcache_dir()
    assert directory is not None
    stamp = time.time() if built_at is None else built_at
    write_fake_record(
        str(directory),
        "labs_hosts",
        payload,
        built_at=stamp,
        checked_at=stamp,
        ttl_seconds=ttl_seconds,
    )


def _seed_cache() -> None:
    """Write the ``labs_hosts`` record's hosts as its builder does, from the real collectors."""
    from otto.config.project import discover

    projects = discover().projects
    assert projects, "discovery found no project under OTTOPATH"
    _write_labs_hosts(
        {
            "hosts": cc.collect_host_ids(projects),
            "host_drops": cc.collect_host_drops(projects),
        }
    )


def test_info_explains_the_workspace_hosts_and_what_was_dropped(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app

    project = _workspace(tmp_path, monkeypatch, references=["dut-1", "ghost"])
    _seed_cache()

    result = runner.invoke(cache_app, ["info"])

    assert result.exit_code == 0, result.output
    out = result.output
    assert "this workspace:" in out
    assert "  labs_hosts: present, " in out
    assert "due (" not in out
    assert "inventory: json:" in out
    assert "BROKEN" not in out
    assert (
        f"lab files (invsut/local): {project / 'lab' / 'lab.json'}, {project / 'hosts.json'}" in out
    )
    assert "hosts offered: 3 — dut1 local plain" in out  # `local` is the builtin host
    assert "dropped: 1 — not offered, and why:" in out
    assert f"[invsut] {project / 'hosts.json'}: element 'dut2' hosts[0]: " in out
    assert "ghost" in out


def test_info_says_a_deadline_answer_is_served_on_the_short_ttl(tmp_path, monkeypatch):
    """A host source past its deadline: the record is fresh, and kept only briefly (#744).

    The line says when the incomplete answer is rebuilt, from the TTL the
    builder stored, never a second guess.
    """
    from otto.cli.cache import cache_app

    _workspace(tmp_path, monkeypatch, references=["dut-1"])
    deadline = {"project": "invsut", "where": "w", "reason": "did not answer", "timed_out": True}
    _write_labs_hosts({"hosts": ["local"], "host_drops": [deadline]}, ttl_seconds=300)

    result = runner.invoke(cache_app, ["info"])

    assert result.exit_code == 0, result.output
    out = result.output
    assert "  labs_hosts: present, " in out
    assert "due (" not in out
    assert "[invsut] w: did not answer" in out
    assert "a deadline: this answer is rebuilt after 5m, behind the next TAB that reads it" in out


def test_info_says_a_due_record_is_served_and_checked_behind_the_next_tab(tmp_path, monkeypatch):
    """Past its TTL the record is still what a TAB is served; the drop it records still shows."""
    from otto.cli.cache import cache_app

    _workspace(tmp_path, monkeypatch, references=["dut-1"])
    deadline = {"project": "invsut", "where": "w", "reason": "did not answer", "timed_out": True}
    _write_labs_hosts({"hosts": ["local"], "host_drops": [deadline]}, built_at=0, ttl_seconds=300)

    result = runner.invoke(cache_app, ["info"])

    assert result.exit_code == 0, result.output
    out = result.output
    assert re.search(
        r"  labs_hosts: present, .+; due \(expired\): the next TAB that reads it has it checked",
        out,
    )
    assert "[invsut] w: did not answer" in out


def test_info_says_none_dropped_when_every_entry_built(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app

    _workspace(tmp_path, monkeypatch, references=["dut-1"])
    _seed_cache()

    result = runner.invoke(cache_app, ["info"])

    assert result.exit_code == 0, result.output
    assert "hosts offered: 3 — dut1 local plain" in result.output
    assert "dropped: none" in result.output


def test_info_reports_a_missing_entry_without_guessing_hosts(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app

    _workspace(tmp_path, monkeypatch, references=["dut-1"])

    result = runner.invoke(cache_app, ["info"])

    assert result.exit_code == 0, result.output
    assert "no cached workspaces" in result.output
    assert "  labs_hosts: missing; the next TAB that reads it builds it" in result.output
    assert "hosts offered: unknown — no entry to read" in result.output
    assert "dropped" not in result.output


def test_info_with_a_broken_inventory_says_no_host_completes(tmp_path, monkeypatch):
    """A BROKEN inventory is named, with what it costs: no host completes until it is fixed."""
    from otto.cli.cache import cache_app

    _workspace(tmp_path, monkeypatch, references=["dut-1"], settings=SETTINGS_BROKEN)

    result = runner.invoke(cache_app, ["info"])

    assert result.exit_code == 0, result.output
    out = result.output
    assert "inventory: BROKEN" in out
    assert "parse failed: path: Field required" in out
    assert "(no host completes until it is fixed)" in out
    assert "hosts offered: unknown — no entry to read" in out


def test_info_with_an_unfingerprinted_inventory_says_its_hosts_live_briefly(tmp_path, monkeypatch):
    """No fingerprint, so no input moves when it does: its hosts last the live TTL (5m)."""
    from otto.cli.cache import cache_app

    _workspace(tmp_path, monkeypatch, references=["dut-1"])
    unfingerprinted = SimpleNamespace(label="probe:live", fingerprint=lambda: None)
    monkeypatch.setattr(
        "otto.inventory.config.build_binding_from_declarations",
        lambda *, declarations, user_settings, user_settings_file=None, protected=None: (
            BuiltBinding(compiled=None, creds=None, inventory=unfingerprinted)
        ),
    )

    result = runner.invoke(cache_app, ["info"])

    assert result.exit_code == 0, result.output
    out = result.output
    assert (
        "inventory: probe:live — cannot report freshness, so completion rebuilds its hosts "
        "after 5m" in out
    )


def test_info_stays_home_wide_without_a_workspace(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("OTTO_HOME", str(home))
    monkeypatch.delenv("OTTOPATH", raising=False)

    result = runner.invoke(cache_app, ["info"])

    assert result.exit_code == 0, result.output
    assert "this workspace" not in result.output


def test_info_names_the_sub_caches_a_tab_reads(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app
    from tests._fixtures.subcache_records import build_subcaches

    _workspace(tmp_path, monkeypatch, references=["dut-1"])
    out = runner.invoke(cache_app, ["info"]).output
    assert "  builtin: missing; the next TAB that reads it builds it" in out
    built = build_subcaches(config_project.discover().projects)
    out = runner.invoke(cache_app, ["info"]).output
    for sub_id in built:
        assert f"  {sub_id}: present, " in out


def _tests_workspace(tmp_path, monkeypatch):
    """A project with one test file, under its own home."""
    from otto import bootstrap as bs

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("OTTO_HOME", str(home))
    project = make_project(
        tmp_path / "tsut",
        name="tsut",
        tests=["tests"],
        files={"tests/test_a.py": "def test_a():\n    pass\n"},
    )
    monkeypatch.setenv("OTTOPATH", str(project))
    bs.invalidate()
    return project, config_project.discover().projects


def _write_table(project_obj) -> None:
    """The table a whole-tree collection of the project writes.

    ``test_a`` in ``tests/test_a.py``.
    """
    from otto.config import collected_tests as ct

    tests = project_obj.root / "tests"
    st = (tests / "test_a.py").stat()
    record = ct.FileRecord(
        stat=[st.st_mtime_ns, st.st_size], tests=[ct.RecordedTest(classes=[], name="test_a")]
    )
    dst = tests.stat()
    table = ct.updated_table(
        project_obj,
        None,
        ct.classify(project_obj, None),
        {str(tests / "test_a.py"): record},
        registered_markers=["slow"],
        whole_tree=True,
        dirs={str(tests): [dst.st_mtime_ns, dst.st_size]},
    )
    ct.write_tables([table])


def test_info_names_a_test_table_among_the_sub_caches(tmp_path, monkeypatch):
    from otto import subcache
    from otto.cli.cache import cache_app

    _project, [project_obj] = _tests_workspace(tmp_path, monkeypatch)
    _write_table(project_obj)
    out = runner.invoke(cache_app, ["info"]).output
    assert subcache.table_id(str(project_obj.root)) in out


def test_info_reports_what_the_docker_cache_still_vouches_for(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app
    from otto.config.project import discover

    _workspace(tmp_path, monkeypatch, references=["dut-1"])
    _seed_cache()
    projects = discover().projects
    cc.record_docker_images(projects, "test3", refs=["a:1"], ids=["i"])
    cc.record_docker_containers(projects, "alt2", names=["c"], ids=["x"])
    result = runner.invoke(cache_app, ["info"])
    assert result.exit_code == 0, result.output
    assert "  docker observed: images on test3; containers on alt2" in result.output


def test_info_says_nothing_observed_on_a_cold_docker_cache(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app

    _workspace(tmp_path, monkeypatch, references=["dut-1"])
    _seed_cache()
    result = runner.invoke(cache_app, ["info"])
    assert result.exit_code == 0, result.output
    assert "  docker observed: nothing observed" in result.output


def test_info_drops_an_expired_sub_entry_and_lists_hosts_sorted(tmp_path, monkeypatch):
    """Containers last 15 minutes and images a day: sixteen minutes on, only the images stand."""
    from otto.cli.cache import cache_app
    from otto.config.project import discover

    _workspace(tmp_path, monkeypatch, references=["dut-1"])
    _seed_cache()
    projects = discover().projects
    cc.record_docker_images(projects, "zulu", refs=["a:1"], ids=["i"])
    cc.record_docker_images(projects, "alpha", refs=["b:1"], ids=["j"])
    cc.record_docker_containers(projects, "zulu", names=["c"], ids=["x"])
    cc.record_docker_containers(projects, "mike", names=["d"], ids=["y"])
    before = runner.invoke(cache_app, ["info"]).output
    assert "  docker observed: images on alpha, zulu; containers on mike, zulu" in before

    later = cc.time.time() + 16 * 60
    monkeypatch.setattr("otto.config.completion_cache.time.time", lambda: later)
    result = runner.invoke(cache_app, ["info"])

    assert result.exit_code == 0, result.output
    assert "  docker observed: images on alpha, zulu\n" in result.output
    assert "mike" not in result.output


# ── one line per sub-cache, and whether the refresher runs ────────────────────


def _frozen_now(monkeypatch) -> float:
    """Stop the clock ``otto cache info`` reads, so the ages it prints are exact."""
    now = time.time()
    monkeypatch.setattr("otto.cli.cache.time.time", lambda: now)
    return now


def test_info_shows_each_subcache_with_its_age_ttl_check_reason_and_build(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app

    _workspace(tmp_path, monkeypatch, references=["dut-1"])
    now = _frozen_now(monkeypatch)
    directory = cc.subcache_dir()
    assert directory is not None
    write_fake_record(
        str(directory),
        "registered",
        {},
        built_at=now - 180,
        checked_at=now - 10,
        build_seconds=1.2,
        reason="settings.toml changed",
        reason_at=now - 120,
        inputs=[["a", 1, 2], ["b", 3, 4]],
    )
    write_fake_record(str(directory), "builtin", {}, built_at=now - 600, checked_at=now - 600)

    out = runner.invoke(cache_app, ["info"]).output

    assert (
        "  registered: present, 3m old, ttl 1d, checked 10s ago, "
        "last stale: settings.toml changed 2m ago, built in 1.2s, 2 inputs tracked\n" in out
    )
    assert (
        "  builtin: present, 10m old, ttl 1d, checked 10m ago, built in 0.0s, 0 inputs tracked; "
        "due (check window lapsed): the next TAB that reads it has it checked\n" in out
    )
    assert "  projects: missing; the next TAB that reads it builds it\n" in out
    assert "  refresher: not running\n" in out
    # Every fixed sub-cache has its line, in build order.
    from otto.subcache import SPECS

    ids = [line.split(":")[0].strip() for line in out.splitlines() if line.startswith("  ")]
    assert [i for i in ids if i in {s.id for s in SPECS}] == [s.id for s in SPECS]


def test_info_shows_a_failed_build_that_left_no_record(tmp_path, monkeypatch):
    """A first build that failed left no record, only its failure: the line still says why."""
    from otto.cli.cache import cache_app
    from otto.config.subcache_store import record_failure

    _workspace(tmp_path, monkeypatch, references=["dut-1"])
    now = _frozen_now(monkeypatch)
    directory = cc.subcache_dir()
    assert directory is not None
    record_failure(directory, "projects", "failed: boom", now - 30, previous=None)

    out = runner.invoke(cache_app, ["info"]).output

    assert (
        "  projects: missing; the next TAB that reads it builds it; "
        "last build failed 30s ago: failed: boom\n" in out
    )


def test_info_reads_records_and_stats_no_input(tmp_path, monkeypatch):
    """The sub-cache lines come from the records and their sidecars: no input is statted."""
    import os

    from otto.cli.cache import cache_app

    _workspace(tmp_path, monkeypatch, references=["dut-1"])
    tracked = tmp_path / "tracked-input.py"
    tracked.write_text("x = 1\n")
    st = tracked.stat()
    directory = cc.subcache_dir()
    assert directory is not None
    stamp = time.time() - 3600
    for sub_id in ("builtin", "registered", "projects"):
        write_fake_record(
            str(directory),
            sub_id,
            {},
            built_at=stamp,
            checked_at=stamp,
            inputs=[[str(tracked), st.st_mtime_ns, st.st_size]],
        )
    statted: list[str] = []
    real_stat, real_lstat = os.stat, os.lstat

    def stat(path, *args, **kwargs):
        statted.append(os.fsdecode(path) if not isinstance(path, int) else "")
        return real_stat(path, *args, **kwargs)

    def lstat(path, *args, **kwargs):
        statted.append(os.fsdecode(path))
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)
    monkeypatch.setattr(os, "lstat", lstat)
    result = runner.invoke(cache_app, ["info"])

    assert result.exit_code == 0, result.output
    assert "  builtin: present, 1h old" in result.output
    assert "1 inputs tracked" in result.output
    assert str(tracked) not in statted


def test_info_says_when_a_rebuild_is_running(tmp_path, monkeypatch):
    import os

    from otto import subcache_refresh as sr
    from otto.cli.cache import cache_app

    _workspace(tmp_path, monkeypatch, references=["dut-1"])
    workspace = cc.workspace_cache_home()
    assert workspace is not None
    lock = sr.workspace_lock(str(workspace))
    generation = lock.claim(os.getpid())
    assert generation is not None
    assert lock.beat(generation)
    beat_at = Path(sr._owner_path(lock.path)).stat().st_mtime  # the heartbeat: the owner's mtime
    monkeypatch.setattr("otto.cli.cache.time.time", lambda: beat_at + 42)

    out = runner.invoke(cache_app, ["info"]).output

    assert (
        f"  refresher: running (pid {os.getpid()} on {sr.this_host()}, 1 build(s) started, "
        "last beat 42s ago)\n" in out
    )

    lock.release(generation)
    assert "  refresher: not running" in runner.invoke(cache_app, ["info"]).output


def test_info_says_the_sub_caches_are_off_when_the_cache_is(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app
    from tests._fixtures.user_settings import set_cache_enabled

    _workspace(tmp_path, monkeypatch, references=["dut-1"])
    set_cache_enabled(False)

    out = runner.invoke(cache_app, ["info"]).output

    assert "  sub-caches: off; completion runs live" in out
    assert "refresher:" not in out


def test_info_says_which_missing_sub_caches_no_tab_builds(tmp_path, monkeypatch):
    """The registry decides each missing line: built for a TAB, only by commands, or gated off."""
    from otto.cli.cache import cache_app

    _workspace(tmp_path, monkeypatch, references=["dut-1"])
    now = _frozen_now(monkeypatch)
    directory = cc.subcache_dir()
    assert directory is not None
    write_fake_record(
        str(directory), "registered", {"holders_source": False}, built_at=now, checked_at=now
    )

    out = runner.invoke(cache_app, ["info"]).output

    assert "  tunnels: missing; only the commands that observe it write it\n" in out
    assert "  docker_observed: missing; only the commands that observe it write it\n" in out
    assert "  holders: missing; not built while nothing supplies it (holders_source)\n" in out
    assert "  labs_hosts: missing; the next TAB that reads it builds it\n" in out

    write_fake_record(
        str(directory), "registered", {"holders_source": True}, built_at=now, checked_at=now
    )
    out = runner.invoke(cache_app, ["info"]).output
    assert "  holders: missing; the next TAB that reads it builds it\n" in out


def test_info_never_promises_a_tab_acts_on_a_due_or_unreadable_record_no_tab_builds(
    tmp_path, monkeypatch
):
    """A due or unreadable record is worded from the registry too, as a missing one is.

    ``tunnels`` past its 2-minute TTL is due, but no TAB queues it; a gated-off
    ``holders`` is never read; an unreadable ``docker_observed`` waits for its
    command. Only a sub-cache a TAB builds is promised a TAB's check.
    """
    from otto.cli.cache import cache_app

    _workspace(tmp_path, monkeypatch, references=["dut-1"])
    now = _frozen_now(monkeypatch)
    directory = cc.subcache_dir()
    assert directory is not None
    old = now - 3 * 60
    write_fake_record(
        str(directory), "registered", {"holders_source": False}, built_at=now, checked_at=now
    )
    write_fake_record(str(directory), "tunnels", {}, built_at=old, checked_at=old, ttl_seconds=120)
    write_fake_record(str(directory), "holders", {}, built_at=old, checked_at=old, ttl_seconds=120)
    write_fake_record(
        str(directory), "labs_hosts", {}, built_at=old, checked_at=old, ttl_seconds=120
    )
    (directory / "docker_observed.json").write_text("{not json")

    lines = {
        line.strip().split(":", 1)[0]: line.strip()
        for line in runner.invoke(cache_app, ["info"]).output.splitlines()
        if line.startswith("  ")
    }

    assert "the next TAB" not in lines["tunnels"], lines["tunnels"]
    assert lines["tunnels"].endswith(": only the commands that observe it rewrite it")
    assert lines["holders"].endswith(": not built while nothing supplies it (holders_source)")
    assert lines["docker_observed"] == (
        "docker_observed: unreadable; only the commands that observe it rewrite it"
    )
    assert lines["labs_hosts"].endswith(": the next TAB that reads it has it checked")


def test_info_names_this_installations_records_directory(tmp_path, monkeypatch):
    """Which ``completion/<store>`` this otto reads, and the version and location that name it."""
    from otto.cli.cache import cache_app
    from otto.home_root import INSTALL_DIR, OTTO_VERSION, store_name

    _workspace(tmp_path, monkeypatch, references=["dut-1"])
    out = runner.invoke(cache_app, ["info"]).output

    assert f"  records: completion/{store_name()} (otto {OTTO_VERSION} at {INSTALL_DIR})\n" in out
