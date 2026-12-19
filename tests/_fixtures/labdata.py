"""Single source of truth for test lab-data paths and host builders.

Centralizes the lab JSON location so test modules never hand-roll
``Path(__file__).parents[N] / "lab_data" / ...`` arithmetic (which breaks
whenever a file moves to a different depth). Import from here (or via the
re-exports in :mod:`tests.conftest`).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from otto.host.builtin_hosts import BUILTIN_LOCAL_HOST_ID
from otto.host.element import Element
from otto.host.login_proxy import Cred
from otto.host.options import ConsoleOptions
from otto.host.unix_host import UnixHost
from otto.labs.sources import PendingLabSource
from otto.models.lab import HOISTED_HOST_KEYS
from otto.registry import FrozenMap
from otto.result import Result
from tests._fixtures.paths import BED_LAB_DIR, ensure_custom_hosts_on_path

_CHECKED_IN_LAB_DATA = Path(__file__).resolve().parent / "lab_data"
"""The checked-in lab-data trees: where :func:`_document_text` caches by path."""
_LAB_DATA_DIR = _CHECKED_IN_LAB_DATA
"""Where :func:`lab_data_path` looks; a test may point it at a scratch tree."""

_V1_HOISTED_KEYS = HOISTED_HOST_KEYS | {"resources"}
"""What a v1 host dict carries that this helper lifts OUT of the host entry.

``HOISTED_HOST_KEYS`` (what v2 forbids on a host entry) plus ``resources``,
which v2 allows again (spec 2026-08-28 three-level-reservations §2) but which
a v1 fixture meant at the LAB level. See :func:`lab_json_v2`.
"""


def lab_data_dir() -> Path:
    """Directory holding the per-tech lab-data trees (``tech1``/``tech2``)."""
    return _LAB_DATA_DIR


def register_custom_hosts() -> None:
    """Register what ``tech1``'s hosts name from the shared ``custom_hosts`` package.

    ``zephyr27_fat``'s ``command_frame: "zephyr-inline"`` and the unix guests'
    ``mysql`` cred's ``proxy: "sudo-su-shell"`` live there, and a real project
    pulls the package in through ``settings.toml``'s ``init``. A suite that
    loads the fixture lab directly (no project) never imports it, so the lab
    would fail to build. Registered by calling ``custom_hosts.register`` rather
    than by importing the package for its side effect: the root conftest's
    registry isolation can leave the package in ``sys.modules`` with its
    entries already unregistered, and a second import would then be a no-op.
    """
    ensure_custom_hosts_on_path()
    import custom_hosts

    custom_hosts.register()


def dangling_ends(lab) -> list[str]:
    """``link: host`` for every static-link endpoint the lab did not load.

    The implicit hop edges end on ``local``, which is a builtin and never a
    lab host, so it is not a dangling end.
    """
    return [
        f"{link.id}: {end.host}"
        for link in lab.static_links()
        for end in (link.a, link.b)
        if end.host != BUILTIN_LOCAL_HOST_ID and end.host not in lab.hosts
    ]


def lab_data_path(tech: str = "tech1") -> Path:
    """Path to a tech's lab file (default the primary ``tech1`` lab, the bed's cell).

    A tech's hand-written ``lab.json`` when it has one, else its Jsonnet entry
    ``lab.jsonnet``: ``tech1`` is the entry (its Ubuntu VMs come from one
    function), ``tech2`` and ``tech1-inventory`` are JSON (``tech1-inventory``'s
    ``lab.jsonnet`` is its templated twin, read by its own test). Never read the
    file as raw JSON: :func:`lab_document` is its content.
    """
    written = _LAB_DATA_DIR / tech / "lab.json"
    return written if written.is_file() else _LAB_DATA_DIR / tech / "lab.jsonnet"


def lab_document(tech: str = "tech1") -> dict[str, Any]:
    """A tech's lab document as plain decoded JSON: what ``json.loads`` of a ``lab.json`` gives.

    A Jsonnet entry is rendered as the bed scripts render the cell
    (:func:`scripts._lab_document.cell_render_inputs`, through
    :func:`otto.labs.documents.rendered_data`, the render the one reader
    reads), so the document is the one otto loads, its passwords plain
    strings rather than the reader's ``SecretStr``: a fixture copies,
    rewrites and dumps it.
    """
    path = lab_data_path(tech)
    document = json.loads(_document_text(path))
    assert isinstance(document, dict), f"{path} is not a lab document"
    return document


_CHECKED_IN_TEXT: dict[Path, str] = {}
"""The checked-in cells' documents as JSON text, by path: each read once per process."""


