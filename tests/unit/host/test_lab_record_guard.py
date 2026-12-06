"""Every open table or secret field of a host spec is kept out of the lab record.

A host's lab record passes through every field its entry set, except what
:data:`otto.host.lab_record.DENIED_PATHS` names and any value of a secret
type. A field that can hold arbitrary data (an open table, ``Any``) or that
otto treats as sensitive must therefore be denied by path, be secret-typed,
or be one of the two sanctioned exceptions (``metadata``, user data by
design, and the ``inventory`` reference, never recorded).
"""

import collections.abc
import dataclasses
import types
import typing
from typing import Any, Union, get_args, get_origin

import pydantic
import pytest

from otto.host import lab_record
from otto.host.lab_record import denied
from otto.host.os_profile import HOST_CLASSES
from otto.host.specs import UnixHostSpec
from otto.params import contains_secret_type, sensitive_field_names
from otto.registry import resolved

_ALLOWED_ROOTS = frozenset({"metadata", "inventory"})


def _is_schema(tp: object) -> bool:
    # A parametrized generic is never a schema class. Python 3.10 reports
    # ``isinstance(list[str], type)`` as True, and at the declared pydantic
    # floor the ``issubclass`` that follows raises on it (abc's own check).
    return (
        isinstance(tp, type)
        and get_origin(tp) is None
        and (issubclass(tp, pydantic.BaseModel) or dataclasses.is_dataclass(tp))
    )


def _members(tp: object) -> "list[object]":
    """The types *tp* is made of, unwrapping unions, Annotated and containers."""
    origin = get_origin(tp)
    if origin is None:
        return [tp]
    if origin in (Union, types.UnionType, typing.Annotated):
        args = get_args(tp)[:1] if origin is typing.Annotated else get_args(tp)
        return [m for a in args for m in _members(a)]
    return [tp]


_TABLES = (dict, collections.abc.Mapping, collections.abc.MutableMapping)
_SEQUENCES = (list, tuple, set, frozenset, collections.abc.Sequence)


def _is_open(tp: object) -> bool:
    """Whether *tp* can hold arbitrary data: ``Any``, ``object``, or a table of them, nested."""
    for member in _members(tp):
        if member is Any or member is object:
            return True
        origin = get_origin(member)
        if member in _TABLES or origin in _TABLES:
            args = get_args(member)
            if not args or _is_open(args[-1]):
                return True
        elif origin in _SEQUENCES and any(
            _is_open(arg) for arg in get_args(member) if arg is not Ellipsis
        ):
            return True
    return False


def _schema_items(tp: object) -> "list[tuple[str | None, type]]":
    """The schema classes *tp* holds: directly (no segment) or as items of a list or table."""
    found: list[tuple[str | None, type]] = []
    for member in _members(tp):
        if _is_schema(member):
            found.append((None, member))  # ty: ignore[invalid-argument-type]
            continue
        origin = get_origin(member)
        if origin in _SEQUENCES or origin in _TABLES:
            found.extend(
                ("*", inner)  # ty: ignore[invalid-argument-type]
                for arg in get_args(member)
                for inner in _members(arg)
                if _is_schema(inner)
            )
    return found


def _fields(cls: type) -> "dict[str, object]":
    if issubclass(cls, pydantic.BaseModel):
        return {name: info.annotation for name, info in cls.model_fields.items()}
    hints = typing.get_type_hints(cls)
    return {f.name: hints.get(f.name, Any) for f in dataclasses.fields(cls)}  # ty: ignore[invalid-argument-type]


