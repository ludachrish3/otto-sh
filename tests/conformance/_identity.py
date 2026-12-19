"""What the identity contracts share: the who-am-I command, the named handle, and when one
may switch.

Shared by the contracts that ask who a command ran as
(``test_frame_identity_contract.py`` and ``test_identity_command_contract.py``),
so the stimulus and the named-handle road are decided once.
"""

import contextlib
from collections.abc import AsyncIterator
from typing import Any

from otto.host.host import BaseHost
from otto.result import CommandResult
from otto.testing import OutputCase
from tests.conformance._console_safety import opens_a_single_client_console
from tests.conformance._entry import RUN
from tests.conformance._framing import clean
from tests.conformance._options import honours_user
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label


def whoami_command(resolved: ResolvedCell) -> str:
    """The vocabulary's who-am-I command; a cell an identity contract runs on has one."""
    whoami = resolved.vocabulary.whoami_command
    assert whoami is not None, (
        f"{cell_label(resolved)}: its vocabulary has no command that names the user, but an "
        f"identity contract asks who a command runs as"
    )
    return whoami


def whoami_case(resolved: ResolvedCell, user: str) -> OutputCase:
    """The vocabulary's who-am-I command, whose exact value as *user* is *user*."""
    return OutputCase(
        id=f"as {user}", command=whoami_command(resolved), writes=f"{user}\n".encode()
    )


@contextlib.asynccontextmanager
async def switched_handle(host: BaseHost, name: str, user: str) -> AsyncIterator[Any]:
    """A named handle *name* opened on *host* and switched to *user* (``switch_user``)."""
    async with host.open_session(name) as session:
        await session.switch_user(user=user)
        yield session


async def run_on_handle(session: Any, resolved: ResolvedCell, command: str) -> CommandResult:
    """*command*'s one value on the named handle *session*, judged clean of otto's frame."""
    return clean((await session.run(command)).only, resolved, command)


def switches_a_handle(resolved: ResolvedCell, host: BaseHost) -> bool:
    """Whether the named-handle road is asked: on the ``run`` item, where a handle may open.

    Not on a console that serves one client: a named handle there would be a
    second client (``tests/conformance/_console_safety.py``).
    """
    return (
        resolved.entry == RUN
        and resolved.switch_user is not None
        and honours_user(host)
        and not opens_a_single_client_console(resolved)
    )
