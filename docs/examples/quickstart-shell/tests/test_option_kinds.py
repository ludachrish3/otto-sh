"""The test-side kinds of options class: hostless, so it passes anywhere."""

import logging

from quickstart_shell.options import ShellOptions, ShellSuiteOptions

from otto import OttoContext

logger = logging.getLogger(__name__)


class TestOptionKinds:
    """`otto test TestOptionKinds --shell-greeting hey --shell-rounds 2`."""

    async def test_reads_the_global_and_test_only_options(self, ctx: OttoContext) -> None:
        """`--shell-greeting` reaches every command; `--shell-rounds` only `otto test`."""
        greeting = ctx.options(ShellOptions).shell_greeting
        rounds = ctx.options(ShellSuiteOptions).shell_rounds
        assert rounds >= 1
        for n in range(1, rounds + 1):
            logger.info("%s, round %d", greeting, n)
