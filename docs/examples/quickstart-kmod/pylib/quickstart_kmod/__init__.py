"""The kernel-module track's project code: one custom monitor metric, and the options classes.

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


class ModuleSize(MetricParser):
    """Chart how much memory the loaded module takes: the size column of /proc/modules."""

    y_title = "Module size"
    unit = "B"
    command = "awk '$1 == \"qs_wordcount\" {print $2}' /proc/modules"
    chart = "Module size"

    @override
    def parse(self, output: str, *, ctx: ParseContext) -> "dict[str, MetricDataPoint]":
        try:
            return {"Module size": MetricDataPoint(float(output.split(maxsplit=1)[0]))}
        except (IndexError, ValueError):
            return {}


register_parsers([ModuleSize()])


# doc: begin option-registrations
# The four options classes of options.py, registered by name: otto imports
# that module only under a command that offers their flags.
otto.register_options("quickstart_kmod.options:KmodOptions", verbs=otto.EVERY_VERB)
otto.register_options("quickstart_kmod.options:KmodSuiteOptions", verbs=["test"])
otto.register_options("quickstart_kmod.options:KmodRunOptions", verbs=["run"])
otto.register_options("quickstart_kmod.options:KmodGreetOptions", verbs=["run kmod-greet"])

logger = logging.getLogger(__name__)


@instruction("kmod-greet")
async def greet(ctx: OttoContext) -> None:
    """Greet someone, with no host.

    It takes ``--kmod-greeting`` (every command), ``--kmod-loud`` (every
    instruction) and ``--kmod-name`` (this instruction alone).
    """
    from .options import KmodGreetOptions, KmodOptions, KmodRunOptions

    greeting = ctx.options(KmodOptions).kmod_greeting
    text = f"{greeting}, {ctx.options(KmodGreetOptions).kmod_name}"
    logger.info(text.upper() if ctx.options(KmodRunOptions).kmod_loud else text)


@instruction("kmod-wave")
async def wave(ctx: OttoContext) -> None:
    """Log the greeting alone, with no host.

    It takes ``--kmod-greeting`` and ``--kmod-loud``; ``--kmod-name`` is
    ``kmod-greet``'s alone.
    """
    from .options import KmodOptions, KmodRunOptions

    text = ctx.options(KmodOptions).kmod_greeting
    logger.info(text.upper() if ctx.options(KmodRunOptions).kmod_loud else text)


# doc: end option-registrations
