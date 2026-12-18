import asyncio
import logging
import re
from pathlib import Path

import pytest

from otto import bootstrap as bs
from otto.host.host import DEFAULT_COMMAND_TIMEOUT
from otto.invocation import RunPolicy
from otto.run_context import (
    LIBRARY_LAB_NAME,
    OttoContext,
    get_context,
    reset_context,
    set_context,
    try_get_context,
)
from tests._fixtures.bootstrap_seam import fake_bootstrap_result
from tests._fixtures.chaos import ChaosPoints, Surface, sweep_cancellation
from tests._fixtures.fake_project import fake_project
from tests._fixtures.registry import DuckHost, register_duck, registered_ids


class _FakeHost:
    """Minimal stand-in for a host: an id and an idempotent close()."""

    def __init__(self, host_id: str):
        self.id = host_id
        self.close_calls = 0

    async def close(self) -> None:
        self.close_calls += 1


@pytest.mark.asyncio
async def test_sweep_loop_skips_a_host_another_loop_now_owns():
    """A host closed on this loop and since claimed by another is that loop's to close."""
    loop = asyncio.get_running_loop()
    other = asyncio.new_event_loop()
    try:
        moved, mine = DuckHost("moved"), DuckHost("mine")
        moved.claim(loop)
        mine.claim(loop)
        moved.owner = other  # since claimed by another loop, its record here left behind
        ctx = OttoContext(lab=Lab(name="t"))
        assert await ctx.sweep_loop(loop, label="t") == ["mine"]
        assert moved.closes_started == 0
        assert registered_ids(loop) == []
    finally:
        other.close()


from otto.labs.loader import Lab


def _lab_with(*ne_names: str) -> Lab:
    """Build a Lab with real UnixHosts from available NE names in the test lab data."""
    from tests.conftest import make_host

    lab = Lab(name="t")
    for ne in ne_names:
        lab.add_host(make_host(ne))
    return lab


def test_get_host_unknown_id_raises_helpful_keyerror():
    import pytest

    ctx = OttoContext(lab=_lab_with("test1"))
    with pytest.raises(KeyError, match="Available"):
        ctx.get_host("does-not-exist")


def test_get_host_unknown_id_normal_lab_message_has_no_breadcrumb():
    """A normal (non-sentinel) lab's unknown-host message stays exactly what it
    was before the open_context breadcrumb was added — no library-only hint
    leaking into ordinary CLI/lab-backed errors."""
    import pytest

    ctx = OttoContext(lab=_lab_with("test1"))
    with pytest.raises(KeyError) as excinfo:
        ctx.get_host("does-not-exist")
    message = str(excinfo.value)
    assert message == "No host 'does-not-exist' in lab 't'. Available: ['test1']"
    assert "open_context" not in message
    assert "no lab is loaded" not in message


def test_get_host_unknown_id_sentinel_lab_appends_open_context_breadcrumb():
    """The minimal library context installed by suite.run._session_context uses
    the sentinel lab name LIBRARY_LAB_NAME ("<library>"); get_host's unknown-host
    error must append a hint to wrap the call in ``async with
    otto.open_context(lab=...)`` — and ONLY for that sentinel lab."""
    import pytest

    from otto.labs.loader import Lab
    from otto.run_context import LIBRARY_LAB_NAME

    assert LIBRARY_LAB_NAME == "<library>"
    ctx = OttoContext(lab=Lab(name=LIBRARY_LAB_NAME))
    with pytest.raises(KeyError) as excinfo:
        ctx.get_host("does-not-exist")
    message = str(excinfo.value)
    assert "no lab is loaded" in message
    assert "async with otto.open_context(lab=...)" in message
    # The breadcrumb is an ADDITION, not a rewrite: the original wording is untouched.
    assert "No host 'does-not-exist' in lab '<library>'. Available: []" in message


def test_context_get_host_and_all_hosts_resolve_from_lab():
    # Use NEs that exist in tests/_fixtures/lab_data/tech1/lab.jsonnet with creds (Unix hosts):
    # test1, test2, test3, test4
    lab = _lab_with("test1", "test2", "test3")
    ctx = OttoContext(lab=lab)
    first_id = next(iter(lab.hosts))
    assert ctx.get_host(first_id) is lab.hosts[first_id]
    # Filter to only test1 and test2 — not test3. The trailing `.*` is
    # load-bearing: ids are FULLMATCHED (D6), so a bare alternation of the
    # element names selects nothing (and now raises).
    ids = {h.id for h in ctx.all_hosts(pattern=re.compile("(test1|test2).*"))}
    assert ids
    assert all("test1" in i or "test2" in i for i in ids)
    # "test3" should not appear in the filtered result
    assert not any("test3" in i for i in ids)


@pytest.mark.asyncio
async def test_context_all_hosts_registers_nothing_until_a_host_connects():
    """A host registers with the loop it first connects on, not the one that listed it."""
    lab = _lab_with("test1")
    ctx = OttoContext(lab=lab)
    hosts = list(ctx.all_hosts())
    assert hosts
    assert registered_ids(asyncio.get_running_loop()) == []


def test_set_and_reset_context_round_trips():
    assert try_get_context() is None
    ctx = OttoContext(lab=_lab_with("test1"))
    token = set_context(ctx)
    try:
        assert get_context() is ctx
    finally:
        reset_context(token)
    assert try_get_context() is None


class _FakeRunHost(_FakeHost):
    def __init__(self, host_id: str):
        super().__init__(host_id)
        self.run_calls: list = []

    async def run(self, cmds, timeout=DEFAULT_COMMAND_TIMEOUT):
        self.run_calls.append((cmds, timeout))
        return f"ran:{self.id}"


@pytest.mark.asyncio
async def test_do_for_all_hosts_concurrent_captures_exceptions_per_host():
    lab = _lab_with("test1", "test2")
    ctx = OttoContext(lab=lab)
    ids = list(lab.hosts)

    async def flaky(host):
        if host.id == ids[0]:
            raise RuntimeError("boom")
        return "ok"

    results = await ctx.do_for_all_hosts(flaky)
    assert isinstance(results[ids[0]], RuntimeError)
    assert results[ids[1]] == "ok"


