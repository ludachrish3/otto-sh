"""Generate JSON Schema for the user-edited otto files from the boundary models.

The schemas are a *generated* product of the live models and the host registry,
never a committed artifact — so they cannot drift from the code. The CLI
(:mod:`otto.cli.schema`) writes them to disk through :func:`write_schemas`, the one
writer; :func:`build_schemas` itself is pure (no I/O) so it is trivially testable
and importable.

Emitted documents (default):

- one self-contained file per *distinct* registered host spec
  (``unix-host``, ``embedded-host``, …) — one host entry, exactly as the host
  factory takes it,
- ``lab`` — the object schema for the whole v2 ``lab.json`` file: the ``labs``
  table (one :class:`~otto.models.lab.LabEntrySpec` per declared lab), the
  ``elements`` array (each :class:`~otto.models.lab.ElementSpec` wrapping its
  own ``hosts`` array, assembled from the registry with ``anyOf`` + an
  ``os_type`` discriminator hint), and a ``links`` array, plus the ``^_``
  comment-key escape on every layer whose model strips one,
- ``link`` — the schema for one ``lab.json`` ``links`` entry
  (:class:`~otto.models.link.LinkSpec`),
- ``settings`` — for a project's ``settings.toml``,
- ``user-settings`` — for the user settings file, ``~/.otto/settings.toml``,
  its ``[lab]`` table documented (see :func:`_user_settings_schema`),
- ``reservations`` — for the reservations JSON file,
- ``inventory`` — for the json inventory backend's file
  (:class:`~otto.models.inventory.InventoryRecord` per key),
- ``creds`` — for the json creds store's file
  (:class:`~otto.models.base.CredSpec` list per key, spec 2026-09-06 §5.2),
- ``monitor-meta`` — the monitor dashboard's internal chart/tab-layout model
  (:class:`~otto.models.monitor.MonitorMeta`); not user-edited and not served
  at any endpoint (it is reshaped into each session's ``SessionMeta`` for the
  ``monitor_sessions``/SSE wire — see :func:`otto.monitor.export.session_meta`),
  it feeds the web dashboard's generated TS types (``scripts/gen_web_types.sh``).
- ``monitor-export`` — the versioned historical export document
  (:class:`~otto.models.monitor.MonitorExport`, ``format: 1``); not
  user-edited, it feeds the web dashboard's generated TS types like
  ``monitor-meta``. It also carries an otherwise-unreferenced ``$defs`` entry
  for :class:`~otto.models.monitor.MonitorSessionFragment` (the live SSE wire
  model, spec 2026-07-12) — see :func:`_monitor_export_schema` — so that
  ``web/src/api/export.gen.ts`` gets a ``MonitorSessionFragment`` TS type
  built from the *same* ``MetricRecord``/``EventRecord``/``LogEventRecord``/
  ``SessionMeta`` ``$defs`` the export document already reaches, rather than
  a second, duplicate set of interfaces from a second schema document. The
  fragment is deliberately NOT reachable from the document's own
  ``properties``/``required`` — it is not part of the on-disk export format,
  and folding it in there would risk exactly the export-schema drift the
  ``format:1`` payload guards against.
"""

import dataclasses
import json
import re
from pathlib import Path
from typing import Any

from pydantic.json_schema import models_json_schema

from ..host.connections import TERM_BACKENDS
from ..host.inventory_ref import inventory_reference_schema
from ..host.os_profile import registered_host_specs
from ..host.specs import HostSpec
from ..host.transfer import TRANSFER_BACKENDS
from ..link.impairer import IMPAIRERS, build_impairer
from ..version import get_version
from .base import CredSpec
from .inventory import (
    FILLABLE_INVENTORY_FIELDS,
    INVENTORY_V2_FORMAT,
    InventoryInstance,
    InventoryRecord,
)
from .lab import ElementSpec, LabEntrySpec
from .link import LinkSpec
from .monitor import (
    EventCreateBody,
    EventRevertBody,
    EventUpdateBody,
    MonitorExport,
    MonitorMeta,
    MonitorSessionFragment,
    MonitorSourceFrame,
    MonitorSourceState,
    SourceSavedBody,
)
from .settings import ReservationFile, SettingsModel, UserLabConfigSpec, UserSettingsModel

_SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"
_ID_BASE = "https://otto-sh.readthedocs.io/schemas"


def _stem(spec_cls: type) -> str:
    """File stem for a host spec class: ``UnixHostSpec`` -> ``unix-host``.

    Handles runs of capitals too (``ACMEHostSpec`` -> ``acme-host``), so a
    contrib author's custom spec name still yields a clean stem.
    """
    name = re.sub(r"Spec$", "", spec_cls.__name__)  # UnixHost
    name = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1-\2", name)  # ACMEHost -> ACME-Host
    name = re.sub(r"([a-z\d])([A-Z])", r"\1-\2", name)  # UnixHost -> Unix-Host
    return name.lower()  # unix-host


def _decorate(doc: dict[str, Any], stem: str, title: str) -> dict[str, Any]:
    """Add the dialect / id / title / otto-version metadata to a generated schema doc.

    ``doc`` is spread first so the metadata wins — ``model_json_schema()``
    emits its own ``title`` (the class name), which we deliberately override
    with the friendly one.

    ``x-otto-version`` stamps the otto that generated the document (spec §12).
    Schemas are written once, at ``otto init``, and then drift as otto is
    upgraded; the stamp is what lets ``otto init``'s doctor say *which* otto
    wrote the file on disk instead of a bare "differs". ``x-`` prefixed, so
    every JSON Schema dialect ignores it as an annotation.
    """
    return {
        **doc,
        "$schema": _SCHEMA_DIALECT,
        "$id": f"{_ID_BASE}/{stem}.schema.json",
        "title": title,
        "x-otto-version": get_version(),
    }


def _allow_comment_keys(schema: dict[str, Any]) -> None:
    """Allow ``_``-prefixed keys on an entry schema, mirroring the runtime strip.

    :func:`~otto.models.base.strip_comment_keys` (every spec's ``before`` validator) drops
    ``_``-prefixed keys before validation (the JSON comment idiom), so the
    emitted schema must not squiggle them — `otto init` itself scaffolds a
    host-level ``_comment``.
    """
    schema.setdefault("patternProperties", {})["^_"] = {}


def _scalar_or_list_with_enum(prop: dict[str, Any], names: list[str]) -> dict[str, Any]:
    """Rebuild a menu property's schema to accept a scalar **or** an array of registry enum names.

    The model coerces a scalar to a one-element list (``_coerce_menu``), so a lab
    author may write ``valid_transfers = "scp"`` or ``["scp", "sftp"]``; the
    generated schema mirrors both, each branch carrying the same ``enum``.
    """
    meta = {k: v for k, v in prop.items() if k not in ("type", "items", "anyOf")}
    return {
        **meta,
        "anyOf": [
            {"type": "string", "enum": names},
            {"type": "array", "items": {"type": "string", "enum": names}},
        ],
    }


