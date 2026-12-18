"""Recipes for ``login``: the baseline, ``--user`` per kind, and ``login`` inside ``as_user()``.

``login`` bridges the person's terminal to a shell. In every recipe the
person types the baseline command once, reads its answer and ends input, so
the record shows as whom the shell they were handed ran it. Every kind of host gets the
recipes, whatever otto does with them: a host with no interactive session records
its refusal.
"""

from typing import Any

from .calls import KIND_NOT_DECLARED, Call, not_made, reached
from .calls_command import ScenarioRoles, baseline_command
from .double_login import AT_PROMPT, Key, current_terminal, keyboard
from .scenarios import Scenario, UserKind

LOGOUT_PROMPT = "login: "
"""What a console's getty prints once the session's shell has exited (``double_telnet``'s
login prompt ends so, as agetty's does)."""


AS_USER_BLOCKS = ("own-credential", "chain")
"""The kinds an enclosing ``as_user()`` is opened as: a connection of their own, and a switch."""


def seen(*commands: str) -> Any:
    """What the screen showed after each of *commands*, as the core's :class:`~._outcome.Typed`.

    Every time a command was typed, in order (a line typed again is checked
    again). ``None`` when ``login`` returned without bridging a terminal at all.
    The screen is handed over as read: ``_outcome.typed_answer`` does the one
    line-end fold and strips the prompts.
    """
    from ._outcome import Typed, TypedLine

    terminal = current_terminal()
    if not terminal.started:
        return None  # login returned without a bridge (a dry run): nothing was typed
    lines = tuple(
        TypedLine(command=line, output=shown)
        for line, shown in terminal.answers
        if line in commands
    )
    missing = [c for c in commands if c not in {t.command for t in lines}]
    if missing:
        raise terminal.ledger.fault("terminal", f"{missing[0]!r} was never typed")
    return Typed(lines=lines)


def _login_recipe(*, named: bool) -> Any:
    async def call(host: Any, scenario: Scenario, kind: UserKind | None) -> object:
        command = baseline_command(scenario)
        user = kind.account if named and kind is not None else None
        with keyboard(Key(command, after=AT_PROMPT), end_after=AT_PROMPT):
            await host.login(user=user)
        return seen(command)

    return call


MOST_EXITS = 4
"""A person types ``exit`` at most this many times; a session still open after is a fault."""


def _ends_at_getty(scenario: Scenario) -> bool:
    """Whether the scenario's line is a console's getty: a world fact, not the host's."""
    return any(line.kind == "getty" for line in scenario.build_world("base").lines.values())


def _then_exit() -> Any:
    async def call(host: Any, scenario: Scenario, kind: UserKind | None) -> object:
        command = baseline_command(scenario)
        # `exit` at each shell's prompt, again each time an outer one shows, until the
        # session ends.
        # ssh and telnet: the remote then closes it, so input never ends.
        # A console: the shell exits to getty's prompt; the person then ends input.
        end_after = LOGOUT_PROMPT if _ends_at_getty(scenario) else None
        leave = Key("exit", after=AT_PROMPT, again=AT_PROMPT, most=MOST_EXITS)
        with keyboard(Key(command, after=AT_PROMPT), leave, end_after=end_after):
            await host.login()
        return seen(command, "exit")

    return call


def _inside_as_user(account: str) -> Any:
    async def call(host: Any, scenario: Scenario, kind: UserKind | None) -> object:
        command = baseline_command(scenario)
        async with host.as_user(user=account):
            with (
                reached(),
                keyboard(Key(command, after=AT_PROMPT), end_after=AT_PROMPT),
            ):
                await host.login()
        return seen(command)

    return call


def calls(scenario: Scenario) -> list[Call]:
    """``login`` as the login, ``--user`` per kind, and ``login`` inside ``as_user()``."""
    kinds = [k for k in scenario.kinds if k.account is not None]
    out = [Call("login", "login", None, "baseline", "", _login_recipe(named=False))]
    out.append(
        Call(
            "login-exit",
            "login",
            None,
            "exit",
            "how most people leave a session: exit typed in it, then the end of input",
            _then_exit(),
        )
    )
    out += [
        Call(f"login-user-{k.kind}", "login", k.kind, "user", "", _login_recipe(named=True))
        for k in kinds
    ]
    for role, _password, kind in ScenarioRoles(scenario).block_kinds(
        tuple((b, False) for b in AS_USER_BLOCKS)
    ):
        if kind is None or kind.account is None:
            out.append(not_made(f"login-in-as-user-{role}", "login", KIND_NOT_DECLARED))
            continue
        out.append(
            Call(
                f"login-in-as-user-{kind.kind}",
                "login",
                None,
                f"as_user:{kind.kind}",
                "",
                _inside_as_user(kind.account),
                setup=True,
                block=kind.kind,
            )
        )
    return out
