"""The tier-P (pre-lab) scope rule, in one stdlib-only leaf.

Which projects are in scope before a lab is built depends on three things
the completion shim and the full CLI both know early: the ``-I``/``-E``
switches, the ``-l`` lab selection, and each project's declared
``lab_patterns``. This module is the ONE home of that rule: name
normalisation, ``-I``/``-E`` splitting, lab-pattern admission, the pre-lab
verdict, the required-dependency closure, and the metadata validators the
cache and the shim read through. Every other module delegates here.

It imports only :mod:`re` and :mod:`typing` at runtime, because the
completion shim reaches it on every TAB and must not pay for anything
heavier (``collections.abc`` appears only under ``TYPE_CHECKING``, for
annotations). It imports no ``otto`` module and uses no dataclass.
"""

import re
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, TypeGuard

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

ScopeRecord = dict[str, Any]
"""One project's scope metadata, as the completion cache stores it.

Keys: ``name`` (raw, str), ``root`` (str), ``lab_patterns`` (``None`` =
undeclared, ``[]`` = applies to no lab, else regex source strings) and
``requires`` (raw names of satisfied required dependencies).
"""

ADMIT_WALK = "walk"
"""The admission kind for a walked row, which is in when one of its owners is kept."""

ADMIT_OWNER = "owner"
"""The admission kind for an owner reference, where a kept project's required owners count too."""

WHOLE_UNIVERSE_KEY = "_otto_whole_universe"
"""``ctx.meta`` key: a context marked ``True`` offers every project's entries.

The completion-cache writer's synthetic contexts carry it
(``otto.config.completion_tree``), because the writer records every project
and entry whatever selection the refreshing command had. A reader that
filters what a context offers answers ``OfferScope(None, None)`` for a marked
one. Here, below both, so the writer and the CLI's readers name one key.
"""

_NORMALIZE_RE = re.compile(r"[-_.]+")


def normalize(name: str) -> str:
    """PEP-503-style normalization: lowercase, collapse ``[-_.]+`` runs to ``-``."""
    return _NORMALIZE_RE.sub("-", name.lower())


def split_project_list(values: "Iterable[str]") -> list[str]:
    """Split each ``-I``/``-E`` value on commas, strip it, drop empties, normalise.

    Stripping happens BEFORE normalisation: :func:`normalize` leaves
    whitespace intact, so an unstripped segment would name no project.
    """
    return [
        normalize(stripped)
        for item in values
        for part in item.split(",")
        if (stripped := part.strip())
    ]


def admits_lab(patterns: "Sequence[re.Pattern[str]] | None", lab: str) -> bool:
    """Report whether a project declaring *patterns* applies to *lab*.

    ``None`` (undeclared) applies everywhere; ``[]`` applies to no lab;
    otherwise any pattern must fullmatch.
    """
    if patterns is None:
        return True
    return any(p.fullmatch(lab) for p in patterns)


PreLabReason = Literal["excluded", "out_of_scope"]
"""The reason a project is inactive before the lab is built (switched off, or outside the labs)."""


def pre_lab_reason(
    name: str,
    patterns: "Sequence[re.Pattern[str]] | None",
    *,
    labs: "Sequence[str] | None",
    include: "Iterable[str]",
    exclude: "Iterable[str]",
) -> PreLabReason | None:
    """Say why the project *name* is inactive before the lab is built, else ``None``.

    The switches are compared normalised, an ``exclude`` beats an ``include``,
    and the lab axis (*labs*, the ``-l`` selection split into component names;
    empty or ``None`` is no lab axis) judges a project no ``include`` forces on.
    """
    norm = normalize(name)
    if norm in {normalize(n) for n in exclude}:
        return "excluded"
    if (
        labs
        and norm not in {normalize(n) for n in include}
        and not any(admits_lab(patterns, lab) for lab in labs)
    ):
        return "out_of_scope"
    return None


def required_by(
    kept: "Sequence[str]", edges: "Mapping[str, Sequence[str]]"
) -> dict[str, list[str]]:
    """Map each name reached through required edges from *kept* to its requirers.

    Names are normalised. *edges* maps a name to the names it requires; the
    walk is transitive and visits a name at most once per root, so a required
    cycle terminates. Requirers are listed in *kept*'s order.
    """
    requirers: dict[str, list[str]] = {}
    for root in kept:
        reached: set[str] = set()
        stack = [root]
        while stack:
            for dep in edges.get(stack.pop(), ()):
                if dep not in reached:
                    reached.add(dep)
                    stack.append(dep)
        for name in reached:
            requirers.setdefault(name, []).append(root)
    return requirers


class OfferScope(NamedTuple):
    """What a TAB offers: the kept projects and the visible ones, both normalised.

    ``None`` for either means no filter on that axis. A ``typing.NamedTuple``,
    so it compares, hashes and prints by its two sets with nothing written here.
    """

    kept: "frozenset[str] | None"
    """The normalised names of the projects that take part."""

    visible: "frozenset[str] | None"
    """``kept`` plus what those projects require, transitively."""


