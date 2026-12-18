"""
Declared-entry core: settings-declared strategies bound to code-registered kinds.

The seam-neutral half of the declared products/tools design
(spec 2026-09-01): a ``[[products]]`` / ``[[dev_tools]]`` table in
``.otto/settings.toml`` selects hosts with a typed **match table** and binds
behavior by naming a **kind** registered in code. This module owns the entry
schema, the one matcher, and the per-seam registry type; each seam
(:mod:`otto.host.product`, :mod:`otto.host.dev_tool`) contributes only a
registry instance, a ``register_<seam>_kind`` wrapper, and an apply loop.
Future declarative seams adopt the identical convention by doing the same.

This module also holds the **composed state** (spec 2026-10-11
placement-and-phases §3.5, §3.9): what the composition root,
:mod:`otto.bootstrap`, composed, a :class:`BootstrapResult`, published where
the layers below the root can read it. The root publishes its in-progress
result before its projects' init modules run and its complete result when it
finishes, and withdraws both when it fails or is invalidated. When it is
imported, it installs the **initiator**, the one way a reader down here
starts composition. :func:`compose` is the one read that starts it: the
complete result, else the in-progress one, else the initiator's. The project
accessors (:func:`get_projects`, :func:`get_ordered_projects`, and
:func:`current_projects`, :func:`current_ordered_projects` and
:func:`unscoped_projects`, which read the active run first) and
:func:`scope_for_project` read through it.
:func:`is_bootstrapped` and :func:`declared_for_host` read the published
results only and never start composition. This module never imports
:mod:`otto.bootstrap`: the root writes here, and nothing here reaches up to
it. The root re-exports four of them (:class:`BootstrapResult`,
:func:`get_projects`, :func:`get_ordered_projects` and :func:`is_bootstrapped`),
each the same object.

Deliberately import-light: :mod:`otto.registry` at module scope, and
``packaging``, ``otto.invocation`` and :mod:`otto.config.scope` only
inside the functions that use them, because the host seam modules import
this one and construct their registries at import.
"""

import logging
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Generic, Literal, NamedTuple, TypeVar, cast

from typing_extensions import final

from .registry import Ref, Registry, resolved

if TYPE_CHECKING:
    from .config.project import Project
    from .config.scope import BootstrapError, BootstrapWarning, ProjectScopeConfig
    from .host.host import Host
    from .models.settings import OttoEnvSettings

logger = logging.getLogger(__name__)

T = TypeVar("T")
"""Type variable for instances built by a :class:`KindBuilder`."""

MatchLeaf = bool | int | float | str
"""One TOML scalar in a match table; strings carry the regex/specifier split."""

MatchValue = MatchLeaf | list[MatchLeaf]
"""One match-table value — a single leaf, or a list meaning any-of."""

MATCH_KEYS = frozenset(
    {
        "id",
        "name",
        "element.name",
        "element.id",
        "os_type",
        "os_name",
        "os_version",
        "hw_version",
        "sw_version",
        "ip",
        "board",
        "slot",
        "site",
        "rack",
        "shelf",
        "is_virtual",
        "docker_capable",
        "filesystem",
        "loader",
        "source_lab",
    }
)
"""Host attribute paths a match table may name directly.

A key IS the path on the host (``element.id`` reads ``host.element.id``),
except the two object-valued keys, ``filesystem`` and ``loader``, which read
the name the object is registered under. Everything else is reached as a
dotted ``metadata.`` / ``element.metadata.`` path; an unlisted key is a
settings error, never a silent no-match.

A key is added here by decision, never by default. A unit test,
``tests/unit/test_match_key_guards.py``, fails on a host or element spec
field that is neither here nor in its not-matchable set."""

_OBJECT_KEY_PATHS = {"filesystem": "filesystem.type_name", "loader": "loader.type_name"}
"""Match keys whose host attribute is an object, each with the path that reads
the name it is registered under. A match table names these the way a lab file
does (``filesystem = "littlefs"``), so the walk reads ``type_name`` instead of
the object."""

_SPECIFIER_PREFIXES = (">=", "<=", "==", "~=", "!=", ">", "<")
_METADATA_ROOTS = ("metadata", "element.metadata")

_RETIRED_KEYS = {"element": "element.name", "element_id": "element.id"}
"""Pre-2026-09-05 spellings, refused with the path that replaced them. The
retired ``element_metadata.<key>`` root is handled in :func:`_reject_key`."""


