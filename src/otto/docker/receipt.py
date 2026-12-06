"""The deploy receipt: a fingerprint of the inputs a use-case deploy deployed.

Every live :func:`~otto.docker.deployment.deploy` leaves one small JSON file
beside the env launcher in its compose staging directory, written once the
stack is up. It holds two sha256 digests computed locally, before the deploy
reads any input:

- ``deploy``: the committed compose files and the ``env_file:`` sidecars
  they name, the caller's env files and ``env``, each participating
  fragment's ``env`` (fact references resolved) and ``pass_env`` values from
  the invoking shell (an unset name recorded as unset), the services each
  host starts and whether ``up`` names them (a named service with
  ``profiles:`` starts, an unnamed one does not), the fragments the provider competition picked.
- ``build``: only when the deploy built. Per image it built: everything the
  staged context holds (each entry's path, mode and content, a link as its
  target string, a FIFO or socket by its mode alone), or an archive
  context's bytes and its Dockerfile
  selector, plus ``build_args`` and ``target``.

Each record is what reaches the parent: a file by its content and the name
it is staged under (a compose handle, a sidecar's name as the compose file
writes it, a context entry's path inside the context), never its path on
this machine, so moving the project directory changes no digest. The
``files`` fact (each compose handle's local path) is handed to adapters
only; a fragment ``env`` cannot name it. A host's own path-valued lab
field (``toolchain.tools[*].source``) can be referenced, and is digested
as the text it resolves to, like any other resolved value. The
caller's env files are fingerprinted by content alone, in the order given:
their order decides which value wins.

Comparing a receipt read back from the parent with one computed now answers
"is the running stack what these inputs would deploy?" without running an
adapter or contacting the daemon for anything but the file. The digests are
taken before the deploy reads its inputs, so an input that changes while a
deploy runs leaves a receipt that no longer matches: the stack reads as out
of date, never the reverse. A deploy that fails before its stack is up
writes no receipt. A failure after staging has already removed the older
receipt, since staging wipes the directory first. A failure before staging
(the image check, the build) leaves the older receipt in place, and it
still describes the stack that is still running.

Not fingerprinted: what an adapter adds, changes or names. Its env, its
rendered compose text and its extra files are not run or read, and an
``env_file:`` that only its rendered text names (not the committed file) is
not in the receipt. A change there does not make the stack read as out of
date.
"""

import dataclasses
import hashlib
import json
import os
import stat
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ..host.docker_host import parent_staging_root
from ..host.errors import HostCommandError
from ..host.host import Host, exec_own, is_dry_run
from ..host.shell_quote import path_operand
from ..result import CommandNotRunError
from .staging import compose_dir, context_members, env_file_sidecars

if TYPE_CHECKING:
    from ..config.scope import DockerImage
    from .deployment import UseCaseSite

RECEIPT_VERSION = 1
"""Mixed into both digests; a receipt of another version never matches."""

RECEIPT_NAME = "otto-receipt.json"
"""The receipt's file name, beside the env launcher in the compose staging directory."""

_SCRATCH_FACT = "<scratch_dir>"
"""What the per-invocation ``scratch_dir`` fact resolves to in a fingerprint.

A real one is a fresh temporary directory on every deploy, so a fragment
``env`` that names it would otherwise never match its own receipt."""


@dataclass(frozen=True)
class Receipt:
    """What one deploy deployed, as two digests."""

    version: int
    deploy: str
    """The digest of the compose and env inputs."""
    build: "str | None"
    """The digest of the built images' inputs; ``None`` when the deploy did not build."""


_SHA_MEMO: "dict[tuple[str, int, int, int, int, int], str]" = {}
"""Process-wide: a file whose identity, size, mtime and ctime are unchanged is not read again."""


