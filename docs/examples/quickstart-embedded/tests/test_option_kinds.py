"""The test-side kinds of options class: hostless, so it passes anywhere."""

import logging

from quickstart_embedded.options import EmbeddedOptions, EmbeddedSuiteOptions

from otto import OttoContext

logger = logging.getLogger(__name__)


class TestOptionKinds:
    """`otto test TestOptionKinds --embedded-greeting hey --embedded-rounds 2`."""

    async def test_reads_the_global_and_test_only_options(self, ctx: OttoContext) -> None:
        """`--embedded-greeting` reaches every command; `--embedded-rounds` only `otto test`."""
        greeting = ctx.options(EmbeddedOptions).embedded_greeting
        rounds = ctx.options(EmbeddedSuiteOptions).embedded_rounds
        assert rounds >= 1
        for n in range(1, rounds + 1):
            logger.info("%s, round %d", greeting, n)
