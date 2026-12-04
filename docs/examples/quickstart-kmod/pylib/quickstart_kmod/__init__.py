"""The kernel-module track's project code: a monitor metric, the options classes, two instructions.

otto imports this module at startup (``init`` in ``.otto/settings.toml``), so
the parser it registers is collected from every monitored host, and the
options classes it registers put their flags on the commands they name.
"""

import json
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
otto.register_options("quickstart_kmod.options:KmodCountOptions", verbs=["run kmod-count"])

logger = logging.getLogger(__name__)


def _report(ctx: OttoContext, result: "dict[str, object]", text: str) -> None:
    """Log *text*, or *result* as one JSON object under ``--kmod-json``."""
    from .options import KmodRunOptions

    logger.info(json.dumps(result) if ctx.options(KmodRunOptions).kmod_json else text)


@instruction("kmod-count")
async def count(ctx: OttoContext) -> None:
    """Write ``--kmod-text`` to the module on dut, and log the words it counted."""
    from .options import KmodCountOptions
    from .wordcount import count_words

    text = ctx.options(KmodCountOptions).kmod_text
    words = await count_words(text)
    _report(ctx, {"text": text, "words": words}, f"{text!r} holds {words} word(s)")


@instruction("kmod-words")
async def words(ctx: OttoContext) -> None:
    """Log how many words the last line the module counted held: the load's line, at first."""
    from .wordcount import last_count

    n = await last_count()
    _report(ctx, {"words": n}, f"qs_wordcount last counted {n} word(s)")


# doc: end option-registrations