@final
@dataclass(frozen=True)
class DeclaredEntry:
    """One parsed ``[[products]]``/``[[dev_tools]]`` table, in runtime form."""

    name: str
    """Logical identity — the ``Product.name``/``DevTool.name`` role."""

    kind: str | None
    """Key into the seam's kind registry; ``None`` when :attr:`cls` names the class."""

    seam: str
    """The list this entry belongs to (``"products"``/``"dev_tools"``), whichever source
    declared it: the check that refuses :attr:`install_order` on any seam but
    ``"products"``, and the TOML origin's wording (:func:`toml_origin`)."""

    owner: str | None
    """Declaring project's name; stamped onto built instances whose own owner is None."""

    base_dir: Path
    """The declaring project's root — what kind factories anchor local paths against
    (:func:`otto.utils.anchor_path`); remote paths stay in the host's domain."""

    match: dict[str, MatchValue] = field(default_factory=dict)
    """Typed match table; empty admits every host the project targets."""

    params: dict[str, Any] = field(default_factory=dict)
    """Every non-reserved TOML key, verbatim — the kind's to validate."""

    cls: str | None = None
    """``class = "package.module:ClassName"`` — a subclass of one of the seam's kind
    classes (:class:`~otto.host.product.ShellProduct`, ...), which the registry's class
    factory builds; exactly one of :attr:`kind`/:attr:`cls` is set."""

    variant: str | None = None
    """``variant = "debug" | "field"``: the run variant this entry is for; ``None`` is any run."""

    install_order: int | None = None
    """``install_order = <int>`` (products only): the install wave; ``None`` keeps the built
    product's own :attr:`~otto.host.product.Product.install_order`. See
    :ref:`install-order-key`."""

    origin: str = field(default="", compare=False)
    """Where the entry was written. ``"[[products]]"`` / ``"[[dev_tools]]"`` for the TOML
    array, ``"<file relative to the project root>[<index>]"`` for a list file. Error
    wording only — read it through :func:`entry_origin`."""

    @property
    def kind_label(self) -> str:
        """Return the kind name, or the ``class =`` path, as the entry's printed kind."""
        return self.kind if self.kind is not None else (self.cls or "")


def toml_origin(seam: str) -> str:
    """Return the origin of an entry written in ``settings.toml``: its array's name."""
    return f"[[{seam}]]"


def entry_origin(entry: DeclaredEntry) -> str:
    """Return where *entry* was written: the one spelling every error site names it by."""
    return entry.origin or toml_origin(entry.seam)


def install_dir_is_set(value: object) -> bool:
    """Whether an ``install_dir`` *value* is set: an empty one (or none) is unset.

    The one answer for the entry's raw param, the kinds' parse
    (:func:`~otto.host.shell_kind.install_dir_param`) and the listing's cell.
    """
    return bool(value)


def _is_metadata_path(key: str) -> bool:
    """Report whether *key* is a dotted ``metadata.``/``element.metadata.`` path."""
    return any(key.startswith(root + ".") and len(key) > len(root) + 1 for root in _METADATA_ROOTS)


def _reject_key(key: str) -> None:
    """Raise the settings error for an unrecognized match key.

    A retired spelling (``element``, ``element_id``, ``element_metadata.<k>``)
    names its replacement; anything else lists :data:`MATCH_KEYS` and the
    dotted escape hatch.
    """
    root, _, rest = key.partition(".")
    replacement: str | None = None
    if key in _RETIRED_KEYS:
        replacement = _RETIRED_KEYS[key]
    elif root == "element_metadata" and rest:
        replacement = f"element.metadata.{rest}"
    if replacement is not None:
        raise ValueError(
            f"match key {key!r} is now spelled {replacement!r} — a key is the host attribute path"
        )
    raise ValueError(
        f"unknown match key {key!r}; valid keys: {sorted(MATCH_KEYS)}, "
        f"or a dotted 'metadata.<key>' / 'element.metadata.<key>' path"
    )


def validate_match_table(match: dict[str, MatchValue]) -> None:
    """Reject a malformed match table (unknown key, bad regex, bad specifier).

    The parse-time half of matching: everything about a match table is static,
    so it is judged once at settings parse — a typo'd key or an uncompilable
    pattern is a settings error at bootstrap, never a fleet walk that silently
    matches nothing later (the :class:`~otto.config.scope.ProjectScopeConfig`
    rule). :func:`host_matches` may then assume a valid table.

    Raises:
        ValueError: Naming the offending key or pattern; for an unknown key
            the message lists :data:`MATCH_KEYS` and the dotted
            ``metadata.``/``element.metadata.`` escape hatch; a retired
            spelling names its replacement instead.
    """
    for key, value in match.items():
        if key not in MATCH_KEYS and not _is_metadata_path(key):
            _reject_key(key)
        leaves = value if isinstance(value, list) else [value]
        for leaf in leaves:
            if not isinstance(leaf, str):
                continue
            if leaf.startswith(_SPECIFIER_PREFIXES):
                from packaging.specifiers import InvalidSpecifier, SpecifierSet

                try:
                    SpecifierSet(leaf)
                except InvalidSpecifier:
                    raise ValueError(
                        f"match key {key!r}: {leaf!r} is not a valid version specifier"
                    ) from None
            else:
                try:
                    re.compile(leaf)
                except re.error as e:
                    raise ValueError(
                        f"match key {key!r}: {leaf!r} is not a valid regex: {e}"
                    ) from None


