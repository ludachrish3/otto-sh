"""The deploy receipt: a fingerprint of the inputs a use-case deploy deployed.

Also the two daemon probes a product reads beside it (``stack_present``,
``stack_healthy``).
"""

import io
import json
import os
import tarfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from otto.config.scope import DockerImage
from otto.docker import compose as compose_mod
from otto.docker import receipt as receipt_mod
from otto.docker.compose import stack_healthy, stack_present
from otto.docker.deployment import deploy
from otto.docker.receipt import (
    RECEIPT_NAME,
    RECEIPT_VERSION,
    Receipt,
    local_receipt,
    read_receipt,
    receipt_path,
    write_receipt,
)
from otto.docker.staging import use_case_launcher
from otto.host.docker_host import staging_root
from otto.result import CommandResult

from .deploy_doubles import _compose_file, _host, _install, _lab, _ok, _project, _wire
from .test_resolve_select import _frag

ROOT = staging_root("vagrant")


def _fail(out: str = "boom") -> CommandResult:
    from otto.utils import Status

    return CommandResult(status=Status.Failed, output=out, command="", retcode=1)


@pytest.fixture(autouse=True)
def _fresh_memo():
    receipt_mod._SHA_MEMO.clear()
    yield
    receipt_mod._SHA_MEMO.clear()


@pytest.fixture
def world(tmp_path, monkeypatch):
    """One project with every kind of input the receipt fingerprints."""
    monkeypatch.setenv("SHELL_TOKEN", "t1")
    (tmp_path / "app.env").write_text("A=1\n")
    compose = _compose_file(
        tmp_path,
        "core",
        services=("api", "db"),
        text="services:\n  api:\n    image: alpine\n    env_file: app.env\n  db:\n    image: x\n",
    )
    ctx = tmp_path / "ctx"
    (ctx / "sub").mkdir(parents=True)
    (ctx / "Dockerfile").write_text("FROM alpine\n")
    (ctx / "sub" / "a.txt").write_text("a\n")
    (ctx / "link").symlink_to("sub/a.txt")
    shared = tmp_path / "shared.txt"
    shared.write_text("shared\n")
    image = DockerImage(
        name="img",
        dockerfile=ctx / "Dockerfile",
        context=ctx,
        build_args=(("V", "1"),),
        context_files=(("from-elsewhere.txt", shared),),
    )
    archive = tmp_path / "ctx.tar"
    with tarfile.open(archive, "w") as tar:
        data = b"FROM alpine\n"
        info = tarfile.TarInfo("Dockerfile")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    archived = DockerImage(
        name="arch",
        dockerfile=Path("Dockerfile"),
        context=archive,
        dockerfile_in_archive="Dockerfile",
    )
    envf = tmp_path / "caller.env"
    envf.write_text("C=1\n")
    project = _project(
        "a",
        _frag(env={"EDGE": "${otto:parent.ip}"}, pass_env=("SHELL_TOKEN",)),
        composes=[compose],
        images=(image, archived),
    )
    other = _project(
        "b",
        _frag(composes=("bcore",), provides="db", priority=1),
        composes=[_compose_file(tmp_path, "bcore", services=("web",))],
    )
    rival = _project(
        "c",
        _frag(composes=("ccore",), provides="db"),
        composes=[_compose_file(tmp_path, "ccore", services=("web",))],
    )
    host = _wire(_host("test3", "10.10.200.13"))
    return SimpleNamespace(
        tmp=tmp_path,
        projects=[project, other, rival],
        lab=_lab(host),
        host=host,
        compose=compose,
        ctx=ctx,
        shared=shared,
        archive=archive,
        envf=envf,
        image=image,
    )


def _receipt(world, **kw):
    kw.setdefault("build", True)
    kw.setdefault("env_files", [world.envf])
    with _install(world.lab, world.projects):
        return local_receipt("integration", parent="test3", **kw)


def test_two_calls_agree_and_carry_the_version(world):
    first, second = _receipt(world), _receipt(world)
    assert first == second
    assert first.version == RECEIPT_VERSION
    assert first.build is not None


def test_no_build_means_no_build_digest(world):
    assert _receipt(world, build=False).build is None
    assert _receipt(world, build=False).deploy == _receipt(world).deploy


def _bump(path: Path) -> None:
    path.write_bytes(path.read_bytes() + b"#\n")


