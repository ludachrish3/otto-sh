"""Docker Compose orchestration: bring stacks up/down and register containers as live hosts.

The public surface (re-exported from :mod:`otto.docker`) is:

- :func:`compose_up` — bring a stack up; returns ``{service: DockerContainerHost}``.
- :func:`compose_down` — stop a stack and remove its container hosts from the lab.
- :func:`composed` — async context manager wrapping the above.
- :func:`get_container_host` — lab lookup by id (typed convenience).
- :func:`get_user_compose_project` — name a stack so concurrent runs don't collide.
"""

import asyncio
import contextlib
import logging
import re
import shlex
from collections.abc import AsyncGenerator, Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, TypeGuard

from typing_extensions import final

from ..config.project import Project
from ..config.scope import DockerCompose, HostOutOfScopeError, declared_use_case_names
from ..host.docker_host import (
    DockerContainerHost,
    compose_container_probe,
    parent_staging_root,
    stack_containers_command,
)
from ..host.errors import HostCommandError, StagingRefusedError
from ..host.factory import apply_providers
from ..host.host import Host, exec_own, is_dry_run, refuse_declined_fact
from ..host.mount import Mount
from ..host.unix_host import UnixHost
from ..result import CommandNotRunError, CommandResult, Result
from ..utils import Status, WaitTimeoutError, invoking_user_label, wait_for_async

if TYPE_CHECKING:
    from ..config.scope import ScopeSelection
    from ..host.targeting import HostScope
    from ..lab_view import LabView
    from ..labs.loader import Lab
    from .compose_kind import DockerComposeProduct

logger = logging.getLogger(__name__)

# Brief pause before re-running `up -d` after a transient libnetwork race so
# the daemon's freshly-created network has settled. Module-level so tests can
# zero it out.
_NETWORK_RACE_RETRY_BACKOFF_S = 1.0

# A just-Started container can briefly not appear in `docker ps` on a busy
# remote daemon, so resolving its id polls for up to this long, this far
# apart. Module-level so tests can shrink them. The common case (container
# already visible) returns on the first probe with no sleep.
_CONTAINER_ID_RESOLVE_TIMEOUT_S = 5.0
_CONTAINER_ID_RESOLVE_INTERVAL_S = 0.5


def _is_transient_network_race(output: str) -> bool:
    """Return True when ``up -d`` failed with the libnetwork "network created then not found" race.

    A convergent re-run gets past this.

    The daemon Creates the ``_default`` network and Creates the container, then
    fails at "Starting" with ``failed to set up container networking: network
    <proj>_default not found`` because the just-created network isn't yet
    visible to the container's networking setup. Re-running ``up -d`` (which is
    convergent) starts the already-created container once the network settles.
    Gated on this specific signature so genuine compose failures (bad file,
    pull denied, port clash) are *not* retried and propagate immediately.
    """
    low = output.lower()
    return "failed to set up container networking" in low and "not found" in low


async def _run_compose(parent: Host, command: str) -> CommandResult:
    """Run one built ``docker compose`` *command* on *parent*, unbounded.

    Unbounded on purpose: an image build or pull has no defensible bound, and
    a made-up constant would be wrong on a slower builder. Every whole-stack
    ``up``, ``config`` and ``down`` runs through here, so that decision is
    stated once. A per-service ``stop``/``rm`` and the observe verbs keep the
    host's default bound: they never pull or build.
    """
    return await exec_own(parent, command, timeout=float("inf"))


async def up_stack(parent: Host, command: str, *, project: str) -> CommandResult:
    """Run one ``docker compose … up`` *command* on *parent*, re-running it once on the race.

    The one ``up`` for every path that starts a stack, so the retry cannot be
    left behind by one of them. ``up -d`` is convergent: after the libnetwork
    race (``_is_transient_network_race``) the re-run starts the
    already-created container once the network settles. Any other failure
    fails the same way twice, so it is never retried.

    If the race recurs on the re-run, the parent's daemon is degraded, not
    merely racing: read ``journalctl -u docker`` there around the failure.
    The levers, roughly in order, are a longer
    ``_NETWORK_RACE_RETRY_BACKOFF_S`` or a third attempt, a
    ``docker network prune`` before ``up``, or a daemon restart between runs.

    Raises:
        HostCommandError: ``up`` failed for another reason, or raced twice;
            the message carries docker's own output.
    """
    result = await _run_compose(parent, command)
    if not result.is_ok and _is_transient_network_race(result.output):
        logger.debug(
            f"[docker] {project} hit a transient network race on up; "
            f"retrying once after {_NETWORK_RACE_RETRY_BACKOFF_S}s"
        )
        await asyncio.sleep(_NETWORK_RACE_RETRY_BACKOFF_S)
        result = await _run_compose(parent, command)
    if not result.is_ok:
        raise HostCommandError(
            f"docker compose up failed for {project} on {parent.id}: {result.output}"
        )
    return result


def get_user_compose_project(*, project_name: str, suffix: str | None = None) -> str:
    """Return a compose project name unique enough to coexist with other runs.

    Format: ``otto-<project>-<suffix>``. *suffix* defaults to the OS username,
    or ``OTTO_COMPOSE_SUFFIX`` if set in the environment. Both segments are
    slugged by :func:`use_case_project`'s rule (``_slug_segment``): docker
    requires ``-p`` to match ``[a-z0-9][a-z0-9_-]*``, so a login of
    ``"first.last"`` gives ``otto-<project>-first-last``. The fixed ``otto-``
    prefix keeps the leading character legal.
    """
    # Deferred import: otto.models.settings pulls pydantic_settings + dotenv (26
    # modules) and `otto docker --help` never resolves a project name (import
    # budget).
    from ..models.settings import OttoEnvSettings

    # Fresh OttoEnvSettings() (not the get_env() singleton) so OTTO_COMPOSE_SUFFIX
    # is re-read each call — callers/tests set it per-invocation.
    raw_suffix = suffix or OttoEnvSettings().compose_suffix or invoking_user_label()
    return "-".join(_slug_segment(part) for part in ("otto", project_name, raw_suffix))


def _slug_segment(name: str) -> str:
    """Lower-case *name* and squash compose-illegal characters to ``-``."""
    return re.sub(r"[^a-z0-9_-]+", "-", name.lower())


def use_case_project(lab_name: str, use_case: str, suffix: "str | None" = None) -> str:
    """Compose project for *use_case* deployed into *lab_name* (spec §9).

    ``<lab>-<usecase>-<suffix>`` — deliberately NO ``otto-`` prefix: the
    deployment belongs to the product, not to the tool that enabled it.
    The lab segment is load-bearing: ``--remove-orphans`` reaps within a
    project, and one docker host can serve several labs — two labs must
    never share a project.

    ALL THREE segments are slugged by the same rule. Docker requires
    ``-p`` to match ``[a-z0-9][a-z0-9_-]*``, and it does not care which
    segment carried the offending character: a lab named ``"Unix Lab"``, a
    use-case named ``"smoke test"`` and a ``$USER`` of ``"first.last"`` are
    the identical defect, and slugging only the first of them would have made
    the other two fail as a raw docker error instead of a name otto can use.
    The leading character is repaired for the same reason -- a lab named
    ``"_scratch"`` slugs cleanly and is still rejected by docker.
    """
    # Same deferred-import + fresh-read rationale as get_user_compose_project.
    from ..models.settings import OttoEnvSettings

    raw = suffix or OttoEnvSettings().compose_suffix or invoking_user_label()
    project = "-".join(_slug_segment(part) for part in (lab_name, use_case, raw))
    return project.lstrip("-_") or _slug_segment(use_case)


def is_docker_capable(host: object) -> "TypeGuard[UnixHost]":
    """Whether *host* is a docker parent: a unix host marked ``docker_capable``."""
    return isinstance(host, UnixHost) and host.docker_capable


def _project_parent_host(lab: "LabView", parent: str | None) -> UnixHost:
    """Pick the parent host for a project's compose stack (spec §2).

    Explicit *parent*, else the lab's default parent: the one rule
    (:func:`~otto.docker.observe.docker_parent`), the same host a use-case
    deploys on; the project has no say. Every refusal is the rule's own
    :class:`~otto.docker.observe.DockerVerbError` on the ``parent`` field.
    """
    # Function-scope: observe imports this module.
    from .observe import docker_parent

    return docker_parent(lab=lab, parent=parent)


def compose_command(
    project: str,
    *args: str,
    files: "Sequence[str | PurePath]" = (),
    launcher: "str | PurePath | None" = None,
) -> str:
    """``[sh LAUNCHER] docker compose -p P [-f F …] ARGS…``, every token quoted.

    The one place a ``docker compose`` command is spelled: the use-case and
    per-project paths, their dry-run previews and the observe verbs all build
    here, so quoting and flag order cannot drift between them.

    *args* are the subcommand, docker's own flags and any service names, one
    token each; each is shell-quoted here, so no caller pre-quotes. *files*
    keep their order (later files override earlier ones). *launcher* is a
    use-case's staged env launcher: compose runs under it, so the deployment's
    mapping is its process environment on every verb alike.
    """
    # ast-grep-ignore: compose-command-through-builder
    words: "list[str]" = ["docker", "compose", "-p", project]
    for path in files:
        words += ["-f", str(path)]
    words += args
    if launcher is not None:
        words = ["sh", str(launcher), *words]
    return " ".join(shlex.quote(w) for w in words)