@pytest.mark.asyncio
async def test_do_for_all_hosts_cancels_each_host_again_during_cleanup():
    lab = _lab_with("test1", "test2")
    ctx = OttoContext(lab=lab)
    started = {name: asyncio.Event() for name in lab.hosts}
    interrupted = set()
    blocked = asyncio.Event()

    async def work(host):
        started[host.id].set()
        try:
            await blocked.wait()
        finally:
            try:
                await asyncio.wait_for(blocked.wait(), timeout=2)
            except asyncio.CancelledError:
                interrupted.add(host.id)
                raise

    caller = asyncio.create_task(ctx.do_for_all_hosts(work))
    for event in started.values():
        await event.wait()
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    assert interrupted == set(lab.hosts)


@pytest.mark.asyncio
async def test_do_for_all_hosts_serial_captures_exceptions():
    lab = _lab_with("test1", "test2")
    ctx = OttoContext(lab=lab)
    ids = list(lab.hosts)

    async def flaky(host):
        if host.id == ids[0]:
            raise RuntimeError("boom")
        return "ok"

    results = await ctx.do_for_all_hosts(flaky, concurrent=False)
    assert isinstance(results[ids[0]], RuntimeError)
    assert results[ids[1]] == "ok"


@pytest.mark.asyncio
async def test_run_on_all_hosts_normalizes_str_to_list():
    lab = Lab(name="t")
    h = _FakeRunHost("h1")
    # inject directly; no overrides => _apply_option_overrides returns it unchanged
    lab.hosts["h1"] = h
    ctx = OttoContext(lab=lab)
    results = await ctx.run_on_all_hosts("uname -a")
    # str normalized to a single-element list; timeout defaults to DEFAULT_COMMAND_TIMEOUT
    assert h.run_calls == [(["uname -a"], DEFAULT_COMMAND_TIMEOUT)]
    assert results["h1"] == "ran:h1"


def test_for_project_is_a_facade_over_the_same_context_not_a_copy(tmp_path):
    """``for_project`` narrows walks and nothing else — same lab, live flags.

    A view that COPIED the context would pass every scoping test in
    ``tests/unit/fleet/test_fleet_scoping.py`` and still be wrong: a flag set
    on the context after the view was built (``output_dir``, which the CLI
    stamps per-run) would never reach the project acting under it.
    """
    lab = _lab_with("test1")
    ctx = OttoContext(lab=lab, policy=RunPolicy(dry_run=True))
    view = ctx.for_project(name="acme")

    assert view.lab is ctx.lab
    assert view.dry_run is True
    first_id = next(iter(lab.hosts))
    assert view.get_host(first_id) is lab.hosts[first_id]  # explicit targeting delegates

    ctx.policy.output_dir = tmp_path  # a snapshot would go stale here
    assert view.output_dir == tmp_path


def test_context_runtime_flags_default_and_override():
    lab = _lab_with("test1")
    assert OttoContext(lab=lab).dry_run is False
    assert OttoContext(lab=lab).log_command_output is True
    assert OttoContext(lab=lab, policy=RunPolicy(dry_run=True)).dry_run is True
    policy = RunPolicy(log_command_output=False)
    assert OttoContext(lab=lab, policy=policy).log_command_output is False
    assert OttoContext(lab=lab).cov_decision is None  # undecided: detected on first read
    assert OttoContext(lab=lab, cov_decision=True).cov is True
    assert OttoContext(lab=lab, cov_decision=False).cov is False


def test_bare_accessors_delegate_to_active_context():
    import otto.lab as cm
    from otto.context import OttoContext, reset_context, set_context

    lab = _lab_with("test1", "test2")
    ctx = OttoContext(lab=lab)
    token = set_context(ctx)
    try:
        # A scoped context hands out its view; the canonical lab is behind it.
        assert cm.get_lab() is ctx.lab
        assert ctx.unscoped.lab is lab
        assert {h.id for h in cm.all_hosts()} == set(lab.hosts)
        first = next(iter(lab.hosts))
        assert cm.get_host(first) is lab.hosts[first]
    finally:
        reset_context(token)


def test_addhost_wires_lab_backref_and_survives_override_copy():
    import dataclasses

    lab = _lab_with("test1")
    host = next(iter(lab.hosts.values()))
    assert host._lab is lab
    copy = dataclasses.replace(host)  # *_options overrides use replace
    assert copy._lab is lab  # field must carry forward


@pytest.mark.asyncio
async def test_host_async_context_manager_closes_and_close_is_idempotent():
    lab = _lab_with("test1")
    host = next(iter(lab.hosts.values()))
    async with host as h:
        assert h is host
    # exiting the context called close(); a second close must be a harmless no-op
    await host.close()
    await host.close()


@pytest.mark.asyncio
async def test_base_host_async_cm_delegates_to_close():
    """BaseHost.__aenter__/__aexit__ must delegate to close() exactly once."""
    from otto.host.host import BaseHost

    class _MinimalHost(BaseHost):
        """Minimal BaseHost concrete subclass: counts the ``_close`` that ``close()`` wraps."""

        def __init__(self) -> None:
            self.close_calls = 0

        async def _close(self) -> None:
            self.close_calls += 1

        async def get(self, *a, **k):  # pragma: no cover — transfer is not under test
            raise NotImplementedError

        async def put(self, *a, **k):  # pragma: no cover — transfer is not under test
            raise NotImplementedError

    h = _MinimalHost()
    async with h as entered:
        assert entered is h
        assert h.close_calls == 0
    assert h.close_calls == 1


@pytest.mark.asyncio
async def test_open_context_sets_and_tears_down():
    import otto
    from otto.context import try_get_context

    lab = _lab_with("test1")
    assert try_get_context() is None
    async with otto.open_context(lab=lab) as ctx:
        assert try_get_context() is ctx
        list(ctx.all_hosts())  # hands hosts out; nothing connects, so nothing registers
    assert try_get_context() is None  # contextvar reset on exit


