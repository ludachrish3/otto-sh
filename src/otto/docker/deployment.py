"""Use-case deployment: one merged compose stack on one parent.

This is where the pure selection engine meets the parent host. Everything
above the first device touch — selection, the parent, facts, the adapter
call, the env mapping and the rendered compose texts — is settled from
configuration, which is what lets ``--dry-run`` decline with a resolved plan
rather than a shrug.

The three verbs are built on the same ``compose.py`` primitives as the
per-project ones:
:func:`deploy` / :func:`teardown` / :func:`deployed` are to a use-case what
``compose_up`` / ``compose_down`` / ``composed`` are to one project's stack, and
they keep the same sharing contract (tear down only what this call brought
up, unless ``own=True``).
"""

import asyncio
import copy
import functools
import logging
import os
import shlex
import tempfile
from collections.abc import AsyncGenerator, Callable, Generator, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from typing_extensions import final

from ..config.scope import compose_for_handle
from ..host.docker_host import DockerContainerHost, parent_staging_root
from ..host.errors import HostCommandError
from ..host.host import exec_own, is_dry_run
from ..host.unix_host import UnixHost
from ..result import CommandNotRunError
from .adapter import AdapterResult, adapter_for
from .build import (
    build_command,
    build_images,
    check_project_images,
    planned_builds,
)
from .compose import (
    StartedStack,
    _stack_already_up,
    compose_command,
    compose_down_project,
    declared_image_refs,
    is_docker_capable,
    merge_declared_users,
    register_stack_hosts,
    roll_back,
    staged_down_command,
    unregister_container_hosts,
    up_stack,
    use_case_project,
)
from .receipt import receipt_for, write_receipt
from .reports import TeardownReport
from .resolve import (
    Selection,
    UseCaseResolutionError,
    assemble_env,
    build_facts,
    place,
    select_fragments,
)
from .staging import (
    ComposeFileToStage,
    TrustedRefs,
    claim_compose_dir,
    image_archive_path,
    image_build_dir,
    new_claim_token,
    release_compose_claim,
    stage_use_case,
    staged_use_case,
    trusted_refs_for,
    use_case_compose_paths,
    use_case_compose_paths_for,
    use_case_launcher,
)

if TYPE_CHECKING:
    from ..config.project import Project
    from ..config.scope import DockerCompose
    from ..lab_view import LabView
    from ..result import CommandResult
    from .resolve import SelectedFragment

logger = logging.getLogger(__name__)


@final
@dataclass
class UseCaseStack:
    """What one :func:`deploy` produced, on the one parent it deployed to."""

    use_case: str
    """The deployed use-case's name."""

    selection: Selection
    """The provider competition's outcome — winners and displacements (§4).

    Required, and placed above the defaulted fields on purpose: a consumer
    rendering the selection report (the CLI, a suite) would otherwise have to
    narrow ``Selection | None`` on a value ``deploy`` always sets.
    """

    projects: "dict[str, str]" = field(default_factory=dict)
    """Parent host id -> the compose project its merged stack runs under.

    One entry: a use-case deploys on one parent. The project is derived from
    that parent's own lab (spec §9), since ``--remove-orphans`` reaps within
    a project.
    """

    hosts: "dict[str, DockerContainerHost]" = field(default_factory=dict)
    """Service name -> the parent's container host."""

    by_host: "dict[str, dict[str, DockerContainerHost]]" = field(default_factory=dict)
    """Parent host id -> that parent's own ``{service: container host}``."""

    env: "dict[str, str]" = field(default_factory=dict)
    """The final env mapping the parent's stack was rendered with.

    Assembled for the one parent (``${otto:parent.*}`` resolves against it).
    Nothing in otto renders this field.
    """


# ---------------------------------------------------------------------------
# Resolution helpers (pure)
# ---------------------------------------------------------------------------


def parent_for(lab: "LabView", host_id: str) -> UnixHost:
    """Return the docker-capable parent behind an acting host id, or refuse.

    Only called for a host :func:`acting_hosts` decided this call actually
    touches. The id is always the resolution's one parent (spec §2), which
    :func:`~otto.docker.observe.docker_parent` already checked; this lookup
    turns the id an acting host carries back into that host.
    """
    host = lab.hosts.get(host_id)
    if not is_docker_capable(host):
        kind = "absent from the lab" if host is None else f"a {type(host).__name__}"
        raise UseCaseResolutionError(
            f"the parent resolved to host {host_id!r}, which is {kind} and not a "
            f"docker-capable unix host, so a use-case stack cannot be deployed onto "
            f'it. Mark it in lab.json ("docker_capable": true), or name another '
            f"parent."
        )
    return host


def use_case_project_name(
    parent: UnixHost, use_case: str, project_name: "str | None" = None
) -> str:
    """Return the compose project *use_case* runs under on *parent*.

    *project_name*, when given, is the caller's override and wins. Otherwise
    the name is derived from the parent's own component lab
    (:func:`~otto.docker.compose.use_case_project`), so two parents of a
    composite lab that come from different labs never share a project.
    """
    return project_name or use_case_project(parent.source_lab, use_case)


def _compose_entry(project: "Project", handle: str) -> "DockerCompose":
    """Resolve one of a fragment's ``composes`` handles to its project's entry.

    Settings validation already refuses a fragment naming a handle its project
    does not declare, so this is the backstop for a ``Project`` assembled in
    code (a suite's fixture, an embedder) rather than parsed from
    ``settings.toml`` — where the same mistake would otherwise surface as a
    ``StopIteration`` deep inside the render.
    """
    compose = compose_for_handle(project.docker_settings, handle)
    if compose is not None:
        return compose
    known = sorted(c.name for c in project.docker_settings.composes) or ["<none>"]
    raise UseCaseResolutionError(
        f"project {project.name!r}: a use-case fragment names compose handle {handle!r}, "
        f"which the project does not define; declared handles: {known}"
    )


@dataclass
class _ProjectUnit:
    """One participating project's contribution on one host, in dependency order."""

    project: "Project"
    handles: "list[str]"


def _trusted_refs(
    frags: "list[SelectedFragment]", files: "list[ComposeFileToStage]"
) -> "Callable[[], TrustedRefs]":
    """Return the images a removal of this host's compose staging may run, read when asked.

    Those every participating project declares, then those the rendered
    compose files name outright.
    """

    def trusted() -> TrustedRefs:
        declared = [ref for unit in _units(frags) for ref in declared_image_refs(unit.project)]
        return trusted_refs_for(declared, [f.text for f in files])

    return trusted