@pytest.mark.parametrize(
    ("change", "digest"),
    [
        (lambda w: _bump(w.ctx / "sub" / "a.txt"), "build"),
        (lambda w: _bump(w.ctx / "Dockerfile"), "build"),
        (lambda w: _bump(w.shared), "build"),
        (lambda w: _bump(w.archive), "build"),
        (lambda w: (w.ctx / "sub" / "a.txt").chmod(0o700), "build"),
        (lambda w: _bump(w.compose.path), "deploy"),
        (lambda w: _bump(w.tmp / "app.env"), "deploy"),
        (lambda w: _bump(w.envf), "deploy"),
    ],
    ids=[
        "context-file",
        "dockerfile",
        "context-files-source",
        "archive",
        "mode",
        "compose",
        "sidecar",
        "env-file",
    ],
)
def test_one_changed_input_changes_its_digest_and_only_that_one(world, change, digest):
    before = _receipt(world)
    receipt_mod._SHA_MEMO.clear()
    change(world)
    after = _receipt(world)
    other = "deploy" if digest == "build" else "build"
    assert getattr(after, digest) != getattr(before, digest)
    assert getattr(after, other) == getattr(before, other)


def test_a_link_in_the_context_is_its_target_string(world):
    before = _receipt(world)
    (world.ctx / "link").unlink()
    (world.ctx / "link").symlink_to("Dockerfile")
    after = _receipt(world)
    assert after.build != before.build
    assert after.deploy == before.deploy


def test_a_build_arg_changes_only_the_build_digest(world):
    before = _receipt(world)
    world.projects[0].docker_settings.images = (
        DockerImage(
            name="img",
            dockerfile=world.image.dockerfile,
            context=world.image.context,
            build_args=(("V", "2"),),
            context_files=world.image.context_files,
        ),
        world.projects[0].docker_settings.images[1],
    )
    after = _receipt(world)
    assert after.build != before.build
    assert after.deploy == before.deploy


@pytest.mark.parametrize(
    "kw",
    [{"env": {"X": "1"}}, {"services": ["api"]}, {"provide": {"db": "c"}}],
    ids=["env", "services", "provide"],
)
def test_caller_choices_change_the_deploy_digest(world, kw):
    before, after = _receipt(world), _receipt(world, **kw)
    assert after.deploy != before.deploy
    assert after.build == before.build


def test_a_pass_env_value_and_its_absence_are_both_recorded(world, monkeypatch):
    before = _receipt(world)
    monkeypatch.setenv("SHELL_TOKEN", "t2")
    changed = _receipt(world)
    monkeypatch.delenv("SHELL_TOKEN")
    unset = _receipt(world)
    monkeypatch.setenv("SHELL_TOKEN", "")
    empty = _receipt(world)
    assert len({before.deploy, changed.deploy, unset.deploy, empty.deploy}) == 4


def test_an_unreadable_input_raises_oserror(world):
    world.envf.unlink()
    with pytest.raises(OSError, match=r"caller\.env"):
        _receipt(world)


def test_no_adapter_runs(world):
    with patch("otto.docker.deployment.adapter_for") as adapter_for:
        _receipt(world)
    adapter_for.assert_not_called()


# ---------------------------------------------------------------------------
# The memo
# ---------------------------------------------------------------------------


def _counting_opens(monkeypatch):
    opened: list[str] = []
    real = Path.open

    def _open(self, mode="r", *a, **kw):
        if "b" in mode and "r" in mode:  # reads for a digest, not the test's own writes
            opened.append(str(self))
        return real(self, mode, *a, **kw)

    monkeypatch.setattr(Path, "open", _open)
    return opened


def test_the_memo_reads_an_unchanged_file_once(tmp_path, monkeypatch):
    f = tmp_path / "f"
    f.write_text("x")
    opened = _counting_opens(monkeypatch)
    assert receipt_mod._file_sha(f) == receipt_mod._file_sha(f)
    assert opened == [str(f)]


def test_the_memo_rereads_after_the_mtime_moves(tmp_path, monkeypatch):
    f = tmp_path / "f"
    f.write_text("x")
    opened = _counting_opens(monkeypatch)
    receipt_mod._file_sha(f)
    st = f.stat()
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    receipt_mod._file_sha(f)
    assert opened == [str(f), str(f)]