async def _stack_already_up(
    parent: Host,
    project_name: str,
    *,
    all: bool = False,  # noqa: A002 -- docker's flag name, as in compose_container_probe
    exclude_one_offs: bool = False,
) -> bool | None:
    """True/False if any container runs under *project_name*, ``None`` if unknown.

    *all* counts a stopped container too (``docker ps -a``): the question
    cleanup asks before it removes a stack's staging, which a stopped stack's
    ``down`` still reads back. *exclude_one_offs* leaves ``docker compose
    run`` one-offs out of the count.

    Three states, because the callers want different things from a failed
    ``docker ps`` and folding it into False served only one of them:

    - :func:`compose_up` treats unknown as "not up" and runs ``up -d``, which
      is convergent, so the wrong guess costs nothing. Raising there would
      turn a probe hiccup into a hard failure on a path that self-heals.
    - :func:`composed` cannot do that: it uses the answer to decide whether
      the stack was someone ELSE's and only tears down what it brought up.
      Unknown read as False means "nobody had it", so the teardown yanks a
      stack an outer fixture is holding — precisely what that contract
      promises not to do. It raises instead.
    - :func:`staging_to_remove` reads unknown as "cannot say": cleanup keeps
      that stack's staging, and ``is_clean`` raises rather than guess.

    ``None`` is NOT the answer for a dry run, even though the type can hold
    it: "unknown" here means *the probe ran and could not tell*, and
    ``compose_up`` responds to it by running the convergent ``up -d`` — an
    ACTION. A dry run must not buy that arm with a shrug, so it refuses.
    """
    result = await exec_own(
        parent, stack_containers_command(project_name, all=all, exclude_one_offs=exclude_one_offs)
    )
    refuse_declined_fact(result, asked=f"stack_already_up({project_name!r})")
    if not result.status.is_ok:
        logger.warning(
            f"[docker] could not tell whether {project_name} was already running on "
            f"{parent.id}: {result.output}"
        )
        return None
    return bool(result.output.strip())


async def stack_present(parent: Host, compose_project: str) -> bool | None:
    """Whether *compose_project* has a service container on *parent*, running or not.

    ``None`` when the daemon could not be read, and under a dry run, which
    asks the daemon nothing. A ``docker compose run`` one-off is not
    counted, here or by :func:`stack_healthy`: the ``down`` that goes
    through a stack's compose files leaves an exited one-off where it is
    (:func:`compose_down_project`), so a stack that has just been taken down
    must not read as present because one remains.

    Cleanup's staging question (:func:`staging_to_remove`) is a different,
    wider one and does count a one-off: it keeps a stack's staging while
    ANY container carries the project label, since it never removes
    containers and that staging scopes the next ``down``.
    """
    if is_dry_run():
        return None
    return await _stack_already_up(parent, compose_project, all=True, exclude_one_offs=True)


_STATES_FORMAT = "{{.State}} {{.Status}}"
"""One ``<state> <status>`` line per container: ``running Up 2 minutes``,
``exited Exited (0) 5 minutes ago``. ``.State`` is one word, so the first
space splits the two."""

_EXITED_CLEANLY = re.compile(r"Exited \(0\)(?: |$)")
"""The status docker prints for a container whose process exited with code 0."""


async def stack_healthy(parent: Host, compose_project: str) -> bool | None:
    """Whether *compose_project* on *parent* is up: one container runs, and no other failed.

    Healthy is at least one container ``running``, and every container that
    is not running ``exited`` with code 0 (a one-shot job that finished).
    One that exited with any other code, or is created, restarting, paused
    or dead, makes it unhealthy (a running container whose own
    healthcheck reports unhealthy still counts as running); so does a line
    the parse does not recognise, so unknown output never reads as healthy. No container, or
    none running (a stack stopped with ``docker compose stop`` often exits
    0 everywhere), is not healthy. A service never created (a ``profiles:``
    service an unnamed ``up`` leaves out) has no container and is not
    judged. ``docker compose run`` one-offs are left out by label, in any
    state.

    Two limits, known and accepted: one long-running service stopped
    cleanly while another still runs is not noticed; and a stack made only
    of one-shot jobs is never healthy, so it is deployed again on every
    install.

    ``None`` when the daemon could not be read, and under a dry run, which
    asks the daemon nothing. The listing needs ``docker ps --format`` with
    ``.State`` (Docker 20.10 or later); an older docker fails the probe,
    which reads as not current on every run.
    """
    if is_dry_run():
        return None
    command = stack_containers_command(
        compose_project, all=True, fmt=_STATES_FORMAT, exclude_one_offs=True
    )
    result = await exec_own(parent, command)
    if not result.status.is_ok:
        logger.warning(
            f"[docker] could not read the containers of {compose_project} on {parent.id}: "
            f"{result.output}"
        )
        return None
    lines = [line.strip() for line in result.output.splitlines() if line.strip()]
    running = False
    for line in lines:
        state, _, status = line.partition(" ")
        if state == "running":
            running = True
        elif not (state == "exited" and _EXITED_CLEANLY.match(status)):
            return False
    return running


async def _resolve_container_id(
    parent: Host,
    project_name: str,
    service: str,
) -> str | None:
    """Look up the running container id for ``project_name/service`` on *parent*.

    Called right after a successful ``up -d``, where compose has already
    reported the container Started — but on a busy remote daemon the just-
    Started container can briefly not yet appear in ``docker ps``. A single-shot
    lookup then misses it and the service is silently skipped (0 containers
    registered). It polls through the shared deadline poll for up to
    ``_CONTAINER_ID_RESOLVE_TIMEOUT_S``; since compose has guaranteed the
    container exists, this only waits out the visibility lag rather than
    masking a missing container. A probe already running when the budget runs
    out is not cut off. Returns ``None`` if it never becomes visible in time.

    A dry run's decline is refused rather than polled: ``None`` would mean
    "compose started it and it never appeared", the caller warns and skips
    the service, and the whole budget would be spent waiting for a container
    nobody asked docker about.
    """
    found: "list[str]" = []
    warned: "list[str]" = []

    async def visible() -> bool:
        result = await exec_own(parent, compose_container_probe(project_name, service))
        refuse_declined_fact(result, asked=f"resolve_container_id({project_name}/{service})")
        if result.status.is_ok:
            found[:] = result.output.strip().splitlines()[:1]
            return bool(found)
        # Not folded silently into "not visible yet": a permission-denied or
        # timed-out `docker ps` is a different problem from a slow daemon, and
        # compose_up's "none resolved" error tells the user to read these
        # warnings. Once per lookup: the same failure on every probe of the
        # budget says nothing the first one did not.
        if not warned:
            warned.append(result.output)
            logger.warning(
                f"[docker] looking up {project_name}/{service} on {parent.id} failed: "
                f"{result.output}"
            )
        return False

    try:
        await wait_for_async(
            visible,
            _CONTAINER_ID_RESOLVE_TIMEOUT_S,
            interval=_CONTAINER_ID_RESOLVE_INTERVAL_S,
            on_timeout=f"{project_name}/{service} never appeared in docker ps on {parent.id}",
        )
    except WaitTimeoutError:
        return None
    return found[0]


def declared_image_refs(project: Project) -> "list[str]":
    """Return the references *project*'s declared images are tagged with when built.

    The images a removal through docker may run for *project*'s staging, as
    :func:`~otto.docker.build.image_references` derives them with no typed
    tags.
    """
    from .build import BuildOptions, image_references  # late: `compose <-> build` cycle

    return [
        ref
        for image in project.docker_settings.images
        for ref in image_references(image, BuildOptions())
    ]


def _compose_texts(composes: "Iterable[DockerCompose]") -> "list[str]":
    """Return the text of each compose file that can be read; an unreadable one is left out."""
    texts: list[str] = []
    for compose in composes:
        text = _readable_text(compose.path)
        if text is not None:
            texts.append(text)
    return texts


def _readable_text(path: PurePath) -> "str | None":
    """Return the text of local file *path*, or ``None`` when it cannot be read as text."""
    try:
        return Path(path).read_text()
    except (OSError, ValueError):
        return None