@pytest.mark.asyncio
async def test_open_context_with_a_lab_object_never_builds_an_inventory_binding(
    monkeypatch,
):
    """A `Lab` object skips inventory resolution entirely — the `else` arm never runs.

    Patched to EXPLODE rather than merely counting calls: a spy only proves
    our own test writes the call, not that ``open_context`` makes it. The
    patch is ``build_binding_from_declarations``, the one walk every inventory
    builder runs (``build_inventory_view``, which a lab build calls, and
    ``build_inventory`` alike), so no route can build an inventory unseen. If
    it ran on the ``Lab``-object path, this fixture would already know it
    (this module is imported well after ``otto.inventory`` elsewhere in the
    suite, so a plain ``sys.modules`` check would be unreliable here).
    """
    import otto
    import otto.inventory.config as inventory_config

    def _must_not_run(*args, **kwargs):
        raise AssertionError("no inventory may be built for a Lab object")

    monkeypatch.setattr(inventory_config, "build_binding_from_declarations", _must_not_run)

    lab = _lab_with("test1")
    async with otto.open_context(lab=lab) as ctx:
        assert ctx.unscoped.lab is lab


@pytest.mark.asyncio
async def test_open_context_loads_the_lab_with_the_process_inventory(tmp_path, monkeypatch):
    """``open_context`` is the library entry point, so it resolves ``[inventory]`` too.

    Spec §6 names ``context.py`` among the callers that must hand the process
    inventory to the load. Without it a library user with a correct
    ``[inventory]`` table and a referenced host entry is told "no inventory is
    configured; declare [inventory] in ~/.otto/settings.toml" — an instruction
    they have already followed.

    Driven through the REAL resolution: ``OTTO_HOME`` (otto's own variable)
    points at a user settings file naming the worked-example fixture, so
    ``build_inventory`` reads a real file and the json backend a real
    inventory, rather than a patched seam that would pass with the threading
    still missing. The lab itself comes from a project's ``[[lab.sources]]``
    (a copy of the fixture's lab file), installed as the bootstrap result.
    """
    import shutil

    import otto
    from otto.config.project import Project
    from tests._fixtures.labdata import lab_data_dir
    from tests._fixtures.project_scaffold import make_project

    fixture = lab_data_dir() / "tech1-inventory"
    sut = make_project(
        tmp_path / "project", extra='[[lab.sources]]\nbackend = "json"\npaths = ["lab"]\n'
    )
    (sut / "lab").mkdir()
    shutil.copy(fixture / "lab.json", sut / "lab" / "lab.json")
    _install_result(monkeypatch, projects=[Project(root=sut)])
    home = tmp_path / "home"
    home.mkdir()
    settings = home / "settings.toml"
    settings.write_text(  # scaffold-exempt: the user-level ~/.otto file, not a project
        '[inventory]\nbackend = "json"\n'
        f'path = "{fixture / "inventory.json"}"\n'
        'supplies = ["ip", "interfaces", "is_virtual", "site", "rack", '
        '"shelf", "board", "os_name"]\n'
        f'\n[creds]\nbackend = "json"\npath = "{fixture / "creds.json"}"\n'
    )
    monkeypatch.setenv("OTTO_HOME", str(home))
    async with otto.open_context(lab="unix") as ctx:
        host = ctx.lab.hosts["test1"]
        assert host.inventory_ref.key == "test1"
        assert host.ip == "10.10.200.11"  # the record's address, not the lab file's


@pytest.mark.asyncio
async def test_run_on_all_hosts_accepts_option_overrides():
    """ctx.run_on_all_hosts/do_for_all_hosts accept *_options kwargs without error."""
    from otto.labs.loader import Lab

    lab = Lab(name="t")
    h = _FakeRunHost("h1")
    lab.hosts["h1"] = h
    ctx = OttoContext(lab=lab)

    # ssh_options=None is a no-op override; just confirms the signature accepts it
    results = await ctx.run_on_all_hosts("uname -a", ssh_options=None, telnet_options=None)
    assert results["h1"] == "ran:h1"

    # do_for_all_hosts also accepts the override kwargs
    async def _noop(host):
        return "ok"

    results2 = await ctx.do_for_all_hosts(_noop, ssh_options=None, ftp_options=None)
    assert results2["h1"] == "ok"


def test_otto_context_output_dir_defaults_none_and_is_set_on_the_policy():
    # OttoContext requires a lab; use a minimal stand-in via the dataclass.
    ctx = OttoContext(lab=None)  # type: ignore[arg-type]
    assert ctx.output_dir is None
    ctx.policy.output_dir = Path("/tmp/otto-run-xyz")
    assert ctx.output_dir == Path("/tmp/otto-run-xyz")


def _noting(host: DuckHost, order: "list[str]") -> DuckHost:
    async def note() -> None:
        order.append(host.id)

    host.on_close = note
    return host


@pytest.mark.asyncio
async def test_sweep_loop_closes_a_three_level_parent_chain_leaf_first():
    loop = asyncio.get_running_loop()
    order: "list[str]" = []
    top = _noting(DuckHost("top"), order)
    mid = _noting(DuckHost("mid", parent=top), order)
    leaf = _noting(DuckHost("leaf", parent=mid), order)
    for host in (top, mid, leaf):
        host.claim(loop)
    assert await OttoContext(lab=Lab(name="t")).sweep_loop(loop, label="t") == [
        "leaf",
        "mid",
        "top",
    ]
    assert order == ["leaf", "mid", "top"]


