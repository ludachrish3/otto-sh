"""The lab-aware monitor layer: selection and the live run."""

import asyncio
import logging
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from otto.config.scope import EmptySelectionError, MonitorSettings
from otto.context import OttoContext
from otto.host.element import Element
from otto.host.factory import create_host_from_dict
from otto.host.login_proxy import Cred
from otto.host.unix_host import UnixHost
from otto.labs.loader import Lab
from otto.logger.mode import LogMode
from otto.monitor.errors import (
    UNMONITORABLE_REASON,
    MonitorInputError,
    MonitorTlsError,
    NoMonitorableHostsError,
)
from otto.monitor.export import build_db_export
from otto.monitor.factory import unmonitorable_reason
from otto.monitor.live import LiveReport, run_live, select_monitor_hosts
from tests._fixtures.bootstrap_seam import (
    fake_bootstrap_result,
    patch_bootstrap,
    seed_scope_verdicts,
)
from tests._fixtures.fake_project import fake_project


def _unix(name: str) -> UnixHost:
    return UnixHost(
        ip="10.0.0.1",
        element=Element(name=name),
        creds=[Cred(login="a", password="b")],
        log=LogMode.NORMAL,
    )


def _console(name: str, *, snmp: bool = False):
    spec = {"ip": "192.0.2.1", "os_type": "embedded", "command_frame": "zephyr"}
    if snmp:
        spec["snmp"] = {"oids": ["1.3.6.1.2.1.1.3.0"]}
    return create_host_from_dict(spec, element=Element(name=name))


@pytest.fixture
def lab(monkeypatch):
    """Stand in for the active lab: all_hosts honours the pattern; no projects; no scope."""
    hosts = [_unix("web1"), _console("z1"), _console("s1", snmp=True)]

    def all_hosts(pattern=None, *, allow_empty=True):
        picked = [h for h in hosts if pattern is None or pattern.fullmatch(h.id)]
        if not allow_empty and pattern is not None and not picked:
            raise EmptySelectionError(pattern.pattern, base_size=len(hosts))
        return iter(picked)

    monkeypatch.setattr("otto.fleet.all_hosts", all_hosts)
    monkeypatch.setattr("otto.fleet.get_lab", lambda: SimpleNamespace(links=[]))
    patch_bootstrap(monkeypatch, [])
    return hosts


async def _close_archive_only(self) -> None:
    """Stand-in for ``MetricCollector.close``: release the archive, touch no host."""
    await self.close_db()


@pytest.fixture
def served():
    """Fake the server and the collector's run/close, so a live run returns at once."""
    server = MagicMock(serve=AsyncMock())
    with (
        patch("otto.monitor.server.MonitorServer", return_value=server) as server_cls,
        patch("otto.monitor.collector.MetricCollector.run", new=AsyncMock()),
        patch("otto.monitor.collector.MetricCollector.close", new=_close_archive_only),
    ):
        yield server_cls


class TestSelect:
    def test_keeps_unix_and_snmp_hosts(self, lab):
        assert [h.id for h in select_monitor_hosts(pattern=None)] == ["web1", "s1"]

    def test_an_empty_string_means_no_filter(self, lab):
        assert [h.id for h in select_monitor_hosts(pattern="")] == ["web1", "s1"]

    def test_a_compiled_pattern_is_used_as_is(self, lab):
        assert [h.id for h in select_monitor_hosts(pattern=re.compile("s.*"))] == ["s1"]

    def test_a_bad_regex_names_the_hosts_field(self, lab):
        with pytest.raises(MonitorInputError, match="not a valid regex") as e:
            select_monitor_hosts(pattern="(")
        assert e.value.field == "hosts"

    def test_an_unmatched_pattern_is_the_selection_error(self, lab):
        with pytest.raises(EmptySelectionError):
            select_monitor_hosts(pattern="nothing")

    def test_a_selection_of_only_consoles_names_them(self, lab):
        with pytest.raises(NoMonitorableHostsError) as e:
            select_monitor_hosts(pattern="z.*")
        assert e.value.walked == ["z1"]

    def test_a_dropped_host_is_named_with_its_reason_once(self, lab, caplog):
        with caplog.at_level(logging.INFO, logger="otto.monitor.live"):
            assert [h.id for h in select_monitor_hosts(pattern=None)] == ["web1", "s1"]
        lines = [r.getMessage() for r in caplog.records if "not monitoring" in r.getMessage()]
        assert lines == [f"not monitoring 1 of 3 selected host(s): z1 ({UNMONITORABLE_REASON})"]

    def test_nothing_dropped_logs_nothing(self, lab, caplog):
        with caplog.at_level(logging.INFO, logger="otto.monitor.live"):
            select_monitor_hosts(pattern="web1")
        assert not [r for r in caplog.records if "not monitoring" in r.getMessage()]

    def test_the_reason_is_the_predicate(self):
        assert unmonitorable_reason(host=_console("z1")) == UNMONITORABLE_REASON
        assert unmonitorable_reason(host=_console("s1", snmp=True)) is None
        assert unmonitorable_reason(host=_unix("web1")) is None
        assert unmonitorable_reason(host=_console("z1"), has_snmp=True) is None


