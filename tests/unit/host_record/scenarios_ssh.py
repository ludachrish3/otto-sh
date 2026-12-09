"""Unix hosts over ssh: the kinds of user, and the world facts varied on this family only.

Every scenario here is one :class:`Facts`: a few named conditions on the
host's configuration (a proxied login, a setup hook, a login proxy of its
own, the order of its credentials) and on its world (whether ``sudo`` asks,
which ``sudo`` form its sudoers admits, whether ``su`` exists). One builder
turns any of them into a world and a host, so a condition is stated once.
"""

import re
from dataclasses import dataclass, field

from ._files import Files
from ._world import Account, FtpServer, SudoRule, World, app_programs
from .scenarios import Scenario, UserKind
from .scripts_elevation import SUDO_ASKS as SUDO_ASKS_TEXT
from .su_model import NOLOGIN

LOGIN = "alice"
"""The login on every scenario but the one whose login is root."""
OWN = "bob"
"""A user with an ssh credential of their own."""
CHAIN = "carol"
"""A user whose credential declares a chain through the login."""
CHAIN2 = "dave"
"""A user whose chain has two hops: through the chain user, then the login."""
NOBODY = "erin"
"""A user the host has and otto holds no credential for."""
RESTRICTED = "frank"
"""A user whose login shell is restricted; reached only through root's ``su -s /bin/sh``."""
ROOT = "root"

ACCOUNTS = (
    Account(ROOT, 0, 0, "/root", "/bin/bash"),
    Account(LOGIN, 1000, 1000, "/home/alice", "/bin/bash"),
    Account(OWN, 1001, 1001, "/home/bob", "/bin/bash"),
    Account(CHAIN, 1002, 1002, "/home/carol", "/bin/bash"),
    Account(CHAIN2, 1003, 1003, "/home/dave", "/bin/sh"),
    Account(NOBODY, 1004, 1004, "/home/erin", "/bin/bash"),
    Account(RESTRICTED, 1005, 1005, "/home/frank", NOLOGIN),
)

PASSWORDS = {
    ROOT: "root-pw-3h9x",
    LOGIN: "alice-pw-5u7q",
    OWN: "bob-pw-8k2m",
    CHAIN: "carol-pw-2v6d",
    CHAIN2: "dave-pw-9r4c",
    NOBODY: "erin-pw-7j1n",
    RESTRICTED: "frank-pw-4e8s",
}
"""Each account's own password: the one ``su`` to it asks for."""

OWN_TELNET = "bob-telnet-pw-1q5z"
"""Bob's telnet password, apart from his ssh one: the credential scoped to telnet holds it."""

FTP_LOGIN = "ftpuser"
"""The ftp login of ``unix-ssh-transfer-credential-first``: an account of its own, whose
credential, scoped to ftp, is the first the host declares."""

FTP_ACCOUNT = Account(FTP_LOGIN, 1006, 1006, "/home/ftpuser", "/bin/bash")

FTP_PASSWORD = "ftpuser-ftp-pw-3k7w"
"""ftpuser's ftp password; named ``ftpuser`` in the record."""

ADDRESS = "10.9.9.9"
"""The address otto dials for every unix ssh host."""

ROOT_REFUSED = "root-stale-pw-6t1w"
"""A password for root the host does not accept: the credential of ``root-credential-refused``."""

BASE_TOOLS = frozenset({"timeout", "base64", "stat", "wc", "md5sum", "echo", "scp", "nc", "ss"})

ROOT_CREDENTIAL_ACCEPTED = "root-credential-accepted"
ROOT_CREDENTIAL_REFUSED = "root-credential-refused"
CREDENTIAL_SCOPED_TO_TELNET = "credential-scoped-to-telnet"
VARIANTS = ("base", ROOT_CREDENTIAL_ACCEPTED, ROOT_CREDENTIAL_REFUSED, CREDENTIAL_SCOPED_TO_TELNET)

CUSTOM_PROXY = "host-record-sudo-i"
"""The login proxy of ``unix-ssh-custom-proxy``: ``sudo -i`` to the target, answered with the
password of the account it goes through."""

