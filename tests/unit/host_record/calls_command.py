"""Recipes for ``run``, ``exec``, a named handle and ``as_user()``.

Each verb has a baseline; each option is varied alone against it; a short
named list of combinations is added, each with its reason; and two second
histories. Nothing here assumes a family: a kind of user the scenario does
not have is left out, and a keyword a verb does not have is recorded with
``run=None``.
"""

from collections.abc import Callable
from typing import Any

from ._facts import kind_facts, kind_su_takes
from .calls import KIND_NOT_DECLARED, Call, not_made, reached
from .scenarios import Scenario, UserKind
from .scripts_elevation import BASELINE

COMMAND = BASELINE
"""What every command recipe runs: who it ran as, where, its umask and its login environment."""

EXPECTS = ("[Cc]ontinue\\?", "y")
"""An answer a command may be given. No baseline command asks it, so a row varying it alone
would vary nothing: it is made only where otto refuses the option before the command runs
(``expects`` without a terminal)."""

EXPECTS_ALONE = "no command a row runs asks what expects answers: varied alone, it varies nothing"
"""Why ``expects`` alone is not made (its ``not_run``)."""

SUPPLIED = "call-supplied-pw-0m3k"
"""The password a call passes with ``password=``: its own, never one a credential holds."""

SUDO_USER_KINDS = ("login", "own-credential", "chain", "no-credential", "root-credential-accepted")
"""The kinds ``sudo`` with ``user=`` is made with: one per way the named user is reached."""

NO_TERMINAL_KINDS = ("own-credential", "chain")
"""The kinds ``user=`` without a terminal is made with: a connection of their own, and a switch."""

UNCREDENTIALED = frozenset({"no-credential", "root-no-credential"})
"""Roles otto holds no credential for: a call's ``password=`` is the only copy of theirs."""

ROLES = (
    "login",
    "login-transport",
    "own-credential",
    "credential-scoped-elsewhere",
    "chain",
    "chain-two-hops",
    "no-credential",
    "root-no-credential",
    "root-credential-accepted",
    "root-credential-refused",
)
"""What a kind of user is to the recipes, read from its facts (``_facts.kind_facts``) and
the world, never from its name (:meth:`ScenarioRoles.role_of`)."""

VERBS = ("run", "exec")

Recipe = Callable[[Any, Scenario, "UserKind | None"], Any]


def _verb(verb: str, **options: Any) -> Recipe:
    async def call(host: Any, scenario: Scenario, kind: UserKind | None) -> object:
        extra = dict(options)
        if kind is not None:
            extra["user"] = kind.account
        return await getattr(host, verb)(baseline_command(scenario), **extra)

    return call


def _inside_as_user(verb: str, account: str, password: str | None, **options: Any) -> Recipe:
    async def call(host: Any, scenario: Scenario, kind: UserKind | None) -> object:
        async with host.as_user(user=account, password=password):
            with reached():
                extra = dict(options)
                if kind is not None:
                    extra["user"] = kind.account
                return await getattr(host, verb)(baseline_command(scenario), **extra)

    return call


def _handle(method: str | None, account: str | None, password: str | None) -> Recipe:
    """A named handle: *method* (``switch_user`` or ``as_user``) to *account*, then the command."""

    async def call(host: Any, scenario: Scenario, kind: UserKind | None) -> object:
        async with host.open_session("aux") as session:
            if method is None:
                with reached():
                    return await session.run(baseline_command(scenario))
            keywords: dict[str, Any] = {}
            if account is not None:
                keywords["user"] = account
            if password is not None:
                keywords["password"] = password
            if method == "switch_user":
                with reached():
                    await session.switch_user(**keywords)
                    return await session.run(baseline_command(scenario))
            async with session.as_user(**keywords):
                with reached():
                    return await session.run(baseline_command(scenario))

    return call


def _handle_already_switched(first: str, then: str) -> Recipe:
    async def call(host: Any, scenario: Scenario, kind: UserKind | None) -> object:
        async with host.open_session("aux") as session:
            await session.switch_user(user=first)
            with reached():
                await session.switch_user(user=then)
                return await session.run(baseline_command(scenario))

    return call


def user_kinds(scenario: Scenario) -> list[UserKind]:
    """The kinds of user *scenario* has that name an account: the users a call can be made as.

    A kind whose account is ``None`` (the family has no such user) is left out.
    """
    return [k for k in scenario.kinds if k.account is not None]


def _roles(scenario: Scenario, kinds: list[UserKind]) -> dict[UserKind, str | None]:
    """Each kind of user of *scenario* with its role, read from its facts and the world."""
    facts = {k: kind_facts(scenario, k) for k in kinds}
    login = next((f for f in facts.values() if f.get("login")), {})
    out = {}
    for kind, fact in facts.items():
        account = scenario.build_world(kind.variant).accounts.get(kind.account or "")
        role = None if account is None or not fact else _role(fact, account, login, kind, scenario)
        out[kind] = role
    return out


