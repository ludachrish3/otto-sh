"""Use-case resolution (spec §4-§6): selection, the one parent, env — pure functions.

No device touches anywhere in this module, so everything here runs under
``--dry-run`` and powers ``otto docker use-cases``. Refusals raise
:class:`UseCaseResolutionError` (an :class:`~otto.errors.OttoError` that
keeps ``ValueError`` as its stdlib root): they are configuration errors,
settled before anything is staged or started.
"""

import json
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, TypedDict, cast

from ..config.scope import declared_use_case_names, host_targeted
from ..declared import scope_for_project
from ..errors import OttoError

if TYPE_CHECKING:
    from ..config.project import Project
    from ..config.scope import DockerUseCase
    from ..host.host import BaseHost
    from ..host.unix_host import UnixHost
    from ..lab_view import LabView


class UseCaseResolutionError(OttoError, ValueError):
    """A use-case cannot be resolved from configuration; nothing was touched."""


@dataclass
class SelectedFragment:
    """One participating fragment and the project that declared it."""

    project: "Project"
    fragment: "DockerUseCase"


@dataclass
class Displacement:
    """A provider fragment the competition excluded (spec §4)."""

    capability: str
    loser_project: str
    loser_priority: int
    winner_project: str
    winner_priority: int

    def describe(self) -> str:
        """Return the one sentence every surface uses to report this displacement.

        Names who won, at what priority, and who stands down, and calls NEITHER
        priority the higher one: ``--provide cap=project`` narrows the field to one
        project before ranking, so the winner can legitimately carry a LOWER
        priority than the fragment it displaced, and the loser can be the
        winner's own project (two fragments of one project at different priorities).
        "Lower priority lost" would be false in both cases; this sentence is
        true in all of them. The log line, the CLI reports and the dry-run
        plans each add their own lead-in and never re-word this.
        """
        return (
            f"{self.capability} goes to {self.winner_project} (priority {self.winner_priority}); "
            f"{self.loser_project} (priority {self.loser_priority}) stands down"
        )


@dataclass
class Selection:
    """The competition's outcome for one use-case over the active projects."""

    use_case: str
    fragments: "list[SelectedFragment]"
    displaced: "list[Displacement]" = field(default_factory=list)


def declared_use_cases(projects: "list[Project]") -> "dict[str, list[SelectedFragment]]":
    """Group every declared fragment by use-case name, in projects order.

    The keys are :func:`~otto.config.scope.declared_use_case_names`, in its order.
    """
    out: dict[str, list[SelectedFragment]] = {
        name: [] for name in declared_use_case_names(projects)
    }
    for project in projects:
        for frag in project.docker_settings.use_cases:
            out[frag.name].append(SelectedFragment(project, frag))
    return out