SETUP_HOOK = "host-record-hook"
"""The session setup hook of ``unix-ssh-setup-hook``: it runs ``id -un`` on every session."""

KINDS = (
    UserKind("login", LOGIN),
    UserKind("own-credential", OWN),
    UserKind(CREDENTIAL_SCOPED_TO_TELNET, OWN, CREDENTIAL_SCOPED_TO_TELNET),
    UserKind("chain", CHAIN),
    UserKind("chain-two-hops", CHAIN2),
    UserKind("no-credential", NOBODY),
    UserKind("root-no-credential", ROOT),
    UserKind(ROOT_CREDENTIAL_ACCEPTED, ROOT, ROOT_CREDENTIAL_ACCEPTED),
    UserKind(ROOT_CREDENTIAL_REFUSED, ROOT, ROOT_CREDENTIAL_REFUSED),
)
"""Every kind of user a unix ssh host has (the spec's list), with a stable id."""

PROXIED_KINDS = (
    UserKind("login", CHAIN),
    UserKind("login-transport", LOGIN),
    UserKind("own-credential", OWN),
    UserKind(CREDENTIAL_SCOPED_TO_TELNET, OWN, CREDENTIAL_SCOPED_TO_TELNET),
    UserKind("chain", CHAIN2),
    UserKind("no-credential", NOBODY),
    UserKind("root-no-credential", ROOT),
    UserKind(ROOT_CREDENTIAL_ACCEPTED, ROOT, ROOT_CREDENTIAL_ACCEPTED),
    UserKind(ROOT_CREDENTIAL_REFUSED, ROOT, ROOT_CREDENTIAL_REFUSED),
)
"""A proxied login: the login is carol (through alice); the chain through it is dave's."""

ROOT_LOGIN_KINDS = (
    UserKind("login", ROOT),
    UserKind("own-credential", OWN),
    UserKind(CREDENTIAL_SCOPED_TO_TELNET, OWN, CREDENTIAL_SCOPED_TO_TELNET),
    UserKind("chain", CHAIN),
    UserKind("chain-two-hops", CHAIN2),
    UserKind("no-credential", NOBODY),
)
"""The login is root: root named on a call is the login named, so the ``login`` kind covers it
and no other root kind exists; the chain runs through root."""


@dataclass(frozen=True)
class Facts:
    """One unix ssh scenario: its conditions and its world facts."""

    id: str
    kinds: tuple[UserKind, ...] = KINDS
    login: str = LOGIN
    login_password: bool = True
    """The login's credential holds a password (else the host takes a key)."""
    proxied_login: bool = False
    """The term logs in as the login, then ``su`` to the chain user: the chain user is the login."""
    setup_hook: bool = False
    custom_proxy: bool = False
    """The chain user is reached by :data:`CUSTOM_PROXY` instead of the built-in ``su``."""
    transfer_credential_first: bool = False
    """The first credential is ftpuser's, scoped to ftp, then the term's: a transfer over ftp
    logs in as ftpuser while the session is the login's. The world serves ftp."""
    sudo: SudoRule | None = field(
        default_factory=lambda: SudoRule(may=True, asks=True, form="shell")
    )
    """The login's sudoers rule; ``form`` is the form sudoers admits (the shell, or only ``-v``)."""
    declared_sudo_form: str | None = None
    """The ``sudo_form`` the host declares; ``None`` leaves it to the probe."""
    tools: frozenset[str] = BASE_TOOLS | {"sudo", "su"}


def build_world_for(facts: Facts, variant: str) -> World:
    """The world of *facts* with the credentials *variant* needs."""
    if variant not in VARIANTS:
        raise ValueError(f"{facts.id} has no variant {variant!r}")
    passwords: dict[tuple[str, str], str] = {}
    for account, password in PASSWORDS.items():
        passwords[(account, "su")] = password
        # sudo authenticates every caller by their own password, sudoers or not
        passwords[(account, "sudo")] = password
    for account in (facts.login, OWN):
        passwords[(account, "ssh")] = PASSWORDS[account]
    passwords[(OWN, "telnet")] = OWN_TELNET
    sudoers = {}
    if facts.sudo is not None:
        sudoers[facts.login] = facts.sudo
    accounts = ACCOUNTS
    extra: dict[str, object] = {}
    if facts.transfer_credential_first:
        accounts = (*ACCOUNTS, FTP_ACCOUNT)
        passwords[(FTP_LOGIN, "ftp")] = FTP_PASSWORD
        extra["ftp"] = FtpServer()
    return World(
        accounts={a.name: a for a in accounts},
        passwords=passwords,
        sudoers=sudoers,
        su_asks=True,
        tools=facts.tools,
        files=_files(accounts),
        key_logins=frozenset() if facts.login_password else frozenset({(facts.login, "ssh")}),
        address=ADDRESS,
        programs=app_programs(),  # app shell
        **extra,
    )


