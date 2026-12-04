"""
Docker image building.

The public entry point is :func:`build_images`. It can be called from the
CLI (``otto docker build``) and directly from instructions/suites; both
share the exact same code path so semantics never diverge.
"""

import logging
import os
import shlex
import stat
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from typing_extensions import final

from ..config.project import Project
from ..config.scope import DockerImage
from ..errors import OttoError
from ..host.docker_host import parent_staging_root
from ..host.host import Host, exec_own, is_dry_run
from ..host.shell_quote import path_operand
from ..result import CommandNotRunError, CommandResult
from ..utils import Status
from .reports import ImageBuild
from .staging import (
    build_input_cleanup_command,
    image_archive_path,
    image_build_dir,
    relocated_dockerfile,
    stage_image_archive,
    stage_image_context,
)

logger = logging.getLogger(__name__)


class DockerImageConfigError(OttoError, ValueError):
    """A ``[[docker.images]]`` entry names a Dockerfile or context that is not there.

    Raised before anything is tarred or sent, so nothing was touched. The
    message is one line naming the project, the image, the settings key and
    the path it resolved to.
    """


def check_declared_paths(project: str, image: DockerImage) -> None:
    """Refuse *image* when its declared ``dockerfile`` or ``context`` is not on disk.

    Both keys are anchored to the project root (the directory holding
    ``.otto/``) when written relative. A directory context must be a
    directory and its Dockerfile a file; an archive context must be a file,
    and its ``dockerfile`` is a path inside the archive, so it is not looked
    for on disk. A directory context's ``context_files`` entries are checked
    too: each source must be on disk, and each destination must be free in
    the staged context.

    Raises:
        DockerImageConfigError: a declared path is missing or the wrong kind,
            or a ``context_files`` entry cannot be staged.
    """
    where = f"[[docker.images]] {image.name!r} in project {project!r}"
    if not image.context.exists():
        raise DockerImageConfigError(f"{where}: context not found: {image.context}")
    if image.is_archive:
        if not image.context.is_file():
            raise DockerImageConfigError(
                f"{where}: context {image.context} is named like an archive but is not a file"
            )
        return
    if not image.context.is_dir():
        raise DockerImageConfigError(
            f"{where}: context {image.context} is not a directory (nor a tar archive)"
        )
    if not image.dockerfile.is_file():
        raise DockerImageConfigError(
            f"{where}: dockerfile not found: {image.dockerfile} (relative paths are anchored "
            "to the project root, not to context)"
        )
    if image.context_files:
        _check_context_files(where, image)


def _check_context_files(where: str, image: DockerImage) -> None:
    """Refuse a ``context_files`` entry whose source or destination is unusable.

    A source must be a file or a directory, with every link it is or holds
    resolving to one (and no link leading back into a directory it is inside).
    A destination must not be anything the staged context already holds (the
    context's own tree, read without following links, and a relocated
    Dockerfile), nor sit under a file or a link there.
    """
    relocated = relocated_dockerfile(image)
    for destination, source in image.context_files:
        prefix = f"{where}: context_files {destination!r}"
        _check_context_files_source(prefix, source)
        parts = destination.split("/")
        if relocated is not None and parts[0] == relocated:
            raise DockerImageConfigError(
                f"{prefix}: {source} would be staged at or under the relocated dockerfile "
                f"{image.dockerfile} (staged as {relocated!r})"
            )
        held = image.context
        for depth, part in enumerate(parts, start=1):
            held = held / part
            try:
                mode = held.lstat().st_mode
            except FileNotFoundError:
                break
            if depth == len(parts):
                raise DockerImageConfigError(
                    f"{prefix}: {source} would replace {held}, which the context already holds"
                )
            if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
                kind = "a symbolic link" if stat.S_ISLNK(mode) else "not a directory"
                raise DockerImageConfigError(
                    f"{prefix}: {source} would be staged under {held}, which is {kind} "
                    "in the context"
                )