def _inject_selector_enums(schema: dict[str, Any], spec_cls: type[HostSpec]) -> None:
    """Rewrite the ``valid_*`` menus to a scalar-or-list ``anyOf`` schema, in place.

    The schema is generated after init modules load, so the enum includes
    custom per-project backends as well as the built-ins — strictly better than the
    old static ``Literal``. All three axes are filtered to the spec's host
    family via ``_host_family`` (terms through ``TERM_BACKENDS``, transfers
    through ``TRANSFER_BACKENDS``, impairers through ``IMPAIRERS``, each
    backend declaring its own ``host_families``). No-op for a spec that
    declares none of the fields. The scalar ``term``/``transfer``/``impairer``
    pins are nullable optional strings; their schema is left as pydantic
    generates it.
    """
    props = schema.get("properties")
    if not isinstance(props, dict):
        return
    family = getattr(spec_cls, "_host_family", None)
    if "valid_terms" in props:
        names = sorted(
            n
            for n, e in TERM_BACKENDS.raw_items()
            if family is None or family in e.metadata.host_families
        )
        props["valid_terms"] = _scalar_or_list_with_enum(props["valid_terms"], names)
    if "valid_transfers" in props:
        names = sorted(
            n
            for n, e in TRANSFER_BACKENDS.raw_items()
            if family is None or family in e.metadata.host_families
        )
        props["valid_transfers"] = _scalar_or_list_with_enum(props["valid_transfers"], names)
    if "valid_impairers" in props:
        names = sorted(
            n
            for n in IMPAIRERS.names()
            if family is None or family in build_impairer(name=n).host_families
        )
        props["valid_impairers"] = _scalar_or_list_with_enum(props["valid_impairers"], names)


def _inject_interface_shorthand(schema: dict[str, Any]) -> None:
    """Rewrite ``interfaces`` to accept a bare IP string per entry, in place.

    ``HostSpec._coerce_interface_shorthand`` is a ``mode="before"`` validator
    (so it's invisible to pydantic's schema generation) that accepts
    ``{"eth0": "10.0.0.5"}`` as shorthand for ``{"eth0": {"ip": "10.0.0.5"}}``.
    Mirrors ``_inject_selector_enums``'s scalar-or-... rewrite pattern: each
    value in the ``interfaces`` map may be a bare string or an
    :class:`~otto.host.specs.InterfaceSpec` object. No-op for a spec without
    an ``interfaces`` property.
    """
    props = schema.get("properties")
    if not isinstance(props, dict) or "interfaces" not in props:
        return
    ref = props["interfaces"].get("additionalProperties")
    if not isinstance(ref, dict):
        return
    props["interfaces"]["additionalProperties"] = {"anyOf": [{"type": "string"}, ref]}


def _allow_inventory_reference(doc: dict[str, Any]) -> None:
    """Let a referenced entry state ``inventory`` INSTEAD of the fields a record fills (spec §5).

    ``lab.json`` is a SUPERSET of what a host spec validates: an entry with
    ``"inventory": "<key>"`` carries no ``ip`` — nor any other field the
    inventory supplies — because those arrive from the inventory record, and
    the loader joins the two (:func:`otto.inventory.resolve_host_entry`)
    before the spec ever sees the dict. Without this, the schema an editor
    validates ``lab.json`` against would red-underline every referenced entry
    in a file otto loads perfectly.

    Expressed as a CHOICE, not by dropping the requirement: the fields leave
    the top-level ``required`` list but come back as one arm of an
    ``anyOf`` whose other arm is ``inventory``. An entry with neither an
    address nor a reference is still an error, and the arm restores the FULL
    ``required`` list, not just ``ip``: an inline entry still needs every
    field its spec requires — which is the whole value of the schema in an
    editor.
    """
    required = doc.get("required")
    if not isinstance(required, list) or "inventory" not in doc.get("properties", {}):
        return
    inline_only = [name for name in required if name not in FILLABLE_INVENTORY_FIELDS]
    if inline_only == required:
        return  # nothing here the inventory could fill; a reference changes nothing
    doc["required"] = inline_only
    # `allOf`-wrapped and appended rather than assigned to `anyOf`: the
    # per-spec transforms above are free to introduce one of their own, and
    # a sibling `anyOf` would silently replace it.
    #
    # The reference arm constrains the VALUE, not just the key, because JSON
    # Schema's `required` means PRESENT — not present and useful. Without the
    # `properties` clause, `{"inventory": null}` and `{"inventory": ""}` both
    # satisfy it and validate a document otto REFUSES at load: ``null`` is
    # "references nothing" (R7), so the entry is inline and still owes an
    # ``ip``, and the empty string is an ``InventoryError``. Both failed this
    # schema on the missing ``ip`` before the relaxation, so omitting this
    # would widen a hole rather than open the intended one. The value schema
    # is the normalizer's own (the field property states its nullable form),
    # so the schema accepts exactly the bare and qualified forms the loader
    # does.
    doc.setdefault("allOf", []).append(
        {
            "anyOf": [
                {"required": list(required)},
                {
                    "required": ["inventory"],
                    "properties": {"inventory": inventory_reference_schema(nullable=False)},
                },
            ]
        }
    )


