"""
File staging onto a parent host.

Building an image and running ``docker compose`` both require getting the
relevant files (Dockerfile, build context, compose YAML) onto the parent
host that runs the docker daemon. This module wraps that with a small,
predictable layout under the parent's private staging root,
``/tmp/otto-docker-<login>/`` (:func:`~otto.host.docker_host.staging_root`),
which :func:`~otto.host.docker_host.ensure_private_root` creates with mode
0700, or verifies, before every write there. Under the root, each tree is
keyed by a compose project name: the per-project stack's
(:func:`~otto.docker.compose.get_user_compose_project`, which also keys a
project's builds) or a use-case's
(:func:`~otto.docker.compose.use_case_project`). Both carry the
``OTTO_COMPOSE_SUFFIX`` (or user), so one account's sessions on one parent
under distinct suffixes never share a tree. Two sessions of one account with
the same suffix, or with none set, share one: independent sessions need
distinct suffixes.

Layout, under the root::

    <key>/
        build/<image>/<context-as-tar>     # extracted build context
        build/<image>.<archive>            # an archive context, uploaded unopened
        compose/<n>/<basename>.yml         # one numbered dir per compose file
        compose/<n>/<sidecar relative path> # env_file: sidecars, same numbering
        compose/otto-env.sh                # the use case's env launcher
        compose/otto-receipt.json          # the deploy receipt (otto.docker.receipt)

Every path builder takes the root as its first argument, so the layout is
one decision whichever root it lands under: the private one, or the older
shared one a teardown may still read back from
(:func:`trusted_legacy_staging`).

Who removes what, under the private root:

- ``build/`` — the build removes its staged input, archive or context, once
  ``docker build`` has run, and the dirs that leaves empty. Best-effort: a
  failed removal is a warning, and the next stage recovers from it.
- ``compose/`` of a stack — emptied and re-created by each staging of the
  stack's compose files (:func:`stage_compose_files`, :func:`stage_use_case`),
  and removed by the rollback of a failed start only when no other start of
  the stack holds a claim (``compose.start.d/``, :func:`claim_compose_dir`)
  and the stack has no container.
- the whole ``<key>/`` tree of a compose stack — never ``down``: it is the
  record a later ``down`` reads back to scope what it removes.
- every tree a project owns — ``otto run cleanup``, through
  :func:`remove_project_tree` (:func:`~otto.docker.compose.remove_project_staging`),
  except a stack's while that stack still has containers. A stack's removal
  checks that in the same shell command (:func:`stack_cleanup_command`); it
  does not lock the tree, so cleanup must not run while the same stack (same
  user and suffix) is being deployed or built. Nothing removes staging under
  the older shared root; that stays a manual step.

A stack's tree and its ``compose/`` directory are removed by one function,
:func:`remove_staging_path`: a container may have written files there, through
a relative bind source, that the login cannot delete, and it removes those
through docker with an image the stack or its project vouches for, or says
why it did not. Build inputs, a build-only key's tree and the files staged
into a container or for an image product are removed plainly: only the
login wrote them.

The directory layout is stable across runs so nothing leaks into
per-invocation subdirs.
"""

import logging
import os
import re
import secrets
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ..config.scope import DockerCompose, DockerImage
from ..host.docker_host import (
    OwnershipProbe,
    ensure_private_root,
    parent_staging_root,
    probe_ownership,
)
from ..host.errors import HostCommandError, HostUnreachableError, StagingRefusedError
from ..host.host import Host, exec_own, is_dry_run
from ..host.shell_quote import path_operand, rm_f_command, rmdir_if_empty, shell_operand
from ..result import CommandNotRunError, CommandResult
from ..utils import Status

if TYPE_CHECKING:
    import asyncio
    from collections.abc import Callable, Iterable, Sequence
    from typing import Any

    from ..host.recursive_transfer import RemoteListing
    from ..host.unix_host import UnixHost

logger = logging.getLogger(__name__)

_LEGACY_ROOT = Path("/tmp/otto-docker")  # noqa: S108 — the shared root otto used before 0.18
"""Where otto before 0.18 staged for every account on a parent, world-readable.

Nothing is written here any more; a teardown reads a deployment staged here
back only through :func:`trusted_legacy_staging`."""


def _staging_failure(
    result: CommandResult, message: str
) -> HostUnreachableError | HostCommandError:
    """Pick the error type for a failed staging command; the text is the caller's.

    A command killed by its timeout never delivered a verdict, so it is an
    unreachable-host failure; anything else ran on the parent and reported
    the failure itself. Only for :meth:`~otto.host.host.Host.exec` results —
    ``put`` returns a plain :class:`~otto.result.Result`, which carries no
    ``timed_out`` to ask about.
    """
    return HostUnreachableError(message) if result.timed_out else HostCommandError(message)


@dataclass(frozen=True)
class StagingRemoval:
    """What :func:`remove_staging_path` did, for its caller to act on."""

    result: CommandResult
    """The command result the caller acts on."""

    outcome: "str | None"
    """:data:`STAGING_KEPT` or :data:`STAGING_UNREADABLE` when the guard reported one."""

    note: str
    """Why the removal through docker did not happen or did not succeed; empty otherwise."""


@dataclass(frozen=True)
class TrustedRefs:
    """The image references a caller vouches for, for the removal helper container."""

    refs: "tuple[str, ...]" = ()
    """Image references, in the order they are tried after the stack's own containers' images."""

    skipped: bool = False
    """Whether a compose ``image:`` was left out of *refs* for holding ``$``."""


def compose_staging_root(root: Path, project: str) -> Path:
    """Per-project staging directory under the parent's staging *root*."""
    return root / project


def stage_key(name: str) -> str:
    """One path segment for an image *name*, which may carry a registry, port and path."""
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", name)


def build_root(root: Path, project: str) -> Path:
    """Where *project*'s build inputs are staged under the parent's staging *root*."""
    return compose_staging_root(root, project) / "build"


def image_build_dir(root: Path, project: str, image_name: str) -> Path:
    """Where this image's context will live on the parent."""
    return build_root(root, project) / stage_key(image_name)


def compose_dir(root: Path, project: str) -> Path:
    """Per-project compose staging directory on the parent host."""
    return compose_staging_root(root, project) / "compose"


def image_archive_path(root: Path, project: str, image: DockerImage) -> Path:
    """Where an archive context is uploaded on the parent."""
    return build_root(root, project) / f"{stage_key(image.name)}.{image.context.name}"


async def stage_image_archive(parent: Host, project: str, image: DockerImage) -> Path:
    """Copy an archive context to the parent unchanged; return its path there.

    Raises:
        ~otto.result.CommandNotRunError: this is a dry run.
    """
    if is_dry_run():
        raise CommandNotRunError(
            f"stage_image_archive({project}/{image.name})",
            host=getattr(parent, "id", ""),
            detail="Nothing was copied to the parent.",
        )
    remote = image_archive_path(await ensure_private_root(parent), project, image)
    prepared = await exec_own(parent, f"mkdir -p {path_operand(remote.parent)}")
    if not prepared.status.is_ok:
        raise _staging_failure(
            prepared, f"failed to prepare {remote.parent} on the parent: {prepared.output}"
        )
    put_result = await parent.put([image.context], remote.parent)
    if not put_result.is_ok:
        raise HostCommandError(f"failed to copy the build archive to the parent: {put_result.msg}")
    uploaded = remote.parent / image.context.name
    moved = await exec_own(parent, f"mv -f {path_operand(uploaded)} {path_operand(remote)}")
    if not moved.status.is_ok:
        raise _staging_failure(moved, f"failed to place the build archive: {moved.output}")
    return remote


def relocated_dockerfile(image: DockerImage) -> str | None:
    """Return the name a Dockerfile outside *image*'s context is staged under, else ``None``.

    A Dockerfile that lives outside its directory context is added to the
    staged context at its root, under its basename; one inside the context
    ships with it and is not relocated.
    """
    try:
        image.dockerfile.relative_to(image.context)
    except ValueError:
        return image.dockerfile.name
    return None


@dataclass(frozen=True)
class ContextMember:
    """One entry of a staged directory build context, as the tar ships it."""

    arcname: str
    """Its path in the context, ``.``-rooted as the tar names it."""
    source: Path
    """The local path its bytes, mode or link target come from."""
    follow_links: bool
    """True when a link here ships its target's content, False when it ships as a link."""


def context_members(image: DockerImage) -> "list[ContextMember]":
    """List everything :func:`stage_image_context` puts in *image*'s staged context, in order.

    The context tree, its links as links; a Dockerfile that lives outside the
    context, at the root under its basename; then each ``context_files``
    source at its destination with links followed. Directories are entries
    too, each followed by its children in name order. The one walk both the
    staging tar and anything that fingerprints the context read, so the two
    cannot disagree about what a context holds.

    Raises:
        OSError: a path cannot be read.
    """
    members: "list[ContextMember]" = []

    def walk(source: Path, arcname: str, *, follow: bool) -> None:
        members.append(ContextMember(arcname, source, follow))
        is_dir = source.is_dir() if follow else (source.is_dir() and not source.is_symlink())
        if is_dir:
            for child in sorted(source.iterdir()):
                walk(child, f"{arcname}/{child.name}", follow=follow)

    walk(image.context, ".", follow=False)
    relocated = relocated_dockerfile(image)
    if relocated is not None:
        members.append(ContextMember(relocated, image.dockerfile, False))
    for destination, source in image.context_files:
        walk(source, f"./{destination}", follow=True)
    return members


