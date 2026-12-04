"""No-op instruction for e2e discovery tests."""

from otto.instructions import instruction
from otto.result import CommandResult
from otto.utils import Status


@instruction()
async def noop() -> CommandResult:
    """No-op instruction for e2e discovery tests."""
    return CommandResult(status=Status.Success, output="", command="noop", retcode=0)
