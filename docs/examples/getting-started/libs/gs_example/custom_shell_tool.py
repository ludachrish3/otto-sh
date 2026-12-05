"""A worked customization of the ``shell`` dev-tool kind: one added install step.

Loaded only by ``custom_shell_tool.toml`` beside it, never by this project's
own ``settings.toml``. The docs page that teaches it
(``docs/configuration/declared-products-tools.md``) includes this file.
"""

# doc: begin example
from otto.host import Host, ProductPlan, ShellTool, planned_final_path, staged_path
from otto.result import Result


class CheckedProbe(ShellTool):
    """A shell dev tool that checks it runs once the install command has made it executable."""

    async def install(self, host: Host) -> Result:
        """Run the entry's install command, then the script once."""
        result = await super().install(host)  # the entry's `install` command, if any
        if result.is_ok:
            script = await staged_path(self, host)
            result = await host.run(f"{script} --version")
        return result

    def plan(self, host: Host) -> ProductPlan:
        """Preview the kind's lines and the script's run, so ``otto -n`` shows every step."""
        plan = super().plan(host)  # the kind's staging and `install` command lines
        if not plan.install_refused:  # unless the kind found the install will not run
            plan.install.append(f"{planned_final_path(self, host)} --version")
        return plan
