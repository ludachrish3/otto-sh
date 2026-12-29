"""A TAB answers from the sub-caches its words need: stale ones served and queued, missing ones
built within a bounded wait, and nothing started while every record is inside its window.

Most cases run the shim in this process (``answer_or_reason``, or ``answer_from`` over a
:class:`~otto.subcache.NamesView` to see what it opened) against sub-caches the real
refresher built; the ones about what a whole TAB imports or stats run it as bash does
(``tests/_fixtures/recorded_tab.py``).
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from otto import _shim_complete as sc
from otto import subcache, subcache_refresh
from otto.home_root import DISABLED_SENTINEL, store_name, write_cache_disabled
from tests._fixtures.generated_project import generate_project
from tests._fixtures.recorded_tab import record_warm_tab, settle
from tests._fixtures.shim_project import make_shim_project
from tests._fixtures.subcache_records import rewrite_record, warm_subcaches
from tests._fixtures.warm_tab import (
    BUILD_TIMEOUT_SECONDS,
    ENTRY,
    cli_env,
    run_otto,
    shim_answer,
    tab_env,
)

TABLE = "<the project's table>"
"""Stands for the one project's ``tests-<key>`` id in :data:`OPENED`."""

OPENED = [
    ("otto ", {"builtin", "registered"}),
    ("otto -l ", {"builtin", "registered", "labs_hosts"}),
    ("otto host ", {"builtin", "registered", "labs_hosts"}),
    ("otto host dut1 ", {"builtin", "registered", "labs_hosts", "host_views"}),
    # An id with no known class takes the union menu: no class view is read.
    ("otto host no-such-host ", {"builtin", "registered", "labs_hosts"}),
    ("otto -l east host dut1 ", {"builtin", "registered", "labs_hosts", "host_views", "projects"}),
    ("otto run ", {"builtin", "registered"}),
    ("otto docker compose up ", {"builtin", "registered", "docker_decl"}),
    ("otto test T", {"builtin", "registered", "projects", TABLE}),
]
"""Each TAB's words and the sub-caches it opens; a selected lab asks the scope records."""


@pytest.fixture
def shim_ws(tmp_path) -> "dict[str, str]":
    """The shim project's environment, every sub-cache and its test table built and settled."""
    env = cli_env(make_shim_project(tmp_path), tmp_path / "home")
    warm_subcaches(env)
    return env


def _directory(env: "dict[str, str]") -> str:
    return subcache.schema_dir(subcache.locate_workspace_dir(env))


def _record_file(env: "dict[str, str]", sub_id: str) -> Path:
    return Path(subcache.record_path(_directory(env), sub_id))


def _table(env: "dict[str, str]") -> str:
    [root] = subcache.workspace_roots(env)
    return subcache.table_id(root)


def _view_after(env: "dict[str, str]", words: str) -> "subcache.NamesView":
    """The view one in-process answer to *words* read, with every record warm."""
    environ = tab_env(env, words)
    split = sc.split_arg_string(environ["COMP_WORDS"])
    cword = int(environ["COMP_CWORD"])
    frag = split[cword] if cword < len(split) else ""
    now = time.time()
    view = subcache.NamesView(_directory(env), now)
    sc.answer_from(view, split[1:cword], frag, environ, now)
    return view


