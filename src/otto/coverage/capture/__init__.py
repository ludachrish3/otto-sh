"""Coverage capture: running gcov into a tracefile, and git-based anchoring and remapping.

Every name is exported lazily (PEP 562), the shape every otto package shares:
importing the package does not import gcov's runner or its parsers. The
resolver does not write a resolved name back into the module dict; see
``otto.config``'s ``__dir__`` for why.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .gcov_capture import GcovCapture as GcovCapture

# name -> the module that defines it, imported on first access by __getattr__.
_LAZY_ATTRS: dict[str, str] = {
    "GcovCapture": "otto.coverage.capture.gcov_capture",
}


def __getattr__(name: str) -> object:
    """PEP 562 lazy resolver for otto.coverage.capture's public exports."""
    import importlib

    if name in _LAZY_ATTRS:
        return getattr(importlib.import_module(_LAZY_ATTRS[name]), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    """Include the lazy exports in dir()/tab-completion; the module dict holds none of them."""
    return sorted(set(globals()) | set(_LAZY_ATTRS))


__all__ = [
    "GcovCapture",
]
