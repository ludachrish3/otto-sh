"""MonitorSession: one owner for building, opening, finishing and exporting a session."""

import fcntl
import json
import logging
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from otto.host.element import Element
from otto.host.factory import create_host_from_dict
from otto.host.login_proxy import Cred
from otto.host.unix_host import UnixHost
from otto.link.model import Link, LinkEndpoint
from otto.logger.mode import LogMode
from otto.monitor.collector import MonitorTarget
from otto.monitor.errors import UNMONITORABLE_REASON, UNMONITORABLE_REMEDY, MonitorInputError
from otto.monitor.export import build_db_export
from otto.monitor.session import MonitorSession
from otto.monitor.snmp import SnmpSource


def _unix(name: str = "box") -> UnixHost:
    return UnixHost(
        ip="10.0.0.1",
        element=Element(name=name),
        creds=[Cred(login="a", password="b")],
        log=LogMode.NORMAL,
    )


def _console(name: str = "z") -> object:
    return create_host_from_dict(
        {"ip": "192.0.2.1", "os_type": "embedded", "command_frame": "zephyr"},
        element=Element(name=name),
    )


class TestBuildRefuses:
    def test_neither_hosts_nor_targets(self):
        with pytest.raises(MonitorInputError, match="exactly one of hosts or targets") as e:
            MonitorSession.build(interval=5, owns_hosts=True)
        assert e.value.field == "hosts"

    def test_both_hosts_and_targets(self):
        host = _unix()
        with pytest.raises(MonitorInputError, match="exactly one of hosts or targets"):
            MonitorSession.build(
                hosts=[host],
                targets=[MonitorTarget(host=host, parsers={})],
                interval=5,
                owns_hosts=True,
            )

    def test_no_hosts(self):
        with pytest.raises(MonitorInputError, match="no hosts to monitor") as e:
            MonitorSession.build(hosts=[], interval=5, owns_hosts=True)
        assert e.value.field == "hosts"

    def test_interval_below_the_floor(self):
        with pytest.raises(MonitorInputError, match=r"at least 1\.0s") as e:
            MonitorSession.build(hosts=[_unix()], interval=0.5, owns_hosts=True)
        assert e.value.field == "interval"

    def test_a_host_that_cannot_be_sampled_is_named(self):
        with pytest.raises(MonitorInputError, match="cannot monitor z") as e:
            MonitorSession.build(hosts=[_unix(), _console("z")], interval=5, owns_hosts=True)
        assert e.value.field == "hosts"

    def test_a_shell_target_on_a_console_host_is_named(self):
        target = MonitorTarget(host=_console("z"), parsers={})
        with pytest.raises(MonitorInputError, match="cannot monitor z") as e:
            MonitorSession.build(targets=[target], interval=5, owns_hosts=False)
        assert e.value.field == "targets"

    def test_the_refusal_names_the_reason_and_the_remedy(self):
        with pytest.raises(MonitorInputError) as e:
            MonitorSession.build(hosts=[_unix(), _console("z")], interval=5, owns_hosts=True)
        assert str(e.value) == f"cannot monitor z ({UNMONITORABLE_REASON}): {UNMONITORABLE_REMEDY}"


def test_an_snmp_target_on_a_console_host_is_accepted():
    """The targets branch judges by the target's own SNMP source, not the host's block."""
    snmp = SnmpSource(client=MagicMock(), oids=["1.3.6.1.2.1.1.3.0"])
    target = MonitorTarget(host=_console("z"), parsers={}, snmp=snmp)
    session = MonitorSession.build(targets=[target], interval=5, owns_hosts=False)
    assert [h.id for h in session.lab.hosts] == ["z"]


def test_build_does_no_io(tmp_path):
    db = tmp_path / "m.db"
    MonitorSession.build(hosts=[_unix()], interval=5, db_path=db, owns_hosts=True)
    assert not db.exists()


def test_build_stamps_identity_and_snapshots_the_hosts():
    session = MonitorSession.build(
        hosts=[_unix("a")], interval=timedelta(seconds=2), label="L", note="N", owns_hosts=True
    )
    assert (session.frame.label, session.frame.note) == ("L", "N")
    assert [h.id for h in session.lab.hosts] == ["a"]
    assert session.interval == timedelta(seconds=2)


@pytest.mark.asyncio
async def test_spawn_before_open_fails_loud():
    session = MonitorSession.build(hosts=[_unix()], interval=5, owns_hosts=True)
    with pytest.raises(RuntimeError, match="before open"):
        session.spawn()


@pytest.mark.asyncio
async def test_owned_hosts_are_closed_borrowed_hosts_are_not():
    owned = MonitorSession.build(hosts=[_unix("a")], interval=5, owns_hosts=True)
    borrowed = MonitorSession.build(hosts=[_unix("b")], interval=5, owns_hosts=False)
    for s in (owned, borrowed):
        s.collector.close = AsyncMock()  # type: ignore[method-assign]
        s.collector.close_db = AsyncMock()  # type: ignore[method-assign]
        await s.open()
        await s.finish()
    owned.collector.close.assert_awaited_once()
    owned.collector.close_db.assert_not_awaited()
    borrowed.collector.close_db.assert_awaited_once()
    borrowed.collector.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_finish_is_idempotent_and_safe_without_open():
    session = MonitorSession.build(hosts=[_unix()], interval=5, owns_hosts=False)
    session.collector.close_db = AsyncMock()  # type: ignore[method-assign]
    await session.finish()
    await session.finish()
    session.collector.close_db.assert_awaited_once()
    assert session.frame.end is not None


