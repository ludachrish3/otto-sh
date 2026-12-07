"""Drive the built-in `local` host: the machine otto runs on, in every lab."""

import pytest
from acme_instructions.options import DiskOptions

from otto import OttoContext
from otto.host import UnixHost
from otto.lab import get_host


@pytest.fixture
def local() -> UnixHost:
    """Return the machine otto runs on: in every lab, never in the fleet helpers."""
    return get_host("local")


async def test_the_mount_is_a_directory(ctx: OttoContext, local: UnixHost) -> None:
    """--acme-mount reaches the test, and `local` runs a command with it."""
    mount = ctx.options(DiskOptions).acme_mount
    assert await local.run(f"test -d {mount}")
