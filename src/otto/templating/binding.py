"""The one module that imports the Jsonnet binding.

otto installs the Go ``gojsonnet`` (module ``_gojsonnet``) where it ships a
wheel, chosen by marker in ``pyproject.toml``. :func:`load_binding` imports it
and memoizes the result. Nothing selects a binding: no setting and no
environment variable.

The import happens inside :func:`load_binding`, never at module scope, so a
process that renders nothing loads no binding
(``tests/unit/templating/test_binding.py`` scans ``src/otto`` for any other
site).
"""

import functools
import platform
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import ModuleType
from typing import Protocol

from .errors import TemplatingUnavailableError


class JsonnetBinding(Protocol):
    """The contract the binding meets, the shape its ``evaluate_snippet`` takes.

    *name* is the binding's distribution name, ``gojsonnet``.
    ``import_callback(dir, rel)`` returns the resolved path and the file's bytes.
    A failed evaluation raises ``RuntimeError``, whose first frame is
    ``<file>:<line>:<col>``.
    """

    @property
    def name(self) -> str:
        """The binding's distribution name, ``gojsonnet``."""
        ...

    def evaluate_snippet(
        self,
        filename: str,
        src: str,
        *,
        tla_codes: Mapping[str, str],
        import_callback: Callable[[str, str], tuple[str, bytes]],
        max_stack: int,
        max_trace: int,
    ) -> str:
        """Evaluate *src*, reported as *filename*, and return the JSON it manifests."""
        ...


@dataclass(frozen=True)
class _ModuleBinding:
    """A binding module, named by the distribution that installs it."""

    name: str
    module: ModuleType

    def evaluate_snippet(
        self,
        filename: str,
        src: str,
        *,
        tla_codes: Mapping[str, str],
        import_callback: Callable[[str, str], tuple[str, bytes]],
        max_stack: int,
        max_trace: int,
    ) -> str:
        """Forward to the module's ``evaluate_snippet``, which takes a plain ``dict``."""
        return self.module.evaluate_snippet(
            filename,
            src,
            tla_codes=dict(tla_codes),
            import_callback=import_callback,
            max_stack=max_stack,
            max_trace=max_trace,
        )


NO_BINDING_PREFIX = "Jsonnet templating is not available on"
"""How the "no binding" message starts; nightly's canary reads it in a failed collection."""


def _unavailable_message() -> str:
    """Spell the one "no binding" message, naming the platform and the Python."""
    linux_only = "" if platform.system() == "Linux" else " otto runs on Linux only."
    return (
        f"{NO_BINDING_PREFIX} {platform.system()} {platform.machine()} "
        f"(Python {sys.version_info.major}.{sys.version_info.minor}): otto renders templates "
        "with `gojsonnet`, which is not installed here. otto installs it on CPython 3.10 to "
        f"3.14 on Linux x86_64 and aarch64. Render on one of those.{linux_only}"
    )


@functools.cache
def load_binding() -> JsonnetBinding:
    """Return the installed Jsonnet binding, ``_gojsonnet``.

    Memoized, so the import is tried once per process. Raises
    :class:`~otto.templating.errors.TemplatingUnavailableError` when it does
    not import; that failure is not memoized.

    The module is a compiled extension with no type stubs, which no static
    checker resolves on any platform, hence the ``import-not-found`` ignore.
    """
    try:
        import _gojsonnet  # ty: ignore[import-not-found]
    except ImportError:
        raise TemplatingUnavailableError(_unavailable_message()) from None
    return _ModuleBinding("gojsonnet", _gojsonnet)
