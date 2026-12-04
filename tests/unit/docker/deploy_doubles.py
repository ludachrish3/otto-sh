"""Test doubles for the use-case deploy tests: a wired parent, a project, an installed run.

Shared by every test module that drives :func:`~otto.docker.deployment.deploy`,
:func:`~otto.docker.deployment.teardown` or the planner through the real code
path with only the parent's transport mocked.
"""

import re
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from otto.config.scope import DockerCompose
from otto.host.element import Element
from otto.host.login_proxy import Cred
from otto.host.unix_host import UnixHost
from otto.labs.loader import Lab
from otto.result import CommandResult, Result
from otto.utils import Status
from tests._fixtures.bootstrap_seam import fake_bootstrap_result
from tests._fixtures.fake_project import fake_project
from tests.conftest import active_context

_COMPOSE_YAML = "services:\n  api:\n    image: alpine\n"


def _ok(out: str = "", command: str = "") -> CommandResult:
    return CommandResult(status=Status.Success, output=out, command=command, retcode=0)


def _compose_file(
    tmp_path: Path, handle: str, *, services=("api",), text=None, users=()
) -> DockerCompose:
    path = tmp_path / f"{handle}.yml"
    path.write_text(text if text is not None else _COMPOSE_YAML)
    return DockerCompose(path=path, name=handle, services=tuple(services), users=tuple(users))


_CONTEXT = Path(__file__).parent / "deploy_ctx"
"""A real one-Dockerfile build context: a deploy that builds reads its inputs for the receipt."""


def _image(name):
    return SimpleNamespace(
        name=name,
        dockerfile=_CONTEXT / "Dockerfile",
        context=_CONTEXT,
        context_files=(),
        target=None,
        build_args=(),
        is_archive=False,
        dockerfile_in_archive="",
    )


def _project(name, *fragments, composes=(), images=()):
    """A project table with docker settings, in the shape resolve/deploy read.

    ``images`` entries that are not strings (a real ``DockerImage``) are used
    as given. Name strings are wrapped as ``SimpleNamespace(name=...)`` (not bare
    strings): ``deploy`` only ever checks the tuple's truthiness, but
    ``compose_build``'s ``_names_for`` (the placement differential pins the
    two verbs against each other) reads ``.name`` off each declared image,
    the same shape ``DockerImage`` carries (``is_archive`` is what the
    build verbs' pre-flight asks of each, and a build dry run renders each
    one's ``docker build`` command from the rest).
    """
    return fake_project(
        name,
        docker_settings=SimpleNamespace(
            use_cases=tuple(fragments),
            composes=tuple(composes),
            images=tuple(_image(n) if isinstance(n, str) else n for n in images),
        ),
    )


def _host(host_id: str, ip: str) -> UnixHost:
    return UnixHost(
        ip=ip,
        element=Element(name=host_id),
        creds=[Cred(login="vagrant", password="vagrant")],
        docker_capable=True,
    )


def _wire(host: UnixHost, *, already_up: bool = False, cid: str = "cid1") -> UnixHost:
    """Mock the host's transport, recording commands and staged file content.

    ``host.commands`` is every ``exec`` string in order; ``host.staged`` is a
    list of ``(basename, remote dir, content)`` triples from ``put``.
    """
    commands: list[str] = []
    staged: list[tuple[str, str, str]] = []

    async def _exec(cmd, *_a, **_kw):
        commands.append(cmd)
        if "com.docker.compose.service=" in cmd:
            return _ok(cid)
        if "docker ps -q --filter label=com.docker.compose.project=" in cmd:
            return _ok("running-cid" if already_up else "")
        if "w() { for p in" in cmd:
            return _staged_walk(cmd, staged)
        return _ok(command=cmd)

    async def _put(paths, dest, mode=None):
        staged.extend((Path(p).name, str(dest), Path(p).read_text()) for p in paths)
        return Result(status=Status.Success, value={})

    host.exec = AsyncMock(side_effect=_exec)  # type: ignore[method-assign]
    host.put = AsyncMock(side_effect=_put)  # type: ignore[method-assign]
    host.commands = commands  # type: ignore[attr-defined]
    host.staged = staged  # type: ignore[attr-defined]
    return host


def _staged_walk(probe: str, staged: "list[tuple[str, str, str]]") -> CommandResult:
    """Answer the host's tree walk (``walk_script``) the way its shell would.

    Every directory and file ``put`` under the walked root, in the walk's
    framing, or ``t -`` when nothing was put there: the parent's view of what
    staging left behind.
    """
    root = re.search(r"if \[ -d (\S+) \]; then printf 't d", probe).group(1)  # type: ignore[union-attr]
    files = sorted(f"{d}/{name}" for name, d, _ in staged if d == root or d.startswith(root + "/"))
    if not files:
        return _ok("t -\nn 0\n", command=probe)
    dirs = sorted(
        {
            str(parent)
            for f in files
            for parent in Path(f).parents
            if str(parent).startswith(root + "/")
        }
    )
    lines = ["t d", *(f"d {d}" for d in dirs), *(f"f {f}" for f in files)]
    return _ok("\n".join([*lines, f"n {len(lines) - 1}"]) + "\n", command=probe)


def _lab(*hosts: UnixHost, name: str = "unix") -> Lab:
    lab = Lab(name=name)
    for host in hosts:
        lab.add_host(host)
    return lab


@contextmanager
def _install(lab, projects, ordered=None):
    """Install a run on *lab* and patch the composition root for the block.

    The deployment reads its lab off the active run and the run's projects from
    the context, which composes them through the patched root.
    """
    result = fake_bootstrap_result(projects, ordered=ordered or None)
    with (
        active_context(lab),
        patch("otto.bootstrap.bootstrap", return_value=result),
    ):
        yield