_warned_versions: set[tuple[str, str, str]] = set()
"""(host id, key, pattern) triples already warned about — see :func:`host_matches`.
Grows monotonically per process; this is accepted (triples are tiny)."""


def _resolve_key(host: Any, key: str) -> Any:
    """Walk *key* as a path from *host*: attributes, then dict keys, None when absent.

    A key IS the host attribute path (spec 2026-09-05 §8.1), so
    ``element.metadata.rev`` and ``element.name`` share this one walk. The
    keys of ``_OBJECT_KEY_PATHS`` walk the path named there. An
    unvalidated table (library use skipping the settings boundary) gets the
    same loud complaint the boundary would have raised, before any attribute
    is read.

    Beneath a metadata root (``metadata.``/``element.metadata.``) every
    remaining segment is a DICT KEY ONLY — never a further attribute lookup.
    Metadata is opaque user data, not an object graph: without this, a
    numeric leaf's ``.denominator`` or a string leaf's ``.__class__`` would
    resolve through Python's own attributes instead of reporting "no value".
    """
    if key not in MATCH_KEYS and not _is_metadata_path(key):
        _reject_key(key)
    root = next((r for r in _METADATA_ROOTS if key.startswith(r + ".")), None)
    prefix = root.split(".") if root else _OBJECT_KEY_PATHS.get(key, key).split(".")
    value: Any = host
    for part in prefix:
        value = getattr(value, part, None)
        if value is None:
            return None
    if root is None:
        return value
    for part in key[len(root) + 1 :].split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def _leaf_matches(leaf: MatchLeaf, value: Any, *, host: Any, key: str) -> bool:
    if isinstance(leaf, str):
        if leaf.startswith(_SPECIFIER_PREFIXES):
            # Parse the HOST value ourselves and warn on failure: packaging >=26
            # makes SpecifierSet.contains() return False on an unparseable
            # version instead of raising, so relying on it would be silent on
            # new packaging and a crash on old. One warning per (host, key,
            # pattern) — this runs per ingest, per entry.
            from packaging.specifiers import SpecifierSet
            from packaging.version import InvalidVersion, Version

            try:
                version = Version(str(value))
            except InvalidVersion:
                token = (str(getattr(host, "id", "?")), key, leaf)
                if token not in _warned_versions:
                    _warned_versions.add(token)
                    logger.warning(
                        "match key %r: host %s value %r is not a parseable "
                        "version; treating as no-match",
                        key,
                        getattr(host, "id", "?"),
                        value,
                    )
                return False
            return version in SpecifierSet(leaf)
        return re.fullmatch(leaf, str(value)) is not None
    return bool(value == leaf)


def host_matches(match: dict[str, MatchValue], host: Any) -> bool:
    """Report whether *host* satisfies every clause of *match* (AND across keys).

    Value semantics are type-driven — a plain string is ``re.fullmatch``
    (never ``search``: a scoping mistake that widens is the one no test
    notices), a specifier-prefixed string is a ``packaging`` version
    comparison, a bool/number is equality, a list is any-of. A host attribute
    that is ``None`` or absent (including a missing metadata key) never
    matches — presence varies per lab, and absence must select the fallback
    entry rather than crash the ingest.

    *host* is typed ``Any`` on purpose: the matcher reads plain attributes,
    and the seam tests drive it with the same ``SimpleNamespace`` doubles the
    provider tests use.
    """
    for key, value in match.items():
        resolved = _resolve_key(host, key)
        if resolved is None:
            return False
        leaves = value if isinstance(value, list) else [value]
        if not any(_leaf_matches(leaf, resolved, host=host, key=key) for leaf in leaves):
            return False
    return True


_RETIRED_KINDS: dict[str, str] = {
    "file": (
        "kind 'file' was renamed 'shell' (its verbs are the shell commands "
        "you write); update the entry"
    ),
    "llext": (
        "kind 'llext' is now 'embedded' (change the entry's kind from llext to "
        "embedded); update the entry"
    ),
}
"""Kind names that no longer exist, each with the message that names its
replacement. A settings file written for a retired name fails at lab load
pointing at the fix, instead of the generic unknown-kind listing."""


KindFactory = Callable[[DeclaredEntry, "Host"], T]
"""The code a declared entry's kind binds to: ``factory(entry, host) -> instance``."""


@dataclass(frozen=True)
class KindEntry(Generic[T]):
    """The record a seam's kind registry stores: the factory, or a ``Ref`` naming it."""

    factory: "KindFactory[T] | Ref"
    """The kind's factory; a :class:`~otto.registry.Ref` is imported at its first use."""

    kind_class: "type | Ref | None" = None
    """The kind's class, which a ``class =`` entry may subclass; ``None`` for a kind without one.

    A :class:`~otto.registry.Ref` names the class's DEFINING module
    (``"pkg.mod:Class"``, the class's ``__module__`` and ``__qualname__``),
    so a ``class =`` entry is matched to its kind by name, without importing
    any other kind's module. The class must have a ``from_entry``
    classmethod, which builds the entry."""