@pytest.mark.asyncio
async def test_finish_writes_the_json_export(tmp_path):
    out = tmp_path / "nested" / "monitor.json"
    session = MonitorSession.build(hosts=[_unix()], interval=5, export_path=out, owns_hosts=False)
    async with session:
        pass
    doc = json.loads(out.read_text())
    assert doc["format"] == 1
    assert doc["sessions"][0]["id"] == session.frame.id
    assert doc["sessions"][0]["end"] is not None


@pytest.mark.asyncio
async def test_archive_carries_the_interval_and_is_stamped_on_finish(tmp_path):
    db = tmp_path / "m.db"
    session = MonitorSession.build(hosts=[_unix()], interval=3, db_path=db, owns_hosts=False)
    async with session:
        assert db.exists()
    sess = build_db_export(str(db)).sessions[0]
    assert sess.meta.interval == 3.0
    assert sess.end is not None


@pytest.mark.asyncio
async def test_spawned_task_runs_the_collector_at_the_session_interval():
    session = MonitorSession.build(hosts=[_unix()], interval=2, owns_hosts=False)
    session.collector.run = AsyncMock()  # type: ignore[method-assign]
    async with session:
        task = session.spawn()
        await task
    session.collector.run.assert_awaited_once_with(interval=timedelta(seconds=2))


def test_build_keeps_only_declared_links_inside_the_session():
    a, b = _unix("a"), _unix("b")
    inside = Link(a=LinkEndpoint(host="a"), b=LinkEndpoint(host="b"), name="inside")
    outside = Link(a=LinkEndpoint(host="a"), b=LinkEndpoint(host="ghost"), name="outside")
    session = MonitorSession.build(
        hosts=[a, b], interval=5, declared=[inside, outside], owns_hosts=False
    )
    ids = [link.id for link in session.lab.links]
    assert inside.id in ids
    assert outside.id not in ids


@pytest.mark.asyncio
async def test_open_is_idempotent(tmp_path):
    session = MonitorSession.build(
        hosts=[_unix()], interval=5, db_path=tmp_path / "m.db", owns_hosts=False
    )
    async with session:
        await session.open()


@pytest.mark.asyncio
async def test_finish_after_a_failed_open_still_stamps_exports_and_closes(tmp_path):
    db = tmp_path / "m.db"
    out = tmp_path / "monitor.json"
    session = MonitorSession.build(
        hosts=[_unix()], interval=5, db_path=db, export_path=out, owns_hosts=False
    )
    fd = Path(f"{db}.lock").open("w")  # noqa: SIM115 — held for the test's duration
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RuntimeError, match="already writing"):
            await session.open()
        await session.finish()
    finally:
        fd.close()
    assert session.frame.end is not None
    assert json.loads(out.read_text())["sessions"][0]["end"] is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("owns", [True, False])
async def test_a_failing_export_still_closes_and_propagates(tmp_path, owns):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    session = MonitorSession.build(
        hosts=[_unix()], interval=5, export_path=blocker / "monitor.json", owns_hosts=owns
    )
    session.collector.close = AsyncMock()  # type: ignore[method-assign]
    session.collector.close_db = AsyncMock()  # type: ignore[method-assign]
    await session.open()
    with pytest.raises(OSError, match=r"Not a directory|exists"):
        await session.finish()
    closer = session.collector.close if owns else session.collector.close_db
    closer.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_collection_task_that_dies_says_so_at_once(caplog):
    """The live server keeps serving after collection dies; before #672 nothing said why."""
    import asyncio

    session = MonitorSession.build(hosts=[_unix()], interval=2, owns_hosts=False)
    session.collector.run = AsyncMock(side_effect=RuntimeError("disk full"))  # type: ignore[method-assign]
    async with session:
        task = session.spawn()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.sleep(0)  # let the done-callback run

    stopped = [r for r in caplog.records if "collection stopped" in r.getMessage()]
    assert len(stopped) == 1, [r.getMessage() for r in caplog.records]
    assert "disk full" in stopped[0].getMessage()
    assert stopped[0].levelname == "ERROR"


def _raw_end(db):
    from otto.monitor.db import read_sessions

    return read_sessions(str(db))[0].end


