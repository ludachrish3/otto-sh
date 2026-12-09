"""What a record states of its scenario: the host, each kind of user, each named password.

Read from the scenario's built host and world through the product's own lookups, never
written by hand per name. Generation (``_generate``) writes them into the record.
"""

from typing import Any

from ._record import Recorder
from .scenarios import Scenario

UNNAMED = "unnamed"
"""The name of a secret nothing named (``Recorder.credential_of``)."""

PASSWORD_SOURCES = {
    "credential": "a credential the lab declares holds it (``scope``: the protocols it is "
    "scoped to, when it is scoped)",
    "world": "the account's own password as the world holds it; no credential holds it",
    "call": "the call hands it to otto: on the verb, a handle's method or an enclosing "
    "as_user() block (the row's varied says which)",
    "unnamed": "a password nothing named: otto typed something the harness never gave it",
}
"""Where otto got each named password: the closed set ``passwords[...]["source"]`` takes."""


def password_facts(world: Any, host: Any, recorder: Recorder, names: set[str]) -> dict:
    """What each secret name in *names* is: the one decision, from the world and the host.

    ``owner``: the account whose password it is (the world's account holding it, else the
    credential's login holding it), or ``None``. ``source``: one of :data:`PASSWORD_SOURCES`.
    ``accepts``: for the owner, per protocol the world states a password of theirs for,
    whether the world takes this one. Readers use these fields, never the name's spelling.
    """
    facts: dict[str, Any] = {}
    creds = list(getattr(host, "creds", None) or [])
    for name in sorted(names):
        named = recorder.secret_named(name)
        if named is None:
            facts[name] = {"owner": None, "source": UNNAMED}
            continue
        secret, given = named
        holding = [
            c for c in creds if c.password is not None and c.password.get_secret_value() == secret
        ]
        owners = sorted({a for (a, _p), pw in world.passwords.items() if pw == secret})
        if len(owners) > 1:
            raise recorder.ledger.fault("passwords", f"{name} is the password of {owners}")
        owner = owners[0] if owners else (holding[0].login if holding else None)
        entry: dict[str, Any] = {"owner": owner}
        if holding:
            entry["source"] = "credential"
            scope = sorted({p for c in holding for p in c.protocols})
            if scope:
                entry["scope"] = scope
        else:
            entry["source"] = "world" if given == "lab" else given
        if owner is not None:
            entry["accepts"] = {
                p: world.accepts(owner, p, secret)
                for (a, p) in sorted(world.passwords)
                if a == owner
            }
        facts[name] = entry
    return facts


NOT_MODELLED = "the host offers this backend; this scenario does not model it"
"""Why a per-backend call has no row for a backend in the host's menu the scenario lacks."""


def offered_backends(scenario: Scenario) -> tuple[str, ...]:
    """The transfer backends the product offers on *scenario*'s base host, by its menu.

    The host's ``valid_transfers``, cut by :func:`otto.host.capability.console_transfer_menu`
    on a console term (the product's one rule); ``()`` for a host with no menu (local, a
    container).
    """
    from otto.host.capability import console_transfer_menu

    if not scenario.backends:
        return ()
    host = scenario.build_host(scenario.build_world("base"), "base", scenario.backends[0])
    menu = list(getattr(host, "valid_transfers", None) or [])
    if getattr(host, "term", None) == "console":
        menu = console_transfer_menu(host.name, menu, None)
    return tuple(menu)


def _built(scenario: Scenario, variant: str) -> tuple[Any, Any]:
    """The scenario's world and host for *variant*, built as a row's are (first backend)."""
    world = scenario.build_world(variant)
    backend = scenario.backends[0] if scenario.backends else None
    return world, scenario.build_host(world, variant, backend)


_LINE_LOGINS = {"telnetd": "telnet", "getty": "console"}
"""The login a line of each kind answers; a device line asks for none."""


def _served(world: Any) -> list[str]:
    """The login protocols the world has a server for: sshd where it is dialled and lets
    some account in over ssh, a line's login, the ftp server."""
    served = {_LINE_LOGINS[line.kind] for line in world.lines.values() if line.kind in _LINE_LOGINS}
    ssh = {a for a, p in world.passwords if p == "ssh"} | {a for a, p in world.key_logins}
    if world.address is not None and ssh:
        served.add("ssh")
    if world.ftp is not None:
        served.add("ftp")
    return sorted(served)


def host_facts(scenario: Scenario) -> dict[str, Any]:
    """What the scenario's base host is, once: its term, its login's elevation, its users.

    ``elevation``: ``sudo`` (asks) or ``sudo-no-password`` where the world's sudoers lets the
    host's login ``sudo``, ``su`` where the world has the tool; ``[]`` for neither: what
    exists, not what works. ``reaches_root``: what works (:func:`reaches_root`).
    """
    world, host = _built(scenario, "base")
    facts: dict[str, Any] = {"users": bool(world.accounts)}
    term = getattr(host, "term", None)
    if term is not None:
        facts["term"] = term
    login = host_login(host, world)
    if login is not None:
        elevation = []
        rule = world.sudoers.get(login)
        if rule is not None and rule.may and "sudo" in world.tools:
            elevation.append("sudo" if rule.asks else "sudo-no-password")
        if "su" in world.tools:
            elevation.append("su")
        facts["elevation"] = elevation
        facts["reaches_root"] = reaches_root(world, host, login)
    return facts


