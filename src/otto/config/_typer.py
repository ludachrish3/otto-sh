"""The one place otto reaches into Typer's private internals.

Typer vendors click as ``typer._click`` and keeps its completion machinery in
underscore modules. Upstream treats all of them as private: "nothing in the
module ``typer/_click`` ... should be used directly by users and all of it is
subject to change in the near future", and a change there is "not considered
to be 'breaking'" (fastapi/typer#1831). Typer 0.29 proved it by deleting
``typer._click.types`` and ``typer._types``, which crashed every otto command
at import.

So every private name otto needs is imported HERE and nowhere else; the
ast-grep rule ``typer-internals-through-adapter`` refuses, anywhere else in
``src/``, ``tests/`` or ``scripts/``, a ``typer._*`` import, an underscore
name of any typer module (imported, as an attribute, or through
``getattr``), and a ``"typer._..."`` module path in a string. A Typer release
that moves one of these names then breaks this one file, and the import
error names it. Each name below says why no public spelling serves and
whether upstream has been asked for one; drop it when Typer publishes one.
A test- or script-only name lives in the twin,
``tests/_fixtures/typer_internals.py``.

What otto may use directly is Typer's public surface: ``typer``,
``typer.core`` (``TyperGroup``, ``TyperCommand``, ``TyperOption``,
``TyperArgument``), ``typer.models``, ``typer.testing``, and the
non-underscore converters of ``typer.main`` (``get_command``, ``get_group``,
``get_command_name``, ``get_install_completion_arguments``,
``solve_typer_info_help``, ``solve_typer_info_defaults``). The ``typer.main``
converters are undocumented but carry no underscore, so the rule leaves them
alone.

Known reaches no static rule sees, each kept on purpose:

* :mod:`otto.lifecycle` swaps ``visible_prompt_func`` in the module that
  defined the prompt it is handed (``prompt.__module__``), which for
  ``typer.prompt`` is the vendored ``termui``. lifecycle sits below
  otto.config, so it cannot import this module; it names no Typer module.
* This module replaces the vendored ``Command.get_help_option_names`` with
  :func:`_declared_help_option_names` when it is imported: the same names,
  in their declared order rather than a set's. Every invocation imports
  this module before any command is built (the root group is a
  :class:`QuietCompletionGroup`). The patch is process-wide: every click
  command in the process, otto's or a plugin's, lists its help names in
  declared order once this module is imported.
* ``otto._shim_complete`` mirrors the vendored parser without importing it;
  the differential test (``tests/unit/shim/test_differential.py``) holds the
  two together.

Importing this module imports nothing Typer has not already loaded,
``typing_extensions`` (for ``override``) aside: ``import typer`` loads every
Typer module named below. The root ``otto`` group is
built on :class:`QuietCompletionGroup`, so every invocation imports it.
"""

import contextlib
import dataclasses
import inspect
import io
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

import typer

# Click's command, context and parameter base classes. Typer exposes its own
# subclasses (``typer.core``), but ``TyperCommand.context_class`` is the
# vendored base ``Context``, and ``typer.Context`` is a subclass no command
# instantiates; an annotation that must accept what Typer really hands over
# names the base. ``ParameterSource`` is the record of where each parameter's
# value came from (command line, environment, default, prompt), which says
# whether a flag was given; Typer re-exports no spelling of it. No upstream
# request yet (#1118).
from typer._click.core import Command, Context, Parameter, ParameterSource

# Usage errors otto raises or catches itself. Typer re-exports only
# ``BadParameter``, ``Exit``, ``Abort`` and, since fastapi/typer#1942,
# ``TyperException``, the base of every click exception (not of ``Exit`` or
# ``Abort``, which subclass ``RuntimeError``); discussion fastapi/typer#1832 asks
# for the subclasses, and upstream asks for one discussion per use case.
from typer._click.exceptions import NoSuchOption, UsageError

# The running command's context, for code that is not handed one (a leaf whose
# signature is the user's). Typer has no public accessor; ``typer.main`` binds
# the name only as an incidental import of its own, not as an export. No
# upstream request yet (#1118).
from typer._click.globals import get_current_context

