"""The facts of a modelled host, written by a scenario's builder.

Never derived from what otto is expected to do: who exists, the password each
account accepts per protocol, who may ``sudo`` and whether it asks, whether
``su`` asks, which tools exist, and the files.
"""

import posixpath
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from ._files import Files, Who

GATED_TOOLS: Mapping[str, str] = MappingProxyType(
    {
        "sudo": "an optional package; minimal images and many appliances ship without it",
        "su": "util-linux's, but stripped from some minimal and distroless images",
        "timeout": "coreutils; BusyBox builds can leave the applet out",
        "base64": "coreutils; BusyBox builds can leave the applet out",
        "stat": "coreutils; BusyBox builds can leave the applet out",
        "wc": "coreutils; BusyBox builds can leave the applet out",
        "md5sum": "coreutils; BusyBox builds can leave the applet out",
        "docker": "a host runs containers only when the engine's client is installed",
        "scp": "openssh-client's; a host with only the server, or a BusyBox one, lacks it",
        "nc": "netcat is optional (netcat-openbsd on Ubuntu; an applet BusyBox may omit)",
        "poweroff": "absent inside containers and on some appliance userlands",
        "shutdown": "absent inside containers and on some appliance userlands",
        "uudecode": "sharutils, not installed by default on Ubuntu",
        "uuencode": "sharutils, not installed by default on Ubuntu",
        "ss": "iproute2's; minimal images and BusyBox userlands can lack it",
        "netstat": "net-tools, not installed by default on current distributions",
        "python": "absent on minimal images and appliances; Ubuntu ships only python3",
        "python3": "absent on minimal images and appliances",
    }
)
"""The tools a world speaks about: a scenario may give or withhold each (``World.tools``
lists the ones present), with why a real host can lack it. It covers every name a
recogniser asks about: otto's applet probe (``userland.PROBED_APPLETS``) and nc's
presence probe (``transfer.nc_scripts``: ``ss``, ``netstat``, ``python``, ``python3``).
``echo`` is a shell builtin, never withheld (``_shell.BUILTINS``). ``scp`` is here as
the binary the applet probe asks for; whether a transfer uses scp is the backend's
concern (``Scenario.backends``)."""


@dataclass
class Account:
    """One account on the host."""

    name: str
    uid: int
    gid: int
    home: str
    shell: str

    @property
    def who(self) -> Who:
        """The account as the file model checks it."""
        return Who(self.uid, self.gid)


SUDO_FORMS = frozenset({"shell", "validate"})


@dataclass
class SudoRule:
    """Whether an account may ``sudo``, whether it asks, and the form it is reached by."""

    may: bool
    asks: bool
    form: str
    """The form the host's sudoers admits: ``"shell"`` or ``"validate"``.

    Whether otto is told the form or probes for it is a host option the
    scenario's builder sets, not a fact of the world.
    """

    def __post_init__(self) -> None:
        if self.form not in SUDO_FORMS:
            raise ValueError(f"sudo form {self.form!r} is not one of {sorted(SUDO_FORMS)}")


BEFORE_FIRST_LINE = "before-first-line"
AFTER_FIRST_LINE = "after-first-line"
REFUSAL_ARRIVALS = frozenset({BEFORE_FIRST_LINE, AFTER_FIRST_LINE})
"""When a refused channel's words reach otto: before it types a line, or once it has typed one."""


@dataclass(frozen=True)
class Container:
    """A container on the host, and enough of it to build its own world.

    Frozen: a scenario that needs a different container builds one with
    :func:`dataclasses.replace`.
    """

    id: str
    service: str
    declared_user: str | None
    image_user: str
    running: bool = True
    workdir: str = "/"
    """The image's working directory: where ``docker exec`` starts."""
    inside: "World | None" = None
    """The container's own accounts, files, tools and programs; ``None`` for one never entered."""
    refusal_arrives: str = BEFORE_FIRST_LINE
    """When the daemon's refusal of a channel into it reaches otto (:data:`REFUSAL_ARRIVALS`)."""

    def __post_init__(self) -> None:
        if self.refusal_arrives not in REFUSAL_ARRIVALS:
            raise ValueError(
                f"container {self.id!r}: refusal_arrives {self.refusal_arrives!r} is not one of "
                f"{sorted(REFUSAL_ARRIVALS)}"
            )
        if not self.workdir.startswith("/"):
            raise ValueError(f"container {self.id!r}: workdir {self.workdir!r} is not absolute")
        if self.inside is None:
            return
        for user in (self.image_user, self.declared_user):
            if user is not None and user not in self.inside.accounts:
                raise ValueError(f"container {self.id!r} has no account {user!r}")


