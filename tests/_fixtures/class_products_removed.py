"""A 0.20.0-style module that still subclasses the removed ``DeclaredProduct``."""

from otto.host import DeclaredProduct


class Old(DeclaredProduct):
    pass
