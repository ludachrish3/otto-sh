"""A worked customization of the ``shell`` dev-tool kind: one added install step.

Loaded only by ``custom_shell_tool.toml`` beside it, never by this project's
own ``settings.toml``. The docs page that teaches it
(``docs/configuration/declared-products-tools.md``) includes this file.
"""

# doc: begin example
from otto.host import Host, ProductPlan, ShellTool, staged_file, staged_path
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
        where = self.planned_stage_dir(host)  # None when the kind refused the install
        if where is not None and not plan.install_refused:
            plan.install.append(f"{staged_file(where, self.artifact)} --version")
        return plan
