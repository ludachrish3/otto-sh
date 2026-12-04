"""The docker track's project code: test helpers (``tools``), options classes, two instructions.

otto imports this module at startup (``init`` in ``.otto/settings.toml``), so
the options classes it registers put their flags on the commands they name.
"""

import json
import logging
import shlex

import otto
from otto import OttoContext
from otto.instructions import instruction

# doc: begin option-registrations
# The four options classes of options.py, registered by name: otto imports
# that module only under a command that offers their flags.
otto.register_options("quickstart_docker.options:DockerOptions", verbs=otto.EVERY_VERB)
otto.register_options("quickstart_docker.options:DockerSuiteOptions", verbs=["test"])
otto.register_options("quickstart_docker.options:DockerRunOptions", verbs=["run"])
otto.register_options("quickstart_docker.options:DockerBannerOptions", verbs=["run docker-banner"])

logger = logging.getLogger(__name__)


def _report(ctx: OttoContext, result: "dict[str, object]", text: str) -> None:
    """Log *text*, or *result* as one JSON object under ``--docker-json``."""
    from .options import DockerRunOptions

    logger.info(json.dumps(result) if ctx.options(DockerRunOptions).docker_json else text)


@instruction("docker-banner")
async def banner(ctx: OttoContext) -> None:
    """Hand ``--docker-text`` to banner in its container, and log what it printed."""
    from .options import DockerBannerOptions
    from .tools import run_tool

    text = ctx.options(DockerBannerOptions).docker_text
    printed = await run_tool("banner", shlex.quote(text))
    _report(ctx, {"text": text, "printed": printed}, printed)


@instruction("docker-check")
async def check(ctx: OttoContext) -> None:
    """Run the three tools, and fail unless each gives its known answer."""
    from .tools import run_tool

    answers = {
        "wordcount": await run_tool("wordcount", "one two three"),
        "shout": await run_tool("shout", "hey"),
        "banner": await run_tool("banner", "one two"),
    }
    if answers != {"wordcount": "3", "shout": "HEY", "banner": "[2] one two"}:
        raise RuntimeError(f"the tools answered {answers}")
    _report(ctx, answers, "wordcount, shout and banner gave their known answers")


# doc: end option-registrations