class TestRunLiveRefusesBeforeAnyFile:
    @pytest.mark.asyncio
    async def test_interval(self, lab, tmp_path, monkeypatch):
        """The interval is refused first, ahead of a selection and a TLS that would refuse too.

        The session builder re-checks the interval, so a world where nothing
        else refuses could not tell run_live's own check from the builder's.
        """
        db = tmp_path / "m.db"
        bad = fake_project("r", monitor_settings=MonitorSettings(tls_cert=tmp_path / "missing.pem"))
        patch_bootstrap(monkeypatch, [bad])
        with pytest.raises(MonitorInputError, match="at least") as e:
            await run_live(hosts="z.*", interval=0.5, db=db)
        assert e.value.field == "interval"
        assert not db.exists()

    @pytest.mark.asyncio
    async def test_selection(self, lab, tmp_path):
        db = tmp_path / "m.db"
        with pytest.raises(NoMonitorableHostsError):
            await run_live(hosts="z.*", db=db)
        assert not db.exists()

    @pytest.mark.asyncio
    async def test_tls(self, lab, tmp_path, monkeypatch):
        db = tmp_path / "m.db"
        bad = fake_project("r", monitor_settings=MonitorSettings(tls_cert=tmp_path / "missing.pem"))
        patch_bootstrap(monkeypatch, [bad])
        with pytest.raises(MonitorTlsError):
            await run_live(db=db)
        assert not db.exists()


@pytest.mark.asyncio
async def test_run_live_serves_then_finishes_and_reports(lab, tmp_path):
    db = tmp_path / "m.db"
    server = MagicMock(serve=AsyncMock())
    with (
        patch("otto.monitor.server.MonitorServer", return_value=server) as server_cls,
        patch("otto.monitor.collector.MetricCollector.run", new=AsyncMock()),
        patch("otto.monitor.collector.MetricCollector.close", new=_close_archive_only),
    ):
        report = await run_live(hosts="web1", db=db, label="L")
    assert isinstance(report, LiveReport)
    assert (report.hosts, report.db) == (["web1"], db)
    assert report.end >= report.start
    kwargs = server_cls.call_args.kwargs
    assert kwargs["mode"] == "live"
    assert kwargs["frame"].id == report.session_id
    assert build_db_export(str(db)).sessions[0].end is not None


@pytest.mark.asyncio
async def test_run_live_hands_the_server_the_declared_cert_and_key(
    lab, served, tls_pair, monkeypatch
):
    cert, key = tls_pair
    project = fake_project("r", monitor_settings=MonitorSettings(tls_cert=cert, tls_key=key))
    patch_bootstrap(monkeypatch, [project])
    await run_live(hosts="web1")
    kwargs = served.call_args.kwargs
    assert (kwargs["tls_cert"], kwargs["tls_key"]) == (cert, key)