def _units(frags: "list[SelectedFragment]") -> "list[_ProjectUnit]":
    """Group a host's fragments by project, preserving the caller's order.

    Keyed by project NAME, never by hashing the fragment dataclasses: they are
    not hashable by contract, and identity keying would split one project's two
    fragments into two adapter invocations.
    """
    units: "dict[str, _ProjectUnit]" = {}
    for sf in frags:
        unit = units.setdefault(sf.project.name, _ProjectUnit(project=sf.project, handles=[]))
        for handle in sf.fragment.composes:
            if handle not in unit.handles:
                unit.handles.append(handle)
    return list(units.values())


@dataclass
class _Declared:
    """One walk of the fragments' ``composes`` handles, answering both questions.

    Services and declared users come from the SAME resolution because a
    second, looser traversal is exactly the drift this module refuses to
    carry: the placeholder walk and the deploy path must agree about which
    compose entries are in play, or a container could be registered with a
    user no fragment on that host actually declares.
    """

    services: "list[str]"
    """Every service the walked compose entries declare, deduped, in order."""

    composes: "list[DockerCompose]"
    """The resolved entries themselves, deduped by handle, in walk order —
    what :func:`~otto.docker.compose.merge_declared_users` consumes."""


def _declared(frags: "list[SelectedFragment]", *, report: bool = False) -> "_Declared":
    """Resolve *frags*' compose handles once: the single services-from-handles walk.

    A service declared by two different fragments is warned about rather than
    refused: the merge really does happen (``-f`` order decides the winner),
    and §4's provider competition — not the YAML merge — is the mechanism for
    REPLACING a service. A silent merge is the part that would be wrong.
    (Declared USERS are the exception: a disagreement there is refused, by
    :func:`~otto.docker.compose.merge_declared_users`, because ``-f`` order
    picking an identity is not a merge anyone asked for.)

    *report* says whether THIS pass is the one that talks. Three callers walk
    the same fragments for three different questions (validate a narrowing
    over the whole selection, decide one host's service set, probe in
    ``deployed``), so without it a collision warned once, twice or three times
    depending on whether ``services=`` was passed — log volume varying with an
    unrelated flag reads like a bug in the thing being logged about. Only
    ``deploy``'s per-host pass reports.
    """
    services: "list[str]" = []
    owner: "dict[str, str]" = {}
    composes: "list[DockerCompose]" = []
    seen: "set[tuple[str, str]]" = set()
    for sf in frags:
        for handle in sf.fragment.composes:
            entry = _compose_entry(sf.project, handle)
            # Deduped by (project, handle), not by identity: one project's fragment
            # pair naming the same handle resolves to the same entry twice,
            # and feeding it twice to the users merge would be self-agreement
            # noise rather than a second declaration.
            if (sf.project.name, handle) not in seen:
                seen.add((sf.project.name, handle))
                composes.append(entry)
            for service in entry.services:
                where = f"{sf.project.name}[{handle}]"
                if service in owner:
                    if report and owner[service] != where:
                        logger.warning(
                            f"[docker] service {service!r} is declared by both "
                            f"{owner[service]} and {where}; the later -f wins the "
                            f"merge — use provides/priority (spec §4) to replace it"
                        )
                    continue
                owner[service] = where
                services.append(service)
    return _Declared(services=services, composes=composes)


def _declared_services(frags: "list[SelectedFragment]", *, report: bool = False) -> "list[str]":
    """Return the service half of :func:`_declared`, for callers that want only it."""
    return _declared(frags, report=report).services


def validated_services(selection: Selection, services: "Sequence[str] | None") -> "set[str] | None":
    """Check a ``services`` narrowing against the whole selection's declarations."""
    if services is None:
        return None
    declared = set(_declared_services(selection.fragments, report=False))
    unknown = sorted(set(services) - declared)
    if unknown:
        raise UseCaseResolutionError(
            f"use-case {selection.use_case!r}: no participating fragment declares "
            f"service(s) {unknown}; declared services: {sorted(declared)}"
        )
    return set(services)


# ---------------------------------------------------------------------------
# Env + files for one host (pure, but the adapter may write its scratch dir)
# ---------------------------------------------------------------------------


def _env_file_pairs(path: Path) -> "dict[str, str]":
    """Parse a caller ``--env-file``: ``K=V`` lines, ``#`` and blanks skipped.

    DELIBERATELY NARROWER THAN DOCKER'S OWN ``--env-file`` READER, and the
    difference is worth knowing before you hit it. Docker additionally accepts
    ``export K=V``, strips a matched pair of surrounding quotes from the value,
    and (in recent versions) trims whitespace around it. This parser does
    none of that: the key is stripped, the value is taken verbatim from the
    first ``=`` to end of line, and a line with no ``=`` is REFUSED rather
    than skipped.

    Verbatim is the conservative choice here because these values do not stay
    in a file otto merely read — they are merged into the mapping otto then
    hands, value for value, to compose through the staged env launcher. A
    parser that quietly unquoted ``K="a b"`` to ``a b`` would change what the
    product's container receives, in a direction the caller never asked for
    and cannot see. If you want a quoted value, quote it where the shell can
    see it, or pass ``--env``.

    Refusing the ``=``-less line rather than skipping it is the same
    reasoning: in docker's reader such a line means "inherit ``K`` from the
    ambient environment", a behavior otto's ``pass_env`` allowlist owns
    explicitly (spec §6 channel 1b). Silently doing neither is the worst of
    the three.
    """
    out: "dict[str, str]" = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep:
            raise UseCaseResolutionError(
                f"env file {path}: line {raw!r} is not a K=V assignment — an env "
                f"file otto merges must be plain assignments, one per line."
            )
        out[key.strip()] = value
    return out


_REDACTED = "<redacted>"
"""What a dry-run preview shows in place of each env launcher value."""


@dataclass
class _Preview:
    """What a dry run shows for one host: the ``up`` it would run and its env launcher."""

    host_id: str
    command: str
    launcher_text: str
    """The launcher with every value replaced by :data:`_REDACTED`; only the keys show."""


@dataclass
class _HostPlan:
    """Everything one host needs, settled before the first device touch."""

    env: "dict[str, str]"
    files: "list[ComposeFileToStage]"
    extra_files: "dict[str, str]"
    launcher_text: str
    """The env launcher rendered from *env*, so a mapping it cannot carry is refused here."""


def _files_fact(units: "list[_ProjectUnit]") -> "dict[str, str]":
    """Return the ``files`` fact: each handle to its committed compose file's local path."""
    return {
        handle: str(_compose_entry(unit.project, handle).path)
        for unit in units
        for handle in unit.handles
    }


