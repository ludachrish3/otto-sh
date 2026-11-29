"""A monitor whose host close outlives the teardown deadline still exits (#1435).

On a loaded bed, ``otto monitor --live`` could miss its exit after SIGINT. The
lifecycle gives the teardown a deadline and then abandons the body; asyncio
then cancels the body once more. If that cancel landed while
:meth:`~otto.monitor.collector.MetricCollector.close` waited on a host close,
the archive was never closed. Its aiosqlite connection runs on a thread that
is not a daemon, and interpreter shutdown waited on that thread for ever.

The first test proves the real path in a child process, as
``tests/unit/test_lifecycle_prompt_signals.py`` does: a real ``run_command``,
a real archive, a real SIGINT, and a host close that never returns. The others
pin the two owners in process: the collector closes its archive whatever
happens to the host closes, and the archive releases its lock whatever happens
to its connection.
"""

import asyncio
import fcntl
import os
import subprocess
import sys
from pathlib import Path

import pytest

from otto.monitor.collector import MetricCollector, MonitorTarget
from otto.monitor.db import MetricDB
from otto.monitor.session import new_frame
from otto.utils import wait_for

_CHILD = r"""
import asyncio, os, signal, sys
from otto import lifecycle
from otto.monitor.collector import MetricCollector, MonitorTarget
from otto.monitor.db import MetricDB
from otto.monitor.session import new_frame


class HostThatNeverCloses:
    async def close(self):
        print("CLOSING", flush=True)
        await asyncio.Event().wait()


db = MetricDB(sys.argv[1], new_frame(label=None, note=None), lab_json="{}", meta_json="{}")
collector = MetricCollector(targets=[MonitorTarget(host=HostThatNeverCloses(), parsers={})], db=db)


async def body():
    await collector.init_db()
    os.kill(os.getpid(), signal.SIGINT)  # the handlers are in before the body starts
    try:
        await asyncio.Event().wait()
    finally:
        await collector.close()


lifecycle.run_command(body(), teardown_deadline=0.5)
"""


def test_a_monitor_whose_host_never_closes_exits_130_after_the_deadline(tmp_path: Path) -> None:
    """The forced teardown still closes the archive, so the process exits."""
    script = tmp_path / "child.py"
    script.write_text(_CHILD)
    log = tmp_path / "child.log"
    with log.open("wb") as sink:
        proc = subprocess.Popen(
            [sys.executable, str(script), str(tmp_path / "m.db")],
            stdin=subprocess.DEVNULL,
            stdout=sink,
            stderr=sink,
        )
        try:
            wait_for(
                lambda: "CLOSING" in log.read_text() or proc.poll() is not None,
                30,
                interval=0.01,
                on_timeout=lambda: f"the child never closed its host:\n{log.read_text()}",
            )
            assert "CLOSING" in log.read_text(), f"the child ended early:\n{log.read_text()}"
            try:
                returncode = proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                pytest.fail(f"the child did not exit after its forced teardown:\n{log.read_text()}")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    assert returncode == 130, log.read_text()


def _db(path: Path) -> MetricDB:
    return MetricDB(str(path), new_frame(label=None, note=None), lab_json="{}", meta_json="{}")


def _lock_is_free(path: Path) -> bool:
    """True when nothing holds the archive's flock (the probe takes and drops it)."""
    fd = os.open(f"{path}.lock", os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    finally:
        os.close(fd)
    return True


@pytest.mark.asyncio
async def test_a_cancelled_close_still_closes_the_archive(tmp_path: Path) -> None:
    """A cancel landing on a host close leaves no archive open behind it."""
    entered = asyncio.Event()

    class HostThatNeverCloses:
        async def close(self) -> None:
            entered.set()
            await asyncio.Event().wait()

    path = tmp_path / "m.db"
    collector = MetricCollector(
        targets=[MonitorTarget(host=HostThatNeverCloses(), parsers={})],  # type: ignore[arg-type]
        db=_db(path),
    )
    await collector.init_db()
    assert not _lock_is_free(path)
    closing = asyncio.create_task(collector.close())
    await entered.wait()
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing
    assert _lock_is_free(path)
    assert collector._db is None


@pytest.mark.asyncio
async def test_the_archive_releases_its_lock_when_closing_its_connection_is_cancelled(
    tmp_path: Path,
) -> None:
    """The lock is the archive's to release, on every path out of close()."""
    path = tmp_path / "m.db"
    db = _db(path)
    await db.open()
    real_close = db._conn.close  # type: ignore[union-attr]
    entered = asyncio.Event()

    async def cancelled_close() -> None:
        await real_close()
        entered.set()
        await asyncio.Event().wait()

    db._conn.close = cancelled_close  # type: ignore[union-attr,method-assign]
    closing = asyncio.create_task(db.close())
    await entered.wait()
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing
    assert _lock_is_free(path)
    assert db._conn is None
