"""The lab record: what a host's lab entry says about it, as plain data.

A host built from a lab entry keeps that entry and its validated spec on
:attr:`~otto.host.remote_host.RemoteHost.lab_entry`; :func:`host_record`
builds from them, on demand, the fields the entry set. A fact reference and
a compose adapter read a host through :func:`host_record` and an element
through :func:`element_record`, so both see the lab data under the names the lab file spells.

Nothing otto knows to be a secret is kept: a value under a secret key
(``password``, ``passphrase``) whatever its type, and a value of a pydantic
secret type, are removed wherever they are (a list that directly holds one is removed whole),
and so is everything at or under one of :data:`DENIED_PATHS`. What is left is
converted to plain data (tables, lists, strings, numbers, booleans, ``None``);
a value that cannot be is left out, as if the entry had not set it.
"""

import dataclasses
import enum
from collections.abc import Mapping, Sequence
from pathlib import PurePath
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .element import Element
    from .host import BaseHost
    from .specs import HostSpec

DENIED_PATHS: tuple[str, ...] = (
    "creds",
    "snmp.community",
    "power_control",
    "session_setup",
    "*_options.extra",
    "sftp_options.env",
    "ftp_options.ssl",
)
"""Dotted paths never recorded, each with everything beneath it. A leading
``*_options`` segment matches every options table."""


class _Dropped:
    """The marker for a value the record leaves out."""

    __slots__ = ()


_DROP = _Dropped()
_UNWRITTEN = object()


def _segment_matches(segment: str, part: str) -> bool:
    """Whether path *segment* matches pattern *part* (a leading ``*`` matches any prefix)."""
    if part.startswith("*"):
        return segment.endswith(part[1:])
    return segment == part


def secret_key_in(path: Sequence[str]) -> bool:
    """Return whether a segment of *path* is a key whose value is a secret (``password``)."""
    from ..models.base import is_secret_key  # lazy: the record module stays a leaf

    return any(is_secret_key(segment) for segment in path)


def denied(path: Sequence[str]) -> bool:
    """Return whether *path* is on or under a denied path, or passes through a secret key."""
    return secret_key_in(path) or under_denied_path(path)


def under_denied_path(path: Sequence[str]) -> bool:
    """Return whether *path* is on or under one of :data:`DENIED_PATHS`."""
    for pattern in DENIED_PATHS:
        parts = pattern.split(".")
        if len(path) >= len(parts) and all(
            _segment_matches(segment, part)
            for segment, part in zip(path[: len(parts)], parts, strict=True)
        ):
            return True
    return False


def _is_secret(value: object) -> bool:
    """Whether *value* is of a pydantic secret type (``SecretStr``, ``SecretBytes``, ``Secret``)."""
    from ..params import contains_secret_type  # lazy: only when a record is built

    return contains_secret_type(type(value))


def _project(value: object, written: object, path: tuple[str, ...]) -> object:
    """Return *value* cut down to what *written* named, schema objects flattened to tables.

    A pydantic model or dataclass keeps only the fields *written*'s keys name
    (each projected against its written value); written in a shorthand that
    is not a table, a model keeps the fields its validation set and a
    dataclass every field. A table and a list are projected item by item
    against the written table's item or the written list's item at the same
    position. Anything else is taken whole. A denied path is dropped.
    """
    import pydantic  # lazy: pydantic is a call-time import in the host package

    if denied(path):
        return _DROP
    if isinstance(value, pydantic.BaseModel):
        extra = value.model_extra or {}
        if isinstance(written, Mapping):
            names = [
                k
                for k in written
                if isinstance(k, str) and (k in type(value).model_fields or k in extra)
            ]
        else:
            names = sorted(value.model_fields_set)
        return _fields(value, names, written, path)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        all_names = [f.name for f in dataclasses.fields(value)]
        if isinstance(written, Mapping):
            names = [k for k in written if k in all_names]
        else:
            names = all_names
        return _fields(value, names, written, path)
    if isinstance(value, Mapping):
        out: dict[object, object] = {}
        for key, item in value.items():
            if isinstance(written, Mapping) and key not in written:
                continue  # added by a validator or a merge, never written
            under = written.get(key, _UNWRITTEN) if isinstance(written, Mapping) else _UNWRITTEN
            projected = _project(item, under, (*path, str(key)))
            if projected is not _DROP:
                out[key] = projected
        return out
    if isinstance(value, (list, tuple)):
        items = list(value)
        if isinstance(written, (list, tuple)):
            items = items[: len(written)]  # an item beyond the written list was not written
        projected_items: list[object] = []
        for i, item in enumerate(items):
            under = written[i] if isinstance(written, (list, tuple)) else _UNWRITTEN
            projected = _project(item, under, (*path, str(i)))
            if projected is _DROP:
                if not _is_schema_object(item):
                    return _DROP  # removed whole, so no value beside it shifts position
                projected = {}  # an emptied schema item keeps its place
            projected_items.append(projected)
        return projected_items
    return value


