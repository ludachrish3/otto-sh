import contextlib
import sys
from datetime import timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from otto.host import UnixHost
from otto.host.element import Element
from otto.host.login_proxy import Cred
from otto.models import MetricPoint
from otto.monitor.collector import MetricCollector
from otto.suite.plugin import OttoPlugin
from otto.suite.run import ASYNCIO_LOOP_ARGS
from tests.unit.suite._inner import INNER_ARGS

pytest_plugins = ["pytester"]

SUT_DIR = Path("/sut/project1/tests")


def make_plugin(*roots: Path) -> OttoPlugin:
    return OttoPlugin(project_test_dirs=list(roots))


def ignore(plugin: OttoPlugin, path: Path) -> bool | None:
    return plugin.pytest_ignore_collect(path, MagicMock())


def _make_host(host_id: str = "router1") -> UnixHost:
    """A real (unconnected — no I/O at construction) UnixHost.

    ``--monitor``'s session fixture now unconditionally builds a
    :func:`~otto.monitor.session.snapshot_lab` snapshot (spec 2026-07-12), and
    ``HostSnapshot``'s fields are real ``str``s — a bare ``MagicMock(spec=
    UnixHost)`` fails that pydantic validation because its unset attributes
    (``element``, ``ip``, ...) are auto-vivified ``Mock`` objects, not
    strings. A plain-element host slugs its ``id`` to itself (see
    ``otto.host.remote_host.make_host_id``), so ``element=host_id`` also
    pins ``host.id == host_id`` for tests that assert on it.
    """
    return UnixHost(
        ip="10.0.0.1", element=Element(name=host_id), creds=[Cred(login="admin", password="secret")]
    )


def test_no_project_test_dirs_allows_any_path():
    plugin = OttoPlugin()
    assert ignore(plugin, Path("/anywhere/test_foo.py")) is None


def test_ignores_path_outside_project_test_dirs():
    plugin = make_plugin(SUT_DIR)
    assert ignore(plugin, Path("/other/tests/test_foo.py")) is True


def test_allows_file_inside_project_test_dir():
    plugin = make_plugin(SUT_DIR)
    assert ignore(plugin, SUT_DIR / "test_example.py") is None


def test_allows_project_test_dir_itself():
    plugin = make_plugin(SUT_DIR)
    assert ignore(plugin, SUT_DIR) is None


def test_allows_ancestor_of_project_test_dir():
    plugin = make_plugin(SUT_DIR)
    assert ignore(plugin, Path("/sut/project1")) is None
    assert ignore(plugin, Path("/sut")) is None


def test_allows_nested_path_inside_project_test_dir():
    plugin = make_plugin(SUT_DIR)
    assert ignore(plugin, SUT_DIR / "subdir" / "test_deep.py") is None


def test_multiple_project_test_dirs_either_allows():
    sut1 = Path("/sut/project1/tests")
    sut2 = Path("/sut/project2/tests")
    plugin = make_plugin(sut1, sut2)
    assert ignore(plugin, sut1 / "test_a.py") is None
    assert ignore(plugin, sut2 / "test_b.py") is None
    assert ignore(plugin, Path("/sut/project3/tests/test_c.py")) is True


# ── --monitor session lifecycle ──────────────────────────────────────────────


class _FixtureRunner:
    """Drive :meth:`OttoPlugin.session_monitor`, the body of ``_otto_session_monitor``.

    The fixture only enters it for the session, so entering and leaving it
    here runs the whole collector lifecycle without pytest's fixture machinery.
    """

    @staticmethod
    async def setup(plugin: OttoPlugin):
        monitor = plugin.session_monitor()
        await monitor.__aenter__()
        return monitor

    @staticmethod
    async def teardown(monitor):
        await monitor.__aexit__(None, None, None)


@pytest.mark.asyncio
async def test_session_monitor_disabled_is_noop():
    """When ``--monitor`` is off the fixture must not touch hosts or write files."""
    plugin = OttoPlugin(monitor=False)
    with (
        patch("otto.fleet.all_hosts") as p_hosts,
        patch("otto.monitor.factory.build_monitor_collector") as p_build,
    ):
        gen = await _FixtureRunner.setup(plugin)
        await _FixtureRunner.teardown(gen)
    p_hosts.assert_not_called()
    p_build.assert_not_called()


# ── --monitor-hosts: three emptinesses, three texts ─────────────────────────

# THE SAME DISCIPLINE `otto monitor` KEEPS (selection and refusals live in the
# monitor library: otto.monitor.live and MonitorSession). A `--monitor-hosts`
# run that collects nothing ends up in exactly one of three states, and the
# user must be able to tell which from the text:
#
# 1. the pattern fullmatched nothing        -> EmptySelectionError (regex)
# 2. every match was flag-excluded          -> EmptySelectionError (flag)
# 3. hosts WERE selected, none monitorable  -> NoMonitorableHostsError
#
# All three stop the run with the error's own message and a usage-error exit,
# no traceback, rather than erroring one fixture per test. The third must not
# blame the regex: reaching it PROVES the regex matched.

_INNER_SUITE = """\
def test_one():
    assert True
"""


