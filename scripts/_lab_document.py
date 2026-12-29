#!/usr/bin/env python3
"""The scripts' one read of a bed cell's lab file, and the addresses ``lab-reachability`` pings.

A bed cell's lab file (the Makefile's ``LAB_FILE``) is ``tech1/lab.jsonnet``:
a Jsonnet entry, never read as raw JSON. Every script that reads it (the bed
lease, the bed reap, the lab health check) reads it here, through otto's one
lab-document reader (:func:`otto.labs.documents.read_lab_document`), so a
script sees exactly the document otto loads:

- :func:`read_cell_document` returns the file's validated sections. A
  ``.jsonnet`` cell is rendered as ``load_lab(search_paths=[cell])`` renders
  it (:func:`otto.labs.loader.prepare_source_for_paths`), under
  :func:`otto.labs.loader.search_paths_view`, ``load_lab``'s own view for
  it: no inventory, and the user settings file's protected-file catalog,
  which refuses when that file cannot be read. A ``.json`` file is read as
  it is.
- :func:`load_cell_lab` loads the cell's labs as ``otto.load_lab`` does;
  :func:`load_cell_labs` does so after registering the cell's custom frames.
- :func:`resolve_labs` is the one decision of which labs a run's bed has (its
  "view"); :func:`cell_hosts` and :func:`management_addresses` keep to the
  hosts those labs hold. A lab whose ``metadata`` says ``requested_only`` is in
  a view only when the view names it, so the whole bed, which names no lab,
  never holds the hosts only that lab has (:data:`REQUESTED_ONLY`).

Usage::

    uv run python scripts/_lab_document.py reach <lab file> [--labs a,b]

prints one management address per line (each host entry's ``ip``) and never
the document, so ``make lab-reachability`` pings the bed without going
through ``otto lab render``, which refuses tech1's inline passwords.
"""

import argparse
import sys
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from otto.labs.documents import RenderInputs
    from otto.labs.loader import Lab

CUSTOM_HOSTS = Path(__file__).resolve().parent.parent / "tests" / "custom_hosts"
"""The shared frame package the cell's labs need (``zephyr-inline``); projects ``init`` it."""


REQUESTED_ONLY = "requested_only"
"""The lab ``metadata`` key that keeps a lab out of the whole bed.

A lab that sets it to ``true`` is in a view that names it and in no other. The guests only a
runner has (``modules``) are declared that way: the local bed has none, so a run that names no
view neither probes, reaps, reserves nor counts them. The key is data in the lab file, so no
script spells a lab's name to leave it out.
"""


def cell_render_inputs(path: Path) -> "RenderInputs | None":
    """Return what the cell *path* renders with, or ``None`` for a file read as it is.

    A ``.jsonnet`` cell is the entry of the ``jsonnet`` source
    ``load_lab(search_paths=[path])`` builds, rendered under the view
    ``load_lab`` renders it under (:func:`otto.labs.loader.search_paths_view`).

    Raises:
        LabRepositoryError: The source has no entry file at *path*.
    """
    from otto.labs.jsonnet_source import JsonnetSourceInputs
    from otto.labs.loader import prepare_source_for_paths, search_paths_view

    inputs = JsonnetSourceInputs.of_prepared(prepare_source_for_paths([path]))
    return None if inputs is None else inputs.render_inputs(search_paths_view())


def read_cell_document(path: Path) -> dict[str, Any]:
    """Return the validated ``labs``/``elements``/``links`` sections of the cell's lab file *path*.

    Read by :func:`otto.labs.documents.read_lab_document`, the one reader,
    with :func:`cell_render_inputs`: secret values are wrapped
    (``SecretStr``), as every otto reader leaves them.

    Raises:
        LabRepositoryError: Naming *path*, when it cannot be read, rendered
            or parsed.
    """
    from otto.labs.documents import read_lab_document

    return read_lab_document(path, render=cell_render_inputs(path)).sections