@pytest.mark.asyncio
async def test_export_failure_still_finalizes_archive(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    db = tmp_path / "m.db"
    session = MonitorSession.build(
        hosts=[_unix()],
        interval=5,
        db_path=db,
        export_path=blocker / "monitor.json",
        owns_hosts=False,
    )
    await session.open()
    with pytest.raises(OSError, match=r"Not a directory|exists"):
        await session.finish()
    assert _raw_end(db) == session.frame.end.isoformat()


@pytest.mark.asyncio
async def test_finalize_failure_still_writes_export(tmp_path, monkeypatch):
    out = tmp_path / "monitor.json"
    session = MonitorSession.build(
        hosts=[_unix()],
        interval=5,
        db_path=tmp_path / "m.db",
        export_path=out,
        owns_hosts=False,
    )
    await session.open()
    assert session._db is not None
    monkeypatch.setattr(session._db, "finalize", AsyncMock(side_effect=RuntimeError("boom")))
    with pytest.raises(RuntimeError, match="boom"):
        await session.finish()
    assert json.loads(out.read_text())["sessions"][0]["id"] == session.frame.id


@pytest.mark.asyncio
async def test_export_with_db_reads_archive(tmp_path):
    from datetime import datetime, timezone

    out = tmp_path / "monitor.json"
    session = MonitorSession.build(
        hosts=[_unix()],
        interval=5,
        db_path=tmp_path / "m.db",
        export_path=out,
        owns_hosts=False,
    )
    await session.open()
    assert session._db is not None
    await session._db.write_point(datetime.now(tz=timezone.utc), "box", "CPU %", 7.0)
    # The in-memory store never saw the point: only the archive can supply it.
    await session.finish()
    metrics = json.loads(out.read_text())["sessions"][0]["metrics"]
    assert [m["value"] for m in metrics] == [7.0]


@pytest.mark.asyncio
async def test_signal_during_finish_holds_and_completes(tmp_path, monkeypatch):
    import asyncio

    out = tmp_path / "monitor.json"
    db = tmp_path / "m.db"
    session = MonitorSession.build(
        hosts=[_unix()], interval=5, db_path=db, export_path=out, owns_hosts=False
    )
    await session.open()
    assert session._db is not None
    real = session._db.finalize
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow_finalize(end):
        entered.set()
        await release.wait()
        await real(end)

    monkeypatch.setattr(session._db, "finalize", slow_finalize)

    async def run():
        async with session:
            pass

    task = asyncio.ensure_future(run())
    await entered.wait()
    task.cancel()
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert out.exists()
    assert _raw_end(db) == session.frame.end.isoformat()


@pytest.mark.asyncio
async def test_signal_in_body_with_failing_export_still_raises_cancelled(tmp_path):
    import asyncio

    blocker = tmp_path / "file"
    blocker.write_text("x")
    db = tmp_path / "m.db"
    session = MonitorSession.build(
        hosts=[_unix()],
        interval=5,
        db_path=db,
        export_path=blocker / "monitor.json",
        owns_hosts=False,
    )
    started = asyncio.Event()

    async def run():
        async with session:
            started.set()
            await asyncio.sleep(30)

    task = asyncio.ensure_future(run())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert _raw_end(db) == session.frame.end.isoformat()


@pytest.mark.asyncio
async def test_both_failures_raise_the_first_and_log_the_second(tmp_path, monkeypatch, caplog):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    session = MonitorSession.build(
        hosts=[_unix()],
        interval=5,
        db_path=tmp_path / "m.db",
        export_path=blocker / "monitor.json",
        owns_hosts=False,
    )
    await session.open()
    assert session._db is not None
    monkeypatch.setattr(session._db, "finalize", AsyncMock(side_effect=RuntimeError("boom")))
    with caplog.at_level("WARNING"), pytest.raises(RuntimeError, match="boom"):
        await session.finish()
    dropped = [r for r in caplog.records if "export failed" in r.getMessage()]
    assert len(dropped) == 1, [(r.levelname, r.getMessage()) for r in caplog.records]
    assert dropped[0].levelno == logging.WARNING
    assert dropped[0].exc_info is not None
    assert isinstance(dropped[0].exc_info[1], OSError)


@pytest.mark.asyncio
async def test_conclude_writes_everything_and_finish_then_only_closes(tmp_path, monkeypatch):
    """A caller that concluded early finishes with the close alone: nothing is written twice."""
    from otto.monitor import export as export_module

    db, out = tmp_path / "m.db", tmp_path / "monitor.json"
    session = MonitorSession.build(
        hosts=[_unix()], interval=5, db_path=db, export_path=out, owns_hosts=False
    )
    await session.open()
    assert not session.concluded
    await session.conclude()
    assert session.concluded
    assert _raw_end(db) == session.frame.end.isoformat()
    assert json.loads(out.read_text())["sessions"][0]["id"] == session.frame.id
    writes = MagicMock()
    monkeypatch.setattr(export_module, "write_document", writes)
    end = session.frame.end
    await session.finish()
    writes.assert_not_called()
    assert session.frame.end == end


@pytest.mark.asyncio
async def test_a_failed_conclusion_is_raised_once_and_finish_still_closes(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    session = MonitorSession.build(
        hosts=[_unix()], interval=5, export_path=blocker / "monitor.json", owns_hosts=False
    )
    session.collector.close_db = AsyncMock()  # type: ignore[method-assign]
    await session.open()
    with pytest.raises(OSError, match=r"Not a directory|exists"):
        await session.conclude()
    assert not session.concluded
    await session.finish()  # the failure was the conclusion's caller's to handle
    session.collector.close_db.assert_awaited_once()
