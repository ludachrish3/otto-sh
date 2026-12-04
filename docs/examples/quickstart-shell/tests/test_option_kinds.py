"""The options a test reads: ``--shell-rounds`` runs each tool that many times on dut."""

import logging

from quickstart_shell.options import ShellSuiteOptions
from quickstart_shell.tools import run_tool

from otto import OttoContext

logger = logging.getLogger(__name__)


class TestOptionKinds:
    """`otto test TestOptionKinds --shell-rounds 2`; run_tool reads `--shell-timeout` itself."""

    async def test_the_tools_answer_every_round(self, ctx: OttoContext) -> None:
        """Each round runs both tools on dut, and gets the same answers."""
        rounds = ctx.options(ShellSuiteOptions).shell_rounds
        assert rounds >= 1
        for n in range(1, rounds + 1):
            assert await run_tool("wordcount", "one two") == "2"
            assert await run_tool("shout", "hey") == "HEY"
            logger.info("round %d: both tools answered", n)
