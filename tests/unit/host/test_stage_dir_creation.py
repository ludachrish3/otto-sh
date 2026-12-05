"""A product's ``stage_dir`` is created on the host when it is missing (#673).

Copying an artifact to a directory that does not exist lands it ON that path
as a file, so the next step (``chmod``, ``insmod``, ``docker load``) fails far
from the cause. Staging therefore runs ``mkdir -p`` on the resolved directory
first; only a failed creation is an error, and its reason is in the result.

Every staging kind is driven against a :class:`~otto.host.local_host.LocalHost`
over ``tmp_path`` — no live host — so the directory is really made (or really
refused) by the shell. Its ``put`` is swapped for scp's semantics: the local
copy creates a missing destination itself, which a remote transfer does not.
"""

import shutil
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from otto.declared import DeclaredEntry
from otto.host import docker_image_kind, kmod_kind, kmod_tool_kind  # noqa: F401 — registers kinds
from otto.host import product as product_mod
from otto.host.dev_tool import DEV_TOOL_KINDS
from otto.host.local_host import LocalHost
from otto.host.product import ShellProduct
from otto.registry import resolved
from otto.result import Result
from otto.utils import Status

pytestmark = pytest.mark.asyncio


class _Shell(ShellProduct):
    async def install(self, host):
        return Result(status=Status.Success)

    async def uninstall(self, host):
        return Result(status=Status.Success)

    async def is_installed(self, host):
        return False


class _ScpLikeHost(LocalHost):
    """A LocalHost whose ``put`` behaves like ``scp`` to a remote directory.

    ``scp art host:/missing`` writes the artifact AS ``/missing``; only an
    existing directory receives it inside. The kernel-module kinds also need
    ``load``/``unload``/``lsmod``, recorded here.
    """

    def __init__(self) -> None:
        super().__init__()
        self.load = AsyncMock(return_value=Result(status=Status.Success))
        self.unload = AsyncMock(return_value=Result(status=Status.Success))
        self.insmod = AsyncMock(return_value=Result(status=Status.Success))
        self.lsmod = AsyncMock(return_value=Result(status=Status.Success, value=[]))

    async def put(self, src_files, dest_dir, *args, **kwargs):
        src = src_files[0] if isinstance(src_files, list) else src_files
        dest = dest_dir / src.name if dest_dir.is_dir() else dest_dir
        try:
            shutil.copy(src, dest)
        except OSError as e:
            return Result(status=Status.Error, msg=str(e))
        return Result(status=Status.Success, value={src: Result(status=Status.Success, value=dest)})


def _entry(kind: str, seam: str, **params) -> DeclaredEntry:
    return DeclaredEntry(
        name="demo",
        kind=kind,
        seam=seam,
        owner="r",
        base_dir=Path("/project"),
        match={},
        params=params,
    )


@pytest.fixture
def artifact(tmp_path: Path) -> Path:
    path = tmp_path / "build" / "demo.ko"
    path.parent.mkdir()
    path.write_bytes(b"payload")
    return path


async def test_a_missing_stage_dir_is_created_and_the_artifact_lands_inside_it(tmp_path, artifact):
    # A space in the path: the mkdir must quote the directory as one argument.
    stage = tmp_path / "not yet" / "stage"
    product = _Shell(artifact=artifact, stage_dir=stage)

    result = await product.stage(_ScpLikeHost())

    assert result.is_ok, result
    assert stage.is_dir()
    assert (stage / artifact.name).read_bytes() == b"payload"


async def test_an_existing_stage_dir_is_used_as_is(tmp_path, artifact):
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "keep.txt").write_text("x")

    result = await _Shell(artifact=artifact, stage_dir=stage).stage(_ScpLikeHost())

    assert result.is_ok, result
    assert (stage / "keep.txt").read_text() == "x"
    assert (stage / artifact.name).is_file()