def _check_kind_factory(name: str, factory: object) -> None:
    """Refuse a kind whose factory is not callable.

    One check, two call sites: a kind registry's ``validate`` runs it on a
    factory registered eagerly, its ``check_resolved`` on the object a ``Ref``
    names, once imported.
    """
    if not callable(factory):
        raise TypeError(f"kind {name!r}: factory {factory!r} is not callable")


def _check_kind_class(name: str, kind_class: object) -> None:
    """Refuse a kind class that cannot build an entry (it has no ``from_entry``).

    Called like :func:`_check_kind_factory`: on an eager class at
    registration, on the class a ``Ref`` named once imported.
    """
    if kind_class is not None and not (
        isinstance(kind_class, type) and callable(getattr(kind_class, "from_entry", None))
    ):
        raise TypeError(
            f"kind {name!r}: kind class {kind_class!r} has no from_entry classmethod "
            "to build an entry with"
        )


def _validate_kind_entry(name: str, entry: "KindEntry[Any]", _proposed: object) -> None:
    """Check an eager factory and kind class now (a kind registry's ``validate``)."""
    if not isinstance(entry.factory, Ref):
        _check_kind_factory(name, entry.factory)
    if not isinstance(entry.kind_class, Ref):
        _check_kind_class(name, entry.kind_class)


def _check_resolved_kind_entry(name: str, entry: "KindEntry[Any]") -> None:
    """Check the factory and kind class a ``Ref`` named (a kind registry's ``check_resolved``)."""
    _check_kind_factory(name, resolved(entry.factory))
    _check_kind_class(name, resolved(entry.kind_class))