def _check_context_files_source(prefix: str, source: Path) -> None:
    """Refuse *source* unless it, and everything under it, resolves to files and directories."""
    if not os.path.lexists(source):
        raise DockerImageConfigError(f"{prefix}: source not found: {source}")

    def resolved_mode(path: Path) -> int:
        try:
            return path.stat().st_mode
        except (OSError, RuntimeError):
            raise DockerImageConfigError(
                f"{prefix}: {path} is a symbolic link that is dangling or loops"
            ) from None

    def walk(directory: Path, ancestry: "frozenset[str]") -> None:
        # Loops are judged against the directories this branch is inside, so
        # two sibling links to one directory are both fine.
        for entry in sorted(directory.iterdir()):
            mode = resolved_mode(entry)
            if stat.S_ISDIR(mode):
                real = os.path.realpath(entry)
                if real in ancestry:
                    raise DockerImageConfigError(
                        f"{prefix}: {entry} links back to a directory it is inside"
                    )
                walk(entry, ancestry | {real})
            elif not stat.S_ISREG(mode):
                raise DockerImageConfigError(f"{prefix}: {entry} is neither a file nor a directory")

    mode = resolved_mode(source)
    if stat.S_ISDIR(mode):
        walk(source, frozenset({os.path.realpath(source)}))
    elif not stat.S_ISREG(mode):
        raise DockerImageConfigError(f"{prefix}: {source} is neither a file nor a directory")


def check_project_images(project: Project, image_names: "Iterable[str] | None" = None) -> None:
    """Refuse when a selected image of *project* names a missing path.

    Each image goes through :func:`check_declared_paths`.

    *image_names* narrows the selection as :func:`build_images` does; ``None``
    checks every declared image. Every entry point that builds calls it for
    every image it will build BEFORE the first build and before its dry-run
    arm, since the answer is settled from configuration alone.
    """
    for image in selected_images(project, image_names):
        check_declared_paths(project.name, image)


@final
@dataclass(frozen=True, kw_only=True)
class BuildOptions:
    """The ``docker build`` flags a caller may add; each is docker's own."""

    tags: list[str] = field(default_factory=list)
    """``-t`` references, as typed. Empty: the image is tagged ``<name>:latest``."""
    no_cache: bool = False
    """``--no-cache``."""
    pull: bool = False
    """``--pull``."""
    build_args: dict[str, str] = field(default_factory=dict)
    """``--build-arg`` pairs, added to the declared ones; a repeated key wins."""
    target: str | None = None
    """``--target``, replacing the declared one."""


def image_references(image: DockerImage, options: BuildOptions) -> list[str]:
    """Return the references this build tags: the typed ones, or ``<name>:latest``."""
    return list(options.tags) or [f"{image.name}:latest"]


_BUILD_ENV = "BUILDX_NO_DEFAULT_ATTESTATIONS=1"
"""The environment every ``docker build`` otto runs is given, as a command prefix.

buildx (the default builder from Docker 23) attaches a provenance attestation
to each image unless told not to, and that attestation records the build's
own invocation. Under the containerd image store the image ID is the digest
of a manifest list that includes it, so even a fully cached rebuild gets a new
ID and compose recreates every container of the image. This variable turns
the default attestations off; the legacy builder, which has no attestations,
ignores it, where the ``--provenance`` flag would make it fail."""


def build_command(root: Path, project: str, image: DockerImage, options: BuildOptions) -> str:
    """Render the one ``docker build`` command for *image*; pure, so a dry run can show it.

    The command runs under ``_BUILD_ENV``, so a rebuild that changed
    nothing keeps its image ID and a later ``up`` leaves its containers be.

    *root* is the parent's staging root
    (:func:`~otto.host.docker_host.parent_staging_root`). A directory context
    is built from its staged copy. An archive context is given to docker on
    stdin, unopened, and its Dockerfile is named by the path it has inside the
    archive.
    """
    if image.is_archive:
        dockerfile_arg = image.dockerfile_in_archive
        context_arg = f"- < {path_operand(image_archive_path(root, project, image))}"
    else:
        remote_ctx = image_build_dir(root, project, image.name)
        # The Dockerfile's path in the staged context: where staging relocated
        # it, or its own path under the context.
        dockerfile_rel = (
            relocated_dockerfile(image) or image.dockerfile.relative_to(image.context).as_posix()
        )
        dockerfile_arg = str(remote_ctx / dockerfile_rel)
        context_arg = path_operand(remote_ctx)

    flags: list[str] = []
    for reference in image_references(image, options):
        flags.extend(["-t", shlex.quote(reference)])
    flags.extend(["-f", path_operand(dockerfile_arg)])
    target = options.target or image.target
    if target:
        flags.extend(["--target", shlex.quote(target)])
    merged = {**dict(image.build_args), **options.build_args}
    for arg_name, arg_value in merged.items():
        flags.extend(["--build-arg", shlex.quote(f"{arg_name}={arg_value}")])
    if options.no_cache:
        flags.append("--no-cache")
    if options.pull:
        flags.append("--pull")
    return f"{_BUILD_ENV} docker build {' '.join(flags)} {context_arg}"