@pytest.mark.asyncio
async def test_sweep_loop_child_close_failure_still_closes_the_parent(caplog):
    """One host's close dying must be LOGGED (named) and must not stop the
    hosts that wait on it — silent swallowing is what this rules out."""
    loop = asyncio.get_running_loop()
    order: "list[str]" = []
    parent = _noting(DuckHost("parent"), order)
    child = _noting(DuckHost("child", parent=parent, fail=RuntimeError("close blew up")), order)
    child.claim(loop)
    parent.claim(loop)
    with caplog.at_level(logging.WARNING, logger="otto.invocation"):
        closed = await OttoContext(lab=Lab(name="t")).sweep_loop(loop, label="t")
    assert closed == ["parent"]
    assert order == ["child", "parent"]
    assert any("'child'" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_sweep_loop_chain():
    """Tier-1 sweep: one host's close dying (drop OR injected cancel) never
    skips the other hosts — per-rank gather captures per-host failures."""
    names = ["h1", "h2", "h3"]

    class _PointHost:
        def __init__(self, name: str, points: ChaosPoints) -> None:
            self.id = name
            self._points = points

        async def close(self) -> None:
            await self._points.point(self.id, surface=Surface.NETWORK)

    async def scenario(points: ChaosPoints) -> None:
        loop = asyncio.get_running_loop()
        for name in names:
            register_duck(_PointHost(name, points), loop)
        await OttoContext(lab=Lab(name="t")).sweep_loop(loop, label="t")

    def oracle(points, outcome, exc_type, k) -> None:
        # Both variants: an injected failure inside ONE host's close is
        # indistinguishable from that close dying — it is captured, logged,
        # and the sweep continues. (Force-abandon cancels the sweep TASK,
        # which is a different mechanism and still aborts everything.)
        assert outcome is None, f"{exc_type.__name__} at host {k} escaped the sweep"
        assert points.executed == [n for i, n in enumerate(names) if i != k - 1]

    report = await sweep_cancellation(scenario, oracle)
    assert report.points == len(names)
    # Each host's close is a transport teardown: a command-failure cannot arise
    # at any of them, and this pins that the sweep skipped it on purpose.
    assert report.injected["command-failure"] == 0
    assert report.skipped["command-failure"] == len(names)
    for name in ("cancellation", "connection-dropped", "connection-reset", "timeout"):
        assert report.injected[name] == len(names), name


# ── ctx.cov: coverage awareness, detected lazily when nothing decided it ─────


class _CovProject:
    """The one thing detection reads off a project: its settings."""

    def __init__(self, coverage: "dict | None") -> None:
        self.settings = {"coverage": coverage} if coverage is not None else {}


@pytest.fixture
def cov_detection(monkeypatch):
    """Stub the projects and the fleet walk; each host carries one product.

    ``instrumented`` is each product's own ``instrumented()`` verdict, in host
    order; ``scans`` records every walk and the selector it was given.
    """
    from types import SimpleNamespace

    state = {"projects": [_CovProject({"hosts": "test.*"})], "instrumented": [True], "scans": []}

    def _all_hosts(_self, pattern=None, *, include_containers=False, **_kw):
        state["scans"].append((pattern.pattern if pattern else None, include_containers))
        return [
            SimpleNamespace(
                id=f"h{i}", products=[SimpleNamespace(instrumented=lambda v=verdict: v)]
            )
            for i, verdict in enumerate(state["instrumented"])
        ]

    # The seam a context's first ``projects`` read goes through, read at call time
    # so a test may swap ``state["projects"]`` before it asks.
    monkeypatch.setattr(
        "otto.bootstrap.bootstrap", lambda: fake_bootstrap_result(state["projects"])
    )
    monkeypatch.setattr(OttoContext, "all_hosts", _all_hosts)
    return state


def test_cov_is_detected_true_when_instrumented_and_configured(cov_detection):
    ctx = OttoContext(lab=_lab_with("test1"))
    assert ctx.cov is True
    # The [coverage].hosts selector, and containers included (a product can live in one).
    assert cov_detection["scans"] == [("test.*", True)]


def test_cov_is_false_when_nothing_is_instrumented(cov_detection):
    """``unknown`` (None) is not instrumented, exactly as otto test's scan counts it."""
    cov_detection["instrumented"] = [False, None]
    assert OttoContext(lab=_lab_with("test1")).cov is False


def test_cov_asks_the_one_instrumented_predicate(cov_detection, monkeypatch):
    """ctx.cov's "instrumented" is is_instrumented's, the predicate cleanup and the fetch ask."""
    import otto.host.product as product_mod

    asked: list[object] = []

    def _is_instrumented(product):
        asked.append(product)
        return True

    monkeypatch.setattr(product_mod, "is_instrumented", _is_instrumented)
    cov_detection["instrumented"] = [None]
    assert OttoContext(lab=_lab_with("test1")).cov is True
    assert len(asked) == 1


def _shared_artifact_fleet(monkeypatch, tmp_path):
    """Three hosts, each with its own instance of one product over one artifact.

    Returns the artifact and the list of paths ``_scan_file`` opens.
    """
    from types import SimpleNamespace

    import otto.host.product as product_mod

    artifact = tmp_path / "app.bin"
    artifact.write_bytes(b"\x7fELF plain build")
    opened: list[Path] = []
    real = product_mod._scan_file
    monkeypatch.setattr(product_mod, "_scan_file", lambda p: opened.append(p) or real(p))

    def _all_hosts(_self, pattern=None, **_kw):
        return [
            SimpleNamespace(
                id=f"h{i}",
                products=[
                    SimpleNamespace(
                        instrumented=lambda: product_mod.scan_for_instrumentation(artifact)
                    )
                ],
            )
            for i in range(3)
        ]

    monkeypatch.setattr(OttoContext, "all_hosts", _all_hosts)
    return artifact, opened


def test_cov_reads_an_artifact_three_hosts_share_once(cov_detection, monkeypatch, tmp_path):
    artifact, opened = _shared_artifact_fleet(monkeypatch, tmp_path)
    assert OttoContext(lab=_lab_with("test1")).cov is False
    assert opened == [artifact]


def test_cov_in_a_later_context_sees_a_rebuilt_artifact(cov_detection, monkeypatch, tmp_path):
    artifact, opened = _shared_artifact_fleet(monkeypatch, tmp_path)
    assert OttoContext(lab=_lab_with("test1")).cov is False
    artifact.write_bytes(b"\x7fELF __gcov_init\0")
    assert OttoContext(lab=_lab_with("test1")).cov is True
    assert opened == [artifact, artifact]


def test_cov_without_a_coverage_table_is_false_and_never_scans(cov_detection):
    """otto test's auto rule: no [coverage] table means off, whatever is built."""
    cov_detection["projects"] = [_CovProject(None)]
    assert OttoContext(lab=_lab_with("test1")).cov is False
    assert cov_detection["scans"] == []


def test_cov_detection_runs_once_per_context(cov_detection):
    ctx = OttoContext(lab=_lab_with("test1"))
    assert [ctx.cov, ctx.cov, ctx.cov] == [True, True, True]
    assert len(cov_detection["scans"]) == 1
    assert ctx.cov_decision is True  # the detected answer is now the decision


def test_a_decision_wins_over_detection(cov_detection):
    """otto test stamps its resolved --cov/--no-cov/auto decision; nothing is scanned."""
    ctx = OttoContext(lab=_lab_with("test1"), cov_decision=False)
    assert ctx.cov is False
    assert cov_detection["scans"] == []


def test_cov_on_the_library_sentinel_lab_is_false_without_touching_projects(monkeypatch):
    # Counted, not raised: ``_detect_cov`` turns any exception from the projects
    # read into ``False``, so a raising stand-in would pass with the sentinel
    # check deleted.
    calls: list[str] = []

    def _record():
        calls.append("bootstrap")
        return fake_bootstrap_result([])

    monkeypatch.setattr("otto.bootstrap.bootstrap", _record)
    assert OttoContext(lab=Lab(name=LIBRARY_LAB_NAME)).cov is False
    assert calls == []


def test_cov_detection_failure_is_false_with_one_warning(cov_detection, caplog):
    """A broken [coverage].hosts selector must not kill a caller that only asked."""
    cov_detection["projects"] = [_CovProject({"hosts": 5})]  # not a string: CoverageConfigError
    ctx = OttoContext(lab=_lab_with("test1"))
    with caplog.at_level(logging.WARNING, logger="otto.context"):
        assert ctx.cov is False
        assert ctx.cov is False
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "coverage" in warnings[0].getMessage()


def test_cov_detection_over_a_local_only_selector_names_no_membership_keyword(
    cov_detection, caplog, monkeypatch
):
    """``ctx.cov`` takes no ``include_local``, so its warning cannot advise passing it."""
    from otto.config.scope import EmptySelectionError

    def _hidden(_self, pattern=None, **_kw):
        raise EmptySelectionError(
            pattern.pattern, base_size=4, excluded_by=["include_local"], matched_size=1
        )

    monkeypatch.setattr(OttoContext, "all_hosts", _hidden)
    cov_detection["projects"] = [_CovProject({"hosts": "local"})]
    with caplog.at_level(logging.WARNING, logger="otto.context"):
        assert OttoContext(lab=_lab_with("test1")).cov is False
    warned = [r.getMessage() for r in caplog.records if "detection failed" in r.getMessage()]
    assert len(warned) == 1
    assert "coverage does not walk the built-in 'local' host" in warned[0]
    assert "include_local" not in warned[0]


def test_run_context_logs_on_the_public_otto_context_logger(cov_detection, caplog):
    """The run context's records stay on ``otto.context``, the name users configure."""
    import otto.run_context

    assert otto.run_context.logger.name == "otto.context"
    cov_detection["projects"] = [_CovProject({"hosts": 5})]
    with caplog.at_level(logging.WARNING, logger="otto.context"):
        assert OttoContext(lab=_lab_with("test1")).cov is False
    assert [r.name for r in caplog.records if r.levelno == logging.WARNING] == ["otto.context"]


def test_cov_detection_with_unreachable_projects_is_false(monkeypatch):

    def _unreachable():
        raise RuntimeError("no bootstrap")

    monkeypatch.setattr("otto.bootstrap.bootstrap", _unreachable)
    assert OttoContext(lab=_lab_with("test1")).cov is False


def test_cov_reads_through_a_project_view(cov_detection):
    """The project-scoped view delegates live, so instructions' self.ctx sees it too."""
    ctx = OttoContext(lab=_lab_with("test1"))
    assert ctx.for_project(name="acme").cov is True


# --- open_context makes the CLI's decisions -------------------------------------
#
# The bootstrap result is INSTALLED, the way tests/unit/cli/test_bootstrap_gate.py
# installs it, so each test decides exactly which projects (and which load errors)
# open_context sees. The root conftest's `_restore_composition_state` puts the
# previous result back afterwards.


def _install_result(monkeypatch, *, projects=(), errors=()):
    """Make *projects* and *errors* what ``bootstrap()`` returns for this test.

    Published to the composed-projects catalog too, as a finished ``bootstrap()``
    publishes it, so the readers below the root (the declared entries a lab
    load applies) see the same projects.
    """
    from otto.declared import publish_composed

    bs._reset()
    result = bs.BootstrapResult(
        env=None,
        projects=list(projects),
        errors=list(errors),
        warnings=[],
        ordered_projects=list(projects),  # as bootstrap() fills it, so the real preflight sees them
    )
    publish_composed(result, complete=True)
    return result


def _host(element: str, ip: str) -> dict:
    """One inline lab-json host record, a member of lab ``merged``."""
    return {
        "ip": ip,
        "element": element,
        "creds": [{"login": "u", "password": "p"}],
        "resources": [element],
        "labs": ["merged"],
    }


@pytest.fixture
def installed_projects(monkeypatch):
    """Build a real project from settings + lab files and install it as bootstrap's result."""
    from otto.config.project import Project
    from tests._fixtures.labdata import write_lab_json
    from tests._fixtures.project_scaffold import make_project

    def _install(root: Path, extra: str, labfiles: "dict[str, list[dict]]") -> Project:
        sut = make_project(root, name=root.name, extra=extra)
        for rel, hosts in labfiles.items():
            write_lab_json(root / rel, hosts)
        project = Project(root=sut)
        _install_result(monkeypatch, projects=[project])
        return project

    return _install


def _broken_project(name: str, *, lab_patterns: "list[str] | None" = None):
    """A discovered project whose init failed, and its load error (its [project] parsed)."""

    from otto.config.scope import ProjectScopeConfig

    scope = (
        None
        if lab_patterns is None
        else ProjectScopeConfig(
            lab_patterns=[re.compile(p) for p in lab_patterns], host_patterns=[]
        )
    )
    root = Path(f"/projects/{name}")
    project = fake_project(name, root=root, project_scope=scope)
    return project, bs.DependencyError(str(root), message="dependency 'y' is not satisfied")


@pytest.mark.asyncio
async def test_open_context_builds_the_lab_build_lab_builds(
    tmp_path, installed_projects, monkeypatch
):
    """The lab parity: sources, preferences and placeholders all come from the projects."""
    import otto
    from otto.docker import compose
    from otto.session import build_lab

    placeholder_labs: "list[Lab]" = []
    real_register = compose.register_declared_container_hosts

    def _spy(lab, projects, **kw):
        placeholder_labs.append(lab)
        return real_register(lab, projects, **kw)

    monkeypatch.setattr(compose, "register_declared_container_hosts", _spy)
    project = installed_projects(
        tmp_path / "r1",
        '[[lab.sources]]\nbackend = "json"\npaths = ["lab"]\n'
        '[host_preferences.".*".ssh_options]\nport = 2222\n',
        {"lab/lab.json": [_host("alt1", "10.0.0.1")]},
    )
    expected = build_lab([project], labs=["merged"])
    async with otto.open_context(lab="merged") as ctx:
        assert set(ctx.lab.hosts) == set(expected.hosts)
        assert "alt1" in ctx.lab.hosts  # the project's [[lab.sources]] record
        assert ctx.lab.hosts["alt1"].ssh_options.port == 2222  # the project's [host_preferences]
        # the declared containers were registered on the canonical lab
        assert placeholder_labs[-1] is ctx.unscoped.lab


@pytest.mark.asyncio
async def test_a_combined_lab_string_is_split_before_the_gate(monkeypatch):
    """'a+b': a project matching only b is ACTIVE, so its load error is fatal.

    Unsplit, the one name ``a+b`` fullmatches no pattern, the project reads as
    out of scope, and its error is merely demoted.
    """
    import otto
    from otto.session import ProjectLoadError

    project, error = _broken_project("Project2", lab_patterns=["b"])
    _install_result(monkeypatch, projects=[project], errors=[error])
    with pytest.raises(ProjectLoadError) as exc:
        async with otto.open_context(lab="a+b"):
            pass
    assert exc.value.errors == [error]
    assert try_get_context() is None


@pytest.mark.asyncio
async def test_a_list_of_labs_is_split_like_repeated_lab_flags(monkeypatch):
    """``["a", "b+c"]`` is three labs, as ``--lab a --lab b+c`` is, for the gate and the build."""
    import otto
    from otto.session import projects

    real_check_projects = projects.check_projects
    seen: "dict[str, list[str]]" = {}

    def _check_projects(*, result, labs, selection):
        seen["gate"] = list(labs)
        return real_check_projects(result=result, labs=labs, selection=selection)

    def _build_lab(projects, labs, **_kw):
        seen["build"] = list(labs)
        return _lab_with("test1")

    _install_result(monkeypatch)
    monkeypatch.setattr(projects, "check_projects", _check_projects)
    monkeypatch.setattr("otto.session.lab.build_lab", _build_lab)
    async with otto.open_context(lab=["a", "b+c"]):
        pass
    assert seen == {"gate": ["a", "b", "c"], "build": ["a", "b", "c"]}


@pytest.mark.asyncio
async def test_a_lab_object_still_runs_the_gate(monkeypatch):
    """Labs come from component_names; a broken active project refuses."""
    import otto
    from otto.session import ProjectLoadError

    project, error = _broken_project("Project2", lab_patterns=["t"])
    _install_result(monkeypatch, projects=[project], errors=[error])
    with pytest.raises(ProjectLoadError) as exc:
        async with otto.open_context(lab=_lab_with("test1")):
            pass
    assert exc.value.errors == [error]
    assert try_get_context() is None


@pytest.mark.asyncio
async def test_a_lab_objects_component_names_are_the_gates_labs(monkeypatch, caplog):
    """A project out of scope for every component of the Lab is demoted, not fatal.

    With no labs at all the gate cannot prove the project inactive, so this
    passes only if the gate was handed the Lab's ``component_names``.
    """
    import otto

    project, error = _broken_project("Project2", lab_patterns=["elsewhere"])
    _install_result(monkeypatch, projects=[project], errors=[error])
    lab = _lab_with("test1")
    with caplog.at_level(logging.WARNING, logger="otto.context"):
        async with otto.open_context(lab=lab) as ctx:
            assert ctx.unscoped.lab is lab
    assert "inactive for this run (not applicable to lab(s) [t])" in caplog.text


@pytest.mark.asyncio
async def test_a_demoted_error_is_logged_not_raised(caplog, monkeypatch):
    import otto

    project, error = _broken_project("Project2")
    _install_result(monkeypatch, projects=[project], errors=[error])
    with caplog.at_level(logging.WARNING, logger="otto.context"):
        async with otto.open_context(lab=_lab_with("test1"), exclude_projects=["Project2"]) as ctx:
            assert ctx.exclude_projects == ("project2",)
    assert "inactive for this run (exclude_projects project2)" in caplog.text


@pytest.mark.asyncio
async def test_the_selected_projects_reach_the_context(monkeypatch):
    """``include_projects`` is normalised and carried on the context, as the CLI carries ``-I``."""
    import otto

    project, _ = _broken_project("My_Project")
    _install_result(monkeypatch, projects=[project])
    async with otto.open_context(lab=_lab_with("test1"), include_projects=["My_Project"]) as ctx:
        assert (ctx.include_projects, ctx.exclude_projects) == (("my-project",), ())


@pytest.mark.asyncio
async def test_an_unknown_project_is_refused(monkeypatch):
    import otto
    from otto.session import ProjectSelectionError

    project, _ = _broken_project("Project2")
    _install_result(monkeypatch, projects=[project])
    with pytest.raises(ProjectSelectionError) as exc:
        async with otto.open_context(lab=_lab_with("test1"), include_projects=["nope"]):
            pass
    assert (exc.value.kind, exc.value.field, exc.value.names) == (
        "unknown",
        "include_projects",
        ["nope"],
    )
    assert try_get_context() is None


@pytest.mark.asyncio
async def test_a_dependency_refusal_resets_the_context(monkeypatch):
    """The check runs with the context installed, and a refusal uninstalls it."""
    import otto
    from otto.session import DependencyRefusedError

    seen = []

    def _refuse(ctx):
        seen.append(try_get_context() is ctx)
        raise DependencyRefusedError([])

    _install_result(monkeypatch)
    monkeypatch.setattr("otto.session.dependencies.check_dependencies", _refuse)
    with pytest.raises(DependencyRefusedError):
        async with otto.open_context(lab=_lab_with("test1")):
            pass
    assert seen == [True]
    assert try_get_context() is None


@pytest.mark.asyncio
async def test_dependency_warnings_are_logged(monkeypatch, caplog):
    import otto

    warning = "project 'r' requires 'x' — not satisfied, but r is inactive for this run"
    _install_result(monkeypatch)
    monkeypatch.setattr("otto.session.dependencies.check_dependencies", lambda ctx: [warning])
    with caplog.at_level(logging.WARNING, logger="otto.context"):
        async with otto.open_context(lab=_lab_with("test1")):
            pass
    assert warning in caplog.text


def test_open_context_has_no_search_paths():
    import inspect

    import otto

    assert "search_paths" not in inspect.signature(otto.open_context.__wrapped__).parameters


# --- open_context selects the product variant, as --field/--debug do ----------


@pytest.mark.asyncio
async def test_the_variant_is_set_for_the_lab_build_and_the_body(monkeypatch):
    """``variant="field"`` is active when the lab is built and inside the body."""
    import otto
    from otto.context import variant

    seen_at_build = []

    def _build_lab(projects, labs, **_kw):
        seen_at_build.append(variant())
        return _lab_with("test1")

    _install_result(monkeypatch)
    monkeypatch.setattr("otto.session.lab.build_lab", _build_lab)
    async with otto.open_context(lab="test1", variant="field"):
        assert variant() == "field"
    assert seen_at_build == ["field"]
    assert variant() == "debug"


@pytest.mark.asyncio
async def test_the_variant_is_restored_when_the_body_raises(monkeypatch):
    import otto
    from otto.context import variant

    seen = []

    async def _body_raises():
        async with otto.open_context(lab=_lab_with("test1"), variant="field"):
            seen.append(variant())
            raise RuntimeError("body")

    _install_result(monkeypatch)
    with pytest.raises(RuntimeError, match="body"):
        await _body_raises()
    assert seen == ["field"]
    assert variant() == "debug"


@pytest.mark.asyncio
async def test_the_variant_is_restored_when_setup_refuses(monkeypatch):
    import otto
    from otto.context import variant
    from otto.session import ProjectSelectionError

    project, _ = _broken_project("Project2")
    _install_result(monkeypatch, projects=[project])
    with pytest.raises(ProjectSelectionError):
        async with otto.open_context(
            lab=_lab_with("test1"), include_projects=["nope"], variant="field"
        ):
            pass
    assert variant() == "debug"
    assert try_get_context() is None


@pytest.mark.asyncio
async def test_the_variant_restores_the_previous_value_not_the_default(monkeypatch):
    """A caller's own ``set_variant`` is what an exit returns to."""
    import otto
    from otto.context import reset_variant, set_variant, variant

    _install_result(monkeypatch)
    token = set_variant(value="field")
    try:
        async with otto.open_context(lab=_lab_with("test1"), variant="debug"):
            assert variant() == "debug"
        assert variant() == "field"
    finally:
        reset_variant(token=token)


@pytest.mark.asyncio
async def test_no_variant_keeps_the_one_already_set(monkeypatch):
    import otto
    from otto.context import reset_variant, set_variant, variant

    _install_result(monkeypatch)
    token = set_variant(value="field")
    try:
        async with otto.open_context(lab=_lab_with("test1")):
            assert variant() == "field"
        assert variant() == "field"
    finally:
        reset_variant(token=token)


@pytest.mark.asyncio
async def test_an_invalid_variant_refuses_before_anything_runs(monkeypatch):
    import otto
    from otto.context import variant

    calls = []
    monkeypatch.setattr(bs, "bootstrap", lambda: calls.append("bootstrap"))
    with pytest.raises(ValueError, match="variant must be 'debug' or 'field'"):
        async with otto.open_context(lab=_lab_with("test1"), variant="release"):  # type: ignore[arg-type]
            pass
    assert calls == []
    assert variant() == "debug"
    assert try_get_context() is None


# --- open_context applies the reservation gate ----------------------------------


def _reservations_project(tmp_path, holdings: "dict[str, list[str]]"):
    """A project whose [reservations] is the JSON backend over *holdings* (user -> resources)."""
    import json

    path = tmp_path / "reservations.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "reservations": [
                    {"user": user, "resources": resources} for user, resources in holdings.items()
                ],
            }
        )
    )
    return fake_project(
        "res",
        root=tmp_path,
        settings={"reservations": {"backend": "json", "json": {"path": str(path)}}},
    )