def _gaps(
    cls: type, path: "tuple[str, ...]" = (), seen: "frozenset[type]" = frozenset()
) -> list[str]:
    """Every field path under *cls* that could carry a secret into the record."""
    if cls in seen:
        return []
    allows_extra = issubclass(cls, pydantic.BaseModel) and cls.model_config.get("extra") == "allow"
    if path and allows_extra and not denied(path):  # keys beyond its fields: an open table
        return [".".join(path)]
    sensitive = sensitive_field_names(cls)  # ty: ignore[invalid-argument-type]
    gaps: list[str] = []
    for name, tp in _fields(cls).items():
        here = (*path, name)
        if denied(here) or (len(here) == 1 and here[0] in _ALLOWED_ROOTS):
            continue
        secret_typed = contains_secret_type(tp)
        if (_is_open(tp) or name in sensitive) and not secret_typed:
            gaps.append(".".join(here))
        for segment, inner in _schema_items(tp):
            sub = here if segment is None else (*here, segment)
            gaps += _gaps(inner, sub, seen | {cls})
    return gaps


def _spec_classes() -> "list[type]":
    return sorted(
        {resolved(HOST_CLASSES.get(name).spec) for name in HOST_CLASSES.names()},
        key=lambda c: c.__qualname__,
    )


@pytest.mark.parametrize("spec", _spec_classes(), ids=lambda c: c.__name__)
def test_every_open_or_sensitive_field_is_kept_out_of_the_record(spec):
    gaps = _gaps(spec)
    assert not gaps, (
        f"{spec.__name__}: {gaps} can hold arbitrary or sensitive data but the lab record "
        f"would keep it; add it to DENIED_PATHS or type it as a secret"
    )


def test_the_guard_reports_an_open_table():
    class _Leaky(UnixHostSpec):
        tokens: dict[str, Any] = pydantic.Field(default_factory=dict)

    assert "tokens" in _gaps(_Leaky)


def test_the_guard_reports_a_table_that_allows_extra_keys():
    class _Open(pydantic.BaseModel):
        model_config = pydantic.ConfigDict(extra="allow")

    class _Leaky(UnixHostSpec):
        controller: _Open | None = None

    assert "controller" in _gaps(_Leaky)


def test_the_guard_reports_a_field_hidden_from_repr():
    class _Hidden(UnixHostSpec):
        api_key: str = pydantic.Field(default="", repr=False)

    assert "api_key" in _gaps(_Hidden)


def test_the_guard_reports_a_mapping_field():
    class _Leaky(UnixHostSpec):
        tokens: typing.Mapping[str, Any] = pydantic.Field(default_factory=dict)

    assert "tokens" in _gaps(_Leaky)


def test_the_guard_reports_open_tables_inside_a_list():
    class _Leaky(UnixHostSpec):
        tokens: list[dict[str, Any]] = pydantic.Field(default_factory=list)

    assert "tokens" in _gaps(_Leaky)


class _Inner(pydantic.BaseModel):
    blob: dict[str, object] = pydantic.Field(default_factory=dict)


def test_the_guard_reports_a_nested_path():
    class _Leaky(UnixHostSpec):
        inner: _Inner = _Inner()

    assert "inner.blob" in _gaps(_Leaky)


def test_the_guard_reports_a_list_item_path():
    class _Leaky(UnixHostSpec):
        inners: list[_Inner] = pydantic.Field(default_factory=list)

    assert "inners.*.blob" in _gaps(_Leaky)


class _WidgetOptions(pydantic.BaseModel):
    port: int = 0
    extra: dict[str, Any] = pydantic.Field(default_factory=dict)


def test_the_options_pattern_is_what_exempts_an_options_extra(monkeypatch):
    class _Widget(UnixHostSpec):
        widget_options: _WidgetOptions = _WidgetOptions()

    assert "widget_options.extra" not in _gaps(_Widget)
    kept = tuple(p for p in lab_record.DENIED_PATHS if p != "*_options.extra")
    monkeypatch.setattr(lab_record, "DENIED_PATHS", kept)
    assert "widget_options.extra" in _gaps(_Widget)


def test_a_secret_typed_field_is_exempt():
    class _Secretive(UnixHostSpec):
        api_key: pydantic.SecretStr | None = None
        keys: dict[str, pydantic.SecretStr] = pydantic.Field(default_factory=dict)

    gaps = _gaps(_Secretive)
    assert "api_key" not in gaps
    assert "keys" not in gaps