async def compose_up(
    *,
    project: Project,
    lab: "LabView",
    parent: str | None = None,
    project_name: str | None = None,
    build: bool = False,
) -> dict[str, DockerContainerHost]:
    """Bring up *project*'s compose stack on a parent host.

    Convergent at the project-name level (spec §8): ``up -d --remove-orphans``
    is issued whether or not a stack with the same *project_name* is already
    running on *parent* — a broader deployment adds services onto a live
    stack, and a displaced provider's now-orphaned container is reaped in the
    same pass. The already-up probe is retained only to decide OWNERSHIP: it
    answers whether THIS call is the one that must roll the stack back on a
    later failure, never whether ``up`` itself runs. Returns a dict mapping
    each declared service to its :class:`~otto.host.docker_host.DockerContainerHost`, with the hosts
    also registered in ``lab.hosts`` so ``--list-hosts`` and
    ``otto host <id>`` see them.

    Args:
        build: When True and the project declares ``[[docker.images]]``, run
            :func:`~otto.docker.build.build_images` first. The default is
            docker's own: ``up`` builds nothing, and a service whose image is
            missing gets docker's error.

    Raises:
        ~otto.result.CommandNotRunError: this is a dry run. Bringing a stack
            up is the package's most consequential verb and its return type
            -- a dict of LIVE container hosts -- is the least able to say it
            did not happen. ``{}`` reads as "the stack registered nothing",
            which is a real and different outcome this function raises on.
    """
    settings = project.docker_settings
    if not settings.composes:
        raise ValueError(
            f"Project {project.name!r} has no [[docker.composes]] entries; nothing to up."
        )

    parent_host = _project_parent_host(lab, parent)
    proj = project_name or get_user_compose_project(project_name=project.name)

    if build and settings.images:
        # A missing Dockerfile or context is settled from configuration: refused
        # under a dry run too, and before anything is touched.
        from .build import check_project_images  # late: `compose <-> build` cycle

        check_project_images(project)

    # Below _project_parent_host, so a dry run still fails on an unknown host, a
    # non-UnixHost parent or one that is not docker_capable -- those refusals
    # are settled from configuration and must fire identically either way.
    # Above everything else, because everything else is a device touch or a
    # mutation of `lab.hosts`.
    if is_dry_run():
        raise CommandNotRunError(
            f"compose_up({project.name}: {proj})",
            host=parent_host.id,
            detail="No image was built, no file was staged, no container was started "
            "and no host was registered.",
        )

    if build and settings.images:
        # Late import to avoid a circular `compose <-> build` import.
        from .build import build_images

        results = await build_images(project=project, parent=parent_host)
        for name, built in results.items():
            if not built.is_ok:
                # output, not msg: the captured build output is the diagnosis.
                raise HostCommandError(
                    f"build for image {name!r} failed before compose up: {built.result.output}"
                )

    from .staging import TrustedRefs, stage_compose_files, trusted_refs_for

    def trusted() -> TrustedRefs:
        # Read only when a removal goes through docker: the images the
        # project declares, then those its compose files name outright.
        return trusted_refs_for(declared_image_refs(project), _compose_texts(settings.composes))

    # Stage under the compose-project key (e.g. ``otto-project1-vagrant`` or a
    # ``OTTO_COMPOSE_SUFFIX``-suffixed variant) rather than ``project.name`` so
    # concurrent ``otto docker compose up`` invocations with different suffixes
    # don't ``rm -rf`` each other's compose dir mid-stage.
    # Claimed before anything is staged and held until this start has ended,
    # so another start's rollback keeps these files while this start is
    # under way, whichever claimed first (#1659).
    from .staging import claim_compose_dir, new_claim_token, release_compose_claim

    # The token is taken first, so the release below holds it even when this
    # start is cancelled while its claim is being written.
    claim = new_claim_token()
    try:
        await claim_compose_dir(parent_host, proj, claim)
        remote_files = await stage_compose_files(
            parent_host, proj, list(settings.composes), trusted_refs=trusted
        )
        remote_file_strs = [str(p) for p in remote_files]

        # `is True`, so an UNKNOWN answer (a failed probe) means this call is
        # treated as the owner and will roll back on a later failure — the
        # opposite default would strand a stack nobody claims. This is now used
        # ONLY for that ownership decision: `up -d` itself always runs below,
        # convergent regardless of what this probe answered.
        brought_up_here = await _stack_already_up(parent_host, proj) is not True
        try:
            return await _up_and_register(project, lab, parent_host, proj, remote_file_strs)
        except BaseException as exc:
            # Every raise below this point happens AFTER `up -d` has run, and the
            # caller cannot clean up what it never received: `composed()` arms its
            # try/finally only on a successful return, and a direct caller has no
            # handle either. Silently returning {} used to be accidentally safe
            # for `composed()` — it entered the try and tore the stack down — so
            # failing loud without this would be strictly worse than the bug.
            # Only what WE started; a stack that was already up is someone else's.
            if brought_up_here:
                await roll_back(
                    lab,
                    [StartedStack(parent_host, proj, remote_file_strs, claim=claim)],
                    unwinding=exc,
                )
            raise
    finally:
        # The start has ended. A rollback above has already removed the claim
        # (its removal is the first step of its staging command); this is then
        # a no-op.
        await release_compose_claim(parent_host, proj, claim)


@dataclass
class StartedStack:
    """A stack one call started, and the files it was started from: what a rollback undoes."""

    parent: UnixHost
    project: str
    files: "list[str]"
    """The staged ``-f`` set, in order, exactly as ``up`` was given it."""
    launcher: "str | None" = None
    """The staged env launcher, when ``up`` ran under one."""
    services: "list[str]" = field(default_factory=list)
    """The services ``up`` named, when it named any; empty means all the files declare."""
    claim: "str | None" = None
    """The token of the claim the start holds on its staging
    (:func:`~otto.docker.staging.claim_compose_dir`); without one the rollback
    leaves the staging alone."""


async def roll_back(
    lab: "LabView", started: "list[StartedStack]", *, unwinding: "BaseException | None" = None
) -> None:
    """Take down every stack in *started*: the one rollback for every path that starts one.

    The rule: a rollback undoes exactly what its call did. Each stack goes
    down through the files it was started from, naming the services its ``up``
    named, so containers under the same project label that its ``up`` did not
    start stay up, and nothing is
    unregistered. On a start's one parent, registration is the last step and
    is all or nothing (:func:`register_stack_hosts`), so a failed start
    registered nothing, and a placeholder or a peer's id is never this call's
    to remove.

    The whole sequence is ONE compensating action
    (:func:`~otto.lifecycle.compensate`): an interrupt that lands while it
    runs waits for every ``down``, up to the run's teardown deadline, because
    a half-run rollback is worse than none; once the deadline has expired no
    further ``down`` starts. *unwinding* is the exception the caller is
    propagating: a cancellation is passed on as ``held=``, so the deadline is
    armed at entry (as for ``composed()``'s and ``deployed()``'s teardown)
    and that cancellation is the one re-raised once the rollback resolves.

    Never raises anything else and never masks: the caller is already
    propagating the real error. A failed ``down``, raised or returned, is
    reported, though: residue the user has to clean up by hand deserves to be
    named.
    """
    # Imported here, not at module scope: otto.lifecycle is only needed once a
    # compensating action actually runs (import-budget guard).
    from ..lab_view import whole_lab
    from ..lifecycle import compensate, held_cancellation

    # The whole lab, the one a start registers its containers in.
    lab = whole_lab(lab)

    async def down_each() -> None:
        for stack in started:
            what = (
                f"{stack.project} could not be rolled back on {stack.parent.id}; "
                f"whatever its up created there is still up"
            )
            try:
                result = await compose_down_project(
                    stack.parent,
                    stack.project,
                    lab=lab,
                    remove_ids_under=None,
                    files=stack.files,
                    launcher=stack.launcher,
                    services=stack.services,
                )
            except Exception as e:  # noqa: BLE001 — a rollback may not mask the real error
                # .error, not .exception: the traceback the user needs belongs to the
                # error being propagated, not to the rollback that failed after it.
                logger.error(f"[docker] {what}: {e}")  # noqa: TRY400 — see above
                continue
            if not result.is_ok:
                logger.error(f"[docker] {what}: {result.output}")
                continue
            await _remove_rolled_back_staging(stack)

    names = ", ".join(f"{stack.project} on {stack.parent.id}" for stack in started)
    await compensate(
        down_each(),
        what=f"rolling back {names}",
        held=held_cancellation(unwinding) if unwinding is not None else None,
    )


async def _remove_rolled_back_staging(stack: StartedStack) -> None:
    """Remove the compose files a rolled-back stack was started from.

    The start staged them, so undoing the start removes them too; otherwise a
    failed ``up`` leaves its files on the parent (#1659). Only the stack's
    compose directory goes, which staging rewrote for this start: the rest of
    the key's tree (a build's inputs, which a concurrent build of the same
    key may be using) is not the start's to remove. It runs only after the
    stack's ``down`` succeeded, and the one shell command
    (:func:`~otto.docker.staging.rolled_back_staging_command`) removes this
    start's claim, then removes the directory only when the stack has no
    container and no other start holds a claim. Every start claims before it
    stages and holds the claim until it has ended, so a concurrent start of
    the same stack keeps its files even before its ``up`` has made a
    container, whichever start claimed first; a peer's stack that still has
    containers keeps its files too, because that stack's next ``down`` reads
    them back. A stack with no claim is left alone. Never raises: a rollback
    may not mask the error being propagated.
    """
    if stack.claim is None:
        return
    from ..host.docker_host import ensure_private_root
    from .staging import rolled_back_staging_command

    where = f"{stack.project}'s compose staging on {stack.parent.id}"
    try:
        root = await ensure_private_root(stack.parent)
        command = rolled_back_staging_command(root, stack.project, stack.claim)
        result = await exec_own(stack.parent, command)
    except Exception as e:  # noqa: BLE001 — a rollback may not mask the real error
        logger.warning(f"[docker] {where} could not be removed: {e}")
        return
    if not result.is_ok:
        logger.warning(f"[docker] {where} could not be removed: {result.output.strip()}")