def declares_scope(records: "Iterable[ScopeRecord]") -> bool:
    """Report whether any of *records* declares ``lab_patterns`` (``[]`` included).

    Only such a project can a lab selection drop: an undeclared one admits
    every lab (:func:`admits_lab`).
    """
    return any(record["lab_patterns"] is not None for record in records)


def can_drop(
    *, labs: "Sequence[str] | None", exclude: "Sequence[str]", declared: "Callable[[], bool]"
) -> bool:
    """Report whether a selection can drop a project before the lab: THE answer.

    An ``-E`` name drops its project. A lab selection drops only a project
    that declares ``lab_patterns``, so it can drop one only when *declared*
    (:func:`declares_scope` over the records) says some project does.
    *declared* is asked only when it decides (a lab selected, no ``-E``), so
    a reader with no selection gathers no record. ``-I`` alone drops nothing:
    it only forces a project on against the lab axis. When nothing can be
    dropped :func:`offer_scope` filters nothing.
    """
    return bool(exclude) or (bool(labs) and declared())


def offer_scope(
    records: "Sequence[ScopeRecord]",
    *,
    labs: "Sequence[str] | None",
    include: "Iterable[str]",
    exclude: "Iterable[str]",
) -> OfferScope:
    """Compute the :class:`OfferScope` of *records* under the switches.

    ``kept`` holds the projects :func:`pre_lab_reason` leaves active;
    ``visible`` adds what they require, transitively. When nothing can drop a
    project (:func:`can_drop`) there is no filter: ``OfferScope(None, None)``.
    """
    include = list(include)
    exclude = list(exclude)
    if not can_drop(labs=labs, exclude=exclude, declared=lambda: declares_scope(records)):
        return OfferScope(None, None)
    kept: list[str] = []
    for record in records:
        patterns = record["lab_patterns"]
        compiled = None if patterns is None else [re.compile(p) for p in patterns]
        reason = pre_lab_reason(
            record["name"], compiled, labs=labs, include=include, exclude=exclude
        )
        if reason is None:
            kept.append(record["name"])
    return kept_scope(kept, ((r["name"], r["requires"]) for r in records))


def normalised_edges(edges: "Iterable[tuple[str, Iterable[str]]]") -> dict[str, list[str]]:
    """Normalise both ends of raw required *edges*, ``(name, required names)`` pairs.

    Two names that normalise alike are one project, so their edges merge.
    """
    out: dict[str, list[str]] = {}
    for name, requires in edges:
        out.setdefault(normalize(name), []).extend(normalize(r) for r in requires)
    return out


def kept_scope(kept: "Iterable[str]", edges: "Iterable[tuple[str, Iterable[str]]]") -> OfferScope:
    """Return the :class:`OfferScope` of the projects *kept* under the raw required *edges*.

    Both are raw names. ``kept`` is them normalised; ``visible`` adds what
    they require, transitively (:func:`required_by`). The one closure
    :func:`offer_scope` (from records) and ``otto.config.scope.offer_scope_from``
    (from a participation verdict) share.
    """
    roots = list(dict.fromkeys(normalize(name) for name in kept))
    kept_set = frozenset(roots)
    return OfferScope(kept_set, kept_set | frozenset(required_by(roots, normalised_edges(edges))))


def known_names(names: "Iterable[str]") -> "frozenset[str]":
    """Return every project's name in *names*, normalised: :func:`admitted`'s *known*."""
    return frozenset(normalize(name) for name in names)


def kept_roots(records: "Iterable[ScopeRecord]", kept: "frozenset[str]") -> list[str]:
    """Return the ``root`` of each of *records* whose project is in *kept*, in record order.

    The roots a test-name TAB reads tables of when only *kept* (normalised
    names, an :class:`OfferScope`'s ``kept``) take part.
    """
    return [record["root"] for record in records if normalize(record["name"]) in kept]


def admitted(
    owners: "Iterable[str | None]",
    scope: OfferScope,
    *,
    kind: str,
    known: "frozenset[str] | None" = None,
) -> bool:
    """Report whether a row owned by *owners* is offered under *scope*.

    No owner, or a ``None`` owner (ownerless), is always admitted, as is
    everything under an unfiltered scope. ``ADMIT_WALK`` asks for a kept owner;
    ``ADMIT_OWNER`` asks for a visible one (a kept project's required owners
    count), and also admits an owner no record names (absent from *known*, as
    ``owner_refusal`` admits an owner absent from ``dropped``).

    Raises:
        ValueError: *kind* is neither kind, or is ``ADMIT_OWNER`` and *known* is
            ``None`` (the answer for an unknown owner would silently invert).
    """
    if kind not in (ADMIT_WALK, ADMIT_OWNER):
        msg = f"unknown admission kind {kind!r}"
        raise ValueError(msg)
    if kind == ADMIT_OWNER and known is None:
        msg = "ADMIT_OWNER needs the known project names"
        raise ValueError(msg)
    allowed = scope.kept if kind == ADMIT_WALK else scope.visible
    names = list(owners)
    named = [o for o in names if o is not None]
    if allowed is None or not names or len(named) < len(names):
        return True
    for owner in named:
        norm = normalize(owner)
        if norm in allowed:
            return True
        if known is not None and kind == ADMIT_OWNER and norm not in known:
            return True
    return False


