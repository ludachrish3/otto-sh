"""A worked customization of the ``docker_image`` product kind: one step after the run.

Loaded only by ``custom_docker_image.toml`` beside it, never by this
project's own ``settings.toml``. The docs page that teaches it
(``docs/configuration/declared-products-tools.md``) includes this file.
"""

# doc: begin example
from otto.host import DockerImageProduct, Host, ProductPlan
from otto.result import Result


class CheckedBanner(DockerImageProduct):
    """An image product whose container must answer before the install counts as done."""

    def _answer(self) -> str:
        return f"docker exec {self.container_name} banner --version"

    async def install(self, host: Host) -> Result:
        """Start the container as the kind does, then ask it to answer."""
        result = await super().install(host)  # the kind's docker run -d
        if result.is_ok:
            result = await host.run(self._answer())
        return result

    def plan(self, host: Host) -> ProductPlan:
        """Preview the kind's lines and the added step, so ``otto -n`` shows every step."""
        plan = super().plan(host)  # the kind's docker rm, docker run and docker rm -f lines
        if not plan.install_refused:
            plan.install.append(self._answer())
        return plan
