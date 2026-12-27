"""Hosts reached over a line: unix over telnet, over a console, and a device over telnet."""

from ._files import Files
from ._world import Account, DeviceFacts, FtpServer, Line, SudoRule, World, app_programs
from .device_fs import ENOEXEC
from .scenarios import Scenario, UserKind
from .scenarios_ssh import NC_SHELL, transfer_menu_for  # nc, shell

LOGIN = "alice"
OWN = "bob"
TELNET_PORT = 23
CONSOLE_PORT = 4001
DEVICE_PORT = 2323

DEVICE_BASELINE = "kernel version"
"""A real Zephyr shell command the device model answers: what a baseline call runs on a device."""

DEVICE = DeviceFacts(
    identity="(device shell)",
    prompt="uart:~$ ",
    commands={
        DEVICE_BASELINE: ("Zephyr version 3.7.0", 0),
        "exit": ("exit: command not found", ENOEXEC),
    },
)
"""The device: a Zephyr shell with no accounts, which answers its baseline command. It has no
``exit``, and answers it as any line it does not know (Zephyr 3.7, ``subsys/shell/shell.c``,
``execute``): nothing a person types there ends the session."""

CONSOLE_SERVER = "cs"
"""The id of the lab host that serves the console."""
CONSOLE_SERVER_ADDRESS = "10.9.9.20"
"""The console server's address: where the getty line is dialled, not the host's own."""

_ACCOUNTS = (
    Account("root", 0, 0, "/root", "/bin/bash"),
    Account(LOGIN, 1000, 1000, "/home/alice", "/bin/bash"),
    Account(OWN, 1001, 1001, "/home/bob", "/bin/bash"),
)

_PASSWORDS = {
    LOGIN: "alice-pw-4r8w",
    OWN: "bob-pw-7c3p",
    "root": "root-pw-9d2v",
}
"""Each account's own password, as the host checks it at login, ``su`` and ``sudo``."""

TOOLS = frozenset({"sudo", "su", "timeout", "base64", "stat", "wc", "md5sum", "echo", "nc", "ss"})


def _unix_files() -> Files:
    files = Files()
    files.add("/root", "d", 0, 0, 0o700)
    files.add("/home", "d", 0, 0, 0o755)
    files.add("/tmp", "d", 0, 0, 0o1777)
    for account in _ACCOUNTS[1:]:
        files.add(account.home, "d", account.uid, account.gid, 0o700)
    return files


def _unix_world(variant: str, protocol: str, lines: dict[int, Line], address: str) -> World:
    if variant != "base":
        raise ValueError(f"no variant {variant!r}")
    passwords = {(account, "su"): password for account, password in _PASSWORDS.items()}
    passwords.update({(a, protocol): _PASSWORDS[a] for a in (LOGIN, OWN)})
    passwords[(LOGIN, "sudo")] = _PASSWORDS[LOGIN]
    return World(
        accounts={a.name: a for a in _ACCOUNTS},
        passwords=passwords,
        sudoers={LOGIN: SudoRule(may=True, asks=True, form="shell")},
        su_asks=True,
        tools=TOOLS,
        files=_unix_files(),
        lines=lines,
        address=address,
        programs=app_programs(),  # app shell
    )


def build_telnet_world(variant: str) -> World:
    """A unix host whose login and own-credential user log in over telnet; ``su`` asks."""
    world = _unix_world(
        variant, "telnet", {TELNET_PORT: Line("telnetd", single_client=False)}, "10.9.9.10"
    )
    # ftp: the host runs an ftp server with local accounts; each logs in with its own password.
    world.ftp = FtpServer()
    world.passwords.update({(a, "ftp"): _PASSWORDS[a] for a in (LOGIN, OWN)})
    return _with_other_owner(world)


def _with_other_owner(world: World) -> World:
    """Add an account no kind of user is: the owner of a file already at a transfer's
    destination."""
    from .calls_transfer import OTHER_OWNER

    world.accounts[OTHER_OWNER] = Account(
        OTHER_OWNER, 1005, 1005, f"/home/{OTHER_OWNER}", "/usr/sbin/nologin"
    )
    return world


def build_console_world(variant: str) -> World:
    """A unix host whose login and own-credential user log in on its console; ``su`` asks."""
    getty = Line("getty", single_client=True, address=CONSOLE_SERVER_ADDRESS)
    return _with_other_owner(_unix_world(variant, "console", {CONSOLE_PORT: getty}, "10.9.9.11"))


DEVICE_FILESYSTEM = "littlefs"
"""The device's filesystem as a lab names it: LittleFS, auto-mounted at ``/lfs``."""


def _device_filesystem():
    """The product's filesystem class the device host is built with."""
    from otto.host.embedded_filesystem import build_filesystem

    return build_filesystem(DEVICE_FILESYSTEM)


