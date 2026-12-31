"""The hosts of the bed's lab document as otto's own loader builds them, one set per lab.

A match table (``host_matches``) reads attributes of a real host (``os_type``, ``ip``,
``element.name``, ``os_name``...), so a check of which hosts an entry reaches must ask real hosts,
never a stand-in that holds an id. :func:`hosts_by_lab` loads each lab of ``scripts/lab_health``'s
default lab file through ``scripts._lab_document.load_cell_labs`` (the scripts' one loader, which
registers the shared custom hosts), so each host is built by ``create_host_from_dict`` and carries
the ``source_lab`` the loader stamps.
"""

import functools
from typing import Any

from tests._fixtures.paths import CHECKOUT_ROOT


@functools.cache
def hosts_by_lab() -> "dict[str, tuple[Any, ...]]":
    """Return ``{lab: hosts}`` for every lab of the bed's lab file, the built-in runner left out."""
    from otto.host.builtin_hosts import is_builtin_host
    from scripts._lab_document import load_cell_labs, resolve_labs
    from scripts.lab_health import DEFAULT_HOSTS

    path = CHECKOUT_ROOT / DEFAULT_HOSTS
    return {
        lab: tuple(h for h in load_cell_labs(path, [lab]).hosts.values() if not is_builtin_host(h))
        for lab in resolve_labs(path, None)
    }


def host_in(host_id: str, lab: str) -> Any:
    """Return the host *host_id* as the loader builds it in *lab*."""
    return next(h for h in hosts_by_lab()[lab] if h.id == host_id)