@contextmanager
def _adapter_scratch_dir() -> "Generator[str]":
    """Yield a fresh per-render ``scratch_dir``; remove it on exit if still empty.

    An adapter may generate a file here and reference it from the text it
    returns, so a directory an adapter wrote into has to outlive the render.
    One left empty is removed: adapters run only inside the render, so
    nothing writes there after it (#1803).
    """
    scratch_dir = tempfile.mkdtemp(prefix="otto-adapter-")
    try:
        yield scratch_dir
    finally:
        with suppress(OSError):  # not empty: an adapter wrote there
            Path(scratch_dir).rmdir()


def _plan_host(
    *,
    selection: Selection,
    lab: "LabView",
    host_id: str,
    frags: "list[SelectedFragment]",
    compose_project: str,
    use_case: str,
    caller_env: "Mapping[str, str] | None",
    env_files: "Sequence[Path] | None",
) -> _HostPlan:
    """Build one host's env mapping and rendered compose texts (spec §6, §7).

    The adapters run HERE, exactly once per project, and their result feeds both
    halves: ``env`` merges over the fragment static tables, ``files``
    overrides the committed compose texts, ``extra_files`` rides along to
    staging. Splitting the env and the render into two passes would invoke
    each adapter twice — and an adapter is allowed to generate content into
    ``scratch_dir``, so a second call is not free and need not agree with
    the first.

    Merge order, later wins (§6): fragment static (fact refs resolved) +
    ``pass_env`` -> adapter env -> caller ``env_files`` -> caller ``env``.
    """
    units = _units(frags)
    files_fact = _files_fact(units)
    with _adapter_scratch_dir() as scratch_dir:
        facts = build_facts(
            selection,
            lab,
            compose_project=compose_project,
            parent_id=host_id,
            files=files_fact,
            scratch_dir=scratch_dir,
        )

        assembly = assemble_env(frags, facts, pass_env_source=os.environ)
        if assembly.missing_pass_env:
            logger.warning(
                f"[docker] use-case {use_case!r} on {host_id}: pass_env names "
                f"{assembly.missing_pass_env} are not set in this shell; they are "
                f"absent from the deployment's environment"
            )
        env: "dict[str, str]" = dict(assembly.env)

        results: "dict[str, AdapterResult]" = {}
        for unit in units:
            adapter = adapter_for(unit.project.name, use_case)
            if adapter is None:
                continue
            # A per-project view: an adapter may only see the files it is
            # responsible for rendering, never a peer project's (spec §7). Handing
            # over the union would invite a project to render another's compose file
            # and make the merge order decide who won. Each adapter gets its own deep
            # copy, so one adapter cannot change what the next one sees.
            project_facts: dict[str, object] = copy.deepcopy(dict(facts))
            project_facts["files"] = {h: files_fact[h] for h in unit.handles}
            result = adapter(project_facts)
            results[unit.project.name] = result
            env.update(result.env)

        for path in env_files or ():
            env.update(_env_file_pairs(Path(path)))
        env.update(caller_env or {})

        rendered: "list[ComposeFileToStage]" = []
        extra: "dict[str, str]" = {}
        for unit in units:
            result = results.get(unit.project.name)
            for name, text in (result.extra_files if result else {}).items():
                if name in extra and extra[name] != text:
                    logger.warning(
                        f"[docker] two adapters generated different content for "
                        f"extra file {name!r}; {unit.project.name}'s wins. They share one "
                        f"staging dir, so give the sidecars distinct relative names."
                    )
                extra[name] = text
            for handle in unit.handles:
                entry = _compose_entry(unit.project, handle)
                override = result.files.get(handle) if result else None
                text = override if override is not None else entry.path.read_text()
                rendered.append(
                    ComposeFileToStage(handle=handle, text=text, source_dir=entry.path.parent)
                )
        return _HostPlan(
            env=env, files=rendered, extra_files=extra, launcher_text=_launcher_text(env)
        )


def _launcher_text(env: "Mapping[str, str]") -> str:
    """Render the mapping as the staged env launcher: ``exec env 'K=V' … "$@"``.

    Every compose call of a deployment runs as ``sh <launcher> docker compose
    …``, so the mapping reaches compose's process environment the same way on
    ``up``, ``down`` and the rollback, over whatever the parent's own
    environment holds, with nothing set up on the parent. Each ``K=V`` is one
    shell-quoted operand of ``env``, so no value is ever evaluated, and a key
    need not be a shell identifier. ``"$@"`` is the command the builder
    appends. Sorted, so a redeploy that changed nothing stages a
    byte-identical file.

    Raises:
        UseCaseResolutionError: a key ``env`` would read as something other
            than an assignment (empty, containing ``=``, or leading ``-``,
            which ``env`` takes for an option such as ``-i``, wiping the
            environment), or a NUL in a key or value, which no argument can
            carry.
    """
    operands: "list[str]" = []
    for key in sorted(env):
        value = env[key]
        if not key or "=" in key or key.startswith("-") or "\0" in key or "\0" in value:
            raise UseCaseResolutionError(
                f"env entry {key!r} cannot be passed to compose: a key must be "
                f"non-empty, without '=' and not start with '-' (which `env` reads "
                f"as an option), and neither half may contain a NUL"
            )
        operands.append(shlex.quote(f"{key}={value}"))
    return " ".join(["exec", "env", *operands, '"$@"']) + "\n"


def _up_command(
    compose_project: str,
    compose_paths: "Sequence[Path]",
    launcher: Path,
    services: "Sequence[str]",
    *,
    force_recreate: bool = False,
    pull: "str | None" = None,
) -> str:
    """Build the one merged ``up`` command, naming *services* (none names all).

    Compose runs under the staged env launcher (:func:`_launcher_text`), the
    same one the teardown and the rollback run under, so every verb sees the
    deployment's mapping as its process environment.

    *force_recreate* and *pull* are docker's own flags, rendered verbatim: a
    ``--pull`` policy is docker's to judge, so it is quoted for the shell and
    never validated here.
    """
    args = ["up", "-d", "--remove-orphans"]
    if force_recreate:
        args.append("--force-recreate")
    if pull is not None:
        args += ["--pull", pull]
    args += services
    return compose_command(compose_project, *args, files=compose_paths, launcher=launcher)


def _unit_services(unit: _ProjectUnit) -> "set[str]":
    """Return the services one project contributes to a host, from its winning handles."""
    return {
        service
        for handle in unit.handles
        for service in _compose_entry(unit.project, handle).services
    }


def up_names(acting: "ActingHost", services_filter: "set[str] | None") -> "list[str]":
    """Return the service names ``up`` (and its rollback) names on *acting*'s host.

    Empty when the deploy named no services: ``up`` then names none and
    starts what the files declare, which leaves out a service with
    ``profiles:``. Any narrowing, even one naming every declared service,
    names them all, and compose starts a named service whatever its profiles.
    """
    return list(acting.services) if services_filter is not None else []


