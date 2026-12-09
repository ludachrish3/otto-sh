"""Which tests make a generation: one membership, three consequences.

A test joins by carrying :data:`GENERATION` (itself or through its module's
``pytestmark``). From that one membership the package's ``conftest`` hook
``pytest_collection_modifyitems`` applies all three: the xdist group (the mark itself:
a generation is made once per process by ``_generate.collected``, so its readers share
one worker), the lane marker :data:`LANE` (the host-record lane runs these; the unit
lanes deselect them), and the allowance :data:`GENERATION_SECONDS`. A test without it
may not make a scenario: the same ``conftest`` makes ``_generate.collect`` refuse.
"""

import pytest

GENERATION = pytest.mark.xdist_group("host_record_generation")
"""Mark a test (or a module's ``pytestmark``) that makes a scenario: ``collect``,
``collected``, ``generate``, ``Generated``, ``write_all`` or ``check_all``."""

LANE = "host_record_generation"
"""The pytest marker of the host-record lane, registered in ``pyproject.toml``."""

GENERATION_SECONDS = 600
"""The wall-clock allowance of a test in the group; the package's ``conftest`` applies it.

The first such test on a worker may make all the scenarios in its own body. Under
line-and-branch coverage on the slowest supported Python that takes more than the
project's default allowance for one test.
"""
