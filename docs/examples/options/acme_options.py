"""The example the options guide (``docs/setup/options-classes.md``) shows.

A product supports a debug level, and ``--debug-level 3`` on the command line
must reach the function that installs the product on a host, under ``otto run``,
``otto test`` and ``otto host`` alike, and so must
``--channel beta``, a flag of ``otto run install`` alone. The page
includes the pieces between the ``# doc: begin`` and ``# doc: end`` markers;
``tests/unit/docs/test_options_example.py`` runs them. Its first step shows the
``product`` snippet without the line that reads ``AcmeInstall`` (line 9 of
the snippet), so that line stays on its own.

``Agent`` is a declared product's class: the page's ``[[products]]`` entry
names it with ``class =`` and sets its artifact and staging directory, and the
class replaces only ``install``.
"""

import logging
from dataclasses import dataclass
from typing import Annotated

import pytest
import typer

import otto
from otto import OttoContext
from otto.host import DeclaredProduct, Host, UnixHost
from otto.instructions import instruction
from otto.lab import all_hosts
from otto.result import Result

logger = logging.getLogger(__name__)


# doc: begin project-wide
@otto.options(verbs=otto.EVERY_VERB)
class Acme:
    """The acme project's options, on every command that accepts registered options."""

    debug_level: Annotated[int, typer.Option(help="Product debug log level.")] = 0
    # doc: end project-wide


# doc: begin one-instruction
@otto.options(verbs=["run install"])
class AcmeInstall:
    """The acme project's options for `otto run install` alone."""

    channel: Annotated[str, typer.Option(help="Release channel.")] = "stable"
    # doc: end one-instruction


# doc: begin product
class Agent(DeclaredProduct):
    """The agent; its [[products]] entry declares the artifact and the rest."""

    async def install(self, host: Host) -> Result:
        """Install the staged agent with the options the user gave."""
        level = otto.get_options(Acme).debug_level
        stage = await self.resolved_stage_dir(host)
        args = f"{stage / self.artifact.name} --log-level {level}"
        args += f" --channel {otto.get_options(AcmeInstall).channel}"
        return await host.run(f"agent-install {args}")
        # doc: end product


# doc: begin host-method
@dataclass(slots=True, kw_only=True)
class AcmeHost(UnixHost):
    """The acme project's own host class."""

    async def restart_agent(self) -> Result:
        """Restart the agent, logging at --debug-level."""
        level = otto.get_options(Acme).debug_level
        return await self.run(f"agent-restart --log-level {level}")
        # doc: end host-method


# doc: begin test
@pytest.mark.ensure("installed")
class TestAgent:
    """The agent, once installed."""

    async def test_agent_logs_at_the_debug_level(self, ctx: OttoContext) -> None:
        """The agent logs at the level --debug-level gave."""
        level = ctx.options(Acme).debug_level
        for host in all_hosts():
            result = await host.run("agent-ctl log-level")
            assert result.only.value == str(level)
            # doc: end test


# doc: begin instruction
@instruction()
async def set_log_level(ctx: OttoContext) -> None:
    """Set the agent's log level on every host to --debug-level."""
    level = ctx.options(Acme).debug_level
    for host in all_hosts():
        await host.run(f"agent-ctl log-level {level}")
        logger.info(f"{host.id}: agent logs at level {level}")
        # doc: end instruction
