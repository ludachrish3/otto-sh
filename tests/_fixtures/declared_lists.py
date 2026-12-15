"""Shared declared-list content (#2118): one board table, as Jsonnet and as the entries it means.

:data:`BOARD_LIST` is a ``.otto/products.jsonnet`` that builds two boards by
three variants; :data:`BOARD_ENTRIES` is the same list written out, in order,
for the TOML and plain-JSON forms a test compares it with. :func:`list_objects` and
:func:`example_list` read a list file's entry objects, as the docs example tests do.
"""

from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from otto.config.scope import Seam

BOARD_LIST = """\
local boards = ['rev1', 'rev2'];
local variants = [
  {variant: 'field', suffix: '-field'},
  {variant: 'debug', suffix: '-debug'},
  {variant: null, suffix: ''},
];
[
  {
    name: 'fw',
    kind: 'shell',
    artifact: 'build/fw-%s%s.bin' % [board, v.suffix],
    match: {hw_version: board},
  } + (if v.variant == null then {} else {variant: v.variant})
  for board in boards
  for v in variants
]
"""

BOARD_ENTRIES: "list[dict[str, object]]" = [
    {
        "name": "fw",
        "kind": "shell",
        "artifact": f"build/fw-{board}{suffix}.bin",
        "match": {"hw_version": board},
        **({"variant": variant} if variant else {}),
    }
    for board in ("rev1", "rev2")
    for variant, suffix in (("field", "-field"), ("debug", "-debug"), (None, ""))
]


def toml_arrays(lists: "dict[str, list[dict[str, object]]]") -> str:
    """Return *lists* (seam → entries) as ``settings.toml`` arrays of tables, order kept."""
    import tomlkit

    doc = tomlkit.document()
    for seam, entries in lists.items():
        array = tomlkit.aot()
        for entry in entries:
            table = tomlkit.table()
            for key, value in entry.items():
                table[key] = value
            array.append(table)
        doc[seam] = array
    return tomlkit.dumps(doc)


def list_objects(path: Path, *, project: Path | None = None) -> list[dict[str, Any]]:
    """Return the entry objects the list file *path* holds: a ``.json`` file parsed, a
    ``.jsonnet`` file rendered.

    The render is otto's (:func:`otto.templating.render.render`), under the import
    roots a list of the project at *project* gets
    (:func:`otto.config.declared_lists.list_import_roots`), or under none without
    *project* (a fragment that imports nothing). Nothing is protected: the files read
    are the checkout's own examples, never a user's inventory. Validation is the
    caller's, as the loader's is (:func:`otto.config.declared_lists.entries_from_objects`).
    """
    import json

    from otto.config.declared_lists import list_import_roots
    from otto.inventory.config import ProtectedPaths
    from otto.templating.imports import ImportPolicy
    from otto.templating.render import RenderRequest, render

    if path.suffix == ".json":
        return json.loads(path.read_text(encoding="utf-8"))
    roots = () if project is None else tuple(list_import_roots(project, import_paths=()))
    policy = ImportPolicy(roots=roots, protected=ProtectedPaths(files=frozenset()))
    value = render(RenderRequest(entry=path, tla=None, policy=policy)).value()
    assert isinstance(value, list), f"{path} renders {type(value).__name__}, not a list"
    return value


def example_list(project: Path, seam: "Seam") -> list[dict[str, Any]]:
    """Return the entry objects *project*'s default *seam* list file holds (:func:`list_objects`).

    The file is the one :func:`otto.config.scope.default_candidates` names
    that exists; the project must have one.
    """
    from otto.config.scope import default_candidates

    (path,) = [p for p in default_candidates(project, seam=seam) if p.is_file()]
    return list_objects(path, project=project)