def select_fragments(
    use_case: str,
    projects: "list[Project]",
    *,
    provide: "Mapping[str, str] | None" = None,
) -> Selection:
    """Run the provider competition (spec §4) and return the participants.

    Unconditional fragments always participate. Fragments sharing a
    ``provides`` capability compete: highest priority wins, its composes join,
    every loser is excluded whole. Exact cross-project ties are refused with the
    ``--provide`` knob named; a same-project tie is refused with no knob (fix the
    settings). *provide* maps capability -> project name and must name a candidate.
    """
    declared = declared_use_cases(projects)
    candidates = declared.get(use_case)
    if not candidates:
        known = ", ".join(sorted(declared)) or "<none>"
        raise UseCaseResolutionError(
            f"no active project declares use-case {use_case!r}; declared: {known}"
        )

    provide_map: dict[str, str] = dict(provide) if provide is not None else {}
    unconditional = [sf for sf in candidates if sf.fragment.provides is None]
    by_capability: dict[str, list[SelectedFragment]] = {}
    for sf in candidates:
        if sf.fragment.provides is not None:
            by_capability.setdefault(sf.fragment.provides, []).append(sf)

    unknown_caps = sorted(set(provide_map) - set(by_capability))
    if unknown_caps:
        names = ", ".join(unknown_caps)
        provided = ", ".join(sorted(by_capability)) or "<none>"
        raise UseCaseResolutionError(
            f"--provide names capabilit{'y' if len(unknown_caps) == 1 else 'ies'} "
            f"{names} that no fragment of use-case {use_case!r} provides; "
            f"provided: {provided}"
        )

    winners: list[SelectedFragment] = []
    displaced: list[Displacement] = []
    for capability, contenders in by_capability.items():
        winner = _pick_winner(use_case, capability, contenders, provide_map.get(capability))
        winners.append(winner)
        displaced.extend(
            Displacement(
                capability=capability,
                loser_project=sf.project.name,
                loser_priority=sf.fragment.priority,
                winner_project=winner.project.name,
                winner_priority=winner.fragment.priority,
            )
            for sf in contenders
            if sf is not winner
        )

    # Participation order = declaration order over projects (candidates order),
    # so -f merge order later derives deterministically from project order.
    chosen = set(map(id, unconditional)) | set(map(id, winners))
    fragments = [sf for sf in candidates if id(sf) in chosen]
    return Selection(use_case=use_case, fragments=fragments, displaced=displaced)


def _pick_winner(
    use_case: str,
    capability: str,
    contenders: "list[SelectedFragment]",
    override_project: "str | None",
) -> SelectedFragment:
    """Pick the winning fragment for `capability`, honoring `override_project` if given.

    ``--provide`` picks a PROJECT, not a fragment: it narrows the field to that
    project's own candidates and then applies the same highest-priority rule as
    the unforced path. It cannot resolve a tie *inside* the project it names —
    that is still a same-project config error, just discovered a different way.
    """
    if override_project is None:
        return _highest_priority(use_case, capability, contenders, override_project=None)

    picked = [sf for sf in contenders if sf.project.name == override_project]
    if not picked:
        raise UseCaseResolutionError(
            f"--provide {capability}={override_project}: {override_project!r} is not a "
            f"candidate provider of {capability!r} in use-case {use_case!r}; "
            f"candidates: {sorted(sf.project.name for sf in contenders)}"
        )
    return _highest_priority(use_case, capability, picked, override_project=override_project)


def _highest_priority(
    use_case: str,
    capability: str,
    contenders: "list[SelectedFragment]",
    *,
    override_project: "str | None",
) -> SelectedFragment:
    """Resolve `contenders` to its single top-priority fragment, or refuse a tie.

    `contenders` is either every candidate for `capability` (no override) or
    one project's own fragments for it (`override_project` narrowed the field to
    that project already). Either way, ties at the top priority are a config
    error resolved only by editing settings.
    """
    top = max(sf.fragment.priority for sf in contenders)
    tied = [sf for sf in contenders if sf.fragment.priority == top]
    if len(tied) == 1:
        return tied[0]

    if override_project is not None:
        # `contenders` here is already narrowed to override_project's own
        # fragments, so this tie is always a same-project tie — --provide named
        # a project, it did not (and cannot) pick among that project's own ties.
        raise UseCaseResolutionError(
            f"--provide {capability}={override_project} does not break a tie: project "
            f"{override_project!r} still declares {len(tied)} fragments providing "
            f"{capability!r} at priority {top}; raise one fragment's priority instead."
        )

    tied_projects = sorted(sf.project.name for sf in tied)
    if len(set(tied_projects)) == 1:
        raise UseCaseResolutionError(
            f"use-case {use_case!r}: project {tied_projects[0]!r} declares "
            f"{len(tied)} fragments providing {capability!r} at priority {top} — a "
            f"same project tie has no knob; keep one fragment per capability per project."
        )
    raise UseCaseResolutionError(
        f"use-case {use_case!r}: capability {capability!r} is tied at priority "
        f"{top} between projects {tied_projects}. Raise one fragment's priority, or pass "
        f"--provide {capability}=<project> for this invocation."
    )


