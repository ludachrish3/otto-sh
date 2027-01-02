"""Every walk that asks "is this artifact instrumented" across hosts reads it once (#2008).

Each host builds its own instance of a product the fleet shares. A walk over
the hosts' products shares its reads through
:func:`otto.host.product.sharing_scans`, scoped to that one walk: N hosts
carrying one artifact read it once, and the next walk reads it again, so a
product rebuilt between two walks is seen as rebuilt.

The walks here are the coverage pipeline's: the counter reset
(``clean_coverage``), the fetch fan-out (``fetch_from_hosts``), the
fail-loud "searched" list of ``collect_coverage`` and the sync helpers in
:mod:`otto.host.product`. ``ctx.cov``, the cleanup sweep, the cleanup preview
and the lab listing are pinned beside their own tests.
"""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from otto.host import product as product_mod
from otto.host.product import ShellProduct, any_instrumented, instrumented_by_host
from otto.result import Result
from otto.utils import Status

_PLAIN = b"\x7fELF plain build"
_INSTRUMENTED = b"\x7fELF __gcov_init\0"


class _Shell(ShellProduct):
    """ShellProduct with the abstract halves stubbed so it can instantiate."""

    async def install(self, host):
        return Result(status=Status.Success)

    async def uninstall(self, host):
        return Result(status=Status.Success)

    async def is_installed(self, host):
        return True

    async def reset_coverage(self, host):
        return Result(status=Status.Success)


class _Host:
    """What the walks read of a host: its id and its own product instances."""

    def __init__(self, host_id: str, artifact: Path) -> None:
        self.id = host_id
        self.products = [_Shell(artifact=artifact, name="app", cov_dir="/var/cov/app")]


def _fleet(artifact: Path, n: int = 3) -> list[_Host]:
    return [_Host(f"h{i}", artifact) for i in range(n)]


@pytest.fixture
def reads(monkeypatch):
    """Every path ``_scan_file`` opens, in order."""
    opened: list[Path] = []
    real = product_mod._scan_file

    def counting(path: Path) -> "bool | None":
        opened.append(path)
        return real(path)

    monkeypatch.setattr(product_mod, "_scan_file", counting)
    return opened


@pytest.fixture
def artifact(tmp_path) -> Path:
    path = tmp_path / "app.bin"
    path.write_bytes(_PLAIN)
    return path


def _rebuild(path: Path) -> None:
    """Rewrite *path* instrumented, as a rebuild between two walks does."""
    path.write_bytes(_INSTRUMENTED)


@pytest.fixture
def gathering_fleet(monkeypatch):
    """Install *hosts* as the coverage walk, fanned out over tasks as production does.

    ``asyncio.gather`` wraps each coroutine in a task, which copies the
    context it is created in: the fan-out is where a block's reach into
    per-host tasks is decided.
    """

    def install(hosts):
        def fake_all_hosts(pattern=None, **_kw):
            return iter([h for h in hosts if pattern is None or pattern.fullmatch(h.id)])

        async def fake_do_for_all(method, *args, pattern=None, **_kw):
            chosen = [h for h in hosts if pattern is None or pattern.fullmatch(h.id)]
            outcomes = await asyncio.gather(
                *(method(h, *args) for h in chosen), return_exceptions=True
            )
            return {h.id: o for h, o in zip(chosen, outcomes, strict=True)}

        monkeypatch.setattr("otto.fleet.all_hosts", fake_all_hosts)
        monkeypatch.setattr("otto.fleet.do_for_all_hosts", fake_do_for_all)

    return install


# ---------------------------------------------------------------------------
# The sync walks
# ---------------------------------------------------------------------------


def test_instrumented_by_host_reads_a_shared_artifact_once(artifact, reads):
    hosts = _fleet(artifact)
    assert [(h.id, ps) for h, ps in instrumented_by_host(hosts)] == [
        ("h0", []),
        ("h1", []),
        ("h2", []),
    ]
    assert reads == [artifact]


def test_instrumented_by_host_sees_a_rebuild_between_two_walks(artifact, reads):
    hosts = _fleet(artifact)
    instrumented_by_host(hosts)
    _rebuild(artifact)
    assert [len(ps) for _, ps in instrumented_by_host(hosts)] == [1, 1, 1]
    assert reads == [artifact, artifact]


def test_any_instrumented_reads_a_shared_artifact_once(artifact, reads):
    assert any_instrumented(_fleet(artifact)) is False
    assert reads == [artifact]


def test_any_instrumented_sees_a_rebuild_between_two_walks(artifact, reads):
    hosts = _fleet(artifact)
    assert any_instrumented(hosts) is False
    _rebuild(artifact)
    assert any_instrumented(hosts) is True
    assert reads == [artifact, artifact]