def _document_text(path: Path) -> str:
    """*path*'s document as JSON text, kept as text so every caller decodes its own copy.

    A cell checked in under :data:`_CHECKED_IN_LAB_DATA` is read (a Jsonnet
    entry rendered) once per process and served by path from then on, with
    no freshness check: nothing edits ``tests/_fixtures/lab_data`` during a
    run. No guard enforces that: the root conftest's only write guard on the
    checkout is the ``__pycache__`` check on ``src/otto``, and no conftest
    watches the fixture trees' contents or mtimes. A test that must change a
    cell writes its own copy, which is any other path. The one render is
    also under the first caller's view (working directory, otto home, user
    settings): the checked-in cells import nothing those name.

    Any other path, such as a test's scratch cell (``_LAB_DATA_DIR``
    monkeypatched to a temporary tree), is read fresh on every call and
    never kept, so an edit to the entry, to a file it imports, or to the
    protection context is seen at the next call. A failed read is never kept.
    """
    if not path.is_relative_to(_CHECKED_IN_LAB_DATA):
        return _read_document_text(path)
    text = _CHECKED_IN_TEXT.get(path)
    if text is None:
        text = _CHECKED_IN_TEXT[path] = _read_document_text(path)
    return text


def _read_document_text(path: Path) -> str:
    """*path*'s document as JSON text, read now: a Jsonnet entry rendered as the bed does."""
    from otto.labs.documents import rendered_data
    from scripts._lab_document import cell_render_inputs

    render = cell_render_inputs(path)
    if render is None:
        return path.read_text()
    return json.dumps(rendered_data(path, render))


def tech1_document() -> dict[str, Any]:
    """``tech1``'s lab document, rendered from its ``lab.jsonnet`` (:func:`lab_document`)."""
    return lab_document("tech1")


def tech1_lab_source() -> str:
    """The ``[[lab.sources]]`` table a test project reads the bed's cell, ``tech1``, through.

    ``tech1`` is a Jsonnet entry, so its source is ``backend = "jsonnet"``
    over the cell's directory (which holds ``lab.jsonnet``), by absolute path.
    One spelling, so no project names the cell as JSON, built by the one
    ``[[lab.sources]]`` builder (:func:`tests._fixtures.settings_toml.jsonnet_source`).

    A project that reads it also loads the shared ``custom_hosts`` package,
    which registers the frame and the login proxy the cell's hosts name:
    ``make_project(..., custom_hosts=True)``.
    """
    from tests._fixtures.settings_toml import jsonnet_source

    return jsonnet_source(paths=[str(BED_LAB_DIR)])


def load_tech_lab(labnames: "str | list[str]", tech: str = "tech1", **kwargs: Any) -> Any:
    """Load *labnames* from a tech's lab file, as the bed scripts load the cell.

    :func:`scripts._lab_document.load_cell_lab`: ``load_lab(search_paths=[file])``,
    which renders a Jsonnet entry under its default view. *kwargs* go to
    :func:`otto.labs.loader.load_lab` (``preferences=``, say).
    """
    from scripts._lab_document import load_cell_lab

    return load_cell_lab(lab_data_path(tech), labnames, **kwargs)


_ELEMENT_KEYS = ("element", "element_id")


def element_of(flat: dict[str, Any]) -> Element:
    """The element a flat v1-style host dict names (see :func:`flat_hosts`)."""
    return Element(name=flat["element"], id=flat.get("element_id"))


def entry_of(flat: dict[str, Any]) -> dict[str, Any]:
    """*flat* without its element keys — the host entry the factory takes."""
    return {k: v for k, v in flat.items() if k not in _ELEMENT_KEYS}


def _flat_record(ne: str, tech: str) -> dict[str, Any]:
    """The one flat record of fixture element ``ne`` — a single parse of the file.

    The shared lookup behind :func:`element_for`, :func:`host_data` and
    :func:`make_host`, so a caller that wants both halves of an entry reads the
    file once instead of once per half.
    """
    for flat in flat_hosts(tech):
        if flat["element"] == ne:
            return flat
    raise KeyError(f"NE {ne!r} not found in {lab_data_path(tech)}")