async def stage_image_context(
    parent: Host,
    project: str,
    image: DockerImage,
) -> Path:
    """Tar the build context locally, ship it to the parent, untar it.

    Returns the absolute path on the parent of the extracted context
    directory. The Dockerfile is included verbatim under its declared
    name so ``docker build -f`` resolves it. Each ``context_files`` source is
    then added at its destination with symbolic links followed, so the content
    ships, not the link; links inside the context itself still ship as links.
    Callers run :func:`~otto.docker.build.check_declared_paths` first, which
    refuses dangling and looping links before anything is tarred.

    Raises:
        ~otto.result.CommandNotRunError: this is a dry run. Staging is four
            device touches (``rm -rf``, ``mkdir``, a ``put``, an untar) and a
            ``Path`` cannot carry "I staged nothing", so the only honest
            answer is to decline -- above the local tar as well as the remote
            copy, since a dry run should not write a tarball either.
    """
    if is_dry_run():
        raise CommandNotRunError(
            f"stage_image_context({project}/{image.name})",
            host=getattr(parent, "id", ""),
            detail="Nothing was tarred locally and nothing was copied to the parent.",
        )

    remote_dir = image_build_dir(await ensure_private_root(parent), project, image.name)

    # A plain removal: only the login writes a build context, and a failed
    # build's best-effort cleanup must never start a container.
    # Wipe and recreate to avoid mixing leftover files from an earlier build.
    # Checked, because `&&` makes a failed rm skip the mkdir silently and the
    # `tar -xf` below OVERLAYS rather than replaces: docker build would then
    # see a context still holding a file the user deleted locally, and produce
    # an image that still holds the deleted file.
    prepared = await exec_own(parent, recreate_command(remote_dir))
    if not prepared.status.is_ok:
        raise _staging_failure(
            prepared,
            f"failed to prepare the build-context dir {remote_dir} on the parent: "
            f"{prepared.output}",
        )

    with tempfile.NamedTemporaryFile(
        # One path segment (#1789): a `/` in a namespaced name made the prefix
        # a subdirectory of the temp dir that nothing creates.
        prefix=f"otto-docker-{stage_key(image.name)}-",
        suffix=".tar",
        delete=False,
    ) as tmp:
        tmp_path = Path(tmp.name)

    try:
        with tarfile.open(tmp_path, "w") as tar:
            # ``dereference`` is read per member, so setting it per entry
            # ships each one exactly as :func:`context_members` says.
            for member in context_members(image):
                tar.dereference = member.follow_links
                tar.add(member.source, arcname=member.arcname, recursive=False)

        put_result = await parent.put([tmp_path], remote_dir)
        if not put_result.is_ok:
            raise HostCommandError(f"failed to stage build context to parent: {put_result.msg}")

        # Extract on parent. Unbounded on purpose: this command's duration IS
        # the transfer (extracting the just-uploaded build context), which
        # scales with its size — a wall-clock bound here is meaningless
        # (see nc.py).
        remote_tar = remote_dir / tmp_path.name
        result = await exec_own(
            parent,
            f"tar -xf {path_operand(remote_tar)} -C {path_operand(remote_dir)} "
            f"&& {rm_f_command(remote_tar)}",
            timeout=float("inf"),
        )
        if not result.status.is_ok:
            # No timed-out arm: the timeout above is `inf` by design, so this
            # can only be the untar itself reporting failure.
            raise HostCommandError(f"failed to extract build context on parent: {result.output}")
    finally:
        tmp_path.unlink(missing_ok=True)

    return remote_dir


async def stage_compose_files(
    parent: Host,
    project: str,
    composes: list[DockerCompose],
    *,
    warn: bool = True,
    trusted_refs: "Callable[[], TrustedRefs]" = TrustedRefs,
) -> list[Path]:
    """Copy compose files to numbered directories on the parent.

    Numbered directories preserve the order the project listed them
    (which determines override precedence in ``docker compose -f a -f b``).
    Returns the absolute paths on the parent in the same order.

    *warn* gates the relative-bind-source advisory. ``compose_down`` re-runs
    this function purely to recover the ``-f`` paths for teardown, by which
    point this call's own ``rm -rf`` at the top has ALREADY wiped the
    directory the advisory would name -- so there it is a warning about a
    loss that has happened, on a path that is tearing the stack down anyway.
    The callers that actually stand a stack up keep the default.

    The directory is emptied by :func:`remove_staging_path`: files a container
    left there that the login cannot delete are removed through docker with
    one of *trusted_refs*.

    Raises:
        ~otto.result.CommandNotRunError: this is a dry run -- same reasoning
            as :func:`stage_image_context`, and the same reason the refusal
            is at the top rather than on the first result: ``compose_down``
            catches ``RuntimeError`` around this call, and
            ``CommandNotRunError`` IS one, so a decline raised from inside
            here is swallowed and re-reported as a failed tear-down.
    """
    if is_dry_run():
        raise CommandNotRunError(
            f"stage_compose_files({project})",
            host=getattr(parent, "id", ""),
            detail="No compose file was copied to the parent.",
        )

    base = compose_dir(parent_staging_root(parent), project)
    await _prepare_compose_dir(parent, project, base, trusted_refs)

    out: list[Path] = []
    for idx, compose in enumerate(composes):
        sub = base / str(idx)
        made = await exec_own(parent, f"mkdir -p {path_operand(sub)}")
        if not made.status.is_ok:
            raise _staging_failure(made, f"failed to create {sub} on the parent: {made.output}")
        try:
            authored = compose.path.read_text()
        except (OSError, ValueError):
            # OSError: missing/unreadable file. ValueError: `read_text` raises
            # UnicodeDecodeError (a ValueError subclass) on non-UTF-8 bytes --
            # `compose_down` wraps this call in `except RuntimeError` so a
            # staging failure cannot interrupt a teardown sweep; a ValueError
            # would sail straight through that guard. Either way, the put()
            # below reports an unreadable/unstageable compose file.
            authored = ""
        if warn:
            # Index 0's directory, not `sub`: `compose_command` is given only `-f`
            # and no `--project-directory`, so compose resolves EVERY
            # relative bind source (whichever file declares it) against the
            # directory of the first `-f` file, not each file's own.
            warn_relative_bind_sources(compose.path.name, authored, base / "0")
        put_result = await parent.put([compose.path], sub)
        if not put_result.is_ok:
            raise HostCommandError(f"failed to stage compose file {compose.path}: {put_result.msg}")
        out.append(sub / compose.path.name)
    return out


STAGING_KEPT = "otto-staging-kept"
"""What :func:`stack_cleanup_command` prints when the stack had containers: its staging stays."""

STAGING_UNREADABLE = "otto-staging-unreadable"
"""What :func:`stack_cleanup_command` prints when the stack's containers could not be listed."""


async def cleanup_project(
    parent: Host,
    project: str,
    *,
    stack: bool,
) -> CommandResult:
    """Remove the staging tree under *project* on the parent. Best-effort.

    The command result of :func:`remove_project_tree`, for callers that act on
    the result alone: they check ``.is_ok`` and :func:`cleanup_outcome`;
    best-effort callers ignore it.
    """
    removal = await remove_project_tree(parent, project, stack=stack)
    return removal.result


async def remove_project_tree(
    parent: Host,
    project: str,
    *,
    stack: bool,
    trusted_refs: "Callable[[], TrustedRefs]" = TrustedRefs,
) -> StagingRemoval:
    """Remove the staging tree under *project* on the parent, saying why it could not.

    The tree is under the parent's private staging root, which is verified
    first (:func:`~otto.host.docker_host.ensure_private_root`): a root otto
    cannot trust raises rather than have ``rm -rf`` run through it.

    A compose stack's tree (*stack*) goes through :func:`remove_staging_path`,
    guarded by the stack's container check (:func:`stack_cleanup_command`), so
    files a container left there that the login cannot delete are removed
    through docker with one of *trusted_refs*. Any other key's tree holds only
    build inputs the login uploaded, and is removed by a plain
    :func:`cleanup_command`: no container ever wrote there.
    """
    if stack:
        return await remove_staging_path(
            parent,
            compose_staging_root(parent_staging_root(parent), project),
            key=project,
            guarded=True,
            trusted_refs=trusted_refs,
        )
    root = await ensure_private_root(parent)
    return StagingRemoval(await exec_own(parent, cleanup_command(root, project)), None, "")


def cleanup_command(root: Path, project: str) -> str:
    """Return the ``rm -rf`` of *project*'s tree under *root*: what cleanup removes, previewed."""
    return f"rm -rf {path_operand(compose_staging_root(root, project))}"


def make_dir_command(path: Path) -> str:
    """Return the command that makes staging directory *path* and its missing parents."""
    return f"mkdir -p {path_operand(path)}"


def recreate_command(path: Path) -> str:
    """Return the command that empties staging directory *path*: remove it, then make it again."""
    return f"rm -rf {path_operand(path)} && {make_dir_command(path)}"


_UNSTAGE_MOUNT = "/otto-staging"
"""Where the removal helper container sees the directory it empties."""


def unstage_command(path: Path, image_id: str, names: "Sequence[str]", *, container: str) -> str:
    """Return the ``docker run`` that removes each of *names* inside directory *path* as root.

    The container runs ``rm`` from image *image_id* with no network, no
    pull and no health check, mounts *path* without its sub-mounts, and is
    removed when ``rm`` exits. An empty *names* raises :class:`ValueError`.
    Check :func:`mount_refusal` first: a path or name it refuses cannot be
    carried by this command.
    """
    if not names:
        raise ValueError("no name to remove: `rm -rf` with no operand succeeds and removes nothing")
    mount = f"type=bind,src={path},dst={_UNSTAGE_MOUNT},bind-recursive=disabled"
    operands = " ".join(path_operand(f"{_UNSTAGE_MOUNT}/{name}") for name in names)
    return (
        "docker run --rm --pull never --no-healthcheck --network none --user 0:0"
        f" --security-opt label=disable --name {shell_operand(container)}"
        f" --mount {shell_operand(mount)}"
        f" --entrypoint rm {shell_operand(image_id)} -rf {operands}"
    )


def mount_refusal(path: Path, names: "Sequence[str]") -> "str | None":
    """Return why :func:`unstage_command` cannot carry *path* and *names*, or ``None`` when it can.

    ``--mount`` splits its value at ``,`` and reads ``"`` as quoting, so
    a path holding either (or a newline) cannot be named there; a name holding a newline
    was listed ambiguously and is never passed to ``rm``, nor is ``.``, ``..``
    or a name holding ``/``, which would not name an entry directly in *path*.
    """
    for char in (",", '"', "\n"):
        if char in str(path):
            return f"{path} holds a {char!r}, which docker's --mount cannot carry"
    if any("\n" in name for name in names):
        return f"a name in {path} holds a newline"
    for name in names:
        if name in (".", "..") or "/" in name:
            return f"{name!r} in {path} is not a single file name"
    return None


def direct_names_command(path: Path) -> str:
    """Return the command that prints each name directly in directory *path*, one per line.

    Hidden names included, ``.`` and ``..`` not. It exits 4 when *path*
    cannot be read and searched (its globs would match nothing and read as
    empty), and 3 as soon as a name holds a newline, which one name per line
    cannot carry.
    """
    q = path_operand(path)
    return (
        f"[ -r {q} ] && [ -x {q} ] || exit 4; "
        "nl=$(printf '\\nx'); nl=${nl%x}; "
        f"for f in {q}/* {q}/.[!.]* {q}/..?*; do "
        '[ -e "$f" ] || [ -L "$f" ] || continue; '
        'case "${f##*/}" in *"$nl"*) exit 3;; esac; '
        "printf '%s\\n' \"${f##*/}\"; done"
    )