# The completion-class registry, which otto wraps so a completer's own output
# never reaches the shell. Typer registers its classes here and publishes no
# way to look one up or replace it. No upstream request yet (#1118).
from typer._click.shell_completion import (
    ShellComplete,
    add_completion_class,
    get_completion_class,
)

# Typer's registration of its completion classes, which it runs only while it
# builds a command's completion parameters. ``completion_words`` reads a TAB's
# words before any command is built, so it registers them itself. No upstream
# request yet (#1118).
from typer._completion_classes import completion_init

# The shells Typer completes for, one completion class each. ``typer.completion``
# binds the name only as an incidental import of its own, not as an export. No
# upstream request yet (#1118).
from typer._completion_shared import Shells
from typer.core import TyperGroup, TyperOption
from typing_extensions import override

__all__ = [
    "OWN_PARAMS_ATTR",
    "Carrier",
    "Command",
    "Context",
    "NoSuchOption",
    "Parameter",
    "ParameterSource",
    "QuietCompletionGroup",
    "ShellComplete",
    "Shells",
    "TabWords",
    "UsageError",
    "add_completion_class",
    "autocompletion_of",
    "built_spellings",
    "carrier",
    "completion_words",
    "context_param_name",
    "get_completion_class",
    "get_current_context",
    "given_names",
    "own_params",
    "pending_subcommand_args",
]


def given_names(ctx: Context | None, names: Iterable[str]) -> frozenset[str]:
    """Return the members of *names* whose value the parser did not take from the default.

    A flag typed on the command line, read from its environment variable or
    prompted for is given, even when it equals the default; a flag nobody
    supplied is not. With no parser context (*ctx* is ``None``: a library call)
    every name is given, and so is a name the parser has no record of. The
    record is the parser's own ``ParameterSource``, so this never compares a
    value with its default.
    """
    if ctx is None:
        return frozenset(names)
    return frozenset(
        name for name in names if ctx.get_parameter_source(name) is not ParameterSource.DEFAULT
    )


@dataclasses.dataclass(frozen=True)
class Carrier:
    """Typer's own parameters for a signature, and Typer's conversion of their values."""

    params: "tuple[Parameter, ...]"
    """The click parameters Typer builds for the signature, without the help option."""
    convert: "Callable[[Mapping[str, Any]], dict[str, Any]]"
    """Values the parser produced in, keyed by parameter name; exactly those names out."""


def carrier(params: "Sequence[inspect.Parameter]") -> Carrier:
    """Build Typer's parameters and value conversion for the signature *params*.

    *params* goes through Typer itself: a throwaway function carrying them as
    its ``__signature__`` and ``__annotations__`` is turned into a command by
    ``typer.main.get_command``, which yields the click parameters (each one's
    type parses its word: an ``Enum``, a ``Path``) and the wrapper Typer calls
    a function through. ``convert`` hands that wrapper values the parser
    produced and returns what the function would have received for them: a
    collection in the shape Typer gives a function (a ``list`` for a repeated
    option).

    Typer's wrapper keeps one dictionary across calls and passes every
    parameter, so ``convert`` returns only the names it was handed, and never
    a value an earlier call left there. A name the signature lacks is a
    caller's error (Typer's wrapper asserts on it).
    """

    def _carried(**values: Any) -> "dict[str, Any]":
        return dict(values)

    # Typer reads the signature, and the hints through get_type_hints.
    _carried.__signature__ = inspect.Signature(list(params))  # ty: ignore[missing-attribute]
    _carried.__annotations__ = {
        p.name: p.annotation for p in params if p.annotation is not inspect.Parameter.empty
    }
    sub = typer.Typer(add_completion=False)
    sub.command()(_carried)
    command = typer.main.get_command(sub)
    call = command.callback
    assert call is not None  # noqa: S101 — Typer builds a callback for a command's function

    def convert(values: "Mapping[str, Any]") -> "dict[str, Any]":
        received = call(**values)
        return {name: received[name] for name in values}

    return Carrier(params=tuple(command.params), convert=convert)


