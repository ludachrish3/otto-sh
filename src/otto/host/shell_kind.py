"""
The built-in ``shell`` kind — the zero-code declared product/dev tool.

One artifact, staged via :meth:`~otto.host.host.Host.put`, with optional
``install``/``uninstall``/``check`` command strings run on the host. The
runtime forms are :class:`~otto.host.product.ShellProduct` and
:class:`~otto.host.dev_tool.ShellTool`; this module maps an entry's params
onto them (:func:`shell_args`) -- and onto any ``class =`` subclass -- so the
two routes cannot drift. It also holds what every kind's parsing shares: the
param helpers, the reading of a subclass's own fields
(:func:`subclass_fields`) and the per-seam ``class =`` resolvers.

Anything richer than this is a project-registered kind — the mechanism working
as intended, not a limitation.
"""

import dataclasses
import importlib
import inspect
import string
import types
import typing
from collections.abc import Collection, Mapping
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, cast

from ..declared import DeclaredEntry, entry_origin, install_dir_is_set
from ..registry import Ref, resolved
from ..utils import anchor_path
from .dev_tool import ShellTool
from .product import (
    PRODUCT_KINDS,
    Product,
    ShellProduct,
    _refuse_relative,
    cov_dir_of_name,
    gcov_prefix_strip,
    stage_replaced,
    validate_stage_dir,
)

if TYPE_CHECKING:
    from ..declared import KindEntry
    from ..registry import Registry
    from .dev_tool import DevTool
    from .host import Host


def entry_label(entry: DeclaredEntry) -> str:
    """Name *entry* as it named itself: ``kind 'kmod'`` or ``class 'pkg.mod:Sub'``.

    Every kind's refusals name the entry through this, so a refusal reads the
    same on the ``kind`` and the ``class`` route but for this one phrase.
    """
    return f"kind {entry.kind!r}" if entry.kind is not None else f"class {entry.cls!r}"


def str_param(
    entry: DeclaredEntry, params: dict[str, Any], key: str, *, required: bool = False
) -> str | None:
    """Pop *key* off *params* as a string, or ``None`` when absent.

    Shared by every built-in kind factory (see :mod:`otto.host.embedded_kind`),
    so the rejection grammar — ``[[seam]] 'name': ...`` — is written once.
    """
    value = params.pop(key, None)
    if value is None:
        if required:
            raise ValueError(
                f"{entry_origin(entry)} {entry.name!r}: {entry_label(entry)} "
                f"requires an {key!r} param"
            )
        return None
    if not isinstance(value, str):
        raise ValueError(  # noqa: TRY004 — existing API contract; test suite expects ValueError
            f"{entry_origin(entry)} {entry.name!r}: {key!r} must be a string, got {value!r}"
        )
    return value


_COVERAGE_PARAMS = ("cov_dir", "debug_log_globs", "instrumented")
_PLACEHOLDERS = ("cov_dir", "name", "gcov_prefix_strip")
_UNINSTALL_PLACEHOLDERS = tuple(p for p in _PLACEHOLDERS if p != "cov_dir")
"""What a declared ``uninstall`` may name: uninstall leaves coverage data alone (#777)."""
_UNINSTALL_HINTS = {
    "cov_dir": "`{cov_dir}` in `uninstall` deletes the counters otto collects at run end; "
    "uninstall leaves coverage data alone, and `otto run cleanup` removes it."
}
"""Why a placeholder legal elsewhere is refused in ``uninstall``, keyed by its name."""
_VALID = (
    "artifact, stage_dir, install_dir, install, uninstall, check, cov_dir, debug_log_globs, "
    "instrumented, build_root"
)

RETIRED_PARAMS = {"dest_dir": "stage_dir"}
"""Param keys a built-in kind refuses BY NAME, mapped to what replaced them.

A retired key that fell through to the generic unknown-param message would
stop the load but never say what to write instead -- and the rename moved
where the artifact lands, so a lab that keeps the old spelling must be told,
not merely refused."""