def place(selection: Selection, parent: "UnixHost") -> "dict[str, list[SelectedFragment]]":
    """Every selected fragment on *parent* (spec §2): a use-case is one host."""
    return {parent.id: list(selection.fragments)}


_FACT_REF = re.compile(r"\$\{otto:([^}]+)\}")
_OTTO_PREFIX = "${otto:"
_ID_LIST_LIMIT = 20
_FORMS = (
    "the forms are use_case, compose_project, host.<host id>.<path>, "
    "element.<element id>.<path> and parent.<path>"
)


def resolve_fact_refs(env: "Mapping[str, str]", facts: "Mapping[str, object]") -> "dict[str, str]":
    """Substitute each ``${otto:...}`` fact ref once. Non-otto ``${...}`` is untouched.

    The syntax exists ONLY in settings.toml values -- product compose files use
    compose-native interpolation over the product-named variables this
    produces. A value is checked AS WRITTEN: every ``${otto:`` must open a
    complete ``${otto:<path>}`` with a non-empty path and no empty segment,
    or the value is refused rather than shipped verbatim into the product's
    environment. A substituted value is not scanned again, so lab data that
    happens to contain ``${otto:`` passes through.
    """
    out: dict[str, str] = {}
    for key, value in env.items():
        _check_well_formed(key, value)
        out[key] = _FACT_REF.sub(lambda m, k=key: _lookup_fact(m.group(1), facts, key=k), value)
    return out


def _check_well_formed(key: str, value: str) -> None:
    """Refuse *value* when one of its ``${otto:`` markers is not a complete, well-formed ref."""
    complete = {m.start(): m.group(1) for m in _FACT_REF.finditer(value)}
    start = value.find(_OTTO_PREFIX)
    while start != -1:
        path = complete.get(start)
        if path is None or "" in path.split("."):
            raise UseCaseResolutionError(
                f"malformed otto fact ref in {key!r} ({value!r}) — expected "
                f'"${{otto:<path>}}" with a non-empty path, no empty segment and a '
                f"closing brace."
            )
        start = value.find(_OTTO_PREFIX, start + 1)


def _refused(key: str, path: str, says: str) -> UseCaseResolutionError:
    """Return the refusal of reference *path* in env key *key*, saying *says*."""
    return UseCaseResolutionError(f"{key!r}: ${{otto:{path}}}: {says}")


def _id_list(ids: "Iterable[str]") -> str:
    """Return *ids* sorted, at most twenty of them, then a count of the rest."""
    ordered = sorted(ids)
    shown = ", ".join(ordered[:_ID_LIST_LIMIT]) or "<none>"
    rest = len(ordered) - _ID_LIST_LIMIT
    return f"{shown} and {rest} more" if rest > 0 else shown