def _lab_needing(*resources):
    lab = _lab_with("test1")  # Lab is a mutable dataclass
    lab.resources = set(resources)
    return lab


def _as_user(monkeypatch, name: str) -> None:
    # getpass.getuser() reads LOGNAME first, then USER.
    monkeypatch.setenv("LOGNAME", name)
    monkeypatch.setenv("USER", name)


@pytest.mark.asyncio
async def test_open_context_refuses_an_unheld_resource_with_its_report(tmp_path, monkeypatch):
    import otto
    from otto.reservations import MissingReservationError

    _install_result(monkeypatch, projects=[_reservations_project(tmp_path, {"bob": ["rack1"]})])
    _as_user(monkeypatch, "alice")
    with pytest.raises(MissingReservationError) as exc:
        async with otto.open_context(lab=_lab_needing("rack1")):
            pass
    assert [m.resource for m in exc.value.report.missing] == ["rack1"]
    assert try_get_context() is None


@pytest.mark.asyncio
async def test_open_context_passes_when_held_and_holder_changes_who_is_checked(
    tmp_path, monkeypatch
):
    import otto

    _install_result(monkeypatch, projects=[_reservations_project(tmp_path, {"bob": ["rack1"]})])
    _as_user(monkeypatch, "alice")
    async with otto.open_context(lab=_lab_needing("rack1"), holder="bob") as ctx:
        assert ctx.lab.name


