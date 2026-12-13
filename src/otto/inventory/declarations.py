"""Which inventory tables the settings files declare, read without building anything.

A settings file declares an inventory through ``[inventory]``, ``[creds]`` and
``[[inventories]]``. This module is the one reading of those tables
(:func:`inventory_declaration` for a project file, the parsed user file through
``_read_user_settings``) and the one enumeration of the names they declare
(``_declared_names``). :mod:`otto.inventory.config` builds every inventory
from what is read here; :func:`nothing_declared` answers the one question a
command that builds none still has to ask.

IMPORT DISCIPLINE: this module must stay cheap. It is what a command imports
to learn that no inventory is declared, which is the case for most projects,
so it imports none of what building one needs: no backend configuration
model, no host specification, no credentials overlay, no view. A row of
``tests/unit/test_import_contracts.py`` holds the import to that, and
``tests/unit/inventory/test_declarations.py`` the call. What it
needs from :mod:`otto.config` and :mod:`otto.models.settings` is imported
inside the function that uses it, as :mod:`otto.inventory.config` does and
for the same reason.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from typing_extensions import final

from ..errors import describe_refused
from ..host.inventory_ref import DEFAULT_INVENTORY
from .errors import InventoryError

if TYPE_CHECKING:
    from ..config.project import Project
    from ..models.settings import NamedInventorySpec, UserSettingsModel


@final
@dataclass(frozen=True)
class InventoryDeclaration:
    """One settings file's inventory tables and where they came from.

    The tables are ``[inventory]``, ``[creds]`` and ``[[inventories]]``.
    """

    origin: str
    """The settings file that declared it — for error text."""
    anchor_dir: Path
    """Directory relative paths anchor to (the project root; ``~/.otto`` for the user file)."""
    table: dict[str, Any] = field(default_factory=dict)
    creds_table: dict[str, Any] = field(default_factory=dict)
    """The same file's ``[creds]`` table, ``{}`` when absent (spec 2026-09-06 creds-store §4.2)."""
    inventories: list[dict[str, Any]] = field(default_factory=list)
    """The same file's ``[[inventories]]`` entries as raw tables, ``[]`` when none."""


def _shaped_table(data: "Mapping[str, Any]", key: str, origin: str) -> "Mapping[str, Any]":
    """Return the ``[key]`` table of *data*, ``{}`` when absent; refuse any other shape."""
    value = data.get(key)
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        # A ValueError, not TypeError: a malformed settings file, which every
        # caller already reports as a configuration problem.
        raise ValueError(  # noqa: TRY004 — a settings-file error, as the doctor reports it
            f"{origin}: [{key}] must be a table, got {describe_refused(value)}"
        )
    return value


def inventory_declaration(
    *, data: "Mapping[str, Any]", root: Path, origin: str
) -> InventoryDeclaration | None:
    """Return the inventory tables the settings file *data* declares; ``None`` when it has none.

    The one reader of which inventory tables a settings file declares:
    ``[inventory]``, ``[creds]`` and ``[[inventories]]``, read raw. Bootstrap
    (:func:`~otto.inventory.config.build_inventory`,
    :func:`~otto.inventory.config.build_inventory_view`) calls it over
    each project's parsed settings and the doctor over the file itself, so
    both see one declaration. *root* is the project root, what relative paths
    anchor to; *origin* names the file in error text.

    A file that binds ``default`` only through an ``[[inventories]]`` entry
    named ``default`` is kept, with or without ``[creds]``. An empty table
    counts as absent.

    Raises:
        ValueError: A table has the wrong shape: ``[inventory]`` or ``[creds]``
            that is not a table, ``inventories`` that is not an array of
            tables (``[inventories]`` written with single brackets), or an
            entry that is not a table (``inventories = ["vms"]``). The message
            names *origin* and the key.
    """
    table = _shaped_table(data, "inventory", origin)
    creds = _shaped_table(data, "creds", origin)
    raw = data.get("inventories")
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise ValueError(  # noqa: TRY004 — a settings-file error, as the doctor reports it
            f"{origin}: inventories must be an array of tables, written [[inventories]] "
            f"with double brackets, got {type(raw).__name__}"
        )
    for index, entry in enumerate(raw):
        if not isinstance(entry, Mapping):
            raise ValueError(  # noqa: TRY004 — a settings-file error, as the doctor reports it
                f"{origin}: inventories[{index}] must be a table ([[inventories]] with name "
                f"and backend), got {describe_refused(entry)}"
            )
    if not table and not creds and not raw:
        return None
    return InventoryDeclaration(
        origin=origin,
        anchor_dir=root,
        table=dict(table),
        creds_table=dict(creds),
        inventories=[dict(entry) for entry in raw],
    )


