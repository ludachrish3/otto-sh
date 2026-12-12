"""The shared ``custom_hosts`` module (``tests/custom_hosts``) registers the
``zephyr-inline`` command frame.

``custom_hosts`` emulates a third-party package that projects depend on for
extra shell dialects, pulled in via each project's ``settings.toml`` ``libs`` +
``init``. Importing it must register ``ZephyrInlineRetcodeFrame`` so *any* project
(not just project1) can construct the shared ``embedded`` lab's Zephyr 2.7 host
(``zephyr27_fat``, ``command_frame: "zephyr-inline"``) — the regression that the
embedded-lab fold surfaced for project3.
"""

import pytest

from otto.host.command_frame import build_command_frame
from tests._fixtures.paths import ensure_custom_hosts_on_path

ensure_custom_hosts_on_path()


@pytest.fixture
def custom_hosts_on_path():
    """Put the third-party module dir on the path and import it (registers)."""
    import custom_hosts  # noqa: F401  (import side effect: registers frames)


def test_custom_hosts_registers_zephyr_inline(custom_hosts_on_path):
    frame = build_command_frame(type_name="zephyr-inline")
    assert type(frame).__name__ == "ZephyrInlineRetcodeFrame"


@pytest.mark.asyncio
async def test_custom_hosts_registers_sudo_su_shell(custom_hosts_on_path):
    """The lab's unix guests name `sudo-su-shell` for their `mysql` cred, so the module
    registers it: `sudo su -s /bin/bash <login>` in, `exit` out, no prompt to answer."""
    from types import SimpleNamespace

    import custom_hosts

    from otto.host.login_proxy import LOGIN_PROXIES

    assert custom_hosts.SUDO_SU_SHELL == "sudo-su-shell"
    proxy = LOGIN_PROXIES.get(custom_hosts.SUDO_SU_SHELL)
    sent: list[str] = []

    async def send(text: str) -> None:
        sent.append(text)

    io = SimpleNamespace(send=send)
    ctx = SimpleNamespace(target=SimpleNamespace(login="mysql"))
    await proxy.fn(io, ctx)
    assert proxy.undo is not None
    await proxy.undo(io, ctx)
    assert sent == ["sudo su -s /bin/bash mysql\n", "exit\n"]
    assert proxy.prompt is None