def _is_schema_object(value: object) -> bool:
    """Whether *value* is a pydantic model or dataclass instance (a schema table)."""
    import pydantic  # lazy: pydantic is a call-time import in the host package

    return isinstance(value, pydantic.BaseModel) or (
        dataclasses.is_dataclass(value) and not isinstance(value, type)
    )


def _fields(
    value: object, names: "Sequence[str]", written: object, path: tuple[str, ...]
) -> "dict[str, object] | _Dropped":
    """Project each named field of schema object *value* against its written value."""
    out: dict[str, object] = {}
    for name in names:
        under = written.get(name, _UNWRITTEN) if isinstance(written, Mapping) else _UNWRITTEN
        projected = _project(getattr(value, name), under, (*path, name))
        if projected is not _DROP and not _is_secret(projected):
            out[name] = projected
    if names and not out:
        return _DROP  # every key the entry wrote was removed: the table is left out too
    return out


def _plain(value: object) -> object:  # noqa: PLR0911 — one return per plain-data kind
    """Return *value* as plain data, secrets removed; :data:`_DROP` when it cannot be."""
    if _is_secret(value):
        return _DROP
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, enum.Enum):
        return _plain(value.value)
    if isinstance(value, PurePath):
        return str(value)
    if isinstance(value, bytes):
        try:
            return value.decode()
        except UnicodeDecodeError:
            return _DROP
    if isinstance(value, Mapping):
        out: dict[str, object] = {}
        for key, item in value.items():
            if not isinstance(key, str) or secret_key_in((key,)):
                continue  # a value under a secret key is removed whatever its type
            converted = _plain(item)
            if converted is not _DROP:
                out[key] = converted
        return out
    if isinstance(value, (list, tuple, set, frozenset)):
        if any(_is_secret(item) for item in value):
            return _DROP  # removed whole, so no value beside the secret shifts position
        items = [_plain(item) for item in value]
        if any(item is _DROP for item in items):
            return _DROP
        if isinstance(value, (set, frozenset)):
            try:
                return sorted(items)  # ty: ignore[invalid-argument-type] — plain scalars; TypeError if mixed
            except TypeError:
                return _DROP
        return items
    return _DROP


def build_record(entry: Mapping[str, Any], spec: "HostSpec", *, host_id: str) -> dict[str, Any]:
    """Return the plain-data fields *entry* set, as *spec* validated them, plus ``id``.

    A key of *entry* is recorded when it is a field of *spec*'s class, is not
    a ``Consume`` field (the ``inventory`` reference) and does not start with
    ``_``; inside a schema table only the keys the entry wrote are kept, at
    every depth. Denied paths and secrets are removed, then the rest is
    converted to plain data.
    """
    from .construction import Consume, field_kind  # lazy: construction is the spec's leaf

    spec_cls = type(spec)
    record: dict[str, Any] = {}
    for key, written in entry.items():
        if not isinstance(key, str) or key.startswith("_") or key not in spec_cls.model_fields:
            continue
        if isinstance(field_kind(spec_cls, key), Consume):
            continue
        projected = _project(getattr(spec, key), written, (key,))
        if projected is _DROP:
            continue
        plain = _plain(projected)
        if plain is not _DROP:
            record[key] = plain
    record["id"] = host_id
    return record


def host_record(host: "BaseHost") -> dict[str, Any] | None:
    """Return a lab host's record with ``id`` and ``ip`` from the loaded host, else None.

    ``None`` when *host* is not a :class:`~otto.host.remote_host.RemoteHost`. The
    ``ip`` is the loaded host's, whatever supplied it (the entry or its
    OS profile); an empty address is not recorded. Each call builds the
    record afresh from the host's lab entry.
    """
    from .remote_host import RemoteHost  # lazy: the record module stays a leaf

    if not isinstance(host, RemoteHost):
        return None
    lab = host.lab_entry
    record = {} if lab is None else build_record(lab.entry, lab.spec, host_id=host.id)
    record["id"] = host.id
    record.pop("ip", None)
    if host.ip:
        record["ip"] = str(host.ip)
    return record


def element_record(element: "Element") -> dict[str, Any]:
    """Return an element's fields: ``name``, ``metadata``, ``resources``, and ``id`` when set.

    ``metadata`` has its secrets removed and is converted to plain data like a
    host record; ``resources`` is a sorted list.
    """
    metadata = _plain(element.metadata)
    record: dict[str, Any] = {
        "name": element.name,
        "metadata": metadata if isinstance(metadata, dict) else {},
        "resources": sorted(element.resources),
    }
    if element.id is not None:
        record["id"] = element.id
    return record