def _inner_run(pytester, plugin, hosts):
    """Run a one-test session under *plugin*, with ``all_hosts`` answering *hosts*.

    *hosts* is either a list to yield or an exception to raise from INSIDE the
    generator — which is where the real ``all_hosts`` raises it, at the first
    ``next()``, so a guard around the call alone would not catch it. The two
    doubles are written separately for exactly that reason: one has to BE a
    generator function, and folding the yield into the other would make its
    ``return iter(hosts)`` a ``StopIteration`` value nobody sees.
    """
    if isinstance(hosts, BaseException):

        def _all_hosts(*args, **kwargs):
            del args, kwargs
            raise hosts
            yield  # pragma: no cover — unreachable; makes this a generator function

    else:

        def _all_hosts(*args, **kwargs):
            del args, kwargs
            return iter(hosts)

    pytester.makepyfile(test_inner=_INNER_SUITE)
    with (
        patch("otto.fleet.all_hosts", _all_hosts),
        patch("otto.fleet.get_lab", return_value=MagicMock(links=[])),
    ):
        return pytester.runpytest_inprocess(*INNER_ARGS, plugins=[plugin])


def test_monitor_hosts_matching_nothing_stops_the_run_with_one_line(pytester):
    """A stale ``--monitor-hosts`` regex fails LOUD, framed — never a fixture traceback.

    Post-D6 the fleet surface refuses an empty selection instead of yielding
    nothing, and that refusal was escaping a session-scoped fixture raw: a
    traceback through pytest-asyncio's internals, repeated for every test in
    the session, for what is a one-line mistake in the invocation. The user
    asked for a monitored run over hosts that do not exist; the honest outcome
    is to stop and say so, in the error's own words.
    """
    from otto.config.scope import EmptySelectionError

    result = _inner_run(
        pytester,
        OttoPlugin(monitor=True, monitor_hosts="sensor"),
        EmptySelectionError("sensor", base_size=3),
    )

    assert result.ret == pytest.ExitCode.USAGE_ERROR
    out = " ".join(result.outlines)
    assert "--monitor-hosts" in out
    assert "fullmatches none of the 3 host(s)" in out
    assert "'sensor.*'" in out  # the wildcard to add
    assert "Traceback" not in out
    assert "no tests ran" in out


def test_monitor_hosts_hidden_by_a_flag_says_the_regex_is_correct(pytester):
    """The other EmptySelectionError, and it must arrive with its own text intact.

    A pattern that MATCHED and was then emptied by a membership flag needs the
    opposite advice from one that matched nothing — widening it changes
    nothing — so the framing must not flatten the two into one message.
    """
    from otto.config.scope import EmptySelectionError

    result = _inner_run(
        pytester,
        OttoPlugin(monitor=True, monitor_hosts="box.*"),
        EmptySelectionError(
            "box.*", base_size=3, excluded_by=["include_containers"], matched_size=2
        ),
    )

    assert result.ret == pytest.ExitCode.USAGE_ERROR
    out = " ".join(result.outlines)
    assert "--monitor-hosts" in out
    assert "--monitor-hosts: pattern 'box.*' fullmatches 2 of the 3 host(s)" in out
    assert "this command does not walk container hosts" in out
    assert "The regex is correct" in out
    # A CLI user has no keyword argument to pass.
    assert "include_containers" not in out


def test_selected_but_unmonitorable_hosts_blame_the_hosts_not_the_regex(pytester):
    """The surviving false blame, fixed: reaching this branch PROVES the regex matched.

    ``no hosts matching "X"`` was the old label, and after the D6 guard landed
    it could only fire here — where the pattern matched and every match was
    unmonitorable. It sent the reader to widen a regex that was already right,
    past the real cause. The truthful message names the hosts and the reason,
    and the run STOPS: the user asked for a monitored run this lab cannot give.
    """
    from otto.host.factory import create_host_from_dict

    # Through the factory, like the monitor CLI's twin test: a MagicMock would
    # answer the production predicate (``is_monitorable``: a Unix host, or one
    # with an ``snmp`` block) however the
    # test wanted, and prove nothing about a real console host.
    board = create_host_from_dict(
        {"os_type": "zephyr", "ip": "10.0.0.9", "board": "mps2"}, element=Element(name="board")
    )
    result = _inner_run(pytester, OttoPlugin(monitor=True, monitor_hosts="board.*"), [board])

    assert result.ret == pytest.ExitCode.USAGE_ERROR
    out = " ".join(result.outlines)
    assert "--monitor: 1 host(s) selected, but none of them can be monitored" in out
    assert board.id in out
    assert "board.*" not in out  # the retracted claim: the regex is innocent here


@pytest.mark.asyncio
async def test_session_monitor_an_empty_lab_stops_the_run(tmp_path):
    """A lab with no hosts stops the run with a usage error; nothing built, nothing written."""
    from _pytest.outcomes import Exit

    plugin = OttoPlugin(monitor=True, monitor_output=tmp_path / "m.json")
    with (
        patch("otto.fleet.all_hosts", return_value=iter([])) as p_hosts,
        patch("otto.monitor.factory.build_monitor_collector") as p_build,
        pytest.raises(Exit) as excinfo,
    ):
        await _FixtureRunner.setup(plugin)
    assert excinfo.value.returncode == pytest.ExitCode.USAGE_ERROR
    assert "--monitor: No hosts available in the active lab" in excinfo.value.msg
    p_hosts.assert_called_once()
    p_build.assert_not_called()
    assert not (tmp_path / "m.json").exists()


