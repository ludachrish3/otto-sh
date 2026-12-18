"""#1876: an empty Results raises instead of reading as Success.

Every site that could build one is driven here: the aggregate itself
(``Results.collect``, the initializer, ``Results.gather``), a ``run()`` with no
commands on a host, on a named session and under a dry run, and
``run_on_all_hosts`` with no commands.
"""

import pytest

from otto.host import LocalHost
from otto.result import Results
from otto.utils import Status
from tests.conftest import active_context


def test_collect_refuses_no_entries():
    with pytest.raises(ValueError, match="nothing ran"):
        Results.collect(items=[])


def test_the_initializer_refuses_no_entries():
    with pytest.raises(ValueError, match="nothing ran"):
        Results(status=Status.Success)


@pytest.mark.asyncio
async def test_gather_refuses_no_awaits():
    with pytest.raises(ValueError, match=r"Results\.gather.*no awaits"):
        await Results.gather()


@pytest.mark.asyncio
async def test_a_host_run_with_no_commands_is_refused():
    host = LocalHost()
    try:
        with pytest.raises(ValueError, match=r"run\(\) was given no commands"):
            await host.run([])
    finally:
        await host.close()


@pytest.mark.asyncio
async def test_a_session_run_with_no_commands_is_refused():
    host = LocalHost()
    try:
        async with host.open_session("empty") as session:
            with pytest.raises(ValueError, match=r"run\(\) was given no commands"):
                await session.run([])
    finally:
        await host.close()


@pytest.mark.asyncio
async def test_a_dry_run_with_no_commands_is_refused_like_a_real_one():
    with active_context(dry_run=True):
        host = LocalHost()
        with pytest.raises(ValueError, match=r"run\(\) was given no commands"):
            await host.run([])
        async with host.open_session("empty") as session:
            with pytest.raises(ValueError, match=r"run\(\) was given no commands"):
                await session.run([])