def offered_labs(
    records: "Sequence[ScopeRecord]", labs_by_project: "Mapping[str, Sequence[str]]"
) -> list[str]:
    """Return the labs a TAB on ``-l`` offers with no ``-I`` name, sorted.

    Every known lab while any project is undeclared (``lab_patterns`` is
    ``None``): such a project takes part under any lab (:func:`admits_lab`),
    so every lab is one the line accepts. Otherwise, every known lab some
    project's patterns fullmatch. Once an ``-I`` name is given, every known
    lab is offered too (:func:`lab_universe_offered`).
    """
    universe = {lab for labs in labs_by_project.values() for lab in labs}
    if any(r["lab_patterns"] is None for r in records):
        return sorted(universe)
    compiled = [[re.compile(p) for p in r["lab_patterns"]] for r in records]
    return sorted(lab for lab in universe if any(admits_lab(c, lab) for c in compiled))


def lab_universe_offered(include: "Iterable[str]") -> bool:
    """Report whether ``-l <TAB>`` offers every lab rather than :func:`offered_labs`' answer.

    True once the ``-I`` values *include* name a project (:func:`split_project_list`):
    an included project takes part under any lab (:func:`pre_lab_reason`), so
    every lab the sources name is one the line accepts. ``-E`` and the lab
    selection play no part.
    """
    return bool(split_project_list(include))


def _is_name_list(obj: object) -> bool:
    return isinstance(obj, list) and all(x is None or isinstance(x, str) for x in obj)


def _compiles(pattern: str) -> bool:
    try:
        re.compile(pattern)
    except re.error:
        return False
    return True


def valid_records(obj: object) -> bool:
    """Report whether *obj* is a list of usable :data:`ScopeRecord` (every pattern compiles)."""
    if not isinstance(obj, list):
        return False
    for record in obj:
        if not isinstance(record, dict):
            return False
        if not isinstance(record.get("name"), str) or not isinstance(record.get("root"), str):
            return False
        patterns = record.get("lab_patterns", ...)
        if patterns is not None and not (
            valid_str_list(patterns) and all(map(_compiles, patterns))
        ):
            return False
        if not valid_str_list(record.get("requires")):
            return False
    return True


def valid_str_list(obj: object) -> TypeGuard[list[str]]:
    """Report whether *obj* is a list of str, element by element: THE check of a name list.

    A lab or marker list, a record's patterns and requires, a test table's
    strings, the live collect child's printed names: every non-shim reader
    asks this one (the shim keeps a pinned mirror).
    """
    return isinstance(obj, list) and all(isinstance(x, str) for x in obj)


def valid_owner_map(obj: object, *, nested: bool = False) -> bool:
    """Report whether *obj* maps names to owner lists, one level deeper when *nested*."""
    if not isinstance(obj, dict):
        return False
    for value in obj.values():
        if nested:
            if not isinstance(value, dict) or not all(_is_name_list(v) for v in value.values()):
                return False
        elif not _is_name_list(value):
            return False
    return True


OWNED_PAYLOAD_KEYS: "tuple[str, ...]" = (
    "docker_use_cases",
    "docker_images",
    "docker_services_by_use_case",
    "active_projects",
    "inventory_names",
    "hosts",
)
"""The ``names`` payload keys whose values projects own, in the order the cache writes them.

The keys of the cache's ``owners``, every one of them (:func:`valid_owners`);
a TAB filters these payloads' values by the run's projects, and no other.
``otto.config.completion_cache.PAYLOAD_OWNERS`` holds each one's attributed
enumeration, pinned to this tuple by a test.
"""

NESTED_OWNER_KEYS: "frozenset[str]" = frozenset({"docker_services_by_use_case"})
"""The :data:`OWNED_PAYLOAD_KEYS` whose owner map is nested one level (by use-case)."""


def valid_owners(obj: object) -> TypeGuard[dict[str, Any]]:
    """Report whether *obj* is a usable ``owners`` value: an owner map for every owned key.

    Exactly the :data:`OWNED_PAYLOAD_KEYS`, none missing and none other, each
    passing :func:`valid_owner_map` (nested for a :data:`NESTED_OWNER_KEYS`
    key). A map missing a key is refused, not read as owning nothing there:
    its readers could not tell an unowned value from an unrecorded one.
    """
    if not isinstance(obj, dict) or set(obj) != set(OWNED_PAYLOAD_KEYS):
        return False
    return all(valid_owner_map(obj[key], nested=key in NESTED_OWNER_KEYS) for key in obj)


def valid_entry_scope(obj: "Mapping[str, object]") -> bool:
    """Report whether a row's or node's optional scope fields are usable.

    ``admission`` is one of the two kinds, ``owners`` a list of str/``None``,
    and ``scoped`` a bool.
    """
    if "admission" in obj and obj["admission"] not in (ADMIT_WALK, ADMIT_OWNER):
        return False
    if "owners" in obj and not _is_name_list(obj["owners"]):
        return False
    return not ("scoped" in obj and not isinstance(obj["scoped"], bool))
