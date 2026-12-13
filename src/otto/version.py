"""Package version accessor for otto-sh.

Importing this module reads nothing and imports nothing: the root command
tree imports it for every command, and only a few ever print or stamp the
version. :func:`get_version` loads :mod:`importlib.metadata` on its first call
and asks it once per process.
"""

_resolved: "list[str]" = []
"""The version :func:`get_version` resolved, once it has: empty until then."""


def get_version() -> str:
    """Get `otto`'s package version.

    The installed distribution's version, as :func:`importlib.metadata.version`
    reports it for an editable install and a wheel install alike. It is
    resolved on the first call and that answer serves the rest of the
    process: the running code does not change version, and one command may
    ask many times (``otto schema export`` stamps every document it writes).

    Raises:
        importlib.metadata.PackageNotFoundError: No ``otto-sh`` distribution
            is installed (otto imported from a bare source tree). Nothing is
            kept, so every call raises it.
    """
    if not _resolved:
        # Function scope, and through the module: importing the metadata
        # library is most of what this module used to cost at import, and a
        # caller that replaces `importlib.metadata.version` is honoured
        # whether it did so before or after this module was imported.
        import importlib.metadata

        _resolved.append(importlib.metadata.version("otto-sh"))
    return _resolved[0]