def _host_entries_schema(
    distinct: list[type[HostSpec]], names: dict[str, type[HostSpec]]
) -> dict[str, Any]:
    """Build the schema for one element's ``hosts`` array.

    Uses ``anyOf`` over the distinct specs with a shared ``$defs`` and an
    ``os_type`` discriminator mapping covering every registered name.
    """
    defs_map, top = models_json_schema(
        [(s, "validation") for s in distinct],
        ref_template="#/$defs/{model}",
    )
    for s in distinct:
        key = defs_map[(s, "validation")]["$ref"].rsplit("/", 1)[-1]
        if key in top["$defs"]:
            _inject_selector_enums(top["$defs"][key], s)
            _inject_interface_shorthand(top["$defs"][key])
            _allow_inventory_reference(top["$defs"][key])
            _allow_comment_keys(top["$defs"][key])
    return {
        "type": "array",
        "items": {
            "anyOf": [defs_map[(s, "validation")] for s in distinct],
            "discriminator": {
                "propertyName": "os_type",
                "mapping": {
                    name: defs_map[(spec, "validation")]["$ref"] for name, spec in names.items()
                },
            },
        },
        "$defs": top["$defs"],
    }


def _dedupe_chart_map(doc: dict[str, Any]) -> None:
    """Collapse two models' identical inline ``chart_map`` schemas into one ``$defs/ChartMap``.

    ``SessionRecord`` and ``MonitorSessionFragment`` both declare a plain
    ``chart_map: dict[str, str]`` (see
    :class:`~otto.models.monitor.SessionRecord`,
    :class:`~otto.models.monitor.MonitorSessionFragment`) — pydantic only
    hoists a field's schema to ``$defs`` for a *named* nested model, never for
    a plain generic like ``dict[str, str]``, so each occurrence is inlined
    separately even though they are byte-identical. ``json-schema-to-typescript``
    then has no ``$ref`` telling it these are the same type, so it synthesizes
    two names for two structurally-identical objects: ``ChartMap`` and
    ``ChartMap1`` (spec 2026-07-10 — cosmetic, but real drift-gate noise every
    time either model's schema shifts nearby).

    The clean fix would promote ``chart_map`` to a real shared submodel type —
    but that changes its RUNTIME type from a plain ``dict`` to a pydantic model
    everywhere it's read or written (``otto/monitor/export.py``,
    ``otto/monitor/db.py``, ``otto/monitor/store.py``, ``otto/monitor/collector.py``,
    ``otto/monitor/broadcast.py``, ``otto/monitor/server.py`` and their
    tests), which is a lot of surface for a cosmetic TS naming fix. So
    this rewrites the OUTPUT schema only, post pydantic generation — same
    surgery ``_monitor_export_schema`` already does to fold in the fragment's
    ``$defs`` — leaving both fields' Python type exactly as ``dict[str, str]``.
    """
    defs = doc.setdefault("$defs", {})
    chart_map_schema = defs.get("SessionRecord", {}).get("properties", {}).get("chart_map")
    if not isinstance(chart_map_schema, dict) or "$ref" in chart_map_schema:
        return  # nothing to dedupe against, or already deduped
    defs.setdefault("ChartMap", chart_map_schema)
    for owner in ("SessionRecord", "MonitorSessionFragment"):
        props = defs.get(owner, {}).get("properties", {})
        if "chart_map" in props:
            props["chart_map"] = {"$ref": "#/$defs/ChartMap"}


