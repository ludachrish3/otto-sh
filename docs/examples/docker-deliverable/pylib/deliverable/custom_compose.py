"""A worked customization of the ``docker_compose`` product kind: one step after the teardown.

Loaded only by ``custom_compose.toml`` beside it, never by this project's own
``settings.toml``. The docs page that teaches it
(``docs/configuration/declared-products-tools.md``) includes this file.
"""

# doc: begin example
from dataclasses import dataclass

from otto.docker import DockerComposeProduct
from otto.host import Host, ProductPlan
from otto.result import Result


@dataclass(kw_only=True)
class PrunedStack(DockerComposeProduct):
    """A compose stack that also removes the image its build made, once the stack is down."""

    image: str
    """The image to remove: a settings key of the entry, because it is a dataclass field."""

    def _remove_image(self) -> str:
        return f"docker image rm {self.image}"

    async def uninstall(self, host: Host) -> Result:
        """Take the stack down as the kind does, then remove the image."""
        result = await super().uninstall(host)  # the kind's docker compose down
        if result.is_ok:
            result = await host.run(self._remove_image())
        return result

    def plan(self, host: Host) -> ProductPlan:
        """Preview the kind's lines and the added step, so ``otto -n`` shows every step."""
        plan = super().plan(host)  # the kind's build, up and down lines
        plan.uninstall.append(self._remove_image())
        return plan