def element_for(ne: str, tech: str = "tech1") -> Element:
    """The :class:`~otto.host.element.Element` of fixture element ``ne``."""
    return element_of(_flat_record(ne, tech))


def host_data(ne: str, tech: str = "tech1") -> dict[str, Any]:
    """The host entry of fixture element ``ne`` as the factory takes it — no element keys.

    ``element``/``element_id`` are stripped: they are the element's, and the
    factory takes it as :func:`element_for`'s ``Element``. There is no ``labs``
    either (``HostSpec`` forbids it). ``resources`` comes through when the host
    entry declares one — since spec 2026-08-28 three-level-reservations a v2
    entry may, and ``tech1``'s ``test2`` does; a v1-shaped round-trip through
    :func:`lab_json_v2` instead hoists it to the lab level, which is v1's own
    semantics. Callers that need membership want :func:`flat_hosts` with
    ``with_labs=True``.
    """
    return entry_of(_flat_record(ne, tech))


def host_data_as(ne: str, login: "str | None" = None, tech: str = "tech1") -> dict[str, Any]:
    """:func:`host_data` with *login*'s cred moved to the front of ``creds``.

    A protocol logs in as the first cred that applies to it
    (``RemoteHost.creds``), so this is how a test lands a host's session on
    one of the users its lab entry declares. ``None`` keeps the lab's order.
    A *login* the entry does not hold raises, rather than quietly logging in
    as someone else.
    """
    entry = host_data(ne, tech)
    if login is None:
        return entry
    creds = list(entry.get("creds", []))
    chosen = [c for c in creds if c.get("login") == login]
    if not chosen:
        raise ValueError(f"host {ne!r} has no login {login!r} in its lab entry")
    return {**entry, "creds": chosen + [c for c in creds if c.get("login") != login]}


def ssh_host_data_as(ne: str, login: "str | None" = None, tech: str = "tech1") -> dict[str, Any]:
    """:func:`host_data_as`, pinned to ``ssh`` and ``scp``.

    For the proxy-user tests (the app-shell and login-proxy e2e, their
    stability twins): their host used to be an inline entry with no menus,
    which every guest built as ssh and scp, while test2's own entry leads
    with telnet and nc. The pin keeps them on the transport they were
    written for, on every guest.
    """
    return {**host_data_as(ne, login, tech), "term": "ssh", "transfer": "scp"}


def lab_json_v2(
    hosts: Iterable[dict[str, Any]],
    links: Iterable[dict[str, Any]] = (),
    *,
    declare_labs: bool = True,
) -> dict[str, Any]:
    """Wrap flat v1-style host dicts into a v2 lab.json document.

    The flat dict is this writer's INPUT shape, not what the factory takes —
    the factory takes a host entry plus an :class:`~otto.host.element.Element`
    (:func:`host_data` and :func:`element_for`).

    Hoists ``labs`` onto the element and ``resources`` into the ``labs`` table
    (union per lab), grouping hosts that share ``(element, element_id)``. A host
    with no ``labs`` gets an inert ``__unreachable__`` pattern (v2 forbids empty
    membership) so it still parses but joins nothing.

    With ``declare_labs=False`` the document carries NO ``labs`` table (elements
    and links only) — what a MEMBER file of a multi-file source looks like, since
    within one source a lab declared in two files is an error (spec §2.4).

    Raises ``ValueError`` when two hosts of one ``(element, element_id)`` group
    carry different ``labs``: v2 assigns membership per ELEMENT (spec §7), so
    such a v1 fixture has no v2 spelling. Taking the first host's list would
    silently drop the others from their labs, and every downstream "host X is
    not in lab Y" assertion would then pass for the wrong reason.
    """
    labs: dict[str, dict[str, Any]] = {}
    elements: dict[tuple[str, Any], dict[str, Any]] = {}
    for h in hosts:
        key = (h["element"], h.get("element_id"))
        host_labs = list(h.get("labs", []))
        el = elements.setdefault(key, {"name": h["element"], "labs": host_labs, "hosts": []})
        if set(el["labs"]) != set(host_labs):
            raise ValueError(
                f"lab_json_v2: hosts of element {h['element']!r} (element_id "
                f"{h.get('element_id')!r}) disagree on 'labs': {el['labs']} vs {host_labs}. "
                f"v2 assigns membership per ELEMENT (spec §7) — give them distinct "
                f"'element'/'element_id' values, or the same labs."
            )
        if h.get("element_id") is not None:
            el["id"] = h["element_id"]
        # HOISTED_HOST_KEYS is the product's own list of what a v2 host entry
        # may not carry, so a writer built on it cannot drift from the validator.
        # ``resources`` is added back on top of it: since spec 2026-08-28
        # three-level-reservations a v2 host entry MAY carry its own, but this
        # helper's input is v1-shaped, and in v1 a host's resources aggregated
        # into the lab. Forwarding the key instead would leave the ``labs``
        # table empty and every migrated ``lab.resources`` assertion would pass
        # for the wrong reason. A test that wants element- or host-level
        # resources writes the v2 shape directly.
        el["hosts"].append(
            {k: v for k, v in h.items() if k not in _V1_HOISTED_KEYS},
        )
        for lab in h.get("labs", []):
            entry = labs.setdefault(lab, {"resources": []})
            entry["resources"].extend(
                r for r in h.get("resources", []) if r not in entry["resources"]
            )
    for el in elements.values():
        if not el["labs"]:
            el["labs"] = ["__unreachable__"]
    doc: dict[str, Any] = {"elements": list(elements.values()), "links": list(links)}
    if declare_labs:
        return {"labs": labs, **doc}
    return doc