def stack_cleanup_command(root: Path, project: str, *, path: "Path | None" = None) -> str:
    """Return :func:`cleanup_command` guarded by the stack's own container check, as one command.

    *path* narrows the removal to one directory of *project*'s tree, such as
    its compose directory (:func:`compose_dir`), under the same check; by
    default the whole tree goes.

    The survey (:func:`~otto.docker.compose.staging_to_remove`) decides which
    trees to remove, but runs before the removal, as separate commands. A
    stack whose containers appeared since (a deployment of the same key) keeps
    its staging: the removal asks again, in the same shell, and prints
    :data:`STAGING_KEPT` instead of removing; a listing that fails prints
    :data:`STAGING_UNREADABLE`. This narrows the window between the check and
    the ``rm -rf`` to one shell command; it does not exclude a concurrent
    deployment, so cleanup must not run while the same stack (same user and
    suffix) is being deployed or built.
    """
    from ..host.docker_host import stack_containers_command  # lazy: only cleanup needs it

    removal = f"rm -rf {path_operand(path)}" if path is not None else cleanup_command(root, project)
    return (
        f"if c=$({stack_containers_command(project, all=True)}); then "
        f'if [ -z "$c" ]; then {removal}; else echo {STAGING_KEPT}; fi; '
        f"else echo {STAGING_UNREADABLE}; fi"
    )


def start_claims_dir(root: Path, project: str) -> Path:
    """Where the starts of *project* that are under way hold their claims, one file each.

    Inside the stack's tree, so the cleanup that removes the tree
    (:func:`cleanup_command`) removes every claim with it, a stale one too.
    """
    return compose_staging_root(root, project) / "compose.start.d"


def start_claim_path(root: Path, project: str, token: str) -> Path:
    """Return the claim file of the start of *project* that claimed as *token*."""
    return start_claims_dir(root, project) / token


def new_claim_token() -> str:
    """Return a fresh token for :func:`claim_compose_dir`.

    A start takes its token BEFORE it claims, so the ``finally`` that
    releases the claim holds the token even when the start is cancelled
    while the claim is being written: a claim nobody holds the token of
    would stay behind as a stale one.
    """
    return secrets.token_hex(8)


async def claim_compose_dir(parent: Host, project: str, token: "str | None" = None) -> str:
    """Add a claim for a start of *project* that is about to stage; return its token.

    Every start adds its own claim file under :func:`start_claims_dir` BEFORE
    it stages anything and keeps it until its start has ended
    (:func:`release_compose_claim`), success or failure. A rollback removes
    the compose directory only when its own claim was the last one and the
    stack has no container (:func:`rolled_back_staging_command`), so a
    concurrent start of the same stack that has claimed (and so maybe staged)
    but not yet run ``up`` keeps its files whichever start claimed first
    (#1659). A start that crashed with its claim in place leaves the files
    staged for good: the safe way to fail, until cleanup removes the tree.

    *token* is the start's own, from :func:`new_claim_token`; a fresh one
    is made when it is omitted.

    The claim is made a second time if the first one lost the directory to
    a rollback's ``rmdir`` between the ``mkdir`` and the write. The file is
    made with ``touch``, not a ``:`` redirection: a failed redirection on
    a special builtin ends a POSIX ``sh`` (dash, ash) before the retry.

    Raises:
        HostCommandError: the claim could not be written; staging would
            not have fared better.
    """
    root = await ensure_private_root(parent)
    token = token or new_claim_token()
    claim = start_claim_path(root, project, token)
    once = f"{make_dir_command(claim.parent)} && touch {path_operand(claim)}"
    written = await exec_own(parent, f"{{ {once}; }} 2>/dev/null || {{ {once}; }}")
    if not written.status.is_ok:
        raise _staging_failure(
            written, f"failed to claim the compose staging of {project}: {written.output}"
        )
    return token


async def release_compose_claim(parent: Host, project: str, token: str) -> None:
    """Remove the claim *token* of a start of *project* that has ended; never raises.

    A claim that cannot be removed stays behind as a stale one, which only
    keeps the staging from a later rollback: it is logged, never raised,
    because the start's own outcome is the one to report.
    """
    try:
        root = await ensure_private_root(parent)
        removed = await exec_own(parent, rm_f_command(start_claim_path(root, project, token)))
    except Exception as e:  # noqa: BLE001 — the start's own outcome is the one to report
        logger.warning(f"[docker] the staging claim of {project} could not be released: {e}")
        return
    if not removed.status.is_ok:
        logger.warning(
            f"[docker] the staging claim of {project} could not be released: {removed.output}"
        )


def rolled_back_staging_command(root: Path, project: str, token: str) -> str:
    """Return the removal of *project*'s compose directory by the start that claimed as *token*.

    One shell command. It removes the start's own claim, then asks for the
    stack's containers (``docker ps``, the slow step), and only then, as the
    last test before the ``rm -rf``, removes the claims directory with
    ``rmdir``, which succeeds only when no other claim is in it. Any other
    claim, any container, or a listing it cannot read keeps the files, and
    the command prints :data:`STAGING_KEPT` (or :data:`STAGING_UNREADABLE`).

    The window that remains is the gap between the ``rmdir`` and the
    ``rm -rf`` that follows it in the same shell: a start that claims and
    begins staging inside it loses its files, and fails on them loudly. A
    claim made while ``docker ps`` runs is seen, because the claim test
    comes after it.
    """
    from ..host.docker_host import stack_containers_command  # lazy: only a rollback needs it

    claims = path_operand(start_claims_dir(root, project))
    own = rm_f_command(start_claim_path(root, project, token))
    return (
        f"{own}; "
        f"if c=$({stack_containers_command(project, all=True)}); then "
        f'if [ -n "$c" ]; then echo {STAGING_KEPT}; '
        f"elif rmdir {claims} 2>/dev/null; then rm -rf {path_operand(compose_dir(root, project))}; "
        f"else echo {STAGING_KEPT}; fi; "
        f"else echo {STAGING_UNREADABLE}; fi"
    )


def cleanup_outcome(result: CommandResult) -> "str | None":
    """Return :data:`STAGING_KEPT` or :data:`STAGING_UNREADABLE` when *result* ends with one."""
    lines = result.output.strip().splitlines()
    last = lines[-1].strip() if lines else ""
    return last if last in (STAGING_KEPT, STAGING_UNREADABLE) else None


def build_input_cleanup_command(root: Path, project: str, path: Path) -> str:
    """Return the removal of one staged build input, then of the dirs it leaves empty.

    The ``rmdir`` is :func:`~otto.host.shell_quote.rmdir_if_empty`: a dir another
    input or the compose staging still uses is not empty, and stays. The private
    *root* itself is never removed.
    """
    # A plain removal: only the login writes a build input, and a failed
    # build's best-effort cleanup must never start a container.
    emptied = rmdir_if_empty(build_root(root, project), compose_staging_root(root, project))
    return f"rm -rf {path_operand(path)} && {emptied}"


def present_roots_command(root: Path, projects: "Sequence[str]") -> str:
    """Return a command printing each of *projects*' trees under *root* that exists, one a line."""
    trees = " ".join(path_operand(compose_staging_root(root, p)) for p in projects)
    return f'for d in {trees}; do [ -e "$d" ] && echo "$d"; done; true'


# ── removing a stack's staging that holds files the login cannot delete ──────

_HELPER_TIMEOUT_SECONDS = 120.0
"""How long one run of the removal helper container may take."""

_HELPER_REMOVAL_SECONDS = 30.0
"""How long the one attempt to remove a helper container that did not finish may take."""


@dataclass(frozen=True)
class _Fallback:
    """How the removal through docker ended: what stopped it, or that it reached the finish."""

    reason: str = ""
    """What stopped it, as a clause; empty when it reached the final removal."""

    result: "CommandResult | None" = None
    """A command that did not run to an exit status: reported instead of the refusal."""

    running: bool = False
    """It stopped because the stack has, or may have, a running container."""

    root_can_delete: bool = False
    """It stopped once the path's shape and the stack's state had been checked."""

    image: str = ""
    """The image reference whose helper ran ``rm`` on what was left, when one ran."""

    removal: "CommandResult | None" = None
    """That helper run's result: it ran to an exit status, whatever the status."""


def _ran(result: CommandResult) -> bool:
    """Return whether *result* is of a command that ran to an exit status."""
    return not result.timed_out and result.retcode >= 0


def _unfinished(result: CommandResult) -> str:
    """Describe a command that did not run to an exit status."""
    return "timed out" if result.timed_out else "did not run"


def _first_line(result: CommandResult) -> str:
    """Return the first non-empty line a command that ran printed, else its exit status."""
    for line in str(result.output).splitlines():
        if line.strip():
            return line.strip()
    return f"exit status {result.retcode}"


def _nonce() -> str:
    """Return a random name part for the proof file and the helper container."""
    return secrets.token_hex(8)


def _refuse_staging_path(parent: Host, path: Path, key: str) -> None:
    """Raise :class:`StagingRefusedError` unless *path* is *key*'s tree or its compose directory."""
    if not key or key in (".", "..") or "/" in key:
        raise StagingRefusedError(
            f"{parent.id}: {key!r} is not one path component; otto removes no staging by it"
        )
    root = parent_staging_root(parent)
    if path not in (compose_staging_root(root, key), compose_dir(root, key)):
        raise StagingRefusedError(
            f"{parent.id}: {path} is not the staging tree of {key} or its compose "
            f"directory under {root}; otto does not remove it"
        )


def _removal_note(
    parent: Host, path: Path, key: str, refusal: str, fallback: _Fallback, as_root: str = ""
) -> str:
    """Build the note on a removal through docker that did not happen or did not succeed.

    *as_root* is a clause on why otto's own removal as root did not happen or
    did not succeed, when it was considered.
    """
    note = f"this login could not delete {path} ({refusal}); {fallback.reason}"
    if as_root:
        note += f"; {as_root}"
    if fallback.running:
        from .compose import label_down_command  # compose imports this module

        note += (
            f". Take the stack down on {parent.id} with `{label_down_command(key)}` "
            "(it removes every container under the project's label), then repeat "
            "the operation"
        )
    if fallback.root_can_delete:
        note += (
            f". Someone with root on {parent.id} can delete {path} there, after "
            f"checking that nothing is mounted beneath it, for example with "
            f"`sudo rm -rf {path_operand(path)}`; then repeat the operation"
        )
    return note + "."


