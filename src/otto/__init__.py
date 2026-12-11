"""otto — asyncio test orchestrator for embedded and networked lab systems.

Public names are exported lazily (PEP 562): a bare ``import otto`` pulls almost
nothing, and each name below resolves its source module on first attribute
access. This keeps programmatic/library use cheap — the CLI/Typer and lab graph
load only when the relevant API is actually used. ``from otto import options``
then ``@options`` on an Options class still works (a thin wrapper around
``pydantic.dataclasses.dataclass``; see ``otto.params.options``).

The console script does not defeat this either: ``[project.scripts]`` points at
``otto._shim:main`` (not at ``otto:app``), which answers ``otto --version`` off
``otto.version`` alone and imports ``otto.cli`` only for argv that needs it.
"""

import logging as _logging
from typing import TYPE_CHECKING

# Library-citizen default: attach a NullHandler to the 'otto' logger so a bare
# `import otto` is silent unless the application configures handlers. Lives
# here (not otto.logger) so it fires on ANY import of the otto package, not
# only on `import otto.logger` / access to a lazy export that pulls it in.
# stdlib-only; idempotent (safe under repeated import / reload).
_otto_logger = _logging.getLogger("otto")
if not any(isinstance(h, _logging.NullHandler) for h in _otto_logger.handlers):
    _otto_logger.addHandler(_logging.NullHandler())

if TYPE_CHECKING:
    from otto.cli import app
    from otto.cli.registry import cli_command, register_cli_command
    from otto.fan_out import gather
    from otto.host.app_shell import AppShell
    from otto.host.login_proxy import Cred, register_login_proxy
    from otto.host.parsing import Parsed
    from otto.host.session_setup import SetupContext, register_session_setup
    from otto.params import EVERY_VERB, get_options, options, register_options, use_options
    from otto.project.actions import ProjectActions, register_project_actions
    from otto.project.state import InstallState
    from otto.result import CommandResult, Result, Results, ShellResult
    from otto.suite.run import RunOptions, run_tests
    from otto.utils import Status

    from .context import OttoContext, get_context, open_context, try_get_context
    from .fleet import all_hosts, all_remote_hosts, get_host, get_lab, run_on_all_hosts
    from .labs.loader import load_lab

__all__ = [
    "EVERY_VERB",
    "AppShell",
    "CommandResult",
    "Cred",
    "InstallState",
    "OttoContext",
    "Parsed",
    "ProjectActions",
    "Result",
    "Results",
    "RunOptions",
    "SetupContext",
    "ShellResult",
    "Status",
    "all_hosts",
    "all_remote_hosts",
    "app",
    "cli_command",
    "gather",
    "get_context",
    "get_host",
    "get_lab",
    "get_options",
    "load_lab",
    "open_context",
    "options",
    "register_cli_command",
    "register_login_proxy",
    "register_options",
    "register_project_actions",
    "register_session_setup",
    "run_on_all_hosts",
    "run_tests",
    "try_get_context",
    "use_options",
]

# name -> (source module, attribute) resolved on first access by __getattr__.
_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "EVERY_VERB": ("otto.params", "EVERY_VERB"),
    "options": ("otto.params", "options"),
    "register_options": ("otto.params", "register_options"),
    "get_options": ("otto.params", "get_options"),
    "use_options": ("otto.params", "use_options"),
    "app": ("otto.cli", "app"),
    "all_hosts": ("otto.fleet", "all_hosts"),
    "all_remote_hosts": ("otto.fleet", "all_remote_hosts"),
    "get_host": ("otto.fleet", "get_host"),
    "get_lab": ("otto.fleet", "get_lab"),
    "load_lab": ("otto.labs.loader", "load_lab"),
    "run_on_all_hosts": ("otto.fleet", "run_on_all_hosts"),
    "gather": ("otto.fan_out", "gather"),
    "OttoContext": ("otto.context", "OttoContext"),
    "get_context": ("otto.context", "get_context"),
    "open_context": ("otto.context", "open_context"),
    "try_get_context": ("otto.context", "try_get_context"),
    "Result": ("otto.result", "Result"),
    "CommandResult": ("otto.result", "CommandResult"),
    "Results": ("otto.result", "Results"),
    "register_cli_command": ("otto.cli.registry", "register_cli_command"),
    "cli_command": ("otto.cli.registry", "cli_command"),
    "Cred": ("otto.host.login_proxy", "Cred"),
    "register_login_proxy": ("otto.host.login_proxy", "register_login_proxy"),
    "SetupContext": ("otto.host.session_setup", "SetupContext"),
    "register_session_setup": ("otto.host.session_setup", "register_session_setup"),
    "AppShell": ("otto.host.app_shell", "AppShell"),
    "Parsed": ("otto.host.parsing", "Parsed"),
    "ProjectActions": ("otto.project.actions", "ProjectActions"),
    "register_project_actions": ("otto.project.actions", "register_project_actions"),
    "InstallState": ("otto.project.state", "InstallState"),
    "ShellResult": ("otto.result", "ShellResult"),
    "run_tests": ("otto.suite.run", "run_tests"),
    "RunOptions": ("otto.suite.run", "RunOptions"),
    "Status": ("otto.utils", "Status"),
}


def __getattr__(name: str) -> object:
    """PEP 562 lazy resolver for otto's public exports."""
    import importlib

    if name in _LAZY_EXPORTS:
        module_name, attr = _LAZY_EXPORTS[name]
        return getattr(importlib.import_module(module_name), attr)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    """Include the lazy exports in dir()/tab-completion; the module dict holds none of them."""
    return sorted(set(globals()) | set(_LAZY_EXPORTS))