@pytest.mark.asyncio
async def test_session_monitor_a_pattern_matching_nothing_stops_the_run(tmp_path):
    """The EmptySelectionError branch, driven straight at the fixture."""
    from _pytest.outcomes import Exit

    from otto.config.scope import EmptySelectionError

    plugin = OttoPlugin(monitor=True, monitor_hosts="will-not-match")

    def _refuse(*_a, **_kw):
        raise EmptySelectionError("will-not-match", base_size=3)
        yield  # pragma: no cover — makes this a generator, like the real all_hosts

    with (
        patch("otto.fleet.all_hosts", _refuse),
        pytest.raises(Exit) as excinfo,
    ):
        await _FixtureRunner.setup(plugin)
    assert excinfo.value.returncode == pytest.ExitCode.USAGE_ERROR
    assert excinfo.value.msg.startswith("--monitor-hosts: ")
    assert "will-not-match" in excinfo.value.msg


@pytest.mark.asyncio
async def test_monitor_output_json_follows_the_umask(tmp_path):
    """``otto test --monitor-output x.json`` is created as the umask allows, never 0600."""
    import stat

    from tests._fixtures.umask import umask

    out_path = tmp_path / "monitor.json"
    plugin = OttoPlugin(monitor=True, monitor_interval=1.0, monitor_output=out_path)
    with (
        umask(0o022),
        patch("otto.fleet.all_hosts", return_value=iter([_make_host("router1")])),
        patch("otto.fleet.get_lab", return_value=MagicMock(links=[])),
        patch(
            "otto.monitor.factory.build_monitor_collector",
            return_value=MetricCollector(targets=[]),
        ),
    ):
        gen = await _FixtureRunner.setup(plugin)
        await _FixtureRunner.teardown(gen)
    assert stat.S_IMODE(out_path.stat().st_mode) == 0o644


@pytest.mark.asyncio
async def test_session_monitor_publishes_collector_and_exports_json(tmp_path):
    """When enabled with hosts, the fixture must:
    - publish the collector on the plugin for per-test fixtures to find
    - export a format:1 monitor document (with a session) when monitor_output
      has a non-.db suffix
    - stamp that session's end on a clean teardown (a null end is the
      producer's deliberate crash marker; see test_export_producer.py)
    - clear the plugin's collector slot on teardown
    """
    from otto.models import MonitorExport

    out_path = tmp_path / "monitor.json"
    plugin = OttoPlugin(
        monitor=True,
        monitor_interval=1.0,
        monitor_output=out_path,
    )

    fake_host = _make_host("router1")
    # A REAL (empty) collector: build_live_export() calls its get_series()/
    # get_events()/get_meta_model()/etc for real, and a MagicMock's
    # auto-vivified return values fail those reshapes' pydantic validation.
    real_collector = MetricCollector(targets=[])

    with (
        patch("otto.fleet.all_hosts", return_value=iter([fake_host])),
        patch("otto.fleet.get_lab", return_value=MagicMock(links=[])),
        patch(
            "otto.monitor.factory.build_monitor_collector", return_value=real_collector
        ) as p_build,
    ):
        gen = await _FixtureRunner.setup(plugin)
        # Teardown runs even when the assert fails, so a wrong collector never
        # outlives this test on the plugin.
        try:
            # While the fixture body is suspended at yield the slot is set.
            assert plugin.session_monitor_collector is real_collector
        finally:
            await _FixtureRunner.teardown(gen)

    # Build was invoked with the host list; db is None for .json output.
    assert p_build.call_args.kwargs["db"] is None
    # Verify the actual artifact — not a mock-call assertion: it must parse
    # as a format:1 MonitorExport carrying exactly one (this run's) session.
    export = MonitorExport.model_validate_json(out_path.read_text())
    assert export.format == 1
    assert len(export.sessions) == 1
    assert export.sessions[0].end is not None, "a clean teardown left the session's end unstamped"
    assert plugin.session_monitor_collector is None