def test_the_memo_rereads_a_same_size_rewrite_with_its_mtime_restored(tmp_path, monkeypatch):
    f = tmp_path / "f"
    f.write_text("x")
    st = f.stat()
    opened = _counting_opens(monkeypatch)
    first = receipt_mod._file_sha(f)
    # The ctime moves on the rewrite; on a coarse clock it may not, so wait it out.
    while True:
        f.write_text("y")
        os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
        if f.stat().st_ctime_ns != st.st_ctime_ns:
            break
    second = receipt_mod._file_sha(f)
    assert len(opened) == 2
    assert first != second


# ---------------------------------------------------------------------------
# On the parent
# ---------------------------------------------------------------------------


def test_the_receipt_lives_beside_the_launcher():
    path = receipt_path(ROOT, "p")
    assert path.parent == use_case_launcher(ROOT, "p").parent
    assert path.name == RECEIPT_NAME


@pytest.mark.asyncio
async def test_write_then_read_round_trips():
    host = _wire(_host("test3", "10.10.200.13"))
    receipt = Receipt(version=RECEIPT_VERSION, deploy="d", build=None)
    await write_receipt(host, "p", receipt)

    ((name, dest, text),) = host.staged  # type: ignore[attr-defined]
    assert Path(dest) / name == receipt_path(ROOT, "p")
    host.exec = AsyncMock(return_value=_ok(text))  # type: ignore[method-assign]
    assert await read_receipt(host, "p") == receipt
    (cmd,) = [c.args[0] for c in host.exec.await_args_list]
    assert str(receipt_path(ROOT, "p")) in cmd


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [
        _fail("No such file or directory"),
        _ok("not json"),
        _ok(json.dumps({"version": RECEIPT_VERSION + 1, "deploy": "d", "build": None})),
        _ok(json.dumps({"version": RECEIPT_VERSION})),
        _ok("[]"),
    ],
    ids=["absent", "garbage", "wrong-version", "missing-keys", "not-a-mapping"],
)
async def test_read_is_none_for_what_is_not_a_receipt(answer):
    host = _host("test3", "10.10.200.13")
    host.exec = AsyncMock(return_value=answer)  # type: ignore[method-assign]
    assert await read_receipt(host, "p") is None


@pytest.mark.asyncio
async def test_a_dry_run_reads_and_writes_nothing():
    host = _wire(_host("test3", "10.10.200.13"))
    with patch.object(receipt_mod, "is_dry_run", return_value=True):
        assert await read_receipt(host, "p") is None
        with pytest.raises(Exception, match="receipt"):
            await write_receipt(host, "p", Receipt(RECEIPT_VERSION, "d", None))
    assert host.exec.await_count == 0
    assert host.put.await_count == 0


# ---------------------------------------------------------------------------
# The daemon probes
# ---------------------------------------------------------------------------


def _answering(host, answers):
    async def _exec(cmd, *_a, **_kw):
        host.asked.append(cmd)
        for needle, result in answers.items():
            if needle in cmd:
                return result
        return _ok("")

    host.asked = []
    host.exec = AsyncMock(side_effect=_exec)
    return host


@pytest.mark.asyncio
async def test_stack_present_counts_a_stopped_container():
    host = _answering(_host("test3", "10.10.200.13"), {"docker ps -aq": _ok("stopped-cid")})
    assert await stack_present(host, "p") is True
    (cmd,) = host.asked
    assert "label=com.docker.compose.project=p" in cmd
    assert "label=com.docker.compose.oneoff=False" in cmd


@pytest.mark.asyncio
async def test_stack_present_is_false_for_no_container_and_none_when_unreadable():
    host = _answering(_host("test3", "10.10.200.13"), {})
    assert await stack_present(host, "p") is False
    host = _answering(_host("test3", "10.10.200.13"), {"docker ps": _fail("denied")})
    assert await stack_present(host, "p") is None


@pytest.mark.asyncio
async def test_the_probes_answer_none_under_a_dry_run():
    host = _answering(_host("test3", "10.10.200.13"), {})
    with patch.object(compose_mod, "is_dry_run", return_value=True):
        assert await stack_present(host, "p") is None
        assert await stack_healthy(host, "p") is None
    assert host.asked == []


def test_an_explicit_full_list_is_not_the_unnamed_deploy(world):
    """``up api db web`` starts a profiled service that a bare ``up`` leaves out."""
    full = _receipt(world, services=["api", "db", "web"])
    assert _receipt(world, services=None) != full
    assert _receipt(world, services=["web", "db", "api"]) == full