def _fields_of(cls: type) -> "tuple[dataclasses.Field[Any], ...]":
    """``dataclasses.fields`` of a class the caller knows is a dataclass."""
    return dataclasses.fields(cast("Any", cls))


def reject_retired_params(entry: DeclaredEntry, params: dict[str, Any]) -> None:
    """Refuse a :data:`RETIRED_PARAMS` key by name, pointing at what replaced it.

    Called by every built-in kind — including the ones that have no
    ``stage_dir`` of their own — so the rename gets one message everywhere
    rather than a generic unknown-param list on some kinds.
    """
    for old, new in RETIRED_PARAMS.items():
        if old in params:
            raise ValueError(
                f"{entry_origin(entry)} {entry.name!r}: {old!r} was renamed to {new!r} -- "
                f"rename the key; the artifact lands at <{new}>/<artifact basename> on every kind"
            )


def stage_dir_param(entry: DeclaredEntry, params: dict[str, Any]) -> Path:
    """Pop ``stage_dir`` off *params*, refusing the retired ``dest_dir`` spelling.

    Shared by every built-in kind that stages an artifact, so the rename is
    refused identically in both seams and no kind can quietly keep honoring
    the old key.
    """
    reject_retired_params(entry, params)
    value = str_param(entry, params, "stage_dir")
    return validate_stage_dir(
        Path(value) if value else Path(), f"{entry_origin(entry)} {entry.name!r}"
    )


_INSTALL_DIR_REMEDY = "Give an absolute install_dir, e.g. /usr/local/bin."


def install_dir_param(entry: DeclaredEntry, params: dict[str, Any]) -> Path | None:
    """Pop ``install_dir`` off *params*: ``None`` when absent or empty, else an absolute path.

    The one parse of the key, shared by every kind that takes it (``shell``
    and ``kmod``, products and dev tools). A relative value is refused,
    naming the entry and the field.
    """
    value = str_param(entry, params, "install_dir")
    if value is None or not install_dir_is_set(value):
        return None
    path = Path(value)
    if not path.is_absolute():
        _refuse_relative(
            path,
            f"{entry_origin(entry)} {entry.name!r}",
            field="install_dir",
            remedy=_INSTALL_DIR_REMEDY,
        )
    return path


_FORMATTER = string.Formatter()


def _placeholder_error(
    entry: DeclaredEntry,
    key: str,
    offending: str,
    allowed: Collection[str],
    hint: str | None = None,
) -> ValueError:
    """Build the one named-placeholder-error message, for either failure site.

    The "valid:" list is *allowed*, so a key with a narrower set names only
    what it accepts; *hint*, when given, is appended as its own sentence.
    """
    message = (
        f"{entry_origin(entry)} {entry.name!r}: {key!r} has an unknown placeholder "
        f"({offending!r}); "
        f"valid: {', '.join('{' + p + '}' for p in allowed)} — write a literal "
        "brace as {{ or }}"
    )
    return ValueError(f"{message}. {hint}" if hint else message)