def merge_declared_users(composes: "Iterable[DockerCompose]") -> "dict[str, str]":
    """Union the ``users`` declarations of *composes*; conflicting values refuse.

    Same-service agreement is fine (the same compose seen twice, or two files
    declaring the same identity); a genuine disagreement has no right answer
    otto should invent.
    """
    merged: dict[str, str] = {}
    for c in composes:
        for svc, u in c.users:
            if svc in merged and merged[svc] != u:
                raise ValueError(
                    f"conflicting declared users for service {svc!r}: "
                    f"{merged[svc]!r} vs {u!r} — declare one value per service "
                    f"across the composes in play"
                )
            merged[svc] = u
    return merged


async def register_stack_hosts(
    lab: "LabView",
    parent: UnixHost,
    *,
    compose_project: str,
    id_project: str,
    services: "list[str]",
    users: "dict[str, str] | None" = None,
) -> "dict[str, DockerContainerHost]":
    """Resolve container ids and register hosts for *services* of one stack.

    ``id_project`` is the middle segment of the host id
    (``<parent>.<id_project>.<service>``): the project name on the legacy per-project
    path, the use-case name on the deploy path (spec §9).

    *users* is the declared per-service access user (``users = {...}`` in
    ``[[docker.composes]]``, merged across the composes in play by
    :func:`merge_declared_users`). A service absent from it simply registers
    with no declared user, deferring to the image's ``USER`` — the mapping is
    per service, never a stack-wide default.
    """
    # Function-scope: this coroutine is only ever entered after a compose up
    # has already run, so a bare `otto docker --help` must not pay
    # otto.docker.mounts's import cost (import budget). No cycle at call
    # time: `mounts.py` imports only stdlib plus `..host.host` and
    # `..host.mount`, both of which this module already pulls at module
    # scope.
    from .mounts import inspect_mounts

    resolved: "list[tuple[str, str]]" = []
    for service in services:
        cid = await _resolve_container_id(parent, compose_project, service)
        if not cid:
            logger.warning(
                f"[docker] could not resolve container id for {compose_project}/{service}; "
                f"skipping registration"
            )
            continue
        resolved.append((service, cid))

    # One inspect for the whole stack, after every id is known -- per
    # container would double the round trips this function already spends.
    # Guarded rather than relying solely on `inspect_mounts`'s own empty-list
    # short-circuit: the every-service-failed path (every `continue` above
    # fired) has nothing to inspect, and skipping the call here is what lets
    # it reach the `if not hosts:` refusal below without a round trip.
    mounts_by_id: "dict[str, list[Mount]]" = {}
    if resolved:
        mounts_by_id = await inspect_mounts(parent, [cid for _, cid in resolved])

    # Built and stamped in full before the lab is touched, so a raising
    # provider leaves the lab exactly as it was.
    hosts: dict[str, DockerContainerHost] = {}
    for service, cid in resolved:
        host = DockerContainerHost(
            parent=parent,
            container_id=cid,
            project=id_project,
            service=service,
            compose_project=compose_project,
            user=(users or {}).get(service),
            mounts=mounts_by_id.get(cid, []),
        )
        # A container's lab is its PARENT's lab, never the lab it is registered
        # INTO: in a multi-lab session that lab is the composite ("a+b"), a name
        # no component owns and no `lab_patterns` entry matches — so the very
        # project that declared this compose would stop seeing its own containers.
        # The parent was built by the factory and carries the component name.
        # An unattributed parent leaves this empty and falls through to
        # ``Lab.add_host``'s backstop, which stays a pure backstop.
        host.source_lab = parent.source_lab
        # ``replace`` rather than a plain assignment: LabInfo is frozen, but
        # the dict behind its ``metadata`` is not. Sharing the parent's record
        # would give every container of that parent one table, so a write on
        # any of them would surface on all of them and on the parent — the
        # aliasing LabInfo.__post_init__ exists to prevent. replace() re-runs
        # __post_init__, which copies the dict.
        host.lab_info = replace(parent.lab_info)
        # Same products a factory-built host gets: the match table and the
        # providers see a container by its own attributes (service, id, os).
        # AFTER the source_lab stamp — that is what the project-targeting gate on
        # both seams reads to decide whether a project may reach this host.
        apply_providers(host)
        hosts[service] = host

    # Register in the lab so otto host <id> finds it, all or nothing: a start
    # re-registers on every call, replacing a placeholder from
    # register_declared_container_hosts or a prior start's entry for the same
    # service (e.g. after a container restart changed its id), so this is an
    # explicit delete-then-add (add_host would reject the duplicate id
    # outright), and a failure part-way puts back every entry it replaced.
    # Written to the whole lab (``otto.lab_view.whole_lab``): a registration
    # is the lab's, whatever the run's scope admits.
    from ..lab_view import whole_lab

    whole = whole_lab(lab)
    replaced: "list[tuple[str, Host | None]]" = []
    try:
        for host in hosts.values():
            replaced.append((host.id, whole.hosts.pop(host.id, None)))
            whole.add_host(host)
    except BaseException:
        for host_id, previous in reversed(replaced):
            whole.hosts.pop(host_id, None)
            if previous is not None:
                whole.hosts[host_id] = previous
        raise

    if not hosts:
        # Same silent-success shape as `_up_and_register`'s empty-`services`
        # case, reached the other way: every service resolved to no running
        # container (this loop's `continue` skipped every one). The
        # usual cause is that they all exited immediately — a container that is
        # not running is not a host otto can drive.
        raise HostCommandError(
            f"none of compose stack {compose_project}'s {len(services)} service(s) resolved to a "
            f"running container on {parent.id}, so no host was registered — the usual "
            f"cause is that they all exited immediately; see the per-service warnings "
            f"above, then `{compose_command(compose_project, 'logs')}` on {parent.id}"
        )

    return hosts


async def _up_and_register(
    project: Project,
    lab: "LabView",
    parent: UnixHost,
    proj: str,
    remote_file_strs: list[str],
) -> dict[str, DockerContainerHost]:
    """Bring the stack up and register its containers — the rollbackable half.

    ``up -d --remove-orphans`` is issued UNCONDITIONALLY (spec §8): the
    caller's already-up probe decides only who owns rollback on a later
    failure, never whether this runs. A stack that was already up still gets
    a convergent re-run, which is how a broader deployment can add services
    onto it and reap a displaced provider's now-orphaned container.
    """
    settings = project.docker_settings
    logger.info(f"[docker] composing {proj} on {parent.id} (convergent)")
    await up_stack(
        parent,
        compose_command(proj, "up", "-d", "--remove-orphans", files=remote_file_strs),
        project=proj,
    )

    # Enumerate services. Project-declared list is authoritative for the
    # mapping we return; cross-check against the live list and warn on drift.
    declared_services: list[str] = []
    for compose in settings.composes:
        declared_services.extend(compose.services)
    declared_services = list(dict.fromkeys(declared_services))  # dedupe, preserve order

    live = await _run_compose(
        parent, compose_command(proj, "config", "--services", files=remote_file_strs)
    )
    live_services: set[str] = set()
    if live.is_ok:
        live_services = {s.strip() for s in live.output.splitlines() if s.strip()}
        if declared_services and set(declared_services) != live_services:
            logger.warning(
                f"[docker] declared services {sorted(declared_services)} differ from "
                f"compose-listed services {sorted(live_services)} for {proj}"
            )
    elif declared_services:
        # A cross-check only: the declared list is authoritative, so losing the
        # comparison costs a warning, not the stack.
        logger.warning(
            f"[docker] could not list {proj}'s services to cross-check the declared "
            f"ones: {live.output}"
        )
    else:
        # Nothing declared AND nothing listed: `services` below would be empty,
        # the registration loop would not run, and compose_up would return {} —
        # which `otto docker compose up` prints as "0 container(s) registered" in green,
        # exit 0. A stack that is UP and unusable must not report success.
        raise HostCommandError(
            f"listing {proj}'s services on {parent.id} failed and the project declares "
            f"none of its own, so no container host can be registered — add "
            f"`services = [...]` to [[docker.composes]] to name them: {live.output}"
        )

    services = declared_services or sorted(live_services)
    if not services:
        # ValueError, not a host error: nothing on the parent failed. The
        # compose file simply declares no services, which is the same class of
        # refusal as _project_parent_host's "not docker_capable".
        raise ValueError(
            f"compose stack {proj} is up on {parent.id} but names no services, so there "
            "is nothing to register — check the compose file's `services:` block"
        )

    return await register_stack_hosts(
        lab,
        parent,
        compose_project=proj,
        id_project=project.name,
        services=services,
        users=merge_declared_users(project.docker_settings.composes),
    )