async def test_a_stage_dir_that_cannot_be_created_is_an_error_naming_why(tmp_path, artifact):
    blocker = tmp_path / "a-file"
    blocker.write_text("not a directory")
    stage = blocker / "stage"
    product = _Shell(artifact=artifact, name="app", stage_dir=stage)

    result = await product.stage(_ScpLikeHost())

    assert not result.is_ok, result
    assert str(stage) in result.msg
    assert "app" in result.msg
    # The shell's own reason travels with it, not just "failed".
    assert "Not a directory" in result.msg or "File exists" in result.msg, result.msg
    assert not (blocker / artifact.name).exists()


async def test_a_docker_image_tarball_stage_creates_its_stage_dir(tmp_path):
    tarball = tmp_path / "app.tar"
    tarball.write_bytes(b"tar")
    stage = tmp_path / "images"
    product = resolved(product_mod.PRODUCT_KINDS.get("docker_image").factory)(
        _entry("docker_image", "products", image=str(tarball), stage_dir=str(stage)),
        _ScpLikeHost(),
    )

    result = await product.stage(_ScpLikeHost())

    assert result.is_ok, result
    assert (stage / "app.tar").is_file()


async def test_a_kmod_product_stage_creates_its_stage_dir_and_insmod_names_the_staged_file(
    tmp_path, artifact
):
    stage = tmp_path / "mods"
    host = _ScpLikeHost()
    product = resolved(product_mod.PRODUCT_KINDS.get("kmod").factory)(
        _entry("kmod", "products", artifact=str(artifact), stage_dir=str(stage)), host
    )

    assert (await product.stage(host)).is_ok
    result = await product.install(host)

    assert result.is_ok, result
    assert (stage / artifact.name).is_file()
    assert host.insmod.await_args.args == (stage / artifact.name,)


async def test_a_kmod_dev_tool_stage_creates_its_stage_dir_and_insmod_names_the_staged_file(
    tmp_path, artifact
):
    stage = tmp_path / "tools"
    host = _ScpLikeHost()
    tool = resolved(DEV_TOOL_KINDS.get("kmod").factory)(
        _entry("kmod", "dev_tools", artifact=str(artifact), stage_dir=str(stage)), host
    )

    assert (await tool.stage(host)).is_ok
    result = await tool.install(host)

    assert result.is_ok, result
    assert (stage / artifact.name).is_file()
    assert host.insmod.await_args.args == (stage / artifact.name,)


async def test_a_kmod_stage_whose_stage_dir_cannot_be_made_never_loads(tmp_path, artifact):
    blocker = tmp_path / "a-file"
    blocker.write_text("x")
    host = _ScpLikeHost()
    product = resolved(product_mod.PRODUCT_KINDS.get("kmod").factory)(
        _entry("kmod", "products", artifact=str(artifact), stage_dir=str(blocker / "mods")), host
    )

    result = await product.stage(host)

    assert not result.is_ok, result
    assert str(blocker / "mods") in result.msg
    host.insmod.assert_not_awaited()


async def test_only_a_host_with_a_shell_mkdir_makes_its_stage_dir() -> None:
    """The one predicate the hook and the plan share is private, not public API."""
    import otto.host.product as product_mod

    assert not hasattr(product_mod, "creates_stage_dir")
    assert "creates_stage_dir" not in product_mod.__all__
    assert product_mod._creates_stage_dir(LocalHost()) is True
    assert product_mod._creates_stage_dir(object()) is False


# ── install_dir: the staged file moves there (#1647) ──────────────────────────


class _MoveHost(LocalHost):
    """A LocalHost that records ``put`` and every ``run`` instead of touching a disk."""

    def __init__(self, *, sudo: bool = True, status: Status = Status.Success) -> None:
        super().__init__()
        self.sudo = sudo
        self.runs: list[tuple[str, bool]] = []
        self.puts: list[tuple[Path, Path]] = []
        self.order: list[str] = []
        self.status = status
        self.fail_on: str | None = None
        self.default_dest_dir = Path("/stage")

    def root_work_needs_sudo(self) -> bool:
        return self.sudo

    async def mkdir(self, directory, *args, **kwargs):
        return Result(status=Status.Success)

    async def put(self, src_files, dest_dir, *args, **kwargs):
        self.order.append("put")
        self.puts.append((src_files, dest_dir))
        return Result(status=Status.Success)

    async def run(self, cmds, *, sudo=False, **kwargs):
        from otto.result import CommandResult, NotRunResult, Results

        self.order.append("run")
        self.runs.append((cmds, sudo))
        if self.status is Status.NotRun:
            entry = NotRunResult(status=Status.NotRun, command=cmds, retcode=-1)
        elif self.fail_on is not None and self.fail_on in cmds:
            entry = CommandResult(
                command=cmds, output="Permission denied", retcode=1, status=Status.Failed
            )
        else:
            entry = CommandResult(command=cmds, output="", retcode=0, status=Status.Success)
        return Results.collect(items=[entry])