@pytest.mark.asyncio
async def test_cancelled_live_run_still_stamps_the_archive_end(lab, tmp_path):
    db = tmp_path / "m.db"
    server = MagicMock(serve=AsyncMock(side_effect=asyncio.CancelledError))
    with (
        patch("otto.monitor.server.MonitorServer", return_value=server),
        patch("otto.monitor.collector.MetricCollector.run", new=AsyncMock()),
        patch("otto.monitor.collector.MetricCollector.close", new=_close_archive_only),
        pytest.raises(asyncio.CancelledError),
    ):
        await run_live(db=db)
    assert build_db_export(str(db)).sessions[0].end is not None


@pytest.mark.asyncio
async def test_a_stopped_server_cancels_the_collection_task(lab):
    """When the server stops, the collection task is cancelled and awaited, then reported."""
    cancelled = []
    collecting = asyncio.Event()

    async def run_until_cancelled(self, interval, duration=None):
        del self, interval, duration
        collecting.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    async def serve_until_collecting():
        # Stop only once collection is running, so the cancel lands inside it.
        await collecting.wait()

    server = MagicMock(serve=serve_until_collecting)
    with (
        patch("otto.monitor.server.MonitorServer", return_value=server),
        patch("otto.monitor.collector.MetricCollector.run", new=run_until_cancelled),
        patch("otto.monitor.collector.MetricCollector.close", new=AsyncMock()),
    ):
        report = await asyncio.wait_for(run_live(hosts="web1"), timeout=5)
    assert cancelled == [True]
    assert report.end >= report.start


@pytest.mark.asyncio
async def test_monitor_tunnel_source_unscoped_links_scoped(lab, monkeypatch):
    """The tunnel source scans the whole lab; the declared links are the run's lab's.

    Tunnels traverse hosts metric collection was never pointed at, and hosts
    no project targets, so the source reads ``ctx.unscoped.lab``, past the
    selection (``web1``) and the scope alike. The declared links come from
    ``get_lab()``. ``OttoContext.unscoped`` is a stand-in over a lab other
    than the run's, so each read shows which one it took.
    """
    from otto.monitor.session import MonitorSession
    from otto.run_context import reset_context, set_context

    seen = []

    async def discover(active_lab):
        seen.append(active_lab)
        return []

    scoped = SimpleNamespace(links=[])
    whole = SimpleNamespace(links=[])
    built = {}
    real_build = MonitorSession.build

    def build(**kwargs):
        built.update(kwargs)
        return real_build(**kwargs)

    monkeypatch.setattr(
        OttoContext,
        "unscoped",
        property(lambda _ctx: SimpleNamespace(lab=whole, projects=[])),
        raising=False,
    )
    monkeypatch.setattr("otto.monitor.live._enforce_driving_project_scope", lambda: None)
    monkeypatch.setattr(MonitorSession, "build", build)
    server = MagicMock(serve=AsyncMock())
    binding = set_context(OttoContext(lab=Lab(name="rig")))
    try:
        with (
            patch("otto.fleet.get_lab", return_value=scoped),
            patch("otto.tunnel.records.discover_tunnel_records", side_effect=discover),
            patch("otto.monitor.server.MonitorServer", return_value=server) as server_cls,
            patch("otto.monitor.collector.MetricCollector.run", new=AsyncMock()),
            patch("otto.monitor.collector.MetricCollector.close", new=AsyncMock()),
        ):
            await run_live(hosts="web1")
            collector = server_cls.call_args.args[0]  # run_live passes it positionally
            await collector._tunnel_source()
    finally:
        reset_context(binding)
    assert built["declared"] is scoped.links
    # By identity: the two stand-in labs are equal by value.
    assert len(seen) == 1
    assert seen[0] is whole


def _context_over(projects):
    """A real context whose projects are *projects*, from one result handed to it."""
    return OttoContext(lab=Lab(name="rig"), bootstrap=fake_bootstrap_result(projects))