async def compose_down(
    *,
    project: Project,
    lab: "LabView",
    parent: str | None = None,
    project_name: str | None = None,
    stop_timeout: int = 1,
) -> CommandResult:
    """Tear down *project*'s compose stack and unregister its container hosts.

    *stop_timeout* is the per-container graceful-shutdown grace period in
    seconds passed to ``docker compose down --timeout``. Defaults to 1s
    rather than docker's default of 10s — otto's typical workload is
    integration tests with disposable stacks where waiting 10s on every
    teardown adds up fast (4 tests x 10s = 40s of wall time on the
    serialized ``docker_e2e`` group). Pass a larger value for stacks where
    graceful shutdown matters.

    Returns the ``docker compose down`` command's
    :class:`~otto.result.CommandResult`. A project with no ``[[docker.composes]]``
    yields a ``Status.Skipped`` result that never ran (``retcode`` ``-1``).
    A failed tear-down is logged and returned, never raised — callers sweep
    the rest of their projects.

    Raises:
        ~otto.result.CommandNotRunError: this is a dry run. The one exception
            to "never raised", and the arm has to be HERE rather than deeper:
            the ``except RuntimeError`` below catches
            :class:`~otto.result.CommandNotRunError` (it is a ``RuntimeError``
            by declaration), so a decline raised inside ``stage_compose_files``
            was caught and returned as ``Status.Failed`` -- a tear-down that
            never ran, reported as a tear-down that failed. Returning a
            ``Status.NotRun`` result instead of raising would keep the sweep
            going, but it would also let this function's other half -- the
            loop that pops container hosts out of ``lab.hosts`` and closes
            them -- run against a lab a dry run must leave alone.
    """
    settings = project.docker_settings
    if not settings.composes:
        return CommandResult(status=Status.Skipped, output="", command="", retcode=-1)

    parent_host = _project_parent_host(lab, parent)
    proj = project_name or get_user_compose_project(project_name=project.name)

    if is_dry_run():
        raise CommandNotRunError(
            f"compose_down({project.name}: {proj})",
            host=parent_host.id,
            detail="No container was stopped and no host was unregistered from the lab.",
        )

    from .staging import TrustedRefs, stage_compose_files, trusted_refs_for

    def trusted() -> TrustedRefs:
        # The declared images only: a teardown was not asked to bring up the
        # images its compose files name.
        return trusted_refs_for(declared_image_refs(project))

    # See compose_up() for the staging-key rationale: keyed on the compose
    # project (suffix-aware) so concurrent stacks don't collide.
    #
    # Caught, not propagated: staging now raises when it cannot prepare its
    # dirs, and this function's contract is that a failed tear-down is
    # RETURNED. Letting it raise would stop `otto docker compose down` mid-sweep with
    # projects 2..n still up, and inside `composed()`'s finally it would replace
    # the body's real exception with teardown noise — the thing compensate()
    # exists to prevent.
    try:
        # warn=False: this re-stages purely to recover the `-f` paths for
        # teardown. Staging's own `rm -rf` has already wiped the directory the
        # advisory would name by the time it could fire, so on this path it
        # reports a loss that has happened, about a stack being torn down.
        remote_files = await stage_compose_files(
            parent_host, proj, list(settings.composes), warn=False, trusted_refs=trusted
        )
    except RuntimeError as e:
        # .error, not .exception: this is returned as a failed CommandResult,
        # so the caller decides how loud to be about it.
        logger.error(  # noqa: TRY400 — see above
            f"[docker] cannot stage compose files to tear {proj} down: {e}"
        )
        return CommandResult(
            status=Status.Failed, output=str(e), command="", retcode=1, _ended=False
        )
    # Through the files just staged, so only what they declare goes; then the
    # hosts that came from this stack are unregistered (the use-case teardown
    # sweeps `<parent>.<usecase>.` instead).
    return await compose_down_project(
        parent_host,
        proj,
        lab=lab,
        remove_ids_under=f"{parent_host.id}.{project.name.lower()}.",
        stop_timeout=stop_timeout,
        files=remote_files,
    )


def staged_down_command(
    compose_project: str,
    files: "Sequence[str | PurePath]",
    launcher: "str | PurePath | None",
    *,
    stop_timeout: int = 1,
    services: "Sequence[str]" = (),
) -> str:
    """Build the ``down`` that goes through a stack's own compose files. PURE.

    The ``up`` command minus its verb: ``[sh L] docker compose -p P -f … down
    --timeout T [SERVICES]``. Docker removes only the services those files
    declare (or *services*, when named); see :func:`compose_down_project`,
    which runs it.
    """
    timeout_args = ["--timeout", str(int(stop_timeout))]
    return compose_command(
        compose_project, "down", *timeout_args, *services, files=files, launcher=launcher
    )


def label_down_command(compose_project: str, *, stop_timeout: int = 1) -> str:
    """Build the ``down`` that goes by the project label alone. PURE.

    ``docker compose -p P down --remove-orphans --timeout T``: every container
    under the label goes, orphans included. The fallback
    :func:`compose_down_project` runs when no compose files are given.
    """
    timeout_args = ["--timeout", str(int(stop_timeout))]
    return compose_command(compose_project, "down", "--remove-orphans", *timeout_args)


async def compose_down_project(
    parent: UnixHost,
    compose_project: str,
    *,
    lab: "LabView",
    remove_ids_under: "str | None",
    stop_timeout: int = 1,
    files: "Sequence[str | PurePath] | None" = None,
    launcher: "str | PurePath | None" = None,
    services: "Sequence[str]" = (),
) -> CommandResult:
    """Take a compose stack down, then unregister its hosts: the one ``down``.

    Two shapes, chosen by *files* (``None`` for none; an empty list is refused):

    - **Files given** (with *launcher* when ``up`` ran under one): the ``up``
      command minus its verb, ``[sh L] docker compose -f … down [SERVICES]``,
      and nothing otto adds. Docker removes only the services those files
      declare (or *services*, when named) and the networks compose created for
      them; other containers under the same project label stay. Everything
      else is docker's own: its orphan setting, its interpolation (under the
      same environment ``up`` had), its profiles.
    - **No files**: ``down --remove-orphans`` by the project label alone, which
      docker already carries, so nothing has to be re-rendered or re-staged
      merely to delete what it produced. It removes every container under the
      label, a displaced provider's orphan included.

    *remove_ids_under* is the container-host id prefix to unregister
    (``<parent>.<usecase>.``), or ``None`` to unregister nothing. A rollback
    (:func:`roll_back`) passes ``None``: the call it compensates for registered
    nothing, and popping ids it did not put there would yank a placeholder or
    a peer's registrations out of the lab.

    Never raises for a failed ``down``: the result is returned so a sweep over
    several hosts keeps going, exactly like :func:`compose_down`.

    Raises:
        ValueError: *files* is an empty list, a caller's bug: read as "no
            files" it would widen the down to every container under the
            project label.
        ~otto.result.CommandNotRunError: this is a dry run. Armed here, not
            inherited from ``exec``, because the second half of this function
            MUTATES ``lab.hosts`` -- a dry run must leave the lab alone, and a
            declined ``down`` result whose ``.output`` is read would raise from
            the logging line instead, naming the wrong thing.
    """
    if is_dry_run():
        raise CommandNotRunError(
            f"compose_down_project({compose_project})",
            host=parent.id,
            detail="No container was stopped and no host was unregistered from the lab.",
        )

    if files is not None:
        if not files:
            # An empty list is a caller's bug, never "no files": read as the
            # label-only shape it would widen the down to every container
            # under the project.
            raise ValueError(f"compose_down_project({compose_project}): files=[] names no file")
        command = staged_down_command(
            compose_project, files, launcher, stop_timeout=stop_timeout, services=services
        )
    else:
        command = label_down_command(compose_project, stop_timeout=stop_timeout)
    result = await _run_compose(parent, command)
    if not result.is_ok:
        logger.error(
            f"[docker] compose down failed for {compose_project} on {parent.id}: {result.output}"
        )
    if remove_ids_under is not None:
        await unregister_container_hosts(lab, remove_ids_under)
    return result