def _moving(artifact: Path, **kwargs) -> _Shell:
    return _Shell(artifact=artifact, stage_dir=Path("/stage"), **kwargs)


async def test_stage_moves_the_file_to_install_dir(artifact):
    host = _MoveHost()
    result = await _moving(artifact, install_dir=Path("/usr/local/bin")).stage(host)

    assert result.is_ok, result
    assert host.puts == [(artifact, Path("/stage"))]  # the put came first
    assert host.order == ["put", "run", "run"]
    assert host.runs == [
        ("mkdir -p /usr/local/bin", True),
        ("mv -f /stage/demo.ko /usr/local/bin/", True),
    ]


async def test_the_move_is_not_elevated_for_root(artifact):
    host = _MoveHost(sudo=False)
    await _moving(artifact, install_dir=Path("/usr/local/bin")).stage(host)

    assert [sudo for _, sudo in host.runs] == [False, False]


async def test_no_move_when_install_dir_is_the_stage_dir(artifact):
    host = _MoveHost()
    result = await _moving(artifact, install_dir=Path("/stage")).stage(host)

    assert result.is_ok, result
    assert host.runs == []


async def test_no_move_without_install_dir(artifact):
    host = _MoveHost()
    assert (await _moving(artifact).stage(host)).is_ok
    assert host.runs == []


async def test_a_second_stage_replaces_the_file_in_install_dir(artifact):
    host = _MoveHost()
    product = _moving(artifact, install_dir=Path("/usr/local/bin"))
    await product.stage(host)
    await product.stage(host)

    # `mv -f` overwrites, and the mkdir -p is idempotent: the same two commands each time.
    assert [c for c, _ in host.runs] == [
        "mkdir -p /usr/local/bin",
        "mv -f /stage/demo.ko /usr/local/bin/",
    ] * 2


async def test_the_move_reads_the_resolved_stage_dir(artifact):
    host = _MoveHost()
    host.default_dest_dir = Path("/from/host")
    product = _Shell(artifact=artifact, install_dir=Path("/usr/local/bin"))
    await product.stage(host)

    assert host.runs[1][0] == "mv -f /from/host/demo.ko /usr/local/bin/"
    # install_dir equal to the RESOLVED directory (declared nowhere on the entry) moves nothing.
    again = _MoveHost()
    again.default_dest_dir = Path("/usr/local/bin")
    await product.stage(again)
    assert again.runs == []


async def test_the_move_declines_under_a_dry_run(artifact):
    host = _MoveHost(status=Status.NotRun)
    result = await _moving(artifact, install_dir=Path("/usr/local/bin")).stage(host)

    assert result.status is Status.NotRun
    assert len(host.runs) == 1  # stopped at the first declined command


async def test_a_failed_move_stops_at_the_first_failure_naming_both_paths(artifact):
    host = _MoveHost()
    host.fail_on = "mkdir"
    result = await _moving(artifact, name="app", install_dir=Path("/usr/local/bin")).stage(host)

    assert not result.is_ok
    assert "app" in result.msg
    assert "/stage/demo.ko" in result.msg
    assert "/usr/local/bin" in result.msg
    assert "Permission denied" in result.msg
    assert len(host.runs) == 1


