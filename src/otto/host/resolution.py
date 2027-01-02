"""What a host's declared values come to: the layers of a host entry, overlaid in one place.

A host's values come from its host class, its ``os_type`` profile, its lab
entry and ``[host_preferences]``. Five stages turn them into a host, in this
order:

1. **Raw overlay**: :func:`overlay` lays the plain tables over each other,
   and :func:`class_menu_defaults` adds the host class's own lists.
2. **Structural validation**: the spec class validates the overlaid values.
3. **Preference selection**: ``select_preferences`` and
   ``select_option_defaults`` of ``otto.host.capability`` pick what
   ``[host_preferences]`` holds for the host. Option values are overlaid, and
   the result validated, once more.
4. **Contextual validation**: :meth:`~otto.host.HostSpec.validate_in`
   resolves the term, transfer and impairer.
5. **Construction**: :meth:`~otto.host.HostSpec.to_host`. A field nobody set
   is not passed, so the host class's default applies;
   :func:`effective_default` reads that outcome before there is a host.

:mod:`otto.host.factory` runs the stages.
"""

import dataclasses
from typing import TYPE_CHECKING, Any

from typing_extensions import final

from .capability import menu_capabilities

if TYPE_CHECKING:
    from collections.abc import Sequence

    from .os_profile import OsProfile
    from .remote_host import RemoteHost
    from .specs import HostSpec

# Names of the option tables accepted on host dicts and in
# ``[host_preferences."<selector>"]`` blocks. Kept here as the canonical
# option-key set; ``models.settings`` mirrors it and a drift test holds the two
# in lockstep.
#
# Membership is what makes a table merge PER KEY across the profile / host /
# product layers. A table left out still reaches the host — the plain dict
# merge carries it — but the layers replace each other wholesale instead of
# blending, so a product default and a host's own table cannot coexist.
#
# All but the last two are per-protocol. ``userland_options`` describes the DEVICE
# rather than a connection to it, and is here for the same layering reason: an
# os_profile can default a whole host class's answers while a single host pins
# one key inline. ``reboot_options`` bounds the ``reboot`` verb, not a protocol, and
# layers the same way.
OPTIONS_KEYS: frozenset[str] = frozenset(
    {
        "ssh_options",
        "telnet_options",
        "sftp_options",
        "scp_options",
        "ftp_options",
        "nc_options",
        "userland_options",
        "reboot_options",
    }
)


CLASS_RANK = -1
"""A value's layer in :attr:`Overlay.ranks`: a list of the host class's own, below every other."""

PROFILE_RANK = 0
"""A value's layer in :attr:`Overlay.ranks`: the ``os_type`` profile's defaults."""

HOST_RANK = 1
"""A value's layer in :attr:`Overlay.ranks`: the host dict."""

PREFERENCE_RANK = 2
"""A value's layer in :attr:`Overlay.ranks`: a ``[host_preferences]`` option default."""


@final
@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class Overlay:
    """A host entry's layers overlaid into one dict, and the layer each value came from."""

    values: dict[str, Any]
    """The overlaid values, as the host's spec validates them."""

    ranks: dict[str, int]
    """The layer that each value came from. A value is named by its field (``ip``),
    or by its key in a table that merges key by key (``ssh_options.port``)."""


_NO_TABLE: dict[str, Any] = {}
"""An absent option table, as :func:`overlay` overlays one (never written to)."""


def _layered(
    tables: "Sequence[dict[str, Any]]",
    *,
    ranks: dict[str, int],
    prefix: "str | None" = None,
) -> dict[str, Any]:
    """Overlay *tables*, lowest first: each table's keys replace the earlier tables'.

    The one precedence of :func:`overlay`. *ranks* is filled with the table
    each surviving key came from, by its position in *tables* (named
    ``<prefix>.<key>`` for an option table's key).
    """
    merged: dict[str, Any] = {}
    for rank, table in enumerate(tables):
        merged.update(table)
        for name in table:
            ranks[name if prefix is None else f"{prefix}.{name}"] = rank
    return merged