class KindBuilder(Generic[T]):
    """Builds ONE declarative seam's entries from that seam's kind registry.

    It reads the plain :class:`~otto.registry.Registry` of
    :class:`KindEntry` records it is given, and holds the two hooks that
    build a ``class =`` entry. Each seam owns its registry and its builder —
    a kind can never attach to the other seam's lifecycle, the same two-list
    reasoning as the provider registries.
    """

    def __init__(
        self,
        kinds: "Registry[KindEntry[T]]",
        *,
        class_factory: Ref | None = None,
        class_resolver: Ref | None = None,
    ) -> None:
        """Build entries from *kinds*; *class_factory* and *class_resolver* go together.

        Each is a :class:`~otto.registry.Ref`, so the kind module is not
        imported until a ``class =`` entry needs it.

        Raises:
            ValueError: If only one of *class_factory* and *class_resolver*
                is given.
        """
        if (class_factory is None) != (class_resolver is None):
            raise ValueError(
                f"{kinds.kind} builder: `class_factory` and `class_resolver` go together — "
                "a seam that builds `class =` entries needs both"
            )
        self._kinds = kinds
        self._class_refs: dict[str, Ref | None] = {
            "factory": class_factory,
            "resolver": class_resolver,
        }
        self._class_resolved: dict[str, Callable[..., Any]] = {}

    @property
    def kinds(self) -> "Registry[KindEntry[T]]":
        """The kind registry this builder reads."""
        return self._kinds

    def _class_hook(self, which: Literal["factory", "resolver"]) -> Callable[..., Any]:
        """Import one of the two ``class =`` hooks on first use (one cache for both)."""
        if which not in self._class_resolved:
            ref = self._class_refs[which]
            if ref is None:
                raise ValueError(f"{self._kinds.kind} registry builds no `class =` entries")
            self._class_resolved[which] = cast("Callable[..., Any]", ref.resolve())
        return self._class_resolved[which]

    def class_factory(self) -> "KindFactory[T]":
        """Return the factory that builds a ``class =`` entry, imported on first use."""
        return self._class_hook("factory")

    def class_resolver(self) -> Callable[[DeclaredEntry], object]:
        """Return the check that imports and validates a ``class =`` entry's class.

        :meth:`build` runs it before any match, so a bad class path fails
        every ingest.
        """
        return self._class_hook("resolver")

    @staticmethod
    def _names_install_dir(entry: DeclaredEntry) -> bool:
        """Whether *entry* sets ``install_dir`` (:func:`install_dir_is_set`), as the parse does."""
        return install_dir_is_set(entry.params.get("install_dir"))

    @classmethod
    def _admit_install_dir(cls, entry: DeclaredEntry, builds: object) -> None:
        """Refuse ``install_dir`` unless the class *entry* builds takes it.

        The one admission check, before any factory runs and on the entry's own
        keys, for every kind: *builds* is the entry's resolved ``class =``, else
        its kind's registered kind class (``None`` for a factory-only kind, which
        refuses). It never infers anything from what a factory consumed.
        """
        if not cls._names_install_dir(entry) or getattr(builds, "takes_install_dir", False):
            return
        raise ValueError(
            f"{entry_origin(entry)} '{entry.name}': install_dir is taken by kinds "
            f"'shell' and 'kmod' only, not {entry.kind_label!r}"
        )

    @staticmethod
    def _require_file_commands(entry: DeclaredEntry, host: Any, builds: object) -> None:
        """Refuse ``install_dir`` on a *host* that cannot run the ``mkdir``/``mv`` that moves it.

        *builds* (the class :meth:`_admit_install_dir` admitted) answers, through
        its ``_moves_on``: this layer never imports the host layer.
        """
        moves_on = getattr(builds, "_moves_on", None)
        if moves_on is None:
            raise ValueError(
                f"{entry_origin(entry)} '{entry.name}': "
                f"class {getattr(builds, '__name__', builds)!r} "
                "sets takes_install_dir but is not a Product or DevTool subclass, so it cannot "
                "say whether a host can move the file"
            )
        if not moves_on(host):
            raise ValueError(
                f"{entry_origin(entry)} '{entry.name}': install_dir needs a host that runs "
                f"`mkdir` and `mv`, and host {getattr(host, 'id', '?')!r} cannot"
            )

    def build(self, entries: Iterable[DeclaredEntry], host: Any) -> list[T]:
        """Build the instances *entries* declare for *host*.

        Declaration order, first match per :attr:`DeclaredEntry.name` wins —
        literally the provider loops' dedup semantics, so "specific entries
        first, generic fallback last" needs no new mental model. Every
        entry's kind is resolved BEFORE its match is consulted: an unknown
        kind must fail every ingest loudly, not only on the hosts the entry
        happens to match. A name in ``_RETIRED_KINDS`` is refused first,
        with a message naming its replacement. Built instances whose
        ``owner`` is None are stamped with the entry's declaring project (the
        provider loops' carve-out: a factory may hand its instance to another
        project's ownership). Every built instance is also stamped with the
        entry's ``kind_label`` (the class path for a ``class =`` entry),
        ``origin = "declared"`` and the entry itself (``source_entry``) —
        recorded here, where the entry is in hand, so ``otto --list-products``
        reads facts instead of re-deriving them.

        An entry's ``variant``, when set, must equal the run's
        (:func:`otto.context.variant`) or the entry is passed over as a
        non-match — so a variant entry is a more specific entry and goes
        before its fallback. A ``class =`` entry is built by
        :meth:`class_factory`; its class is resolved by :meth:`class_resolver`
        right where a kind is looked up, for the same reason a kind is —
        a bad class path fails every ingest, whatever the match.
        """
        from .invocation import current_policy  # function-scope: the leaf is read when ingest runs

        run = current_policy().variant
        out: list[T] = []
        taken: set[str] = set()
        for entry in entries:
            if entry.kind is not None and entry.kind in _RETIRED_KINDS:
                raise ValueError(
                    f"{entry_origin(entry)} {entry.name!r}: {_RETIRED_KINDS[entry.kind]}"
                )
            if entry.kind is not None:
                kind_entry = self._kinds.get(entry.kind)
                factory = resolved(kind_entry.factory)
                builds: object = resolved(kind_entry.kind_class)
            elif self._class_refs["factory"] is None:
                raise ValueError(
                    f"{entry_origin(entry)} {entry.name!r}: {self._kinds.kind} registry builds no "
                    "`class =` entries"
                )
            else:
                factory = self.class_factory()
                builds = self.class_resolver()(entry)
            self._admit_install_dir(entry, builds)
            if entry.name in taken:
                continue
            if entry.variant is not None and entry.variant != run:
                continue
            if not host_matches(entry.match, host):
                continue
            if self._names_install_dir(entry):
                self._require_file_commands(entry, host, builds)
            obj = factory(entry, host)
            if getattr(obj, "owner", None) is None:
                # Product/DevTool contract: built instances carry a mutable owner attribute.
                obj.owner = entry.owner  # ty: ignore[missing-attribute]
            # Same contract: Product/DevTool carry mutable kind/origin/source_entry attributes.
            obj.kind = entry.kind_label  # ty: ignore[missing-attribute]
            obj.origin = "declared"  # ty: ignore[missing-attribute]
            obj.source_entry = entry  # ty: ignore[missing-attribute]
            if entry.install_order is not None:
                obj.install_order = entry.install_order  # ty: ignore[missing-attribute]
            out.append(obj)
            taken.add(entry.name)
        return out


# ── The composed state, its catalog and the bootstrap initiator ─────────────
#
# Two slots of spec 2026-10-11 placement-and-phases §2.1, filled from above by
# otto.bootstrap, their one installer (tests/unit/test_slot_installers.py):
# the catalog through publish_composed and clear_composed, the initiator
# through install_initiator. Both live on one record, so no function here
# rebinds a module global.