def _bash_tab(env: "dict[str, str]", words: str) -> "list[str]":
    """The installed shim's answer to *words*, run as bash runs it."""
    done = subprocess.run(
        ENTRY, env=tab_env(env, words), capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.split()


def _host_ids(items: "list[str] | None") -> "set[str]":
    return {"dut1", "dut2", "box"} & set(items or [])


# --- what a TAB opens ----------------------------------------------------------------------


def _record_dirs(env: "dict[str, str]") -> "set[str]":
    completion = Path(subcache.locate_workspace_dir(env)) / "completion"
    return {p.name for p in completion.iterdir() if p.is_dir() and p.name.startswith("v")}


def test_the_shim_and_the_full_cli_name_one_records_directory(shim_ws):
    """The installed shim (stdlib alone) and the full CLI derive one ``completion/<store>``.

    The refresher the full CLI started built the records; the shim, run as
    bash runs it, answers from them and starts no build of its own (a shim
    naming another directory would find nothing there and build it);
    ``otto cache info`` names that same directory.
    """
    assert _record_dirs(shim_ws) == {store_name()}

    assert _host_ids(_bash_tab(shim_ws, "otto host ")) == {"dut1", "dut2", "box"}
    settle(shim_ws)
    assert _record_dirs(shim_ws) == {store_name()}, "the shim read and built nothing elsewhere"

    info = run_otto(shim_ws, "cache", "info")
    assert info.returncode == 0, info.stderr
    assert f"  records: completion/{store_name()}" in info.stdout


@pytest.mark.parametrize(("words", "opened"), OPENED, ids=[w for w, _ in OPENED])
def test_a_tab_opens_only_the_subcaches_its_words_need(shim_ws, words, opened):
    view = _view_after(shim_ws, words)
    want = {_table(shim_ws) if i == TABLE else i for i in opened}
    assert set(view.opened) == want
    assert len(view.opened) == len(set(view.opened)), "a record is read once per TAB"
    assert view.due == {}
    assert view.missing == []


@pytest.mark.parametrize("words", ["otto run ", "otto host ", "otto test T"])
def test_a_tab_opens_no_inputs_sidecar(shim_ws, tmp_path, words):
    """The TAB never stats its inputs, so it never reads them: only records are opened."""
    tab = record_warm_tab(tmp_path, tab_env(shim_ws, words), "warm")
    home = shim_ws["OTTO_HOME"]
    opened = [p for p in tab.opens if p.startswith(home)]
    assert opened, "control: the TAB read its records"
    assert [p for p in opened if p.endswith(subcache.INPUTS_SUFFIX)] == []
    assert all(Path(p).parent == Path(_directory(shim_ws)) for p in opened)


def test_the_host_class_lookup_runs_only_for_a_typed_host_id(shim_ws):
    tree = _view_after(shim_ws, "otto ").tree()
    assert tree is not None
    asked: list[str] = []

    def lookup(host_id: str) -> "str | None":
        asked.append(host_id)
        return None

    sc.resolve(tree, ["run"], lookup)
    sc.resolve(tree, ["host"], lookup)
    assert asked == []
    sc.resolve(tree, ["host", "dut2", "blink"], lookup)
    assert asked == ["dut2"]


def test_the_scope_records_are_read_only_when_something_can_drop(shim_ws):
    assert "projects" not in _view_after(shim_ws, "otto host ").opened
    assert "projects" in _view_after(shim_ws, "otto -E shimsut host ").opened


def test_every_tab_stats_the_disabled_sentinel_once(shim_ws, tmp_path):
    tab = record_warm_tab(tmp_path, tab_env(shim_ws, "otto host "), "warm")
    assert _host_ids(tab.stdout.split()) == {"dut1", "dut2", "box"}
    sentinel = str(Path(shim_ws["OTTO_HOME"]) / DISABLED_SENTINEL)
    assert tab.stats == [sentinel]


# --- stale, inside the window, missing -----------------------------------------------------


def _answer_then_queue(env: "dict[str, str]", words: str) -> "sc.Outcome":
    """One TAB in this process, then what ``otto._shim.main`` does after writing it."""
    out = shim_answer(env, words)
    if out.refresh:
        subcache_refresh.queue(out.workspace, list(out.refresh), tab_env(env, words), time.time())
    return out


@pytest.mark.parametrize(
    ("field", "age", "reason"),
    [
        ("checked_at", subcache.spec_of("registered").window_seconds + 1, "check window lapsed"),
        ("built_at", subcache.spec_of("registered").ttl_seconds + 1, "expired"),
    ],
    ids=["stale", "expired"],
)
def test_a_due_subcache_is_served_and_queued(shim_ws, field, age, reason):
    before = _answer_then_queue(shim_ws, "otto ").items
    stamp = time.time() - age
    rewrite_record("registered", directory=_directory(shim_ws), **{field: stamp})

    out = _answer_then_queue(shim_ws, "otto ")
    assert out.items == before, "served at once, from the record it had"
    assert out.refresh == {"registered": reason}
    settle(shim_ws)
    record = subcache.read_record(str(_record_file(shim_ws, "registered")))
    assert record is not None
    assert getattr(record, field) > stamp, "the refresher checked it behind the answer"
    assert _answer_then_queue(shim_ws, "otto ").refresh == {}


def test_a_tab_inside_the_window_starts_nothing(shim_ws, tmp_path):
    state = Path(_directory(shim_ws)) / subcache_refresh.STATE_FILENAME
    # The build's refresher writes its state after it lets the lock go: wait for it.
    assert subcache.poll(state.exists, 30), "the build left no state"
    before = state.stat().st_mtime_ns
    tab = record_warm_tab(tmp_path, tab_env(shim_ws, "otto host "), "warm")
    assert "subprocess" not in tab.modules
    assert "otto.subcache_refresh" not in tab.modules
    settle(shim_ws)
    assert state.stat().st_mtime_ns == before


def test_a_missing_subcache_is_built_within_the_deadline(shim_ws):
    _record_file(shim_ws, "labs_hosts").unlink()
    assert _host_ids(_bash_tab(shim_ws, "otto host ")) == {"dut1", "dut2", "box"}
    settle(shim_ws)


def test_a_build_that_misses_the_deadline_answers_what_is_ready_and_finishes_behind(shim_ws):
    _record_file(shim_ws, "labs_hosts").unlink()
    hurried = {**shim_ws, subcache.BUILD_TIMEOUT_ENV_VAR: "0.01"}
    assert _host_ids(_bash_tab(hurried, "otto host ")) == set(), "nothing waited for"
    settle(shim_ws)
    assert _record_file(shim_ws, "labs_hosts").is_file(), "the build finished behind the TAB"
    assert _host_ids(_bash_tab(shim_ws, "otto host ")) == {"dut1", "dut2", "box"}


def test_a_tab_meeting_another_installations_refresher_does_not_wait(shim_ws, monkeypatch):
    _record_file(shim_ws, "labs_hosts").unlink()
    workspace = subcache.locate_workspace_dir(shim_ws)
    lock = subcache_refresh.workspace_lock(workspace)
    generation = lock.claim(os.getpid())
    assert generation is not None
    assert lock._rewrite(generation, schema=store_name(version="0.0.1"))
    polls: list[float] = []
    real = subcache_refresh.poll

    def counted(predicate, timeout, **kwargs):
        polls.append(timeout)
        return real(predicate, timeout, **kwargs)

    monkeypatch.setattr(subcache_refresh, "poll", counted)
    try:
        out = shim_answer(shim_ws, "otto host ")
        # Read under the lock: once it is free, the refresher that warmed this workspace, if it
        # has not ended yet, may take the request.
        requested = subcache_refresh.pending(workspace, store_name())
    finally:
        lock.release(generation)
    assert out.items is not None
    assert _host_ids(out.items) == set(), "answered at once, with what is present"
    assert polls == [], "it read the lock's owner and polled nothing"
    # Its one request also carries the absent records its next words may need (holders).
    assert "labs_hosts" in requested, "its request stays for a refresher of this version"


def test_a_burst_of_tabs_against_a_stale_subcache_starts_exactly_one_refresher(
    shim_ws, monkeypatch
):
    started: list[bool] = []
    real = subcache_refresh.start

    def counted(*args, **kwargs):
        pid = real(*args, **kwargs)
        started.append(pid is not None)
        return pid

    monkeypatch.setattr(subcache_refresh, "start", counted)
    old = time.time() - subcache.spec_of("registered").window_seconds - 1
    rewrite_record("registered", directory=_directory(shim_ws), checked_at=old)
    for _ in range(10):
        _answer_then_queue(shim_ws, "otto ")
    settle(shim_ws)
    assert started == [True]
    workspace = subcache.locate_workspace_dir(shim_ws)
    assert subcache_refresh.pending(workspace, store_name()) == []


def test_a_tab_whose_record_a_refresher_renewed_after_its_answer_starts_none(shim_ws, monkeypatch):
    """The burst's race, made deterministic: the record is renewed between answer and queue."""
    started: list[bool] = []
    monkeypatch.setattr(subcache_refresh, "start", lambda *_a, **_k: started.append(True) or True)
    old = time.time() - subcache.spec_of("registered").window_seconds - 1
    directory = _directory(shim_ws)
    rewrite_record("registered", directory=directory, checked_at=old)
    out = shim_answer(shim_ws, "otto ")
    assert "registered" in out.refresh
    rewrite_record("registered", directory=directory, checked_at=time.time())  # one ran, and ended
    assert not subcache_refresh.queue(out.workspace, list(out.refresh), shim_ws, time.time())
    assert started == []
    lock = subcache_refresh.workspace_lock(out.workspace)
    assert lock.owner() is None, "the claim it took is released"


def test_a_request_filed_while_queue_holds_its_claim_is_built(shim_ws, monkeypatch):
    """queue claims the lock and finds nothing still due; meanwhile a TAB missing a record files
    its request and waits on that claim. The release looks again and starts the refresher, or
    the waiting TAB finds the lock free first and starts it: answered before its deadline."""
    directory = _directory(shim_ws)
    _record_file(shim_ws, "labs_hosts").unlink()
    old = time.time() - subcache.spec_of("registered").window_seconds - 1
    rewrite_record("registered", directory=directory, checked_at=old)
    out = shim_answer(shim_ws, "otto ")
    assert "registered" in out.refresh
    workspace = out.workspace
    deadline = 20
    waiter: list[subprocess.Popen[str]] = []
    real = subcache_refresh._still_due

    def meanwhile(workspace_dir, ids, now, read_at=None):
        rewrite_record("registered", directory=directory, checked_at=time.time())  # renewed
        env = {**tab_env(shim_ws, "otto host "), subcache.BUILD_TIMEOUT_ENV_VAR: str(deadline)}
        waiter.append(subprocess.Popen(ENTRY, env=env, stdout=subprocess.PIPE, text=True))
        filed = subcache.poll(
            lambda: "labs_hosts" in subcache_refresh.pending(workspace, store_name()), 30
        )
        assert filed, "the waiting TAB filed its request against this claim"
        return real(workspace_dir, ids, now, read_at)

    monkeypatch.setattr(subcache_refresh, "_still_due", meanwhile)
    begun = time.monotonic()
    subcache_refresh.queue(workspace, list(out.refresh), tab_env(shim_ws, "otto "), time.time())
    stdout, _ = waiter[0].communicate(timeout=120)
    elapsed = time.monotonic() - begun
    settle(shim_ws)
    assert _host_ids(stdout.split()) == {"dut1", "dut2", "box"}
    assert elapsed < deadline, "answered by the build, not at its deadline"


@pytest.mark.parametrize(
    ("words", "tables"),
    [("otto host test ", False), ("otto test ", True)],
    ids=["host-named-test", "test-command"],
)
def test_tables_are_prefetched_only_when_the_walk_reaches_a_test_site(
    shim_ws, monkeypatch, words, tables
):
    """The resolved words decide, not the word ``test`` anywhere among them."""
    _record_file(shim_ws, "labs_hosts").unlink()
    _record_file(shim_ws, "holders").unlink(missing_ok=True)
    _record_file(shim_ws, _table(shim_ws)).unlink()
    built: list[list[str]] = []
    monkeypatch.setattr(
        sc,
        "_await_build",
        lambda _ws, ids, _environ, _deadline_at, **_wait: built.append(list(ids)),
    )
    shim_answer(shim_ws, words)
    assert built, "a missing record started a build"
    assert (_table(shim_ws) in built[0]) is tables, built


def test_a_cold_tabs_one_build_carries_what_it_served_due(shim_ws, monkeypatch):
    """A missing record starts the build; a record served past its window rides in it, so
    the queue after the answer finds nothing to start a second refresher for."""
    _record_file(shim_ws, "labs_hosts").unlink()
    window = subcache.spec_of("registered").window_seconds
    rewrite_record("registered", directory=_directory(shim_ws), checked_at=time.time() - window - 1)
    built: list[list[str]] = []
    monkeypatch.setattr(
        sc,
        "_await_build",
        lambda _ws, ids, _environ, _deadline_at, **_wait: built.append(list(ids)),
    )
    shim_answer(shim_ws, "otto host ")
    assert built, "a missing record started a build"
    assert "registered" in built[0], built


def test_a_handed_over_tab_waits_only_for_what_is_left_of_its_deadline(shim_ws, monkeypatch):
    """The Typer path answers on the shim's deadlines: a hand-over never begins them again."""
    _record_file(shim_ws, "labs_hosts").unlink()
    deadlines: list[float] = []
    monkeypatch.setattr(
        sc,
        "_await_build",
        lambda _ws, _ids, _environ, deadline_at, **_wait: deadlines.append(deadline_at),
    )
    view = subcache.NamesView(_directory(shim_ws), time.time())
    began = time.monotonic() - 1000.0  # the shim began this TAB long ago
    sc.answer_words(["host"], "", dict(shim_ws), time.time(), handed=sc.Handed(view, began))
    assert deadlines, "a missing record started a build"
    assert max(deadlines) < time.monotonic(), "every wait is past the shim's deadline"


_LATE_WRITER = """
import pathlib, sys, time
time.sleep(0.5)
pathlib.Path(sys.argv[1]).write_bytes(pathlib.Path(sys.argv[2]).read_bytes())
"""


def test_a_tab_during_a_first_build_joins_it(shim_ws, tmp_path, monkeypatch):
    """A refresher of this schema holds the lock and writes the record late: the TAB waits."""
    hosts = _record_file(shim_ws, "labs_hosts")
    saved = tmp_path / "labs_hosts.json"
    saved.write_bytes(hosts.read_bytes())
    hosts.unlink()
    lock = subcache_refresh.workspace_lock(subcache.locate_workspace_dir(shim_ws))
    generation = lock.claim(os.getpid())
    assert generation is not None
    monkeypatch.setattr(subcache_refresh, "start", lambda *a, **k: pytest.fail("spawned"))
    writer = subprocess.Popen([sys.executable, "-c", _LATE_WRITER, str(hosts), str(saved)])
    try:
        out = shim_answer(shim_ws, "otto host ")
    finally:
        writer.wait(timeout=60)
        lock.release(generation)
    assert _host_ids(out.items) == {"dut1", "dut2", "box"}


def test_a_tab_after_a_venv_switch_waits_for_its_table_while_another_refresher_runs(
    shim_ws, tmp_path, monkeypatch
):
    """Another venv's table exists but vouches for nothing here: the wait ends only when the
    record is one this TAB accepts, never on the file existing (a venv switch, then
    ``otto run <TAB>`` started a refresher, then ``otto test T<TAB>``)."""
    table = _table(shim_ws)
    good = tmp_path / "table.json"
    good.write_bytes(_record_file(shim_ws, table).read_bytes())
    rewrite_record(
        table,
        lambda p: p["table"]["env"].__setitem__("prefix", "/another/venv"),
        directory=_directory(shim_ws),
    )
    lock = subcache_refresh.workspace_lock(subcache.locate_workspace_dir(shim_ws))
    generation = lock.claim(os.getpid())  # a refresher of this schema holds the lock
    assert generation is not None
    monkeypatch.setattr(subcache_refresh, "start", lambda *a, **k: pytest.fail("spawned"))
    writer = subprocess.Popen(
        [sys.executable, "-c", _LATE_WRITER, str(_record_file(shim_ws, table)), str(good)]
    )
    try:
        out = shim_answer(shim_ws, "otto test T")
    finally:
        writer.wait(timeout=60)
        lock.release(generation)
    assert "TestShim" in (out.items or []), out.reason


def _cold(tmp_path) -> "dict[str, str]":
    return cli_env(make_shim_project(tmp_path), tmp_path / "home")


@pytest.mark.parametrize(
    ("words", "offered"),
    [("otto host dut2 ", "blink"), ("otto test T", "TestShim")],
    ids=["host-verb", "test-name"],
)
def test_a_cold_tab_spawns_exactly_one_refresher(tmp_path, monkeypatch, words, offered):
    """However many passes find another sub-cache missing, one TAB costs one bootstrap."""
    env = _cold(tmp_path)
    spawned: list[list[str]] = []
    real = subcache_refresh.spawn

    def counted(workspace_dir, ids, *args, **kwargs):
        spawned.append(list(ids))
        return real(workspace_dir, ids, *args, **kwargs)

    monkeypatch.setattr(subcache_refresh, "spawn", counted)
    out = shim_answer(env, words)
    settle(env)
    assert offered in (out.items or []), out.reason
    assert len(spawned) == 1, spawned


_HELD_INIT = """
import pathlib, time
pathlib.Path({reached!r}).touch()
_give_up_at = time.monotonic() + {backstop}
while not pathlib.Path({gate!r}).exists() and time.monotonic() < _give_up_at:
    time.sleep(0.01)
"""
"""Holds the bootstrap until the test makes the gate file, and says when it got there.

*backstop* only ends a failed test."""


def test_a_cold_test_name_tab_waits_for_its_roots_on_the_table_deadline(tmp_path, monkeypatch):
    """A cold ``otto test <TAB>`` answers its test names however slow the init modules are.

    The roots it reads tables of come from the ``projects`` record, which the
    bootstrap builds: with init modules that take longer than the fixed
    records' deadline (``FIRST_BUILD_DEADLINE_SECONDS``), a TAB that waited for
    ``projects`` on that deadline answered nothing and never asked for its
    table. The walk reaching a test site (the decision the table prefetch
    makes) puts the whole wait on the table deadline. ``otto <TAB>``, which
    reaches no test site, waits on the fixed one and answers from ``builtin``
    with the bootstrap still running.

    The deadline each TAB hands its wait is read, never sat out, so the
    machine's speed decides nothing: the menu's ends once ``builtin`` is built,
    and the test names' lasts as long as the build needs.
    """
    project = generate_project(tmp_path, files=3, dirs=1)
    (project / "tests" / "test_slow_init.py").write_text("def test_after_slow_init():\n    pass\n")
    reached, gate = tmp_path / "init-reached", tmp_path / "init-may-finish"
    init = project / "pylib" / "genproject_instructions.py"
    held = _HELD_INIT.format(reached=str(reached), gate=str(gate), backstop=BUILD_TIMEOUT_SECONDS)
    init.write_text(f"{init.read_text()}\n{held}")
    env = cli_env(project, tmp_path / "home")
    del env[subcache.BUILD_TIMEOUT_ENV_VAR]  # the user's deadlines, not a test's
    assert subcache.TABLE_FIRST_BUILD_DEADLINE_SECONDS > subcache.FIRST_BUILD_DEADLINE_SECONDS
    real = sc._await_build
    left: list[float] = []  # what each wait of the menu was given
    deadlines: list[float] = []

    def until_builtin_is_built(workspace, ids, environ, deadline_at, *, wait_for, **wait):
        deadlines.append(deadline_at)
        left.append(deadline_at - time.monotonic())
        return real(
            workspace,
            ids,
            environ,
            time.monotonic() + BUILD_TIMEOUT_SECONDS,
            wait_for=[i for i in wait_for if i == "builtin"],
            **wait,
        )

    def until_all_is_built(workspace, ids, environ, deadline_at, *, ready, **wait):
        deadlines.append(deadline_at)

        def ready_once_held(needed):
            # Asked again and again, only after this TAB has requested its records.
            if reached.exists():
                gate.touch()
            return ready(needed)

        return real(
            workspace,
            ids,
            environ,
            time.monotonic() + BUILD_TIMEOUT_SECONDS,
            ready=ready_once_held,
            **wait,
        )

    try:
        monkeypatch.setattr(sc, "_await_build", until_builtin_is_built)
        began = time.monotonic()
        menu = shim_answer(env, "otto ")
        assert "test" in (menu.items or []), menu.reason
        assert not _record_file(env, "projects").exists(), "the bootstrap was not held"
        assert left, "the menu waited for nothing"
        assert min(deadlines) >= began + subcache.FIRST_BUILD_DEADLINE_SECONDS
        assert max(left) <= subcache.FIRST_BUILD_DEADLINE_SECONDS

        subcache_refresh._set_readiness(None)  # the next TAB is a process of its own
        deadlines.clear()
        monkeypatch.setattr(sc, "_await_build", until_all_is_built)
        began = time.monotonic()
        names = shim_answer(env, "otto test ")
        assert "test_after_slow_init" in (names.items or []), names.reason
        assert gate.exists(), "the test names did not wait for the held bootstrap"
        assert min(deadlines) >= began + subcache.TABLE_FIRST_BUILD_DEADLINE_SECONDS
    finally:
        gate.touch()
        settle(env)


def _project_with_a_test_importing_its_lib(tmp_path) -> "tuple[Path, dict[str, str]]":
    """A project whose test module imports a module from the project's own ``libs``.

    The shape ``otto init --all`` scaffolds (its example test imports the
    project's instructions module): collected only with ``libs`` on the path.
    """
    project = generate_project(tmp_path, files=1, dirs=1)
    (project / "pylib" / "own_helpers.py").write_text("VALUE = 1\n")
    (project / "tests" / "test_uses_lib.py").write_text(
        "from own_helpers import VALUE\n\n\ndef test_uses_its_lib():\n    assert VALUE\n"
    )
    return project, cli_env(project, tmp_path / "home")


def test_a_table_the_refresher_builds_alone_collects_with_the_projects_libs(tmp_path):
    """``otto test <TAB>`` after a TAB whose refresher built every other sub-cache and exited.

    The table is then the only thing a fresh refresher builds; it bootstraps
    before collecting, as a run does, so the test that imports its project's
    library is collected and offered.
    """
    _project, env = _project_with_a_test_importing_its_lib(tmp_path)
    assert "test" in _bash_tab(env, "otto ")
    settle(env)
    assert "test_uses_its_lib" in _bash_tab(env, "otto test ")
    settle(env)


def test_a_collection_that_offers_nothing_but_errors_keeps_the_previous_table(tmp_path):
    """A rebuild whose every test module fails to import is the build's failure, not a table.

    The previous table keeps answering, and the failure (with the error) is
    recorded, which starts the cooldown and is what ``otto cache info`` shows.
    """
    project, env = _project_with_a_test_importing_its_lib(tmp_path)
    for path in (project / "tests").rglob("test_*.py"):
        if path.name != "test_uses_lib.py":
            path.unlink()
    assert "test_uses_its_lib" in _bash_tab(env, "otto test ")
    settle(env)
    test_file = project / "tests" / "test_uses_lib.py"
    test_file.write_text("import no_such_module_anywhere\n\n\ndef test_uses_its_lib():\n    pass\n")
    st = test_file.stat()
    os.utime(test_file, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    table = _table(env)
    rewrite_record(
        table,
        directory=_directory(env),
        checked_at=time.time() - subcache.TABLE_CHECK_WINDOW_SECONDS - 60,
    )
    assert "test_uses_its_lib" in _bash_tab(env, "otto test "), "served, the check queued"
    settle(env)
    failure = subcache.read_failure(_directory(env), table)
    assert failure is not None, "the refused build is recorded as a failure"
    assert "no_such_module_anywhere" in failure["reason"], failure
    assert "test_uses_its_lib" in _bash_tab(env, "otto test "), "the previous table stays"


def test_a_tab_never_waits_on_a_lock_with_no_owner(shim_ws, monkeypatch):
    """A claimer that died between its mkdir and its owner write leaves a lock with no owner:
    the TAB requests what it misses and answers with what it has, at once."""
    _record_file(shim_ws, "labs_hosts").unlink()
    workspace = subcache.locate_workspace_dir(shim_ws)
    lock = subcache_refresh.workspace_lock(workspace)
    Path(lock.path).mkdir(parents=True)
    polls: list[float] = []
    real = subcache_refresh.poll

    def counted(predicate, timeout, **kwargs):
        polls.append(timeout)
        return real(predicate, timeout, **kwargs)

    monkeypatch.setattr(subcache_refresh, "poll", counted)
    monkeypatch.setattr(subcache_refresh, "start", lambda *a, **k: pytest.fail("spawned"))
    try:
        out = shim_answer({**shim_ws, subcache.BUILD_TIMEOUT_ENV_VAR: "30"}, "otto host ")
        # Read under the lock, while no refresher can take it.
        requested = subcache_refresh.pending(workspace, store_name())
    finally:
        Path(lock.path).rmdir()
    assert out.items is not None
    assert _host_ids(out.items) == set()
    assert polls == [], "it never polled the ownerless lock"
    assert "labs_hosts" in requested


# --- workspaces --------------------------------------------------------------------------


def test_the_json_reservation_backend_tab_answers_holders_without_a_holders_file(tmp_path):
    """The json backend completes no holders: the TAB answers, and never asks for the record."""
    env = cli_env(generate_project(tmp_path, files=2, dirs=1, reservations=True), tmp_path / "h")
    warm_subcaches(env, tables=False)
    out = shim_answer(env, "otto --holder ")
    assert out.items == [], out.reason
    assert out.refresh == {}
    assert not _record_file(env, "holders").exists()
    assert "holders" not in _view_after(env, "otto --holder ").opened


def test_a_workspace_with_no_projects_answers_from_its_subcaches(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    env = cli_env(tmp_path / "unused", tmp_path / "home")
    del env["OTTOPATH"]
    assert "run" in _bash_tab(env, "otto ")
    settle(env)
    workspace = subcache.locate_workspace_dir(env)
    assert workspace.endswith("-no-projects")
    for sub_id in ("builtin", "registered"):
        assert _record_file(env, sub_id).is_file(), sub_id
    tab = record_warm_tab(tmp_path, tab_env(env, "otto "), "again")
    assert "otto.subcache_refresh" not in tab.modules, "the second TAB started nothing"
    assert _host_ids(_bash_tab(env, "otto host ")) == set()
    settle(env)


def test_a_disabled_cache_hands_the_tab_to_the_full_cli(shim_ws):
    home = Path(shim_ws["OTTO_HOME"])
    settings = home / "settings.toml"
    settings.write_text("[cache]\nenabled = false\n")  # scaffold-exempt: user-level
    st = settings.stat()
    write_cache_disabled(str(home), st.st_mtime_ns, st.st_size)
    out = shim_answer(shim_ws, "otto ")
    assert out.items is None
    assert out.reason == "cache off"


def test_a_table_from_another_venv_is_built_not_served(shim_ws):
    table = _table(shim_ws)
    rewrite_record(
        table,
        lambda p: p["table"]["env"].__setitem__("prefix", "/another/venv"),
        directory=_directory(shim_ws),
    )
    out = shim_answer(shim_ws, "otto test T")
    assert "TestShim" in (out.items or []), out.reason
    settle(shim_ws)
    record = json.loads(_record_file(shim_ws, table).read_text())
    assert record["payload"]["table"]["env"]["prefix"] == sys.prefix, "rebuilt for this venv"


def _bogus_host_verbs(payload: dict) -> None:
    """Give every host-view verb an ``admission`` no reader accepts."""
    for view in payload["host_class_views"].values():
        for node in view.values():
            node["admission"] = "neither kind"


def test_a_malformed_host_view_is_marked_rebuilt_and_answered_with_one_refresher(
    shim_ws, monkeypatch
):
    """A host-view verb no reader accepts makes the ``host_views`` record unreadable, not the
    tree's: that record is rebuilt within the TAB's deadline, the TAB answers from the rebuilt
    one, and one refresher does it all."""
    directory = _directory(shim_ws)
    before = rewrite_record("host_views", _bogus_host_verbs, directory=directory)
    spawned: list[list[str]] = []
    real = subcache_refresh.spawn

    def counted(workspace_dir, ids, *args, **kwargs):
        spawned.append(list(ids))
        return real(workspace_dir, ids, *args, **kwargs)

    monkeypatch.setattr(subcache_refresh, "spawn", counted)
    out = shim_answer(shim_ws, "otto host dut2 ")
    settle(shim_ws)

    assert "blink" in (out.items or []), out.reason
    # One refresher, started for host_views (and the absent ids the first start prefetches).
    assert len(spawned) == 1, spawned
    assert "host_views" in spawned[0]
    assert {"builtin", "registered"}.isdisjoint(spawned[0]), "the tree's records were sound"
    rebuilt = subcache.read_record(subcache.record_path(directory, "host_views"))
    assert rebuilt is not None
    assert rebuilt.generation != before.generation, "the unreadable record was rebuilt"
    assert subcache.unreadable_key(rebuilt.payload) is None