async def remove_staging_path(
    parent: Host,
    path: Path,
    *,
    key: str,
    then: str = "",
    guarded: bool = False,
    trusted_refs: "Callable[[], TrustedRefs]" = TrustedRefs,
) -> StagingRemoval:
    """Remove *key*'s staging tree or its compose directory *path* on *parent*, then run *then*.

    The one removal of a stack's staging. It first runs ``rm -rf`` of *path*
    (under the stack's container check, :func:`stack_cleanup_command`, when
    *guarded*; *path* must then be the whole tree) followed by *then*, and
    returns that when it succeeds or the guard keeps the tree. On a failure
    it runs the removal alone, so a failed *then*, a full disk or a host
    that does not answer is never taken for a refused removal; when that
    removal succeeds, *then* runs and is the result.

    When the removal alone is refused too, the files were most likely left
    by a container as another account, and otto removes them through docker,
    in order, stopping at the first thing that fails: every directory from
    the private root down to *path* must be one this session owns (read
    without following links); the stack must have no running container (an
    answer otto cannot read counts as running); the names directly in
    *path* are listed; a trusted image is resolved to its id (the images of
    the stack's own containers, then *trusted_refs*, called only here); a
    container of that image, as root, removes a file otto has just created
    there, which proves the daemon sees this directory and the image's
    ``rm`` works (an image that cannot start or has no ``rm`` gives way to
    the next); the same container then removes the listed names; and the
    first command runs again and is the result, logged as a WARNING when it
    succeeds. Only a command that ran to an exit status is evidence: one that
    timed out or did not run stops all of this and is the result. A helper
    container that did not finish is removed by name, once, under its own
    bound; a cancellation is re-raised after that. A tree that is gone by the
    time its directories are checked needs no docker: the first command runs
    again and is the result.

    The fallback's cost is linear in the number of trusted images: each one
    may get an inspection and a proof run, and each proof run has its own
    time limit.

    When the removal through docker stops once the path, the stack and the
    names were checked (the stops whose note names a root removal: no
    trusted image, no image that can run ``rm``, a docker without
    ``bind-recursive``, a helper that failed, or a final removal still
    refused), and every command so far ran to an exit status, otto removes
    *path* as root (issue #1895, reversing #1540's "no sudo"): only when the
    parent can elevate with no prompt left waiting
    (:func:`~otto.host.privilege.elevation_usable`) and nothing is mounted
    at or beneath *path*, through the shared root-work dispatch
    (``otto.host.product.root_work_results``). The first command then
    runs again and is the result, logged as a WARNING when it succeeds;
    otherwise the note says why otto did not remove it as root, or how that
    removal failed, before the root removal it names.

    The two container checks count differently on purpose. The
    cleanup guard (*guarded*) keeps the tree while the stack has ANY
    container, stopped ones included, because that staging scopes the
    stack's next ``down``. The fallback's own check stops only for a RUNNING
    container, because only a running one can still write into the tree
    while the helper empties it; a stopped one is harmless, and its image is
    the first one tried.

    The returned ``note`` is empty unless the removal through docker was
    entered and did not succeed. It is one or more sentences opening on a
    lower-case clause with no leading separator and ending with a full stop;
    a caller joins it after its own message with ``"; "``. It names the
    refused removal's first line, what stopped otto, the take-down command
    when the stack runs, and a root removal only once otto has checked the
    path and the stack.

    Raises:
        ~otto.host.errors.StagingRefusedError: *key* is not one path
            component, or *path* is neither of its two directories; nothing
            was run. Also from the private root's check.
        ~otto.host.errors.HostUnreachableError: reading the ownership of the
            directories never completed.
        ValueError: *guarded* with a *path* other than the whole tree.
    """
    _refuse_staging_path(parent, path, key)
    root = await ensure_private_root(parent)
    if guarded and path != compose_staging_root(root, key):
        raise ValueError("the stack's container check guards the removal of its whole tree only")
    removal = stack_cleanup_command(root, key) if guarded else f"rm -rf {path_operand(path)}"
    command = f"{removal} && {then}" if then else removal

    first = await exec_own(parent, command)
    if not _ran(first):
        return StagingRemoval(first, None, "")
    outcome = cleanup_outcome(first) if guarded else None
    if first.status.is_ok or outcome is not None:
        return StagingRemoval(first, outcome, "")

    refused = first
    if then:
        second = await exec_own(parent, removal)
        if not _ran(second):
            return StagingRemoval(second, None, "")
        outcome = cleanup_outcome(second) if guarded else None
        if outcome is not None:
            return StagingRemoval(second, outcome, "")
        if second.status.is_ok:
            return StagingRemoval(await exec_own(parent, then), None, "")
        refused = second

    refusal = _first_line(refused)
    fallback = await _through_docker(parent, root, path, key, trusted_refs)
    if fallback.reason:
        result = fallback.result if fallback.result is not None else refused
        if fallback.result is None and fallback.root_can_delete:
            return await _as_root(parent, path, key, command, guarded, refusal, fallback, result)
        note = _removal_note(parent, path, key, refusal, fallback)
        return StagingRemoval(result, None, note)

    finish = await exec_own(parent, command)
    settled = _settled(finish, guarded)
    if settled is not None:
        if fallback.image and settled.outcome is None:
            logger.warning(
                f"{parent.id}: {path} held files this login could not delete ({refusal}); "
                f"otto deleted them through docker with {fallback.image}"
            )
        return settled
    ended = _first_line(finish) if _ran(finish) else _unfinished(finish)
    if fallback.image and fallback.removal is not None:
        ran = fallback.removal
        if ran.retcode == 0:
            through = f"otto removed what was left in it through docker with {fallback.image}"
        else:
            through = (
                f"a container of {fallback.image} ran `rm` on what was left in it and exited "
                f"{ran.retcode} ({_first_line(ran)})"
            )
        why = _Fallback(
            reason=f"{through}, and this login's removal then still failed: {ended}",
            root_can_delete=True,
        )
        if _ran(finish):
            return await _as_root(parent, path, key, command, guarded, refusal, why, finish)
    else:
        why = _Fallback(
            reason="nothing was left inside it, and this login's removal then still failed: "
            f"{ended}"
        )
    return StagingRemoval(finish, None, _removal_note(parent, path, key, refusal, why))


def _settled(finish: CommandResult, guarded: bool) -> "StagingRemoval | None":
    """Return the answer when the final command settled the removal, else ``None``.

    Settled: the guard reported its outcome, or the command ran and succeeded.
    """
    outcome = cleanup_outcome(finish) if guarded and _ran(finish) else None
    if outcome is not None:
        return StagingRemoval(finish, outcome, "")
    if _ran(finish) and finish.status.is_ok:
        return StagingRemoval(finish, None, "")
    return None


_AS_ROOT_SECONDS = 120.0
"""How long otto's removal of a stack's staging as root may take."""

_MOUNT_ESCAPED = (" ", "\t", "\n", "\\")
"""Characters the mount table writes as octal escapes: a path holding one never matches."""

_MOUNTED_BENEATH = 3
"""The exit status of :func:`mounts_beneath_command` when something is mounted at or beneath it."""


def mounts_beneath_command(path: Path) -> str:
    """Return the command printing each mount point at or beneath *path*, from the mount table.

    It exits 0 when there is none, ``_MOUNTED_BENEATH`` when there is,
    and otherwise (no ``awk``, no ``/proc/self/mountinfo``) with another
    status. *path* must hold none of ``_MOUNT_ESCAPED``, which the table
    writes escaped; it is read from the environment, so ``awk`` expands
    nothing in it.
    """
    program = (
        '$5 == ENVIRON["P"] || index($5, ENVIRON["P"] "/") == 1 { print $5; found = 1 } '
        f"END {{ exit found ? {_MOUNTED_BENEATH} : 0 }}"
    )
    return f"P={path_operand(path)} awk {shell_operand(program)} /proc/self/mountinfo"


_NOT_AS_ROOT = "otto did not delete it as root: "
"""How a note opens its clause when otto did not run its removal as root."""


async def _remove_as_root(parent: Host, path: Path) -> "CommandResult | str":
    """Remove *path* as root on *parent*; return that run, or why otto did not run it.

    Only when the parent can elevate without a prompt left waiting
    (:func:`~otto.host.privilege.elevation_usable`) and nothing is mounted at
    or beneath *path*, so root's ``rm -rf`` stays inside the tree otto staged.
    The removal is root work like any other
    (``otto.host.product.root_work_results``): one simple command, with
    the host's own sudo or su.
    """
    from ..host.errors import PasswordRefusedError
    from ..host.privilege import elevation_usable
    from ..host.product import root_work_results

    usable = await elevation_usable(parent)
    if usable is not True:
        return f"this login cannot elevate on {parent.id} ({usable})"
    if any(char in str(path) for char in _MOUNT_ESCAPED):
        return (
            f"{path} holds a character the mount table escapes, so otto cannot check "
            "what is mounted beneath it"
        )
    mounts = await exec_own(parent, mounts_beneath_command(path))
    if not _ran(mounts):
        return f"checking the mounts beneath it {_unfinished(mounts)}"
    if mounts.retcode == _MOUNTED_BENEATH:
        return f"something is mounted at or beneath it ({_first_line(mounts)})"
    if not mounts.status.is_ok:
        return f"it could not read the mount table ({_first_line(mounts)})"
    try:
        results = await root_work_results(
            parent, f"rm -rf {path_operand(path)}", timeout=_AS_ROOT_SECONDS
        )
    except PasswordRefusedError as e:
        return f"the elevation refused the password ({e})"
    if results.status is Status.NotRun or not len(results):
        return "the removal did not run"
    return results[0]


async def _as_root(
    parent: Host,
    path: Path,
    key: str,
    command: str,
    guarded: bool,
    refusal: str,
    fallback: _Fallback,
    result: CommandResult,
) -> StagingRemoval:
    """Remove *path* as root once the docker route stopped short of it, then run *command* again.

    *fallback* is how the docker route stopped, after the path's shape, the
    stack's state and the names in *path* were checked; *result* is what is
    returned, with the note, when otto does not remove it as root. When it
    does and that succeeds, *command* (the first command: the removal and
    what follows it) runs again and is the result, logged as a WARNING when
    it succeeds.
    """

    def note(as_root: str) -> str:
        return _removal_note(parent, path, key, refusal, fallback, as_root)

    ran = await _remove_as_root(parent, path)
    if isinstance(ran, str):
        return StagingRemoval(result, None, note(_NOT_AS_ROOT + ran))
    if not _ran(ran) or not ran.status.is_ok:
        said = _first_line(ran) if _ran(ran) else _unfinished(ran)
        return StagingRemoval(ran, None, note(f"otto's removal of it as root failed: {said}"))
    finish = await exec_own(parent, command)
    settled = _settled(finish, guarded)
    if settled is not None:
        if settled.outcome is None:
            logger.warning(
                f"{parent.id}: {path} held files this login could not delete ({refusal}); "
                f"{fallback.reason}; otto deleted it as root"
            )
        return settled
    ended = _first_line(finish) if _ran(finish) else _unfinished(finish)
    return StagingRemoval(
        finish,
        None,
        note(f"otto removed it as root, and this login's command then still failed: {ended}"),
    )