def load_cell_lab(path: Path, labnames: "str | list[str]", **kwargs: Any) -> "Lab":
    """Load *labnames* from the cell's lab file *path*: ``load_lab(search_paths=[path])``.

    *kwargs* go to :func:`otto.load_lab`, whose default view renders a
    ``.jsonnet`` cell (:func:`otto.labs.loader.search_paths_view`). The frames
    the cell's hosts name must be registered first (``custom_hosts``).
    """
    import otto

    return otto.load_lab(labnames, search_paths=[path], **kwargs)


def entry_host_id(host: dict[str, Any]) -> str:
    """Compose otto's host id from a flat host entry's element/board/slot fields.

    Delegates to :func:`otto.host.remote_host.make_host_id`, the single source
    of the id format. A host with no ``board`` has the bare element as its id;
    the element's ``id`` is data and never part of it.
    """
    from otto.host.remote_host import make_host_id

    return make_host_id(host["element"], host.get("board"), host.get("slot"))


def default_labs(path: Path) -> list[str]:
    """Return the labs of the whole bed: every declared lab but the ones that are requested only.

    A lab is requested only when its ``metadata`` sets :data:`REQUESTED_ONLY` to ``true``.
    """
    document = read_cell_document(path)
    left_out = requested_only_labs(document)
    return [name for name in document["labs"] if name not in left_out]


def requested_only_labs(document: dict[str, Any]) -> set[str]:
    """Return the names of the labs of *document* that are requested only.

    THE one decision of which labs the whole bed leaves out, over a lab document (the cell's,
    or one a test made). A lab is requested only when its ``metadata`` sets
    :data:`REQUESTED_ONLY` to ``true``.
    """
    return {
        name
        for name, lab in document["labs"].items()
        if isinstance(lab, dict)
        and isinstance(lab.get("metadata"), dict)
        and lab["metadata"].get(REQUESTED_ONLY) is True
    }


def resolve_labs(path: Path, names: "list[str] | None") -> list[str]:
    """Return the labs a run's bed has: *names* checked against the cell's ``labs`` table.

    THE one decision of what a view is. ``None`` is the whole bed (no view named):
    every declared lab but the requested-only ones (:func:`default_labs`); otherwise
    *names* in the order given, each once, requested-only labs included. A name the file
    does not declare, or an empty list, is refused, never read as "everything"
    or "nothing": a script that holds, probes or reaps the wrong set of hosts
    is worse than one that stops.

    Raises:
        LabRepositoryError: *names* is empty or holds a name the file does not
            declare (naming it and the declared ones), or the file cannot be read.
    """
    from otto.labs.errors import LabRepositoryError

    declared = list(read_cell_document(path)["labs"])
    if names is None:
        return default_labs(path)
    if not names:
        raise LabRepositoryError(
            f"no lab named for the view of {path}; declared labs: {', '.join(declared)}"
        )
    unknown = [name for name in dict.fromkeys(names) if name not in declared]
    if unknown:
        raise LabRepositoryError(
            f"unknown lab(s) {', '.join(map(repr, unknown))} for the view of {path}; "
            f"declared labs: {', '.join(declared)}"
        )
    return list(dict.fromkeys(names))


def load_cell_labs(path: Path, names: list[str]) -> "Lab":
    """Load the cell's labs *names* as one otto Lab, registering the shared frame package first.

    The one loader of the scripts: the frames the cell's hosts name
    (``custom_hosts``) must be registered before :func:`load_cell_lab`.
    """
    if str(CUSTOM_HOSTS) not in sys.path:
        sys.path.insert(0, str(CUSTOM_HOSTS))
    import custom_hosts  # noqa: F401 — registers the frames the cell's hosts name

    return load_cell_lab(path, names)