def _monitor_export_schema() -> dict[str, Any]:
    """Build the ``monitor-export`` document, plus an unreachable fragment ``$defs`` entry.

    The document is :class:`MonitorExport`'s schema with one addition: a
    ``$defs`` entry for :class:`~otto.models.monitor.MonitorSessionFragment`.
    The fragment reuses ``MetricRecord``/``EventRecord``/``LogEventRecord``/
    ``SessionMeta`` verbatim, so its own ``$defs`` (from a standalone
    ``model_json_schema()`` call) are already present under those same keys
    in the export document's ``$defs`` — ``setdefault`` below is a no-op in
    practice. It is kept as a no-clobber guard, not an early-warning
    tripwire: ``dict.setdefault`` only ever *adds* a key that is missing —
    for a key already present (the expected case here) it leaves the
    document's own value untouched and silently discards the fragment's.
    So a future divergence would NOT show up as a visible schema
    difference; it would be resolved silently, always in the document's
    favor, protecting the ``properties`` that reference these ``$defs``
    from being altered by a value pulled in from the fragment's copy.
    Nothing in the document's own ``properties`` references the
    ``MonitorSessionFragment`` def, by design (see the module docstring);
    ``json-schema-to-typescript --unreachableDefinitions`` (see
    ``scripts/gen_web_types.sh``) still emits a type for it.
    """
    doc = MonitorExport.model_json_schema()
    frag = MonitorSessionFragment.model_json_schema()
    frag_defs = frag.pop("$defs", {})
    defs = doc.setdefault("$defs", {})
    for key, value in frag_defs.items():
        defs.setdefault(key, value)
    defs["MonitorSessionFragment"] = frag
    for body_model in (
        EventCreateBody,
        EventUpdateBody,
        EventRevertBody,
        MonitorSourceState,
        MonitorSourceFrame,
        SourceSavedBody,
    ):
        body = body_model.model_json_schema()
        for key, value in body.pop("$defs", {}).items():
            defs.setdefault(key, value)
        defs[body_model.__name__] = body
    _dedupe_chart_map(doc)
    return doc


def _inventory_schema() -> dict[str, Any]:
    """Build the json inventory backend's file schema: either document format (spec §9.1, §11).

    Mirrors :func:`~otto.inventory.json_backend.parse_discovery_document`:
    a top-level ``$format`` holding a string selects the versioned document
    (``otto.inventory.v2``: ``records`` and ``instances`` maps, nothing else),
    and anything else is the flat ``{key: InventoryRecord}`` document, where a
    ``$format`` key holding a record is a host. ``$schema`` is the
    editor-wiring string; ``_``-prefixed keys are comment space at the top
    level, in each map and in each record and instance, mirroring what the
    parser skips and the models strip.
    """
    record = InventoryRecord.model_json_schema(ref_template="#/$defs/{model}")
    _inject_interface_shorthand(record)
    _allow_comment_keys(record)
    defs = record.pop("$defs", {})
    defs["InventoryRecord"] = record
    instance = InventoryInstance.model_json_schema(ref_template="#/$defs/{model}")
    _allow_comment_keys(instance)
    # Mirror the model's refusal of a key repeated in one list.
    instance["properties"]["members"]["uniqueItems"] = True
    instance["properties"]["roles"]["additionalProperties"]["uniqueItems"] = True
    instance["properties"]["roles"]["propertyNames"] = {"minLength": 1}
    defs["InventoryInstance"] = instance

    def _map_of(model: str) -> dict[str, Any]:
        return {
            "type": "object",
            "patternProperties": {"^_": {}},
            "additionalProperties": {"$ref": f"#/$defs/{model}"},
        }

    flat = {
        "type": "object",
        "properties": {"$schema": {"type": "string"}},
        "patternProperties": {"^_": {}},
        "additionalProperties": {"$ref": "#/$defs/InventoryRecord"},
    }
    v2 = {
        "type": "object",
        "required": ["$format"],
        "properties": {
            "$schema": {"type": "string"},
            "$format": {"const": INVENTORY_V2_FORMAT},
            "records": _map_of("InventoryRecord"),
            "instances": _map_of("InventoryInstance"),
        },
        "patternProperties": {"^_": {}},
        "additionalProperties": False,
    }
    return {
        "if": {
            "type": "object",
            "required": ["$format"],
            "properties": {"$format": {"type": "string"}},
        },
        "then": v2,
        "else": flat,
        "$defs": defs,
    }