@final
@dataclass(frozen=True)
class BootstrapResult:
    """Everything bootstrap produced: environment, projects, contained errors."""

    env: "OttoEnvSettings"
    projects: "list[Project]"
    errors: "list[BootstrapError]" = field(default_factory=list)
    warnings: "list[BootstrapWarning]" = field(default_factory=list)
    ordered_projects: "list[Project]" = field(default_factory=list)
    """Projects in the dependency pass's topological order (skipped projects excluded)."""

    discovery_errors: "list[BootstrapError] | None" = None
    """The errors discovery and the dependency pass found, kept apart from :attr:`errors`.

    :attr:`errors` gains what the projects' init modules and the checks after
    them find; this list never does. It is what an init-free command is judged
    by (``otto.cli.registry.CommandSpec.init_free``), whatever composed
    earlier in the process. ``None`` (a result built by hand) means every
    error in :attr:`errors` counts as one."""


@dataclass
class _Composition:
    """What the composition root published, and the function that starts it."""

    result: "BootstrapResult | None" = None
    """The complete result of the last composition that finished, or ``None``."""

    in_progress: "BootstrapResult | None" = None
    """The result a running composition published before its projects' init modules ran.

    Its ``projects`` and ``ordered_projects`` are final; its ``errors`` grow until
    the composition ends, when it is withdrawn. It exists so a re-entrant read
    has something true to answer with, and the reentrance is real: the import
    phase runs project ``init`` modules, user code, and anything there that
    reaches :func:`get_projects` (directly, or by way of a stamped host whose
    product providers consult :func:`scope_for_project`) lands here while no
    complete result is published. Without it, that read composed a second,
    nested root.
    """

    registering: bool = False
    """Whether the projects' init modules are running for :attr:`in_progress`.

    ``False`` with an in-progress result is a composition that stopped after
    discovery and the dependency pass, at its caller's request: the invocation
    runs a command that needs none of what the init modules register
    (``otto.cli.registry.CommandSpec.init_free``). Its ``projects``,
    ``ordered_projects`` and ``errors`` are final for what it composed, and a
    later :func:`otto.bootstrap.bootstrap` that needs the registered world
    resumes it from there rather than answering with it."""

    initiator: "Callable[[], BootstrapResult] | None" = None
    """The function that starts composition, installed when :mod:`otto.bootstrap` is imported."""


_composition: _Composition = _Composition()
"""The catalog and the initiator slot: written only through the functions below."""


def publish_composed(
    result: "BootstrapResult", *, complete: bool, registering: bool = True
) -> None:
    """Publish *result*: the complete composition, or (``complete=False``) the one still running.

    Privileged: only :mod:`otto.bootstrap` calls it. Publishing the complete
    result withdraws the in-progress one. An in-progress result published with
    *registering* false is one whose composition stopped after the dependency
    pass (see ``_Composition.registering``).
    """
    if complete:
        _composition.result = result
        _composition.in_progress = None
        _composition.registering = False
    else:
        _composition.in_progress = result
        _composition.registering = registering


def published_stage() -> 'Literal["discovered", "registering", "complete"] | None':
    """Return how far the published composition got, or ``None`` when nothing is published.

    ``"complete"``: a finished composition. ``"registering"``: one whose
    projects' init modules are running now. ``"discovered"``: one that stopped
    after discovery and the dependency pass, which a composition that needs the
    registered world resumes. Never starts composition.
    """
    if _composition.result is not None:
        return "complete"
    if _composition.in_progress is None:
        return None
    return "registering" if _composition.registering else "discovered"


def clear_composed() -> None:
    """Withdraw every published result; the initiator stays.

    Privileged, like :func:`publish_composed`. The root calls it when a
    composition fails and from :func:`otto.bootstrap.invalidate`.
    """
    _composition.result = None
    _composition.in_progress = None
    _composition.registering = False


def install_initiator(initiator: "Callable[[], BootstrapResult]") -> None:
    """Install *initiator*, the function a reader below the root calls to start composition.

    Privileged: only :mod:`otto.bootstrap` calls it, as the last statement of
    its module, so importing the root installs it and composes nothing.
    :func:`compose` is the one reader that calls it.
    """
    _composition.initiator = initiator


_NO_COMPOSITION_ROOT = (
    "Nothing composed otto's projects, and no composition root is loaded to compose them: "
    "call otto.bootstrap.bootstrap(), or open a run with otto.open_context(...)."
)
""":func:`compose`'s refusal when :mod:`otto.bootstrap` was never imported."""


def published_result() -> "BootstrapResult | None":
    """Return the complete published result, else the in-progress one, else ``None``.

    Never starts composition. A running composition's result has final
    ``projects`` and ``ordered_projects``, and its ``errors`` list is the one the
    composition keeps appending to, so a reader inside the window sees a
    later init's contained failure.
    """
    if _composition.result is not None:
        return _composition.result
    return _composition.in_progress