_LIST_FORMAT = "{{.Repository}}:{{.Tag}} {{.ID}}"


async def _read_back(
    parent: Host, references: list[str]
) -> "tuple[list[str], str | None, CommandResult]":
    """Ask the daemon what it lists for the image the first of *references* names.

    The id is the one ``docker images`` prints, and the references are the rows
    of ``docker images <reference>`` carrying that id: a reference with no tag
    part lists every tag of its repository, and only the just-built image's are
    this build's. Nothing here is composed by otto.
    """
    from ..host.docker_cli import image_id_of  # function-local: off the build import path

    inspected = await image_id_of(parent, references[0])
    if not inspected.result.status.is_ok:
        return [], None, inspected.result
    full_id = (inspected.id or "").removeprefix("sha256:")

    found: list[str] = []
    image_id: str | None = None
    listed = inspected.result
    for reference in references:
        listed = await exec_own(
            parent, f"docker images --format {shlex.quote(_LIST_FORMAT)} {shlex.quote(reference)}"
        )
        if not listed.status.is_ok:
            return [], None, listed
        for line in str(listed.output).splitlines():
            row_reference, _, row_id = line.strip().rpartition(" ")
            if row_reference and row_id and full_id.startswith(row_id):
                image_id = row_id
                if row_reference not in found:
                    found.append(row_reference)
    if not found:
        missing = CommandResult(
            status=Status.Failed,
            output=(
                f"docker build succeeded, but the daemon lists no image for {', '.join(references)}"
            ),
            command=listed.command,
            retcode=listed.retcode,
        )
        return [], None, missing
    return found, image_id, listed


def build_staging_key(project_name: str, suffix: "str | None" = None) -> str:
    """Return the staging key *project_name*'s builds stage under: its per-project stack's.

    Suffix-bearing (:func:`~otto.docker.compose.get_user_compose_project`), so
    builds of one project on one parent under distinct ``OTTO_COMPOSE_SUFFIX``
    values (or, with none set, as distinct users) never share a context, and
    ``otto run cleanup`` finds the tree under the key it already removes. Two
    sessions with the same suffix, or the same login and no suffix, resolve the
    same key and share it: independent sessions need distinct suffixes.
    *suffix* is the resolver's own, for a caller naming another session's key.
    """
    from .compose import get_user_compose_project  # lazy: compose imports this module

    return get_user_compose_project(project_name=project_name, suffix=suffix)


async def _remove_build_input(parent: Host, root: Path, key: str, path: Path) -> None:
    """Remove a staged build input after its build, and the dirs it leaves empty. Best-effort.

    *root* is the parent's staging root
    (:func:`~otto.host.docker_host.parent_staging_root`), which staging the
    input has just verified.

    The one removal both build forms use: an uploaded archive and an extracted
    context are equally spent once ``docker build`` has run. A failure is a
    warning and never replaces the build's own outcome.
    """
    from ..host.connections import teardown_step  # lazy: keeps the import budget

    with teardown_step(parent.id, "build input removal"):
        removed = await exec_own(parent, build_input_cleanup_command(root, key, path))
        if not removed.is_ok:
            logger.warning(
                f"{parent.id}: could not remove the staged build input {path}: "
                f"{removed.output.strip()}"
            )


async def _build_one(
    parent: Host, key: str, image: DockerImage, options: BuildOptions
) -> ImageBuild:
    """Build a single image on *parent* and read back what the daemon lists for it.

    *key* is the staging key (:func:`build_staging_key`) the inputs go under.

    Nothing is asked of the daemon first and nothing is skipped: docker's layer
    cache decides what a rebuild reuses. A failed build returns its own result
    whole, so ``output`` holds the captured output and ``command`` / ``retcode`` /
    ``timed_out`` survive; the daemon is asked only after a build that succeeded,
    and a build it does not list is a failure.
    """
    references = image_references(image, options)
    logger.info(f"[docker] building {references[0]}")
    if image.is_archive:
        staged = await stage_image_archive(parent, key, image)
    else:
        staged = await stage_image_context(parent, key, image)
    root = parent_staging_root(parent)
    try:
        # Unbounded on purpose: an image build/pull has no defensible bound, and a
        # made-up constant would be wrong on a slower builder. `inf` states that.
        result = await exec_own(
            parent, build_command(root, key, image, options), timeout=float("inf")
        )
    finally:
        await _remove_build_input(parent, root, key, staged)
    if not result.is_ok:
        return ImageBuild(image.name, [], None, result)
    found, image_id, read = await _read_back(parent, references)
    if image_id is None:
        return ImageBuild(image.name, [], None, read)
    return ImageBuild(image.name, found, image_id, result)