def substitute_placeholders(
    entry: DeclaredEntry,
    key: str,
    command: str | None,
    values: dict[str, str],
    *,
    allowed: Collection[str] = _PLACEHOLDERS,
    hints: Mapping[str, str] | None = None,
) -> str | None:
    """Expand ``{cov_dir}``/``{name}``/``{gcov_prefix_strip}`` in one command string, strictly.

    A name is accepted only when it is in *allowed* AND has a value in
    *values*: *allowed* narrows the names *key* accepts (``uninstall`` takes
    every placeholder but ``cov_dir``), and *values* says which exist at all
    -- :func:`placeholder_values` leaves ``gcov_prefix_strip`` out for a kind
    with no build root (``kmod``), so no caller restates that. *hints*
    explains, per refused name, why it is refused there. Any other name is
    refused by the walk below, before ``format_map`` could raise a bare
    ``KeyError``.

    Shared by every built-in kind that takes command text (see
    :mod:`otto.host.kmod_kind`).

    ``str.format_map`` alone is not strict enough: it only validates the
    ROOT field name against the mapping, so a conversion (``{cov_dir!r}``),
    a format spec (``{cov_dir:>12}``), an attribute/index access
    (``{name.upper}``, ``{cov_dir[1]}``), or a positional/empty field
    (``{}``, ``{0}``) all pass ``format_map`` silently — quietly rewriting
    the command that runs on the host. So this walks the parsed fields
    (:class:`string.Formatter`) FIRST and rejects anything but a bare
    placeholder that is accepted; only a template that passes the walk is handed
    to ``format_map``, which then cannot fail.

    ``Formatter.parse`` is itself a lazy generator that raises a bare,
    unnamed ``ValueError`` (e.g. "Single '{' encountered in format string")
    on an unbalanced brace — materializing it into a list up front, inside
    its own ``try``, catches that case too and gives it the same named
    error grammar as every other rejection here.
    """
    if command is None:
        return None
    accepted = [p for p in allowed if p in values]
    try:
        fields = list(_FORMATTER.parse(command))
    except ValueError as e:
        raise _placeholder_error(entry, key, str(e), accepted) from e
    for _literal, field_name, format_spec, conversion in fields:
        if field_name is None:
            continue  # a chunk of literal text with no field in it
        if field_name in accepted and conversion is None and not format_spec:
            continue
        offending = "{" + field_name
        if conversion is not None:
            offending += f"!{conversion}"
        if format_spec:
            offending += f":{format_spec}"
        offending += "}"
        hint = (hints or {}).get(field_name)
        raise _placeholder_error(entry, key, offending, accepted, hint)
    return command.format_map(values)


def bool_param(entry: DeclaredEntry, params: dict[str, Any], key: str) -> bool | None:
    """Pop *key* off *params* as a bool, or ``None`` when absent (see :func:`str_param`)."""
    value = params.pop(key, None)
    if value is None:
        return None
    if not isinstance(value, bool):
        raise ValueError(  # noqa: TRY004 — matches str_param's ValueError contract
            f"{entry_origin(entry)} {entry.name!r}: {key!r} must be a bool, got {value!r}"
        )
    return value


def str_list_param(entry: DeclaredEntry, params: dict[str, Any], key: str) -> list[str]:
    """Pop *key* off *params* as a list of strings, ``[]`` when absent (see :func:`str_param`)."""
    value = params.pop(key, None)
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError(
            f"{entry_origin(entry)} {entry.name!r}: {key!r} must be a list of strings, "
            f"got {value!r}"
        )
    return list(value)


def _base_fields(kind_cls: type) -> frozenset[str]:
    """Return the fields *kind_cls* itself has: mapped by its kind's keys, never by name."""
    return frozenset(f.name for f in _fields_of(kind_cls))


def _own_hints(cls: type, kind_cls: type) -> dict[str, Any]:
    """Resolve the annotations *cls* and its bases below *kind_cls* declare, never the kind's.

    :func:`typing.get_type_hints` on a subclass also evaluates every base's
    annotations, and the kind classes name types they only import under
    ``TYPE_CHECKING`` — so each class between *cls* and *kind_cls* is
    resolved on its own, in its own module's namespace (a user class may use
    string annotations). Only names that are dataclass fields are resolved: a
    ``ClassVar``/``Final`` declaration is never a field, and
    :func:`typing.get_type_hints` refuses it once it is a string.
    """
    hints: dict[str, Any] = {}
    for klass in reversed(cls.__mro__):
        if klass is kind_cls or not issubclass(klass, kind_cls):
            continue
        # The class came in through an import, so its module is loaded by
        # construction: import_module is the cached lookup, never a question.
        module = importlib.import_module(klass.__module__)
        field_names = {f.name for f in _fields_of(klass)}
        own = {n: a for n, a in inspect.get_annotations(klass).items() if n in field_names}
        hints.update(
            typing.get_type_hints(
                types.SimpleNamespace(__annotations__=own),
                globalns=vars(module),
                localns=dict(vars(klass)),
            )
        )
    return hints


