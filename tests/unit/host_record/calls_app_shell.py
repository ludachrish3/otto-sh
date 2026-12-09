"""Recipes for ``AppShell``, and a container's own histories.

An ``AppShell`` opened on a host and on a named handle, with ``user`` none,
the class default and each kind of user the scenario has, on every family:
whatever otto does with it is the record. Its application is a fact of each
world that can run it (``_world.app_programs``). Beside them, on
containers only, the two calls the shared command recipes cannot make:
``run`` and ``exec`` on the service's declared user with no user named, and
the second history, a container's ``run`` as two users.
"""

import re
from typing import Any

from otto.host.app_shell import AppShell

from ._ledger import HarnessFault
from ._world import APP_PROGRAM, APP_PROGRAM_FACTS
from .calls import Call, reached
from .calls_command import COMMAND, user_kinds
from .scenarios import Scenario, UserKind
from .scenarios_container import NAMED

APP_COMMAND = next(iter(APP_PROGRAM_FACTS.commands))
"""A line the application answers, read from the world fact."""

FAMILY = "container"

FIRST_RUN = "run-user-named"
"""The shared command recipes' ``run`` as the named user: the history's first call."""


class Calc(AppShell):
    """The scenarios' application."""

    launch = APP_PROGRAM
    prompt = re.escape(APP_PROGRAM_FACTS.prompt) + r"\Z"
    quit_cmd = APP_PROGRAM_FACTS.quit or AppShell.quit_cmd


class CalcAsNamed(Calc):
    """The application with a class default user: the container's named user."""

    user = NAMED


def class_default(scenario: Scenario) -> type[Calc]:
    """The application with a class default user this scenario's base host has.

    The first kind of user with an account that needs no variant of its own;
    on a container, its named user (:class:`CalcAsNamed`).
    """
    kind = next((k for k in user_kinds(scenario) if k.variant == "base"), None)
    if kind is None:
        raise HarnessFault(f"{scenario.id}: no kind of user on its base host for a class default")
    if kind.account == NAMED:
        return CalcAsNamed
    return type("CalcAsDefault", (Calc,), {"user": kind.account})


def _on_host(cls: type[Calc], user: str | None):
    async def call(host: Any, scenario: Scenario, kind: UserKind | None) -> object:
        async with cls(host, user=user) as app:
            return await app.cmd(APP_COMMAND)

    return call


def _on_handle(cls: type[Calc], user: str | None):
    async def call(host: Any, scenario: Scenario, kind: UserKind | None) -> object:
        async with host.open_session("aux") as session:
            with reached():
                async with cls(session, user=user) as app:
                    return await app.cmd(APP_COMMAND)

    return call


def _app_calls(scenario: Scenario) -> list[Call]:
    out = []
    default = class_default(scenario)
    for where, make, setup in (("host", _on_host, False), ("handle", _on_handle, True)):
        out.append(
            Call(
                f"app-shell-{where}",
                "app_shell",
                None,
                "on a handle" if where == "handle" else "baseline",
                "",
                make(Calc, None),
                setup=setup,
            )
        )
        out.append(
            Call(
                f"app-shell-{where}-class-default",
                "app_shell",
                None,
                "on a handle+AppShell.user" if where == "handle" else "AppShell.user",
                "",
                make(default, None),
                setup=setup,
                named_by="app-shell-class",
                named_account=default.user,
            )
        )
        out += [
            Call(
                f"app-shell-{where}-user-{k.kind}",
                "app_shell",
                k.kind,
                "on a handle+user" if where == "handle" else "user",
                "",
                make(Calc, k.account),
                setup=setup,
            )
            for k in user_kinds(scenario)
        ]
    return out


def _verb(verb: str, *, named: bool):
    async def call(host: Any, scenario: Scenario, kind: UserKind | None) -> object:
        if named and kind is not None:
            return await getattr(host, verb)(COMMAND, user=kind.account)
        return await getattr(host, verb)(COMMAND)

    return call


def _container_calls(scenario: Scenario) -> list[Call]:
    out = [
        Call(
            f"{verb}-declared-default",
            verb,
            "declared",
            "declared user",
            "the service's declared user, with no user named: the -u otto chooses itself",
            _verb(verb, named=False),
            named_by="declared",
        )
        for verb in ("run", "exec")
    ]
    out.append(
        Call(
            "run-declared-after-named",
            "run",
            "declared",
            "history",
            "run keeps a channel per user: a second user's run beside the first one's",
            _verb("run", named=True),
            history=(FIRST_RUN,),
        )
    )
    return out


def calls(scenario: Scenario) -> list[Call]:
    """``AppShell`` on a host and on a handle on every family; the container's own calls."""
    out = _app_calls(scenario)
    if scenario.family == FAMILY:
        out += _container_calls(scenario)
    return out