def _role(
    fact: dict[str, Any], account: Any, login: dict[str, Any], kind: UserKind, scenario: Scenario
) -> str:
    if fact.get("login"):
        return "login"
    through = login.get("via", [])
    if account.name in through:
        return "login-transport"
    # A chain's hops counted past the login's own (a proxied login is itself a chain).
    hops = len(fact.get("via", ())) - len(through)
    if hops > 0:
        return "chain" if hops == 1 else "chain-two-hops"
    if not fact["creds"]:
        return "root-no-credential" if account.uid == 0 else "no-credential"
    if account.uid == 0:
        return (
            "root-credential-accepted"
            if kind_su_takes(scenario, kind)
            else ("root-credential-refused")
        )
    if "accepts" not in fact:
        return "credential-scoped-elsewhere"  # a credential for a protocol not served here
    return "own-credential"


class ScenarioRoles:
    """Resolve the world's user roles once for one batch of recipes."""

    def __init__(self, scenario: Scenario) -> None:
        self.scenario = scenario
        self.kinds = user_kinds(scenario)
        self.by_kind = _roles(scenario, self.kinds)

    def block_kinds(
        self, blocks: tuple[tuple[str, bool], ...]
    ) -> list[tuple[str, bool, UserKind | None]]:
        """The kind each ``as_user()`` block (role, with a password) is opened as, or ``None``.

        A host with no accounts (a device) opens every block as its one kind, so what otto
        does with ``as_user()`` there is recorded; a block that names the same row as one
        before it is made once."""
        kinds = self.kinds
        no_accounts = not self.scenario.build_world("base").accounts
        fallback = kinds[0] if no_accounts and len(kinds) == 1 else None
        out, seen = [], set()
        for role, with_password in blocks:
            kind = self.kind_with(role) or fallback
            key = (kind.kind if kind is not None else role, with_password)
            if key not in seen:
                seen.add(key)
                out.append((role, with_password, kind))
        return out

    def role_of(self, kind: UserKind) -> str | None:
        """*kind*'s role (:data:`ROLES`), or ``None`` where the host has no accounts or creds."""
        return self.by_kind.get(kind)

    def kind_with(self, *roles: str) -> UserKind | None:
        """The first kind of user of *scenario* whose role is one of *roles*."""
        return next((k for k, role in self.by_kind.items() if role in roles), None)

    def kinds_with(self, roles: tuple[str, ...]) -> list[UserKind]:
        """Every kind of user of *scenario* whose role is one of *roles*, in order."""
        return [k for k, role in self.by_kind.items() if role in roles]

    def password_for(self, kind: UserKind) -> tuple[str, tuple[tuple[str, str], ...]]:
        """The password a call supplies for *kind*, and how the record names it.

        For a user otto holds no credential for, the world's own password of
        theirs (the call is its only holder); for anyone else, a password of the
        call's own, so the record shows which of the two was typed.
        """
        if self.role_of(kind) in UNCREDENTIALED and kind.account is not None:
            world = self.scenario.build_world(kind.variant)
            own = world.passwords.get((kind.account, "su"))
            if own is not None:
                return own, ((own, f"{kind.account}-supplied"),)
        return SUPPLIED, ((SUPPLIED, "supplied"),)


def _verb_calls(users: ScenarioRoles, verb: str) -> list[Call]:
    kinds = users.kinds
    out = [Call(verb, verb, None, "baseline", "", _verb(verb))]
    out += [Call(f"{verb}-user-{k.kind}", verb, k.kind, "user", "", _verb(verb)) for k in kinds]
    out.append(Call(f"{verb}-sudo", verb, None, "sudo", "", _verb(verb, sudo=True)))
    out.append(
        Call(f"{verb}-terminal-false", verb, None, "terminal", "", _verb(verb, terminal=False))
    )
    out += _as_user_calls(users, verb)
    out += [
        Call(
            f"{verb}-sudo-user-{k.kind}",
            verb,
            k.kind,
            "sudo+user",
            "sudo authenticates the acting user: whose password it asks once a user is named",
            _verb(verb, sudo=True),
        )
        for k in users.kinds_with(SUDO_USER_KINDS)
    ]
    out += [
        Call(
            f"{verb}-user-{k.kind}-terminal-false",
            verb,
            k.kind,
            "user+terminal",
            "a switch of user is typed at a terminal: what a named user gets without one",
            _verb(verb, terminal=False),
        )
        for k in users.kinds_with(NO_TERMINAL_KINDS)
    ]
    out.append(not_made(f"{verb}-expects", verb, EXPECTS_ALONE))
    out.append(
        Call(
            f"{verb}-expects-terminal-false",
            verb,
            None,
            "expects+terminal",
            "an answer is typed at a terminal: what expects does without one",
            _verb(verb, expects=[EXPECTS], terminal=False),
        )
    )
    return out


