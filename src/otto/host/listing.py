"""What the projects declare and what each host gets: the data behind ``otto --list-products``.

Two views, both pure reads that never contact a host (no exec, no
``login_home``, no probe):

* **declared** — :func:`declared_rows` and :func:`provider_notes` describe the
  ``[[products]]`` / ``[[dev_tools]]`` entries the bootstrapped projects hold and the
  code providers they registered. Nothing about a host is known yet, so what a
  provider supplies cannot be listed.
* **lab** — :func:`lab_rows` describes what ingest attached to each host of a
  resolved lab, plus what was left out and why.

The lab view reads what the ingest chokepoint
(:func:`otto.host.factory.apply_providers`) recorded — each instance's ``kind``,
``origin`` and ``source_entry``, each host's ``shadowed_*`` list — rather than
re-deriving it. The one thing not recorded is why a declared entry built nowhere,
so :func:`lab_rows` asks the ingest's own questions again per host
(:func:`otto.declared.declared_for_host` for the scope gate,
:func:`otto.declared.host_matches` for the selector) and compares the answers
with the recorded ``source_entry`` stamps. No selection loop is re-implemented.

Cells are plain strings (and a list of host ids); the CLI owns presentation.
``seam`` is ``"products"`` or ``"dev_tools"`` throughout.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..declared import (
    DeclaredEntry,
    MatchValue,
    declared_for_host,
    host_matches,
    install_dir_is_set,
)
from ..utils import anchor_path
from .dev_tool import registered_dev_tool_providers
from .product import (
    LOGIN_HOME,
    ArtifactProduct,
    hook_owner,
    registered_product_providers,
    scan_for_instrumentation,
    sharing_scans,
)

_SEAMS = {
    "products": {
        "entries": "declared_products",
        "attached": "products",
        "shadowed": "shadowed_products",
        "noun": "product",
    },
    "dev_tools": {
        "entries": "declared_dev_tools",
        "attached": "dev_tools",
        "shadowed": "shadowed_dev_tools",
        "noun": "dev tool",
    },
}

ANY_HOST = "any host"
"""The ``match`` cell of an entry whose selector is empty."""

LOGIN_HOME_CELL = "login home"
"""The ``stage dir`` cell when the directory is the login user's home, which only a
connected host can name."""


ANY_VARIANT = "any"
"""The variant cell for an entry without a ``variant`` — and for every provider instance,
since a provider decides per run and otto does not record which branch it took."""

_VERDICT = {True: "yes", False: "no"}


@dataclass
class DeclaredRow:
    """One declared entry, as the no-lab table shows it."""

    name: str
    kind: str
    variant: str
    """The entry's ``variant``, or :data:`ANY_VARIANT`."""

    instrumented: str
    """:func:`_declared_instrumented`'s answer for the declared artifact."""

    project: str
    match: str
    """The host selector rendered compactly; :data:`ANY_HOST` when empty."""

    artifact: str
    """The entry's artifact path (or image) as declared; empty when the kind has none."""

    install_dir: str = ""
    """The entry's declared ``install_dir`` (:func:`_install_dir_cell`); empty when unset."""

    wave: str = ""
    """The entry's declared install wave (:func:`~otto.host.shell_kind.declared_install_order`),
    the ``wave <n>`` of the install preview; empty for a dev tool, and
    :data:`UNKNOWN_WAVE` when the entry's kind or class does not resolve."""


@dataclass
class LabRow:
    """One distinct product (or tool) on the lab's hosts, as the lab table shows it."""

    name: str
    kind: str
    """The declared kind, or ``code (<ClassName>)`` for a provider-built instance."""

    variant: str
    """The source entry's ``variant``, or :data:`ANY_VARIANT`."""

    instrumented: str
    """:func:`instrumented_cell`'s answer for the built item."""

    project: str
    hosts: list[str]
    """Ids of the hosts carrying it, in lab order."""

    artifact: str
    stage_dir: str
    """Declared dir, else the host's ``default_dest_dir``, else :data:`LOGIN_HOME_CELL`;
    empty for a kind that stages nothing."""

    install_dir: str = ""
    """The built item's ``install_dir`` (:func:`_install_dir_cell`); empty when unset or
    for a kind that takes none."""

    wave: str = ""
    """The built product's ``install_order``, the ``wave <n>`` of the install preview;
    empty for a dev tool."""


@dataclass
class UnusedEntry:
    """A declared entry or provider product that landed on no host, and why."""

    name: str
    kind: str
    project: str
    reason: str