async def _through_docker(
    parent: Host,
    root: Path,
    path: Path,
    key: str,
    trusted_refs: "Callable[[], TrustedRefs]",
) -> _Fallback:
    """Check *path* and the stack, then remove what is left in *path* through a trusted image.

    Returns what stopped it, or a record with no reason once the names in
    *path* are removed (or there were none) and the final removal is due.
    """
    stopped = await _shape_and_stack(parent, root, path, key)
    if stopped is not None:
        return stopped
    names = await _names_left(parent, path)
    if isinstance(names, _Fallback):
        return names
    if not names:
        return _Fallback()
    images = await _trusted_images(parent, key, trusted_refs)
    if isinstance(images, _Fallback):
        return images
    return await _prove_and_remove(parent, path, key, names, images)


_NOT_THROUGH_DOCKER = "otto did not delete it through docker: "
"""How a note opens its reason when otto stopped before any container ran."""


async def _shape_and_stack(parent: Host, root: Path, path: Path, key: str) -> "_Fallback | None":
    """Return why *path* may not be emptied through docker, or ``None`` when it may.

    Every directory from *root* down to *path* must be one this session owns,
    read without following links, and the stack *key* must have no running
    container (an answer otto cannot read counts as running).
    """
    stack_tree = compose_staging_root(root, key)
    chain = [root, stack_tree] if path == stack_tree else [root, stack_tree, path]
    try:
        probe = await probe_ownership(parent, chain)
    except StagingRefusedError as e:
        return _Fallback(reason=f"{_NOT_THROUGH_DOCKER}the shape check failed: {e}")
    if probe.missing(path):
        # Gone since the refusal: nothing is left to remove through docker,
        # and the final command (the removal and *then*) is the answer.
        return _Fallback()
    for directory in chain:
        problem = probe.owned_directory_problem(directory)
        if problem is not None:
            return _Fallback(
                reason=f"{_NOT_THROUGH_DOCKER}the shape check failed: {directory}: {problem}"
            )

    from .compose import _stack_already_up  # compose imports this module

    if await _stack_already_up(parent, key) is not False:
        return _Fallback(
            reason=f"{_NOT_THROUGH_DOCKER}the stack {key} has a running container, or otto "
            "could not tell whether it has one",
            running=True,
        )
    return None


_NAME_HOLDS_NEWLINE = 3
"""The exit status of :func:`direct_names_command` when a name holds a newline."""


async def _names_left(parent: Host, path: Path) -> "list[str] | _Fallback":
    """Return the names directly in *path*, or why they cannot be passed to a helper."""
    listed = await exec_own(parent, direct_names_command(path))
    if not _ran(listed):
        return _Fallback(
            reason=f"otto stopped: listing what is left in {path} {_unfinished(listed)}",
            result=listed,
        )
    if listed.retcode == _NAME_HOLDS_NEWLINE:
        return _Fallback(reason=f"{_NOT_THROUGH_DOCKER}a name in {path} holds a newline")
    if not listed.status.is_ok:
        return _Fallback(reason=f"{_NOT_THROUGH_DOCKER}otto could not list what is left in {path}")
    # Only a newline separates names: any other line break is part of a name.
    names = [name for name in str(listed.output).split("\n") if name]
    refusal = mount_refusal(path, names)
    if refusal is not None:
        return _Fallback(reason=f"{_NOT_THROUGH_DOCKER}{refusal}")
    return names


_NO_TRUSTED_IMAGE = (
    f"{_NOT_THROUGH_DOCKER}no trusted image was found (otto runs only "
    "the image of one of the stack's own containers, an image the project declares, or "
    "an image named outright in the compose files it was asked to bring up)"
)


async def _trusted_images(
    parent: Host, key: str, trusted_refs: "Callable[[], TrustedRefs]"
) -> "list[tuple[str, str]] | _Fallback":
    """Return each trusted image's ``(id, reference)``, each id once, or what stopped the search.

    The images of the stack's own containers come first, then the caller's
    references. A reference the daemon has no image for is dropped; an
    inspection that did not run to an exit status stops the search.
    """
    from ..host.docker_cli import image_id_of, inspect_container
    from ..host.docker_host import stack_containers_command

    found: "dict[str, str]" = {}
    listed = await exec_own(parent, stack_containers_command(key, all=True))
    if not _ran(listed):
        return _Fallback(
            reason=f"otto stopped: listing the stack's containers {_unfinished(listed)}",
            result=listed,
            root_can_delete=True,
        )
    containers = str(listed.output).split() if listed.status.is_ok else []
    for container in containers:
        inspection = await inspect_container(parent, container)
        if not _ran(inspection.result):
            return _Fallback(
                reason=f"otto stopped: inspecting the container {container} "
                f"{_unfinished(inspection.result)}",
                result=inspection.result,
                root_can_delete=True,
            )
        state = inspection.state
        if state is not None and state.image_id:
            found.setdefault(state.image_id, state.image_ref or state.image_id)
    trusted = trusted_refs()
    for reference in trusted.refs:
        image = await image_id_of(parent, reference)
        if not _ran(image.result):
            return _Fallback(
                reason=f"otto stopped: inspecting the image {reference} "
                f"{_unfinished(image.result)}",
                result=image.result,
                root_can_delete=True,
            )
        if image.id is not None:
            found.setdefault(image.id, reference)
    if not found:
        reason = _NO_TRUSTED_IMAGE
        if trusted.skipped:
            reason += (
                "; a compose image name holding `$` was not used, since otto does not interpolate"
            )
        return _Fallback(reason=reason, root_can_delete=True)
    return list(found.items())


async def _remove_helper(
    parent: Host, container: str, *, held: "asyncio.CancelledError | None" = None
) -> bool:
    """Remove the helper *container* once, under its own bound; return whether that is confirmed.

    With *held*, the cancellation is re-raised once the attempt has ended.
    """
    from ..host.docker_cli import missing, rm_container_command
    from ..lifecycle import compensate

    try:
        removed = await compensate(
            exec_own(
                parent,
                rm_container_command(container, force=True),
                timeout=_HELPER_REMOVAL_SECONDS,
            ),
            timeout=_HELPER_REMOVAL_SECONDS,
            what=f"{parent.id}: remove the helper container {container}",
            held=held,
        )
    except Exception:  # noqa: BLE001 -- unconfirmed, and said so in the note
        return False
    return (
        removed is not None
        and _ran(removed)
        and (removed.status.is_ok or missing(removed, "container"))
    )


async def _remove_proof(
    parent: Host, proof_path: Path, *, held: "asyncio.CancelledError | None" = None
) -> None:
    """Remove otto's proof file once, under its own bound; with *held*, re-raise it after."""
    from ..lifecycle import compensate

    try:
        await compensate(
            exec_own(parent, rm_f_command(proof_path), timeout=_HELPER_REMOVAL_SECONDS),
            timeout=_HELPER_REMOVAL_SECONDS,
            what=f"{parent.id}: remove otto's test file {proof_path}",
            held=held,
        )
    except Exception:  # noqa: BLE001 -- best effort; the stop the caller reports stands
        return


async def _run_helper(parent: Host, command: str, container: str) -> "tuple[CommandResult, str]":
    """Run a helper container; return its result and, when it did not finish, what is known of it.

    A helper that did not run to an exit status, or a cancellation or error
    while it runs, is removed by name (:func:`_remove_helper`); the error is
    re-raised after that.
    """
    from ..lifecycle import held_cancellation

    try:
        result = await exec_own(parent, command, timeout=_HELPER_TIMEOUT_SECONDS)
    except BaseException as exc:
        await _remove_helper(parent, container, held=held_cancellation(exc))
        raise
    if _ran(result):
        return result, ""
    if await _remove_helper(parent, container):
        return result, f"the helper container {container} {_unfinished(result)}, and was removed"
    return result, (
        f"the helper container {container} {_unfinished(result)}; it may still be there, "
        "its state is unknown"
    )


async def _prove_and_remove(
    parent: Host,
    path: Path,
    key: str,
    names: "list[str]",
    images: "list[tuple[str, str]]",
) -> _Fallback:
    """Find an image whose helper removes a file otto made in *path*, then remove *names* with it.

    The proof file is removed on every way out of the proof.
    """
    from ..lifecycle import held_cancellation

    nonce = _nonce()
    proof = f".otto-unstage-{nonce}"
    proof_path = path / proof
    container = f"otto-unstage-{key}-{nonce}"
    made = await exec_own(parent, f": > {path_operand(proof_path)}")
    if not _ran(made):
        return _Fallback(
            reason=f"otto stopped: creating its test file in {path} {_unfinished(made)}",
            result=made,
            root_can_delete=True,
        )
    if not made.status.is_ok:
        return _Fallback(
            reason=f"{_NOT_THROUGH_DOCKER}it could not create its test "
            f"file in {path}: {_first_line(made)}",
            root_can_delete=True,
        )
    try:
        chosen = await _proof(parent, path, proof, container, images)
    except BaseException as exc:
        await _remove_proof(parent, proof_path, held=held_cancellation(exc))
        raise
    await _remove_proof(parent, proof_path)
    if isinstance(chosen, _Fallback):
        return chosen
    image_id, reference = chosen
    removed, unfinished = await _run_helper(
        parent, unstage_command(path, image_id, names, container=container), container
    )
    if unfinished:
        return _Fallback(
            reason=f"otto stopped removing what is left in it through docker with {reference}: "
            f"{unfinished}",
            result=removed,
            root_can_delete=True,
        )
    return _Fallback(image=reference, removal=removed)


_CANNOT_START = (125, 126, 127)
"""``docker run`` exits: the daemon could not start the container, or its ``rm`` cannot run."""