def _refuse_undecorated_field(cls: type, kind_cls: type, params: dict[str, Any], who: str) -> None:
    """Refuse a key that names an annotation on a subclass that is not a dataclass.

    Without ``@dataclass`` the annotation is no field, so the key would
    otherwise be refused as unknown, which hides the fix.
    """
    for klass in cls.__mro__:
        if klass is kind_cls:
            return
        if "__dataclass_fields__" in vars(klass):
            continue
        named = sorted(n for n in inspect.get_annotations(klass) if n in params)
        if named:
            raise ValueError(
                f"{who}: {named[0]!r} is annotated on {klass.__name__}, which is not a "
                "dataclass, so it is no field the entry can set; decorate "
                f"{klass.__name__} with @dataclass(kw_only=True)"
            )


def subclass_fields(
    entry: DeclaredEntry, cls: type, kind_cls: type, params: dict[str, Any]
) -> dict[str, Any]:
    """Pop the keys that are *cls*'s own dataclass fields off *params*, checked by annotation.

    *kind_cls* is the kind class *cls* subclasses: its own fields are its
    kind's keys and are never read by name here. Every kind's ``from_entry``
    calls this before its unknown-key check, so a field a subclass adds is a
    settings key of that name on every kind. ``str``/``int``/``bool``/
    ``Path``/``list[str]`` annotations are checked (``Path`` is built from a
    string, in whichever domain the subclass means); any other annotation
    passes the TOML value through verbatim — the subclass knows what it asked
    for. A field without a default is required.
    """
    who = f"{entry_origin(entry)} {entry.name!r}: {entry_label(entry)}"
    try:
        hints = _own_hints(cls, kind_cls)
    except Exception as e:  # a bad annotation on a user class is a settings error, named
        raise ValueError(f"{who}: its annotations cannot be resolved ({e})") from e
    base = _base_fields(kind_cls)
    out: dict[str, Any] = {}
    for f in _fields_of(cls):
        if f.name in base or not f.init:
            continue
        if f.name not in params:
            if f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING:
                raise ValueError(f"{who} requires a {f.name!r} key")
            continue
        value = params.pop(f.name)
        ann = hints.get(f.name, f.type)
        if ann is bool:
            if not isinstance(value, bool):
                raise ValueError(f"{who}: {f.name!r} must be a bool, got {value!r}")
        elif ann is int:
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{who}: {f.name!r} must be an integer, got {value!r}")
        elif ann is str:
            if not isinstance(value, str):
                raise ValueError(f"{who}: {f.name!r} must be a string, got {value!r}")
        elif ann is Path:
            if not isinstance(value, str):
                raise ValueError(f"{who}: {f.name!r} must be a path string, got {value!r}")
            value = Path(value)
        elif ann == list[str] and (
            not isinstance(value, list) or not all(isinstance(v, str) for v in value)
        ):
            raise ValueError(f"{who}: {f.name!r} must be a list of strings, got {value!r}")
        out[f.name] = value
    _refuse_undecorated_field(cls, kind_cls, params, who)
    return out


def subclass_field_names(cls: type, kind_cls: type) -> list[str]:
    """Return the keys :func:`subclass_fields` reads for *cls*: init fields *kind_cls* lacks."""
    base = _base_fields(kind_cls)
    return [f.name for f in _fields_of(cls) if f.name not in base and f.init]