def _built_units(acting: "ActingHost") -> "list[_ProjectUnit]":
    """Return the projects a building deploy builds on *acting*'s host, in order.

    Only those still contributing a service being started: ``services=["api"]``
    is a request to deploy ``api``, not to build the images of projects whose
    services were all narrowed away. Their compose files still join the
    ``-f`` merge; nothing of theirs runs, so nothing of theirs needs an image.
    """
    return [u for u in _units(acting.fragments) if _unit_services(u) & set(acting.services)]


@dataclass
class ActingHost:
    """One host this call will actually touch, and what it will run there."""

    host_id: str
    fragments: "list[SelectedFragment]"
    services: "list[str]"
    users: "dict[str, str]"
    """Declared per-service access users, merged over this host's composes.

    Merged here rather than at registration so a conflict refuses BEFORE the
    stack is brought up — a container that is already running cannot be
    un-registered into a different identity.
    """


def acting_hosts(
    placed: "dict[str, list[SelectedFragment]]",
    order: "Mapping[str, int]",
    services_filter: "set[str] | None",
    *,
    use_case: str,
    report: bool = False,
) -> "list[ActingHost]":
    """Resolve which hosts this call touches, and each one's service set.

    ONE answer, shared by ``deploy`` and ``deployed``, because they must agree
    on it: ``deployed`` decides whether to tear down from an ownership probe,
    and probing a host ``deploy`` then SKIPS (its services were all narrowed
    away) lets an unrelated stack on that host make ``was_up`` true and
    suppress a teardown that was owed. Same reason ``teardown`` shares
    ``resolve_use_case``: the two halves of a deployment must not disagree about what
    the deployment is.
    """
    acting: "list[ActingHost]" = []
    for host_id, host_frags in placed.items():
        frags = _ordered(host_frags, order)
        declared = _declared(frags, report=report)
        wanted = [s for s in declared.services if services_filter is None or s in services_filter]
        if not wanted:
            if report:
                logger.info(
                    f"[docker] {host_id} declares none of the requested services; "
                    f"skipping it for use-case {use_case!r}"
                )
            continue
        acting.append(
            ActingHost(
                host_id=host_id,
                fragments=frags,
                services=wanted,
                users=merge_declared_users(declared.composes),
            )
        )
    return acting


async def _build_for(units: "list[_ProjectUnit]", parent: UnixHost) -> None:
    """Build every participating project's images, once each, in the given order."""
    for unit in units:
        if not unit.project.docker_settings.images:
            continue
        results = await build_images(project=unit.project, parent=parent)
        for name, built in results.items():
            if not built.is_ok:
                # output, not msg: the captured build output is the diagnosis.
                raise HostCommandError(
                    f"build for image {name!r} of project {unit.project.name!r} failed "
                    f"before the use-case stack came up: {built.result.output}"
                )


# ---------------------------------------------------------------------------
# The verbs
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class UseCaseResolution:
    """What :func:`resolve_use_case` decided, before any device is touched."""

    lab: "LabView"
    selection: Selection
    parent: UnixHost
    """The one host the use-case deploys on (spec §2)."""
    placed: "dict[str, list[SelectedFragment]]"
    """The parent's id to every fragment that won; one key.

    One key is what lets a failed deploy's rollback unregister nothing: on
    one parent, registration is the start's last step and is all or nothing.
    A deploy across several parents would need its rollback to track and
    unregister what the earlier parents registered."""
    order: "dict[str, int]"
    """Project name to its dependency-order position."""


def resolve_use_case(
    use_case: str,
    *,
    parent: "str | None",
    provide: "Mapping[str, str] | None",
) -> UseCaseResolution:
    """Run the pure prefix `deploy`, `teardown` and `deployed` all share.

    Shared so *parent* and ``--provide`` cannot mean one thing on the way up
    and another on the way down: a teardown that resolved differently would
    tear down a project nobody deployed and leave the real one running.
    *parent* ``None`` is the lab's default parent by the one rule (spec §2).

    Raises:
        ~otto.docker.observe.DockerVerbError: *parent* is not a
            docker-capable unix host of the lab, or the rule cannot pick one
            (``field="parent"``).
        ~otto.docker.resolve.UseCaseResolutionError: the selection refused.
    """
    from ..declared import current_ordered_projects, current_projects
    from ..invocation import require_run
    from .observe import docker_parent

    lab = require_run().lab
    host = docker_parent(lab=lab, parent=parent)
    selection = select_fragments(use_case, current_projects(), provide=provide)
    placed = place(selection, host)
    order = {project.name: i for i, project in enumerate(current_ordered_projects())}
    return UseCaseResolution(lab, selection, host, placed, order)


def _ordered(
    frags: "list[SelectedFragment]", order: "Mapping[str, int]"
) -> "list[SelectedFragment]":
    """Sort a host's fragments into project dependency order.

    This IS the ``-f`` order, and the ``-f`` order is what decides which
    fragment's key survives a merge: dependents come later so they override
    their dependencies, never the other way round. A project missing from the
    order map (skipped by bootstrap) sorts last rather than first — it
    depends on nothing that is present.
    """
    return sorted(frags, key=lambda sf: order.get(sf.project.name, len(order)))


@dataclass(frozen=True)
class HostSite:
    """One acting host's docker parent and the compose project the use-case runs under there."""

    parent: UnixHost
    compose_project: str


@dataclass(frozen=True)
class UseCaseSite:
    """Where a use-case runs on one parent: what :func:`use_case_site` decided.

    The acting selection (:attr:`acting`) is computed on first access, once:
    it can refuse a configuration (conflicting declared users), and a verb
    that never needs it (``teardown``) must work on whatever configuration
    is there now.
    """

    use_case: str
    resolution: UseCaseResolution
    project_name: "str | None"
    """The caller's compose project override, or ``None`` to derive it."""
    services_filter: "set[str] | None"
    """The validated services narrowing; ``None`` is every service."""
    report: bool = False
    """Whether computing :attr:`acting` logs what it finds (:func:`acting_hosts`)."""

    @property
    def parent(self) -> UnixHost:
        """The parent the use-case runs on (the resolution's, read when asked)."""
        return self.resolution.parent

    @functools.cached_property
    def acting(self) -> "list[ActingHost]":
        """The hosts the call acts on, each with the services it runs; empty when none is left.

        Raises:
            ValueError: the composes in play declare conflicting users for one service.
        """
        resolution = self.resolution
        return acting_hosts(
            resolution.placed,
            resolution.order,
            self.services_filter,
            use_case=self.use_case,
            report=self.report,
        )

    @property
    def compose_project(self) -> str:
        """The compose project the use-case runs under on :attr:`parent`."""
        return use_case_project_name(self.parent, self.use_case, self.project_name)

    def on(self, host_id: str) -> HostSite:
        """Return the docker parent behind acting host *host_id* and the compose project there."""
        parent = parent_for(self.resolution.lab, host_id)
        return HostSite(parent, use_case_project_name(parent, self.use_case, self.project_name))

    @property
    def services(self) -> "list[str]":
        """Every service the acting hosts run, in their order."""
        return [service for host in self.acting for service in host.services]