@pytest.mark.asyncio
async def test_an_empty_holder_is_no_holder(tmp_path, monkeypatch, caplog):
    import otto

    _install_result(monkeypatch, projects=[_reservations_project(tmp_path, {"alice": ["rack1"]})])
    _as_user(monkeypatch, "alice")
    with caplog.at_level(logging.INFO, logger="otto.context"):
        # "" falls back to the invoking user (alice, who holds rack1), not a user named "".
        async with otto.open_context(lab=_lab_needing("rack1"), holder=""):
            pass
    assert "acting as" not in caplog.text


@pytest.mark.asyncio
async def test_a_holder_is_logged_as_the_identity_acted_as(tmp_path, monkeypatch, caplog):
    import otto

    _install_result(monkeypatch, projects=[_reservations_project(tmp_path, {"bob": ["rack1"]})])
    _as_user(monkeypatch, "alice")
    with caplog.at_level(logging.INFO, logger="otto.context"):
        async with otto.open_context(lab=_lab_needing("rack1"), holder="bob"):
            pass
    messages = [r.getMessage() for r in caplog.records]
    assert "reservations: acting as 'bob' (holder=)" in messages


@pytest.mark.asyncio
async def test_skip_builds_no_backend_and_logs_the_warning(tmp_path, monkeypatch, caplog):
    import otto
    from otto.reservations import factory

    calls = []

    def _never(*a, **k):
        calls.append(True)
        raise AssertionError("no backend may be built under skip")

    monkeypatch.setattr(factory, "build_backend", _never)
    _install_result(monkeypatch, projects=[_reservations_project(tmp_path, {})])
    with caplog.at_level(logging.WARNING):
        async with otto.open_context(lab=_lab_needing("rack1"), skip_reservation_check=True):
            pass
    assert calls == []
    assert "skipped" in caplog.text.lower()