@pytest.mark.asyncio
async def test_a_profiled_service_starts_only_when_up_names_it(tmp_path):
    """The receipt follows the real ``up``: names, or none, decide whether a profile runs."""
    compose = _compose_file(
        tmp_path,
        "core",
        services=("api", "debug"),
        text="services:\n  api:\n    image: a\n  debug:\n    image: d\n    profiles: [dbg]\n",
    )
    project = _project("a", _frag(), composes=[compose])
    ups = {}
    for key, services in (("bare", None), ("named", ["api", "debug"])):
        host = _wire(_host("test3", "10.10.200.13"))
        with _install(_lab(host), [project]):
            await deploy("integration", parent="test3", services=services)
            receipt = local_receipt("integration", parent="test3", build=False, services=services)
        (up,) = [c for c in host.commands if " up -d" in c]  # type: ignore[attr-defined]
        (text,) = [t for n, _d, t in host.staged if n == RECEIPT_NAME]  # type: ignore[attr-defined]
        assert json.loads(text)["deploy"] == receipt.deploy
        ups[key] = (up, receipt.deploy)
    assert not ups["bare"][0].endswith(" debug")
    assert ups["named"][0].endswith(" api debug")
    assert ups["bare"][1] != ups["named"][1]


def test_a_fifo_in_the_context_is_recorded_by_its_mode_without_opening_it(world):
    before = _receipt(world)
    os.mkfifo(world.ctx / "pipe")
    after = _receipt(world)
    assert after.build != before.build
    assert after.deploy == before.deploy


_UP = "running Up 2 minutes"
_DONE = "exited Exited (0) 1 minute ago"


def _listing(*lines):
    """The health probe's answer: one ``<state> <status>`` line per non-one-off container."""
    return {"--format": _ok("".join(f"{line}\n" for line in lines))}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("lines", "healthy"),
    [
        ([_UP], True),
        ([_UP, _DONE], True),
        ([_UP, "exited Exited (1) 1 minute ago"], False),
        ([_UP, "exited Exited (137) 1 minute ago"], False),
        ([_UP, "restarting Restarting (1) 3 seconds ago"], False),
        ([_UP, "created Created"], False),
        ([_UP, "paused Up 2 minutes (Paused)"], False),
        ([_UP, "dead Dead"], False),
        ([_DONE, _DONE], False),
        ([], False),
        ([_UP, "something unexpected"], False),
        ([_UP, "exited"], False),
        (["Up 2 minutes"], False),
    ],
    ids=[
        "running",
        "a-one-shot-exited-0-beside-a-running-one",
        "exited-1",
        "killed",
        "restarting",
        "created",
        "paused",
        "dead",
        "stopped-cleanly-nothing-running",
        "no-containers",
        "unknown-state",
        "exited-without-a-status",
        "no-state-column",
    ],
)
async def test_stack_healthy_reads_every_containers_state(lines, healthy):
    host = _answering(_host("test3", "10.10.200.13"), _listing(*lines))
    assert await stack_healthy(host, "p") is healthy
    (cmd,) = host.asked
    assert cmd == (
        "docker ps -a --filter label=com.docker.compose.project=p "
        "--filter label=com.docker.compose.oneoff=False --format '{{.State}} {{.Status}}'"
    )


@pytest.mark.asyncio
async def test_a_one_off_in_any_state_does_not_affect_health():
    """The probe filters ``docker compose run`` one-offs out by label, as the daemon would."""
    containers = [
        ("False", _UP),
        ("True", "exited Exited (1) 1 minute ago"),
        ("True", "restarting Restarting (1) 3 seconds ago"),
    ]

    async def _exec(cmd, *_a, **_kw):
        kept = [s for oneoff, s in containers if "oneoff" not in cmd or f"oneoff={oneoff}" in cmd]
        return _ok("".join(f"{s}\n" for s in kept))

    host = _host("test3", "10.10.200.13")
    host.exec = AsyncMock(side_effect=_exec)  # type: ignore[method-assign]
    assert await stack_healthy(host, "p") is True


