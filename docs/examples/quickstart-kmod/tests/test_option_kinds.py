"""The options a test reads: ``--kmod-rounds`` writes a line to the module that many times."""

import logging

import pytest
from quickstart_kmod.options import KmodSuiteOptions
from quickstart_kmod.wordcount import count_words

from otto import OttoContext

logger = logging.getLogger(__name__)


@pytest.mark.ensure("installed")
class TestOptionKinds:
    """`otto test TestOptionKinds --kmod-rounds 2`; the ensure load reads `--kmod-line` too."""

    async def test_the_module_counts_every_round(self, ctx: OttoContext) -> None:
        """Each round writes one line to the module on dut, and reads the same count back."""
        rounds = ctx.options(KmodSuiteOptions).kmod_rounds
        assert rounds >= 1
        line = "one two"
        for n in range(1, rounds + 1):
            assert await count_words(line) == len(line.split())
            logger.info("round %d: the module counted %r", n, line)