def compose() -> "BootstrapResult":
    """Return the composition: the published result, else the one the initiator composes.

    The one read below the root that starts composition, and the registered
    world is what it answers with. It answers with the complete result when
    one is published, else with the in-progress one while the projects' init
    modules run (a project init module that asks during composition gets the
    result being built, never a second, nested composition), else with what
    the initiator returns: :func:`otto.bootstrap.bootstrap`, looked up when
    called, so a patched one runs. A composition that stopped after discovery
    (stage ``"discovered"``, :func:`published_stage`: an init-free command ran
    in this process) is resumed through the initiator, so its init modules run
    now and their registrations and failures count. A composition that raises
    publishes nothing, so the next call composes again and fails the same way.

    Raises:
        RuntimeError: no initiator is installed: :mod:`otto.bootstrap` was
            never imported in this process.
    """
    result = published_result()
    if result is not None and published_stage() != "discovered":
        return result
    initiator = _composition.initiator
    if initiator is None:
        raise RuntimeError(_NO_COMPOSITION_ROOT)
    return initiator()


def resume_registration() -> None:
    """Finish discovery-only composition without exposing projects to the caller.

    A cold library call has no workspace to resume. An init module building
    a host during registration must not re-enter the initiator.
    """
    if published_stage() == "discovered":
        compose()


def get_projects() -> "list[Project]":
    """Return the configured projects, as discovered (composes lazily, through :func:`compose`).

    Every project whose ``settings.toml`` parsed, in ``OTTOPATH`` order,
    including one the dependency pass skipped; a project whose settings would not
    parse is absent, and its error is in :attr:`BootstrapResult.errors`.
    """
    return compose().projects


def get_ordered_projects() -> "list[Project]":
    """Return configured projects in dependency-topological order (composes lazily).

    Dependencies first, dependents after: the walk order the ``otto.project``
    orchestrator installs in (and reverses to uninstall). Skipped projects
    (unsatisfied required deps) are absent, exactly as they are absent from
    phase-2 registration.
    """
    return compose().ordered_projects


def is_bootstrapped() -> bool:
    """Report whether composition has started, a published result: never starts it.

    True once a complete result is published (a finished, successful
    composition) or an in-progress one is (the projects' init modules are
    running); false before the first composition, after one that failed, and
    after :func:`otto.bootstrap.invalidate`. Mid-composition counts as
    bootstrapped ON PURPOSE: an init module that builds a host, directly or by
    way of a stamped host whose product or dev-tool providers apply, runs
    INSIDE that window, and :func:`get_projects` already answers correctly and
    for free there (:func:`compose` answers with the in-progress result,
    whose ``projects`` and ``ordered_projects`` are final). Treating that window as
    "not bootstrapped" would make a host built mid-composition silently drop
    its declared entries while its providers still applied. The
    non-forcing probe: a caller that must not TRIGGER discovery or project init
    imports as a side effect of merely asking reads this instead of calling
    :func:`otto.bootstrap.bootstrap` or :func:`get_projects`.
    """
    return published_result() is not None


def current_projects() -> "list[Project]":
    """Return the projects taking part in the run where no context object is in hand.

    The active run's ``projects`` when one is installed (the slot in
    ``otto.invocation``): in a scoped command, only the projects taking part.
    Else the composition's (:func:`compose`): with no lab and no switches,
    every project, :func:`unscoped_projects`' answer. Code that holds a
    context reads ``ctx.projects``. This is for the conveniences that work
    with or without one (docker's project reads). A fresh list on every call.
    """
    from .invocation import installed_run  # function-scope: import-light

    run = installed_run()
    if run is not None:
        return run.projects
    return unscoped_projects()


def unscoped_projects() -> "list[Project]":
    """Return every project the run parsed, past any project scope, where no context is in hand.

    The active run's ``unscoped.projects`` when one is installed (the slot in
    ``otto.invocation``), else the composition's (:func:`compose`). Code that
    holds a context reads ``ctx.unscoped.projects``. This is for the
    whole-universe readers that work with or without one: coverage
    configuration and the monitor's TLS. A fresh list on every call.
    """
    from .invocation import installed_run  # function-scope: import-light

    run = installed_run()
    if run is not None:
        return run.unscoped.projects
    return list(compose().projects)


def current_ordered_projects() -> "list[Project]":
    """Return :func:`current_projects` in dependency order, dependency-skipped projects absent.

    The active run's ``ordered_projects`` when one is installed, narrowed as
    its ``projects`` are; else the composition's.
    """
    from .invocation import installed_run  # function-scope: import-light

    run = installed_run()
    if run is not None:
        return run.ordered_projects
    return list(compose().ordered_projects)


class _LoadedProjects(NamedTuple):
    """The projects whose declarations exist, as :func:`_loaded_projects` reads them."""

    projects: list[Any]
    """Every discovered project, in discovery order."""

    surviving: set[str | None]
    """The names of the projects the dependency pass kept."""


def _loaded_projects() -> "_LoadedProjects | None":
    """Return the published projects and the survivors' names, or ``None`` if nothing is published.

    Host ingestion resumes discovery before requesting declarations. During an
    init import this reads the in-progress result without recursing.
    """
    result = published_result()
    if result is None:
        return None
    return _LoadedProjects(
        projects=list(result.projects or ()),
        surviving={getattr(r, "name", None) for r in result.ordered_projects or ()},
    )