class TestDrivingProjectScopeGate:
    """D3 fires at the monitor fleet build, not only at ``otto run``'s verbs.

    The gap this closes is invisible in a single-project world — there the union
    is empty too, and ``require_nonempty_fleet`` refuses. With a DEPENDENCY
    admitting hosts, the union is healthy and a live run happily dashboards
    the dependency's machines while the driving project's own declaration
    says this lab is not its world.

    Every fixture below gives the driving project and the dependency DIFFERENT
    verdicts, and the context's ``projects`` hands back bootstrap's order (driving first)
    while the walk order elsewhere heads with a dependency — so a gate asking
    about the wrong project is visible in both directions.
    """

    @staticmethod
    def _scope(name, *, excluded):
        from otto.config.scope import ProjectScope

        return ProjectScope(
            project_name=name,
            declared=True,
            config=None,
            applicable_labs=frozenset() if excluded else frozenset({"bench"}),
            universe=frozenset() if excluded else frozenset({"box"}),
            excluded=excluded,
            root=f"/projects/{name}",
            loaded_labs=("bench",),
            lab_patterns=(f"{name}-lab",),
            host_patterns=(".*",),
        )

    @classmethod
    def _world(cls, monkeypatch, excluded):
        """Wire a two-project world (driving ``app``, dependency ``base``) and record contacts.

        The fleet build is RECORDED, never made to raise: a probe that raised
        would be captured by any surrounding handler and read as the gate's own
        refusal. An empty list is then the only evidence that nothing was
        walked.
        """
        contacted = []

        def _all_hosts(*args, **kwargs):
            del args, kwargs
            contacted.append("walked")
            return iter([_unix("box")])

        scopes = {
            "app": cls._scope("app", excluded=excluded == "app"),
            "base": cls._scope("base", excluded=excluded == "base"),
        }
        projects = [
            fake_project("app", monitor_settings=MonitorSettings()),
            fake_project("base", monitor_settings=MonitorSettings()),
        ]
        monkeypatch.setattr("otto.fleet.all_hosts", _all_hosts)
        patch_bootstrap(monkeypatch, projects)
        ctx = _context_over(projects)
        seed_scope_verdicts(ctx, scopes)
        monkeypatch.setattr("otto.run_context.get_context", lambda: ctx)
        return contacted

    @pytest.mark.asyncio
    async def test_the_driving_projects_unusable_scope_refuses_the_fleet_build(
        self, lab, served, monkeypatch
    ):
        """Raised naming the driving project — and nothing walked.

        The contact list is what makes this more than "it refused": a gate
        that fired after the fleet was built would still refuse, having already
        walked hosts the declaration says are none of this project's business.
        """
        from otto.bootstrap import ProjectScopeError

        contacted = self._world(monkeypatch, excluded="app")

        with pytest.raises(ProjectScopeError) as e:
            await run_live()

        message = " ".join(str(e.value).split())
        assert "'app'" in message
        assert "app-lab" in message
        assert "base" not in message  # a healthy dependency is not a suspect
        assert contacted == []
        served.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_driving_project_is_the_contexts_not_the_composition_roots(
        self, lab, served, monkeypatch
    ):
        """The gate reads ``ctx.projects``; a composition root listing others is ignored.

        The context's first project is ``app``, whose scope is unusable; the
        composition root lists the healthy ``base`` first. A gate that read
        the accessor instead of the context would let the monitor run.
        """
        from otto.bootstrap import ProjectScopeError

        contacted = self._world(monkeypatch, excluded="app")
        reordered = [
            fake_project("base", monitor_settings=MonitorSettings()),
            fake_project("app", monitor_settings=MonitorSettings()),
        ]
        patch_bootstrap(monkeypatch, reordered)

        with pytest.raises(ProjectScopeError, match="'app'"):
            await run_live()

        assert contacted == []

    @pytest.mark.asyncio
    async def test_an_excluded_dependency_does_not_stop_the_monitor(self, lab, served, monkeypatch):
        """D3's asymmetry, and the mirror that kills a gate pointed at the wrong project.

        ``ctx.projects[0]`` is the driving project; the walk order's first entry
        is a dependency (``get_ordered_projects`` is a topological reorder). A gate
        reading the latter refuses here, where the monitor must simply run.
        """
        contacted = self._world(monkeypatch, excluded="base")

        report = await run_live()

        assert report.hosts == ["box"]
        assert contacted == ["walked"]

    @pytest.mark.asyncio
    async def test_a_world_with_no_context_is_untouched(self, lab, served, monkeypatch):
        """Monitoring a lab from outside any project is not a project activity to refuse.

        A library lab: no context is installed (the unit tree's default, asserted
        below), so the gate returns at its context lookup with no verdict to
        enforce, before it reads any project.
        """
        from otto.context import get_context

        patch_bootstrap(monkeypatch, [])
        with pytest.raises(RuntimeError):
            get_context()

        report = await run_live()

        assert report.hosts == ["web1", "s1"]

    @pytest.mark.asyncio
    async def test_a_context_with_no_projects_is_untouched(self, lab, served, monkeypatch):
        """A checkout with no ``OTTOPATH``, under a context: no current project to refuse.

        The context's verdicts are empty and its ``projects`` is ``[]``, so the
        gate must not invent a verdict (nor die indexing an empty list).
        """
        patch_bootstrap(monkeypatch, [])
        ctx = _context_over([])
        seed_scope_verdicts(ctx, {})
        monkeypatch.setattr("otto.run_context.get_context", lambda: ctx)

        report = await run_live()

        assert report.hosts == ["web1", "s1"]

    @pytest.mark.asyncio
    async def test_an_unreachable_context_leaves_the_monitor_alone(self, lab, served, monkeypatch):
        """The lookups are guarded, not the refusal.

        A live run happens in worlds where the context lookup raises outright
        (a lab loaded by a library caller). A gate that could not compute a
        verdict has no verdict to enforce — but the guard must sit on the
        LOOKUP, never around ``require_current_scope``, or a real refusal
        would be swallowed with it.
        """

        def _boom():
            raise RuntimeError("no bootstrap here")

        patch_bootstrap(monkeypatch, [fake_project("app", monitor_settings=MonitorSettings())])
        monkeypatch.setattr("otto.run_context.get_context", _boom)

        report = await run_live()

        assert report.hosts == ["web1", "s1"]

    @staticmethod
    def _unreachable_projects(monkeypatch):
        """Make every project read raise and record the fleet build; return the record."""
        contacted = []

        def _boom():
            raise RuntimeError("no bootstrap here")

        def _all_hosts(*args, **kwargs):
            del args, kwargs
            contacted.append("walked")
            return iter([_unix("box")])

        # The run's own TLS read and a context's first projects read both ask it.
        monkeypatch.setattr("otto.bootstrap.bootstrap", _boom)
        monkeypatch.setattr("otto.fleet.all_hosts", _all_hosts)
        return contacted

    @pytest.mark.asyncio
    async def test_unreachable_projects_without_a_context_stop_at_tls(
        self, lab, served, monkeypatch
    ):
        """With no context installed, the gate returns before it reads any project.

        The run itself still needs the projects to resolve the declared dashboard
        TLS — the library always resolves it — so the lookup's own error
        surfaces from there, after the walk, never as a scope refusal.
        """
        from otto.context import get_context

        contacted = self._unreachable_projects(monkeypatch)
        with pytest.raises(RuntimeError):
            get_context()

        with pytest.raises(RuntimeError, match="no bootstrap here"):
            await run_live()

        assert contacted == ["walked"]
        served.assert_not_called()

    @pytest.mark.asyncio
    async def test_unreachable_projects_under_a_context_stop_the_gate(
        self, lab, served, monkeypatch
    ):
        """Under a context, only the context lookup is guarded: the project read is not.

        The context's ``projects`` error propagates out of the gate itself, before
        any host is walked, so a guard widened around the project read (which would
        let the walk run and fail later, at the TLS lookup) turns this red. The
        context is built without a result, so its first ``projects`` read asks the
        raising composition root; its verdicts are seeded, so that read is the
        one under test.
        """
        contacted = self._unreachable_projects(monkeypatch)
        ctx = OttoContext(lab=Lab(name="rig"))
        seed_scope_verdicts(ctx, {})
        monkeypatch.setattr("otto.run_context.get_context", lambda: ctx)

        with pytest.raises(RuntimeError, match="no bootstrap here"):
            await run_live()

        assert contacted == []
        served.assert_not_called()