async def test_the_move_for_a_shell_tool(artifact):
    from otto.host.dev_tool import ShellTool

    host = _MoveHost()
    tool = ShellTool(artifact=artifact, stage_dir=Path("/stage"), install_dir=Path("/opt/bin"))
    assert (await tool.stage(host)).is_ok
    assert [c for c, _ in host.runs] == ["mkdir -p /opt/bin", "mv -f /stage/demo.ko /opt/bin/"]


async def test_staged_path_names_install_dir_when_set(artifact):
    from otto.host.product import planned_final_path, staged_path

    host = _MoveHost()
    moved = _moving(artifact, install_dir=Path("/usr/local/bin"))
    plain = _moving(artifact)
    assert await staged_path(moved, host) == Path("/usr/local/bin/demo.ko")
    assert await staged_path(plain, host) == Path("/stage/demo.ko")
    assert planned_final_path(moved, host) == "/usr/local/bin/demo.ko"
    assert planned_final_path(plain, host) == "/stage/demo.ko"


async def test_stage_lines_preview_the_move_with_the_same_commands():
    from otto.host.product import move_commands, stage_lines

    host = _MoveHost()
    local = Path("/b/demo.ko")
    plain = stage_lines(host=host, local=local, directory="/stage")
    moved = stage_lines(
        host=host,
        local=local,
        directory="/stage",
        install_dir=Path("/usr/local/bin"),
        elevated=True,
    )
    assert moved[: len(plain)] == plain
    assert moved[len(plain) :] == [
        f"sudo {c}" for c in move_commands(staged="/stage/demo.ko", install_dir="/usr/local/bin")
    ]
    same = stage_lines(host=host, local=local, directory="/stage", install_dir=Path("/stage/"))
    assert same == plain


def _container():
    from unittest.mock import MagicMock

    from otto.host.docker_host import DockerContainerHost

    parent = MagicMock()
    parent.id = "parent"
    return DockerContainerHost(
        parent=parent,
        container_id="abc123def456",
        project="p",
        service="api",
        compose_project="otto-p",
    )


async def test_the_move_on_a_container_runs_as_root_without_sudo(artifact, monkeypatch):
    """A root-only image need not carry sudo: the move runs as root, as staging and cleanup do."""
    from otto.host.identity import ROOT_LOGIN
    from otto.host.product import move_to_install_dir
    from otto.result import CommandResult

    execs: list[tuple[str, dict]] = []
    runs: list[tuple[str, dict]] = []

    async def fake_exec(host, cmd, **options):
        execs.append((cmd, options))
        return CommandResult(command=cmd, output="", retcode=0, status=Status.Success)

    async def fake_run(host, cmd, **options):  # pragma: no cover — must not be reached
        runs.append((cmd, options))
        raise AssertionError("the move on a container went through run(sudo=...)")

    monkeypatch.setattr("otto.host.host.exec_own", fake_exec)
    monkeypatch.setattr("otto.host.host.run_own", fake_run)
    item = _moving(artifact, install_dir=Path("/usr/local/bin"))
    result = await move_to_install_dir(
        item, _container(), who="product 'x'", directory=Path("/stage")
    )

    assert result.is_ok, result
    assert runs == []
    assert [cmd for cmd, _ in execs] == [
        "mkdir -p /usr/local/bin",
        "mv -f /stage/demo.ko /usr/local/bin/",
    ]
    for _cmd, options in execs:
        assert options["user"] == ROOT_LOGIN
        assert "sudo" not in options


async def test_the_move_preview_on_a_container_shows_no_sudo(artifact):
    """The preview asks the same decision: no ``sudo`` lines and no sudo note on a container."""
    from otto.host.product import SUDO_ASSUMED, elevates, shell_plan

    box = _container()
    assert elevates(box) is False  # a non-root configured login, yet no sudo
    item = _moving(artifact, install_dir=Path("/usr/local/bin"))
    plan = shell_plan(item, box, kind_cls=ShellProduct, noun="product")
    assert plan.stage[-2:] == ["mkdir -p /usr/local/bin", "mv -f /stage/demo.ko /usr/local/bin/"]
    assert not any("sudo" in line for line in plan.stage)
    assert SUDO_ASSUMED.format(host=box.id) not in plan.unchecked