@pytest.mark.asyncio
async def test_session_monitor_db_output_persists_real_lab_and_meta(tmp_path):
    """A ``.db`` output writes a session row carrying the REAL lab AND meta.

    Asserts on the persisted artifact (round-tripped back out via
    ``build_db_export``), not on the ``MetricDB``'s constructor args: an
    empty ``meta_json`` would render a DB-backed suite run with no chart
    specs and no units — the same degradation an empty ``chart_map`` caused
    (see otto.monitor.export / web/src/data/seriesTree.ts).

    Deliberately drives the REAL factory (no ``build_monitor_collector``
    patch) so the collector under test is the one the plugin actually
    builds: its parser catalog is what populates ``meta``, and a MagicMock
    would prove nothing about it. ``init_db()`` is awaited by hand because
    the session fixture does not drive ``run()`` (the class-scoped fixture
    does) — that is what INSERTs the session row.

    Also asserts the teardown stamps ``end`` on a clean run. Checked via
    ``read_sessions()``'s RAW row, not ``build_db_export()``'s reshaped
    ``SessionRecord``: the producer's ``_fallback_end`` deliberately papers
    over a null ``end`` (falling back to the last metric's timestamp, or —
    as here, where no tick ever ran — the session's own ``start``), so
    ``SessionRecord.end`` is NEVER ``None`` and can't tell a finalized
    session from a crashed one. Only the archive's own column can.
    """
    from otto.monitor.db import read_sessions
    from otto.monitor.export import build_db_export

    out_path = tmp_path / "monitor.db"
    plugin = OttoPlugin(monitor=True, monitor_interval=3.0, monitor_output=out_path)

    with (
        patch("otto.fleet.all_hosts", return_value=iter([_make_host("router1")])),
        patch("otto.fleet.get_lab", return_value=MagicMock(links=[])),
    ):
        gen = await _FixtureRunner.setup(plugin)
        try:
            collector = plugin.session_monitor_collector
            assert collector is not None
            await collector.init_db()  # session row INSERTed here
        finally:
            # collector.close() closes the DB and the slot is cleared,
            # even when an assert above fails.
            await _FixtureRunner.teardown(gen)

    (session,) = build_db_export(str(out_path)).sessions
    # lab: the real snapshot, not "{}"
    assert [h.id for h in session.lab.hosts] == ["router1"]
    # meta: the real parser catalog, not "{}" — chart specs carry the units
    # and grouping the review shell renders from.
    assert session.meta.charts, "session meta persisted with no chart specs"
    assert "CPU" in [c.chart for c in session.meta.charts]
    assert session.meta.tabs, "session meta persisted with no tabs"
    # meta.interval: --monitor-interval, threaded through explicitly. The
    # collector has not run() at meta-write time, so its own recorded interval
    # is still None — a null here would persist forever and leave the replayed
    # session's derived health unresolvable (web/src/data/health.ts).
    assert session.meta.interval == 3.0
    # end: a clean teardown must stamp the RAW column, not rely on the
    # producer's crash-tolerant fallback to paper over a null one.
    (raw_session,) = read_sessions(str(out_path))
    assert raw_session.end is not None, "a clean teardown left the session's end unstamped"
    assert plugin.session_monitor_collector is None


@pytest.mark.asyncio
async def test_session_monitor_does_not_start_run_task(tmp_path):
    """Regression: the session fixture must not start ``collector.run()``.

    The class-scoped fixture is responsible for the run task; a second task
    started here would collect every metric twice.
    """
    plugin = OttoPlugin(
        monitor=True,
        monitor_output=tmp_path / "monitor.json",
    )
    fake_host = _make_host("router1")
    # A real (empty) collector — see test_session_monitor_publishes_collector_
    # and_exports_json for why a MagicMock can't stand in here (the .json
    # output branch calls build_live_export() for real) — with .run swapped
    # for a spy so this test can assert it was never awaited.
    real_collector = MetricCollector(targets=[])
    real_collector.run = AsyncMock()  # type: ignore[method-assign]

    with (
        patch("otto.fleet.all_hosts", return_value=iter([fake_host])),
        patch("otto.fleet.get_lab", return_value=MagicMock(links=[])),
        patch("otto.monitor.factory.build_monitor_collector", return_value=real_collector),
    ):
        gen = await _FixtureRunner.setup(plugin)
        await _FixtureRunner.teardown(gen)

    real_collector.run.assert_not_awaited()
    real_collector.run.assert_not_called()


@pytest.mark.asyncio
async def test_session_monitor_samples_an_snmp_only_host(tmp_path):
    """#504: the suite collector takes SNMP hosts, as otto monitor does."""
    from otto.host.factory import create_host_from_dict

    snmp_host = create_host_from_dict(
        {
            "ip": "192.0.2.1",
            "os_type": "embedded",
            "command_frame": "zephyr",
            "snmp": {"oids": ["1.3.6.1.2.1.1.3.0"]},
        },
        element=Element(name="z1"),
    )
    plugin = OttoPlugin(monitor=True, monitor_interval=1.0, monitor_output=tmp_path / "m.json")
    with (
        patch("otto.fleet.all_hosts", return_value=iter([snmp_host])),
        patch("otto.fleet.get_lab", return_value=MagicMock(links=[])),
    ):
        gen = await _FixtureRunner.setup(plugin)
        try:
            collector = plugin.session_monitor_collector
            assert collector is not None
            assert collector._targets[0].snmp is not None
        finally:
            await _FixtureRunner.teardown(gen)


@pytest.mark.asyncio
async def test_session_monitor_db_output_honours_an_upper_case_suffix(tmp_path):
    """Regression guard: --monitor-output RUN.DB archives to SQLite, never JSON in a .DB file."""
    from otto.monitor.db import read_sessions

    out = tmp_path / "RUN.DB"
    plugin = OttoPlugin(monitor=True, monitor_interval=1.0, monitor_output=out)
    with (
        patch("otto.fleet.all_hosts", return_value=iter([_make_host("router1")])),
        patch("otto.fleet.get_lab", return_value=MagicMock(links=[])),
    ):
        gen = await _FixtureRunner.setup(plugin)
        await _FixtureRunner.teardown(gen)
    (session,) = read_sessions(str(out))
    assert session.end is not None