@dataclasses.dataclass(frozen=True)
class CoverageParams:
    """The coverage params every product kind pops off its entry."""

    cov_dir: str | None
    """Where the product's coverage lands; ``None`` derives it from the name."""

    instrumented: bool | None
    """The entry's answer to "is this build instrumented", or ``None`` to detect."""

    debug_log_globs: list[str]
    """Logs hauled on a failure, ``[]`` when none."""


def coverage_params(entry: DeclaredEntry, params: dict[str, Any]) -> CoverageParams:
    """Pop the coverage params (``_COVERAGE_PARAMS``) every product kind shares.

    An empty ``cov_dir`` is refused: the key is "derive it" by absence, never
    by an empty string.
    """
    cov_dir = str_param(entry, params, "cov_dir")
    if cov_dir == "":
        raise ValueError(f"{entry_origin(entry)} {entry.name!r}: 'cov_dir' must not be empty")
    return CoverageParams(
        cov_dir=cov_dir,
        instrumented=bool_param(entry, params, "instrumented"),
        debug_log_globs=str_list_param(entry, params, "debug_log_globs"),
    )


def refuse_unknown_params(
    entry: DeclaredEntry, params: dict[str, Any], who: str, valid: str
) -> None:
    """Refuse whatever is left in *params* after a kind popped everything it knows.

    *who* is how the entry named itself (``kind 'kmod'``) and *valid* the
    kind's own list of keys, so every kind's refusal reads the same way.
    """
    if params:
        raise ValueError(
            f"{entry_origin(entry)} {entry.name!r}: {who} got unknown param(s): "
            f"{sorted(params)}; valid: {valid}"
        )


def build_root_param(entry: DeclaredEntry, params: dict[str, Any]) -> PurePosixPath:
    """Pop ``build_root`` off *params*: the directory the product's build ran in.

    Absent means the declaring project's root (``entry.base_dir``) -- the
    convention that the binary was built inside the project, at the path
    otto sees. A relative value is anchored at that root
    (:func:`~otto.utils.anchor_path`, as ``artifact`` is); an absolute one is
    the build machine's path, taken as written. Nothing is resolved or read
    from disk. An empty value is refused (absence is the default, never
    ``""``), and the resolver (:func:`~otto.host.product.gcov_prefix_strip`)
    runs once here, so a ``..`` fails at lab load naming the entry.

    Only the kinds whose counters ``GCOV_PREFIX_STRIP`` governs call this
    (``shell`` products through :func:`shell_args`, and
    ``docker_image``); it is deliberately not one of :func:`coverage_params`,
    which ``kmod`` shares, so every other kind refuses the key as unknown.
    """
    value = str_param(entry, params, "build_root")
    if value == "":
        raise ValueError(f"{entry_origin(entry)} {entry.name!r}: 'build_root' must not be empty")
    root = PurePosixPath(
        entry.base_dir if value is None else anchor_path(Path(value), entry.base_dir)
    )
    try:
        gcov_prefix_strip(build_root=root)
    except ValueError as e:
        written = str(entry.base_dir) if value is None else value
        raise ValueError(f"{entry_origin(entry)} {entry.name!r}: {e} (got {written!r})") from e
    return root


def placeholder_values(
    entry: DeclaredEntry, cov_dir: str | None, build_root: PurePosixPath | None
) -> dict[str, str]:
    """Return what a product's command placeholders (``_PLACEHOLDERS``) expand to.

    ``gcov_prefix_strip`` is present only with a *build_root*: a kind that has
    none (``kmod``) also leaves it out of the names its strings accept.
    """
    values = {"cov_dir": cov_dir or cov_dir_of_name(entry.name), "name": entry.name}
    if build_root is not None:
        values["gcov_prefix_strip"] = str(gcov_prefix_strip(build_root=build_root))
    return values