def _creds_schema() -> dict[str, Any]:
    """Build the json creds store's file schema: ``{key: [CredSpec, ...]}`` (spec 2026-09-06 §5.2).

    ``$schema`` and ``_``-prefixed top-level keys are comment space, mirroring
    ``parse_creds_document``. Entries are the lab file's own ``CredSpec`` —
    the same shape in every creds layer — and take no comment keys, because
    ``CredSpec`` strips none at load.
    """
    entry = CredSpec.model_json_schema(ref_template="#/$defs/{model}")
    defs = entry.pop("$defs", {})
    defs["CredSpec"] = entry
    return {
        "type": "object",
        "properties": {"$schema": {"type": "string"}},
        "patternProperties": {"^_": {}},
        "additionalProperties": {"type": "array", "items": {"$ref": "#/$defs/CredSpec"}},
        "$defs": defs,
    }


def _user_settings_schema() -> dict[str, Any]:
    """Build the user settings file's schema, its ``[lab]`` table documented.

    :class:`~otto.models.settings.UserSettingsModel` keeps ``lab`` raw, so a
    mistake in a lab source no project references cannot fail a load; the
    table is judged by :class:`~otto.models.settings.UserLabConfigSpec` only
    when a project references one of its sources. The schema documents that
    shape anyway, so an editor flags the mistake as it is typed. Runtime
    behaviour does not change. The one rule the schema cannot state is that
    the sources' names are unique in the file.
    """
    doc = UserSettingsModel.model_json_schema(ref_template="#/$defs/{model}")
    lab = UserLabConfigSpec.model_json_schema(ref_template="#/$defs/{model}")
    defs = {**doc.pop("$defs", {}), **lab.pop("$defs", {})}
    defs["UserLabConfigSpec"] = lab
    doc["properties"]["lab"] = {
        "$ref": "#/$defs/UserLabConfigSpec",
        "description": "[[lab.sources]]: the user's named lab sources, which a project "
        'references with key = "<name>".',
    }
    doc["$defs"] = defs
    return doc


def _lab_schema(distinct: list[type[HostSpec]], names: dict[str, type[HostSpec]]) -> dict[str, Any]:
    """Build the v2 ``lab.json`` object schema.

    Assembles the ``labs`` table (keyed by lab name, each value a
    :class:`~otto.models.lab.LabEntrySpec`), the ``elements`` array (each
    :class:`~otto.models.lab.ElementSpec`, its ``hosts`` property swapped for
    the registry-assembled ``anyOf`` — the model itself types them as plain
    ``dict``s and validates them later, through the specs), the ``links``
    array, a top-level ``$schema`` string property (editor wiring), and the
    ``_`` comment-key escape on every layer that strips one.
    """
    host_items = _host_entries_schema(distinct, names)
    element_doc = ElementSpec.model_json_schema(ref_template="#/$defs/{model}")
    _allow_comment_keys(element_doc)
    element_doc["properties"]["hosts"] = {
        "type": "array",
        "minItems": 1,
        "items": host_items["items"],
    }
    entry_doc = LabEntrySpec.model_json_schema(ref_template="#/$defs/{model}")
    _allow_comment_keys(entry_doc)
    link_doc = LinkSpec.model_json_schema(ref_template="#/$defs/{model}")
    _allow_comment_keys(link_doc)
    defs = {
        **host_items.pop("$defs", {}),
        **element_doc.pop("$defs", {}),
        **entry_doc.pop("$defs", {}),
        **link_doc.pop("$defs", {}),
    }
    defs["ElementSpec"] = element_doc
    defs["LabEntrySpec"] = entry_doc
    return {
        "type": "object",
        "properties": {
            "$schema": {"type": "string"},
            "labs": {
                "type": "object",
                "additionalProperties": {"$ref": "#/$defs/LabEntrySpec"},
                "patternProperties": {"^_": {}},
            },
            "elements": {"type": "array", "items": {"$ref": "#/$defs/ElementSpec"}},
            "links": {"type": "array", "items": link_doc},
        },
        "patternProperties": {"^_": {}},
        "additionalProperties": False,
        "$defs": defs,
    }


