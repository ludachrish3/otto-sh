"""A module whose dataclass definition raises ``TypeError`` at import."""

from dataclasses import dataclass

from otto.host.product import ShellProduct


@dataclass
class Bad(ShellProduct):
    first: int = 0
    second: int  # ty: ignore[dataclass-field-order] — the TypeError under test
