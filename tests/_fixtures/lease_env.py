"""The environment a bed-lease test hands the script: the process's, minus the lease namespace.

A `make gate-tip` launched with `BED_LEASE_WAIT=<s>` (the documented way to queue behind
another gate) runs the lease tests with that variable in their environment; a test whose
"second acquire is refused" case inherited it waited for the first holder and took the lease
instead (#819). A guard must inject the condition it tests, never inherit it from the runner,
so every ``BED_LEASE_*`` key is dropped here and each case sets only what it needs. The
same holds for ``BED_LABS``, the Makefile's view of the bed: a case names its own labs.
"""

import os

VIEW_ENV = "BED_LABS"
"""The Makefile's view variable: no script reads it, but a test must not inherit one."""
LEASE_ENV_PREFIX = "BED_LEASE_"
"""The namespace of the script's variables; a test pins that every read it makes is inside it."""


def lease_free_environ(**overrides: str) -> "dict[str, str]":
    """Return ``os.environ`` without ``BED_LEASE_*`` keys and ``BED_LABS``, plus *overrides*."""
    env = {
        k: v for k, v in os.environ.items() if not k.startswith(LEASE_ENV_PREFIX) and k != VIEW_ENV
    }
    env.update(overrides)
    return env
