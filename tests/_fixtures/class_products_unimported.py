"""A kind module the lazy-resolution test registers by ``Ref`` and expects never imported."""

from dataclasses import dataclass

from otto.host.dev_tool import ShellTool
from otto.host.product import ShellProduct


@dataclass(kw_only=True)
class UnimportedProduct(ShellProduct):
    """A product kind class no ordinary ``class =`` entry subclasses."""


@dataclass(kw_only=True)
class UnimportedTool(ShellTool):
    """A dev-tool kind class no ordinary ``class =`` entry subclasses."""


def unimported_kind(entry, host):
    """The kind's factory."""
    return UnimportedProduct.from_entry(entry, host)