async def _proof(
    parent: Host,
    path: Path,
    proof: str,
    container: str,
    images: "list[tuple[str, str]]",
) -> "tuple[str, str] | _Fallback":
    """Return the first image whose helper removed the file *proof* in *path*, else what stopped."""
    proof_path = path / proof
    could_not_start: "list[str]" = []
    for image_id, reference in images:
        ran, unfinished = await _run_helper(
            parent, unstage_command(path, image_id, [proof], container=container), container
        )
        if unfinished:
            return _Fallback(
                reason=f"otto stopped while trying {reference}: {unfinished}",
                result=ran,
                root_can_delete=True,
            )
        if ran.retcode in _CANNOT_START:
            could_not_start.append(f"{reference}: exit {ran.retcode} ({_first_line(ran)})")
            continue
        if ran.retcode != 0:
            return _Fallback(
                reason=f"otto stopped: a container of {reference} exited {ran.retcode} "
                f"({_first_line(ran)})",
                root_can_delete=True,
            )
        q = path_operand(proof_path)
        looked = await exec_own(parent, f"test -e {q} || test -L {q}")
        if not _ran(looked):
            return _Fallback(
                reason=f"otto stopped: looking for its test file in {path} {_unfinished(looked)}",
                result=looked,
                root_can_delete=True,
            )
        if looked.retcode == 0:
            return _Fallback(
                reason=f"otto stopped: the docker daemon does not see this directory (a "
                f"container of {reference} exited 0 and otto's test file is still there)",
                root_can_delete=True,
            )
        if looked.retcode != 1:
            return _Fallback(
                reason=f"otto stopped: it could not tell whether its test file in {path} "
                f"is gone ({_first_line(looked)})",
                root_can_delete=True,
            )
        return image_id, reference
    return _Fallback(
        reason="otto stopped: no trusted image could run `rm` there: " + "; ".join(could_not_start),
        root_can_delete=True,
    )


@dataclass
class ComposeFileToStage:
    """One compose file's FINAL text (adapter-rendered or verbatim) plus its origin dir."""

    handle: str
    text: str
    source_dir: Path


@dataclass
class StagedUseCase:
    """Where staging put things on the parent."""

    compose_paths: list[Path]
    launcher: Path


_COMPOSE_SUFFIX = ".yml"
"""The suffix every staged use-case compose file carries; the read-back keys on it."""


def use_case_compose_paths(
    root: Path, compose_project: str, files: "list[ComposeFileToStage]"
) -> list[Path]:
    """Where :func:`stage_use_case` will put each rendered compose file. PURE.

    The parent-side layout, computed without touching the parent, so a caller
    that has settled a deployment but must not contact a device -- a dry run
    rendering spec §12's exact compose command -- can name the ``-f`` paths
    the real run would use. :func:`stage_use_case` returns THIS function's
    answer rather than accumulating its own, so the preview and the staging
    cannot drift: one of them changing the layout changes both.
    """
    return use_case_compose_paths_for(root, compose_project, [f.handle for f in files])


def use_case_compose_paths_for(
    root: Path, compose_project: str, handles: "Sequence[str]"
) -> list[Path]:
    """Where :func:`stage_use_case` puts the compose files of *handles*, in order. PURE.

    Only a file's handle and its position decide its staged path, so a caller
    that has not rendered the texts can name the paths too.
    """
    base = compose_dir(root, compose_project)
    return [base / str(idx) / f"{handle}{_COMPOSE_SUFFIX}" for idx, handle in enumerate(handles)]


def use_case_launcher(root: Path, compose_project: str) -> Path:
    """Where :func:`stage_use_case` will put the use case's env launcher. PURE.

    Every compose call of the deployment runs under it (``sh <launcher>
    docker compose …``). Same reasoning as :func:`use_case_compose_paths`.
    """
    return compose_dir(root, compose_project) / "otto-env.sh"


def _resolution_error(message: str) -> Exception:
    """Build the use-case-staging refusal, importing its class function-scope.

    ``UseCaseResolutionError`` (``otto.docker.resolve``) already means exactly
    this: "a configuration error, settled before anything is staged or
    started" — reused here rather than a bare ``ValueError`` so the docker
    use-case error taxonomy is one decision, not two.
    Imported function-scope (not at module level) so a bare
    ``from .staging import stage_compose_files`` — what ``compose.py`` does
    today, and the only caller before this function existed — does not also
    pull ``otto.docker.resolve`` and its ``otto.config.scope`` import; only a
    caller that actually reaches a refusal pays for it. It still subclasses
    ``ValueError``, so every existing ``pytest.raises(ValueError, ...)`` and
    any caller's ``except ValueError`` keeps working unchanged.
    """
    from .resolve import UseCaseResolutionError

    return UseCaseResolutionError(message)


def _refuse_if_path_escapes(prefix: str, rel: str) -> None:
    """Refuse a relative reference that is absolute or climbs above its staging root.

    Compose accepts an absolute ``env_file:`` path (resolved against the
    filesystem, not the compose file) and a ``../`` reference (resolved
    against the compose file's own directory) — both legal Compose syntax.
    Staging cannot honor either without writing somewhere on the parent
    outside the parent's staging root (an absolute ref) or above the staging root
    the reference is supposed to land under (a ``../`` ref that normalizes
    outside it) — spec §8 constraint 5 says sidecars stay under ``<n>/``, so
    both are a loud, distinct refusal instead of a silent escape. Shared by
    project-committed ``env_file:`` refs (whose root is a numbered ``<n>/`` dir)
    and unclaimed ``extra_files`` keys (whose root is ``compose/`` itself) —
    both name a path relative to a staging subtree and need the identical
    guard, just phrased without assuming which root it is.
    """
    normalized = Path(os.path.normpath(rel))
    if Path(rel).is_absolute() or normalized.parts[:1] == ("..",):
        raise _resolution_error(
            f"{prefix} {rel!r}, which is absolute or escapes its staging "
            "root — it must resolve underneath it"
        )


def _env_file_refs(handle: str, ef: object) -> list[str]:
    """Normalize one service's ``env_file:`` value into a list of relative paths.

    Every Compose Spec shape is handled: a bare string, a list of strings,
    and the long form (``{path: ..., required: ...}``, Compose Spec >= 2.24)
    — dropping any of these silently is the exact defect spec §8 exists to
    close, so an unrecognized shape is a loud refusal naming the handle, not
    a skip.
    """
    if ef is None:
        return []
    if isinstance(ef, str):
        return [ef]
    if isinstance(ef, list):
        out: list[str] = []
        for entry in ef:
            if isinstance(entry, str):
                out.append(entry)
            elif isinstance(entry, dict) and isinstance(entry.get("path"), str):
                out.append(entry["path"])
            else:
                raise _resolution_error(
                    f"compose file {handle!r}: unrecognized env_file entry {entry!r} "
                    "— expected a string, or a mapping with a string 'path' key"
                )
        return out
    raise _resolution_error(
        f"compose file {handle!r}: unrecognized env_file value {ef!r} — expected "
        "a string, or a list of strings and/or mappings with a string 'path' key. "
        "A bare mapping is not a valid env_file value: the long form is a LIST "
        "entry (env_file: [{path: ...}]), never the value itself."
    )


def _parse_compose(text: str) -> "dict[str, Any] | BaseException | str":
    """Parse a rendered compose text: its top-level mapping, or why it has none.

    Returns the mapping (``{}`` for an empty file), the YAML error when the
    text does not parse, or the top level's type name when it parses to
    something other than a mapping. Never raises.
    """
    import yaml  # function-scope: keep staging import-light

    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as e:
        return e
    if doc is None:
        return {}
    if not isinstance(doc, dict):
        return type(doc).__name__
    return doc


def _compose_mapping_or_raise(handle: str, text: str) -> "dict[str, Any]":
    """Return the top-level mapping of compose file *handle*, refusing a text that has none.

    The rendered text must be valid YAML and its top level must be a mapping
    — that is the adapter contract; a template that is only valid post-render
    belongs INSIDE the adapter.
    """
    parsed = _parse_compose(text)
    if isinstance(parsed, BaseException):
        raise _resolution_error(
            f"compose file {handle!r}: rendered text is not valid YAML — the "
            f"adapter must return a fully rendered file: {parsed}"
        ) from parsed
    if isinstance(parsed, str):
        raise _resolution_error(
            f"compose file {handle!r}: rendered text's top level is a "
            f"{parsed}, not a mapping — the adapter must return "
            "a fully rendered compose document"
        )
    return parsed


def _services_in(doc: "dict[str, Any]") -> "list[dict[str, Any]]":
    """Return the service mappings of a parsed compose document, skipping any that is not one."""
    services = doc.get("services") or {}
    if not isinstance(services, dict):
        return []
    return [svc for svc in services.values() if isinstance(svc, dict)]


def _services_of(text: str) -> "list[dict[str, Any]] | None":
    """Return the service mappings of a compose text, or ``None`` when it has no top-level mapping.

    ``None`` for a text that does not parse (any error the parser raises)
    or whose top level is not a mapping; an empty file has no services
    (``[]``). Never raises.
    """
    try:
        parsed = _parse_compose(text)
    except Exception:  # noqa: BLE001 — a reader that never raises: a bad date, deep nesting
        return None
    return _services_in(parsed) if isinstance(parsed, dict) else None


def _literal_images(texts: "Iterable[str]") -> "tuple[list[str], bool]":
    """Return each service's literal ``image:`` in order, once, and whether one held ``$``."""
    refs: list[str] = []
    skipped = False
    for text in texts:
        for svc in _services_of(text) or []:
            image = svc.get("image")
            if not isinstance(image, str) or not image:
                continue
            if "$" in image:
                skipped = True
            elif image not in refs:
                refs.append(image)
    return refs, skipped


def trusted_refs_for(declared: "Iterable[str]", texts: "Iterable[str]" = ()) -> TrustedRefs:
    """Return the images a removal through docker may run: *declared*, then those *texts* name.

    The one place the rule is written: the references of the images a
    project declares, then each literal ``image:`` of the compose *texts*,
    in order, each once. An ``image:`` counts when it is a non-empty string
    without ``$`` (compose interpolates that at ``up`` time, which a static
    read cannot; ``skipped`` records that one was left out); a text that
    does not parse contributes nothing. Never raises.
    """
    named, skipped = _literal_images(texts)
    refs = list(dict.fromkeys(declared))
    refs += [ref for ref in named if ref not in refs]
    return TrustedRefs(tuple(refs), skipped=skipped)


def _collect_env_file_refs(handle: str, text: str) -> list[str]:
    """Relative env_file references in a rendered compose text (spec §8).

    The text is read through :func:`_compose_mapping_or_raise`, which states
    the adapter contract it refuses.
    """
    doc = _compose_mapping_or_raise(handle, text)
    refs: list[str] = []
    for svc in _services_in(doc):
        refs.extend(_env_file_refs(handle, svc.get("env_file")))
    return refs