@pytest.mark.asyncio
async def test_session_monitor_leaves_the_hosts_logging_alone(tmp_path):
    """Regression guard: the lab's shared host objects keep their logging mode."""
    from otto.logger.mode import LogMode

    host = _make_host("router1")
    host.log = LogMode.NORMAL
    plugin = OttoPlugin(monitor=True, monitor_interval=1.0, monitor_output=tmp_path / "m.json")
    with (
        patch("otto.fleet.all_hosts", return_value=iter([host])),
        patch("otto.fleet.get_lab", return_value=MagicMock(links=[])),
    ):
        gen = await _FixtureRunner.setup(plugin)
        try:
            assert host.log is LogMode.NORMAL
        finally:
            await _FixtureRunner.teardown(gen)


@pytest.mark.asyncio
async def test_session_monitor_snapshots_the_labs_declared_links(tmp_path):
    """The lab's declared links between selected hosts reach the export's lab snapshot."""
    import json

    from otto.link.model import Link, LinkEndpoint

    out = tmp_path / "m.json"
    declared = Link(a=LinkEndpoint(host="r1"), b=LinkEndpoint(host="r2"), name="uplink")
    plugin = OttoPlugin(monitor=True, monitor_interval=1.0, monitor_output=out)
    with (
        patch(
            "otto.fleet.all_hosts",
            return_value=iter([_make_host("r1"), _make_host("r2")]),
        ),
        patch("otto.fleet.get_lab", return_value=MagicMock(links=[declared])),
    ):
        gen = await _FixtureRunner.setup(plugin)
        await _FixtureRunner.teardown(gen)
    links = json.loads(out.read_text())["sessions"][0]["lab"]["links"]
    assert [link["name"] for link in links] == ["uplink"]


@pytest.mark.asyncio
async def test_session_monitor_closes_the_selected_hosts_at_teardown(tmp_path):
    """The session owns the lab's host connections for the run: teardown closes them."""
    host = _make_host("router1")
    host.close = AsyncMock()  # type: ignore[method-assign]
    plugin = OttoPlugin(monitor=True, monitor_interval=1.0, monitor_output=tmp_path / "m.json")
    with (
        patch("otto.fleet.all_hosts", return_value=iter([host])),
        patch("otto.fleet.get_lab", return_value=MagicMock(links=[])),
    ):
        gen = await _FixtureRunner.setup(plugin)
        host.close.assert_not_awaited()
        await _FixtureRunner.teardown(gen)
    host.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_session_monitor_clears_the_collector_slot_when_finish_raises(tmp_path):
    """A failing export must not leave a dead collector published on the plugin."""
    plugin = OttoPlugin(monitor=True, monitor_interval=1.0, monitor_output=tmp_path / "m.json")
    with (
        patch("otto.fleet.all_hosts", return_value=iter([_make_host("router1")])),
        patch("otto.fleet.get_lab", return_value=MagicMock(links=[])),
        patch(
            "otto.monitor.session.MonitorSession.finish",
            new=AsyncMock(side_effect=RuntimeError("export failed")),
        ),
    ):
        monitor = await _FixtureRunner.setup(plugin)
        assert plugin.session_monitor_collector is not None
        with pytest.raises(RuntimeError, match="export failed"):
            await _FixtureRunner.teardown(monitor)
    assert plugin.session_monitor_collector is None


# ── --monitor class-scoped run task ─────────────────────────────────────────


class _ClassFixtureRunner:
    """Drive the class-scoped ``_otto_class_monitor_task`` fixture directly.

    The fixture is a staticmethod that reads its plugin from
    ``request.config.stash[otto_plugin_key]`` (a class-scoped instance method
    is deprecated in pytest 9.1), so the driver hands it a request double
    carrying exactly that stash entry.
    """

    @staticmethod
    async def setup(plugin: OttoPlugin):
        from otto.suite.plugin import otto_plugin_key

        request = MagicMock()
        request.config.stash = {otto_plugin_key: plugin}
        fixture_fn = plugin._otto_class_monitor_task.__wrapped__
        fixture_fn = getattr(fixture_fn, "__func__", fixture_fn)
        gen = fixture_fn(request)
        await gen.__anext__()
        return gen

    @staticmethod
    async def teardown(gen):
        with contextlib.suppress(StopAsyncIteration):
            await gen.__anext__()


@pytest.mark.asyncio
async def test_class_monitor_task_disabled_is_noop():
    """When ``--monitor`` is off the class fixture must not touch the collector."""
    plugin = OttoPlugin(monitor=False)
    collector = MagicMock()
    plugin.session_monitor_collector = collector
    gen = await _ClassFixtureRunner.setup(plugin)
    await _ClassFixtureRunner.teardown(gen)
    collector.run.assert_not_called()


@pytest.mark.asyncio
async def test_class_monitor_task_no_collector_is_noop():
    """If the session fixture didn't publish a collector, the class fixture is inert."""
    plugin = OttoPlugin(monitor=True)
    assert plugin.session_monitor_collector is None
    # Should not raise even though collector is None.
    gen = await _ClassFixtureRunner.setup(plugin)
    await _ClassFixtureRunner.teardown(gen)


