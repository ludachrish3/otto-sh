"""acme's init module: settings.toml's `init` names it, so otto imports it at startup."""

import logging

from acme.parse import parse_df

from otto import OttoContext
from otto.instructions import instruction
from otto.lab import get_host

from .options import DiskOptions

logger = logging.getLogger(__name__)


@instruction("acme-disk")
async def disk(ctx: OttoContext) -> None:
    """Log the free space under --acme-mount on the machine otto runs on."""
    mount = ctx.options(DiskOptions).acme_mount
    result = await get_host("local").run(f"df -P {mount}")
    for row in parse_df(result.only.output):
        logger.info("%s: %d KiB free", row.mount, row.available_kb)


@instruction("acme-hello")
async def hello(name: str = "world") -> None:
    """Log a greeting. The parameter `name` is the flag --name."""
    logger.info("hello, %s", name)