def shell_args(entry: DeclaredEntry, cls: type, kind_cls: type) -> dict[str, Any]:
    """Map a ``shell`` entry's keys onto *cls*'s constructor arguments.

    *kind_cls* is :class:`~otto.host.product.ShellProduct` or
    :class:`~otto.host.dev_tool.ShellTool`, and *cls* it or a subclass. The
    one parsing behind both kind classes' ``from_entry``, so a key means the
    same thing on the ``shell`` kind and on a ``class =`` entry, in either
    seam. A dev tool refuses the product-only coverage keys and takes no
    placeholders.
    """
    is_product = issubclass(kind_cls, Product)
    params = dict(entry.params)
    if not is_product:
        for key in (*_COVERAGE_PARAMS, "build_root"):
            if key in params:
                raise ValueError(
                    f"{entry_origin(entry)} {entry.name!r}: {key!r} is a product-only param "
                    "(dev tools have no coverage)"
                )
    artifact = str_param(entry, params, "artifact", required=True)
    assert artifact is not None  # noqa: S101 — internal invariant: required=True makes str_param raise above when missing
    stage_dir = stage_dir_param(entry, params)
    install_dir = install_dir_param(entry, params)
    install = str_param(entry, params, "install")
    uninstall = str_param(entry, params, "uninstall")
    check = str_param(entry, params, "check")
    cov = coverage_params(entry, params)
    build_root = build_root_param(entry, params) if is_product else None
    extra = subclass_fields(entry, cls, kind_cls, params)
    refuse_unknown_params(
        entry, params, entry_label(entry), ", ".join([_VALID, *subclass_field_names(cls, kind_cls)])
    )
    args: dict[str, Any] = {
        # Local path: forward slashes in TOML, anchored to the declaring project's root
        # (never the CWD); stage_dir stays in the HOST's path domain — host.put
        # resolves it against the host's default_dest_dir (spec §4).
        "artifact": anchor_path(Path(artifact), entry.base_dir),
        "name": entry.name,
        "stage_dir": stage_dir,
        "install_dir": install_dir,
    }
    if is_product:
        values = placeholder_values(entry, cov.cov_dir, build_root)
        install = substitute_placeholders(entry, "install", install, values)
        uninstall = substitute_placeholders(
            entry,
            "uninstall",
            uninstall,
            values,
            allowed=_UNINSTALL_PLACEHOLDERS,
            hints=_UNINSTALL_HINTS,
        )
        check = substitute_placeholders(entry, "check", check, values)
        args.update(
            cov_dir=cov.cov_dir,
            build_root=build_root,
            debug_log_globs=cov.debug_log_globs,
            instrumented_override=cov.instrumented,
        )
    return {**args, "install_cmd": install, "uninstall_cmd": uninstall, "check_cmd": check, **extra}


def _shell_kind(entry: DeclaredEntry, host: "Host") -> "ShellProduct":
    """Build the ``shell`` product kind (:meth:`~otto.host.product.ShellProduct.from_entry`)."""
    return ShellProduct.from_entry(entry, host)


def _shell_tool_kind(entry: DeclaredEntry, host: "Host") -> "ShellTool":
    """Build the ``shell`` dev-tool kind (:meth:`~otto.host.dev_tool.ShellTool.from_entry`)."""
    return ShellTool.from_entry(entry, host)


T_co = typing.TypeVar("T_co", covariant=True)
"""Type variable for what a :class:`BuildsFromEntry` kind class builds."""


class BuildsFromEntry(typing.Protocol[T_co]):
    """A kind class seen as what builds an entry: its ``from_entry`` classmethod.

    :class:`~otto.host.product.Product` declares no ``from_entry``; every
    kind class does, and a registered kind class without one is refused at
    registration (:class:`~otto.declared.KindEntry`).
    """

    def from_entry(self, entry: DeclaredEntry, host: "Host", /) -> T_co:
        """Build *entry* for *host*."""
        ...


def _kinds(seam: str) -> "Registry[KindEntry[Any]]":
    """Return the kind registry of *seam* (``"products"`` or ``"dev_tools"``)."""
    from .dev_tool import DEV_TOOL_KINDS
    from .product import PRODUCT_KINDS

    return PRODUCT_KINDS if seam == "products" else DEV_TOOL_KINDS


