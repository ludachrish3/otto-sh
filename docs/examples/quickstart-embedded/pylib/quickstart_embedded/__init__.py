"""The embedded track's project code: call an exported function of the loaded extension.

otto imports this module at startup (``init`` in ``.otto/settings.toml``), so
the options classes it registers put their flags on the commands they name.
"""

import logging

import otto
from otto import OttoContext
from otto.instructions import instruction
from otto.lab import get_host


class CallError(RuntimeError):
    """The extension's function did not run."""


async def call_fn(product: str, fn: str) -> str:
    """Run ``fn`` of the extension named ``product`` on dut; return what it printed."""
    dut = get_host("dut")
    loader = getattr(dut, "loader", None)
    if loader is None:
        raise CallError("dut declares no binary loader")
    result = await dut.exec(loader.call_command(product, fn))
    if loader.reports_not_loaded(result.value, product):
        raise CallError(f"extension {product} is not loaded on dut")
    if not result.is_ok:
        raise CallError(f"{product} {fn} failed on dut: {result.value!r}")
    return result.value


# doc: begin option-registrations
# The four options classes of options.py, registered by name: otto imports
# that module only under a command that offers their flags.
otto.register_options("quickstart_embedded.options:EmbeddedOptions", verbs=otto.EVERY_VERB)
otto.register_options("quickstart_embedded.options:EmbeddedSuiteOptions", verbs=["test"])
otto.register_options("quickstart_embedded.options:EmbeddedRunOptions", verbs=["run"])
otto.register_options(
    "quickstart_embedded.options:EmbeddedGreetOptions", verbs=["run embedded-greet"]
)

logger = logging.getLogger(__name__)


@instruction("embedded-greet")
async def greet(ctx: OttoContext) -> None:
    """Greet someone, with no host.

    It takes ``--embedded-greeting`` (every command), ``--embedded-loud`` (every
    instruction) and ``--embedded-name`` (this instruction alone).
    """
    from .options import EmbeddedGreetOptions, EmbeddedOptions, EmbeddedRunOptions

    greeting = ctx.options(EmbeddedOptions).embedded_greeting
    text = f"{greeting}, {ctx.options(EmbeddedGreetOptions).embedded_name}"
    logger.info(text.upper() if ctx.options(EmbeddedRunOptions).embedded_loud else text)


@instruction("embedded-wave")
async def wave(ctx: OttoContext) -> None:
    """Log the greeting alone, with no host.

    It takes ``--embedded-greeting`` and ``--embedded-loud``; ``--embedded-name`` is
    ``embedded-greet``'s alone.
    """
    from .options import EmbeddedOptions, EmbeddedRunOptions

    text = ctx.options(EmbeddedOptions).embedded_greeting
    logger.info(text.upper() if ctx.options(EmbeddedRunOptions).embedded_loud else text)


# doc: end option-registrations