OWN_PARAMS_ATTR = "otto_own_params"
"""The attribute a wrapped ``get_params`` carries: the command's own, unwrapped ``get_params``."""


def own_params(cmd: Any, ctx: Any) -> "list[Parameter]":
    """Return *cmd*'s parameters for *ctx* with nothing attached: what its own ``get_params`` says.

    The help option included. A command whose ``get_params`` was wrapped to
    add parameters for one invocation keeps its own on the wrapper as
    :data:`OWN_PARAMS_ATTR`; a command never wrapped answers its
    ``get_params``. The one reading of a command's own parameters, for the
    CLI and for the completion cache's walk alike.
    """
    get_params = cmd.get_params
    return getattr(get_params, OWN_PARAMS_ATTR, get_params)(ctx)


def context_param_name(callback: object) -> str | None:
    """Return the name of the parameter Typer passes the click context to, or ``None``.

    Typer's own rule (``typer.main.get_params_from_function``, the reading
    it builds a command from): a parameter whose annotation is a click
    ``Context`` (``typer.Context``) is left out of the command's parameters,
    so it has no flag and no entry among them, and the last such parameter
    is the one handed the live context (``_get_params_name_from_function``
    keeps the last), so its name is the answer. A callback is read through
    ``__wrapped__``; one with no such parameter, or whose signature cannot
    be read, answers ``None``. The one
    reach into Typer for this, for the shared flag merge's reserved names.
    """
    if not callable(callback):
        return None
    try:
        declared = typer.main.get_params_from_function(callback)
    except (TypeError, ValueError, NameError):
        return None
    # The last such parameter, as Typer keeps it: with two, the context goes
    # to the second, and the first is left out of the command all the same.
    found = None
    for name, param in declared.items():
        annotation = param.annotation
        if isinstance(annotation, type) and issubclass(annotation, Context):
            found = name
    return found


def attached_position(cmd: Any, ctx: Any, own: "Sequence[Parameter]") -> int:
    """Return where parameters attached to *cmd* for one invocation go in its own list *own*.

    Right after the last parameter its function declares (a name in the
    callback's signature), so every parameter Typer or click appends after
    the function's own, the help option among them, stays after the attached
    ones: they keep the place they had when they were the function's own. A
    callback whose signature cannot be read has them placed before the help
    option. The one placement, for the CLI's attached flags
    (``otto.cli.invoke.attach_params``) and the completion cache's tree,
    whose node records it for the bash TAB.
    """
    try:
        declared = set(inspect.signature(cmd.callback).parameters)
    except (TypeError, ValueError):
        help_option = cmd.get_help_option(ctx)
        return next((i for i, param in enumerate(own) if param is help_option), len(own))
    return max((i + 1 for i, param in enumerate(own) if param.name in declared), default=0)


def built_spellings(param: Parameter) -> "list[str]":
    """Return the words that select the built option *param*; an argument has none.

    The one reading of a built parameter's spellings, its secondary ones
    (``--no-<name>``) included, in the order the option declared them, the
    help option's too (:func:`_declared_help_option_names`). An option is a
    ``TyperOption``, the class Typer builds every option as; anything else
    (a ``TyperArgument``) is selected by position and has no spelling.
    """
    if not isinstance(param, TyperOption):
        return []
    return [*param.opts, *param.secondary_opts]


def _declared_help_option_names(self: Command, ctx: Context) -> "list[str]":
    """Return the context's help names no parameter of *self* claims, in their declared order.

    Replaces the vendored ``Command.get_help_option_names``, which returns the
    same names out of a ``set``: in the process's hash order. The help option
    is built from them, so ``-h``/``--help`` reached a TAB, and every
    completion record serialised from the tree, in an order that changed
    from one process to the next on identical inputs. The names are the
    same; only their order is fixed, to the one ``help_option_names``
    declares.
    """
    claimed = {word for param in self.params for word in (*param.opts, *param.secondary_opts)}
    return [name for name in dict.fromkeys(ctx.help_option_names) if name not in claimed]


Command.get_help_option_names = _declared_help_option_names