def _relative_bind_sources(handle: str, text: str) -> "list[str]":
    """Return the relative bind-mount sources declared in a rendered compose text.

    Only sources that are RELATIVE to the compose file's directory --
    absolute ones are the author's own business (§ the design's silent
    case), and a bare name is a named volume, not a bind.
    """
    doc = _compose_mapping_or_raise(handle, text)
    out: "list[str]" = []
    for svc in _services_in(doc):
        volumes = svc.get("volumes")
        if not isinstance(volumes, list):
            continue  # a mapping or bare string here is not valid Compose; nothing to walk
        for entry in volumes:
            source = _volume_source(entry)
            # "$" means compose will interpolate this at `up` time from the
            # env file; a static walk genuinely cannot resolve it, and otto
            # must not warn about a path it has not evaluated.
            if source and "$" not in source and source.startswith(("./", "../")):
                out.append(source)
    return out


def _volume_source(entry: object) -> "str | None":
    """Return the host-side source of one ``volumes:`` entry, if it is a bind."""
    if isinstance(entry, str):
        return entry.split(":", 1)[0] or None
    if isinstance(entry, dict):
        if (entry.get("type") or "volume") != "bind":
            return None
        source = entry.get("source")
        return source if isinstance(source, str) and source else None
    return None


def warn_relative_bind_sources(handle: str, text: str, staged_dir: Path) -> None:
    """Warn that a relative bind source follows the compose file into staging.

    Not a refusal: the mount works, and a product may even want it. What it
    cannot survive is the NEXT deploy, and nothing in the author's own file
    says so.

    Advisory all the way down -- a text this cannot parse produces no
    warning and no error. ``stage_compose_files`` ships project-authored files
    verbatim and has never parsed them, so letting an advisory walk turn an
    unreadable compose file into a staging refusal would be a behaviour
    change smuggled in behind a warning. The use-case path keeps its own
    refusal in ``_collect_env_file_refs``, where it belongs.
    """
    try:
        sources = _relative_bind_sources(handle, text)
    except Exception:  # noqa: BLE001 -- advisory only; docker reports a bad compose file
        return
    for source in sources:
        resolved = Path(os.path.normpath(str(staged_dir / source)))
        logger.warning(
            f"[docker] compose file {handle!r} binds the relative source {source!r}, "
            rf"which resolves to {resolved} on the parent — otto re-creates that staging "
            rf"directory on every deploy, so anything written there is lost. Use an "
            rf"absolute path on the parent, or a named volume."
        )


def env_file_sidecars(handle: str, text: str, source_dir: Path) -> "list[tuple[str, Path | None]]":
    """Each distinct ``env_file:`` reference in a compose text, with its local file if any.

    In the order the text names them, each once. The local path is the
    reference resolved against *source_dir* when a file is there, else
    ``None`` (an adapter may generate it). The one finder staging and the
    deploy receipt share.

    Raises:
        ~otto.docker.resolve.UseCaseResolutionError: the text is not a YAML
            mapping, an entry has an unrecognized shape, or a reference is
            absolute or escapes its staging root.
    """
    out: "list[tuple[str, Path | None]]" = []
    seen: "set[str]" = set()
    for rel in _collect_env_file_refs(handle, text):
        if rel in seen:
            continue  # the same file referencing one env_file from two services stages it once
        seen.add(rel)
        _refuse_if_path_escapes(f"compose file {handle!r} declares env_file", rel)
        local = (source_dir / rel).resolve()
        out.append((rel, local if local.is_file() else None))
    return out


def _dest_for_relative_name(root: Path, rel: str) -> Path:
    """Where a relative name lands under *root*, preserving its own subdirectory.

    Shared by env_file sidecars (``root`` is a numbered ``<n>/`` dir) and
    unreferenced ``extra_files`` entries (``root`` is ``compose/`` itself) —
    both need "preserve the relative dir, don't flatten" and nothing else.
    """
    rel_parent = Path(rel).parent
    return root / rel_parent if str(rel_parent) != "." else root


def _read_back(listing: "RemoteListing", root: Path, compose_project: str) -> StagedUseCase:
    """Read a walk of :func:`compose_dir` under *root* as :func:`stage_use_case` leaves it.

    Pure. Exactly one compose file (``<handle>`` plus the layout's suffix)
    directly in every numbered directory, the numbers contiguous from 0, and
    the env launcher at the top. Everything else is ignored: a sidecar of another
    suffix, anything nested deeper, an unreferenced extra at the top.

    Raises:
        ValueError: what is there is not such a staging, named in the message.
    """
    if listing.kind != "d":
        raise ValueError("it is not a directory")
    base = compose_dir(root, compose_project)
    launcher = use_case_launcher(root, compose_project)
    by_index: "dict[int, list[str]]" = {}
    launcher_found = False
    for path in listing.files:
        match path.relative_to(base).parts:
            case (name,) if name == launcher.name:
                launcher_found = True
            case (index, name) if index.isdigit() and name.endswith(_COMPOSE_SUFFIX):
                by_index.setdefault(int(index), []).append(name)
            case _:
                pass
    if not launcher_found:
        raise ValueError(f"no {launcher.name}")
    if not by_index:
        raise ValueError("no compose file")
    index_dirs = {
        int(p.relative_to(base).name)
        for p in listing.dirs
        if len(p.relative_to(base).parts) == 1 and p.name.isdigit()
    }
    empty = sorted(index_dirs - set(by_index))
    if empty:
        raise ValueError(f"index directories {empty} hold no compose file")
    if sorted(by_index) != list(range(len(by_index))):
        raise ValueError(f"index directories {sorted(by_index)} are not contiguous from 0")
    crowded = {i: sorted(names) for i, names in by_index.items() if len(names) != 1}
    if crowded:
        raise ValueError(f"more than one compose file in an index directory: {crowded}")
    return StagedUseCase(
        compose_paths=[base / str(i) / by_index[i][0] for i in sorted(by_index)],
        launcher=launcher,
    )


async def staged_use_case(parent: "UnixHost", compose_project: str) -> "StagedUseCase | None":
    """Read back what the last :func:`stage_use_case` left on *parent*, or ``None`` if nothing.

    :func:`stage_use_case` wipes :func:`compose_dir` on every deploy, so what
    is there is exactly the last deploy's ``-f`` set: one compose file per
    numbered directory, in the deploy's order, plus its env launcher. A teardown
    that goes through those files removes only what they declare, without
    re-running an adapter or re-staging a file. The listing is the host's own
    tree walk, the one every recursive transfer uses.

    The parent's private staging root is verified first
    (:func:`~otto.host.docker_host.ensure_private_root`), since a teardown
    runs the launcher it finds there. A deployment with nothing under it but
    staging left by otto before 0.18 under the shared root is read back from
    there, only once :func:`trusted_legacy_staging` has found that tree
    trustworthy.

    Returns ``None`` only when the directory is confirmed absent under both
    roots (the parent's ``/tmp`` was cleared, or nothing was ever deployed
    from here).

    Raises:
        HostCommandError: the walk failed, or what is there is not a staging
            this module wrote (see ``_read_back``). Unknown is never read
            as absent: a caller that falls back to the project label would
            remove more than the deploy started.
        ~otto.host.errors.StagingRefusedError: the private root, or the older
            staging, could have been written by another account. Nothing was
            run, and the caller must not fall back to the label either.
        ~otto.result.CommandNotRunError: this is a dry run; the walk refuses
            to read a declined listing as an empty one.
    """
    root = await ensure_private_root(parent)
    listing = await _walk_compose_dir(parent, root, compose_project)
    legacy = None
    if listing.kind == "-":
        legacy = await trusted_legacy_staging(parent, compose_project)
        if legacy is None:
            return None
        root = legacy
        listing = await _walk_compose_dir(parent, root, compose_project)
        if listing.kind == "-":
            return None
    base = compose_dir(root, compose_project)
    where = _staged_files_on(parent, compose_project, base)
    try:
        staged = _read_back(listing, root, compose_project)
    except ValueError as e:
        raise _not_a_staging(where, base, str(e)) from e
    if legacy is not None:
        await _verify_legacy_compose_files(parent, compose_project, staged)
    # A transfer that dropped before its first write leaves the launcher empty,
    # and `sh <empty file> docker compose down` exits 0 having run nothing.
    held = await exec_own(parent, f"test -s {path_operand(staged.launcher)}")
    if not held.status.is_ok:
        raise _not_a_staging(where, base, f"{staged.launcher.name} is empty")
    return staged


def _staged_files_on(parent: "UnixHost", compose_project: str, base: Path) -> str:
    return f"the staged compose files for {compose_project} in {base} on {parent.id}"


async def _walk_compose_dir(
    parent: "UnixHost", root: Path, compose_project: str
) -> "RemoteListing":
    """Walk :func:`compose_dir` under *root* with the host's own tree walk."""
    # Function-scope: only a teardown reaches this, and the walk is a host
    # module this one does not otherwise import.
    from ..host.recursive_transfer import ListingError

    base = compose_dir(root, compose_project)
    try:
        return await parent._walk_remote(base)  # noqa: SLF001 — the host's declared walk hook
    except ListingError as e:
        raise HostCommandError(
            f"cannot read {_staged_files_on(parent, compose_project, base)}: {e}"
        ) from e


async def trusted_legacy_staging(parent: "Host", compose_project: str) -> "Path | None":
    """Return the shared pre-0.18 root if *compose_project*'s staging there can be trusted.

    otto before 0.18 staged every account's files under ``/tmp/otto-docker``.
    A teardown runs the launcher it reads back, so a tree another account
    could have written is never used: ``/tmp/otto-docker``, the project's
    directory and its compose directory must each be a directory its owner
    can search, and the launcher (when there) a regular file, none a symbolic
    link, all owned by the session's account and writable by neither group
    nor others. The check is the private root's own
    (:func:`~otto.host.docker_host.probe_ownership`), with "not writable by
    group or others" in place of "exactly 0700". The numbered compose
    directories and files a teardown passes as ``-f`` are checked the same way
    once read back (:func:`staged_use_case`). Nothing is written there.

    Precondition: ``/tmp`` has already been found root-owned and sticky, by
    :func:`~otto.host.docker_host.ensure_private_root` on the same parent;
    this function does not check it again. :func:`staged_use_case` calls it
    only after that check.

    Returns ``None`` when there is no such staging: one of the directories
    reads as absent, walking outermost first, with none above it unreadable.
    The probe answers "absent" only where it could look (the parent is
    searchable, or itself absent); a path behind a directory the session
    cannot search reads as unreadable, and an unreadable path is refused,
    never taken for absent. Trust is judged only once the staging is there,
    so a 0.17 ``/tmp/otto-docker`` left group-writable by a umask of 002, or
    owned by another account, refuses a teardown only of a project it holds.
    A missing launcher is left to the read-back, which reports it.

    Raises:
        ~otto.host.errors.StagingRefusedError: the staging is there and could
            have been written by another account. The message names the path
            and the manual teardown; the caller must not fall back to the
            project label.
    """
    project_dir = compose_staging_root(_LEGACY_ROOT, compose_project)
    compose = compose_dir(_LEGACY_ROOT, compose_project)
    launcher = use_case_launcher(_LEGACY_ROOT, compose_project)
    directories = [_LEGACY_ROOT, project_dir, compose]
    probe = await probe_ownership(parent, [*directories, launcher])
    for directory in directories:
        if probe.missing(directory):
            return None
        if directory in probe.unreadable:
            _refuse_untrusted_legacy(parent, compose_project, probe, directory, "directory")
    for directory in directories:
        _refuse_untrusted_legacy(parent, compose_project, probe, directory, "directory")
    if not probe.missing(launcher):
        _refuse_untrusted_legacy(parent, compose_project, probe, launcher, "regular file")
    return _LEGACY_ROOT