def declared_for_host(host: Any, seam_attr: str) -> list[DeclaredEntry]:
    """Collect every loaded project's *seam_attr* entries admitted for *host*.

    The declarative twin of the provider loops' §5 gate: a project's entries are
    skipped when its ``[project]`` declaration does not target *host*
    (:func:`~otto.config.scope.host_targeted`, a container by its parent),
    with the same unstamped-host carve-out
    (``source_lab == ""`` is not judged — hosts built outside the loader
    predate scoping). Unlike :func:`scope_for_project`'s admit-on-failure, a
    process that has composed nothing yields ``[]``: the entries LIVE in the
    composed projects, so "nothing composed" means there is nothing to collect —
    the empty answer is the true one, not a refusal to answer.

    This must never itself be the reason a process composes: composition is
    lazy so a bare-library caller (``create_host_from_dict`` in an ``otto
    init``/unit-test process, say) never pays discovery's cost or runs project
    init imports unless something else needed them. So collection reads the
    published results only (the complete one, else the in-progress one).

    Dependency-skipped projects contribute nothing: a project the dependency pass
    dropped had its ``[[products]]``/``[[dev_tools]]`` parsed in phase 1, but
    its init modules never ran — applying its declared half while its provider
    half stayed silent would make the two seams disagree about whether the
    project is present at all (Chris, 2026-09-02). Iteration still walks the full
    discovered list in DISCOVERY order and filters against the survivors, so
    cross-project first-match precedence stays the documented ``OTTOPATH`` order
    rather than the dependency pass's topological reshuffle.

    ``getattr`` with a default because bare-library ``Project`` stand-ins predate
    these fields; *seam_attr* is ``"declared_products"``/``"declared_dev_tools"``.
    """
    loaded = _loaded_projects()
    if loaded is None:
        logger.debug("declared %s: nothing composed yet — no entries", seam_attr)
        return []
    from .config.scope import host_targeted  # function-scope: same import-light seam

    out: list[DeclaredEntry] = []
    for project in loaded.projects:
        entries = getattr(project, seam_attr, None)
        if not entries:
            continue
        if getattr(project, "name", None) not in loaded.surviving:
            logger.debug(
                "declared %s: project %r was dependency-skipped — entries do not apply",
                seam_attr,
                getattr(project, "name", "?"),
            )
            continue
        if host.source_lab and not host_targeted(getattr(project, "project_scope", None), host):
            logger.debug(
                "declared %s: project %r does not target host %s of lab %r — skipped",
                seam_attr,
                getattr(project, "name", "?"),
                host.id,
                host.source_lab,
            )
            continue
        out.extend(entries)
    return out


def scope_for_project(owner: "str | None") -> "ProjectScopeConfig | None":
    """Look up the compiled ``[project]`` declaration of the project named *owner*.

    The NAME-to-declaration hop the ingest gate needs. A provider registration
    carries its owner's name (the project the registry stamped it with), while
    :func:`~otto.config.scope.host_targeted` judges a host against a compiled
    :class:`~otto.config.scope.ProjectScopeConfig`. The projects that hold both
    come from :func:`compose`: the published result (inside a running
    composition, the in-progress one), else the initiator's answer, which
    composes exactly as :func:`get_projects` does. With no initiator installed,
    :mod:`otto.bootstrap` was never imported, and the gate admits rather than
    start composition from below (spec 2026-10-11 placement-and-phases,
    decision D2).

    EVERY "cannot answer" answers ``None``, which
    :func:`~otto.config.scope.host_targeted` reads as *admits everything*, and
    that direction is deliberate. This lookup is consulted from the host
    factory, which runs in bare library use, in ``otto init`` scaffolding and
    in several hundred unit tests — none of which have a composition to ask.
    Raising or refusing there would turn "otto could not find its config"
    into "your host has no products", which is the same silent-wrong-answer
    this scoping exists to prevent, only pointed the other way. A gate is a
    NARROWING; when it cannot compute one, it narrows nothing.

    An owner no project claims is admitted for the same reason, and is NOT the
    unknown-owner refusal :func:`~otto.config.scope.scoped_ids` raises: there
    a caller asked to be bounded BY a project and getting the whole lab instead
    would be a widening, while here a provider arrived carrying a name this
    process cannot resolve (a project bootstrap skipped, a marker from another
    run) and refusing it would take a working lab offline.

    Args:
        owner: ``Project.name`` of the project being asked about, or ``None`` for a
            registration made outside any project's init import.

    Returns:
        That project's compiled declaration, or ``None`` when the owner is
        ``None``, names no known project, names a project with no ``[project]``
        table, no initiator is installed, or composition fails.
    """
    if owner is None:
        return None
    try:
        projects = compose().projects
    except Exception:  # noqa: BLE001 — see above: ANY failure to reach the projects admits, deliberately
        return None
    for project in projects or ():
        if project.name == owner:
            return project.project_scope
    return None