def test_any_instrumented_stops_at_the_first_yes(tmp_path, reads):
    first, second = tmp_path / "a.bin", tmp_path / "b.bin"
    first.write_bytes(_INSTRUMENTED)
    second.write_bytes(_PLAIN)
    assert any_instrumented([_Host("h0", first), _Host("h1", second)]) is True
    assert reads == [first]


# ---------------------------------------------------------------------------
# The fan-outs
# ---------------------------------------------------------------------------


def _cov_project():
    project = MagicMock()
    project.settings = {"coverage": {"hosts": ".*"}}
    return project


@pytest.mark.asyncio
async def test_a_counter_reset_reads_a_shared_artifact_once(artifact, reads, gathering_fleet):
    from otto.coverage.collect import clean_coverage

    gathering_fleet(_fleet(artifact))
    _rebuild(artifact)
    report = await clean_coverage(projects=[_cov_project()])
    assert sorted(report.hosts) == ["h0", "h1", "h2"]
    assert reads == [artifact]


@pytest.mark.asyncio
async def test_two_counter_resets_see_a_rebuild_between_them(artifact, reads, gathering_fleet):
    from otto.coverage.collect import clean_coverage

    gathering_fleet(_fleet(artifact))
    first = await clean_coverage(projects=[_cov_project()])
    _rebuild(artifact)
    second = await clean_coverage(projects=[_cov_project()])
    assert [first.hosts["h0"], second.hosts["h0"]] == [{}, {"app": Result(status=Status.Success)}]
    assert reads == [artifact, artifact]


async def _list_and_stage_nothing(host, staging_root, failures):
    from otto.coverage.fetcher.failures import list_products

    products = list_products(host, failures)
    return {p.name: staging_root / host.id for p in products or []}


@pytest.mark.asyncio
async def test_a_fetch_fan_out_reads_a_shared_artifact_once(
    artifact, reads, gathering_fleet, tmp_path
):
    from otto.coverage.fetcher.failures import fetch_from_hosts

    gathering_fleet(_fleet(artifact))
    _rebuild(artifact)
    staged = await fetch_from_hosts(_list_and_stage_nothing, tmp_path / "stage", None, {})
    assert len(staged) == 3
    assert reads == [artifact]


@pytest.mark.asyncio
async def test_two_fetch_fan_outs_see_a_rebuild_between_them(
    artifact, reads, gathering_fleet, tmp_path
):
    from otto.coverage.fetcher.failures import fetch_from_hosts

    gathering_fleet(_fleet(artifact))
    first = await fetch_from_hosts(_list_and_stage_nothing, tmp_path / "stage", None, {})
    _rebuild(artifact)
    second = await fetch_from_hosts(_list_and_stage_nothing, tmp_path / "stage", None, {})
    assert [len(first), len(second)] == [0, 3]
    assert reads == [artifact, artifact]


def _collect_searched(cov_dir: Path, hosts: "list[_Host]") -> str:
    """Run ``collect_coverage`` to its fail-loud "nothing fetched" error; return its text."""
    from otto.coverage.collect import collect_coverage
    from otto.coverage.errors import NoCoverageDataError

    project = MagicMock()
    project.root = cov_dir.parent
    project.name = "proj"
    with (
        patch("otto.config.coverage_settings.get_cov_config", return_value={"hosts": ".*"}),
        patch("otto.fleet.all_hosts", return_value=hosts),
        patch(
            "otto.coverage.fetcher.remote._GcdaFetcher",
            return_value=MagicMock(fetch_all=AsyncMock(return_value={})),
        ),
        patch(
            "otto.coverage.fetcher.embedded.collect_embedded_coverage",
            new=AsyncMock(return_value={}),
        ),
        pytest.raises(NoCoverageDataError) as excinfo,
    ):
        asyncio.run(collect_coverage(cov_dir, projects=[project]))
    return str(excinfo.value)


def test_the_searched_list_reads_a_shared_artifact_once(artifact, reads, tmp_path):
    cov_dir = tmp_path / "cov"
    cov_dir.mkdir()
    _rebuild(artifact)
    assert _collect_searched(cov_dir, _fleet(artifact)).endswith(
        "(searched: h0:app:/var/cov/app, h1:app:/var/cov/app, h2:app:/var/cov/app)"
    )
    assert reads == [artifact]


def test_two_searched_lists_see_a_rebuild_between_them(artifact, reads, tmp_path):
    cov_dir = tmp_path / "cov"
    cov_dir.mkdir()
    hosts = _fleet(artifact)
    assert "no instrumented products on any host" in _collect_searched(cov_dir, hosts)
    _rebuild(artifact)
    assert "searched: h0:app" in _collect_searched(cov_dir, hosts)
    assert reads == [artifact, artifact]