def use_case_site(
    use_case: str,
    *,
    parent: "str | None",
    provide: "Mapping[str, str] | None" = None,
    services: "Sequence[str] | None" = None,
    project_name: "str | None" = None,
    report: bool = False,
) -> UseCaseSite:
    """Resolve *use_case* on *parent*: the parent, the compose project, the services.

    The one answer :func:`deploy`, :func:`teardown`, :func:`deployed`,
    :func:`plan_use_case`, the receipt, the observe compose verbs and the
    ``docker_compose`` product kind share, so none of them can name a
    different compose project or service set than the deploy that started
    it. *report* makes the acting selection, when a caller first reads it, log
    what :func:`acting_hosts` logs. PURE.

    Raises:
        ~otto.docker.observe.DockerVerbError: as :func:`resolve_use_case`.
        ~otto.docker.resolve.UseCaseResolutionError: as :func:`resolve_use_case`,
            or a service name nothing declares.
    """
    resolution = resolve_use_case(use_case, parent=parent, provide=provide)
    services_filter = validated_services(resolution.selection, services)
    return UseCaseSite(
        use_case=use_case,
        resolution=resolution,
        project_name=project_name,
        services_filter=services_filter,
        report=report,
    )


@final
@dataclass(frozen=True)
class PlannedTransfer:
    """One thing a deploy would copy to the parent.

    An env file's ``remote`` is the env launcher, because its pairs are merged into it.
    """

    local: "Path | None"
    """The local source, or ``None`` for a file otto generates (the env launcher)."""
    remote: Path
    """Where it lands on the parent."""
    what: str
    """A short description of what it is."""


@final
@dataclass(frozen=True)
class UseCasePlan:
    """What deploying a use-case would do, settled without touching anything."""

    host_id: str
    """The parent the use-case deploys on."""
    transfers: "tuple[PlannedTransfer, ...]"
    """Every build context, compose file, env file and the launcher, in staging order."""
    build: "tuple[str, ...]"
    """One ``docker build`` command per participating image; empty unless asked to build."""
    up: str
    """The ``docker compose … up`` command."""
    down: str
    """The ``docker compose … down`` a teardown runs through the staged files."""
    unchecked: "tuple[str, ...]"
    """What the plan cannot know without running adapters or reading files."""


def plan_use_case(
    use_case: str,
    *,
    parent: str,
    build: bool = False,
    env_files: "Sequence[Path] | None" = None,
) -> UseCasePlan:
    """Plan a :func:`deploy` of *use_case* on *parent* without doing any of it. PURE.

    Reads the run's lab and the declared configuration only: no adapter is
    called, no directory is created, no host is contacted and no file's
    content is read. The commands are built by the same functions
    :func:`deploy` and :func:`teardown` use, so the plan names what they run.
    What only an adapter or a compose file's content could add is listed in
    :attr:`UseCasePlan.unchecked`.

    Raises:
        ~otto.docker.observe.DockerVerbError: as :func:`resolve_use_case`.
        ~otto.docker.resolve.UseCaseResolutionError: as :func:`resolve_use_case`.
        ~otto.host.errors.StagingRefusedError: the parent's login names no
            private staging root
            (:func:`~otto.host.docker_host.parent_staging_root`).
    """
    site = use_case_site(use_case, parent=parent)
    parent_host, proj, acting = site.parent, site.compose_project, site.acting
    root = parent_staging_root(parent_host)
    units = [u for a in acting for u in _units(a.fragments)]

    transfers: "list[PlannedTransfer]" = []
    builds: "list[str]" = []
    if build:
        for unit in [u for a in acting for u in _built_units(a)]:
            # The same call `_build_for` makes through `build_images`.
            for planned in planned_builds(unit.project):
                key, image = planned.key, planned.image
                builds.append(build_command(root, key, image, planned.options))
                if image.is_archive:
                    remote = image_archive_path(root, key, image)
                    what = f"build archive of image {image.name!r}"
                else:
                    remote = image_build_dir(root, key, image.name)
                    what = f"build context of image {image.name!r}"
                transfers.append(PlannedTransfer(image.context, remote, what))

    entries = [
        (handle, _compose_entry(unit.project, handle)) for unit in units for handle in unit.handles
    ]
    compose_paths = use_case_compose_paths_for(root, proj, [h for h, _ in entries])
    launcher = use_case_launcher(root, proj)
    for (handle, entry), remote in zip(entries, compose_paths, strict=True):
        transfers.append(PlannedTransfer(entry.path, remote, f"compose file {handle!r}"))
    for path in env_files or ():
        transfers.append(
            PlannedTransfer(Path(path), launcher, "env file, merged into the launcher")
        )
    transfers.append(PlannedTransfer(None, launcher, "env launcher"))

    unchecked = [
        f"what project '{unit.project.name}'s adapter adds to the env and compose files"
        for unit in units
        if adapter_for(unit.project.name, use_case) is not None
    ]
    unchecked.append("any env_file: sidecar the compose files name (found only by reading them)")
    unchecked.append(
        f"if the staged files are gone from {parent_host.id}, teardown falls back to the "
        f"project label"
    )
    return UseCasePlan(
        host_id=parent_host.id,
        transfers=tuple(transfers),
        build=tuple(builds),
        up=_up_command(proj, compose_paths, launcher, []),
        down=staged_down_command(proj, compose_paths, launcher),
        unchecked=tuple(unchecked),
    )