@pytest.mark.asyncio
async def test_class_monitor_task_starts_and_cancels_run():
    """Verify the class fixture creates the ``run()`` task on the active loop
    and cancels it cleanly on teardown."""
    import asyncio

    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def fake_run(*args, **kwargs):
        started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    fake_collector = MagicMock()
    fake_collector.run = fake_run
    plugin = OttoPlugin(monitor=True, monitor_interval=1.0)
    plugin.session_monitor_collector = fake_collector

    gen = await _ClassFixtureRunner.setup(plugin)
    # Yield once so the task gets a chance to start.
    await asyncio.wait_for(started.wait(), timeout=1.0)
    await _ClassFixtureRunner.teardown(gen)
    assert cancelled.is_set()


@pytest.mark.asyncio
async def test_class_monitor_task_collects_on_the_loop_the_tests_run_on():
    """The run task must live on the loop the tests run on, or it never ticks.

    The original empty-metrics bug put the task on one loop and the tests on
    another: a task only runs while its own loop does, so ``_collect_one``
    never executed. Drive the class fixture on the loop that is running the
    "test" body (this test's own loop) and verify that the run coroutine
    progresses and populates a fake collector's series meanwhile.
    """
    import asyncio

    fake_collector = MagicMock()
    series_appends = []

    async def fake_run(*args, **kwargs):
        # Simulate a collection loop ticking every 10ms.
        while True:
            await asyncio.sleep(0.01)
            series_appends.append(1)

    fake_collector.run = fake_run
    plugin = OttoPlugin(monitor=True, monitor_interval=0.01)
    plugin.session_monitor_collector = fake_collector

    gen = await _ClassFixtureRunner.setup(plugin)
    # "Test" body: yield control so the run task can tick repeatedly.
    await asyncio.sleep(0.1)
    await _ClassFixtureRunner.teardown(gen)

    # If the task didn't run, this list would be empty — exactly the bug.
    assert len(series_appends) > 0, (
        "collector.run() never progressed while the tests' loop ran "
        "(metrics empty in monitor.json)."
    )


# ── End-to-end: monitor with unmarked tests writes metrics to JSON ──────────


def test_e2e_monitor_collects_metrics_for_an_unmarked_suite(tmp_path):
    """Defect #1 (spec §3.4): `otto test --monitor` wrote an export with no metrics.

    ``_otto_class_monitor_task`` must drive ``collector.run()`` on the loop
    the tests run on: under ASYNCIO_LOOP_ARGS that is the session loop, for
    the fixture and the tests alike. Before those args every test ran on its
    own FUNCTION loop, away from the task's, so the task never ticked while a
    test executed. The previous version of this test
    stayed green by marking the suite ``@pytest.mark.asyncio(loop_scope="class")``
    — which no real suite under ``otto test`` ever did. The suite below carries
    NO marker; the session runs with the same loop-scope args ``otto test``
    passes, and those args alone decide whether metrics land.
    """
    import asyncio
    import json
    import textwrap
    from collections import deque
    from datetime import datetime

    suite_path = tmp_path / "test_suite.py"
    suite_path.write_text(
        textwrap.dedent("""
        import asyncio

        class TestUnmarkedSuite:
            async def test_a(self):
                # Yield repeatedly so the run task has many opportunities to
                # tick. With the bug, the task sits on a loop other than this
                # test's, which is dormant meanwhile, and ticks zero times.
                for _ in range(20):
                    await asyncio.sleep(0.01)
    """)
    )

    out_path = tmp_path / "monitor.json"
    plugin = OttoPlugin(
        monitor=True,
        monitor_interval=1.0,  # fake_run below ticks on its own clock
        monitor_output=out_path,
    )

    real_collector = MetricCollector(targets=[])

    async def fake_run(*_a, **_kw):
        # Mimic _process_host_results: append to the store's series on each tick.
        while True:
            await asyncio.sleep(0.01)
            real_collector._store.series.setdefault("host1/cpu", deque()).append(
                MetricPoint(ts=datetime.now(tz=timezone.utc), value=42.0, meta=None)
            )

    real_collector.run = fake_run  # type: ignore[method-assign]

    fake_host = _make_host("host1")
    with (
        patch("otto.fleet.all_hosts", return_value=iter([fake_host])),
        patch("otto.fleet.get_lab", return_value=MagicMock(links=[])),
        patch("otto.monitor.factory.build_monitor_collector", return_value=real_collector),
    ):
        try:
            exit_code = pytest.main(
                [
                    "-s",
                    "-p",
                    "no:cacheprovider",
                    # This inner session runs in-process and shares the
                    # interpreter with the outer one. pytest-playwright installs
                    # a session-wide pytest_runtest_call wrapper (for its
                    # soft-assertion expect()) that runs for every test, not
                    # just ones using its fixtures; the outer test's call is
                    # already inside that wrapper, so entering it again here
                    # raises "nested soft assertion scopes are not supported".
                    # The generated suite doesn't need Playwright, so disabling
                    # it here just avoids the collision.
                    "-p",
                    "no:playwright",
                    "--override-ini",
                    "addopts=",
                    "-o",
                    "asyncio_mode=auto",
                    *ASYNCIO_LOOP_ARGS,
                    str(suite_path),
                ],
                plugins=[plugin],
            )
        finally:
            # This in-process pytest.main() imports the generated suite as a
            # top-level module keyed by stem. Evict it so a second run of this
            # test in the same process (e.g. under `pytest --count`) imports a
            # fresh module instead of hitting "import file mismatch".
            sys.modules.pop(suite_path.stem, None)
            # The inner pytest.main() leaks a pytest-asyncio loop; the
            # root-conftest loop reaper (tests/_loop_reaper.py) closes it at
            # this test's teardown boundary, so no local cleanup is needed.

    assert exit_code == 0, f"embedded pytest run failed: {exit_code}"
    assert out_path.exists(), "monitor.json was not written"

    # format:1 document now — one session, its metrics nested underneath
    # (not the legacy flat {"metrics": [...]} shape).
    payload = json.loads(out_path.read_text())
    assert payload["format"] == 1
    metrics = payload["sessions"][0]["metrics"]
    assert len(metrics) > 0, f"Regression: monitor.json contains no metrics. payload={payload}"
    assert metrics[0]["host"] == "host1"
    assert metrics[0]["label"] == "cpu"


