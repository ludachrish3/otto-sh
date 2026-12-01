"""
Where ``DeclaredProduct`` was: importing it now names its replacements.

``DeclaredProduct`` served both seams by inheriting from a product and a dev
tool at once. Each seam now has its own ``shell`` kind class:
:class:`~otto.host.product.ShellProduct` for a ``[[products]]`` class and
:class:`~otto.host.dev_tool.ShellTool` for a ``[[dev_tools]]`` class. The
module stays importable so the old import path fails with that fix in the
traceback rather than with "no module named".
"""

REMOVED_MESSAGE = (
    "DeclaredProduct was removed in otto 0.21.0: subclass otto.host.ShellProduct for a "
    "[[products]] class, or otto.host.ShellTool for a [[dev_tools]] class"
)
"""The error importing ``DeclaredProduct`` raises, from this module or from :mod:`otto.host`."""


def __getattr__(name: str) -> object:
    """Raise :data:`REMOVED_MESSAGE` as an ``ImportError`` for ``DeclaredProduct``."""
    if name == "DeclaredProduct":
        raise ImportError(REMOVED_MESSAGE, name=name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