def write_lab_json(
    path: Path,
    hosts: Iterable[dict[str, Any]],
    links: Iterable[dict[str, Any]] = (),
    *,
    declare_labs: bool = True,
) -> Path:
    """Write ``lab_json_v2(hosts, links)`` to *path* (a ``lab.json``); return it.

    ``declare_labs`` is forwarded: ``False`` writes a member-only document (no
    ``labs`` table), which is what the second and later files of ONE source
    must be — see :func:`lab_json_v2` for both keywords' rules.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(lab_json_v2(hosts, links, declare_labs=declare_labs)))
    return path


def flatten_lab_doc(doc: dict[str, Any], *, with_labs: bool = False) -> list[dict[str, Any]]:
    """Every host of an already-parsed v2 document as a flat v1-style dict.

    The reader half of :func:`lab_json_v2`, for the sites that hold a document
    rather than a tech name — a file the test itself wrote, or one found by
    walking a tree. The flat dict is that writer's input shape; a caller that
    wants what the FACTORY takes wants :func:`host_data` plus
    :func:`element_for`. :func:`flat_hosts` is this over a fixture's
    ``lab.json``; see it for what the flat dict does and does not carry.
    """
    declared = sorted(doc.get("labs", {}))
    out: list[dict[str, Any]] = []
    for el in doc.get("elements", []):
        labs = [n for n in declared if any(re.fullmatch(p, n) for p in el["labs"])]
        for h in el["hosts"]:
            flat = {**h, "element": el["name"]}
            if el.get("id") is not None:
                flat["element_id"] = el["id"]
            if with_labs:
                flat["labs"] = labs
            out.append(flat)
    return out


def flat_hosts(tech: str = "tech1", *, with_labs: bool = False) -> list[dict[str, Any]]:
    """Every host of a tech's v2 lab.json as a flat v1-style dict.

    ``element``/``element_id`` are stamped back on from the element, so the
    result round-trips through :func:`lab_json_v2` — it is the v1 SHAPE, not
    what :func:`otto.host.factory.create_host_from_dict` takes (that is
    :func:`host_data` plus :func:`element_for`). No ``labs`` (``HostSpec``
    forbids it); a host entry's own ``resources`` DOES come through, because a
    v2 entry may carry one and ``tech1``'s ``test2`` does (the element's and
    the lab's are not folded in — this is the entry, not the built host). Pass
    ``with_labs=True`` for the membership readers, which adds the list of
    DECLARED lab names the element's patterns match, so membership reads as it
    did on v1 entries.
    """
    return flatten_lab_doc(lab_document(tech), with_labs=with_labs)


def make_host(ne: str, **kwargs: Any) -> UnixHost:
    """Build a UnixHost from lab data with optional field overrides.

    The entry's ``netem_capable`` is carried, so a bed link test impairs the
    hosts the bed flags; a caller's ``netem_capable=`` overrides it.
    """
    flat = _flat_record(ne, "tech1")  # one parse, both halves
    data = entry_of(flat)
    fields: dict[str, Any] = {
        "ip": data["ip"],
        "element": element_of(flat),
        "creds": [Cred(**c) for c in data["creds"]],
        "board": data.get("board"),
        "is_virtual": data.get("is_virtual", False),
        "netem_capable": data.get("netem_capable", False),
    }
    return UnixHost(**{**fields, **kwargs})


def host_data_console(ne: str, tech: str = "tech1") -> ConsoleOptions:
    """The runtime ``ConsoleOptions`` a lab entry's ``console_options`` table builds."""
    from otto.host.option_specs import ConsoleOptionsSpec

    return ConsoleOptionsSpec(**host_data(ne, tech)["console_options"]).to_runtime()