async def _verify_legacy_compose_files(
    parent: "Host", compose_project: str, staged: StagedUseCase
) -> None:
    """Refuse a pre-0.18 staging whose ``-f`` directories or files another account could write.

    :func:`trusted_legacy_staging` has trusted every directory above them;
    these are the numbered directories and compose files the read-back found,
    judged by the same rule. Each must be there: the walk listed it.
    """
    directories = list(dict.fromkeys(path.parent for path in staged.compose_paths))
    probe = await probe_ownership(parent, [*directories, *staged.compose_paths])
    for directory in directories:
        _refuse_untrusted_legacy(parent, compose_project, probe, directory, "directory")
    for path in staged.compose_paths:
        _refuse_untrusted_legacy(parent, compose_project, probe, path, "regular file")


def _refuse_untrusted_legacy(
    parent: "Host", compose_project: str, probe: OwnershipProbe, path: Path, kind: str
) -> None:
    """Raise :class:`StagingRefusedError` if *path* of the pre-0.18 staging cannot be trusted."""
    problem = probe.problem(path, kind=kind, private=False)
    if problem is None:
        return
    from .compose import label_down_command  # compose imports this module

    project_dir = compose_staging_root(_LEGACY_ROOT, compose_project)
    down = label_down_command(compose_project)
    raise StagingRefusedError(
        f"{parent.id}: {compose_project} was staged by otto before 0.18 under "
        f"{_LEGACY_ROOT}, and {path} could have been written by another account "
        f"({problem}), so otto will not run what it holds. Tear that deployment "
        f"down by hand on {parent.id} (`{down}`), then delete {project_dir}."
    )


def _not_a_staging(where: str, base: Path, why: str) -> HostCommandError:
    return HostCommandError(
        f"{where} are not what a deploy leaves there ({why}); "
        f"remove {base} to tear the stack down by its project label instead"
    )


async def stage_use_case(
    parent: Host,
    compose_project: str,
    files: list[ComposeFileToStage],
    launcher_text: str,
    extra_files: dict[str, str] | None = None,
    *,
    trusted_refs: "Callable[[], TrustedRefs]" = TrustedRefs,
) -> StagedUseCase:
    """Stage a use-case's compose files, sidecars, and env launcher.

    *extra_files* is the vehicle for ADAPTER-GENERATED ``env_file:``
    sidecars (spec §7's ``AdapterResult.extra_files``: "relative name -> text
    ... env_file: sidecars the adapter generates rather than the project
    committing"). A rendered ``env_file:`` reference that does not resolve
    under its compose file's ``source_dir`` is looked up here by its
    relative name in *extra_files* before being refused as missing, and its
    text is staged at the same ``<n>/<relative path>`` a project-committed
    sidecar would get. Any *extra_files* key left unclaimed by a reference
    is genuinely-unreferenced content and is shipped once, under
    ``compose/`` preserving its own relative directory.

    The compose directory is emptied first, as :func:`stage_compose_files`
    empties it, with *trusted_refs* for what the login cannot delete.

    Raises:
        ~otto.result.CommandNotRunError: this is a dry run — staging is all
            device touches, same reasoning as :func:`stage_compose_files`.
        ~otto.docker.resolve.UseCaseResolutionError: a rendered text is not
            YAML (or not a mapping), an ``env_file:`` entry has an
            unrecognized shape, a reference (or an *extra_files* key) is
            absolute or escapes its staging root, or a
            sidecar is missing both locally and from *extra_files* —
            configuration refusals settled before anything is staged or
            started.
    """
    if is_dry_run():
        raise CommandNotRunError(
            f"stage_use_case({compose_project})",
            host=getattr(parent, "id", ""),
            detail="No compose file, sidecar or env launcher was copied to the parent.",
        )

    extra_files_map = dict(extra_files or {})
    claimed_extra_keys: set[str] = set()

    # The layout under the root the parent's login names, computed without
    # touching the parent, so the validation below can name paths in its
    # warnings and refusals. The root itself is created or verified after the
    # validation, before the first write (the compose directory's removal
    # verifies it), and it is the root the login names, so these paths are
    # the ones staged.
    planned = parent_staging_root(parent)
    planned_paths = use_case_compose_paths(planned, compose_project, files)

    # Validate everything local BEFORE the first device touch.
    local_sidecars: list[tuple[int, Path, str]] = []  # (file index, local path, rel name)
    adapter_sidecar_refs: list[
        tuple[int, str]
    ] = []  # (file index, rel name); text in extra_files_map
    for idx, f in enumerate(files):
        # planned_paths[0].parent, not planned_paths[idx].parent: this
        # function's stack is brought up by `_up_command`, which -- like
        # compose_up's `up` on the per-project path -- passes only `-f` and no
        # `--project-directory`. So compose resolves every relative bind
        # source (whichever file declares it) against the directory of the
        # FIRST `-f` file, not each file's own.
        warn_relative_bind_sources(f.handle, f.text, planned_paths[0].parent)
        for rel, local in env_file_sidecars(f.handle, f.text, f.source_dir):
            if local is not None:
                local_sidecars.append((idx, local, rel))
                continue
            if rel in extra_files_map:
                adapter_sidecar_refs.append((idx, rel))
                claimed_extra_keys.add(rel)
                continue
            raise _resolution_error(
                f"compose file {f.handle!r} references env_file {rel!r} but "
                f"{(f.source_dir / rel).resolve()} does not exist"
            )

    unreferenced_extras = [
        (name, text) for name, text in extra_files_map.items() if name not in claimed_extra_keys
    ]
    from .receipt import RECEIPT_NAME  # function-scope: the receipt module imports this one

    launcher_name = use_case_launcher(planned, compose_project).name
    for name, _text in unreferenced_extras:
        _refuse_if_path_escapes("extra_files key", name)
        if os.path.normpath(name) == launcher_name:
            raise _resolution_error(
                f"extra_files key {name!r} is the name otto stages the use case's env "
                f"launcher under; rename the extra file"
            )
        if os.path.normpath(name) == RECEIPT_NAME:
            raise _resolution_error(
                f"extra_files key {name!r} is the name otto stages the deploy receipt "
                f"under; rename the extra file"
            )

    compose_paths = planned_paths
    launcher_remote = use_case_launcher(planned, compose_project)
    base = compose_dir(planned, compose_project)
    await _prepare_compose_dir(parent, compose_project, base, trusted_refs)

    with tempfile.TemporaryDirectory(prefix="otto-usecase-") as tmp:
        tmpdir = Path(tmp)
        for idx, f in enumerate(files):
            sub = compose_paths[idx].parent
            local = tmpdir / str(idx) / compose_paths[idx].name
            local.parent.mkdir(parents=True)
            local.write_text(f.text)
            await _mkdir_and_put(parent, sub, [local])

            for sidx, spath, rel in local_sidecars:
                if sidx != idx:
                    continue
                await _mkdir_and_put(parent, _dest_for_relative_name(sub, rel), [spath])

            for sidx, rel in adapter_sidecar_refs:
                if sidx != idx:
                    continue
                materialized = tmpdir / "adapter-sidecar" / str(idx) / rel
                materialized.parent.mkdir(parents=True, exist_ok=True)
                materialized.write_text(extra_files_map[rel])
                await _mkdir_and_put(parent, _dest_for_relative_name(sub, rel), [materialized])

        # The NAME comes from the same helper that names the returned path and
        # the dry-run preview -- not a second literal, so every compose call's
        # `sh <launcher>` names the file this line stages.
        launcher_local = tmpdir / launcher_remote.name
        launcher_local.write_text(launcher_text)
        # The mapping can carry secrets, so the launcher is left readable by the
        # connecting account only, on top of the 0700 root every staged file
        # sits under. `put` applies the mode once the bytes land.
        await _mkdir_and_put(parent, launcher_remote.parent, [launcher_local], mode=0o600)

        for name, text in unreferenced_extras:
            materialized = tmpdir / "extra" / name
            materialized.parent.mkdir(parents=True, exist_ok=True)
            materialized.write_text(text)
            await _mkdir_and_put(parent, _dest_for_relative_name(base, name), [materialized])

    return StagedUseCase(compose_paths=compose_paths, launcher=launcher_remote)


async def _prepare_compose_dir(
    parent: Host, key: str, base: Path, trusted_refs: "Callable[[], TrustedRefs]"
) -> None:
    """Empty and re-create *key*'s compose directory *base*, or raise naming why it could not."""
    removal = await remove_staging_path(
        parent, base, key=key, then=make_dir_command(base), trusted_refs=trusted_refs
    )
    if removal.result.status.is_ok:
        return
    prefix = f"failed to prepare the compose staging dir {base} on the parent"
    detail = f"; {removal.note}" if removal.note else f": {removal.result.output}"
    raise _staging_failure(removal.result, prefix + detail)


async def _mkdir_and_put(
    parent: Host, dest: Path, paths: list[Path], *, mode: "int | None" = None
) -> None:
    made = await exec_own(parent, make_dir_command(dest))
    if not made.status.is_ok:
        raise _staging_failure(made, f"failed to create {dest} on the parent: {made.output}")
    put_result = await parent.put(paths, dest, mode=mode)
    if not put_result.is_ok:
        raise HostCommandError(
            f"failed to stage {[p.name for p in paths]} to {dest}: {put_result.msg}"
        )