@pytest.mark.asyncio
async def test_dry_run_is_gated_too(tmp_path, monkeypatch):
    import otto
    from otto.reservations import MissingReservationError

    _install_result(monkeypatch, projects=[_reservations_project(tmp_path, {})])
    with pytest.raises(MissingReservationError):
        async with otto.open_context(lab=_lab_needing("rack1"), dry_run=True):
            pass


@pytest.mark.asyncio
async def test_no_reservations_table_is_a_no_op(monkeypatch):
    import otto

    _install_result(monkeypatch, projects=[fake_project("plain")])
    async with otto.open_context(lab=_lab_needing("rack1")):
        pass


@pytest.mark.asyncio
async def test_an_unbuildable_backend_refuses_before_any_context(tmp_path, monkeypatch):
    import otto
    from otto.context import variant
    from otto.models.base import OttoModel
    from otto.reservations import ReservationBackendError, register_reservation_backend

    class _NoKeys(OttoModel, frozen=True):
        pass

    def _boom(c):
        raise TypeError("cannot connect")

    register_reservation_backend("boom", config=_NoKeys, factory=_boom)
    project = fake_project("res", root=tmp_path, settings={"reservations": {"backend": "boom"}})
    _install_result(monkeypatch, projects=[project])
    installed = []
    real_set_context = set_context
    monkeypatch.setattr(
        "otto.run_context.set_context", lambda ctx: installed.append(ctx) or real_set_context(ctx)
    )
    before = variant()
    with pytest.raises(ReservationBackendError):
        async with otto.open_context(lab=_lab_needing("rack1"), variant="field"):
            pass
    assert installed == []
    assert try_get_context() is None
    assert variant() == before


