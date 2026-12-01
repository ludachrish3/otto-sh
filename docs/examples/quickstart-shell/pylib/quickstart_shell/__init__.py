"""The shell track's project code: one custom monitor metric, and the options classes.

otto imports this module at startup (``init`` in ``.otto/settings.toml``), so
the parser it registers is collected from every monitored host, and the
options classes it registers put their flags on the commands they name.
"""

import logging

from typing_extensions import override

import otto
from otto import OttoContext
from otto.instructions import instruction
from otto.monitor.parsers import MetricDataPoint, MetricParser, ParseContext, register_parsers


class InstallSize(MetricParser):
    """Chart how much disk the staged tools use, in kilobytes."""

    y_title = "Install size"
    unit = "kB"
    command = "du -sk /tmp/quickstart"
    chart = "Install size"

    @override
    def parse(self, output: str, *, ctx: ParseContext) -> "dict[str, MetricDataPoint]":
        try:
            return {"Install size": MetricDataPoint(float(output.split(maxsplit=1)[0]))}
        except (IndexError, ValueError):
            return {}


register_parsers([InstallSize()])


# doc: begin option-registrations
# The four options classes of options.py, registered by name: otto imports
# that module only under a command that offers their flags.
otto.register_options("quickstart_shell.options:ShellOptions", verbs=otto.EVERY_VERB)
otto.register_options("quickstart_shell.options:ShellSuiteOptions", verbs=["test"])
otto.register_options("quickstart_shell.options:ShellRunOptions", verbs=["run"])
otto.register_options("quickstart_shell.options:ShellGreetOptions", verbs=["run shell-greet"])

logger = logging.getLogger(__name__)


@instruction("shell-greet")
async def greet(ctx: OttoContext) -> None:
    """Greet someone, with no host.

    It takes ``--shell-greeting`` (every command), ``--shell-loud`` (every
    instruction) and ``--shell-name`` (this instruction alone).
    """
    from .options import ShellGreetOptions, ShellOptions, ShellRunOptions

    greeting = ctx.options(ShellOptions).shell_greeting
    text = f"{greeting}, {ctx.options(ShellGreetOptions).shell_name}"
    logger.info(text.upper() if ctx.options(ShellRunOptions).shell_loud else text)


@instruction("shell-wave")
async def wave(ctx: OttoContext) -> None:
    """Log the greeting alone, with no host.

    It takes ``--shell-greeting`` and ``--shell-loud``; ``--shell-name`` is
    ``shell-greet``'s alone.
    """
    from .options import ShellOptions, ShellRunOptions

    text = ctx.options(ShellOptions).shell_greeting
    logger.info(text.upper() if ctx.options(ShellRunOptions).shell_loud else text)


# doc: end option-registrations