def cred_password(host: Any, account: str) -> str | None:
    """The password the product's own lookup (``cred_for``, on the host's term, or with no
    protocol where it has none) finds for *account*, or ``None``."""
    from otto.host.login_proxy import cred_for

    creds = getattr(host, "creds", None) or []
    term = getattr(host, "term", None)
    cred = cred_for(creds, account, term) if term else cred_for(creds, account)
    return None if cred is None or cred.password is None else cred.password.get_secret_value()


def su_takes(world: Any, host: Any, account: str) -> bool:
    """Whether ``su`` takes *account*'s credential: the world accepts the password the
    product would type (:func:`cred_password`). The one answer for root's credential."""
    password = cred_password(host, account)
    return password is not None and world.accepts(account, "su", password)


def kind_su_takes(scenario: Scenario, kind: Any) -> bool:
    """:func:`su_takes` for *kind*'s account on its variant's host, built as a row's is."""
    world, host = _built(scenario, kind.variant)
    return kind.account is not None and su_takes(world, host, kind.account)


def reaches_root(world: Any, host: Any, login: str) -> dict[str, Any]:
    """Whether the host's *login* can become root with what the lab declares and the world
    accepts, and by which means: ``login`` (it is root), ``sudo`` (sudoers lets it, the tool
    is there, and it asks nothing or the login's password answers it), ``su`` (the tool is
    there and root has a credential ``su`` takes)."""
    by = []
    account = world.accounts.get(login)
    if account is not None and account.uid == 0:
        by.append("login")
    rule = world.sudoers.get(login)
    if rule is not None and rule.may and "sudo" in world.tools:
        password = cred_password(host, login)
        if not rule.asks or (password is not None and world.accepts(login, "sudo", password)):
            by.append("sudo")
    root = next((a.name for a in world.accounts.values() if a.uid == 0), None)
    if "su" in world.tools and root is not None and su_takes(world, host, root):
        by.append("su")
    return {"can": bool(by), "by": by}


def host_login(host: Any, world: Any) -> str | None:
    """The host's login: the one answer every site asks. The product's own pick of its
    login credential, or on the local host the account otto runs as; ``None`` for a host
    with neither (a container runs as its image's user, a device has no accounts)."""
    from otto.host.local_host import LocalHost

    cred = getattr(host, "default_cred", None)
    if cred is not None:
        return cred.login
    return world.invoking if isinstance(host, LocalHost) else None


def scenario_login(scenario: Scenario) -> str | None:
    """*scenario*'s base host's login (:func:`host_login`)."""
    world, host = _built(scenario, "base")
    return host_login(host, world)


def work_for(scenario: Scenario, *, named: str | None, block: str | None) -> str | None:
    """The account the work is for, by the promise's order: the user named, else the
    enclosing ``as_user()``'s, else the host's login. The one answer for a row's ``for``
    and a recipe's expected owner."""
    return named or block or scenario_login(scenario)


NO_PROTOCOL = "local"
"""How ``creds`` lists a credential the local host looks up with no protocol."""


def kind_facts(scenario: Scenario, kind: Any) -> dict[str, Any]:
    """What the lab and the world say of *kind*'s account, derived from the built host.

    ``creds``: the protocols (of the term and those the world serves) for which the
    product's own lookup (``cred_for``) finds a credential of the account. ``via``: the
    accounts its term credential is reached through (``resolve_chain``), when it is
    chained. ``accepts``: per protocol the world serves that a direct credential applies
    to, and for ``su`` where the world has it, whether the world lets the account in with
    that credential's password. ``login``: the account is the one the host's commands run
    as. A host with no ``creds`` (a container) states none. A host with no term (the local
    host) looks a credential up with no protocol, as the product does there
    (``cred_for`` without one): listed as :data:`NO_PROTOCOL`.
    """
    from otto.host.login_proxy import cred_for, resolve_chain

    world, host = _built(scenario, kind.variant)
    creds = getattr(host, "creds", None)
    if kind.account is None or creds is None:
        return {}
    account = kind.account
    term = getattr(host, "term", None)
    scoped = {p for cred in creds for p in cred.protocols}
    protocols = sorted({*_served(world), *scoped, *([term] if term else [])})
    found = {p: cred_for(creds, account, p) for p in protocols}
    if term is None:
        found[NO_PROTOCOL] = cred_for(creds, account)
    found = {p: c for p, c in found.items() if c is not None}
    facts: dict[str, Any] = {"creds": sorted(found)}
    if term in found:
        direct, hops = resolve_chain(creds, target_login=account, protocol=term)
        if hops:
            facts["via"] = [direct.login, *(h.login for h in hops[:-1])]
    accepts = {}
    for protocol in _served(world):
        cred = found.get(protocol)
        if cred is None or cred.proxy is not None:
            continue
        password = None if cred.password is None else cred.password.get_secret_value()
        accepts[protocol] = world.accepts(account, protocol, password)
    switched = found.get(term or NO_PROTOCOL)
    if switched is not None and switched.proxy in (None, "su") and "su" in world.tools:
        # The product types the credential's password at su (a chain's hop, an elevation).
        accepts["su"] = su_takes(world, host, account)
    if accepts:
        facts["accepts"] = accepts
    facts["login"] = account == host_login(host, world)
    return facts
