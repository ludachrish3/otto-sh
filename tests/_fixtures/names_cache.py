"""Write a completion cache's ``names`` section from a few given keys: the test writer.

:func:`write_names` stores :func:`empty_names` with the given keys over it,
through :func:`otto.config.completion_cache.write_sections`, the writer
``entry()`` uses. The keys and their empty values are
:data:`otto.config.completion_cache.NAMES_KEYS`'; nothing here lists them
again (#1396).
"""

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from otto.config.project import Project


def empty_names(loaded_projects: "Sequence[Project]") -> "dict[str, Any]":
    """The ``names`` payload of a workspace whose registries are empty, every key valid.

    Each optional key is its :data:`~otto.config.completion_cache.NAMES_KEYS`
    default. The required ones are what an empty workspace collects: no
    instructions and no hosts, *loaded_projects*' scope records, and an empty
    owner map for every owned key.
    """
    from otto.config import completion_cache as cc

    required: "dict[str, Any]" = {
        "instructions": [],
        "hosts": [],
        "project_scopes": cc.collect_project_scopes(list(loaded_projects)),
        "owners": {key: {} for key in cc.PAYLOAD_OWNERS},
    }
    return {
        key: required[key] if spec.default is None else spec.default()
        for key, spec in cc.NAMES_KEYS.items()
    }


def write_names(
    loaded_projects: "Sequence[Project]",
    instructions: "list[dict[str, Any]] | None" = None,
    hosts: "list[str] | None" = None,
    *,
    shim: "dict[str, Any] | None" = None,
    digests: "dict[str, str] | None" = None,
    tainted: bool = False,
    **overrides: Any,
) -> None:
    """Write ``{**empty_names(loaded_projects), **given}`` as the ``names`` section.

    *instructions*, *hosts* and *overrides* are ``names`` keys; one
    :data:`~otto.config.completion_cache.NAMES_KEYS` does not hold is a
    ``KeyError``, so a misspelt key fails rather than writing nothing. A key
    given ``None`` keeps its empty value. *shim* is written in the same atomic
    update when given; *digests* and *tainted* are
    :func:`~otto.config.completion_cache.write_sections`'.
    """
    from otto.config import completion_cache as cc

    given = {"instructions": instructions, "hosts": hosts, **overrides}
    unknown = sorted(set(given) - set(cc.NAMES_KEYS))
    if unknown:
        raise KeyError(f"not names keys: {unknown}")
    names = empty_names(loaded_projects)
    names.update({key: value for key, value in given.items() if value is not None})
    payloads: "dict[str, dict[str, Any]]" = {"names": names}
    if shim is not None:
        payloads["shim"] = shim
    cc.write_sections(list(loaded_projects), payloads, tainted=tainted, digests=digests)