def autocompletion_of(param: Parameter) -> Any | None:
    """Return the ``autocompletion=`` callable behind *param*, or ``None`` when it has none.

    Typer keeps it in the private ``_custom_shell_complete`` attribute, wrapped
    twice: an ``autocompletion=`` function becomes a closure over a variable
    named ``autocompletion`` (itself possibly a ``functools.wraps`` wrapper).
    A raw ``shell_complete=`` callable is returned as it is.
    """
    compat = getattr(param, "_custom_shell_complete", None)
    if compat is None:
        return None
    code = getattr(compat, "__code__", None)
    if code is None:  # a raw shell_complete= callable need not be a function
        return compat
    for name, cell in zip(code.co_freevars, compat.__closure__ or (), strict=False):
        if name == "autocompletion":
            wrapper = cell.cell_contents
            return getattr(wrapper, "__wrapped__", wrapper)
    return compat


def pending_subcommand_args(ctx: Any) -> list[str]:
    """Return the tokens a group's parse left for dispatch: the subcommand's name, then its args.

    Typer's group parse splits them between the private ``_protected_args``
    (the name) and ``args``, and ``invoke`` clears both, so a reader that runs
    later needs them saved. Typer has no public accessor. No upstream request
    yet (#1118).
    """
    return [*ctx._protected_args, *ctx.args]  # noqa: SLF001 — the one reader of Typer's split


@dataclasses.dataclass(frozen=True)
class TabWords:
    """The words of one TAB, as its shell's completion class reads them."""

    args: list[str]
    """The words before the one being completed, the program name excluded."""

    incomplete: str
    """The word being completed, as typed so far."""


def completion_words(instruction: str) -> "TabWords | None":
    """Return the words of the TAB the completion *instruction* asks for.

    *instruction* is the completion variable's value (``complete_zsh``, Typer's
    ``<action>_<shell>`` order); each shell sends its words differently, and
    its own completion class reads them (``ShellComplete.get_completion_args``),
    so no shell's spelling is restated here. ``None`` for an instruction that
    is not a TAB (``source_bash``) or a shell no class serves. Typer publishes
    no way to look a class up, and registers its classes only once it builds a
    command, so they are registered here when absent. No upstream request yet
    (#1118).
    """
    action, _, shell = instruction.partition("_")
    if action != "complete":
        return None
    if get_completion_class(shell) is None:
        completion_init()  # what Typer registers once it builds a command, idempotent
    completer = get_completion_class(shell)
    if completer is None:
        return None
    # Reading the words touches no command: the class is built with none.
    args, incomplete = completer(None, {}, "", "").get_completion_args()  # ty: ignore[invalid-argument-type]
    return TabWords(list(args), incomplete)


class _QuietCompletion(ShellComplete):
    """The mixin put before a shell's completion class: its completers print to nowhere."""

    @override
    def complete(self) -> str:
        with contextlib.redirect_stdout(io.StringIO()):
            return super().complete()


class QuietCompletionGroup(TyperGroup):
    """A Typer group whose completers' own output never reaches the shell.

    The completers run user code (a plugin's ``autocompletion=``, the import of
    a lazily loaded command module), and Typer echoes ``comp.complete()`` into
    the stdout the shell reads. Before Typer completes, the completion class of
    every shell it serves is replaced in click's registry by one that runs the
    completers with a discarded stdout and returns the words, so only the words
    reach the shell. Every shell, so this never re-derives which one was asked.

    The hook is click's private ``_main_shell_completion``, which Typer calls on
    every invocation before parsing: Typer publishes no way to look up or
    replace a completion class. No upstream request yet (#1118).
    """

    @override
    def _main_shell_completion(
        self, ctx_args: Any, prog_name: str, complete_var: str | None = None
    ) -> None:
        for shell in Shells:
            completer = get_completion_class(shell.value)
            if completer is not None and not issubclass(completer, _QuietCompletion):
                # The class is only known here; ty cannot order a base held in a variable.
                quiet = type(completer.__name__, (_QuietCompletion, completer), {})  # ty: ignore[unsupported-dynamic-base]
                add_completion_class(quiet, shell.value)
        super()._main_shell_completion(ctx_args, prog_name, complete_var)