@dataclass
class LabListing:
    """The lab view: the rows, then what was left out."""

    rows: list[LabRow] = field(default_factory=list[LabRow])
    unused: list[UnusedEntry] = field(default_factory=list[UnusedEntry])


def _participates(item: Any, names: set[str]) -> bool:
    """Whether *item*'s owner is among the participating project *names*.

    An item with no owner is not a non-participating project's, so it stays.
    """
    owner = getattr(item, "owner", None)
    return not owner or owner in names


def _entries(project: Any, seam: str) -> list[DeclaredEntry]:
    return list(getattr(project, _SEAMS[seam]["entries"], None) or [])


def _leaf(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _match_cell(match: dict[str, MatchValue]) -> str:
    if not match:
        return ANY_HOST
    parts = []
    for key, value in match.items():
        shown = (
            "[" + ", ".join(_leaf(v) for v in value) + "]"
            if isinstance(value, list)
            else _leaf(value)
        )
        parts.append(f"{key}={shown}")
    return ", ".join(parts)


def _declared_artifact(entry: DeclaredEntry) -> str:
    for key in ("artifact", "image"):
        value = entry.params.get(key)
        if isinstance(value, str):
            return value
    return ""


def _variant_of(item: Any) -> str:
    entry = getattr(item, "source_entry", None)
    declared = getattr(entry, "variant", None) if entry is not None else None
    return declared or ANY_VARIANT


def instrumented_cell(item: Any) -> str:
    """``yes``/``no``/``unknown``/``missing`` for a built product or dev tool.

    Local and synchronous — the item's own ``instrumented()`` (which scans the
    artifact on the otto machine) or, for an item without one, a scan of its
    ``artifact`` here — so the listing still contacts no host. The item's
    verdict comes first, so a declared ``instrumented`` or a docker image
    reference answers for itself. A ``None`` verdict reads ``missing`` only
    when the item stages a real artifact that does not exist on this machine,
    else ``unknown`` (an archive, a registry reference, or a code product that
    cannot tell), so the reader never has to guess which kind of unknown it is.
    """
    artifact = getattr(item, "artifact", None)
    probe = getattr(item, "instrumented", None)
    if callable(probe):
        verdict = probe()
    elif isinstance(artifact, Path) and artifact.exists():
        verdict = scan_for_instrumentation(artifact)
    else:
        verdict = None
    if verdict in _VERDICT:
        return _VERDICT[verdict]
    staged = getattr(item, "stages_artifact", False)
    if staged and isinstance(artifact, Path) and not artifact.exists():
        return "missing"
    return "unknown"


def _declared_instrumented(entry: DeclaredEntry) -> str:
    """Answer :func:`instrumented_cell` for an unbuilt entry: a declared value wins, else scan."""
    override = entry.params.get("instrumented")
    if isinstance(override, bool):
        return _VERDICT[override]
    artifact = entry.params.get("artifact")
    if not isinstance(artifact, str) or not artifact:
        return "unknown"
    path = anchor_path(Path(artifact), entry.base_dir)
    if not path.exists():
        return "missing"
    return _VERDICT.get(scan_for_instrumentation(path), "unknown")  # type: ignore[arg-type]


UNKNOWN_WAVE = "unknown"
"""The wave cell of an entry whose kind or class does not resolve (the lab load says why)."""


def has_waves(seam: str) -> bool:
    """Report whether *seam*'s items install in waves: products do, dev tools do not."""
    return seam == "products"


def has_install_dirs(rows: "list[DeclaredRow] | list[LabRow]") -> bool:
    """Report whether any of *rows* sets an install dir: the ``install dir`` column shows then.

    One decision for both views and both seams: a listing no entry of which
    sets an ``install_dir`` prints the table it always did.
    """
    return any(row.install_dir for row in rows)


def _declared_wave(entry: DeclaredEntry, seam: str) -> str:
    """Return the wave cell of a declared entry: empty without waves, else its declared wave.

    :data:`UNKNOWN_WAVE` when the entry's kind or class does not resolve, the
    failures :func:`~otto.host.shell_kind.declared_install_order` raises and a
    lab load reports in full.
    """
    if not has_waves(seam):
        return ""
    from .shell_kind import declared_install_order

    try:
        return str(declared_install_order(entry))
    except (ValueError, ImportError, AttributeError, TypeError):
        return UNKNOWN_WAVE


def _built_wave(item: Any, seam: str) -> str:
    """Return the wave cell of a built product; empty without waves."""
    return str(item.install_order) if has_waves(seam) else ""


def _install_dir_cell(value: Any) -> str:
    """Return the install-dir cell for a declared string or a built ``Path``; empty when unset.

    Both views read through here, from entry params and built objects only:
    the listing never imports project code.
    """
    return str(value) if install_dir_is_set(value) else ""


def declared_rows(projects: list[Any], seam: str) -> list[DeclaredRow]:
    """One row per *seam* entry across *projects*: project order, then declaration order."""
    return [
        DeclaredRow(
            name=entry.name,
            kind=entry.kind_label,
            variant=entry.variant or ANY_VARIANT,
            instrumented=_declared_instrumented(entry),
            project=project.name,
            match=_match_cell(entry.match),
            artifact=_declared_artifact(entry),
            install_dir=_install_dir_cell(entry.params.get("install_dir")),
            wave=_declared_wave(entry, seam),
        )
        for project in projects
        for entry in _entries(project, seam)
    ]


def provider_notes(projects: list[Any], seam: str) -> list[str]:
    """One line per provider that a project in *projects* registered for *seam*.

    A provider's output depends on the host it is asked about, so the declared
    view cannot list it; the line says so and points at ``--lab``.
    """
    noun = _SEAMS[seam]["noun"]
    providers = (
        registered_product_providers() if seam == "products" else registered_dev_tool_providers()
    )
    notes = []
    for project in projects:
        for provider, owner in providers:
            if owner != project.name:
                continue
            module = getattr(provider, "__module__", "<unknown>")
            qualname = getattr(provider, "__qualname__", repr(provider))
            where = f"{module}.{qualname}"
            notes.append(
                f"{project.name} also registers a {noun} provider ({where}); "
                "what it supplies depends on the host, so it is listed only with --lab."
            )
    return notes


def _kind_cell(item: Any) -> str:
    if getattr(item, "origin", "provider") == "declared":
        return str(getattr(item, "kind", "code"))
    return f"code ({type(item).__name__})"


def _artifact_cell(item: Any, project_roots: dict[str, Path]) -> str:
    image = getattr(item, "image", None)
    if isinstance(image, str) and image:
        return image
    artifact = getattr(item, "artifact", None)
    if artifact is None or str(artifact) in ("", "."):
        return ""
    path = Path(artifact)
    root = project_roots.get(getattr(item, "owner", None) or "")
    if root is not None and path.is_absolute():
        try:
            return path.relative_to(root).as_posix()
        except ValueError:
            pass
    return str(path)


def _stage_cell(item: Any, host: Any) -> str:
    if not getattr(item, "stages_artifact", False) or not hasattr(item, "stage_key"):
        return ""
    key = item.stage_key(host=host)
    return LOGIN_HOME_CELL if key == LOGIN_HOME else key


def _unused_declared(projects: list[Any], seam: str, hosts: list[Any]) -> list[UnusedEntry]:
    """List the declared entries that built on no host, each with the furthest it got.

    Per host: the entries :func:`~otto.declared.declared_for_host` admits passed
    the scope gate, those of them :func:`~otto.declared.host_matches` accepts
    matched, and the ones that built are read off the recorded ``source_entry``
    stamps. *projects* are the participating ones, but taking part is not
    passing the gate: ``-I`` keeps a project whose ``[project]`` scope admits
    no host of the lab (``-I`` does not invent a fleet), and its entries read
    ``outside <project>'s [project] scope``. Entries are tracked by identity
    (``DeclaredEntry`` holds dicts, so it does not hash). An entry whose
    ``variant`` differs from the run's is passed over by ingest, so it reads
    ``variant 'x' (run is y)``.
    """
    from ..invocation import current_policy

    run = current_policy().variant
    meta = _SEAMS[seam]
    scoped: set[int] = set()
    matched: set[int] = set()
    built: set[int] = set()
    for host in hosts:
        for entry in declared_for_host(host, meta["entries"]):
            scoped.add(id(entry))
            if host_matches(entry.match, host):
                matched.add(id(entry))
        built.update(
            id(source)
            for item in getattr(host, meta["attached"], [])
            if (source := getattr(item, "source_entry", None)) is not None
        )
    out = []
    for project in projects:
        for entry in _entries(project, seam):
            key = id(entry)
            if key in built:
                continue
            if key not in scoped and hosts and getattr(project, "project_scope", None) is not None:
                reason = f"outside {project.name}'s [project] scope"
            elif entry.variant is not None and entry.variant != run:
                reason = f"variant {entry.variant!r} (run is {run})"
            elif key not in matched:
                reason = "no host matches"
            else:
                reason = f"shadowed by an earlier entry named {entry.name!r}"
            out.append(UnusedEntry(entry.name, entry.kind_label, project.name, reason))
    return out


def _unused_providers(seam: str, hosts: list[Any], names: set[str]) -> list[UnusedEntry]:
    """List provider instances dropped for a taken name that no host ended up carrying.

    Only providers owned by a project in *names* (the participating ones) are listed.
    """
    meta = _SEAMS[seam]
    carried = {
        (getattr(item, "owner", None), item.name)
        for host in hosts
        for item in getattr(host, meta["attached"], [])
        if getattr(item, "origin", "provider") == "provider"
    }
    out: list[UnusedEntry] = []
    seen: set[tuple[str, str]] = set()
    for host in hosts:
        for _host_id, item in getattr(host, meta["shadowed"], []):
            if not _participates(item, names):
                continue
            if (getattr(item, "owner", None), item.name) in carried:
                continue
            reason = f"shadowed by an earlier entry named {item.name!r}"
            # One line per provider product, however many hosts dropped it.
            key = (getattr(item, "owner", None) or "", item.name)
            if key not in seen:
                seen.add(key)
                out.append(UnusedEntry(item.name, _kind_cell(item), key[0], reason))
    return out


def _verdict_is_a_scan(item: Any) -> bool:
    """Whether :func:`instrumented_cell`'s verdict for *item* is the artifact scan.

    It is for an item with no ``instrumented()`` (the cell scans its artifact)
    and for an :class:`~otto.host.product.ArtifactProduct` whose
    ``instrumented()`` is the kind's own (a declared value, else the scan).
    """
    if not callable(getattr(item, "instrumented", None)):
        return True
    return isinstance(item, ArtifactProduct) and hook_owner(item, "instrumented") is ArtifactProduct


def lab_rows(lab: Any, projects: list[Any], seam: str) -> LabListing:
    """Describe what ingest attached to *lab*'s hosts for *seam*, and what it left out.

    *projects* are the participating ones; an item owned by any other project
    gets no row and no ``unused`` line.

    One row per distinct (project, name, kind, variant, instrumented, artifact,
    stage dir, install dir, wave), rows in order of first appearance walking the lab's hosts,
    each carrying the ids of the hosts that have it. ``unused`` lists declared
    entries that built on no host (with the reason), then provider instances
    dropped for a taken name that no host carried. Reads recorded state only:
    nothing here asks a host anything.
    """
    hosts = list(lab.hosts.values())
    names = {p.name for p in projects}
    roots = {r.name: Path(r.root) for r in projects if getattr(r, "root", None) is not None}
    by_key: dict[tuple[str, ...], LabRow] = {}
    # Each host builds its own instance of a shared definition. An artifact's
    # scan is shared for the file's state by the walk's sharing_scans block, as
    # every other walk shares it. A verdict a product's own ``instrumented()``
    # gives (a code product's, which may do any work) is asked once per
    # definition instead: the entry that built it, or — for a provider instance
    # — its class, name and artifact together, since two products of one class
    # are not one definition.
    instrumented_memo: dict[Any, str] = {}
    with sharing_scans():
        for host in hosts:
            for item in getattr(host, _SEAMS[seam]["attached"], []):
                if not _participates(item, names):
                    continue
                project = getattr(item, "owner", None) or ""
                kind = _kind_cell(item)
                artifact = _artifact_cell(item, roots)
                stage = _stage_cell(item, host)
                variant = _variant_of(item)
                entry = getattr(item, "source_entry", None)
                if _verdict_is_a_scan(item):
                    instrumented = instrumented_cell(item)
                else:
                    memo_key = (
                        id(entry)
                        if entry is not None
                        else (type(item), item.name, str(getattr(item, "artifact", "")))
                    )
                    if memo_key not in instrumented_memo:
                        instrumented_memo[memo_key] = instrumented_cell(item)
                    instrumented = instrumented_memo[memo_key]
                install_dir = _install_dir_cell(getattr(item, "install_dir", None))
                wave = _built_wave(item, seam)
                key = (
                    project,
                    item.name,
                    kind,
                    variant,
                    instrumented,
                    artifact,
                    stage,
                    install_dir,
                    wave,
                )
                row = by_key.get(key)
                if row is None:
                    by_key[key] = LabRow(
                        item.name,
                        kind,
                        variant,
                        instrumented,
                        project,
                        [host.id],
                        artifact,
                        stage,
                        install_dir=install_dir,
                        wave=wave,
                    )
                elif host.id not in row.hosts:
                    row.hosts.append(host.id)
    return LabListing(
        rows=list(by_key.values()),
        unused=_unused_declared(projects, seam, hosts) + _unused_providers(seam, hosts, names),
    )
