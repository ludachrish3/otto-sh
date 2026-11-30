"""The test-side kinds of options class: hostless, so it passes anywhere."""

import logging

from quickstart_docker.options import DockerOptions, DockerSuiteOptions

from otto import OttoContext

logger = logging.getLogger(__name__)


class TestOptionKinds:
    """`otto test TestOptionKinds --docker-greeting hey --docker-rounds 2`."""

    async def test_reads_the_global_and_test_only_options(self, ctx: OttoContext) -> None:
        """`--docker-greeting` reaches every command; `--docker-rounds` only `otto test`."""
        greeting = ctx.options(DockerOptions).docker_greeting
        rounds = ctx.options(DockerSuiteOptions).docker_rounds
        assert rounds >= 1
        for n in range(1, rounds + 1):
            logger.info("%s, round %d", greeting, n)