async def deploy(
    use_case: str,
    *,
    services: "Sequence[str] | None" = None,
    env: "Mapping[str, str] | None" = None,
    env_files: "Sequence[Path] | None" = None,
    parent: "str | None" = None,
    provide: "Mapping[str, str] | None" = None,
    build: bool = False,
    force_recreate: bool = False,
    pull: "str | None" = None,
    project_name: "str | None" = None,
) -> UseCaseStack:
    """Deploy *use_case*: one merged compose stack on its one parent (spec §8).

    Args:
        services: Narrow the deployment to these services. Every name must be
            declared by some participating fragment; each host runs only its
            own intersection, and a host left with none is skipped.
        env: Caller overrides, the last layer of the merge (§6).
        env_files: ``K=V`` files merged under *env* and over the adapters.
        parent: The parent to deploy on, by host id; ``None`` is the lab's
            default parent by the one rule (spec §2).
        provide: ``capability -> project`` overrides for the provider
            competition (§4).
        build: Build each participating project's declared images first (the
            default is docker's: build nothing).
        force_recreate: Pass ``--force-recreate`` to ``docker compose up``.
        pull: ``docker compose up``'s ``--pull`` policy, passed through verbatim.
        project_name: Use this compose project on the parent instead of
            deriving ``<lab>-<usecase>-<suffix>``.

    Returns:
        The :class:`UseCaseStack` describing every registered container.

    Raises:
        ~otto.docker.resolve.UseCaseResolutionError: a configuration refusal
            — unknown use-case, provider tie, or a service name nothing
            declares. Nothing was touched.
        ~otto.docker.observe.DockerVerbError: *parent* is not a docker-capable
            host of the lab, or the rule cannot pick a default parent.
            Nothing was touched.
        ~otto.result.HostCommandError: a build, an ``up`` or the
            container-id resolution failed. Whatever THIS call brought up has
            been torn down again first.
        OSError: an input file cannot be read when the receipt of the
            deploy's inputs is computed. Nothing was touched.
        ~otto.result.CommandNotRunError: this is a dry run. Same reasoning as
            ``compose_up``'s arm, one layer up: the return value is a stack of
            LIVE container hosts and an empty one is a real, different
            outcome. Armed below the pure phases AND below the adapter call
            and the file render -- spec §7 makes both plain-data (an adapter's
            only sanctioned effect is writing its own ``scratch_dir``), and
            running them is what lets the decline carry spec §12's promised
            EXACT compose command rather than a description of one. Still
            above the first build/stage/up, which are the first device
            touches.
    """
    site = use_case_site(
        use_case,
        parent=parent,
        provide=provide,
        services=services,
        project_name=project_name,
        report=True,
    )
    resolution, services_filter = site.resolution, site.services_filter

    # Read once: every host's branch below must agree about which run this is.
    dry = is_dry_run()
    # A live run reports each displacement through this log line; a dry run
    # reports it through the plan its decline carries (`_plan`), which the
    # caller prints. Logging it on a dry run as well showed each one twice.
    if not dry:
        _log_displacements(use_case, resolution.selection)
    stack = UseCaseStack(use_case=use_case, selection=resolution.selection)
    brought_up: "list[StartedStack]" = []
    previews: "list[_Preview]" = []
    # After the displacement lines, as the order of the log has always been.
    acting_list = site.acting
    if build:
        # Every image any host would build is checked before the first build,
        # and under a dry run too: a missing Dockerfile is settled from config.
        for acting in acting_list:
            for unit in _built_units(acting):
                check_project_images(unit.project)
    # Taken before any input is read for planning or staging, so an input
    # that changes during the deploy leaves a receipt that no longer matches
    # the inputs: the stack reads as out of date, the safe direction. A dry
    # run writes none, so it computes none.
    receipt = None if dry else receipt_for(site, build=build, env=env, env_files=env_files)
    # The claims this call holds on its stacks' staging, released once it has ended.
    claims: "list[tuple[UnixHost, str, str]]" = []
    try:
        for acting in acting_list:
            host_id, frags, wanted = acting.host_id, acting.fragments, acting.services
            named = up_names(acting, services_filter)
            where = site.on(host_id)
            parent_host, proj = where.parent, where.compose_project
            # Planned BEFORE the build, so a dry run reaches the render
            # without a build in front of it -- and so a live run discovers a
            # bad adapter or an unreadable compose file in seconds rather than
            # after minutes of image building.
            plan = _plan_host(
                selection=resolution.selection,
                lab=resolution.lab,
                host_id=host_id,
                frags=frags,
                compose_project=proj,
                use_case=use_case,
                caller_env=env,
                env_files=env_files,
            )
            if dry:
                # THE DECLINE'S POSITION: below the adapter + render (plain
                # data, spec §7), above build/stage/up (the first device
                # touches). The paths come from staging's own pure layout
                # functions, under the root the parent's login names, so the
                # previewed `-f` set is the one staging would produce, not a
                # second guess at it. The launcher is shown with its values
                # redacted: a preview is printed and logged, and the mapping
                # can carry secrets.
                root = parent_staging_root(parent_host)
                previews.append(
                    _Preview(
                        parent_host.id,
                        _up_command(
                            proj,
                            use_case_compose_paths(root, proj, plan.files),
                            use_case_launcher(root, proj),
                            named,
                            force_recreate=force_recreate,
                            pull=pull,
                        ),
                        _launcher_text(dict.fromkeys(plan.env, _REDACTED)),
                    )
                )
                continue
            if build:
                # A build is minutes: only the projects still starting a service.
                await _build_for(_built_units(acting), parent_host)
            # Claimed before anything is staged and held until this call has
            # ended, so another start's rollback keeps these files meanwhile.
            # Recorded before the claim is written, so the release below
            # holds its token even when this call is cancelled meanwhile.
            claim = new_claim_token()
            claims.append((parent_host, proj, claim))
            await claim_compose_dir(parent_host, proj, claim)
            staged = await stage_use_case(
                parent_host,
                proj,
                plan.files,
                plan.launcher_text,
                extra_files=plan.extra_files,
                trusted_refs=_trusted_refs(frags, plan.files),
            )
            # `is True`, so an UNKNOWN probe answer counts as "we brought it
            # up" and the rollback below will clean up after us. The opposite
            # default would strand a stack nobody claims.
            was_up = await _stack_already_up(parent_host, proj) is True
            if not was_up:
                brought_up.append(
                    StartedStack(
                        parent_host,
                        proj,
                        [str(p) for p in staged.compose_paths],
                        launcher=str(staged.launcher),
                        services=named,
                        claim=claim,
                    )
                )
            logger.info(f"[docker] deploying {use_case} as {proj} on {parent_host.id}")
            await up_stack(
                parent_host,
                _up_command(
                    proj,
                    staged.compose_paths,
                    staged.launcher,
                    named,
                    force_recreate=force_recreate,
                    pull=pull,
                ),
                project=proj,
            )
            # After `up`, before registration: a failed write takes the
            # rollback below with no host registered, and a deploy that
            # failed earlier wrote no receipt of the inputs it failed on.
            if receipt is not None:  # always, on a live run
                await write_receipt(parent_host, proj, receipt)
            hosts = await register_stack_hosts(
                resolution.lab,
                parent_host,
                compose_project=proj,
                id_project=use_case,
                services=wanted,
                users=acting.users,
            )
            stack.projects[host_id] = proj
            stack.by_host[host_id] = hosts
            stack.hosts.update(hosts)
            stack.env = plan.env
    except BaseException as exc:
        # Only what THIS call brought up, through the one rollback both start
        # paths share. A stack that was already running belongs to someone
        # else and is left alone.
        await roll_back(resolution.lab, brought_up, unwinding=exc)
        raise
    finally:
        # Every start of this call has ended; a rollback has already removed
        # the claims of the stacks it took down, and removing one again is a
        # no-op.
        for claimed_on, claimed_proj, claim in claims:
            await release_compose_claim(claimed_on, claimed_proj, claim)
    if dry:
        raise CommandNotRunError(
            f"deploy({use_case})",
            host=", ".join(sorted(resolution.placed)),
            detail=f"{_plan(resolution.placed, resolution.selection)} {_command_preview(previews)}",
        )
    return stack