@dataclass
class FtpServer:
    """An ftp server on the host. Who may log in, and with what, is ``World.passwords``
    under the protocol ``ftp``."""

    root: str = "/"
    """The host directory the server calls ``/``: ``/`` unless it is chrooted."""
    chroot: bool = False
    """Whether logins are confined to :attr:`root` (vsftpd's ``chroot_local_user``): a
    path never climbs above it. Unconfined, :attr:`root` must be ``/``."""
    login_dir: str = "home"
    """Where a login lands: ``"home"`` (the account's home, as the server names it under
    :attr:`root`; ``/`` when the home is outside it) or ``"root"`` (the server's ``/``).
    A local-user daemon's usual behaviour is ``home``; answer not verified."""
    umask: int = 0o077
    """The umask a file the server creates gets (0666 less it): vsftpd's built-in
    ``local_umask``. A distribution's shipped config may set 022. Answer not verified
    (vsftpd.conf(5) is not on the dev VM)."""

    def __post_init__(self) -> None:
        if self.login_dir not in ("home", "root"):
            raise ValueError(f"ftp login_dir {self.login_dir!r}: 'home' or 'root'")
        if not self.chroot and self.root != "/":
            raise ValueError(f"an unconfined ftp server sees the whole tree, not {self.root!r}")


PROTOCOLS = frozenset({"ssh", "telnet", "console", "ftp", "su", "sudo"})


@dataclass(frozen=True)
class ProgramFacts:
    """A program that answers a fixed table at its prompt: a device's shell, or an application.

    Its identity (who it answers as), its prompt, and the commands it answers.
    """

    identity: str
    prompt: str
    commands: Mapping[str, tuple[str, int]]
    """Command text to (output, exit status)."""
    quit: str | None = None
    """The line the program exits on; ``None`` for one otto never leaves by a line."""

    def __post_init__(self) -> None:
        if self.quit is not None and self.quit in self.commands:
            raise ValueError(f"program {self.identity!r}: quit {self.quit!r} is also a command")
        # Held as a sorted, read-only mapping: deterministic, and no one edits it later.
        object.__setattr__(self, "commands", MappingProxyType(dict(sorted(self.commands.items()))))

    def __hash__(self) -> int:
        return hash((self.identity, self.prompt, tuple(self.commands.items()), self.quit))


APP_PROGRAM = "calc"
"""The application an ``AppShell`` launches: a program every family's world states."""
APP_PROGRAM_FACTS = ProgramFacts(
    identity=APP_PROGRAM, prompt="calc> ", commands={"2+2": ("4\n", 0)}, quit="quit"
)


def app_programs() -> dict[str, ProgramFacts]:
    """The program an ``AppShell`` launches, as each world that can run it states it."""
    return {APP_PROGRAM: APP_PROGRAM_FACTS}


DeviceFacts = ProgramFacts
"""What a device on a line is: a device's shell is a program with a fixed table."""


LINE_KINDS = frozenset({"telnetd", "getty", "device"})


@dataclass
class Line:
    """What answers on one port of the host's telnet-style lines."""

    kind: str
    """``"telnetd"``, ``"getty"`` or ``"device"``."""
    single_client: bool
    device: DeviceFacts | None = None
    """A ``"device"`` line's facts; every other kind has none."""
    address: str | None = None
    """The address otto dials for this line when it is not the host's own
    (``World.address``): a console server's, for a getty line reached through one."""

    def __post_init__(self) -> None:
        if self.kind not in LINE_KINDS:
            raise ValueError(f"line kind {self.kind!r} is not one of {sorted(LINE_KINDS)}")
        if (self.kind == "device") != (self.device is not None):
            wants = "needs" if self.kind == "device" else "has no"
            raise ValueError(f"a {self.kind!r} line {wants} device facts")