def build_schemas(*, builtins_only: bool = False) -> dict[str, dict[str, Any]]:
    """Return ``{stem: schema_document}`` for every generated schema.

    Reads whatever host classes are currently registered, so custom specs
    loaded via init modules are included automatically. With *builtins_only*,
    restrict the host schemas to the in-tree built-in types.
    """
    names = registered_host_specs(builtins_only=builtins_only)
    distinct: list[type[HostSpec]] = list(dict.fromkeys(names.values()))

    docs: dict[str, dict[str, Any]] = {}
    for spec in distinct:
        stem = _stem(spec)
        doc = spec.model_json_schema()
        _inject_selector_enums(doc, spec)
        _inject_interface_shorthand(doc)
        _allow_comment_keys(doc)
        docs[stem] = _decorate(doc, stem, f"otto {stem}")

    docs["lab"] = _decorate(_lab_schema(distinct, names), "lab", "otto lab.json")
    link_doc = LinkSpec.model_json_schema()
    _allow_comment_keys(link_doc)
    docs["link"] = _decorate(link_doc, "link", "otto link")
    docs["settings"] = _decorate(
        SettingsModel.model_json_schema(), "settings", "otto settings.toml"
    )
    docs["user-settings"] = _decorate(
        _user_settings_schema(), "user-settings", "otto user settings.toml"
    )
    docs["reservations"] = _decorate(
        ReservationFile.model_json_schema(), "reservations", "otto reservations"
    )
    docs["inventory"] = _decorate(_inventory_schema(), "inventory", "otto inventory.json")
    docs["creds"] = _decorate(_creds_schema(), "creds", "otto creds.json")
    docs["monitor-meta"] = _decorate(
        MonitorMeta.model_json_schema(),
        "monitor-meta",
        "Monitor dashboard chart/tab-layout model",
    )
    docs["monitor-export"] = _decorate(
        _monitor_export_schema(),
        "monitor-export",
        "Monitor historical export document",
    )
    return docs


SCHEMA_SUFFIX = ".schema.json"
SCHEMA_REMEDY = "re-run `otto init --schemas` or `otto schema export`"


@dataclasses.dataclass(frozen=True)
class SchemaWrite:
    """What :func:`write_schemas` did: the files it wrote and the orphans it deleted."""

    written: list[Path]
    pruned: list[Path]


def _is_otto_schemas_dir(out: Path) -> bool:
    """Return True for a project's ``.otto/schemas``, the directory otto owns outright."""
    resolved = out.resolve()
    return resolved.name == "schemas" and resolved.parent.name == ".otto"


def _carries_otto_stamp(path: Path) -> bool:
    """Return True when *path* parses to a JSON object carrying ``x-otto-version``."""
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):  # JSONDecodeError and UnicodeDecodeError are ValueErrors
        return False
    return isinstance(data, dict) and "x-otto-version" in data


