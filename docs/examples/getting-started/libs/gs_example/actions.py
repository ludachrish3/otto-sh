"""Customizing the defaults: a flag of our own on ``otto run install``.

``install`` is a project instruction — one name, one walk shape, and one body
per project. This project overrides the body to record which release channel of
the agent goes on every host before it installs as otto would.

``--channel`` lives on a small class of its own, ``BedChannel``, registered for
``"run install"`` alone, so it joins ``--ensure`` and ``--recover-partial`` on
that one command and on no other. The body reads it with ``self.ctx.options``;
under a command that does not offer it (``otto test`` with an ``ensure``
marker) no class gives ``channel`` a value, so the read gives the class's
default. It is the project's own flag, not
otto's product variant: that is the root ``--field``/``--debug`` flag
(``otto --field test``), which reaches every command, ``otto test`` included.
"""

# doc: begin actions
from typing import Annotated

import typer

from otto import options
from otto.instructions import instruction
from otto.project import InstallOptions, ProjectActions, register_project_actions
from otto.result import Result


# Registered for one command: `otto run install --channel beta`.
@options(verbs=["run install"])
class BedChannel:
    """The one flag this project adds to ``otto run install``."""

    channel: Annotated[str, typer.Option(help="Channel to record on every host.")] = "stable"


@register_project_actions
class BedActions(ProjectActions):
    """This project's lab lifecycle: otto's defaults, plus the channel we pin."""

    @instruction(options=InstallOptions)  # otto's own class: --ensure / --recover-partial
    async def install(self, opts: InstallOptions) -> Result:
        """Record the channel on every fleet host, then install as otto would."""
        channel = self.ctx.options(BedChannel).channel
        for host in self.ctx.all_hosts():
            await host.run(f"echo channel={channel} > /opt/agent/channel")
        return await super().install(opts)


# doc: end actions
