"""A worked customization of the ``shell`` product kind: one added install step.

Loaded only by ``custom_shell_product.toml`` beside it, never by this
project's own ``settings.toml``. The docs page that teaches it
(``docs/configuration/declared-products-tools.md``) includes this file.
"""

# doc: begin example
from otto.host import Host, ProductPlan, ShellProduct, planned_final_path, staged_path
from otto.result import Result


class SelfTestedAgent(ShellProduct):
    """A shell product that runs its own self-test once the install command has run."""

    async def install(self, host: Host) -> Result:
        """Run the entry's install command, then the binary's self-test."""
        result = await super().install(host)  # the entry's `install` command, if any
        if result.is_ok:
            binary = await staged_path(self, host)
            result = await host.run(f"{binary} --self-test")
        return result

    def plan(self, host: Host) -> ProductPlan:
        """Preview the kind's lines and the self-test, so ``otto -n`` shows every step."""
        plan = super().plan(host)  # the kind's staging and `install` command lines
        if not plan.install_refused:  # unless the kind found the install will not run
            plan.install.append(f"{planned_final_path(self, host)} --self-test")
        return plan