def _settings_files(projects: "Sequence[Project]") -> tuple[Path, ...]:
    """Return each project's settings file, whether or not it declares an inventory."""
    # Deferred: see the module docstring. TOML_SETTINGS_PATH rather than a
    # hand-spelled ".otto"/"settings.toml" — one owner for where a project's
    # settings live, so a relocation cannot leave this error text lying.
    from ..config.scope import TOML_SETTINGS_PATH

    return tuple(project.root / TOML_SETTINGS_PATH for project in projects)


def _project_declarations(projects: "Sequence[Project]") -> list[InventoryDeclaration]:
    """Read each project's inventory declaration through :func:`inventory_declaration`."""
    declarations = []
    for project, settings_file in zip(projects, _settings_files(projects), strict=True):
        try:
            declaration = inventory_declaration(
                data=project.settings, root=project.root, origin=str(settings_file)
            )
        except ValueError as e:
            raise InventoryError(str(e)) from e
        if declaration is not None:
            declarations.append(declaration)
    return declarations


def _read_user_settings(path: "Path | None") -> "UserSettingsModel | None":
    """Read the user settings file once; a broken one is an ``InventoryError`` naming it."""
    from ..config.user_settings import load_user_settings  # deferred: see module docstring

    try:
        return load_user_settings(path=path)
    except ValueError as e:
        raise InventoryError(str(e)) from e


def _entry_names(entries: "Sequence[NamedInventorySpec | Mapping[str, Any]]") -> set[str]:
    """Return the names *entries* declare, read by :func:`~otto.models.settings.entry_name`.

    A raw entry whose ``name`` is not a string names nothing here; parsing it
    (``_file_entries``) refuses it.
    """
    from ..models.settings import entry_name  # deferred: see module docstring

    return {name for entry in entries if isinstance(name := entry_name(entry), str)}


def _named_inventories(
    declarations: list[InventoryDeclaration], user_settings: "UserSettingsModel | None"
) -> set[str]:
    """Return every ``[[inventories]]`` name other than ``default`` the files declare."""
    names = set().union(*(_entry_names(d.inventories) for d in declarations))
    if user_settings is not None:
        names |= _entry_names(user_settings.inventories)
    return names - {DEFAULT_INVENTORY}


def _declares_default(
    declarations: list[InventoryDeclaration], user_settings: "UserSettingsModel | None"
) -> bool:
    """Return whether any file declares a ``default`` table, so building it answers or raises.

    A file binding ``default`` (:func:`~otto.models.settings.binds_default`)
    or declaring ``[creds]``, which the walk refuses without an inventory.
    """
    from ..models.settings import binds_default, bound_table  # deferred: see module docstring

    if any(
        d.creds_table or binds_default(inventory=bound_table(d.table), inventories=d.inventories)
        for d in declarations
    ):
        return True
    return user_settings is not None and (
        user_settings.creds is not None
        or binds_default(inventory=user_settings.inventory, inventories=user_settings.inventories)
    )


def _declared_names(
    declarations: list[InventoryDeclaration], user_settings: "UserSettingsModel | None"
) -> set[str]:
    """Return every inventory name the files declare, ``default`` when one binds it.

    The other names (:func:`_named_inventories`) and ``default`` when a file
    declares its tables (:func:`_declares_default`). A union over the files,
    so one file's names are this over that file alone.
    """
    names = _named_inventories(declarations, user_settings)
    if _declares_default(declarations, user_settings):
        names.add(DEFAULT_INVENTORY)
    return names


def nothing_declared(
    *, projects: "Sequence[Project]", user_settings_path: "Path | None" = None
) -> bool:
    """Return whether no active project and no user file declares any inventory table.

    ``True`` exactly when no project file holds a declaration
    (:func:`inventory_declaration` returns ``None`` for each) and the user
    file declares no name (``_declared_names``). The view built from the
    same files (:func:`~otto.inventory.config.build_inventory_view`) is then
    empty and building it cannot fail, so a caller that only needs to know
    there is no inventory asks here and never imports what builds one.
    ``False`` promises nothing about the view: a declaration may still be
    refused, or bind no name, when it is built.

    The files are read in the order the view's builder reads them, the
    projects' first and then the user file, so a file that cannot be read
    raises here the error the builder would have raised.

    Raises:
        otto.inventory.errors.InventoryError: A project's inventory tables
            have the wrong shape, or the user file cannot be read.
    """
    if _project_declarations(projects):
        return False
    return not _declared_names([], _read_user_settings(user_settings_path))