def _command_preview(previews: "list[_Preview]") -> str:
    """Render spec §12's exact per-host compose command(s) for a dry run.

    The adapters DID run to produce these (they are plain data, spec §7), and
    the sentence says so: a reader who knows an adapter can write into its own
    ``scratch_dir`` is owed the fact that one may have, and a reader who does
    not is owed the reason this command is exact rather than illustrative.
    The env launcher beside it shows its keys only: every value reads
    ``<redacted>``, since the mapping can carry secrets and the preview is
    printed and logged.
    """
    if not previews:
        return "No host was left with a service to start, so there is no compose command to show."
    commands = " ".join(
        f"On {p.host_id}, with the env launcher `{p.launcher_text.strip()}` (values "
        f"redacted), would run: {p.command}"
        for p in previews
    )
    return (
        f"The adapters ran (plain data; the only thing one may write is its own "
        f"scratch dir), so this is the command itself, not a description of it. "
        f"{commands}"
    )


def _log_displacements(use_case: str, selection: Selection) -> None:
    """Name every fragment the provider competition excluded (spec §4).

    The sentence is :meth:`~otto.docker.resolve.Displacement.describe`'s, which
    explains why it never calls either priority the higher one. This log line
    is the ONE place a live deployment reports a displacement: at the default
    log level it reaches the console and both log files, so the CLI's stack
    report does not echo it. A Python caller of :func:`deploy` sees it only if
    it configured logging; the data is on ``stack.selection.displaced``. A dry
    run does not log it; the plan its decline carries (:func:`_plan`) says it,
    so a dry run that fails before that decline is raised (an adapter or render
    error) names no displacement.
    """
    for d in selection.displaced:
        logger.info(f"[docker] use-case {use_case}: {d.describe()}")


def _plan(placed: "dict[str, list[SelectedFragment]]", selection: Selection) -> str:
    """Render the resolved plan a dry run declines with (spec §12).

    Winners (per host, with their compose handles), displacements, and the
    channel-1 env KEY names -- the SELECTION half of the pipeline, which every
    verb's dry run gets to run. Shared by all three so ``--dry-run docker
    down`` tells you as much as ``up`` does.

    Deliberately does not describe what is absent. ``deploy`` appends the
    exact per-host compose command (:func:`_command_preview`) because it
    reached the render; ``teardown`` renders nothing at all (a full teardown
    is ``-p <proj> down`` with no ``-f``) and ``deployed`` declines above
    ``deploy``. The clause that used to apologize here for a command it could
    not show described the old arm's position, not a property of a dry run.

    The displacement clause is one
    :meth:`~otto.docker.resolve.Displacement.describe` sentence per record.
    """
    per_host = "; ".join(
        f"{host_id} <- "
        + ", ".join(f"{sf.project.name}[{','.join(sf.fragment.composes)}]" for sf in frags)
        for host_id, frags in placed.items()
    )
    keys = sorted({key for frags in placed.values() for sf in frags for key in sf.fragment.env})
    env_note = f" Fragment env keys: {keys}." if keys else ""
    displaced = ". ".join(d.describe() for d in selection.displaced)
    displaced_note = f" Displaced: {displaced}." if displaced else ""
    return (
        f"Resolved plan: {per_host}.{displaced_note}{env_note} No image was built, "
        f"no file was staged and no container was started."
    )


async def teardown(
    use_case: str,
    *,
    services: "Sequence[str] | None" = None,
    parent: "str | None" = None,
    provide: "Mapping[str, str] | None" = None,
    stop_timeout: int = 1,
    project_name: "str | None" = None,
) -> "TeardownReport":
    """Tear *use_case* down and unregister its container hosts (spec §8).

    Full teardown goes through the compose files the last deploy staged on
    the parent, read back rather than re-rendered or re-staged, so it removes
    only the services those files declare: a container another file set
    started under the same project label stays. When the parent holds no
    staged files (its ``/tmp`` was cleared), it falls back to
    ``docker compose -p <proj> down --remove-orphans``, by the project label
    alone, and logs that it did. Partial
    teardown (``services=[...]``) is ``stop`` then ``rm -f`` on just those
    services — stable across compose versions, and it leaves the rest of the
    stack and its network standing.

    *parent* and *provide* are accepted (and resolved) exactly as :func:`deploy`
    resolves them, so the two verbs always agree on which parent and which
    project a deployment lives in.

    Returns:
        ~otto.docker.reports.TeardownReport: the commands run per host;
            ``ok`` is false when any failed. Container hosts are
            unregistered whether the ``down`` succeeded or failed — a stale
            registration is the worse outcome.

    Raises:
        ~otto.docker.resolve.UseCaseResolutionError: a configuration refusal,
            identical to :func:`deploy`'s.
        ~otto.docker.observe.DockerVerbError: the parent refusal, identical
            to :func:`deploy`'s.
        ~otto.result.HostCommandError: the staged files could not be read
            back (see :func:`~otto.docker.staging.staged_use_case`); nothing
            was stopped, so the container hosts stay registered: the
            containers they name are still up. A
            :class:`~otto.host.errors.StagingRefusedError` among them means
            the staging is where another account could have written it
            (:func:`~otto.docker.staging.staged_use_case`); otto runs nothing
            from it and does not fall back to the project label.
        ~otto.result.CommandNotRunError: this is a dry run. Armed here rather
            than inherited, for ``compose_down``'s reason: the second half of
            this verb mutates ``lab.hosts``, which a dry run must leave alone.
    """
    site = use_case_site(
        use_case, parent=parent, provide=provide, services=services, project_name=project_name
    )
    resolution, services_filter = site.resolution, site.services_filter

    if is_dry_run():
        raise CommandNotRunError(
            f"teardown({use_case})",
            host=", ".join(sorted(resolution.placed)),
            detail=f"{_plan(resolution.placed, resolution.selection)} No container was stopped "
            f"and no host was unregistered from the lab.",
        )

    hosts: "dict[str, list[CommandResult]]" = {}
    for host_id, host_frags in resolution.placed.items():
        where = site.on(host_id)
        parent_host, proj = where.parent, where.compose_project
        prefix = f"{parent_host.id}.{use_case.lower()}."
        if services_filter is None:
            # The files the last deploy staged on the parent, read back, never
            # re-rendered or re-staged: only what they declare goes. With none
            # there, the project label is all that is left to go by.
            staged = await staged_use_case(parent_host, proj)
            if staged is None:
                logger.info(
                    f"[docker] no staged compose files for {proj} on {parent_host.id}; "
                    f"tearing it down by its project label, orphans included"
                )
            hosts[host_id] = [
                await compose_down_project(
                    parent_host,
                    proj,
                    lab=resolution.lab,
                    remove_ids_under=prefix,
                    stop_timeout=stop_timeout,
                    files=staged.compose_paths if staged else None,
                    launcher=staged.launcher if staged else None,
                )
            ]
            continue
        declared = _declared_services(_ordered(host_frags, resolution.order), report=False)
        wanted = [s for s in declared if s in services_filter]
        if not wanted:
            continue
        ran: "list[CommandResult]" = []
        for verb, flags in (("stop", ["-t", str(int(stop_timeout))]), ("rm", ["-f"])):
            result = await exec_own(parent_host, compose_command(proj, verb, *flags, *wanted))
            ran.append(result)
            if not result.is_ok:
                logger.error(
                    f"[docker] `{verb}` failed for {proj} on {parent_host.id}: {result.output}"
                )
        await unregister_container_hosts(resolution.lab, prefix, services=wanted)
        hosts[host_id] = ran
    return TeardownReport(hosts=hosts, use_case=use_case)