async def unregister_container_hosts(
    lab: "LabView", prefix: str, *, services: "list[str] | None" = None
) -> list[str]:
    """Close and pop every container host in *lab* whose id starts with *prefix*.

    Children before parent (each container host is closed while the parent's
    connection is still alive, so its persistent session drains cleanly), and
    best-effort: a host that fails to close is warned about and still popped,
    because leaving it in ``lab.hosts`` would advertise a container that has
    just been removed.

    *services* narrows the sweep to ``<prefix><service>`` ids -- the partial
    (``down USE_CASE SERVICE...``) teardown, which must leave the rest of the
    stack registered. Returns the ids that were removed.

    The narrowed ids are LOWER-CASED, because ``DockerContainerHost.id`` is
    (``f"{parent}.{project}.{service}".lower()``) and compose service names
    are not case-folded by docker. Without it, ``down USE_CASE MyApi`` stopped
    and ``rm -f``'d the container and then matched nothing here, leaving otto
    advertising a host for a container it had just removed -- the silent-wrong
    shape this module keeps being swept for. ``prefix`` is lowered too rather
    than trusted: every caller builds it from ids that are already lower, so
    lowering is a no-op for them and a repair for anyone who forgets.
    """
    from ..lab_view import whole_lab

    # The whole lab: the sweep removes what a start registered there.
    whole = whole_lab(lab)
    prefix = prefix.lower()
    wanted = None if services is None else {f"{prefix}{s}".lower() for s in services}
    drop = [
        hid for hid in whole.hosts if hid.startswith(prefix) and (wanted is None or hid in wanted)
    ]
    for hid in drop:
        # `pop(..., None)` and the None check are not paranoia about our own
        # snapshot: `await host.close()` below yields, so a concurrent
        # teardown (a peer instruction, an outer fixture's compensating
        # action) can pop an id out of `lab.hosts` between the snapshot and
        # our turn. Popping it again then returns None, and closing None
        # would replace a benign race with an AttributeError inside a
        # best-effort sweep.
        host = whole.hosts.pop(hid, None)
        if host is not None:
            try:
                await host.close()
            except Exception as e:  # noqa: BLE001 — best-effort teardown, logs warning
                logger.warning(f"[docker] error closing container host {hid}: {e}")
    return drop


@contextlib.asynccontextmanager
async def composed(
    *,
    project: Project,
    lab: "LabView",
    parent: str | None = None,
    project_name: str | None = None,
    own: bool = False,
    build: bool = False,
) -> AsyncGenerator[dict[str, DockerContainerHost], None]:
    """Context manager wrapping ``compose_up`` / ``compose_down``.

    By default the stack is **not** torn down on exit if it was already
    running on entry — this lets a suite-level fixture hold the stack
    while inner instructions also call ``composed`` without yanking it
    from each other. Pass ``own=True`` to force teardown.

    *build* is forwarded to :func:`compose_up`.

    Raises:
        ~otto.result.CommandNotRunError: this is a dry run. Its own arm
            rather than an inherited one: with ``own=True`` the probe below
            is skipped and the decline would come from ``compose_up``, with
            ``own=False`` it would come from ``_stack_already_up``, so the
            documented entry point of this package would name one of two
            different callees depending on a flag. It also declines before
            the ``finally`` exists, so no teardown is armed for a stack that
            was never brought up.
    """
    parent_host = _project_parent_host(lab, parent)
    proj = project_name or get_user_compose_project(project_name=project.name)

    if is_dry_run():
        raise CommandNotRunError(
            f"composed({project.name}: {proj})",
            host=parent_host.id,
            detail="No stack was brought up, so none was torn down either.",
        )

    # Only consulted when `own` is False (see the gate in the finally below),
    # so do not pay for the probe — or fail on it — when the caller has
    # already said it owns the stack.
    was_up = False
    if not own:
        probed = await _stack_already_up(parent_host, proj)
        if probed is None:
            raise HostCommandError(
                f"cannot tell whether {proj} was already running on {parent_host.id}, so "
                "composed() cannot promise to leave a peer's stack alone; pass "
                "own=True to tear down unconditionally"
            )
        was_up = probed

    hosts = await compose_up(
        project=project, lab=lab, parent=parent, project_name=proj, build=build
    )
    # Teardown is a compensating action: an interrupt landing while
    # compose_down runs must not strand a half-torn stack (chaos spec:
    # shielded compensating actions). compensate() holds a cancellation until
    # the down completes (bounded by the teardown deadline), then re-raises
    # it; a cancellation of the body is passed in as held=, so a failing down
    # cannot replace it. Any other body error keeps its precedence (a failing
    # down replaces it, as before).
    # Imported here, not at module scope: otto.lifecycle is only needed once
    # a stack is up, and a top-level import drags it onto every CLI --help
    # path (import-budget guard).
    from ..lifecycle import compensate, held_cancellation

    async def tear_down(held: "asyncio.CancelledError | None") -> None:
        if own or not was_up:
            await compensate(
                compose_down(project=project, lab=lab, parent=parent, project_name=proj),
                what=f"docker compose down {proj}",
                held=held,
            )

    try:
        yield hosts
    except BaseException as exc:
        await tear_down(held_cancellation(exc))
        raise
    else:
        await tear_down(None)


def _default_parent_or_none(lab: "LabView") -> UnixHost | None:
    """Return the lab's default docker parent by the one rule, or ``None`` when it refuses.

    The placeholder walks run at the start of every otto invocation, long
    before a caller names a use-case, so a lab with no unambiguous parent
    (a tie, or no docker-capable host) is normal there: they register
    nothing and say nothing (spec §7). *lab* is the placement's view of the
    lab, so the rule picks among the hosts the run may target.
    """
    # Function-scope: a bare `otto docker --help` must not pay observe.py's
    # import cost (import budget); both modules are fully loaded by the time
    # this RUNS, so there is no cycle.
    from .observe import DockerVerbError, default_docker_parent

    try:
        return default_docker_parent(lab=lab)
    except DockerVerbError:
        return None


def placement_selection(
    selection: "ScopeSelection | None", *, component_names: Sequence[str]
) -> "ScopeSelection":
    """Return the switches a lab build places declared containers by: the one normalization.

    The labs are the lab being placed, *component_names*, whatever labs
    *selection* names: placement judges the lab it builds. Its ``-I`` / ``-E``
    switches are *selection*'s; with no *selection* there are none, so only
    the lab axis decides which projects take part.

    Args:
        selection: The build's switches, or ``None`` for a build with none.
        component_names: The built lab's component lab names.

    Returns:
        The selection placement judges participation and scope by.
    """
    from ..config.scope import ScopeSelection

    if selection is None:
        return ScopeSelection(labs=tuple(component_names), include=(), exclude=())
    return ScopeSelection(
        labs=tuple(component_names),
        include=tuple(selection.include),
        exclude=tuple(selection.exclude),
    )


@final
class PlacementSource:
    """The scope a lab build places declared containers by, before any run context exists.

    The build-time twin of a run context as the source a
    :class:`~otto.lab_view.ScopedLab` reads: it holds the canonical lab and
    builds the run's one scope judge (``otto.host.targeting.HostScope``)
    over it. The projects' scope verdicts are resolved once, here; the judge
    reads the lab live, so a host registered later is judged when it is read.
    It judges nothing itself.

    Args:
        lab: The canonical lab being built.
        projects: Every project the build reads, taking part or not, so the
            files a refusal names are the ones a run's refusal names.
        selection: The build's switches, from :func:`placement_selection`.
    """

    __slots__ = ("_lab", "_verdicts")

    def __init__(
        self, lab: "Lab", projects: "Sequence[Project]", *, selection: "ScopeSelection"
    ) -> None:
        from ..host.builtin_hosts import lab_scopes
        from ..host.targeting import ScopeVerdicts

        self._lab = lab
        self._verdicts = ScopeVerdicts(
            scopes=lab_scopes(projects, component_names=lab.component_names, hosts=lab.hosts),
            exclude_projects=selection.exclude,
        )

    def _host_scope(self) -> "HostScope":
        """Build the scope judge over the lab as it stands and the verdicts resolved once."""
        from ..host.targeting import HostScope

        verdicts = self._verdicts
        return HostScope(lab=self._lab, scoped=True, verdicts=lambda: verdicts, empty_refusal=None)


def _declares_docker(project: Project) -> bool:
    """Report whether *project* declares docker services: use-case fragments or composes."""
    settings = project.docker_settings
    return bool(settings.use_cases or settings.composes)