@dataclass
class World:
    """Everything the doubles and the shell model answer from."""

    accounts: dict[str, Account]
    passwords: dict[tuple[str, str], str]
    """(account, protocol) to the password the host accepts there; absent means no login.

    Protocols: ``ssh``, ``telnet``, ``console`` (a login on a console line,
    checked apart from telnet's), ``ftp``, ``su`` and ``sudo``.
    """
    sudoers: dict[str, SudoRule]
    su_asks: bool
    tools: frozenset[str]
    files: Files
    containers: dict[str, Container] = field(default_factory=dict)
    ftp: FtpServer | None = None
    lines: dict[int, Line] = field(default_factory=dict)
    """Port to what answers there."""
    key_logins: frozenset[tuple[str, str]] = frozenset()
    """(account, protocol) pairs the host lets in with a key and no password."""
    invoking: str | None = None
    """The account otto itself runs as, on the local host."""
    programs: dict[str, ProgramFacts] = field(default_factory=dict)
    """Launch command to the application it starts: its prompt and the commands it answers."""
    protected_regular: int = 2
    """``fs.protected_regular`` (``_files.Files.protected_regular`` says what each value
    does). 2 is Ubuntu's setting, read on the dev VM: a distribution setting (the kernel's
    default is 0), to be measured per bed host."""
    address: str | None = None
    """The address otto dials to reach the host (the ``ip`` its host object is built
    with): the one thing a double compares a dialled address with. ``None``: this world
    has no host to dial (the local family), and any dial on it is a harness fault."""
    owners: bool = True
    """Whether the host's files have owners and modes: a unix filesystem's do; a device's
    (Zephyr ``fs``) do not, and a check compares only bytes at a path there."""
    mount: str | None = None
    """Where a device's filesystem is mounted (``/lfs``): the directory a transfer to the
    device must land under. ``None`` on a unix world, whose whole tree is writable."""
    local_ip: str = "10.9.9.1"
    """The address otto's machine has toward the host: what the host sees as its peer,
    and where a connection the host opens back to otto (nc's sender) goes."""
    hostname: str = "box"
    """The host's name, as ``\\h`` in a prompt gives it."""
    ps1: "Callable[[World, str, str], str] | None" = None
    """(world, account, directory) to the prompt an interactive shell prints there;
    ``None`` is the distribution's default (``_shell.default_prompt``)."""

    def accepts(self, account: str, protocol: str, password: str | None) -> bool:
        """Whether the host lets *account* in over *protocol* with *password* (or a key)."""
        return self.login_by(account, protocol, password) is not None

    def __post_init__(self) -> None:
        self.files.protected_regular = self.protected_regular
        if self.owners == (self.mount is not None):
            # One fact seen twice: a device's filesystem has no owners and is mounted
            # somewhere; a unix tree has owners and no single mount to land under.
            raise ValueError(
                f"owners={self.owners} with mount={self.mount!r}: a world without owners "
                "states its mount, and only such a world does"
            )
        if self.mount is not None and (
            self.mount != posixpath.normpath(self.mount)
            or not self.mount.startswith("/")
            or self.mount == "/"
        ):
            raise ValueError(
                f"mount={self.mount!r}: a normalised absolute directory that is not the root"
            )
        for account, protocol in self.key_logins:
            if protocol != "ssh":
                raise ValueError(f"a key login is ssh only, not {protocol!r} for {account!r}")

    def is_dialled_at(self, address: object, *, line: "Line | None" = None) -> bool:
        """Whether a dial of *address* reaches this host (or *line*): the one decision.

        True only for a string equal to the line's own address when *line* states one,
        else to the world's. ``None`` never matches: a world with no address has no host
        to dial, and a line with its own address is not reached at the host's.
        """
        expected = line.address if line is not None and line.address is not None else self.address
        return isinstance(address, str) and expected is not None and address == expected

    def login_by(self, account: str, protocol: str, password: str | None) -> str | None:
        """How the host lets *account* in: ``"password"``, ``"key"``, or ``None`` for not at all.

        The right password wins; otherwise a key, where :attr:`key_logins` holds one.
        """
        if account not in self.accounts:
            return None
        expected = self.passwords.get((account, protocol))
        if expected is not None and password == expected:
            return "password"
        if (account, protocol) in self.key_logins:
            return "key"
        return None
