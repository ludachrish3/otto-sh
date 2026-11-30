"""Negative typing fixture: a bare command name is not a ``verbs=`` value; only the constant is.

The registrations sit in a function body: ``otto.options`` refuses a bad
``verbs=`` when it is called, so at module level a collect-only import
(``--doctest-modules``) would raise. The type checker reads the body all
the same.
"""

import otto


def register_by_a_bare_name() -> None:
    @otto.options(verbs="run")  # ty: ignore[invalid-argument-type]
    class Named:
        level: int = 0

    otto.register_options(Named, verbs="run")  # ty: ignore[invalid-argument-type]