def overlay(
    host_data: dict[str, Any],
    option_defaults: dict[str, dict[str, Any]] | None,
    profile: "OsProfile",
    spec_cls: "type[HostSpec]",
    *,
    host_cls: "type[RemoteHost] | None" = None,
) -> Overlay:
    """Precedence-merge profile defaults, host fields, and product option defaults into one dict.

    Scalars: host > profile, with one exception: when the host entry writes a
    capability list (``valid_transfers`` and so on) but not its pin, the
    profile's pin for that capability is dropped, so the entry's list is
    honoured as written and its first entry is the default. ``*_options``
    tables, per key, lowest→highest: profile default < host field < product
    ``[host_preferences]`` value. Only option keys the target spec declares
    are merged.

    A capability list neither the entry nor the profile writes is *host_cls*'s
    own default list when the class redeclared it and the spec did not, so a
    host class that redeclares only its list selects the same default here as
    when built directly.

    The layers are overlaid by ``_layered``, in the order of
    :data:`PROFILE_RANK`, :data:`HOST_RANK` and :data:`PREFERENCE_RANK`. A
    list filled from *host_cls* ranks below them (:data:`CLASS_RANK`).
    """
    defaults = profile.fields.defaults.thaw_json()
    for cap in menu_capabilities(getattr(spec_cls, "_host_family", None)):
        if cap.menu_field in host_data and cap.pin_field not in host_data:
            defaults.pop(cap.pin_field, None)
    ranks: dict[str, int] = {}
    merged = _layered((defaults, host_data), ranks=ranks)
    if host_cls is not None:
        class_menu_defaults(merged, host_cls, spec_cls, ranks=ranks)

    option_defaults = option_defaults or {}
    opt_keys = OPTIONS_KEYS & set(spec_cls.model_fields)
    for key in opt_keys:
        p = defaults.get(key)
        h = host_data.get(key)
        d = option_defaults.get(key)
        ranks.pop(key, None)  # a table is attributed per key, below
        table = _layered(
            (
                p if isinstance(p, dict) else _NO_TABLE,
                h if isinstance(h, dict) else _NO_TABLE,
                d if isinstance(d, dict) else _NO_TABLE,
            ),
            ranks=ranks,
            prefix=key,
        )
        if table:
            merged[key] = table
        else:
            merged.pop(key, None)
    return Overlay(values=merged, ranks=ranks)


def class_menu_defaults(
    merged: dict[str, Any],
    host_cls: "type[RemoteHost]",
    spec_cls: "type[HostSpec]",
    *,
    ranks: dict[str, int],
) -> None:
    """Set each unwritten capability list in *merged* to *host_cls*'s own default list.

    Only where the class redeclared the list and the spec did not: a spec that
    declares its own default list keeps it, and a stock host's entry stays as
    written. Each list set is given :data:`CLASS_RANK` in *ranks*.

    This is the lab path's counterpart of the constructor, where the class's
    field default applies by itself; :func:`effective_default` is the same idea
    for a scalar field.
    """
    for cap in menu_capabilities(getattr(spec_cls, "_host_family", None)):
        if cap.menu_field in merged:
            continue
        spec_default = spec_cls.model_fields[cap.menu_field].get_default(call_default_factory=True)
        own = declared_default(host_cls, cap.menu_field, call_factory=True)
        if spec_default == cap.default_menu and own is not None and own != spec_default:
            merged[cap.menu_field] = own
            ranks[cap.menu_field] = CLASS_RANK


def declared_default(cls: object, name: str, *, call_factory: bool = False) -> object:
    """Return the default *cls* declares for dataclass field *name*, else ``None``.

    ``None`` too when the field is absent, or declares a default factory and
    *call_factory* is false; with *call_factory*, the factory's fresh value.
    """
    declared = getattr(cls, "__dataclass_fields__", {}).get(name)
    if declared is None:
        return None
    if declared.default is not dataclasses.MISSING:
        return declared.default
    if call_factory and declared.default_factory is not dataclasses.MISSING:
        return declared.default_factory()
    return None


def effective_default(
    spec: object, cls: object, name: str, *, call_factory: bool = False
) -> object:
    """Return the value field *name* reaches the host with: the entry's, else *cls*'s default.

    A field the entry set (directly or through its profile) is forwarded, so
    its value wins; an omitted one is not, so the host class's own declared
    default applies (:func:`declared_default`).
    """
    if name in getattr(spec, "model_fields_set", ()):
        return getattr(spec, name, None)
    return declared_default(cls, name, call_factory=call_factory)
