"""The options a test reads: ``--embedded-rounds`` calls the extension that many times."""

import logging

import pytest
from quickstart_embedded import call_fn
from quickstart_embedded.options import EmbeddedSuiteOptions

from otto import OttoContext

logger = logging.getLogger(__name__)


@pytest.mark.ensure("installed")
class TestOptionKinds:
    """`otto test TestOptionKinds --embedded-rounds 2`; call_fn reads `--embedded-timeout`."""

    async def test_the_extension_answers_every_round(self, ctx: OttoContext) -> None:
        """Each round calls one exported function on dut, and reads the same result."""
        rounds = ctx.options(EmbeddedSuiteOptions).embedded_rounds
        assert rounds >= 1
        for n in range(1, rounds + 1):
            assert "op_clamp_in=7" in await call_fn("mathops", "op_clamp_in")
            logger.info("round %d: op_clamp_in printed 7", n)