def selected_images(project: Project, image_names: "Iterable[str] | None") -> list[DockerImage]:
    """Return *project*'s declared images, narrowed to *image_names* when given, in declared order.

    The one image selection every build path and its checks share.
    """
    images = project.docker_settings.images
    if image_names is None:
        return list(images)
    wanted = set(image_names)
    return [img for img in images if img.name in wanted]


@final
@dataclass(frozen=True)
class PlannedBuild:
    """One image :func:`build_images` builds: where its inputs stage and with what flags."""

    key: str
    """The staging key its inputs go under (:func:`build_staging_key`)."""
    image: DockerImage
    """The declared image to build."""
    options: BuildOptions
    """The ``docker build`` flags it is built with: the caller's, or none added."""


def planned_builds(
    project: Project,
    *,
    image_names: "Iterable[str] | None" = None,
    options: "BuildOptions | None" = None,
) -> list[PlannedBuild]:
    """Return what :func:`build_images` builds for these arguments, in order. PURE.

    The one place the build's staging key, image selection and options are
    decided: :func:`build_images` iterates it, and a planner given the same
    arguments names the same builds.
    """
    key = build_staging_key(project.name)
    opts = options or BuildOptions()
    return [PlannedBuild(key, image, opts) for image in selected_images(project, image_names)]


async def build_images(
    *,
    project: Project,
    parent: Host,
    image_names: Iterable[str] | None = None,
    options: BuildOptions | None = None,
) -> dict[str, ImageBuild]:
    """Build all (or selected) images for *project* on *parent*.

    Args:
        project: The :class:`~otto.config.project.Project` whose ``[docker]`` settings
            declare the images.
        parent: A docker-capable lab host. Builds happen here.
        image_names: Optional filter — only build images whose ``name`` is
            in this iterable. ``None`` builds everything declared.
        options: The ``docker build`` flags to add; ``None`` adds none.

    Returns:
        Mapping of image name to its :class:`~otto.docker.reports.ImageBuild`:
        the references and id the daemon lists for the built image, or a
        failing ``result`` returned whole, so ``output`` holds the captured
        output and ``command`` / ``retcode`` are preserved.

    Raises:
        DockerImageConfigError: a selected image's declared ``dockerfile`` or
            ``context`` is not on disk (:func:`check_declared_paths`). Checked
            before the dry-run arm: it is settled from configuration alone.
        ~otto.result.CommandNotRunError: this is a dry run, and at least one
            image was selected. A dry run builds nothing, so there is no
            ``docker build`` result to return -- see the arm below.
    """
    settings = project.docker_settings
    if not settings.images:
        return {}

    planned = planned_builds(project, image_names=image_names, options=options)
    selected = [p.image for p in planned]

    # Settled from configuration, so it refuses a dry run too (check_project_images).
    for image in selected:
        check_declared_paths(project.name, image)

    # Below the pure filtering, above every device touch. An empty selection
    # still answers {} because "this project declares no such image" is settled
    # from configuration and is equally true in a dry run; a NON-empty one has
    # no honest answer at all. Every value in the dict is the result of a
    # `docker build` that ran on the parent, and under a dry run none did --
    # so a synthesized dict would fabricate one verdict per image. Raising
    # here rather than at the first `exec` is what makes the message name the
    # BUILD; the decline reached from `stage_image_context` names an `rm -rf`,
    # which is the wrong story told at the wrong altitude.
    if selected and is_dry_run():
        raise CommandNotRunError(
            f"build_images({project.name}: {', '.join(img.name for img in selected)})",
            host=parent.id,
            detail="No context was staged and no image was built.",
        )

    results: dict[str, ImageBuild] = {}
    for build in planned:
        results[build.image.name] = await _build_one(parent, build.key, build.image, build.options)
    return results
