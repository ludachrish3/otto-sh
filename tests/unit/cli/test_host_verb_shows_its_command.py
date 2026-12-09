"""``otto host <id> exec`` shows the command the user typed, in a run whose commands are quiet.

Host command I/O is ``QUIET`` by default (#1871), and a host verb's command
output reaches the console only by streaming as it runs (the leaf render
prints nothing for a ``CommandResult``). A verb that runs the user's own
command therefore sets ``NORMAL`` on the call, so ``otto host router1 exec
"uname -a"`` still prints what ``uname`` said. Driven through the real
dispatch seam the CLI composes.
"""

from typing import Annotated

import typer

from otto.cli.expose import HostGroup
from otto.logger.mode import LogMode
from otto.utils import Exclude, cli_exposed
from tests._fixtures.dispatch import DispatchRunner


def _entry(cls: type) -> object:
    from otto.host.os_profile import HostClassEntry
    from otto.host.specs import UnixHostSpec

    return HostClassEntry(cls, UnixHostSpec)  # type: ignore[arg-type] — a double, not a RemoteHost


class _Host:
    id = "h1"

    def __init__(self) -> None:
        self.modes: list[LogMode | None] = []

    @cli_exposed
    async def exec(self, cmd: str, log: Annotated[LogMode | None, Exclude] = None) -> None:
        self.modes.append(log)

    @cli_exposed
    async def probe(self) -> None:
        """A verb that takes no ``log`` is given none."""

    async def close(self) -> None:
        pass


def _app(monkeypatch, host: _Host) -> typer.Typer:
    import otto.host.os_profile as op

    monkeypatch.setattr(op, "HOST_CLASSES", {"h": _entry(_Host)})
    monkeypatch.setattr("otto.cli.expose.host_class_for_id", lambda hid: _Host)
    app = typer.Typer(name="host", cls=HostGroup)

    @app.callback(invoke_without_command=True)
    def main(ctx: typer.Context, host_id: str = typer.Argument("")):
        if ctx.resilient_parsing:
            return
        ctx.obj = host

    return app


def test_the_users_command_is_run_with_its_output_shown(monkeypatch):
    host = _Host()
    r = DispatchRunner().invoke(_app(monkeypatch, host), ["h1", "exec", "uname -a"])
    assert r.exit_code == 0, r.output
    assert host.modes == [LogMode.NORMAL]


def test_a_verb_without_a_log_parameter_is_not_given_one(monkeypatch):
    host = _Host()
    r = DispatchRunner().invoke(_app(monkeypatch, host), ["h1", "probe"])
    assert r.exit_code == 0, r.output
