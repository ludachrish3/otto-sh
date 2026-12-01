"""A worked customization of the ``kmod`` dev-tool kind: one step after the load.

Loaded only by ``custom_kmod_tool.toml`` beside it, never by this project's
own ``settings.toml``. The docs page that teaches it
(``docs/configuration/declared-products-tools.md``) includes this file.
"""

# doc: begin example
from otto.host import Host, KmodTool, ProductPlan
from otto.result import Result


class OpenTestDriver(KmodTool):
    """A test driver whose device node the (non-root) test user must be able to open."""

    def _open_up(self) -> str:
        return f"chmod 0666 /dev/{self.module_name}"

    async def install(self, host: Host) -> Result:
        """Load the module as the kind does, then open its device node."""
        result = await super().install(host)  # the kind's load: insmod
        if result.is_ok:
            result = await host.run(self._open_up(), sudo=True)
        return result

    def plan(self, host: Host) -> ProductPlan:
        """Preview the kind's lines and the added step, so ``otto -n`` shows every step."""
        plan = super().plan(host)  # the kind's insmod and rmmod lines
        if not plan.install_refused:
            plan.install.append(f"sudo {self._open_up()}")
        return plan
