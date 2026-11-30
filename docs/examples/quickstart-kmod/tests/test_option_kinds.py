"""The test-side kinds of options class: hostless, so it passes anywhere."""

import logging

from quickstart_kmod.options import KmodOptions, KmodSuiteOptions

from otto import OttoContext

logger = logging.getLogger(__name__)


class TestOptionKinds:
    """`otto test TestOptionKinds --kmod-greeting hey --kmod-rounds 2`."""

    async def test_reads_the_global_and_test_only_options(self, ctx: OttoContext) -> None:
        """`--kmod-greeting` reaches every command; `--kmod-rounds` only `otto test`."""
        greeting = ctx.options(KmodOptions).kmod_greeting
        rounds = ctx.options(KmodSuiteOptions).kmod_rounds
        assert rounds >= 1
        for n in range(1, rounds + 1):
            logger.info("%s, round %d", greeting, n)