# ── pytest_report_teststatus ─────────────────────────────────────────────────


def _status(
    when: str,
    outcome: str,
    *,
    wasxfail: bool = False,
) -> tuple[str, str, str] | None:
    """Run the hook over a synthetic report for *when* x *outcome*."""
    report = pytest.TestReport(
        nodeid="test_x.py::test_a",
        location=("test_x.py", 0, "test_a"),
        keywords={},
        outcome=outcome,  # type: ignore[arg-type]
        longrepr=None,
        when=when,  # type: ignore[arg-type]
    )
    if wasxfail:
        report.wasxfail = ""  # type: ignore[attr-defined]
    return OttoPlugin().pytest_report_teststatus(report, MagicMock())


@pytest.mark.parametrize(
    ("when", "outcome", "expected"),
    [
        # Only the call phase contributes to the "passed" count — a passing
        # setup/teardown must return the empty category, or one test is
        # counted three times ("3 passed" for a one-test suite).
        ("setup", "passed", ("", "", "")),
        ("teardown", "passed", ("", "", "")),
        ("call", "passed", ("passed", "", "PASSED")),
        ("setup", "failed", ("error", "", "ERROR")),
        ("teardown", "failed", ("error", "", "ERROR")),
        ("call", "failed", ("failed", "", "FAILED")),
        ("setup", "skipped", ("skipped", "", "SKIPPED")),
        ("teardown", "skipped", ("skipped", "", "SKIPPED")),
        ("call", "skipped", ("skipped", "", "SKIPPED")),
    ],
)
def test_teststatus_mirrors_pytest_categories(
    when: str, outcome: str, expected: tuple[str, str, str]
) -> None:
    assert _status(when, outcome) == expected


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        ("skipped", ("xfailed", "", "XFAIL")),
        ("passed", ("xpassed", "", "XPASS")),
    ],
)
def test_teststatus_mirrors_xfail_categories(outcome: str, expected: tuple[str, str, str]) -> None:
    assert _status("call", outcome, wasxfail=True) == expected


def test_teststatus_letter_is_always_blank() -> None:
    """The whole point of the override: no per-test progress character."""
    for when in ("setup", "call", "teardown"):
        for outcome in ("passed", "failed", "skipped"):
            status = _status(when, outcome)
            assert status is not None
            assert status[1] == ""


class _WiderInstanceFixtures:
    """Collects each fixture pytest 9.2 refuses: wider than function scope, bound to an instance."""

    def __init__(self) -> None:
        self.found: list[str] = []

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        manager = session._fixturemanager
        # The name registry is private and pytest 9.2 renamed it; the lookup is not.
        registry = getattr(manager, "_arg2node2fixturedefs", None)
        names = registry if registry is not None else manager._arg2fixturedefs
        item = session.items[0]
        for name in list(names):
            for fixturedef in manager.getfixturedefs(name, item) or ():
                bound_to = getattr(fixturedef.func, "__self__", None)
                if fixturedef.scope == "function" or bound_to is None:
                    continue
                if not isinstance(bound_to, type):
                    owner = type(bound_to).__name__
                    self.found.append(f"{name} ({fixturedef.scope}, on {owner})")


def test_no_wider_scoped_plugin_fixture_is_an_instance_method(tmp_path) -> None:
    """No fixture otto's plugins register is a class-or-wider-scoped instance method (#1872).

    pytest 9.2 widens 9.1's class-scope deprecation to every scope from class
    up: module, package and session too (``resolve_fixture_function`` checks
    ``scope >= Scope.Class``), and pytest 10 makes it an error. A fixture
    defined on a plugin OBJECT is bound to that object, so it trips the check
    as a test class's instance method does; every ``otto test`` run on pytest
    9.2 warned about the session-scoped, autouse ``_otto_session_monitor``.

    This applies pytest's own check to every fixture definition registered in
    a real session, so it holds whichever pytest the lock pins: the
    ``-W error`` test below catches only what the installed pytest warns about.
    """
    from otto.suite.layout import ArtifactLayout
    from otto.suite.pytest_plugin import OttoFixturesPlugin

    test_file = tmp_path / "test_scopes.py"
    test_file.write_text("def test_a() -> None:\n    pass\n")
    probe = _WiderInstanceFixtures()
    try:
        exit_code = pytest.main(
            [
                str(test_file),
                "--collect-only",
                "-o",
                "asyncio_mode=auto",
                *ASYNCIO_LOOP_ARGS,
                "--no-cov",
                "--override-ini",
                "addopts=",
                "-p",
                "no:playwright",
            ],
            plugins=[OttoPlugin(), OttoFixturesPlugin(layout=ArtifactLayout(root=tmp_path)), probe],
        )
    finally:
        sys.modules.pop(test_file.stem, None)
    assert exit_code == pytest.ExitCode.OK
    assert probe.found == []