def register_declared_container_hosts(
    lab: "Lab",
    projects: "Sequence[Project]",
    *,
    selection: "ScopeSelection | None" = None,
    unscoped: bool = False,
) -> int:
    """Pre-register *placeholder* container hosts in *lab* for every declared service triple.

    The placeholders carry an empty ``container_id`` so that any operation
    against a not-yet-up container fails with a clear "run `otto docker compose up`"
    message rather than a confusing not-found error. Once :func:`compose_up`
    (legacy projects) or :func:`~otto.docker.deployment.deploy` (use-case projects)
    runs, it overwrites the placeholder with a real entry containing the
    resolved container id.

    A project that declares ``[[docker.use_cases]]`` fragments takes the
    USE-CASE branch below INSTEAD OF the legacy composes walk (never both):
    its placeholders carry the use-case name as the id's middle segment
    (``<parent>.<usecase>.<service>``, spec §9) rather than the project name, and
    their ``project`` field names what to start: the use-case, which the
    container host's not-running error shows. A project with no ``use_cases``
    keeps today's per-project ids unchanged.

    Only the projects that take part under the build's switches get
    placeholders (:func:`~otto.config.scope.participating`, over
    :func:`placement_selection`'s answer). Both branches register under the
    ONE parent the lab's default rule names
    (:func:`~otto.docker.observe.default_docker_parent`), chosen among the
    hosts the run may target (:class:`PlacementSource`), and under none when
    the rule refuses — a lab with no unambiguous parent is normal at this
    point (this walk runs at the start of every otto invocation), not an error.
    *unscoped* chooses among every lab host instead, for a caller that checks
    the lab as configured rather than a run's slice of it.

    A host that carries a ``docker_compose`` product
    (:class:`~otto.docker.compose_kind.DockerComposeProduct`) is a parent
    too: it gets the placeholders of that product's use-case, whatever the
    default rule says. Each such product is checked first, before anything
    else here is decided, and a bad declaration refuses the lab: an
    ``env_files`` entry that is not a file, a use-case no project declares
    or the owning project has no fragment of, a host that is not
    docker-capable, or two products on one host naming the same use-case.

    Returns the number of placeholders registered.

    Raises:
        ~otto.docker.resolve.UseCaseResolutionError: a ``docker_compose``
            product's declaration is refused, as above.
    """
    products = _compose_products(lab, projects)
    # A lab none of whose projects declares docker never pays the scope
    # resolution, the rule or observe.py's import on the every-invocation
    # preamble this walk runs in.
    declaring = [project for project in projects if _declares_docker(project)]
    if not declaring:
        return 0
    from ..config.scope import participating

    normalized = placement_selection(selection, component_names=lab.component_names)
    walk = participating(declaring, selection=normalized).kept
    if not walk:
        return 0
    count = 0
    # Here, not above the returns: a product passes its checks only when its
    # use-case is declared, so the first return cannot fire with one present,
    # and when nothing participates there is nothing to register.
    for host, product in products:
        for project in walk:
            if project.docker_settings.use_cases:
                count += _register_use_case_placeholders(
                    lab, project, host, use_case=product.use_case
                )
    if unscoped:
        parent = _default_parent_or_none(lab)
    else:
        from ..lab_view import ScopedLab

        parent = _default_parent_or_none(
            ScopedLab(PlacementSource(lab, projects, selection=normalized))
        )
    if parent is None:
        return count  # the rule refuses: only the product hosts' placeholders
    for project in walk:
        settings = project.docker_settings
        if settings.use_cases:
            count += _register_use_case_placeholders(lab, project, parent)
            continue
        # Merged over the project's WHOLE compose set, once, before the loop —
        # not per compose. Reading each entry's own `users` in the loop would
        # make the first compose declaring a service win (the duplicate-id
        # skip below discards the later placeholder), so a project whose two
        # composes disagree would get a silent first-wins placeholder here and
        # a refusal from `compose_up`, which merges the same way this does.
        # One gate, one answer, both paths.
        users = merge_declared_users(settings.composes)
        for compose in settings.composes:
            # One parent, the lab's default by the one rule, the same one the
            # use-case walk uses, so both agree on which container hosts exist
            # before the first `up`.
            for service in compose.services:
                placeholder = DockerContainerHost(
                    parent=parent,
                    container_id="",
                    project=project.name,
                    service=service,
                    compose_project=get_user_compose_project(project_name=project.name),
                    user=users.get(service),
                )
                # Same rule as compose_up's registration: the container
                # belongs to its parent's lab, not to whatever composite the
                # session assembled.
                placeholder.source_lab = parent.source_lab
                # Copied, not aliased — same reason as compose_up's.
                placeholder.lab_info = replace(parent.lab_info)
                if placeholder.id in lab.hosts:
                    continue
                # Same ingest a factory-built host runs, for the same
                # reason compose_up's registration runs it — and after the
                # duplicate skip, so a placeholder this walk discards
                # never runs a provider against a host nobody will see.
                apply_providers(placeholder)
                lab.add_host(placeholder)
                count += 1
    return count


def _compose_products(
    lab: "Lab", projects: "Sequence[Project]"
) -> "list[tuple[UnixHost, DockerComposeProduct]]":
    """Return every ``docker_compose`` product of *lab* with its host, each one checked.

    In the lab's host order, then each host's product order. A product is
    refused, naming it and its host, when one of its ``env_files`` is not a
    file on disk; its use-case is not one *projects* declare; its owning
    project declares no fragment of that use-case (a product attached
    outside any project has no owner to ask); its host is not docker-capable
    (:func:`is_docker_capable`); or another product on the same host, from
    any project, names the same use-case.

    The kind's module and the resolver's are imported only once a product
    says it creates hosts, so a lab without such a product imports neither.

    Raises:
        ~otto.docker.resolve.UseCaseResolutionError: a product is refused.
    """
    found: "list[tuple[Host, DockerComposeProduct]]" = []
    for host in lab.hosts.values():
        for product in getattr(host, "products", ()):
            if not product.creates_hosts:
                continue
            from .compose_kind import DockerComposeProduct

            if isinstance(product, DockerComposeProduct):
                found.append((host, product))
    if not found:
        return []
    # After the early return: every lab load passes through here, and a lab
    # with no such product must not pay for the resolver's module.
    from .resolve import UseCaseResolutionError

    declared = declared_use_case_names(projects)
    by_name = {project.name: project for project in projects}
    checked: "list[tuple[UnixHost, DockerComposeProduct]]" = []
    seen: "dict[tuple[str, str], DockerComposeProduct]" = {}
    for host, product in found:
        what = f"product {product.name!r} on host {host.id!r}"
        for path in product.env_files:
            if not path.is_file():
                raise UseCaseResolutionError(
                    f"{what}: env file {str(path)!r} is not on disk; create it, or remove "
                    "it from the product's env_files"
                )
        if product.use_case not in declared:
            raise UseCaseResolutionError(
                f"{what}: use-case {product.use_case!r} is not declared; "
                f"declared use-cases: {sorted(declared)}"
            )
        owner = by_name.get(product.owner) if product.owner is not None else None
        if product.owner is not None and (
            owner is None or product.use_case not in declared_use_case_names([owner])
        ):
            raise UseCaseResolutionError(
                f"{what}: its project {product.owner!r} declares no fragment of "
                f"use-case {product.use_case!r}"
            )
        if not is_docker_capable(host):
            raise UseCaseResolutionError(
                f"{what}: host {host.id!r} is not docker-capable, so it cannot deploy "
                f"use-case {product.use_case!r}; set docker_capable on the host, or declare "
                "the product on a host that has it"
            )
        other = seen.setdefault((host.id, product.use_case), product)
        if other is not product:
            raise UseCaseResolutionError(
                f"products {other.name!r} (project {other.owner!r}) and {product.name!r} "
                f"(project {product.owner!r}) on host {host.id!r} both name "
                f"use-case {product.use_case!r}"
            )
        checked.append((host, product))
    return checked


def _register_use_case_placeholders(
    lab: "Lab", project: Project, parent: UnixHost, *, use_case: "str | None" = None
) -> int:
    """Best-effort use-case placeholders for one project's fragments (spec §9).

    Every fragment's services are registered under *parent*: the one the
    lab's default rule names (:func:`_default_parent_or_none`, resolved once
    by the caller), or a ``docker_compose`` product's host. *use_case*, when
    given, keeps only that use-case's fragments; ``None`` keeps them all.

    The provider competition (spec §4) never runs here — a placeholder
    exists so `otto host <id>` and completion see something before the
    first `deploy`, which deploys the ACTUAL winning use-case. A fragment
    whose ``composes`` handles cannot be resolved to services contributes
    nothing and the rest are still tried; the walk of services and declared
    users is the deploy's own walk of the fragments' compose handles, the
    one answer for both.
    """
    # Function-scope: this walk runs in `cli/invoke.py`'s preamble on every
    # otto invocation, so a bare `otto docker --help` must not pay
    # deployment.py's import cost (import budget). No cycle at call time:
    # both modules are fully loaded by the time this RUNS.
    from .deployment import _declared
    from .resolve import SelectedFragment, UseCaseResolutionError

    count = 0
    for frag in project.docker_settings.use_cases:
        if use_case is not None and frag.name != use_case:
            continue
        try:
            declared = _declared([SelectedFragment(project, frag)], report=False)
        except UseCaseResolutionError:
            continue  # a handle this project does not define: no placeholder, rest still tried
        services = declared.services
        if not services:
            continue
        # OUTSIDE the soft-skip on purpose. A handle that will not resolve is
        # normal here (this walk runs before any use-case is named), but two
        # of a fragment's composes naming DIFFERENT users for one service is a
        # settings mistake with no right answer — and swallowing it would hand
        # out placeholders whose identity disagrees with the container `deploy`
        # would later register. merge_declared_users is the one gate; it says
        # the same thing on both paths.
        users = merge_declared_users(declared.composes)

        compose_project = use_case_project(parent.source_lab, frag.name)
        for service in services:
            placeholder = DockerContainerHost(
                parent=parent,
                container_id="",
                project=frag.name,
                service=service,
                compose_project=compose_project,
                user=users.get(service),
            )
            # Same rule as the legacy walk's registration above: the
            # container belongs to its parent's lab, not to whatever
            # composite the session assembled.
            placeholder.source_lab = parent.source_lab
            # Copied, not aliased — same reason as the legacy walk's.
            placeholder.lab_info = replace(parent.lab_info)
            if placeholder.id in lab.hosts:
                continue
            # Same ingest as the legacy walk's, same parent.
            apply_providers(placeholder)
            lab.add_host(placeholder)
            count += 1
    return count


