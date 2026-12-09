"""The local host: the machine otto runs on, as the user otto runs as."""

from ._files import Files
from ._world import Account, SudoRule, World, app_programs
from .scenarios import Scenario, UserKind

INVOKING = "carol"
"""The user otto runs as in this world: a name of the world's, never this machine's."""
OWN = "bob"

_ACCOUNTS = (
    Account("root", 0, 0, "/root", "/bin/bash"),
    Account(INVOKING, 1000, 1000, "/home/carol", "/bin/bash"),
    Account(OWN, 1001, 1001, "/home/bob", "/bin/bash"),
)

_PASSWORDS = {
    INVOKING: "carol-pw-6t1v",
    OWN: "bob-pw-2r8n",
    "root": "root-pw-9c4w",
}
"""Each credential's own password."""

TOOLS = frozenset({"sudo", "su", "timeout", "base64", "stat", "wc", "md5sum", "echo"})


def _files() -> Files:
    files = Files()
    files.add("/root", "d", 0, 0, 0o700)
    files.add("/home", "d", 0, 0, 0o755)
    files.add("/tmp", "d", 0, 0, 0o1777)
    for account in _ACCOUNTS[1:]:
        files.add(account.home, "d", account.uid, account.gid, 0o700)
    return files


def build_world(variant: str) -> World:
    """The local machine: otto runs as carol, ``su`` asks, carol may ``sudo`` with her password."""
    if variant != "base":
        raise ValueError(f"local has no variant {variant!r}")
    passwords = {(account, "su"): password for account, password in _PASSWORDS.items()}
    passwords[(INVOKING, "sudo")] = _PASSWORDS[INVOKING]
    return World(
        accounts={a.name: a for a in _ACCOUNTS},
        passwords=passwords,
        sudoers={INVOKING: SudoRule(may=True, asks=True, form="shell")},
        su_asks=True,
        tools=TOOLS,
        files=_files(),
        invoking=INVOKING,
        programs=app_programs(),  # app shell
    )


def build_host(world: World, variant: str, backend: str | None):
    """The local host, with the invoking user's credential and one of a user's own."""
    from otto.host.local_host import LocalHost
    from otto.host.login_proxy import Cred

    return LocalHost(
        creds=[
            Cred(login=INVOKING, password=world.passwords[(INVOKING, "sudo")]),
            Cred(login=OWN, password=world.passwords[(OWN, "su")]),
        ],
    )


def scenario() -> Scenario:
    """The local host."""
    return Scenario(
        id="local",
        family="local",
        backends=(),
        kinds=(UserKind("login", INVOKING), UserKind("own-credential", OWN)),
        build_world=build_world,
        build_host=build_host,
    )


def scenarios() -> list[Scenario]:
    """The local scenarios."""
    return [scenario()]