def test_class_scoped_plugin_fixtures_warn_nothing(tmp_path) -> None:
    """pytest 9.1 deprecates a class-scoped fixture that is an instance method; 9.2, any wider one.

    Runs a real inner session with that deprecation escalated to an error.
    The test requests ``ctx``/``module_dir``/``test_dir`` so the session sets
    up every wider-scoped fixture otto's plugins provide, including the
    class-scoped ``OttoPlugin._otto_class_monitor_task`` (autouse). pytest's check
    (``resolve_fixture_function``) only asks whether the bound ``__self__`` is
    a type, so a class-scoped instance method on a plugin OBJECT fails it
    exactly as one on a test class does. That is why the plugin fixtures are
    staticmethods reaching their plugin through ``request.config.stash``.
    """
    from otto.context import OttoContext, reset_context, set_context
    from otto.invocation import RunPolicy
    from otto.labs.loader import Lab
    from otto.suite.layout import ArtifactLayout
    from otto.suite.pytest_plugin import OttoFixturesPlugin

    test_file = tmp_path / "test_nowarn.py"
    test_file.write_text("""\
class TestNoWarn:
    async def test_a(self, ctx, module_dir, test_dir) -> None:
        assert ctx is not None
""")
    token = set_context(
        OttoContext(lab=Lab(name="_test_stub"), policy=RunPolicy(output_dir=tmp_path))
    )
    try:
        exit_code = pytest.main(
            [
                str(test_file),
                "-o",
                "asyncio_mode=auto",
                *ASYNCIO_LOOP_ARGS,
                "--no-cov",
                "--override-ini",
                "addopts=",
                "-p",
                "no:playwright",
                "-W",
                "error::pytest.PytestRemovedIn10Warning",
            ],
            plugins=[OttoPlugin(), OttoFixturesPlugin(layout=ArtifactLayout(root=tmp_path))],
        )
    finally:
        sys.modules.pop(test_file.stem, None)
        reset_context(token)
    assert exit_code == pytest.ExitCode.OK


_CAPLOG_SUITE = """
import logging

from otto.logger.mode import LogMode

otto_log = logging.getLogger("otto.host.host")
own_log = logging.getLogger("inner")


class Box:
    id = "box"


def _log_everything():
    own_log.warning("own warning kept")
    otto_log.warning("[yellow]quiet host output", extra={"host": Box(), "log_mode": LogMode.QUIET})
    otto_log.warning("otto warning", extra={"markup": True})


def test_caplog_holds_the_tests_own_records_only(caplog):
    caplog.set_level(logging.INFO)
    _log_everything()
    assert [r.getMessage() for r in caplog.records] == ["own warning kept"]


def test_asking_caplog_for_ottos_logger_by_name_still_gets_none(caplog):
    caplog.set_level(logging.DEBUG, logger="otto.host")
    _log_everything()
    assert [r.getMessage() for r in caplog.records] == ["own warning kept"]


def test_fails():
    _log_everything()
    assert False
"""


def test_pytest_capture_takes_a_tests_own_records_and_none_of_ottos(pytester, tmp_path):
    """In ``otto test``, otto's records show on otto's console only (#1592, #1622).

    ``caplog`` and a failed test's report sections held them too, as plain
    text with the markup showing (``[yellow]``) and with a quiet host's output
    that the console held back. The report sections reach a JUnit file whose
    project turns ``junit_logging`` on, even with ``--show-capture=no``.
    """
    pytester.makepyfile(test_inner=_CAPLOG_SUITE)
    junit = tmp_path / "junit.xml"

    result = pytester.runpytest_inprocess(
        *INNER_ARGS,
        "-o",
        "junit_logging=log",
        f"--junitxml={junit}",
        plugins=[OttoPlugin()],
    )

    result.assert_outcomes(passed=2, failed=1)
    xml = junit.read_text()
    assert "own warning kept" in xml
    assert "quiet host output" not in xml
    assert "otto warning" not in xml


def test_a_session_without_pytests_logging_plugin_still_runs(pytester):
    pytester.makepyfile(test_inner="def test_ok():\n    pass\n")

    result = pytester.runpytest_inprocess(*INNER_ARGS, "-p", "no:logging", plugins=[OttoPlugin()])

    result.assert_outcomes(passed=1)


def test_keeping_otto_records_out_is_by_logger_name_and_idempotent():
    import logging

    from otto.suite.plugin import keep_otto_records_out

    handler = logging.Handler()
    keep_otto_records_out(handler)
    keep_otto_records_out(handler)
    assert len(handler.filters) == 1

    def passes(name: str) -> bool:
        return bool(handler.filter(logging.LogRecord(name, logging.INFO, "f", 1, "m", None, None)))

    assert not passes("otto")
    assert not passes("otto.host.host")
    assert passes("ottoman")
    assert passes("inner")
    assert passes("root")