def _file_sha(path: Path) -> str:
    """Return the sha256 of *path*'s content, reading it once per unchanged file.

    The key holds the ctime as well as the mtime, so a rewrite that restores
    the mtime is still read again. The memo trusts the filesystem's
    timestamps, is per process and is never evicted.

    Raises:
        OSError: *path* cannot be read.
    """
    st = path.stat()
    key = (str(path), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    digest = _SHA_MEMO.get(key)
    if digest is None:
        sha = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                sha.update(chunk)
        digest = _SHA_MEMO[key] = sha.hexdigest()
    return digest


class _Digest:
    """An ordered sha256 over framed records, so no two record lists hash alike."""

    def __init__(self, kind: str) -> None:
        self._sha = hashlib.sha256()
        self.add("otto-receipt", RECEIPT_VERSION, kind)

    def add(self, *fields: object) -> None:
        self._sha.update(json.dumps(fields, sort_keys=True).encode() + b"\n")

    def hexdigest(self) -> str:
        return self._sha.hexdigest()


def local_receipt(
    use_case: str,
    *,
    parent: "str | None",
    build: bool,
    env: "Mapping[str, str] | None" = None,
    env_files: "Sequence[Path] | None" = None,
    services: "Sequence[str] | None" = None,
    provide: "Mapping[str, str] | None" = None,
    project_name: "str | None" = None,
) -> Receipt:
    """Compute the receipt a :func:`~otto.docker.deployment.deploy` with these arguments writes.

    Reads the run's lab, the declared configuration and the local input
    files; no adapter is run and no host is contacted. *parent* ``None`` is
    the lab's default parent, as for ``deploy``.

    What an adapter adds, changes or names is not fingerprinted: its env,
    its rendered compose text, its extra files, and an ``env_file:`` that
    only its rendered text names.

    Raises:
        OSError: an input file cannot be read.
        ~otto.docker.observe.DockerVerbError: as ``deploy``.
        ~otto.docker.resolve.UseCaseResolutionError: as ``deploy``.
    """
    from .deployment import use_case_site

    site = use_case_site(
        use_case, parent=parent, provide=provide, services=services, project_name=project_name
    )
    return receipt_for(site, build=build, env=env, env_files=env_files)


def receipt_for(
    site: "UseCaseSite",
    *,
    build: bool,
    env: "Mapping[str, str] | None",
    env_files: "Sequence[Path] | None",
) -> Receipt:
    """Compute a receipt from a use-case site: what :func:`local_receipt` and ``deploy`` share.

    Raises:
        OSError: an input file cannot be read.
    """
    from .build import planned_builds
    from .deployment import (
        _built_units,
        _compose_entry,
        _files_fact,
        _units,
        up_names,
    )
    from .resolve import UseCaseResolutionError, build_facts, resolve_fact_refs

    resolution, services_filter = site.resolution, site.services_filter
    selection = resolution.selection
    use_case = selection.use_case
    deploy = _Digest("deploy")
    deploy.add("use-case", use_case)
    for sf in selection.fragments:
        deploy.add("fragment", sf.project.name, sf.fragment.provides, list(sf.fragment.composes))
    for host in site.acting:
        proj = site.on(host.host_id).compose_project
        # What `up` names as well as what runs: an unnamed `up` leaves a
        # service with `profiles:` out, a named one starts it.
        deploy.add("host", host.host_id, proj, host.services, up_names(host, services_filter))
        units = _units(host.fragments)
        facts = build_facts(
            selection,
            resolution.lab,
            compose_project=proj,
            parent_id=host.host_id,
            files=_files_fact(units),
            scratch_dir=_SCRATCH_FACT,
        )
        for sf in host.fragments:
            deploy.add("env", sf.project.name, resolve_fact_refs(sf.fragment.env, facts))
            for name in sf.fragment.pass_env:
                deploy.add("pass_env", sf.project.name, name, os.environ.get(name))
        for unit in units:
            for handle in unit.handles:
                path = _compose_entry(unit.project, handle).path
                deploy.add("compose", unit.project.name, handle, _file_sha(path))
                try:
                    sidecars = env_file_sidecars(handle, path.read_text(), path.parent)
                except (UseCaseResolutionError, UnicodeDecodeError):
                    # A committed text only its adapter renders into valid
                    # compose, or one that is not UTF-8: its bytes above are
                    # what it deploys from. The deploy's own read of the file
                    # reports one it cannot decode, as it always has.
                    deploy.add("sidecars-unread", unit.project.name, handle)
                    continue
                for rel, local in sidecars:
                    sha = _file_sha(local) if local is not None else None
                    deploy.add("sidecar", unit.project.name, handle, rel, sha)
    for path in env_files or ():
        # Content only, in the order given: the path is where it sits on this
        # machine, which never reaches the parent (its pairs go into the launcher).
        deploy.add("env-file", _file_sha(Path(path)))
    deploy.add("caller-env", dict(env or {}))

    built: "str | None" = None
    if build:
        digest = _Digest("build")
        for host in site.acting:
            for unit in _built_units(host):
                # The same call `deploy`'s build makes, so the same images.
                for planned in planned_builds(unit.project):
                    _add_image(digest, unit.project.name, planned.image)
        built = digest.hexdigest()
    return Receipt(version=RECEIPT_VERSION, deploy=deploy.hexdigest(), build=built)


def _add_image(digest: _Digest, project: str, image: "DockerImage") -> None:
    """Fingerprint one image's build inputs, as staging ships them."""
    digest.add("image", project, image.name, image.target, [list(a) for a in image.build_args])
    if image.is_archive:
        digest.add("archive", _file_sha(image.context), image.dockerfile_in_archive)
        return
    try:
        dockerfile = image.dockerfile.relative_to(image.context).as_posix()
    except ValueError:
        dockerfile = image.dockerfile.name
    digest.add("dockerfile", dockerfile)
    for member in context_members(image):
        st = member.source.stat() if member.follow_links else member.source.lstat()
        mode = stat.S_IMODE(st.st_mode)
        if stat.S_ISLNK(st.st_mode):
            digest.add("link", member.arcname, str(member.source.readlink()))
        elif stat.S_ISDIR(st.st_mode):
            digest.add("dir", member.arcname, mode)
        elif not stat.S_ISREG(st.st_mode):
            # A FIFO, socket or device: opening it could block, so its mode stands for it.
            digest.add("special", member.arcname, mode)
        else:
            digest.add("file", member.arcname, mode, _file_sha(member.source))


def receipt_path(root: Path, compose_project: str) -> Path:
    """Where a deploy of *compose_project* under staging root *root* leaves its receipt. PURE."""
    return compose_dir(root, compose_project) / RECEIPT_NAME


async def write_receipt(parent: Host, compose_project: str, receipt: Receipt) -> None:
    """Write *receipt* into *compose_project*'s staging on *parent*, which staging has made.

    Raises:
        ~otto.result.CommandNotRunError: this is a dry run; nothing is written.
        ~otto.result.HostCommandError: the copy failed.
    """
    if is_dry_run():
        raise CommandNotRunError(
            f"write_receipt({compose_project})",
            host=getattr(parent, "id", ""),
            detail="No deploy receipt was written.",
        )
    remote = receipt_path(parent_staging_root(parent), compose_project)
    with tempfile.TemporaryDirectory(prefix="otto-receipt-") as tmp:
        local = Path(tmp) / RECEIPT_NAME
        local.write_text(json.dumps(dataclasses.asdict(receipt), sort_keys=True))
        from ..host.remote_path import literally  # function-local: off the start-up graph

        result = await literally(parent.put([local], remote.parent))
    if not result.is_ok:
        raise HostCommandError(f"failed to write the deploy receipt {remote}: {result.msg}")


async def read_receipt(parent: Host, compose_project: str) -> "Receipt | None":
    """Read back the receipt the last deploy of *compose_project* left on *parent*.

    ``None`` when there is none, it cannot be read, it is not a receipt of
    this version, or this is a dry run (which reads nothing).
    """
    if is_dry_run():
        return None
    remote = receipt_path(parent_staging_root(parent), compose_project)
    result = await exec_own(parent, f"cat {path_operand(remote)}")
    if not result.status.is_ok:
        return None
    try:
        data = json.loads(result.output)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("version") != RECEIPT_VERSION:
        return None
    deploy, build = data.get("deploy"), data.get("build", 0)
    if not isinstance(deploy, str) or not (build is None or isinstance(build, str)):
        return None
    return Receipt(version=RECEIPT_VERSION, deploy=deploy, build=build)
