"""The errors each operation on an instrumented module can return: the reference page's table.

``docs/cli/cov/instrumenting/kmodcov-reference.md`` holds the same rows for the reader
("Errors"), and ``tests/unit/test_kmodcov_errors.py`` keeps the two equal. The chaos lane
accepts an error only where :func:`allowed` says its scenario causes it.
"""

from dataclasses import dataclass

from tests._fixtures.kmodcov_routes import SCENARIOS

OPERATIONS = ("load", "dump", "reset", "unload")


@dataclass(frozen=True)
class ErrorRow:
    """One row of the page's table."""

    operation: str
    error: str
    source: str
    """Who returns it: the library, the kernel's module loader, or the kernel's file calls
    before the library is reached."""
    scenarios: "tuple[str, ...]" = ()
    """The chaos scenarios that cause it; none for one the lane never provokes."""


ERRORS = (
    ErrorRow("load", "EINVAL", "library"),
    ErrorRow("load", "ENOENT", "library"),
    ErrorRow("load", "EPROTO", "library"),
    ErrorRow("load", "EOVERFLOW", "library"),
    ErrorRow("load", "EBUSY", "library"),
    ErrorRow("load", "ENOMEM", "library", ("allocation-failure",)),
    ErrorRow("load", "ENOENT", "loader"),
    ErrorRow("load", "ENOEXEC", "loader"),
    ErrorRow("load", "ENOSPC", "loader"),
    ErrorRow("load", "EEXIST", "loader", ("unload-races",)),
    ErrorRow("load", "EBUSY", "loader", ("unload-races",)),
    ErrorRow("load", "EINVAL", "loader", ("unload-races",)),
    ErrorRow("load", "ENOMEM", "loader", ("allocation-failure",)),
    ErrorRow("dump", "EROFS", "library", ("read-only",)),
    ErrorRow("dump", "ENOSPC", "library", ("full", "allocation-failure")),
    ErrorRow("dump", "ENOENT", "library", ("removed",)),
    ErrorRow("dump", "ENOMEM", "library", ("allocation-failure",)),
    ErrorRow("dump", "ENFILE", "library", ("allocation-failure",)),
    ErrorRow("dump", "ENODEV", "library", ("unload-races",)),
    ErrorRow("dump", "ENOENT", "file", ("unload-races",)),
    ErrorRow("dump", "EACCES", "file", ("unload-races",)),
    ErrorRow("dump", "EINVAL", "file", ("unload-races",)),
    ErrorRow("reset", "ENODEV", "library", ("unload-races",)),
    ErrorRow("reset", "ENOENT", "file", ("unload-races",)),
    ErrorRow("reset", "EACCES", "file", ("unload-races",)),
    ErrorRow("reset", "EINVAL", "file", ("unload-races",)),
    ErrorRow("unload", "EAGAIN", "loader", ("unload-races",)),
    ErrorRow("unload", "EBUSY", "loader"),
    ErrorRow("unload", "ENOENT", "loader"),
)


def allowed(operation: str, scenario: str) -> "frozenset[str]":
    """Return the errors *operation* may end with in *scenario*; success is always allowed."""
    if operation not in OPERATIONS:
        raise ValueError(f"{operation!r} is no operation; they are {', '.join(OPERATIONS)}")
    if scenario not in SCENARIOS:
        raise ValueError(f"{scenario!r} is no scenario; they are {', '.join(SCENARIOS)}")
    return frozenset(
        r.error for r in ERRORS if r.operation == operation and scenario in r.scenarios
    )
