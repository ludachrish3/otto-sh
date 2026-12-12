"""Shared, third-party-style otto extension module.

``custom_hosts`` emulates an out-of-tree package that projects depend on for
extra host/shell capabilities — the kind of thing a vendor or a shared internal
library would ship. Projects pull it in through ``settings.toml``::

    libs = ["../custom_hosts"]  # add this dir to PYTHONPATH
    init = ["custom_hosts"]  # import at config load

otto imports each ``init`` module at config load (after ``libs`` land on the
path), the same hook ``register_filesystem`` / ``register_host_parsers`` use.
Importing this package registers its command frames, so any project that lists it
in ``init`` can construct lab hosts that reference those frames by name.

It exists so a frame needed by a *shared* lab host is owned in one shared place
rather than duplicated per project or absorbed into otto core: the ``embedded``
lab's Zephyr 2.7 host (``zephyr27_fat``, ``command_frame: "zephyr-inline"``) is used
by more than one project, so every consumer registers the dialect from here.

The ``sudo-su-shell`` login proxy is here for the same reason: the ``unix``
lab's guests declare a ``mysql`` service account nobody can log in as, reached
from ``vagrant`` by ``sudo su -s /bin/bash mysql`` (``proxy: "sudo-su-shell"``
in ``tests/_fixtures/lab_data/tech1/lab.jsonnet``). otto refuses a cred whose
proxy is not registered when a host is built, so every loader of that lab
imports this module first, and the tests that use the proxy import its name
from here rather than registering their own.
"""

from otto.host.command_frame import FRAME_CLASSES, register_command_frame
from otto.host.login_proxy import LOGIN_PROXIES, ProxyContext, ProxyIO, register_login_proxy

from .zephyr_inline import ZephyrInlineRetcodeFrame

SUDO_SU_SHELL = "sudo-su-shell"
"""The proxy the unix lab's ``mysql`` cred names: root-mediated ``su`` to a user with no shell."""


async def _sudo_su_shell(io: ProxyIO, ctx: ProxyContext) -> None:
    # Root-mediated: a non-root `su -s` is ignored for a target whose shell is
    # restricted (util-linux), and vagrant has passwordless sudo on the lab's
    # guests. The resync after the switch is the shared engine's, not this one's.
    await io.send(f"sudo su -s /bin/bash {ctx.target.login}\n")


async def _sudo_su_shell_undo(io: ProxyIO, ctx: ProxyContext) -> None:
    await io.send("exit\n")


def register() -> None:
    """Register whichever of this module's frame and proxy is not registered yet.

    Run at import, which is how a project's ``init`` loads it. Callable again
    because a test process can drop an entry while the module stays imported
    (the root conftest's registry isolation restores every table after each
    test), and a second import is then a no-op that would leave it missing.
    """
    if ZephyrInlineRetcodeFrame.type_name not in FRAME_CLASSES:
        register_command_frame(ZephyrInlineRetcodeFrame.type_name, ZephyrInlineRetcodeFrame)
    if SUDO_SU_SHELL not in LOGIN_PROXIES:
        register_login_proxy(SUDO_SU_SHELL, _sudo_su_shell, undo=_sudo_su_shell_undo)


register()
