"""The parsing engine: ``Parsed`` models, the ``parse=`` dispatch, and the one parse-and-fail.

A :class:`Parsed` subclass pairs a pydantic model with the compiled regex that
produces it. Named groups feed same-named fields; pydantic converts the
captured strings to the field types. A field typed as another ``Parsed``
subclass -- or ``list[Sub]`` / ``Sub | None`` -- is parsed *recursively* from the
region its group captured, so composite output (mysql's bordered table *and*
its trailing stats line, say) maps to a nested object graph.

:func:`apply_parse` dispatches on the shape of a ``parse=`` spec:

* a ``Parsed`` subclass  -> single :func:`parse_one` (``pattern.search``);
* ``list[Sub]``          -> :func:`parse_all` (``pattern.finditer``), where the
  empty list is a valid "zero rows" answer;
* any other callable     -> called as an escape hatch, its return value used
  verbatim and any exception surfaced as :class:`ParseMismatch`.

:func:`parsed_result` is the one place a command's result is parsed: it
applies a spec to a result's output and turns a mismatch into a failed result
that keeps its text.
"""

import dataclasses
import re
from collections.abc import Callable
from typing import Any, ClassVar, TypeVar, get_args, get_origin

from pydantic import ValidationError
from typing_extensions import override

from otto.models.base import OttoModel
from otto.result import CommandResult, ShellResult
from otto.utils import Status, annotation_is_subclass, unwrap_optional

from ..errors import OttoError
from .exit_status import ran_to_its_end

__all__ = ["ParseMismatch", "Parsed", "apply_parse", "parse_all", "parse_one", "parsed_result"]

R = TypeVar("R", CommandResult, ShellResult)


class ParseMismatch(OttoError, ValueError):  # noqa: N818 — spec-mandated public name; an `Error` suffix would break the documented AppShell API
    """Output did not match the model's pattern (or the callable raised)."""


class Parsed(OttoModel):
    """A pydantic model plus the regex that produces it.

    Named groups feed same-named fields; a field typed as another ``Parsed``
    subclass (or ``list[Sub]`` / ``Sub | None``) is recursively parsed from the
    region its group captured. Subclasses must define ``pattern`` as a compiled
    :class:`re.Pattern`; a class-definition-time check enforces that the
    pattern's named groups are a subset of the field names (typo guard) and a
    superset of the required fields (so pattern/model drift is impossible).
    Because every subclass self-checks at its own definition, nested models are
    validated automatically at each level.
    """

    pattern: ClassVar[re.Pattern[str]]

    @classmethod
    @override
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        super().__pydantic_init_subclass__(**kwargs)
        pattern = getattr(cls, "pattern", None)
        if not isinstance(pattern, re.Pattern):
            raise TypeError(f"{cls.__name__} must define a compiled ClassVar 'pattern'")
        groups = set(pattern.groupindex)
        fields = set(cls.model_fields)
        required = {name for name, field in cls.model_fields.items() if field.is_required()}
        if groups - fields:
            raise TypeError(
                f"{cls.__name__}: pattern named groups {sorted(groups - fields)} "
                f"have no matching field"
            )
        if required - groups:
            raise TypeError(
                f"{cls.__name__}: required fields {sorted(required - groups)} "
                f"have no pattern named group"
            )
        # A ``list[X]`` field means "finditer the sub-model's pattern over the
        # region", so ``X`` must itself be a ``Parsed`` subclass; a scalar
        # element (``list[int]``) has no sub-pattern and is meaningless in the
        # region engine. Reject it LOUDLY here — otherwise it would fall through
        # ``_parse_region`` to a raw region string and, post the ValidationError
        # -> ParseMismatch wrap, silently downgrade an authoring error into a
        # quiet failed result.
        for field, info in cls.model_fields.items():
            inner = unwrap_optional(info.annotation)
            if get_origin(inner) is not list or _parsed_reader(inner) is not None:
                continue
            (element,) = get_args(inner)
            raise TypeError(
                f"{cls.__name__}.{field}: list fields must contain a Parsed subclass, got {element}"
            )


def _parsed_reader(spec: Any) -> "Callable[[str], Any] | None":
    """Return what reads text into *spec* when it is ``Sub`` or ``list[Sub]`` of a Parsed ``Sub``.

    The one decision between the two shapes, for a ``parse=`` spec
    (:func:`apply_parse`) and a field annotation (:func:`_parse_region`)
    alike; ``None`` for anything else, a generic alias such as
    ``dict[str, int]`` included (:func:`~otto.utils.annotation_is_subclass`).
    """
    if get_origin(spec) is list:
        (element,) = get_args(spec)
        if annotation_is_subclass(element, Parsed):
            return lambda text: parse_all(element, text)
        return None
    if annotation_is_subclass(spec, Parsed):
        return lambda text: parse_one(spec, text=text)
    return None


