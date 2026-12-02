"""A product kind registered from outside ``otto.host``, and a ``class =`` subclass of it."""

from dataclasses import dataclass

from otto.host.product import ShellProduct


@dataclass(kw_only=True)
class ExternalProduct(ShellProduct):
    """A kind class an init module registers with ``kind_class=``."""


@dataclass(kw_only=True)
class SubOfExternal(ExternalProduct):
    """What a ``[[products]]`` ``class =`` entry names: a subclass of the external kind."""


def external_kind(entry, host):
    """The external kind's factory."""
    return ExternalProduct.from_entry(entry, host)


class NoFromEntry:
    """A class with no ``from_entry``: refused as a kind class."""