def _files(accounts: tuple[Account, ...]) -> Files:
    files = Files()
    files.add("/root", "d", 0, 0, 0o700)
    files.add("/home", "d", 0, 0, 0o755)
    files.add("/tmp", "d", 0, 0, 0o1777)
    for account in accounts[1:]:
        files.add(account.home, "d", account.uid, account.gid, 0o700)
    return files


def creds_for(facts: Facts, world: World, variant: str) -> list:
    """The host's credentials: the term's first, in the order this scenario declares them."""
    from otto.host.login_proxy import Cred

    def pw(account: str, protocol: str = "ssh") -> str | None:
        return world.passwords.get((account, protocol))

    login = Cred(login=facts.login, password=pw(facts.login) if facts.login_password else None)
    if variant == CREDENTIAL_SCOPED_TO_TELNET:
        own = Cred(login=OWN, password=OWN_TELNET, protocols=["telnet"])
    else:
        own = Cred(login=OWN, password=pw(OWN))
    proxy = CUSTOM_PROXY if facts.custom_proxy else "su"
    chain = Cred(login=CHAIN, password=pw(CHAIN, "su"), proxy=proxy, via=facts.login)
    chain2 = Cred(login=CHAIN2, password=pw(CHAIN2, "su"), proxy="su", via=CHAIN)
    creds = [login, own, chain, chain2]
    if facts.proxied_login:
        creds = [chain, login, own, chain2]
    if facts.transfer_credential_first:
        creds = [Cred(login=FTP_LOGIN, password=pw(FTP_LOGIN, "ftp"), protocols=["ftp"]), *creds]
    if variant == ROOT_CREDENTIAL_ACCEPTED:
        creds.append(Cred(login=ROOT, password=pw(ROOT, "su")))
    elif variant == ROOT_CREDENTIAL_REFUSED:
        creds.append(Cred(login=ROOT, password=ROOT_REFUSED))
    return creds


# nc, shell
NC_SHELL = ("nc", "shell")
"""The transfer backends that move bytes through the login's own shell."""


def transfer_menu_for(backend: str | None) -> dict[str, list[str]]:
    """``valid_transfers`` for *backend*: the shell backend is off a unix host's default menu,
    so a user who picks it adds it to the menu, as here; any other backend keeps the default."""
    if backend != "shell":
        return {}
    from otto.host.capability import menu_capability

    menu = menu_capability(family="unix", name="transfer").fresh_menu()
    return {"valid_transfers": [*menu, "shell"]}


def build_host_for(facts: Facts, world: World, variant: str, backend: str | None):
    """A unix host over ssh as *facts* configures it."""
    from otto.host import UnixHost
    from otto.host.element import Element
    from otto.host.options import UserlandOptions
    from otto.logger.mode import LogMode

    extra: dict[str, object] = {}
    if facts.setup_hook:
        _register_setup_hook()
        extra["session_setup"] = SETUP_HOOK
    if facts.custom_proxy:
        _register_custom_proxy()
    if facts.declared_sudo_form is not None:
        extra["userland_options"] = UserlandOptions(sudo_form=facts.declared_sudo_form)
    # nc, shell
    extra.update(transfer_menu_for(backend))
    return UnixHost(
        ip=world.address,
        element=Element(name="box"),
        creds=creds_for(facts, world, variant),
        log=LogMode.QUIET,
        term="ssh",
        transfer=backend or "scp",
        **extra,
    )


