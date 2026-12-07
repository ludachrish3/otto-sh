"""Two sources that share a basename in one put/get would land on the same
``dest_dir / name``; the batch is refused by name before any byte moves (#1670)."""

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from otto.host import ZephyrHost
from otto.host.docker_host import DockerContainerHost
from otto.host.element import Element
from otto.host.embedded_filesystem import FatRamFileSystem
from otto.host.local_host import LocalHost
from otto.host.login_proxy import Cred
from otto.host.transfer.console import ConsoleFileTransfer
from otto.host.unix_host import UnixHost
from otto.logger.mode import LogMode
from otto.utils import Status
from tests.conftest import active_context


@pytest.fixture
def colliding(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    (tmp_path / "d1").mkdir()
    (tmp_path / "d2").mkdir()
    one = tmp_path / "d1" / "x"
    two = tmp_path / "d2" / "x"
    one.write_text("one\n")
    two.write_text("two\n")
    other = tmp_path / "d1" / "y"
    other.write_text("y\n")
    dest = tmp_path / "dest"
    dest.mkdir()
    return one, two, other, dest


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", ["put", "get"])
async def test_same_basename_sources_are_refused_before_any_byte_moves(verb, colliding):
    one, two, other, dest = colliding
    host = LocalHost()

    result = await getattr(host, verb)([one, other, two], dest, show_progress=False)

    assert result.status == Status.Error
    for src in (one, two):
        entry = result.value[src]
        assert entry.status == Status.Error
        assert str(one) in entry.msg
        assert str(two) in entry.msg
    assert result.value[other].status == Status.Skipped
    assert list(dest.iterdir()) == [], "a refused batch must move nothing"


@pytest.mark.asyncio
async def test_distinct_basenames_still_transfer(colliding):
    one, _two, other, dest = colliding
    result = await LocalHost().put([one, other], dest, show_progress=False)
    assert result.status == Status.Success
    assert sorted(p.name for p in dest.iterdir()) == ["x", "y"]


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", ["put", "get"])
async def test_an_embedded_host_refuses_same_basename_sources_too(verb, colliding):
    """An embedded host's get/put go through the same check: nothing reaches its console."""
    one, two, other, dest = colliding
    host = ZephyrHost(ip="192.0.2.1", element=Element(name="zephyr37_fat"), log=LogMode.QUIET)
    device = AsyncMock()
    host._file_transfer = ConsoleFileTransfer(
        name="zephyr37_fat", exec_cmd=device, filesystem=FatRamFileSystem()
    )
    try:
        result = await getattr(host, verb)([one, other, two], dest, show_progress=False)
    finally:
        host._connections = None  # type: ignore[assignment]

    assert result.status == Status.Error
    assert result.value[one].status == Status.Error
    assert result.value[two].status == Status.Error
    assert result.value[other].status == Status.Skipped
    device.assert_not_called()
    assert list(dest.iterdir()) == []


def _unix() -> UnixHost:
    return UnixHost(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=[Cred(login="user", password="pass")],
        log=LogMode.QUIET,
    )


_DRY_RUN_HOSTS = {
    "local": LocalHost,
    "unix": _unix,
    "embedded": lambda: ZephyrHost(
        ip="192.0.2.1", element=Element(name="zephyr37_fat"), log=LogMode.QUIET
    ),
    "docker": lambda: DockerContainerHost(
        parent=_unix(),
        container_id="abc123def456",
        project="project1",
        service="api",
        compose_project="otto-project1-vagrant",
        log=LogMode.QUIET,
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", ["put", "get"])
@pytest.mark.parametrize("kind", list(_DRY_RUN_HOSTS))
async def test_a_dry_run_reports_the_refusal_the_real_run_gives(kind, verb, colliding):
    """``--dry-run`` must not preview success for a batch the real transfer refuses."""
    one, two, other, dest = colliding
    with active_context(dry_run=True):
        host = _DRY_RUN_HOSTS[kind]()
        try:
            result = await getattr(host, verb)([one, other, two], dest, show_progress=False)
        finally:
            host._connections = None  # type: ignore[assignment]

    assert result.status == Status.Error
    assert result.value[one].status == Status.Error
    assert str(two) in result.value[one].msg
    assert result.value[two].status == Status.Error
    assert result.value[other].status == Status.Skipped


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", ["put", "get"])
async def test_a_dry_run_of_distinct_basenames_still_previews(verb, colliding):
    one, _two, other, dest = colliding
    with active_context(dry_run=True):
        result = await getattr(LocalHost(), verb)([one, other], dest, show_progress=False)
    assert result.status == Status.NotRun