def _device_files() -> Files:
    """The device's files: its one mount point, ``/lfs``, empty.

    A Zephyr ``fs`` has no users and no modes; the file model holds owners and modes, so
    every node is root's and 0o777, and no row reads either from a device."""
    files = Files()
    files.add(_device_filesystem().mount, "d", 0, 0, 0o777)
    return files


def build_device_world(variant: str) -> World:
    """A device whose shell has no accounts to log in to or switch to, one client at a time."""
    if variant != "base":
        raise ValueError(f"no variant {variant!r}")
    return World(
        accounts={},
        passwords={},
        sudoers={},
        su_asks=False,
        tools=frozenset(),
        files=_device_files(),
        owners=False,
        mount=_device_filesystem().mount,
        lines={DEVICE_PORT: Line("device", single_client=True, device=DEVICE)},
        address="10.9.9.12",
        programs=app_programs(),  # app shell
    )


def _creds(world: World, protocol: str) -> list:
    from otto.host.login_proxy import Cred

    return [
        Cred(login=LOGIN, password=world.passwords[(LOGIN, protocol)]),
        Cred(login=OWN, password=world.passwords[(OWN, protocol)]),
    ]


def build_telnet_host(world: World, variant: str, backend: str | None):
    """A unix host over telnet, its login first, then a user with a credential of their own."""
    from otto.host import UnixHost
    from otto.host.element import Element
    from otto.host.options import TelnetOptions
    from otto.logger.mode import LogMode

    return UnixHost(
        ip=world.address,
        element=Element(name="box"),
        creds=_creds(world, "telnet"),
        log=LogMode.QUIET,
        valid_terms=["telnet"],
        term="telnet",
        telnet_options=TelnetOptions(port=TELNET_PORT),
        **({"transfer": backend} if backend else {}),  # ftp: the backend the row is made with
        **transfer_menu_for(backend),  # nc, shell: the shell backend is added to the menu
    )


def build_console_host(world: World, variant: str, backend: str | None):
    """A unix host over its console, its server given here as a host of an in-memory lab."""
    from otto.host import UnixHost
    from otto.host.element import Element
    from otto.host.options import ConsoleOptions
    from otto.labs.loader import Lab
    from otto.logger.mode import LogMode

    lab = Lab(name="line")
    server_ip = world.lines[CONSOLE_PORT].address
    lab.add_host(UnixHost(ip=server_ip, element=Element(name=CONSOLE_SERVER), log=LogMode.QUIET))
    host = UnixHost(
        ip=world.address,
        element=Element(name="box"),
        creds=_creds(world, "console"),
        log=LogMode.QUIET,
        valid_terms=["console"],
        term="console",
        console_options=ConsoleOptions(
            server=CONSOLE_SERVER, port=CONSOLE_PORT, dial="direct", settle=0.0
        ),
        **({"transfer": backend} if backend else {}),
        **transfer_menu_for(backend),  # the shell backend is added to the menu, as a lab would
    )
    lab.add_host(host)
    return host


def build_device_host(world: World, variant: str, backend: str | None):
    """An embedded device over telnet with no login, framed as the Zephyr shell."""
    from otto.host.element import Element
    from otto.host.embedded_host import EmbeddedHost
    from otto.host.options import TelnetOptions
    from otto.logger.mode import LogMode

    return EmbeddedHost(
        ip=world.address,
        element=Element(name="dev"),
        log=LogMode.QUIET,
        valid_terms=["telnet"],
        term="telnet",
        telnet_options=TelnetOptions(port=DEVICE_PORT, login=False),
        command_frame="zephyr",
        filesystem=DEVICE_FILESYSTEM,
        **({"transfer": backend} if backend else {}),
    )


_KINDS = (UserKind("login", LOGIN), UserKind("own-credential", OWN))

_DEVICE_KINDS = (UserKind("named-user", LOGIN),)
"""A device has no accounts: the one kind is a user name a call names, which it does not have."""


def scenarios() -> list[Scenario]:
    """The line scenarios."""
    return [
        Scenario(
            id="unix-telnet",
            family="unix",
            backends=("ftp", *NC_SHELL),  # ftp; nc, shell
            kinds=_KINDS,
            build_world=build_telnet_world,
            build_host=build_telnet_host,
        ),
        Scenario(
            id="unix-console",
            family="unix",
            # The one that needs no network service: the shell backend moves the bytes over
            # the one line. nc is off a console's menu (capability.console_transfer_menu);
            # scp, sftp and ftp dial the host's own address, which this console-only world
            # does not serve.
            backends=("shell",),
            kinds=_KINDS,
            build_world=build_console_world,
            build_host=build_console_host,
        ),
        Scenario(
            id="embedded-telnet",
            family="embedded",
            backends=("console",),  # the embedded family's one transfer: Zephyr's `fs` shell
            kinds=_DEVICE_KINDS,
            build_world=build_device_world,
            build_host=build_device_host,
        ),
    ]