def _lookup_fact(path: str, facts: "Mapping[str, object]", *, key: str) -> str:
    """Return the text reference *path* (in env key *key*) resolves to over *facts*.

    The five forms are ``use_case``, ``compose_project``,
    ``host.<host id>.<path>``, ``element.<element id>.<path>`` and
    ``parent.<path>``; the first segment picks the form, and the facts mapping
    is never walked generically. The refusals are checked in a fixed order:
    a ``role`` reference, an unknown form, an unknown id, the old ``addr``
    spelling, a denied path, a path that cannot be followed, and a path that
    ends on a table or a list.

    Raises:
        UseCaseResolutionError: The reference cannot be resolved, naming *key*
            and the whole reference.
    """
    from ..host.lab_record import denied, secret_key_in  # function-scope: import-budget

    parts = path.split(".")
    head = parts[0]
    if head == "role":
        raise _refused(
            key,
            path,
            "role facts are gone; use ${otto:parent.<fact>} — a use-case deploys on one parent",
        )
    if parts in (["use_case"], ["compose_project"]):
        return str(facts[head])
    if head == "parent":
        record = cast("Mapping[str, object]", facts["parent"])
        what, field, named = "the parent", parts[1:], "parent"
    elif head in ("host", "element") and len(parts) > 1:
        table = cast("Mapping[str, Mapping[str, object]]", facts[f"{head}s"])
        ident = parts[1]
        if ident not in table:
            raise _refused(
                key, path, f"no {head} {ident!r} in this deployment; {head} ids: {_id_list(table)}"
            )
        record = table[ident]
        what, field, named = f"{head} {ident!r}", parts[2:], f"{head}.{ident}"
    else:
        raise _refused(key, path, f"not a fact reference; {_FORMS}")
    is_host = head != "element"
    if is_host and field == ["addr"]:
        raise _refused(
            key, path, f"'addr' is now 'ip', as the lab file spells it: write ${{otto:{named}.ip}}"
        )
    if field and (denied(field) if is_host else secret_key_in(field)):
        raise _refused(key, path, "credentials and secrets cannot be referenced")
    value = _walk(record, field, key=key, path=path, what=what, host=is_host)
    return _as_text(value, key=key, path=path)


def _keys(table: "Mapping[str, object]") -> str:
    """Return *table*'s keys, sorted, for a refusal."""
    return ", ".join(sorted(map(str, table))) or "<none>"


def _walk(
    record: "Mapping[str, object]",
    field: "list[str]",
    *,
    key: str,
    path: str,
    what: str,
    host: bool,
) -> object:
    """Follow *field* down *record*: the longest matching key at a table, a plain index at a list.

    At a table the longest run of the remaining segments that is a key is
    taken, and a shorter run is not tried again if the rest then fails. The
    record holds no denied path, so the keys a refusal lists never name one.
    """
    node: object = record
    i = 0
    step = ""
    while i < len(field):
        if isinstance(node, Mapping):
            table = cast("Mapping[str, object]", node)
            for j in range(len(field), i, -1):
                candidate = ".".join(field[i:j])
                if candidate in table:
                    node, i, step = table[candidate], j, candidate
                    break
            else:
                hint = (
                    "; only fields the lab entry sets can be referenced" if host and i == 0 else ""
                )
                raise _refused(
                    key, path, f"{what} has no {field[i]!r} there (keys: {_keys(table)}){hint}"
                )
        elif isinstance(node, list):
            segment = field[i]
            plain = (
                segment.isascii() and segment.isdigit() and (segment == "0" or segment[0] != "0")
            )
            if not plain or int(segment) >= len(node):
                raise _refused(
                    key,
                    path,
                    f"{what}: {segment!r} is not an item of the list there (length {len(node)})",
                )
            node, i, step = node[int(segment)], i + 1, segment
        else:
            raise _refused(key, path, f"{what}: {field[i]!r} is beneath a single value")
        if node is None:
            raise _refused(key, path, f"{what}: the value at {step!r} is null")
    if isinstance(node, Mapping):
        raise _refused(
            key,
            path,
            f"{what}: a reference must name a single value; beneath it are the keys "
            + _keys(cast("Mapping[str, object]", node)),
        )
    if isinstance(node, list):
        raise _refused(
            key,
            path,
            f"{what}: a reference must name a single value; beneath it is a list of length "
            f"{len(node)}",
        )
    return node


