"""The environment of a child pytest session that collects ``tests/conformance``.

Every test that starts one takes its environment here, so none can reach a real host
because of how the outer run was started: ``OTTO_CONFORMANCE_BED=1`` exported in a shell,
or set by the bed lane, would otherwise turn a hermetic child into a bed run that holds no
bed lease.
"""

import os

VENUE_ENV_VARS = (
    "OTTO_CONFORMANCE_BED",
    "OTTO_CONFORMANCE_PART",
    "OTTO_CONFORMANCE_RUN",
    "OTTO_CONFORMANCE_OBSERVATIONS",
    "OTTO_BED_FILE",
)
"""What selects the venue, the part, the run, where its records go and which bed it uses: a child
is told them, never handed them."""


def conformance_child_env(**explicit: str) -> "dict[str, str]":
    """This process's environment for a conformance child: hermetic unless *explicit* says bed.

    :data:`VENUE_ENV_VARS` and ``PYTEST_ADDOPTS`` are the caller's alone to set; *explicit*
    wins over everything inherited.
    """
    inherited = {name: value for name, value in os.environ.items() if name not in VENUE_ENV_VARS}
    return {**inherited, "PYTEST_ADDOPTS": "", **explicit}