def make_console_host(ne: str, **kwargs: Any) -> UnixHost:
    """Build *ne* on the ``console`` term, registered in a lab beside its console server.

    ``make_host`` carries no ``console_options`` and no lab, and the console
    term resolves its server (``console_options.server``) through the host's
    lab back-reference. Defaults: the entry's ``console_options``, the
    ``shell`` transfer (the only one that runs on the single session) and
    the entry's creds; any keyword overrides them.
    """
    from otto.labs.loader import Lab

    flat = _flat_record(ne, "tech1")
    data = entry_of(flat)
    fields: dict[str, Any] = {
        "ip": data["ip"],
        "element": element_of(flat),
        "creds": [Cred(**c) for c in data["creds"]],
        "board": data.get("board"),
        "is_virtual": data.get("is_virtual", False),
        "valid_terms": data["valid_terms"],
        # The lab entry's menu does not list ``shell`` (its unix transfers
        # all have a daemon), but the console's single session is where a
        # ``shell`` transfer runs, so the helper's default adds it.
        "valid_transfers": ["shell", *data.get("valid_transfers", [])],
        "term": "console",
        "transfer": "shell",
        "console_options": host_data_console(ne),
        **kwargs,
    }
    host = UnixHost(**fields)
    lab = Lab(name=f"{ne}_console")
    lab.add_host(make_host(fields["console_options"].server))
    lab.add_host(host)
    return host


async def reset_console_line(ne: str) -> Result:
    """Bring *ne*'s console line to its login prompt, wherever it stands, with otto's own reset
    (:meth:`~otto.host.host.BaseHost.logout`), on a host built unprobed
    (:func:`make_console_host`): a probe would log in first, which a line already at a shell
    refuses. THE ONE RESET of a console line the test trees share."""
    host = make_console_host(ne)
    try:
        return await host.logout()
    finally:
        await host.close()


def json_lab_sources(
    root: Path, paths: list[Path], *, name: str = "fake"
) -> list[PendingLabSource]:
    """The ``[[lab.sources]]`` list a Project STAND-IN must carry.

    Project stand-ins (``SimpleNamespace``/``MagicMock``) that only set the old
    ``labs`` list model a ``Project`` that no longer exists: ``build_lab_sources``
    and the completion cache read :attr:`~otto.config.project.Project.lab_sources`,
    so such a double contributes no host source at all and silently completes
    nothing. One home for the shape, so the doubles cannot drift from what
    :func:`~otto.labs.sources.compile_lab_sources` actually produces for a project
    whose only host source is json files under *paths*.
    """
    return [
        PendingLabSource(
            backend="json",
            label=f"{name}/json#1",
            raw=FrozenMap.freeze_json(value={"paths": [str(p) for p in paths]}),
            origin=str(root / ".otto" / "settings.toml"),
            project_root=root,
        )
    ]


def built_json_source(root: Path, label: str, *files: Path, profiles: Any = None) -> Any:
    """A built ``[[lab.sources]]`` json source of project *label* at *root*, reading *files*.

    Prepared and built through the registered json backend, as
    :func:`~otto.labs.sources.build_lab_sources` builds it, so the source is
    the one a configuration gets. *profiles* is the
    :class:`~otto.host.os_profile.ProfileContext` its hosts resolve through;
    omitted, none. Returns the :class:`~otto.labs.LabSource`.
    """
    from otto.host.os_profile import ProfileContext
    from otto.labs import LabSource
    from otto.labs.registry import LAB_REPOSITORIES
    from otto.labs.sources import prepare_lab_sources

    (state,) = prepare_lab_sources(
        json_lab_sources(root, list(files), name=label),
        profiles=profiles if profiles is not None else ProfileContext.empty(),
    )
    assert state.prepared is not None
    return LabSource(
        label=state.pending.label,
        repository=LAB_REPOSITORIES.build(prepared=state.prepared),
        project_root=state.pending.project_root,
    )
