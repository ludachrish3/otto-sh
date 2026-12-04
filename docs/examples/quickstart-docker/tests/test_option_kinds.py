"""The options a test reads: ``--docker-rounds`` runs banner that many times in its container."""

import logging

from quickstart_docker.options import DockerSuiteOptions
from quickstart_docker.tools import run_tool

from otto import OttoContext

logger = logging.getLogger(__name__)


class TestOptionKinds:
    """`otto test TestOptionKinds --docker-rounds 2`; run_tool reads `--docker-timeout` itself."""

    async def test_banner_answers_every_round(self, ctx: OttoContext) -> None:
        """Each round runs banner in its container, and gets the same answer."""
        rounds = ctx.options(DockerSuiteOptions).docker_rounds
        assert rounds >= 1
        for n in range(1, rounds + 1):
            assert await run_tool("banner", "one two") == "[2] one two"
            logger.info("round %d: banner answered", n)
