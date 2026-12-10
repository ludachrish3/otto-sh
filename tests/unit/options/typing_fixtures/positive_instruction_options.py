"""Positive typing fixture: every kind of options class is an ``options=`` value (#1942).

An ``@otto.options`` class, a pydantic dataclass and a stdlib dataclass each
check clean as ``instruction(options=...)`` and ``options_params(...)``. ty
passed the ``@otto.options`` class before the fix as well; pyright, which
Pylance runs, refused it, and ``test_options_class_annotation.py`` pins the
annotation that fixed it. The registrations sit in a function body so a
collect-only import (``--doctest-modules``) registers nothing; the type
checker reads the body all the same.
"""

import dataclasses

import pydantic.dataclasses

import otto
from otto.instructions import instruction
from otto.params import options_params


@otto.options
class Declared:
    level: int = 0


@pydantic.dataclasses.dataclass
class Pydantic:
    level: int = 0


@dataclasses.dataclass
class Plain:
    level: int = 0


def register_each_kind() -> None:
    @instruction(options=Declared)
    async def with_declared(opts: Declared) -> None: ...

    @instruction(options=Pydantic)
    async def with_pydantic(opts: Pydantic) -> None: ...

    @instruction(options=Plain)
    async def with_plain(opts: Plain) -> None: ...

    for cls in (Declared, Pydantic, Plain):
        options_params(cls)