def write_schemas(out: Path, *, builtins_only: bool = False) -> SchemaWrite:
    """Write every document :func:`build_schemas` returns into *out*, then prune orphans.

    An orphan is a ``*.schema.json`` this call did not write. In a project's
    ``.otto/schemas`` — otto-owned — every orphan is deleted, so the doctor's
    remedy for an orphaned schema actually clears it. In any other directory
    only orphans carrying otto's ``x-otto-version`` stamp are deleted: a
    user's own schema files there are never touched. Only regular files
    named ``*.schema.json`` are ever candidates.

    ``builtins_only=True`` writes fewer documents (no custom host types), so
    in ``.otto/schemas`` it also prunes the custom types' schemas: the writer
    writes exactly what it was asked for.
    """
    docs = build_schemas(builtins_only=builtins_only)
    out.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for stem, doc in docs.items():
        path = out / f"{stem}{SCHEMA_SUFFIX}"
        path.write_text(json.dumps(doc, indent=2) + "\n")
        written.append(path)
    emitted = {path.name for path in written}
    owned = _is_otto_schemas_dir(out)
    pruned: list[Path] = []
    for path in sorted(out.glob(f"*{SCHEMA_SUFFIX}")):
        if path.name in emitted or not path.is_file():
            continue
        if owned or _carries_otto_stamp(path):
            path.unlink()
            pruned.append(path)
    return SchemaWrite(written=written, pruned=pruned)


def _drift_problem(path: Path, data: object, doc: dict[str, Any], remedy: str) -> str:
    """Describe one on-disk schema that differs from the freshly generated one.

    An otto upgrade is the overwhelmingly common cause — schemas are written
    once, at ``otto init``, and then drift as otto moves on (spec 2026-08-27
    lab-definition-v2 §12) — so when the ``x-otto-version`` stamps disagree the
    problem names both versions rather than leaving the reader to wonder
    whether their own edit or their upgrade caused it. A file with no stamp
    (written by an otto from before the stamp existed) reads as
    ``<unstamped>``. *data* is whatever the file parsed to and need not be a
    JSON object at all, so it is probed defensively — a malformed-but-parsable
    schema is still just a problem line, never a traceback.
    """
    stamped = data.get("x-otto-version") if isinstance(data, dict) else None
    if stamped != doc["x-otto-version"]:
        return (
            f"{path}: generated by otto {stamped or '<unstamped>'}, "
            f"installed otto is {doc['x-otto-version']} — {remedy}"
        )
    return f"{path}: stale (differs from installed otto's models) — {remedy}"


def schema_drift(out: Path) -> list[str]:
    """Staleness doctor: regenerate in-memory and diff structurally against *out*.

    Parsed-JSON comparison (never bytes) so a reformatted-but-equal file stays
    green. Missing, differing, orphaned, and unparsable ``*.schema.json`` files
    each get a problem naming both remedies; a differing file is split by its
    ``x-otto-version`` stamp (see :func:`_drift_problem`). Mirrors the docs'
    "regenerate after upgrading otto" note, mechanically.
    """
    remedy = SCHEMA_REMEDY
    expected = build_schemas()
    on_disk = {p.name: p for p in out.glob(f"*{SCHEMA_SUFFIX}") if p.is_file()}
    problems: list[str] = []
    for stem, doc in expected.items():
        name = f"{stem}{SCHEMA_SUFFIX}"
        path = on_disk.pop(name, None)
        if path is None:
            problems.append(f"{out / name}: missing — {remedy}")
            continue
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError) as e:  # per-file resilience
            problems.append(f"{path}: unparsable ({e}) — {remedy}")
            continue
        if data != doc:
            problems.append(_drift_problem(path, data, doc, remedy))
    problems.extend(
        f"{path}: orphaned (installed otto emits no such schema) — {remedy}"
        for _, path in sorted(on_disk.items())
    )
    return problems
