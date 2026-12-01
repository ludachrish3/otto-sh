"""A user-style module with string annotations, for the class-factory tests."""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from otto.host.product import ShellProduct


@dataclass
class Stringy(ShellProduct):
    LIMIT: ClassVar[int] = 3
    slot: int = 0