@asynccontextmanager
async def deployed(
    use_case: str, *, own: bool = False, **kw: "Any"
) -> "AsyncGenerator[UseCaseStack, None]":
    """Context manager wrapping :func:`deploy` / :func:`teardown`.

    Keeps ``composed()``'s sharing contract, generalized to a deployment:
    a stack that was ALREADY up on entry is someone else's (a suite-level
    fixture, a peer instruction) and is left standing on exit. Ownership is
    stack-level and all-or-nothing, per spec §8 — compose keeps no ledger of
    "which containers did I add", and diffing before/after would fake one.

    ``**kw`` is forwarded to both verbs; keys only one of them takes
    (``env``, ``env_files``, ``build``, ``force_recreate``, ``pull`` /
    ``stop_timeout``) are routed to the verb that takes them.

    Raises:
        ~otto.result.HostCommandError: the already-up probe could not
            answer on some host. Read as "not up" it would tear down a peer's
            stack — exactly what this contract promises not to do — so it
            refuses and names ``own=True``.
        ~otto.result.CommandNotRunError: this is a dry run. Its own arm, for
            ``composed()``'s reason: the decline would otherwise come from
            one of two different callees depending on ``own``.
        ~otto.result.HostCommandError: this call's own teardown (the one
            it owes on exit) failed or refused, and the body did not already
            raise — a compensating action never masks the real failure, so a
            body exception always wins and the teardown failure is logged
            instead.
    """
    site = use_case_site(
        use_case,
        parent=kw.get("parent"),
        provide=kw.get("provide"),
        services=kw.get("services"),
        project_name=kw.get("project_name"),
    )
    resolution = site.resolution
    if is_dry_run():
        raise CommandNotRunError(
            f"deployed({use_case})",
            host=", ".join(sorted(resolution.placed)),
            detail=f"{_plan(resolution.placed, resolution.selection)} No stack was brought up, "
            f"so none was torn down either.",
        )

    was_up = False
    if not own:
        # The hosts `deploy` will ACT on, not every host in `placed`: a host
        # whose services were all narrowed away is one this call never
        # touches, and an unrelated stack sitting under the same project name
        # there would otherwise make `was_up` true and suppress a teardown
        # this context manager owed for the hosts it DID deploy to.
        for acting in site.acting:
            where = site.on(acting.host_id)
            parent, proj = where.parent, where.compose_project
            probed = await _stack_already_up(parent, proj)
            if probed is None:
                raise HostCommandError(
                    f"cannot tell whether {proj} was already running on {parent.id}, "
                    f"so deployed({use_case!r}) cannot promise to leave a peer's "
                    f"stack alone; pass own=True to tear down unconditionally"
                )
            was_up = was_up or probed

    deploy_kw = {k: v for k, v in kw.items() if k != "stop_timeout"}
    stack = await deploy(use_case, **deploy_kw)
    body_failed = False
    held: "asyncio.CancelledError | None" = None
    # Imported here, not at module scope — otto.lifecycle is only needed once
    # a stack is up (import-budget guard).
    from ..lifecycle import compensate, held_cancellation

    try:
        yield stack
    except BaseException as exc:
        body_failed = True
        held = held_cancellation(exc)
        raise
    finally:
        if own or not was_up:
            # Teardown is a compensating action: an interrupt landing while it
            # runs must not strand a half-torn deployment (chaos spec). A
            # cancelled body is passed in as held=, as composed() does: the
            # teardown deadline is armed at entry, so an interrupted teardown
            # is bounded alike from both entry points, and the cancellation
            # is the one re-raised. A failing teardown never masks any body
            # error here (it is logged below), so that half of held= is
            # already this site's rule.

            teardown_kw = {
                k: v
                for k, v in kw.items()
                if k in ("services", "parent", "provide", "stop_timeout", "project_name")
            }
            failure: "Exception | None" = None
            message = ""
            try:
                report = await compensate(
                    teardown(use_case, **teardown_kw),
                    what=f"docker use-case teardown {use_case}",
                    held=held,
                )
            except Exception as e:  # noqa: BLE001 — held, then re-raised unless the body failed
                # It refused (the staged files could not be read back) or
                # failed outright.
                failure, message = e, f"teardown of {use_case} failed: {e}"
            else:
                if report is not None and not report.ok:
                    detail = "; ".join(
                        f"{host}: " + " | ".join(f"{r.command}: {r.output}" for r in results)
                        for host, results in report.failed.items()
                    )
                    message = (
                        f"teardown of {use_case} failed on {', '.join(report.failed)}: {detail}"
                    )
                    failure = HostCommandError(message)
            if failure is not None:
                # A compensating action never masks the real failure: a body
                # exception wins, and the teardown's is logged instead.
                if not body_failed:
                    raise failure
                logger.error(f"[docker] {message}")
