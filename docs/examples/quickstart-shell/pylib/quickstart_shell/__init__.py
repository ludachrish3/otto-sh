"""The shell track's project code: a custom monitor metric, the options classes, two instructions.

otto imports this module at startup (``init`` in ``.otto/settings.toml``), so
the parser it registers is collected from every monitored host, and the
options classes it registers put their flags on the commands they name.
"""

import json
import logging
import shlex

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
otto.register_options("quickstart_shell.options:ShellCountOptions", verbs=["run shell-count"])

logger = logging.getLogger(__name__)


def _report(ctx: OttoContext, result: "dict[str, object]", text: str) -> None:
    """Log *text*, or *result* as one JSON object under ``--shell-json``."""
    from .options import ShellRunOptions

    logger.info(json.dumps(result) if ctx.options(ShellRunOptions).shell_json else text)


@instruction("shell-count")
async def count(ctx: OttoContext) -> None:
    """Count the words of ``--shell-text`` with wordcount on dut."""
    from .options import ShellCountOptions
    from .tools import run_tool

    text = ctx.options(ShellCountOptions).shell_text
    words = int(await run_tool("wordcount", shlex.quote(text)))
    _report(ctx, {"text": text, "words": words}, f"{text!r} holds {words} word(s)")


@instruction("shell-check")
async def check(ctx: OttoContext) -> None:
    """Run both tools on dut, and fail unless each gives its known answer."""
    from .tools import run_tool

    answers = {
        "wordcount": await run_tool("wordcount", "one two three"),
        "shout": await run_tool("shout", "hey"),
    }
    if answers != {"wordcount": "3", "shout": "HEY"}:
        raise RuntimeError(f"the tools on dut answered {answers}")
    _report(ctx, answers, "wordcount and shout gave their known answers")


# doc: end option-registrations