async def _setup_hook(session, ctx) -> None:
    await session.run("id -un")


def _register_setup_hook() -> None:
    from otto.host.session_setup import register_session_setup

    register_session_setup(SETUP_HOOK, _setup_hook, overwrite=True)


async def _custom_proxy(io, ctx) -> None:
    """``sudo -i -u <target>``, answering sudo with the password of the account it goes through."""
    from otto.host.login_proxy import LoginProxyError

    from ._install import current_recorder

    password = ctx.via.password
    recorder = current_recorder()
    secret = password.get_secret_value() if password is not None else None
    recorder.note("proxy-handed", via=ctx.via.login, credential=recorder.credential_of(secret))
    if ctx.via.password is None:
        raise LoginProxyError(f"no password for {ctx.via.login!r}, whom sudo asks")
    await io.send(f"sudo -i -u {ctx.target.login}\n")
    await io.expect(SUDO_ASKS, timeout=5.0)
    await io.send(ctx.via.password)


SUDO_ASKS = re.escape(SUDO_ASKS_TEXT).replace(re.escape("{user}"), "[a-z]+")
"""``scripts_elevation.SUDO_ASKS`` as a pattern, for any caller."""


def _register_custom_proxy() -> None:
    from otto.host.login_proxy import register_login_proxy

    register_login_proxy(CUSTOM_PROXY, _custom_proxy, overwrite=True)


FACTS = (
    Facts("unix-ssh"),
    Facts("unix-ssh-proxied-login", kinds=PROXIED_KINDS, proxied_login=True),
    Facts("unix-ssh-setup-hook", setup_hook=True),
    Facts("unix-ssh-login-is-root", kinds=ROOT_LOGIN_KINDS, login=ROOT),
    Facts("unix-ssh-custom-proxy", custom_proxy=True),
    Facts(
        "unix-ssh-transfer-credential-first",
        transfer_credential_first=True,
    ),
    Facts("unix-ssh-sudo-asks-shell", declared_sudo_form="shell"),
    Facts(
        "unix-ssh-sudo-asks-validate",
        sudo=SudoRule(may=True, asks=True, form="validate"),
        declared_sudo_form="validate",
    ),
    Facts(
        "unix-ssh-sudo-asks-probed",
        sudo=SudoRule(may=True, asks=True, form="validate"),
    ),
    Facts(
        "unix-ssh-sudo-silent",
        sudo=SudoRule(may=True, asks=False, form="shell"),
    ),
    Facts("unix-ssh-su-only", sudo=None, tools=BASE_TOOLS | {"su"}),
    Facts("unix-ssh-no-elevation", sudo=None, tools=BASE_TOOLS),
    Facts("unix-ssh-login-without-password", login_password=False),
)
"""Every unix ssh scenario. ``unix-ssh`` has every kind of user; the others vary one condition."""


def build_world(variant: str) -> World:
    """The world of ``unix-ssh``."""
    return build_world_for(FACTS[0], variant)


def build_host(world: World, variant: str, backend: str | None):
    """A fresh host of ``unix-ssh``."""
    return build_host_for(FACTS[0], world, variant, backend)


def facts(scenario_id: str) -> Facts:
    """The facts of the unix ssh scenario *scenario_id*."""
    return next(f for f in FACTS if f.id == scenario_id)


BASE = "unix-ssh"
"""The scenario every other ssh scenario is stored against: only rows that differ are kept."""


def _scenario(f: Facts) -> Scenario:
    return Scenario(
        id=f.id,
        family="unix",
        backends=(
            "scp",
            "sftp",
            *NC_SHELL,
            *(("ftp",) if f.transfer_credential_first else ()),
        ),  # nc, shell
        kinds=f.kinds,
        build_world=lambda variant: build_world_for(f, variant),
        build_host=lambda world, variant, backend: build_host_for(f, world, variant, backend),
        secrets=((ROOT_REFUSED, "root-refused"), (FTP_PASSWORD, FTP_LOGIN)),
        base=None if f.id == BASE else BASE,
    )


def scenarios() -> list[Scenario]:
    """The unix ssh scenarios."""
    return [_scenario(f) for f in FACTS]