def _parse_region(annotation: Any, region: str | None) -> Any:
    """Interpret one group's captured ``region`` per its field ``annotation``.

    A ``None`` region (an optional group that did not participate) is passed
    through as ``None``. A ``Parsed``-typed field recurses via
    :func:`parse_one`; a ``list[Sub]`` field via :func:`parse_all`; any scalar
    field keeps the raw string for pydantic to convert.
    """
    if region is None:
        return None
    reader = _parsed_reader(unwrap_optional(annotation))
    return region if reader is None else reader(region)


def _from_match(model: type[Parsed], match: re.Match[str]) -> Parsed:
    """Build ``model`` from a match, recursing into nested ``Parsed`` fields.

    Only named groups (guaranteed a subset of the field names by the
    class-definition check) contribute to the data dict; fields without a
    matching group keep their defaults.
    """
    data = {
        name: _parse_region(model.model_fields[name].annotation, region)
        for name, region in match.groupdict().items()
    }
    try:
        return model(**data)
    except ValidationError as exc:
        # The regex matched but a captured string failed type conversion — a
        # DATA problem per spec §10, not a state problem. Surface it as the
        # uniform in-band failure signal so ``cmd`` returns a failed
        # ShellResult instead of leaking a raw pydantic ValidationError. This
        # routes parse_one, parse_all, and nested sub-model construction alike.
        raise ParseMismatch(f"{model.__name__}: matched but validation failed: {exc}") from exc


def parse_one(model: type[Parsed], *, text: str) -> Parsed:
    """Search ``text`` with ``model.pattern`` and build a single instance.

    Raises :class:`ParseMismatch` (naming the pattern) if nothing matches.
    """
    match = model.pattern.search(text)
    if match is None:
        raise ParseMismatch(f"{model.__name__}: no match for pattern {model.pattern.pattern!r}")
    return _from_match(model, match)


def parse_all(model: type[Parsed], text: str) -> list[Parsed]:
    """Return one ``model`` per ``finditer`` match; the empty list is valid."""
    return [_from_match(model, match) for match in model.pattern.finditer(text)]


def apply_parse(spec: Any, *, text: str) -> Any:
    """Apply a ``parse=`` spec to ``text`` and return the parsed value.

    ``spec`` is a :class:`Parsed` subclass (single :func:`parse_one`), a
    ``list[Sub]`` of one (:func:`parse_all`), or any other callable used as an
    escape hatch — its exceptions are wrapped in :class:`ParseMismatch`.
    """
    reader = _parsed_reader(spec)
    if reader is not None:
        return reader(text)
    if get_origin(spec) is list:
        (element,) = get_args(spec)
        raise TypeError(f"list parse spec element must be a Parsed subclass, got {element!r}")
    if callable(spec):
        try:
            return spec(text)
        except Exception as exc:
            # Name the exception type so a bare ``KeyError('x')`` reports
            # "KeyError: 'x'" rather than the opaque "'x'" (M12-2).
            raise ParseMismatch(f"{type(exc).__name__}: {exc}") from exc
    raise TypeError(f"unsupported parse spec: {spec!r}")


def parsed_result(result: R, spec: Any) -> R:
    """Return *result* carrying what *spec* made of its output, or failed when it did not match.

    No *spec* returns *result* itself. A :class:`~otto.result.CommandResult`
    whose command did not run to its end
    (``otto.host.exit_status.ran_to_its_end``) is returned as it is: its
    output is not the command's answer. Otherwise *spec* is applied to
    ``output`` (:func:`apply_parse`); a match is carried in ``parsed``,
    and a :class:`ParseMismatch` makes the result ``Failed``, keeping its
    output, return code and its own ``msg`` (else the mismatch's words).

    Raises:
        TypeError: *spec* is not a parse spec (the author's error, not the data's).
    """
    if spec is None:
        return result
    if isinstance(result, CommandResult) and not ran_to_its_end(result):
        return result
    try:
        parsed = apply_parse(spec, text=result.output)
    except ParseMismatch as exc:
        return dataclasses.replace(result, status=Status.Failed, msg=result.msg or str(exc))
    return result.__otto_parsed__(parsed)