def _as_user_calls(users: ScenarioRoles, verb: str) -> list[Call]:
    """Inside ``as_user()``: the spec's four blocks, then ``user=`` inside one."""
    out = []
    blocks = (
        ("own-credential", False),
        ("chain", False),
        ("chain", True),
        ("no-credential", True),
    )
    for role, with_password, kind in users.block_kinds(blocks):
        suffix = "-password" if with_password else ""
        if kind is None or kind.account is None:
            out.append(not_made(f"{verb}-in-as-user-{role}{suffix}", verb, KIND_NOT_DECLARED))
            continue
        password, secrets = users.password_for(kind) if with_password else (None, ())
        out.append(
            Call(
                f"{verb}-in-as-user-{kind.kind}{suffix}",
                verb,
                None,
                f"as_user:{kind.kind}{suffix}",
                "",
                _inside_as_user(verb, kind.account, password),
                secrets=secrets,
                setup=True,
                block=kind.kind,
                supplied="as-user-block" if with_password else None,
            )
        )
    block = users.kind_with("chain")
    named = users.kind_with("own-credential")
    if block is not None and named is not None and block.account is not None:
        out.append(
            Call(
                f"{verb}-user-{named.kind}-in-as-user-{block.kind}",
                verb,
                named.kind,
                "user+as_user",
                "a named user and an enclosing as_user(): which one the work is done as",
                _inside_as_user(verb, block.account, None),
                setup=True,
                block=block.kind,
            )
        )
    else:
        out.append(
            not_made(f"{verb}-user-own-credential-in-as-user-chain", verb, KIND_NOT_DECLARED)
        )
    return out


def _handle_calls(users: ScenarioRoles) -> list[Call]:
    out = [
        Call("handle-run", "handle", None, "baseline", "", _handle(None, None, None), setup=True)
    ]
    for kind in users.kinds:
        password, secrets = users.password_for(kind)
        for method in ("switch_user", "as_user"):
            name = method.replace("_", "-")
            out.append(
                Call(
                    f"handle-{name}-{kind.kind}",
                    "handle",
                    kind.kind,
                    method,
                    "",
                    _handle(method, kind.account, None),
                    setup=True,
                    named_by="handle",
                )
            )
            out.append(
                Call(
                    f"handle-{name}-{kind.kind}-password",
                    "handle",
                    kind.kind,
                    f"{method}+password",
                    "a password the call supplies, against the one a credential holds",
                    _handle(method, kind.account, password),
                    secrets=secrets,
                    setup=True,
                    named_by="handle",
                    supplied="handle",
                )
            )
    out.append(
        Call(
            "handle-switch-user-root",
            "handle",
            None,
            "switch_user",
            "",
            _handle("switch_user", None, None),
            setup=True,
            named_by="handle",
            named_account="root",
        )
    )
    out += [
        Call(f"handle-run-{option}", "handle", None, option, "", None)
        for option in ("user", "sudo", "terminal")
    ]
    return out


def _histories(users: ScenarioRoles) -> list[Call]:
    out = []
    for role in ("own-credential", "chain"):
        kind = users.kind_with(role)
        if kind is None:
            out.append(not_made(f"exec-user-{role}-twice", "exec", KIND_NOT_DECLARED))
            continue
        first = f"exec-user-{kind.kind}"
        out.append(
            Call(
                f"{first}-twice",
                "exec",
                kind.kind,
                "history",
                "exec keeps a pooled session per user: the second call reuses what the first left",
                _verb("exec"),
                history=(first,),
            )
        )
    first, then = users.kind_with("own-credential"), users.kind_with("chain")
    if first is not None and then is not None and first.account and then.account:
        out.append(
            Call(
                "handle-already-switched",
                "handle",
                then.kind,
                "history",
                "a switch on a handle already switched: from whom the second one starts",
                _handle_already_switched(first.account, then.account),
                setup=True,
                named_by="handle",
            )
        )
    else:
        out.append(not_made("handle-already-switched", "handle", KIND_NOT_DECLARED))
    return out


def calls(scenario: Scenario) -> list[Call]:
    """``run``, ``exec`` and a named handle, each option alone, the combinations, the histories."""
    out: list[Call] = []
    users = ScenarioRoles(scenario)
    for verb in VERBS:
        out += _verb_calls(users, verb)
    out += _handle_calls(users)
    out += _histories(users)
    return out


def baseline_command(scenario: Scenario) -> str:
    """The command a baseline runs: a device's own on the embedded family, else :data:`COMMAND`."""
    if scenario.family == "embedded":
        from .scenarios_line import DEVICE_BASELINE

        return DEVICE_BASELINE
    return COMMAND
