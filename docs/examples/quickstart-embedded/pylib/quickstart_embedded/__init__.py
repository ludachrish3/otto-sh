"""The embedded track's project code: call an exported function of the loaded extension.

otto imports this module at startup (``init`` in ``.otto/settings.toml``), so
the options classes it registers put their flags on the commands they name, and
its two instructions are ``otto run`` commands.
"""

import json
import logging

import otto
from otto import OttoContext
from otto.instructions import instruction
from otto.lab import get_host


class CallError(RuntimeError):
    """The extension's function did not run."""


def _timeout() -> float:
    """Return the ``--embedded-timeout`` in force: tests and instructions both come through here."""
    from .options import EmbeddedOptions

    return otto.get_options(EmbeddedOptions).embedded_timeout


async def call_fn(product: str, fn: str) -> str:
    """Run ``fn`` of the extension named ``product`` on dut; return what it printed.

    The call may take ``--embedded-timeout`` seconds.
    """
    dut = get_host("dut")
    loader = getattr(dut, "loader", None)
    if loader is None:
        raise CallError("dut declares no binary loader")
    result = await dut.exec(loader.call_command(product, fn), timeout=_timeout())
    if loader.reports_not_loaded(result.output, product):
        raise CallError(f"extension {product} is not loaded on dut")
    if not result.is_ok:
        raise CallError(f"{product} {fn} failed on dut: {result.output!r}")
    return result.output


# doc: begin option-registrations
# The four options classes of options.py, registered by name: otto imports
# that module only under a command that offers their flags.
otto.register_options("quickstart_embedded.options:EmbeddedOptions", verbs=otto.EVERY_VERB)
otto.register_options("quickstart_embedded.options:EmbeddedSuiteOptions", verbs=["test"])
otto.register_options("quickstart_embedded.options:EmbeddedRunOptions", verbs=["run"])
otto.register_options(
    "quickstart_embedded.options:EmbeddedCallOptions", verbs=["run embedded-call"]
)

logger = logging.getLogger(__name__)

PRINTED = {
    "op_clamp_lo": "op_clamp_lo=0",
    "op_clamp_in": "op_clamp_in=7",
    "op_div_ok": "op_div_ok=0,5",
    "op_div_zero": "op_div_zero=-1,0",
}
"""What each exported function prints, as the logic computes it."""


def _report(ctx: OttoContext, result: "dict[str, object]", text: str) -> None:
    """Log *text*, or *result* as one JSON object under ``--embedded-json``."""
    from .options import EmbeddedRunOptions

    logger.info(json.dumps(result) if ctx.options(EmbeddedRunOptions).embedded_json else text)


@instruction("embedded-call")
async def call(ctx: OttoContext) -> None:
    """Call ``--embedded-fn`` of the extension on dut, and log what the board printed."""
    from .options import EmbeddedCallOptions

    fn = ctx.options(EmbeddedCallOptions).embedded_fn
    printed = (await call_fn("mathops", fn)).strip()
    _report(ctx, {"fn": fn, "printed": printed}, f"{fn} printed {printed!r}")


@instruction("embedded-check")
async def check(ctx: OttoContext) -> None:
    """Call each exported function on dut, and fail unless each prints its known result."""
    wrong = [fn for fn, line in PRINTED.items() if line not in await call_fn("mathops", fn)]
    if wrong:
        raise RuntimeError(f"on dut, {', '.join(wrong)} printed the wrong result")
    _report(ctx, {"checked": list(PRINTED)}, f"all {len(PRINTED)} functions printed their results")


# doc: end option-registrations
