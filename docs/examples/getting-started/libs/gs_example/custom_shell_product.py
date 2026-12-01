"""A worked customization of the ``shell`` product kind: one added install step.

Loaded only by ``custom_shell_product.toml`` beside it, never by this
project's own ``settings.toml``. The docs page that teaches it
(``docs/configuration/declared-products-tools.md``) includes this file.
"""

# doc: begin example
from otto.host import Host, ProductPlan, ShellProduct
from otto.result import Result


class SelfTestedAgent(ShellProduct):
    """A shell product that runs its own self-test once the install command has run."""

    async def install(self, host: Host) -> Result:
        """Run the entry's install command, then the binary's self-test."""
        result = await super().install(host)  # the entry's `install` command, if any
        if result.is_ok:
            binary = (await self.resolved_stage_dir(host)) / self.artifact.name
            result = await host.run(f"{binary} --self-test")
        return result

    def plan(self, host: Host) -> ProductPlan:
        """Preview the kind's lines and the self-test, so ``otto -n`` shows every step."""
        plan = super().plan(host)  # the kind's staging and `install` command lines
        if not plan.install_refused:
            plan.install.append(f"{self.planned_stage_dir(host)}/{self.artifact.name} --self-test")
        return plan