@pytest.mark.asyncio
async def test_a_profiled_service_never_started_is_not_listed_so_the_stack_is_healthy():
    """An unnamed ``up`` leaves a ``profiles:`` service uncreated: it has no container to judge."""
    host = _answering(_host("test3", "10.10.200.13"), _listing(_UP))
    assert await stack_healthy(host, "p") is True


@pytest.mark.asyncio
async def test_stack_healthy_is_none_when_unreadable():
    host = _answering(_host("test3", "10.10.200.13"), {"--format": _fail("denied")})
    assert await stack_healthy(host, "p") is None


def _copy_of_a_project_at(root: Path):
    """One project with a compose file, a sidecar, a build context and two env files, at *root*."""
    root.mkdir(parents=True)
    (root / "app.env").write_text("A=1\n")
    compose = _compose_file(
        root, "core", text="services:\n  api:\n    image: alpine\n    env_file: app.env\n"
    )
    ctx = root / "ctx"
    ctx.mkdir()
    (ctx / "Dockerfile").write_text("FROM alpine\n")
    shared = root / "shared.txt"
    shared.write_text("shared\n")
    image = DockerImage(
        name="img",
        dockerfile=ctx / "Dockerfile",
        context=ctx,
        context_files=(("from-elsewhere.txt", shared),),
    )
    (root / "one.env").write_text("X=1\n")
    (root / "two.env").write_text("Y=2\n")
    project = _project("a", _frag(), composes=[compose], images=(image,))
    return project, [root / "one.env", root / "two.env"]


def _receipt_of(project, env_files):
    host = _wire(_host("test3", "10.10.200.13"))
    with _install(_lab(host), [project]):
        return local_receipt("integration", parent="test3", build=True, env_files=env_files)


def test_the_same_inputs_in_another_directory_give_the_same_receipt(tmp_path):
    """Only what reaches the parent is fingerprinted, never a path on this machine."""
    here = _receipt_of(*_copy_of_a_project_at(tmp_path / "here"))
    there = _receipt_of(*_copy_of_a_project_at(tmp_path / "moved" / "there"))
    assert here == there


def test_env_files_in_another_order_give_another_receipt(tmp_path):
    project, env_files = _copy_of_a_project_at(tmp_path / "p")
    assert _receipt_of(project, env_files).deploy != _receipt_of(project, env_files[::-1]).deploy


@pytest.mark.asyncio
async def test_a_compose_file_that_is_not_utf8_is_reported_by_the_deploy_as_before(tmp_path):
    """The receipt hashes its bytes; the deploy's own read reports it, as it always has."""
    compose = _compose_file(tmp_path, "core")
    compose.path.write_bytes(b"services:\n  api:\n    image: \xff\n")
    project = _project("a", _frag(), composes=[compose])
    host = _wire(_host("test3", "10.10.200.13"))
    with _install(_lab(host), [project]):
        receipt = local_receipt("integration", parent="test3", build=False)
        with pytest.raises(UnicodeDecodeError) as caught:
            await deploy("integration", parent="test3")
    assert receipt.deploy
    with pytest.raises(UnicodeDecodeError) as direct:
        compose.path.read_text()
    assert str(caught.value) == str(direct.value)
    assert host.put.await_count == 0


@pytest.mark.parametrize("where", ["here", "moved/there"])
def test_a_fragment_cannot_name_the_files_fact_so_its_paths_never_reach_the_digest(tmp_path, where):
    """Only an adapter sees ``files`` (local paths); a fragment ``env`` naming it is refused."""
    from otto.docker.resolve import UseCaseResolutionError

    project, env_files = _copy_of_a_project_at(tmp_path / where)
    project.docker_settings.use_cases = (_frag(env={"F": "${otto:files.core}"}),)
    with pytest.raises(
        UseCaseResolutionError, match=r"'F': \$\{otto:files\.core\}: not a fact reference"
    ):
        _receipt_of(project, env_files)


def test_migrating_addr_to_ip_leaves_the_receipt_unchanged(tmp_path):
    """The receipt digests resolved values: ``${otto:parent.ip}`` digests as the address itself."""
    project, env_files = _copy_of_a_project_at(tmp_path / "p")
    project.docker_settings.use_cases = (_frag(env={"EDGE": "${otto:parent.ip}"}),)
    by_reference = _receipt_of(project, env_files)
    project.docker_settings.use_cases = (_frag(env={"EDGE": "10.10.200.13"}),)
    assert _receipt_of(project, env_files) == by_reference