def _kind_classes(seam: str) -> dict[str, type]:
    """Every kind of *seam* registered with a class, by name, each class resolved."""
    registry = _kinds(seam)
    return {
        name: cast("type", resolved(registry.get(name).kind_class))
        for name, entry in registry.raw_items()
        if entry.kind_class is not None
    }


def product_kind_classes() -> dict[str, type]:
    """Return each product kind's name and class: what a ``[[products]]`` class subclasses.

    Read from the kind registry, its one home, so every registered class is
    imported; a ``class =`` entry is matched without that (:func:`kind_class_of`).
    """
    return _kind_classes("products")


def dev_tool_kind_classes() -> dict[str, type]:
    """Return each dev-tool kind's name and class: what a dev-tool class subclasses."""
    return _kind_classes("dev_tools")


def _class_path(module: str, qualname: str) -> str:
    """Name a kind class by its public path: ``otto.<package>.<Name>``, else ``module:qualname``."""
    parts = module.split(".")
    if parts[0] == "otto" and len(parts) > 1:
        return f"otto.{parts[1]}.{qualname}"
    return f"{module}:{qualname}"


def _kind_class_path(kind_class: "type | Ref") -> str:
    """Return a registered kind class's public path, read without importing a ``Ref``'d one."""
    if isinstance(kind_class, Ref):
        module, _, qualname = kind_class.target.partition(":")
        return _class_path(module, qualname)
    return _class_path(kind_class.__module__, kind_class.__qualname__)


def _matches(kind_class: "type | Ref", base: type) -> bool:
    """Whether the registered *kind_class* is *base*, comparing a ``Ref`` by name only."""
    if isinstance(kind_class, Ref):
        return kind_class.target == f"{base.__module__}:{base.__qualname__}"
    return kind_class is base


def _kind_of(cls: type, seam: str) -> "tuple[str, type] | None":
    """Return the kind of *seam* that *cls* is or subclasses, the most derived one, or ``None``.

    Each registered class is compared with *cls*'s bases by name, so only
    the matching kind's ``Ref`` is resolved (its module is already imported:
    *cls* subclasses its class); resolving it also imports that kind's
    factory module. The most derived wins, so a
    ``KmodcovTool`` subclass answers ``kmodcov``, never ``kmod``.
    """
    registry = _kinds(seam)
    entries = [(n, e.kind_class) for n, e in registry.raw_items() if e.kind_class is not None]
    for base in cls.__mro__:
        for name, kind_class in entries:
            if _matches(kind_class, base):
                found = resolved(registry.get(name).kind_class)
                if found is base:
                    return name, base
    return None


def kind_class_of(cls: type) -> type | None:
    """Return the kind class *cls* is or subclasses, the most derived one, or ``None``.

    Asks both seams' kind registries; a class belongs to one seam only.
    """
    found = _kind_of(cls, "products") or _kind_of(cls, "dev_tools")
    return found[1] if found is not None else None


def replaces_kind_stage(item: object) -> bool:
    """Whether *item*'s class replaced the ``stage`` of the kind class it is or subclasses.

    ``stage_replaced`` against :func:`kind_class_of`:
    the kmod plans drop their staging lines on it, and staged-file cleanup
    leaves a ``class =`` entry's file alone. A class of no kind replaces nothing.
    """
    kind = kind_class_of(type(item))
    return kind is not None and stage_replaced(item, kind)


_SEAM_NOUNS = {"products": "product", "dev_tools": "dev-tool"}