def get_container_host(host_id: str) -> DockerContainerHost:
    """Look up a registered container host by id, as ``get_host`` looks hosts up.

    Raises:
        otto.lab.HostOutOfScopeError: The container is in the lab but outside
            this run's scope (its parent is); the message names why and the fix.
        KeyError: No container host with *host_id* is registered.
    """
    from ..invocation import require_run

    missing = KeyError(
        f"No container host registered with id {host_id!r}. "
        f"Did you call `otto docker compose up` (or `compose_up`) first?"
    )
    try:
        host = require_run().get_host(host_id)
    except HostOutOfScopeError:
        raise
    except KeyError:
        raise missing from None
    if not isinstance(host, DockerContainerHost):
        raise missing
    return host


@dataclass(frozen=True)
class StagingKey:
    """One staging tree a project owns on a docker parent."""

    key: str
    """The tree's path segment under the parent's private staging root.

    See :func:`~otto.docker.staging.compose_staging_root`.
    """

    stack: bool
    """Whether *key* is a compose project, whose staging a later ``down`` reads back."""


def project_staging_keys(project: Project, lab_name: str) -> "list[StagingKey]":
    """Every staging key *project* owns on a parent of lab *lab_name*.

    Each comes from the resolver its stager uses: the per-project stack's
    :func:`get_user_compose_project`, each declared use-case's
    :func:`use_case_project`, and the builds'
    :func:`~otto.docker.build.build_staging_key` (the stack's key, so a
    project with composes has its builds inside the stack's tree). A project
    with no ``[docker]`` settings owns none.
    """
    from .build import build_staging_key  # lazy: build imports this module

    settings = project.docker_settings
    keys: list[StagingKey] = []
    if settings.composes:
        keys.append(StagingKey(get_user_compose_project(project_name=project.name), stack=True))
    keys += [
        StagingKey(use_case_project(lab_name, use_case), stack=True)
        for use_case in declared_use_case_names([project])
    ]
    if settings.images:
        build = build_staging_key(project.name)
        if build not in {k.key for k in keys}:
            keys.append(StagingKey(build, stack=False))
    return keys


def staging_keys_on(host: Host, project: Project) -> "list[StagingKey]":
    """Return the staging keys *project* owns on *host*: none off a docker parent.

    The one answer to "does cleanup's docker step concern this host", shared by
    the step (:func:`staging_to_remove`), ``is_clean``, ``otto run status
    --full`` and the ``cleanup`` preview. A parent whose private staging root
    cannot be named (:func:`~otto.host.docker_host.parent_staging_root` refuses
    it: not a unix host, no cred names its login, or a login proxy) owns none
    either: otto cannot stage anything there, so nothing of it is staged there.
    """
    if not is_docker_capable(host):
        return []
    try:
        parent_staging_root(host)
    except StagingRefusedError:
        return []
    return project_staging_keys(project, host.source_lab)


@dataclass(frozen=True)
class StagingSurvey:
    """What :func:`staging_to_remove` found on one parent, key by key."""

    remove: "list[StagingKey]"
    """Trees that exist and no stack needs, which cleanup removes."""

    kept: "list[str]"
    """Trees whose stack still has containers, kept because its next ``down`` reads them back."""

    unreadable: "list[str]"
    """Trees whose stack's containers nobody could list."""


async def staging_to_remove(host: Host, project: Project) -> StagingSurvey:
    """Survey *project*'s staging on *host*: the one decision cleanup and ``is_clean`` share.

    Read-only. One command lists which of the project's staging roots exist;
    each present stack key is then asked whether containers, running or
    stopped, remain under its label. A stack that has some is kept, and one
    nobody could list is ``unreadable``: cleanup keeps it, ``is_clean`` raises.

    Raises:
        ~otto.result.CommandNotRunError: this is a dry run (nothing was read).
        ~otto.result.HostCommandError: the listing of staging roots failed.
    """
    from .staging import compose_staging_root, present_roots_command

    keys = staging_keys_on(host, project)
    if not keys:
        return StagingSurvey([], [], [])
    if is_dry_run():
        raise CommandNotRunError(
            f"staging_to_remove({project.name})",
            host=host.id,
            detail="Nothing was listed, so what cleanup would remove is unknown.",
        )
    root = parent_staging_root(host)
    listed = await exec_own(host, present_roots_command(root, [k.key for k in keys]))
    refuse_declined_fact(listed, asked=f"staging_to_remove({project.name})")
    if not listed.is_ok:
        raise HostCommandError(
            f"{host.id}: could not list the docker staging of {project.name}: "
            f"{listed.output.strip()}"
        )
    present = set(listed.output.split())
    remove: list[StagingKey] = []
    kept: list[str] = []
    unreadable: list[str] = []
    for staging in keys:
        if str(compose_staging_root(root, staging.key)) not in present:
            continue
        live = await _stack_already_up(host, staging.key, all=True) if staging.stack else False
        if live is None:
            unreadable.append(staging.key)
        elif live:
            kept.append(staging.key)
        else:
            remove.append(staging)
    return StagingSurvey(remove, kept, unreadable)


async def remove_project_staging(host: Host, project: Project) -> Result:
    """Remove what :func:`staging_to_remove` names on *host*: cleanup's docker step.

    A stack that still has containers keeps its staging and is named in a
    warning and in the result: that staging scopes the stack's next ``down``,
    and cleanup never takes a stack down. A stack whose containers nobody could
    list keeps its staging too (the probe has already warned). Best-effort:
    every key is tried, and a failed removal is reported without stopping the
    rest.

    The survey runs before the removals, as separate commands, so each stack's
    removal asks again in its own shell command
    (:func:`~otto.docker.staging.stack_cleanup_command`): a stack whose
    containers appeared in between is kept, like one the survey kept. That
    narrows the race with a deployment of the same key to one shell command but
    does not exclude it, so cleanup must not run while the same stack (same
    user and ``OTTO_COMPOSE_SUFFIX``) is being deployed or built: a removal
    that lands between a deployment's staging and its ``up`` takes the files
    the ``up`` needs, and a later ``down`` without them falls back to removing
    by label.

    Returns ``Status.Success`` when everything went (or there was nothing to
    remove), ``Status.Skipped`` naming each kept stack, ``Status.Failed``
    naming each failure, and ``Status.NotRun`` under a dry run, which removes
    nothing.
    """
    from .staging import STAGING_KEPT, STAGING_UNREADABLE, remove_project_tree, trusted_refs_for

    if not staging_keys_on(host, project):
        return Result(status=Status.Success)
    if is_dry_run():
        return Result(
            status=Status.NotRun, msg=f"{host.id}: dry run, no docker staging was removed"
        )
    try:
        survey = await staging_to_remove(host, project)
    except Exception as e:  # noqa: BLE001 -- best-effort: reported in the result, like a failed rm
        return Result(status=Status.Failed, msg=f"{host.id}: {e}")
    kept = list(survey.kept)
    unreadable = list(survey.unreadable)
    failed: list[str] = []
    declared = declared_image_refs(project)
    for staging in survey.remove:
        try:
            removal = await remove_project_tree(
                host,
                staging.key,
                stack=staging.stack,
                trusted_refs=lambda: trusted_refs_for(declared),
            )
        except Exception as e:  # noqa: BLE001 -- best-effort: one key must not strand the rest
            failed.append(f"{staging.key}: {e}")
            continue
        removed, outcome = removal.result, removal.outcome
        if not removed.is_ok:
            # The note quotes the refusal's first line: not `rm`'s line per file.
            failed.append(f"{staging.key}: {removal.note or removed.output.strip()}")
        elif outcome == STAGING_KEPT:
            kept.append(staging.key)
        elif outcome == STAGING_UNREADABLE:
            logger.warning(f"{host.id}: could not list the containers of {staging.key}")
            unreadable.append(staging.key)
    for key in kept:
        logger.warning(
            f"{host.id}: kept the staging of {key}: the stack still has containers, "
            "and its next `down` reads that staging back"
        )
    if failed:
        return Result(
            status=Status.Failed,
            msg=f"{host.id}: could not remove the docker staging of {'; '.join(failed)}",
        )
    held = [*kept, *(f"{k} (containers could not be listed)" for k in unreadable)]
    if held:
        return Result(
            status=Status.Skipped, msg=f"{host.id}: kept the docker staging of {', '.join(held)}"
        )
    return Result(status=Status.Success)