def _as_text(value: object, *, key: str, path: str) -> str:
    """Return the text a resolved single value is substituted as."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):  # before int: a bool is an int
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise _refused(key, path, f"the value {value!r} is not a finite number")
        return json.dumps(value)
    raise _refused(key, path, f"a reference must name a single value, not {type(value).__name__}")


@dataclass
class EnvAssembly:
    """Channels 1a+1b of the env mapping (spec §6); adapter/caller merge above."""

    env: "dict[str, str]"
    missing_pass_env: "list[str]"


def assemble_env(
    fragments: "list[SelectedFragment]",
    facts: "Mapping[str, object]",
    *,
    pass_env_source: "Mapping[str, str]",
) -> EnvAssembly:
    """Fragment static env (fact refs resolved), then pass_env allowlists."""
    env: dict[str, str] = {}
    missing: list[str] = []
    seen_missing: "set[str]" = set()
    for sf in fragments:
        env.update(resolve_fact_refs(sf.fragment.env, facts))
    for sf in fragments:
        for name in sf.fragment.pass_env:
            if name in pass_env_source:
                env[name] = pass_env_source[name]
            elif name not in seen_missing:
                seen_missing.add(name)
                missing.append(name)
    return EnvAssembly(env=env, missing_pass_env=missing)


class Facts(TypedDict):
    """The plain-data facts mapping handed to adapters and fact refs.

    ``hosts`` maps each host id in the namespace to its lab record
    (``otto.host.lab_record.host_record``), ``elements`` maps the id in host
    ids of each of their elements to that element's fields, and ``parent`` is
    the parent's entry in ``hosts``.
    """

    use_case: str
    compose_project: str
    parent: "dict[str, Any]"
    hosts: "dict[str, dict[str, Any]]"
    elements: "dict[str, dict[str, Any]]"
    files: "dict[str, str]"
    scratch_dir: str


def build_facts(
    selection: Selection,
    lab: "LabView",
    *,
    compose_project: str,
    parent_id: str,
    files: "dict[str, str]",
    scratch_dir: str,
) -> Facts:
    """Build the plain-data facts dict handed to adapters and fact refs.

    A host is in it when it is a lab host (it has a lab record) that a
    participating project's scope targets; the parent always is. A parent
    that is not in the lab is a configuration error refused here (pure,
    before anything is staged) rather than silently guessed at.
    """
    from ..host.lab_record import element_record, host_record  # function-scope: import-budget
    from ..lab_view import whole_lab

    # The whole lab: the participating projects' declarations narrow it below.
    whole = whole_lab(lab)
    # A lab's hosts are BaseHost instances; host_record answers None for any
    # that is not a lab host (the local host, a container).
    lab_hosts = cast("Mapping[str, BaseHost]", whole.hosts)
    parent = lab_hosts.get(parent_id)
    parent_record = None if parent is None else host_record(parent)
    if parent is None or parent_record is None:
        raise UseCaseResolutionError(
            f"use-case {selection.use_case!r}: parent_id names host {parent_id!r}, "
            f"which is not in the active lab as a lab host (the built-in local host and "
            f"container hosts are not): there is no lab entry for its facts to read."
        )

    # Union of the participating projects' scoped universes: a fact dict serves
    # every participating project at once, so no single project's scope can narrow
    # it alone.
    #
    # Deliberately NOT filtered by `docker_capable`, unlike the parent rule.
    # The parent rule asks "where can this stack RUN"; these facts answer "what
    # may a deployed service be told about", and the answer includes hosts that
    # will never run a container — the bench DUT a container is meant to talk
    # to is the motivating case. A host outside every participating project's
    # universe is not this deployment's business; the parent always is.
    project_names = {sf.project.name for sf in selection.fragments}
    scopes = [scope_for_project(name) for name in project_names]
    hosts: "dict[str, dict[str, Any]]" = {}
    members: "list[BaseHost]" = []
    for hid, h in lab_hosts.items():
        if hid == parent_id:
            record = parent_record
        elif any(host_targeted(scope, h) for scope in scopes):
            record = host_record(h)
        else:
            record = None
        if record is not None:
            hosts[hid] = record
            members.append(h)
    elements = {h.element.slug: element_record(h.element) for h in members if h.element is not None}
    return {
        "use_case": selection.use_case,
        "compose_project": compose_project,
        "parent": hosts[parent_id],
        "hosts": hosts,
        "elements": elements,
        "files": dict(files),
        "scratch_dir": scratch_dir,
    }