def cell_hosts(path: Path, labs: "list[str] | None" = None) -> list[dict[str, Any]]:
    """Return the host entries of the cell's lab file *path* as flat dicts, in document order.

    THE scripts' one walk of the document's ``elements[].hosts[]``
    (:func:`read_cell_document`, so passwords arrive wrapped). Since lab.json
    v2 a host entry lives under its element and no longer carries
    ``element``/``element_id`` itself: they are stamped back on here, which is
    exactly what otto's own loader does before host validation.

    ``None`` for *labs* is every entry of the file, but those only a requested-only lab holds
    (:data:`REQUESTED_ONLY`). Otherwise it is the view
    (:func:`resolve_labs`): the entries whose host the loaded labs hold
    (:func:`load_cell_labs`), so a lab's membership is otto's own reading. A
    view that holds no host is refused: nothing to probe is not "healthy".
    """
    from otto.host.builtin_hosts import is_builtin_host

    names = None if labs is None else resolve_labs(path, labs)
    if names is None and requested_only_labs(read_cell_document(path)):
        # the whole bed leaves a requested-only lab out: its hosts are the view's, not the file's
        names = resolve_labs(path, None)
    wanted = None
    if names is not None:
        # the loader injects the built-in runner host into every lab: not a declaration
        loaded = load_cell_labs(path, names).hosts
        wanted = {host_id for host_id, host in loaded.items() if not is_builtin_host(host)}
    declared: list[dict[str, Any]] = []
    for element in read_cell_document(path)["elements"]:
        for host in element["hosts"]:
            flat = {**host, "element": element["name"]}
            if element.get("id") is not None:
                flat["element_id"] = element["id"]
            declared.append(flat)
    if wanted is None:
        return declared
    from otto.labs.errors import LabRepositoryError

    ids = [entry_host_id(flat) for flat in declared]
    twice = sorted(i for i, seen in Counter(ids).items() if seen > 1 and i in wanted)
    if twice:
        raise LabRepositoryError(
            f"host id(s) {', '.join(map(repr, twice))} are declared more than once in {path}, "
            f"so the view {', '.join(names or [])} cannot say which declaration it holds"
        )
    hosts = [flat for flat, host_id in zip(declared, ids, strict=True) if host_id in wanted]
    if not hosts:
        raise LabRepositoryError(f"the view {', '.join(names or [])} of {path} holds no host")
    return hosts


def management_addresses(path: Path, labs: "list[str] | None" = None) -> list[str]:
    """Return every host entry's ``ip`` in the cell's lab file *path* (see :func:`cell_hosts`)."""
    return [host["ip"] for host in cell_hosts(path, labs) if "ip" in host]


def lab_names(raw: str) -> list[str]:
    """Split a ``--labs`` value on commas; an empty value is the empty (refused) view."""
    return raw.split(",") if raw else []


def add_labs_argument(parser: argparse.ArgumentParser) -> None:
    """``--labs a,b``: the labs a run's bed has (the view); absent is the whole bed."""
    parser.add_argument(
        "--labs",
        type=lab_names,
        default=None,
        metavar="a,b",
        help="the labs this run's bed has, from the lab file's `labs` table (default: all of them)",
    )


def main(argv: "list[str] | None" = None) -> int:
    """Run ``reach``: print the cell's management addresses, one per line; 0 read, 1 not."""
    parser = argparse.ArgumentParser(description="read a bed cell's lab file")
    verbs = parser.add_subparsers(dest="verb", required=True)
    reach = verbs.add_parser("reach", help="print every host's management address, one per line")
    reach.add_argument("lab", type=Path, help="the cell's lab file (lab.jsonnet)")
    add_labs_argument(reach)
    args = parser.parse_args(argv)
    from otto.labs.errors import LabRepositoryError

    try:
        addresses = management_addresses(args.lab, args.labs)
    except LabRepositoryError as exc:
        print(f"_lab_document: {exc}", file=sys.stderr)
        return 1
    for address in addresses:
        print(address)
    return 0


if __name__ == "__main__":
    sys.exit(main())