def _resolve_kind_class(entry: DeclaredEntry, seam: str) -> "BuildsFromEntry[Any]":
    """Import a ``class =`` entry's class and check it subclasses one of its seam's kind classes.

    A class of the other seam's kinds is told which class of this seam to
    subclass instead. A class that fails to import -- including a
    ``TypeError`` its dataclass definition raised -- is the same named
    refusal. It resolves through :class:`~otto.registry.Ref`, so the import
    runs outside the test-file loading phase like every kind's. No kind's
    module is imported to decide which kind the class belongs to.
    """
    prefix = f"{entry_origin(entry)} {entry.name!r}: {entry_label(entry)}"
    if entry.cls is None:  # pragma: no cover — the registry routes only class entries here
        raise ValueError(f"{entry_origin(entry)} {entry.name!r}: no class to build")
    try:
        obj = Ref(target=entry.cls).resolve()
    except (ImportError, AttributeError, ValueError, TypeError) as e:
        raise ValueError(f"{prefix} — {e}") from e
    other_seam = "dev_tools" if seam == "products" else "products"
    noun = _SEAM_NOUNS[seam]
    own = [(n, e.kind_class) for n, e in _kinds(seam).raw_items() if e.kind_class is not None]
    names = ", ".join(_kind_class_path(c) for _, c in own)
    if isinstance(obj, type):
        if _kind_of(obj, seam) is not None:
            return cast("BuildsFromEntry[Any]", obj)
        theirs = _kind_of(obj, other_seam)
        if theirs is not None:
            kind, theirs_cls = theirs
            mine = next((c for n, c in own if n == kind), None)
            fix = (
                f"subclass {_kind_class_path(mine)}, the {noun} class of kind {kind!r}"
                if mine is not None
                else f"no {noun} kind is {kind!r}; subclass one of: {names}"
            )
            raise ValueError(
                f"{prefix} subclasses {theirs_cls.__name__}, which is not a {noun} class; {fix}"
            )
    raise ValueError(
        f"{prefix} is not a subclass of a {noun} kind class (got {obj!r}); subclass one of: {names}"
    )


def resolve_product_class(entry: DeclaredEntry) -> "BuildsFromEntry[Product]":
    """Resolve a ``[[products]]`` ``class =`` entry's class, a product kind class's subclass.

    The registry runs this before any match, so a typo'd path fails every ingest.
    """
    return _resolve_kind_class(entry, "products")


def declared_install_order(entry: DeclaredEntry) -> int:
    """Return the install wave a ``[[products]]`` entry declares, without building it.

    The entry's own ``install_order``, else the class default of the class it
    names: its ``class =``, or its kind's registered class (only that kind is
    looked up, as the build does), else 0. The build stamps the same entry
    value over the same class default (``otto.declared``'s kind builder), so the
    two agree unless a kind's factory sets ``install_order`` itself; the lab
    view of ``otto --list-products`` reads the built product instead.

    Raises:
        ValueError: If the entry's kind is unknown or its ``class =`` does not resolve.
        ImportError: If the kind's registered class does not import.
    """
    if entry.install_order is not None:
        return entry.install_order
    if entry.cls is not None:
        cls = cast("type[Product]", resolve_product_class(entry))
    else:
        kind_class = PRODUCT_KINDS.get(entry.kind or "").kind_class
        cls = cast("type[Product]", resolved(kind_class)) if kind_class is not None else Product
    return cls.install_order


def resolve_dev_tool_class(entry: DeclaredEntry) -> "BuildsFromEntry[DevTool]":
    """Resolve a ``[[dev_tools]]`` ``class =`` entry's class, a dev-tool kind class's subclass."""
    return _resolve_kind_class(entry, "dev_tools")


def build_product_class(entry: DeclaredEntry, host: "Host") -> Product:
    """Build a ``[[products]]`` ``class =`` entry: its class's own ``from_entry``."""
    return resolve_product_class(entry).from_entry(entry, host)


def build_dev_tool_class(entry: DeclaredEntry, host: "Host") -> "DevTool":
    """Build a ``[[dev_tools]]`` ``class =`` entry: its class's own ``from_entry``."""
    return resolve_dev_tool_class(entry).from_entry(entry, host)