@pytest.mark.asyncio
async def test_a_backend_failing_at_query_time_uninstalls_the_context(tmp_path, monkeypatch):
    import otto
    from otto.context import variant
    from otto.reservations import ReservationBackendError

    project = _reservations_project(tmp_path, {})
    (tmp_path / "reservations.json").write_text("{not json")
    _install_result(monkeypatch, projects=[project])
    installed = []
    real_set_context = set_context
    monkeypatch.setattr(
        "otto.run_context.set_context", lambda ctx: installed.append(ctx) or real_set_context(ctx)
    )
    before = variant()
    with pytest.raises(ReservationBackendError):
        async with otto.open_context(lab=_lab_needing("rack1"), variant="field"):
            pass
    assert len(installed) == 1
    assert try_get_context() is None
    assert variant() == before


def _owner_of_test1(host_pattern: str):
    """A project whose [project] scope claims the hosts matching *host_pattern*."""
    from otto.config.scope import ProjectScopeConfig

    scope = ProjectScopeConfig(
        lab_patterns=[re.compile(".*")], host_patterns=[re.compile(host_pattern)]
    )
    return fake_project("owner", root=Path("/projects/owner"), project_scope=scope)


def _lab_whose_test1_needs_slot():
    lab = _lab_with("test1")
    lab.hosts["test1"].resources = {"slot"}
    return lab


@pytest.mark.asyncio
async def test_exclude_projects_narrows_the_reservation_requirement(tmp_path, monkeypatch):
    """An excluded project's hosts leave play, so their resources leave the requirement.

    Without the exclusion the same run refuses on ``slot``, so the pass below is
    the switch's doing and not a requirement that was never there.
    """
    import otto
    from otto.reservations import MissingReservationError

    _as_user(monkeypatch, "alice")
    res = _reservations_project(tmp_path, {"bob": ["slot"]})
    _install_result(monkeypatch, projects=[res, _owner_of_test1("test1")])

    with pytest.raises(MissingReservationError) as exc:
        async with otto.open_context(lab=_lab_whose_test1_needs_slot()):
            pass
    assert [m.resource for m in exc.value.report.missing] == ["slot"]

    async with otto.open_context(lab=_lab_whose_test1_needs_slot(), exclude_projects=["owner"]):
        pass
