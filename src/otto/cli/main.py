"""Top-level ``otto`` CLI: callback, subcommand dispatch, and eager option handlers."""

import contextlib
import dataclasses
import importlib
import os
import sys
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    NamedTuple,
    # override,     only available in Python >= 3.12
)

import typer
from typing_extensions import override

from ..config._typer import (
    NoSuchOption,
    ParameterSource,
    QuietCompletionGroup,
    built_spellings,
    pending_subcommand_args,
)
from ..config.env import (
    DEFAULT_LOG_RETENTION_DAYS,
    FIELD_PRODUCT_ENV_VAR,
    LAB_ENV_VAR,
    LOG_DAYS_ENV_VAR,
    LOG_LVL_ENV_VAR,
    LOG_RICH_ENV_VAR,
    OTTOPATH_ENV_VAR,
    XDIR_ENV_VAR,
)
from ..logger.levels import LEVEL_NAMES
from ..version import get_version
from .completers import completion_source

if TYPE_CHECKING:
    from collections.abc import Generator

    import rich.table
    from rich.panel import Panel

    from ..config.cache_sections import CliCollectors
    from ..config.project import Project
    from ..declared import BootstrapResult
    from ..instruction_catalog import InstructionAdmission
    from .registry import CommandSpec

# TODO: Should rich help menus be optional?
# Uncomment the line below to remove rich help menu formatting globally
# typer.core.HAS_RICH = False  # noqa: ERA001 — intentional documented escape-hatch example

_resilient_judging: bool | None = None
"""How a resilient resolution judges a group's entries this invocation: ``None`` not at all.

:func:`entry` sets it once its bootstrap has run, to whether the invocation
answers a TAB (the *quiet* of :func:`_judge_group_entries`), and clears it
however the invocation ends. A resilient resolution (a TAB's parse, the
completion-cache rebuild's walk) judges only then: with no bootstrap there is
no published result to judge against, and finding that out would import the
catalog on a path (``--help``'s resolution, the completion fast path) that
imports nothing for the judgement.
"""


def _set_resilient_judging(quiet: bool | None) -> None:
    """Set :data:`_resilient_judging` (``None`` stops the judging)."""
    global _resilient_judging  # noqa: PLW0603 — the invocation's one switch, set and cleared by entry()
    _resilient_judging = quiet


_root_log_level: str | None = None
"""The ``--log-level`` value the root callback resolved, or None before it ran.

Read by :func:`print_traceback_if_debug` to decide whether a demoted traceback
is wanted. Set from the callback because by the time the frame runs, the Typer
context that carried ``RootOptions`` is gone.

Deliberately the value the operator TYPED, not a level read back off a logger.
The callback does now put otto's verbose floor on root (spec 2026-08-30 §3.1),
so root's level is readable here — but it is process state anything can move
(``otto.logger.install`` in an embedding process, a suite, pytest's
``log_cli``), and "did the operator ask for debug?" is a question about this
invocation rather than about the handler stack it happens to have.
"""

DESCRIPTION = f"""
O.T.T.O. (Our Trusty Testing Orchestrator)

To work on a project, add its project root to {OTTOPATH_ENV_VAR}: a list of
project roots separated by the OS path separator (`:` on Linux/macOS, `;` on
Windows), like PATH.

"""


def version_callback(version: bool) -> None:
    r"""Print the otto version string and exit when ``--version`` is passed.

    Builtin ``print``, deliberately, NOT rich's. Two reasons, both observable:

    - ``otto._shim`` answers a bare ``otto --version`` without importing the
      CLI at all (importing rich there would pay back the ~2400 syscalls the
      shim exists to skip), so it must print plainly. If this callback used
      rich the SAME BINARY would disagree with itself on a TTY: ``otto
      --version`` plain, ``otto --version extra`` — which Typer's eager
      callback answers here — highlighted.
    - rich's ``ReprHighlighter`` colourises the numbers in a version string on
      a TTY (``otto version: \x1b[1;36m0.9\x1b[0m.\x1b[1;36m0\x1b[0m``) and
      would read ``[...]`` in a local/dev version as console markup. Neither
      is wanted for a machine-readable one-liner.

    A pipe hides all of this — rich auto-disables colour when stdout is not a
    tty — so ``tests/unit/test_shim.py`` pins it under a pty.
    """
    if version:
        print(f"otto version: {get_version()}")  # noqa: T201 — see docstring
        raise typer.Exit


def lab_listing_table() -> "rich.table.Table":
    """Return the labs each project applies to: one panel per project, side by side.

    The listing ``otto lab list`` prints. Fails
    (exit 1) when no project is discovered.
    """
    from rich.table import Table

    # The composition root: importing it installs the initiator that composes
    # the projects this reads (spec 2026-10-11 placement-and-phases §3.12).
    from .. import bootstrap

    del bootstrap
    from ..declared import get_projects
    from .invoke import fail_without_projects

    projects = get_projects()
    fail_without_projects(projects)
    panels = _lab_panels(projects)
    table = Table(show_header=False, show_footer=False, box=None, expand=True, padding=(0, 1, 1, 1))
    for _ in panels:
        table.add_column(ratio=1)
    table.add_row(*panels)
    return table


def _lab_panels(projects: "list[Project]") -> "list[Panel]":
    """Each project's lab panel, formatted from the one listing and filtered by its scope.

    The listing (:func:`~otto.labs.sources.lab_listing`) is ``otto lab
    list``'s and the ``otto init`` doctor's alike. Its report is the
    one dispatch decides availability with, over a deferred inventory view
    (nothing is built unless a source uses it), with each source built in
    its own project's profiles. When the sources cannot be built or a status
    call fails outside a source's declared scope, each project's panel shows
    its own report, as before.
    """
    from ..inventory.config import deferred_inventory_view
    from ..labs.sources import lab_listing

    listing = lab_listing(projects=projects, view=deferred_inventory_view(projects=projects))
    report = listing.report
    # Every lab the listing knows, unavailable ones included: a project may apply
    # to a lab another project's sources declare. Absence is provable only from
    # one combined report with no failed source.
    listed_labs = frozenset(s.name for s in report.labs) if report is not None else frozenset()
    absence_provable = report is not None and not report.unavailable_sources
    return [
        project.get_lab_panel(
            report=listing.outcome(root=project.root),
            listed_labs=listed_labs,
            absence_provable=absence_provable,
        )
        for project in projects
    ]


def log_level_callback(value: str) -> str:
    """Upper-case the ``--log-level`` value, refusing a name otto does not know."""
    level = value.upper()
    if level not in LEVEL_NAMES:
        choices = ", ".join(LEVEL_NAMES)
        raise typer.BadParameter(f"{value!r} is not a log level; choose from {choices}")
    return level


@completion_source(kind="static", values=LEVEL_NAMES, match_case=True)
def _log_level_completer(ctx: "typer.Context", incomplete: str) -> list[str]:  # noqa: ARG001 — required by Typer autocompletion callback signature
    """Completion source for ``--log-level``: the level names, in the fragment's case.

    People type levels in lower case, so a lower-case fragment completes to
    lower-case names (``deb`` -> ``debug``); anything else gets the canonical
    upper-case names. The callback upper-cases whatever is given. The shim's
    ``match_case`` static source reproduces exactly this, including Typer's
    own prefix filter, which drops a mixed-case fragment's upper-case answer
    (applied here too, so a direct call answers what the shell is shown).
    """
    hits = [name for name in LEVEL_NAMES if name.lower().startswith(incomplete.lower())]
    answered = [name.lower() for name in hits] if incomplete.islower() else hits
    return [name for name in answered if name.startswith(incomplete)]


@completion_source(kind="payload", key="usernames", sort=True)
def _username_completer(ctx: "typer.Context", incomplete: str) -> list[str]:  # noqa: ARG001 — required by Typer autocompletion callback signature
    """Completion source for ``--holder``: usernames the reservation backend knows.

    Prefers the completion-cache snapshot (slow-path populated, so no backend is
    built in the completion fast path); falls back to a live best-effort
    collection on a cache miss. Empty when the backend can't enumerate users.
    """
    # The composition root: importing it installs the initiator that composes
    # the projects this reads (spec 2026-10-11 placement-and-phases §3.12).
    from .. import bootstrap

    del bootstrap
    from ..config.completion_cache import collect_reservation_usernames
    from ..declared import get_projects
    from ..registry import get_completion_names

    cached = get_completion_names()
    if cached is not None and isinstance(cached.get("usernames"), list):
        names = cached["usernames"]
    else:
        names = collect_reservation_usernames(get_projects())
    return sorted(n for n in names if n.startswith(incomplete))


@completion_source(kind="payload", key="offered_labs", sort=True, sep="+")
def lab_completer(ctx: "typer.Context", incomplete: str) -> list[str]:
    """Completion source for ``--lab``: the declared labs some project applies to.

    The labs some project's ``lab_patterns`` match, or every lab while a
    project declares none (it takes part under any lab)
    (``otto.config.completion_cache.collect_offered_lab_names``);
    ``-E`` plays no part. Once an ``-I`` name is on the line, every lab the
    sources declare is offered instead
    (:func:`~otto.pre_lab_scope.lab_universe_offered`;
    ``otto.config.completion_cache.collect_lab_names``): an included
    project takes part under any lab. Prefers the completion-cache
    snapshot's list (``offered_labs``, or ``labs`` for every lab) when it is
    a list of names; else falls back to the
    projects' bounded names-only enumeration, which runs
    user code: it renders templates and asks each backend for its labs, but
    loads no lab and summarizes no host. It is bounded by the completion
    deadline, so a slow source can leave a cold TAB with nothing to offer. ``--lab``
    combines labs with ``+``, so only the in-progress segment is completed
    and already-named labs are dropped.
    """
    # The composition root: importing it installs the initiator that composes
    # the projects this reads (spec 2026-10-11 placement-and-phases §3.12).
    from .. import bootstrap

    del bootstrap
    from ..config.completion_cache import (
        collect_lab_names,
        collect_offered_lab_names,
        names_key_valid,
    )
    from ..declared import get_projects
    from ..labs.loader import LAB_SEPARATOR
    from ..pre_lab_scope import lab_universe_offered
    from ..registry import get_completion_names
    from ..utils import complete_separated_list
    from .invoke import scope_selection

    if lab_universe_offered(scope_selection(ctx).include):
        key, collect = "labs", collect_lab_names
    else:
        key, collect = "offered_labs", collect_offered_lab_names
    cached = get_completion_names()
    if cached is not None and key in cached and names_key_valid(cached, key):
        names = cached[key]
    else:
        names = collect(get_projects())
    return complete_separated_list(sorted(names), incomplete, sep=LAB_SEPARATOR)


def parse_lab_selection(value: list[str] | None) -> list[str] | None:
    """Typer callback for ``--lab``: split each value on ``+``.

    Typer hands this ``None`` when neither ``--lab`` nor ``OTTO_LAB`` is set — and
    also when ``OTTO_LAB`` is set but empty (verified empirically). Both pass
    straight through as ``None``, so the preamble's no-lab path is unchanged.
    Repeats accumulate and each value is itself split, so ``--lab a+b --lab c``
    selects ``a``, ``b``, and ``c``. Malformed input is a usage error (exit 2).

    The grammar itself lives in :func:`otto.labs.loader.split_lab_names` — this is
    only the CLI adapter, translating its ``ValueError`` into a Typer usage error.
    The import is function-local to match this module's existing convention for
    narrowly-used helpers (see ``lab_completer`` above and ``reservation.py``).
    """
    if not value:
        return None

    from ..labs.loader import split_lab_names

    names: list[str] = []
    try:
        for item in value:
            names += split_lab_names(item)
    except ValueError as e:
        raise typer.BadParameter(str(e)) from e
    return names


def parse_project_list(value: "list[str] | None") -> "list[str] | None":
    """Typer callback for ``-I``/``-E``: split each value on commas, strip, normalize.

    The switch repeats and each occurrence also splits on a comma, so
    ``-I a -I b`` and ``-I a,b`` are the same selection. Only the comma
    separates (names, not paths), unlike ``OTTOPATH``, which splits only on
    ``os.pathsep``. Each segment is stripped, so
    ``"a, b"`` and ``"a,b"`` are equivalent (the convention
    :func:`otto.labs.loader.split_lab_names` sets for ``--lab``); unlike that
    one, an empty segment is dropped rather than refused, which is what makes a
    trailing comma or a shell-built ``-I "$NAMES"`` harmless.

    Stripping happens BEFORE normalization, not merely as the emptiness test:
    ``normalize_name`` collapses ``[-_.]+`` runs and lowercases but leaves
    whitespace intact, so an unstripped segment would store a name that matches
    no project — failing OPEN for ``-E`` (the project you meant to switch off stays
    active) and slipping past the conflict rule, since ``"proj-a"`` and
    ``" proj-a"`` do not overlap.

    Normalization happens HERE so every downstream comparison — the conflict
    rule, :func:`otto.config.scope.active`, the unknown-name check — sees one
    spelling.
    """
    if value is None:
        return None
    from ..pre_lab_scope import split_project_list

    return split_project_list(value)


def _refuse_contradictory_switches(
    include: "list[str] | None", exclude: "list[str] | None"
) -> None:
    """Exit 2 when a name appears in both -I and -E — a contradictory line is a typo."""
    from ..session.errors import ProjectSelectionError
    from ..session.projects import check_project_overlap
    from .invoke import report_project_selection_error

    try:
        check_project_overlap(include=include or [], exclude=exclude or [])
    except ProjectSelectionError as e:
        report_project_selection_error(e)


@completion_source(kind="payload", key="projects", sort=False)
def _project_completer(ctx: "typer.Context", incomplete: str) -> list[str]:  # noqa: ARG001 — required by Typer autocompletion callback signature
    """Completion source for -I/-E: the DISCOVERED project names.

    Phase 1 (:func:`otto.config.project.discover`), never ``get_projects()``. The
    difference is the whole point: ``get_projects`` runs ``bootstrap()``, which is
    phase 2 — the dependency pass plus every sibling project's init module, i.e.
    third-party user code. ``entry()`` deliberately keeps that off the
    completion path ("zero user code"), and a project whose init is slow or opens
    a socket would otherwise hang every ``otto -I <TAB>`` with the bare
    ``except`` below swallowing the reason. Discovery parses settings only, and
    in completion mode it is already computed and cached, so this is free.

    The unknown-name validation in
    :func:`~otto.cli.invoke.validate_project_switches` is a different question
    and correctly uses the full ``bootstrap().projects``: it runs at USE, where
    user code has to run anyway.
    """
    try:
        # Imported inside the function, not at module scope: the tests patch the
        # `otto.config.project.discover` attribute, which a module-scope `from ...
        # import discover` would bind past. Keep it local — hoisting it silently
        # takes the tests' seam with it.
        from ..config.project import discover

        names = [project.name for project in discover().projects]
    except Exception:  # noqa: BLE001 — completion must never crash the shell
        return []
    return [name for name in names if name.startswith(incomplete)]


def _stub_help(name: str, help_text: "str | None") -> str:
    """Return the help line a stub for *name* shows — one spelling, both paths.

    A command with no declared help still needs a line on the root screen, and
    the registry-backed stub and the cache-backed one MUST choose the same
    one: root help renders from whichever is available (a ``names``-section
    hit skips bootstrap entirely), and a placeholder that appeared on only one
    of them would make the same screen depend on whether the cache happened to
    be warm.
    """
    return help_text or f"(run `otto {name} -h` for details)"


REMOVED_FLAGS: dict[str, str] = {
    "--list-labs": "otto lab list",
    "--show-lab": "otto lab show",
    "--lab-depth": "otto lab show --depth N",
    "--list-hosts": "otto lab show --depth 1",
}
"""The lab flags ``otto lab list`` and ``otto lab show`` replaced, each with its replacement.

Read around the root's parse, and around its dispatch, which runs ``otto
host``'s parse (where ``--list-hosts`` also lived), to point a removed
spelling at what replaces it. Not an alias: the flag
is still an unknown option, exit 2 (:func:`pointing_removed_flags`)."""


@contextlib.contextmanager
def pointing_removed_flags() -> "Generator[None]":
    """Point an unknown option raised inside at its replacement when it is a removed flag.

    For a spelling in :data:`REMOVED_FLAGS` the error's message gains
    ``<flag> was removed; use <replacement>`` and drops click's "Possible
    options" guess, which names an unrelated flag. The error is re-raised
    either way, and any other unknown option is left as click raised it.
    """
    try:
        yield
    except NoSuchOption as error:
        replacement = REMOVED_FLAGS.get(error.option_name)
        if replacement is not None:
            error.message = f"{error.message}. {error.option_name} was removed; use {replacement}"
            error.possibilities = None
        raise


PENDING_SUBCMD_ARGS_KEY = "_pending_subcmd_args"
"""The ``ctx.meta`` key the root group's dispatch protocol reads; the
completion tree serialiser sets it to resolve each child real."""

ROOT_ARGS_KEY = "_otto_root_args"
"""The ``ctx.meta`` key holding the root's raw words, kept before its parse for root help."""


class RootWords(NamedTuple):
    """The root's words, as ``_OttoGroup.root_words`` tokenised them."""

    probe: Any
    """A fresh resilient context of the root group, for processing what was given."""

    opts: "dict[str, Any]"
    """The root options given, by parameter name, as the words spelled them."""

    rest: "list[str]"
    """The words from the subcommand on, the first of them its name."""


class _OttoGroup(QuietCompletionGroup):
    """Root group: registry-backed lazy dispatch + pending-token snapshot.

    ``list_commands`` names every registered :class:`CommandSpec`, plus any
    third-party command name captured in the completion cache but not (yet)
    in the live registry — e.g. on the completion fast path, where bootstrap
    is skipped so plugin init modules never ran. It lists only the commands
    the invocation's projects contribute (``otto.cli.invoke.offered_names``):
    a project's root verb is hidden when the project does not take part and
    no project taking part requires it, whether or not the verb is scoped.
    Root help reads the ``-l``/``-I``/``-E`` selection by parsing those three
    options itself, because it prints before the root's parameters are
    processed (:meth:`get_help`). ``get_command`` resolves the
    real command (importing its module) only for the token actually being
    dispatched or completed — every other registry name gets a lightweight
    stub whose help comes from the spec, so ``otto --help`` imports zero
    subcommand modules; a cache-only name gets an equivalent stub built from
    the cached name/help. The registry always takes priority: a cached name
    that's also registered resolves through the registry branch, so a stale
    cache entry can never shadow real dispatch.
    """

    __otto_root__ = True
    """``otto.cli.invoke.OTTO_ROOT_ATTR``: a context whose root runs this group is
    otto's, and ``otto.cli.invoke.scope_selection`` reads the selection from it.
    Spelled out rather than imported: this module stays off ``otto.cli.invoke``
    at import, for the completion fast path."""

    _stub_cache: dict[str, Any]
    _real_cache: dict[str, Any]
    _cache_revision: int

    @override
    def parse_args(self, ctx: Any, args: list[str]) -> list[str]:
        # ctx: Any mirrors HostGroup.list_commands — Typer's vendored click fork
        # makes typer.Context (typer.models.Context) incompatible with the
        # parent's _click.Context under strict typing.
        #
        # The raw words first: root help prints from inside the parse (the
        # eager --help, or no_args_is_help before it starts) and reads them.
        ctx.meta[ROOT_ARGS_KEY] = list(args)
        with pointing_removed_flags():
            result = super().parse_args(ctx, args)
        # Save the pending subcommand tokens (subcommand name + its args) so
        # the main() callback can inspect them even after invoke() clears them.
        ctx.meta[PENDING_SUBCMD_ARGS_KEY] = pending_subcommand_args(ctx)
        return result

    @override
    def invoke(self, ctx: Any) -> Any:
        # One root invoke wraps every subcommand's parse, so a root option typed
        # after the subcommand is hinted here rather than in each command class.
        try:
            # A subcommand's parse runs inside: ``otto host --list-hosts`` was
            # a flag of ``otto host``, and is pointed at here.
            with self._dispatch_mark(ctx), pointing_removed_flags():
                return super().invoke(ctx)
        except NoSuchOption as e:
            # An unknown lab is the error to fix first: reported in place of
            # the parser's, and looked up only on this failure path.
            from .invoke import unknown_lab_on_failed_parse

            unknown_lab_on_failed_parse(ctx)
            global_opts = {word for param in self.params for word in built_spellings(param)}
            target = self._dispatch_target(ctx)
            if target is not None and e.option_name in global_opts:
                e.message = (
                    f"{e.message}. {e.option_name} is a global option; "
                    f"global options go before the subcommand: otto {e.option_name} ... {target}"
                )
            raise

    def _dispatch_mark(self, ctx: Any) -> "contextlib.AbstractContextManager[None]":
        """Hold the dispatched command's pending mark over the dispatch.

        The registered top-level command's spec is stashed for the invocation
        and ``otto.cli.invoke.pending_options`` decides the mark, so a read of
        an options class in a group's callback raises when the command accepts
        registered options. The leaf's own record, or the context its lab
        slice installs, takes over from there. A static or unknown command
        holds nothing.
        """
        target = self._dispatch_target(ctx)
        spec = None if target is None else self.registered_spec(ctx, target)
        if target is not None and not ctx.resilient_parsing:
            from ..declared import published_stage

            if published_stage() in {"discovered", "complete"}:
                from .invoke import composition_for

                composition_for(spec)
                spec = self.registered_spec(ctx, target)
        if spec is None:
            return contextlib.nullcontext()
        from ..params import command_options
        from .invoke import pending_options, stash_command_spec

        stash_command_spec(ctx, spec)
        return command_options(pending_options(ctx))

    def registered_spec(self, ctx: Any, cmd_name: str) -> "CommandSpec | None":
        """Return the registration *cmd_name* dispatches to, else ``None``.

        The one resolution of a name to its registration: the dispatch's
        options context and the console entry's bootstrap requirement
        (:func:`dispatched_spec`) both read it.

        ``None`` for a static command of this group (it shadows the registry)
        and for a name nothing registered.
        """
        from .registry import CLI_COMMANDS

        if super().get_command(ctx, cmd_name) is not None or cmd_name not in CLI_COMMANDS:
            return None
        return CLI_COMMANDS.get(cmd_name)

    def _dispatch_target(self, ctx: Any) -> str | None:
        """Return the subcommand name pending dispatch, if any."""
        pending = ctx.meta.get(PENDING_SUBCMD_ARGS_KEY) or []
        return pending[0] if pending else None

    @override
    def get_help(self, ctx: Any) -> str:
        # Root help never runs the leaf-invoke preamble, so this is the only
        # place the ROOT screen's banner gets printed. Subcommand help is
        # covered separately: `_real()` wraps every resolved node's own
        # `get_help` (see `otto.cli.invoke._wrap_get_help`).
        #
        # The menu hides what the selection's projects do not contribute, and
        # the selection is read before a word prints, so an unknown -I/-E name
        # exits 2 in place of the screen.
        from .invoke import ensure_help_banner, offered_scope, stash_help_selection

        stash_help_selection(ctx, self._help_selection(ctx))
        offered_scope(ctx)
        ensure_help_banner(ctx)
        return super().get_help(ctx)

    def _help_selection(self, ctx: Any) -> "dict[str, Any]":
        """Return the ``-l``/``-I``/``-E`` parameters of the root help *ctx* prints.

        Help prints before the root's parameters are processed, so they are
        parsed here from the raw words :meth:`parse_args` kept. The words are
        tokenised by this group's own option grammar (every root option's
        spellings and arity, stopping at the subcommand), on a fresh
        resilient context, and only the three selection options
        (``otto.cli.invoke.SELECTION_PARAMS``) are then processed: the same
        callbacks and the same ``OTTO_LAB``, and only those given (a word or
        the variable). No other root option is converted or called back, so
        ``--version``, ``--list-products`` and a bad ``--log-level`` keep their own
        behaviour, and plain ``otto --help`` converts nothing. A malformed
        value selects nothing, and a word the grammar refuses ends the reading
        (:meth:`root_words`): the options before it select, nothing after it
        does. Help is never refused for either.
        """
        from .invoke import SELECTION_PARAMS

        args = ctx.meta.get(ROOT_ARGS_KEY)
        if args is None:
            return dict(ctx.params)
        probe, opts, _ = self.root_words(args, info_name=ctx.info_name)
        for param in self.get_params(probe):
            # One not given (no word, no OTTO_LAB) is left unprocessed: its default
            # selects nothing, and converting it would build what plain help never did.
            if param.name in SELECTION_PARAMS and (
                param.consume_value(probe, opts)[1] is not ParameterSource.DEFAULT
            ):
                param.handle_parse_result(probe, opts, [])
        return dict(probe.params)

    def root_words(self, args: "list[str]", *, info_name: "str | None") -> RootWords:
        """Tokenise *args* by this group's own option grammar, converting and calling back nothing.

        The one reading of the root's words before the root parses them: root
        help's selection (:meth:`_help_selection`) and the bootstrap
        requirement of the command a console invocation dispatches
        (:func:`dispatched_spec`). The probe context is resilient, so a word
        the grammar refuses (an unknown option, an option missing its value)
        raises nothing: the reading stops there, with the options before it
        and no words from it on (``rest`` empty, as the root group's options
        end at its subcommand). The root's own parse refuses that word later.
        """
        probe = self.context_class(
            self, info_name=info_name, resilient_parsing=True, **self.context_settings
        )
        opts, rest, _ = self.make_parser(probe).parse_args(args=list(args))
        return RootWords(probe=probe, opts=opts, rest=rest)

    def _wants_real(self, ctx: Any, cmd_name: str) -> bool:
        """Return whether *cmd_name* is the invocation's actual dispatch/completion target.

        The pending-token snapshot covers completion descent too: click's
        completion resolver builds the root context through ``make_context``
        → our ``parse_args`` override, so `otto run <TAB>` sees ``run`` as
        the dispatch target. (A COMP_WORDS membership check used to sit here
        as belt-and-braces; it also matched command names typed as option
        VALUES, importing unrelated modules during enumeration.)
        """
        return cmd_name == self._dispatch_target(ctx)

    def _caches(self) -> "tuple[dict[str, Any], dict[str, Any]]":
        """Return the stub and real command caches, dropped whenever CLI_COMMANDS changed."""
        from .registry import CLI_COMMANDS

        if getattr(self, "_cache_revision", None) != CLI_COMMANDS.revision:
            self._stub_cache = {}
            self._real_cache = {}
            self._cache_revision = CLI_COMMANDS.revision
        return self._stub_cache, self._real_cache

    def _stub(self, spec: "CommandSpec") -> Any:
        """Return (building + caching once) a lightweight help-only stub for *spec*."""
        cache, _ = self._caches()
        if spec.name not in cache:
            tmp = typer.Typer(name=spec.name, help=_stub_help(spec.name, spec.help))
            # get_group (not get_command): an empty stub Typer has zero
            # registered commands, which get_command rejects outright.
            stub: Any = typer.main.get_group(tmp)
            stub.name = spec.name
            cache[spec.name] = stub
        return cache[spec.name]

    def _real(self, spec: "CommandSpec") -> Any:
        """Return (importing + caching once) the real resolved command for *spec*."""
        _, cache = self._caches()
        if spec.name not in cache:
            from ..registry import get_completion_names
            from .registry import resolve_spec_command

            loader = spec.loader
            cached_names = get_completion_names()
            rows: list[dict[str, Any]] = []
            if cached_names is not None and isinstance(loader, str):
                # Completion fast path: the registries are not populated, so
                # `run` gains its cached instruction stubs before conversion.
                # Every command's registered flags are attached from the
                # cache's candidates (`otto.cli.invoke.completion_candidates`).
                mod_name, _, attr = loader.partition(":")
                module = importlib.import_module(mod_name)
                sub_app = getattr(module, attr)
                # `run`'s module names its group (`INSTRUCTION_GROUP`); reading it off
                # the module imports nothing more for any other command's TAB.
                if getattr(module, "INSTRUCTION_GROUP", None) == spec.name:
                    rows = cached_names.get("instructions", [])
                    _attach_cached_stubs(sub_app, rows)
                spec = dataclasses.replace(spec, loader=sub_app)
            from .invoke import wrap_leaf_callbacks

            resolved = resolve_spec_command(spec)
            if rows:
                _mark_cached(resolved, {"commands": rows})
            cache[spec.name] = wrap_leaf_callbacks(resolved, spec)
        return cache[spec.name]

    @override
    def list_commands(self, ctx: Any) -> list[str]:
        from ..registry import get_completion_names
        from .invoke import entry_admission, offered_names, registered_root_admission
        from .registry import CLI_COMMANDS

        static = [n for n in super().list_commands(ctx) if n not in CLI_COMMANDS]
        cached = [
            name
            for c in (get_completion_names() or {}).get("commands", [])
            if (name := c.get("name")) and name not in CLI_COMMANDS
        ]

        def owner_of(name: str) -> "InstructionAdmission | None":
            # A registered name's live answer; a cache-only name's stub carries its row's.
            stub = self._cached_stub(ctx, name) if name in cached else None
            return entry_admission(name, stub, live=registered_root_admission)

        return offered_names(ctx, static + CLI_COMMANDS.names() + cached, owner_of)

    @override
    def get_command(self, ctx: Any, cmd_name: str) -> Any:
        spec = self.registered_spec(ctx, cmd_name)
        if spec is None:
            static = super().get_command(ctx, cmd_name)
            return static if static is not None else self._cached_stub(ctx, cmd_name)
        if self._wants_real(ctx, cmd_name):
            from .invoke import record_scope_verdict

            # Before any group callback or parse-time probe runs, so the
            # first lab context this invocation builds has its verdict.
            record_scope_verdict(ctx, spec=spec)
            real = self._real(spec)
            if not ctx.resilient_parsing:
                # A real parse (a dispatch, the command's --help) refuses a
                # top-level command whose marker disagrees with its
                # registration; a completion parse and the cache rebuild's
                # walk (both resilient) still resolve it, so one
                # misregistered command never breaks a TAB or root help.
                from .invoke import refuse_a_disagreeing_marker

                refuse_a_disagreeing_marker(spec, real)
                _judge_group_entries(spec, real)
            elif _resilient_judging is not None:
                # A resilient resolution after entry()'s bootstrap: the cache
                # rebuild's walk, or a TAB's parse (quietly).
                _judge_group_entries(spec, real, quiet=_resilient_judging)
            return real
        return self._stub(spec)

    def resolved(self, name: str) -> Any:
        """Return the command this group has resolved for *name*, or ``None`` while it has not."""
        _, real = self._caches()
        return real.get(name)

    def _cached_stub(self, ctx: Any, cmd_name: str) -> Any:
        """Return a stub for *cmd_name* sourced from the completion cache.

        Fast-path-only fallback for third-party commands: the registry never
        holds them here (bootstrap didn't run), but the cache snapshot from a
        prior slow-path run does. An entry with serialized child metadata
        (``commands``) rebuilds a nested group of stubs so the group's
        subcommands tab-complete, a group with its own parameters; a leaf
        entry with cached ``options``, or one that accepts registered
        options, rebuilds them for ``--<TAB>``. The stub is wrapped as a real
        command is (``otto.cli.invoke.wrap_leaf_callbacks``) under a spec
        carrying the entry's ``accepts_options`` and ``scoped``, and marked
        with what its row records (:func:`_mark_cached`): the command its
        owner, each leaf's callback its own ``accepts_options`` and
        ``scoped``. A TAB offers it the flags of the cached options classes
        that cover it, its menu hides it as the live command's would be
        hidden, and the stub the invocation descends into has its spec
        recorded for its scope verdict, as the registered branch of
        :meth:`get_command` records the live one's. Dispatch never reaches
        this branch — a dispatch target either resolves via ``CLI_COMMANDS``
        (bootstrap ran first, per :func:`entry`) or is an unknown command
        Typer rejects. The synthesized spec's ``lab_free`` is forward-looking
        metadata only; stubs are never dispatched and dispatch resolves
        through CLI_COMMANDS on the slow path.
        """
        from ..registry import get_completion_names
        from .registry import CommandSpec

        cached = {
            name: c
            for c in (get_completion_names() or {}).get("commands", [])
            if (name := c.get("name"))
        }
        entry = cached.get(cmd_name)
        if entry is None:
            return None
        children = entry.get("commands") or []
        options = entry.get("options") or []
        accepts = entry.get("accepts_options")
        spec = CommandSpec(
            name=cmd_name,
            loader=None,
            help=entry.get("help"),
            lab_free=bool(entry.get("lab_free")),
            scoped=entry.get("scoped") is not False,
            accepts_options=accepts if isinstance(accepts, bool) else None,
        )
        if self._wants_real(ctx, cmd_name):
            from .invoke import record_scope_verdict

            record_scope_verdict(ctx, spec=spec)
        if children or options or (accepts and entry.get("commands") is None):
            cache, _ = self._caches()
            if cmd_name not in cache:
                from ..config.completion_stubs import build_stub_command, build_stub_group
                from .invoke import wrap_leaf_callbacks

                help_text = _stub_help(cmd_name, entry.get("help"))
                if children:
                    tmp = build_stub_group(cmd_name, help_text, children, options)
                    rich_stub: Any = typer.main.get_group(tmp)
                else:
                    # get_command flattens the single-command stub app to the
                    # bare leaf, matching how the real command would resolve.
                    tmp = build_stub_command(cmd_name, options, help=help_text)
                    rich_stub = typer.main.get_command(tmp)
                rich_stub.name = cmd_name
                _mark_cached(rich_stub, entry)
                cache[cmd_name] = wrap_leaf_callbacks(rich_stub, spec)
            return cache[cmd_name]
        stub = self._stub(spec)
        _mark_cached(stub, entry)
        return stub


app = typer.Typer(
    no_args_is_help=True,
    help=DESCRIPTION,
    invoke_without_command=True,
    # A crash is rendered by `render_crash` in `entry()`, which hides the
    # frames of the libraries that receive passwords; Typer's own hook would
    # print it a second time, with a suppress list otto cannot extend.
    pretty_exceptions_enable=False,
    cls=_OttoGroup,
    context_settings={
        "help_option_names": ["-h", "--help"],
    },
)


@app.callback(
    no_args_is_help=True,
    help=DESCRIPTION,
)
def main(  # noqa: PLR0913 — CLI command params
    ctx: typer.Context,
    *,
    labs: Annotated[  # noqa: ARG001 — read through selection_from_params(ctx.params), the selection's one reader
        list[str] | None,
        typer.Option(
            "--lab",
            "-l",
            envvar=LAB_ENV_VAR,
            callback=parse_lab_selection,
            autocompletion=lab_completer,
            metavar="LAB[+LAB...]",
            help="Name of lab(s) to reserve and use; combine labs with '+'.",
        ),
    ] = None,
    include_projects: Annotated[
        list[str] | None,
        typer.Option(
            "--include-projects",
            "-I",
            callback=parse_project_list,
            autocompletion=_project_completer,
            metavar="NAME[,NAME...]",
            help="Force these projects ACTIVE for this invocation (overrides lab inference).",
        ),
    ] = None,
    exclude_projects: Annotated[
        list[str] | None,
        typer.Option(
            "--exclude-projects",
            "-E",
            callback=parse_project_list,
            autocompletion=_project_completer,
            metavar="NAME[,NAME...]",
            help="Switch these projects OFF for this invocation (overrides lab inference).",
        ),
    ] = None,
    xdir: Annotated[
        Path | None,
        typer.Option(
            "--xdir",
            "-x",
            envvar=XDIR_ENV_VAR,
            show_default="$OTTO_HOME/otto-xdir",
            help="Directory in which to store logs and artifacts (created if missing).",
        ),
    ] = None,
    field: Annotated[
        bool,
        typer.Option(
            "--field/--debug",
            envvar=FIELD_PRODUCT_ENV_VAR,
            help=(
                "Install the field or the debug variant of each product: a product entry "
                "whose variant is field is used only under --field, one whose variant is "
                "debug only under --debug, one without a variant under both."
            ),
        ),
    ] = False,
    log_days: Annotated[
        int,
        typer.Option(
            min=0,
            envvar=LOG_DAYS_ENV_VAR,
            help="Number of days to retain logs.",
        ),
    ] = DEFAULT_LOG_RETENTION_DAYS,
    log_level: Annotated[
        str,
        typer.Option(
            envvar=LOG_LVL_ENV_VAR,
            metavar="LOG LEVEL",
            callback=log_level_callback,
            autocompletion=_log_level_completer,
            help=f"Level at which to log: {', '.join(LEVEL_NAMES)} (any case).",
        ),
    ] = "INFO",
    rich_log_file: Annotated[
        bool,
        typer.Option(
            envvar=LOG_RICH_ENV_VAR,
            help="Determines whether log files have rich formatting.",
        ),
    ] = False,
    show_time: Annotated[
        bool,
        typer.Option(
            "--show-time",
            "-t",
            help="Show per-line timestamps on the live console (log files are always timestamped).",
        ),
    ] = False,
    list_products: Annotated[  # noqa: ARG001 — read through ROOT_LISTINGS, with the console entry
        bool,
        typer.Option(
            "--list-products",
            help=(
                "List the products the projects declare; with --lab, which hosts each one "
                "lands on and what was left out."
            ),
        ),
    ] = False,
    list_tools: Annotated[  # noqa: ARG001 — read through ROOT_LISTINGS, with the console entry
        bool,
        typer.Option(
            "--list-tools",
            help=(
                "List the dev tools the projects declare; with --lab, which hosts each one "
                "lands on and what was left out."
            ),
        ),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            "-n",
            help="Preview what would be executed without running commands on hosts.",
        ),
    ] = False,
    probe: Annotated[
        bool,
        typer.Option(
            "--probe",
            help=(
                "With --dry-run: open a connection to each host the command names "
                "and report reachability. A connection only — never a command."
            ),
        ),
    ] = False,
    version: Annotated[  # noqa: ARG001 — required by Typer eager callback option signature
        bool | None,
        typer.Option(
            "--version",
            callback=version_callback,
            is_eager=True,
            help="Show program version and exit.",
        ),
    ] = None,
    holder: Annotated[
        str | None,
        typer.Option(
            "--holder",
            metavar="USERNAME",
            autocompletion=_username_completer,
            help=(
                "Check reservations as USERNAME instead of the current user. "
                "Use when a teammate has the shared lab booked under their name."
            ),
        ),
    ] = None,
    skip_reservation_check: Annotated[
        bool,
        typer.Option(
            "--skip-reservation-check",
            "-R",
            help=(
                "Bypass the reservation check entirely. Intended only for "
                "emergencies when the scheduler is wrong or unreachable."
            ),
        ),
    ] = False,
) -> None:
    """Record root options for lazy lab loading; handle inline root-flag actions.

    This is the Typer root callback executed before every ``otto`` subcommand.
    It stashes the root options on ``ctx.meta``, installs the CONSOLE half of
    logging, and returns. It does not load the lab. The console install is
    unconditional and immediate (spec 2026-08-30 §3.1): root's level, otto's
    console handler and the noise floor go on here, so that every gate and
    probe below can simply ``logger.warning``. That reaches ``otto <cmd>
    --help`` too, which previously configured nothing — a process that prints
    a help screen and exits, so the cost is one handler nobody writes through.
    The rest (lab load, session setup, output dir and its FILE sinks,
    reservation gate) runs lazily in the leaf-invoke
    :func:`~otto.cli.invoke.command_preamble`, so ``--help`` / discovery paths
    are structurally incapable of touching host state. The only exceptions are
    ``--list-products`` / ``--list-tools``, which load the lab inline here
    before printing and exiting when ``--lab`` is given.
    It installs the run's policy (``--field``/``--debug`` and ``--dry-run``,
    with the teardown deadline from ``OTTO_TEARDOWN_DEADLINE``) and registers
    its reset on the root context's ``call_on_close``, so the policy never
    outlives the invocation.
    """
    if ctx.resilient_parsing:
        return

    from .invoke import (
        ROOT_OPTIONS_KEY,
        RootOptions,
        selection_from_params,
        settle_for_root_listing,
    )

    if probe and not dry_run:
        # A usage error, not a silent promotion to a dry run: --probe DIALS
        # hosts, and the only thing that makes dialing safe is that no command
        # can follow it. That guarantee is --dry-run's, so the dependency is
        # stated rather than assumed. BadParameter exits 2 like every other
        # click usage error.
        raise typer.BadParameter(
            "--probe requires --dry-run/-n: it opens a connection to each host "
            "the command names, which is only safe because a dry run runs no "
            "command afterwards.",
            param_hint="--probe",
        )

    _refuse_contradictory_switches(include_projects, exclude_projects)

    global _root_log_level  # noqa: PLW0603 — one per-invocation value, read by entry()'s frame
    _root_log_level = log_level

    from ..config.project import discovered_teardown_deadline
    from ..invocation import RunPolicy, install_policy, reset_binding

    policy = RunPolicy(dry_run=dry_run, variant="field" if field else "debug")
    policy_binding = install_policy(policy)
    # Undone when Click closes this invocation's root context: exactly once, on this
    # thread and in this execution context, for the console script and app() /
    # CliRunner alike. Registered before anything else runs, so an interrupt
    # escaping discovery still resets it. Close callbacks run last-in first-out,
    # so the context ensure_lab_context installs later is reset before this policy.
    ctx.find_root().call_on_close(lambda: reset_binding(policy_binding))
    deadline = discovered_teardown_deadline()  # after installing: a failed discovery leaves 10 s
    if deadline is not None:
        policy.teardown_deadline = deadline

    if xdir is None:
        # Read per invocation, never at import: OTTO_HOME may change between
        # two invocations in one process.
        from .. import home_root

        xdir = home_root.default_xdir()

    # The selection goes through its one reader, so the record and every
    # reader of the root's parsed parameters agree.
    selection = selection_from_params(ctx.params)
    ctx.meta[ROOT_OPTIONS_KEY] = RootOptions(
        labs=list(selection.labs) or None,
        xdir=xdir,
        log_days=log_days,
        log_level=log_level,
        rich_log_file=rich_log_file,
        show_time=show_time,
        dry_run=dry_run,
        probe=probe,
        holder=holder,
        skip_reservation_check=skip_reservation_check,
        field=field,
        include_projects=selection.include,
        exclude_projects=selection.exclude,
    )

    # Root capture (spec 2026-08-30 §3.1): the console handler goes up NOW,
    # before any project gate or lab probe runs, so their logger.warning calls
    # are visible. The sinks (per-run files) attach later, in create_output_dir.
    # Completion invocations never get here — `ctx.resilient_parsing` returned
    # at the top of this callback — so nothing configures logging for a TAB.
    from ..logger import management

    management.install_console(log_level, show_time=show_time)

    listings = [kind for name, kind in ROOT_LISTINGS.items() if ctx.params.get(name)]
    if listings:
        # Read-only listings that contact no host, and never run the command
        # after them: nothing marks. Without --lab they describe what the
        # projects declare, so they do not demand one.
        settle_for_root_listing(ctx)
        from .listing import show_listing

        for kind in listings:
            show_listing(ctx, kind)
        raise typer.Exit


ROOT_LISTINGS: "dict[str, str]" = {"list_products": "products", "list_tools": "dev_tools"}
"""The root's listing options, by parameter name, and the listing each prints.

:func:`main` prints each one given, in this order, and exits; the
console entry reads them from here too (:data:`ROOT_ACTION_PARAMS`)."""

ROOT_ACTION_PARAMS = frozenset({"help", *ROOT_LISTINGS})
"""The root parameters that act in place of the subcommand they precede.

Root help, and the listings of :data:`ROOT_LISTINGS`, which :func:`main`
prints before it exits. Each reads the registered world (a project's
commands, its registered providers), so an invocation that gives one
composes everything, whatever command it names (:func:`dispatched_spec`)."""


def dispatched_spec(argv: "list[str]") -> "CommandSpec | None":
    """Return the registered command the console words *argv* dispatch, read before any bootstrap.

    The words are tokenised by the root group's own grammar
    (``_OttoGroup.root_words``), and the first word after the root options
    names the command, resolved as the dispatch resolves it
    (``_OttoGroup.registered_spec``). ``None`` when nothing registered yet is
    named (no command, a word the grammar refuses, a static command of the
    root group, a command a project's init module registers) and when a root
    option in :data:`ROOT_ACTION_PARAMS` acts in its place. :func:`entry`
    uses ``can_skip_init``
    to decide how much to compose.
    """
    root = typer.main.get_command(app)
    if not isinstance(root, _OttoGroup):
        return None
    words = root.root_words(argv, info_name=None)
    if not words.rest or any(words.opts.get(name) for name in ROOT_ACTION_PARAMS):
        return None
    # The dispatch's own resolution: a static command shadows the registry.
    return root.registered_spec(words.probe, words.rest[0])


def _mark_cached(cmd: Any, record: "dict[str, Any]") -> None:
    """Mark the stub *cmd*, built from the cached *record*, and each stub beneath it.

    The one reading of a cached row onto the stub built from it, for a root
    command (:meth:`_OttoGroup._cached_stub`) and an instruction under
    ``otto run`` (:meth:`_OttoGroup._real`) alike. A row that records an owner
    gives its command ``otto.cli.invoke.ENTRY_ADMISSION_ATTR``, which the
    menu's ``entry_admission`` reads; a leaf's row gives its callback its
    ``accepts_options`` and, when false, its ``scoped`` (:func:`_mark_leaf`),
    which ``leaf_accepts_options`` and ``leaf_is_scoped`` read. So each stub
    answers as the live command the row was written from did.
    """
    from .invoke import ENTRY_ADMISSION_ATTR

    if record.get("admission") is not None:
        owners = tuple(record.get("owners") or ())
        setattr(cmd, ENTRY_ADMISSION_ATTR, (record["admission"], owners))
    commands = getattr(cmd, "commands", None)
    if commands is None:
        _mark_leaf(getattr(cmd, "callback", None), record)
        return
    for child in record.get("commands") or []:
        sub = commands.get(child.get("name")) if isinstance(child, dict) else None
        if sub is not None:
            _mark_cached(sub, child)


def _mark_leaf(callback: Any, record: "dict[str, Any]") -> None:
    """Give a leaf stub's *callback* its *record*'s ``accepts_options`` and ``scoped`` markers.

    ``accepts_options`` when the row records one; ``__cli_scoped__ = False``
    when the row says the leaf is unscoped (a row omits ``scoped`` when it is
    true).
    """
    from .invoke import ACCEPTS_OPTIONS_ATTR, SCOPED_ATTR

    if callback is None:
        return
    accepts = record.get("accepts_options")
    if isinstance(accepts, bool):
        setattr(callback, ACCEPTS_OPTIONS_ATTR, accepts)
    if record.get("scoped") is False:
        setattr(callback, SCOPED_ATTR, False)


def _attach_cached_stubs(
    parent: typer.Typer,
    commands: list[dict[str, Any]],
) -> None:
    """Rebuild per-instruction stubs under ``parent`` from the cache.

    Only built here: once ``parent`` is converted, each stub is marked with
    its row's answers (:func:`_mark_cached`, from :meth:`_OttoGroup._real`),
    so a TAB offers it registered flags only when the live instruction
    accepts them, and ``otto run``'s menu hides it as the live one would be.
    Imports are local so the cache module isn't pulled in during tests or
    non-completion invocations that don't exercise this path.
    """
    from ..config.completion_stubs import build_stub_command

    for entry in commands:
        name = entry.get("name")
        if not name:
            continue
        parent.add_typer(build_stub_command(name, entry.get("options") or []))


def _judge_group_entries(spec: "CommandSpec", group: Any, *, quiet: bool = False) -> None:
    """Judge the entries under a just-resolved command; print each new error as a warning line.

    The one site where a group's two-word entries are judged
    (``otto.cli.registry.check_group_entries``): :meth:`_OttoGroup.get_command`
    calls it for every real resolution, a dispatch, a ``--help``, a TAB and
    the completion-cache rebuild's walk alike, the last two (resilient) only
    once :func:`entry` has bootstrapped (:data:`_resilient_judging`). Only
    after a bootstrap: with no published result (the completion fast path)
    there is nothing to judge against. The startup printer has already run,
    so a new error is printed here; it stays on the result, where the
    command's gate judges it. With *quiet* (an invocation that answers a
    TAB) nothing is printed or appended: each error goes to the debug log,
    and the next real parse of the group reports it.
    """
    from ..declared import published_result, published_stage
    from .registry import can_skip_init, check_group_entries

    result = published_result()
    if result is None or published_stage() == "discovered" or can_skip_init(spec):
        return

    before = len(result.errors)
    check_group_entries(result, spec, group, quiet=quiet)
    for err in result.errors[before:]:
        typer.echo(f"warning: {err}", err=True)


def _resolved_command(name: str) -> Any:
    """Return the command otto's root group resolved for *name* this invocation, else ``None``."""
    from ..config._typer import get_current_context

    ctx = get_current_context(silent=True)
    if ctx is None:
        return None
    root = ctx.find_root().command
    return root.resolved(name) if isinstance(root, _OttoGroup) else None


def _emit_bootstrap_findings(result: "BootstrapResult", *, completion: bool) -> None:
    """Startup render site for contained bootstrap findings: errors, then warnings.

    Errors gate dispatch later (``fail_loud_on_bootstrap_errors``); warnings
    never do — both surface here as ``warning:`` stderr lines. Under a TAB
    (*completion*) the warnings are not printed: a TAB's stderr lands in the
    middle of the line being typed, and a warning (a deprecated settings key)
    asks for nothing the TAB can act on; the next command prints it.
    """
    for err in result.errors:
        typer.echo(f"warning: {err}", err=True)
    if completion:
        return
    for warn in result.warnings:
        typer.echo(f"warning: {warn.message}", err=True)


ROOT_HELP_ARGV: tuple[list[str], ...] = ([], ["--help"], ["-h"])
"""The argv tails (``sys.argv[1:]``) that mean "render the root help screen".

EXACT MATCHES, never a membership test. ``otto run --help`` is a subcommand
invocation that needs the real registry, and ``otto host power --on -h`` is a
leaf's own help — both contain a help token, and a scan for one would route
them to a name list that cannot answer them. The empty tail is ``otto`` with
no arguments, which the root Typer turns into help via ``no_args_is_help``.

``-h`` is here because the root app declares ``help_option_names`` as
``["-h", "--help"]``; adding a spelling there without adding it here costs
only the fast path, never correctness.
"""


def _cache_is_writable(projects: list["Project"]) -> bool:
    """:func:`~otto.config.completion_cache.cache_is_writable`, imported only when asked.

    ``entry()`` asks only on the paths that read the cache; an ordinary command
    must not import the cache module just to skip it.
    """
    from ..config.completion_cache import cache_is_writable

    return cache_is_writable(projects)


RAW_ITERATED_NAMES_KEYS: tuple[str, ...] = ("commands", "instructions", "project_scopes", "owners")
"""The ``names`` payload keys that reach a RAW reader and so must be shape-checked.

``_OttoGroup.list_commands`` / ``_OttoGroup._cached_stub`` iterate
``commands`` directly; ``_attach_cached_stubs`` does the same for
``instructions`` — both deep inside click's
help/completion pipeline, well outside any containment ``entry()`` can offer.
``project_scopes`` is what a pre-lab offer is judged by, and ``owners`` (each
owned payload value's projects) what it filters a payload by: a malformed
record or owner map would answer every TAB and help screen wrongly rather
than fail. ``_cached_names_payload`` checks each by its validator in
``otto.config.completion_cache.NAMES_KEYS``; this is the only place the set
is spelled.

(Literals, not ``:func:``/``:meth:`` roles: these are private module members
that autodoc never documents, so a cross-reference role has no target to find
and fails the ``-W`` docs build instead of linking anywhere.)
"""

DELEGATED_NAMES_KEYS: frozenset[str] = frozenset(
    {
        "hosts",
        "hosts_by_lab",
        "host_drops",
        "docker_hosts",
        "docker_use_cases",
        "docker_images",
        "docker_services_by_use_case",
        "active_projects",
        "term_backends",
        "transfer_backends",
        "usernames",
        "labs",
        "host_classes_by_id",
        "projects",
        "links",
        "logins_by_host",
        "docker_default_parent_by_lab",
        "inventory_names",
        "option_candidates",
        "offered_labs",
        "builtin_markers",
    }
)
"""The remaining ``names`` payload keys. Each is consumed by a completer that
does its own ``isinstance`` check and falls back to a live collection —
verified, not assumed — except ``host_drops``, ``projects`` and ``links``,
which no Typer completer reads at all. ``host_drops`` is
the outlet's payload: read by ``otto cache info`` straight from the cache
file. ``host_classes_by_id`` is consumed by
``otto.cli.expose.cached_host_class_for_id`` to scope a host
verb's TAB menu without building the host; ``projects`` and ``links`` are
consumed by the shim's resolver, which reads the whole payload behind one
broad ``except`` and hands over — their Typer-side completers
(``_project_completer`` and the link-id completer) stay live, spec §5 lists
no change to them. ``logins_by_host`` is read by
``otto.cli.completers.host_user_completer``, which scopes a host verb's
``--user`` menu to the typed host's logins. ``docker_images``,
``docker_services_by_use_case`` and ``projects`` are the declared names the docker
verbs complete from (images, the services of a typed use-case, ``--project``).
``docker_default_parent_by_lab`` maps each lab to the parent the docker verbs
default to by the one rule (a lab the rule refuses is absent); the docker
completers read it to scope a container id to the default parent.
``inventory_names`` is read by ``otto.cli.inventory``'s ``--inventory``
completer, which falls back to the settings' declared names on a miss.
``offered_labs`` (the labs ``-l`` offers, by the projects' lab patterns),
``labs`` (every lab, which ``-l`` offers once an ``-I`` name is given) and
``builtin_markers`` (otto's own marker names) are for the ``--lab`` completer
and the shim's ``-m`` answer; each is a list of names checked element by
element by its ``NAMES_KEYS`` validator, which the ``--lab`` completer asks
before it reads the list (a malformed one answers live).
``option_candidates`` (every options class's completion rows, and each use
of one) is read by the completion offer (``otto.cli.invoke.completion_candidates``),
which checks it is a mapping and answers from the live registry otherwise, and
by the shim, whose tree nodes name its uses by index. Test names are in no section:
they live in the per-file test tables (``otto.config.collected_tests``).

``tests/unit/config/test_cache_sections.py`` pins that
:data:`RAW_ITERATED_NAMES_KEYS` and this constant together equal
``otto.config.completion_cache.NAMES_KEYS``, the key list the collector
writes, so a key landing in the table without joining either constant fails
that test by name instead of drifting in silently. (Literal, not derived from
the table: deriving it would import the cache module whenever this one is
imported, where today only the paths that read the cache import it.)
"""


class CachedNames(NamedTuple):
    """What a fast path installs from one read of the cache (``_cached_names_payload``)."""

    names: "dict[str, Any]"
    """The ``names`` section's payload, its raw-iterated keys checked."""

    host_class_views: "dict[str, Any] | None"
    """The ``shim`` tree's per-host-class verb views when that section was
    servable in the same read, else ``None``: a project host class's own
    verbs complete from them (``otto.cli.expose``'s ``HostGroup``)."""


def _cached_names_payload(projects: "list[Project]") -> "CachedNames | None":
    """Return the ``names`` section's payload, and the host-class views, if safe to install.

    THE ONE READER for both fast paths — root help and completion. They are
    siblings by construction (same section, same containment, same fallback),
    and the shape check below is why they must not be spelled twice: the first
    cut of this task applied it to root help only and left completion reading
    the section raw, which turned a corrupt cache from a silent fallback into
    a rendered traceback in the user's shell mid-TAB.

    ``None`` on any miss — cold cache, moved digest, expired TTL, or a
    section written while bootstrap reported errors (tainted). The caller
    then takes the full load, which is the whole contract: cache-or-load,
    never a degraded screen.

    :data:`RAW_ITERATED_NAMES_KEYS` ARE CHECKED HERE, and
    :data:`DELEGATED_NAMES_KEYS` are DELEGATED — the split is not arbitrary.
    :func:`~otto.config.completion_cache.read_cache` type-checks every
    key and remains a live reader today —
    :func:`~otto.config.completion_cache.cache_is_stale` calls it
    for the validity check — but a single-section read has no such
    pass, so each key needs an owner here. The rows in
    :data:`RAW_ITERATED_NAMES_KEYS` reach a RAW iterator deep inside click's
    help/completion pipeline — :meth:`_OttoGroup.list_commands` /
    :meth:`_OttoGroup._cached_stub` for ``commands``, :func:`_attach_cached_stubs`
    for ``instructions`` — well outside any containment
    ``entry()`` can offer, so a malformed one is a traceback in the user's
    shell mid-TAB rather than a fallback; the scope records decide what
    every pre-lab offer shows. Every key in
    :data:`DELEGATED_NAMES_KEYS` reaches its reader inside a containment that
    already falls back — a completer's own ``isinstance`` for most of them,
    ``otto cache info``'s own reader for ``host_drops``, the shim's broad
    ``except``-and-hand-over for ``projects`` and ``links`` (see that
    constant's own note) — so re-checking them here would be a second
    spelling of a rule that already has one.

    Each is checked by its own validator in
    ``otto.config.completion_cache.NAMES_KEYS``, the one the wall applies, and
    so DEEP, not just ``isinstance(list)``: ``["plug", "x"]`` is a list, and
    every consumer of the rows immediately calls ``.get("name")`` on its items;
    a row's scope fields and the scope records pass the
    :mod:`otto.pre_lab_scope` validators the shim reads through.

    The ``shim`` section is read in the same open as an optional one
    (:func:`~otto.config.completion_cache.read_sections`): its digest is
    composed from the ``names`` digest, so it costs no file operation, and
    when it is not servable the views are ``None`` and ``names`` is served
    alone. The views are not checked here: their one reader,
    ``HostGroup``'s view lookup, checks each shape it reads.
    """
    from ..config.cache_sections import SHIM_SECTION
    from ..config.completion_cache import names_key_valid, read_sections

    payloads = read_sections(projects, ["names"], optional=[SHIM_SECTION])
    if payloads is None:
        return None
    payload = payloads["names"]
    if not all(names_key_valid(payload, key) for key in RAW_ITERATED_NAMES_KEYS):
        return None
    tree = payloads.get(SHIM_SECTION, {}).get("tree")
    views = tree.get("host_classes") if isinstance(tree, dict) else None
    return CachedNames(payload, views if isinstance(views, dict) else None)


def render_crash(exc: BaseException) -> None:
    """Print *exc* to stderr as the Rich traceback of a crash, with every frame's locals.

    The CLI's only crash printer, called from :func:`entry`'s last ``except``
    leg; the rendering is :func:`otto.logger.formatters.print_crash_traceback`,
    beside the suppress list and the console width it uses. Typer's own
    excepthook cannot do this: it builds its own suppress list, with no
    setting to extend it.
    """
    from ..logger.formatters import print_crash_traceback

    print_crash_traceback(exc)


def record_one_line_failure(exc: BaseException, line: str) -> None:
    """Keep the frames of a failure the console shows as the one line *line*.

    For an ``except`` leg that renders a failure as one line: the frames are
    demoted, not destroyed. Both log files get *line* and the traceback, with
    every frame's locals, whatever the log level
    (:func:`~otto.logger.management.record_command_failure`), and the console
    shows the frames too when logging at DEBUG
    (:func:`print_traceback_if_debug`). Every leg that demotes a traceback
    calls this, so the files never lose frames the console hid.
    """
    print_traceback_if_debug()
    from ..logger.management import record_command_failure

    record_command_failure(exc, line)


def print_traceback_if_debug() -> None:
    """Print the exception being handled to stderr, only when logging at DEBUG.

    The console half of :func:`record_one_line_failure`: the frames are
    demoted, not destroyed, because the maintainer chasing a failure that
    should not have happened needs them.

    Both spellings of the one knob count: ``_root_log_level`` is what the root
    callback actually resolved (the flag, or ``OTTO_LOG_LEVEL`` through
    Typer's ``envvar=``), and the environment is read as well for the case
    where the callback never got to run, which is also the case where nothing
    has installed a handler.

    Printed straight to stderr rather than through ``logger.debug``: a
    traceback is not log text. The console handler folds at the console
    width, and frames carry significant leading whitespace. The raw write also works where no
    handler was ever installed.
    """
    if "DEBUG" in (
        (_root_log_level or "").upper(),
        os.environ.get(LOG_LVL_ENV_VAR, "").upper(),
    ):
        import traceback

        traceback.print_exc()


def write_completion_cache(
    projects: "list[Project]",
    *,
    digests: "dict[str, str] | None" = None,
    tainted: bool = False,
) -> None:
    """Write the completion cache for *projects* from what this process has registered.

    Every registered section (``otto.config.cache_sections.SECTIONS``) is
    collected by its own collector, over one set of the CLI's collectors
    (``_completion_collectors``), and the payloads are written in one atomic
    update (``otto.config.completion_cache.write_sections``): the write and
    the sections hold one definition of each payload. :func:`entry` calls it
    after a bootstrap that found the cache stale; *digests* are the section
    digests that check computed (``None`` recomputes them) and *tainted*
    marks a write after a contained bootstrap error. An ``OSError`` from the
    write propagates.
    """
    from ..config.cache_sections import SECTIONS
    from ..config.completion_cache import write_sections

    cli = _completion_collectors(projects)
    payloads = {section.name: section.collect(projects, cli) for section in SECTIONS}
    write_sections(projects, payloads, tainted=tainted, digests=digests)


def _completion_collectors(projects: "list[Project]") -> "CliCollectors":
    """Return the CLI's walks of its own command tree, for a completion-cache rebuild.

    ``otto.config`` writes the cache but never imports the CLI, so :func:`entry`,
    the cache's writer, takes the walkers, the root app and the dispatch key from
    here and hands them to every one of the cache's sections
    (``otto.config.cache_sections.SECTIONS``), each collected by its own
    collector.

    The candidates are described once per returned instance: the ``names``
    section stores them and every leaf of the ``shim`` section's tree names
    the uses that cover it (``otto.cli.invoke.covering_uses``) by index into
    that same list, so one write's two sections cannot disagree.

    The two scope seams answer from the registries by dispatch's own readers,
    over every one of *projects*: an entry's owners are a root verb's
    (``otto.cli.invoke.registered_root_admission``) or an instruction's
    (``otto.cli.invoke.registered_instruction_admission``), the very readers
    the live menus ask, and whether it is scoped is
    ``otto.cli.invoke.leaf_is_scoped`` with the root command's spec.
    Instruction rows, command rows and tree nodes all ask them
    (``CliCollectors.entry_scope``).
    """
    from ..config.cache_sections import CliCollectors, EntryPath
    from ..instruction_catalog import INSTRUCTION_GROUP
    from ..params import Registration
    from .invoke import (
        covering_uses,
        leaf_is_scoped,
        recorded_registrations,
        registered_instruction_admission,
        registered_root_admission,
    )
    from .registry import (
        CLI_COMMANDS,
        collect_cli_commands,
        collect_current_commands,
        collect_option_candidates,
    )

    described: list[dict[str, Any]] = []
    among: list[Registration] = []

    def option_candidates() -> dict[str, Any]:
        if not described:
            described.append(collect_option_candidates())
            among.extend(recorded_registrations(described[0]["uses"]))
        return described[0]

    def leaf_candidates(cmd: Any, ctx: Any) -> list[int]:
        option_candidates()
        return covering_uses(cmd, ctx, among)

    def node_admission(path: EntryPath) -> "InstructionAdmission | None":
        if len(path) == 1:
            return registered_root_admission(path[0])
        if path[:-1] == (INSTRUCTION_GROUP,):
            return registered_instruction_admission(path[-1], projects)
        return None

    def node_scoped(path: EntryPath, callback: object) -> bool:
        spec = CLI_COMMANDS.peek(name=path[0]) if path and path[0] in CLI_COMMANDS else None
        return leaf_is_scoped(spec, callback)

    return CliCollectors(
        instructions=collect_current_commands,
        commands=collect_cli_commands,
        app=app,
        pending_key=PENDING_SUBCMD_ARGS_KEY,
        option_candidates=option_candidates,
        leaf_candidates=leaf_candidates,
        node_admission=node_admission,
        node_scoped=node_scoped,
        builtin_markers=_builtin_marker_names,
    )


def _builtin_marker_names() -> list[str]:
    """Return otto's own pytest marker names, sorted, for the cache's ``builtin_markers``."""
    from ..suite.markers import OTTO_MARKERS

    return sorted(OTTO_MARKERS)


def entry(cache_stale: bool = False) -> None:
    """Console-script entry: composition root, then the Typer app.

    Completion invocations and the ROOT HELP SCREEN take the cache fast path
    (zero user code); everything else runs :func:`otto.bootstrap.bootstrap`
    before argv parsing so registered third-party commands exist when the root
    group is consulted. Contained user-code failures print one framed warning
    line each; real command dispatch fails loud in the invoke preamble. Project
    test files are not part of that bootstrap, and a cache rebuild never
    reads them: test names come only from pytest's collections, which write
    the per-file test tables.

    Root help is served from the ``names`` section alone
    (:data:`ROOT_HELP_ARGV`): the screen is a list of command names and their
    one-line helps, which the init trees determine. On
    any miss it falls through to the same full bootstrap every other
    invocation runs, so a cold cache still lists third-party commands.

    Root help and completion are also the ONLY paths that check the cache's
    validity and rebuild it on a miss. Every other invocation bootstraps and
    dispatches without touching the completion cache at all — no read, no
    validity check, no write: that check stats every key path, and a
    command that never consults the cache has no business paying for it.

    *cache_stale* is set by the bash shim when it handed this TAB over
    because the cache itself is stale. The names fast path is then skipped,
    so this invocation bootstraps and rebuilds, and the next TAB is answered
    by the shim again.
    """
    import contextlib

    from .. import bootstrap as bs
    from ..config.completion_cache import (
        DUMP_TESTS_ENV_VAR,
        DUMP_TESTS_LIVE,
        discard_collect_refresh_request,
        is_completion_mode,
        spawn_requested_refresh,
    )
    from ..registry import get_completion_names, set_completion_names

    if os.environ.get(DUMP_TESTS_ENV_VAR):
        # The collect child, spawned by a test-name completer: it seeds or
        # refreshes the per-file test tables and prints nothing (collection
        # never runs inside the completer, whose stdout is the shell's). It
        # bootstraps as `otto test` does (libs on the path, init modules
        # imported), so it collects what a run would, but only once it holds
        # the collect lock and its deadline is armed. Any failure exits
        # non-zero with the cooldown stamped, so the next TABs neither wait
        # nor spawn again for a while; the waiting parent answers what the
        # tables hold.
        #
        # With DUMP_TESTS_LIVE (the cache is off), the child is the live mode
        # instead: it stores nothing and prints the names and markers for its
        # waiting parent, of only the projects at the roots it was given.
        code = 1
        try:
            from ..config.collected_tests import collect_child_main, live_collect_main
            from ..config.completion_cache import live_collect_roots
            from ..suite.run import _refresh_tables

            def load() -> "list[Project]":
                return bs.bootstrap().projects

            if os.environ[DUMP_TESTS_ENV_VAR] == DUMP_TESTS_LIVE:
                code = live_collect_main(load, _refresh_tables, roots=live_collect_roots())
            else:
                code = collect_child_main(load, _refresh_tables)
        except Exception as exc:  # noqa: BLE001 — the child reports by exit code and cooldown only
            with contextlib.suppress(Exception):
                from ..config.completion_cache import stamp_collect_cooldown

                stamp_collect_cooldown(f"{type(exc).__name__}: {exc}")
        raise SystemExit(code)

    completion = is_completion_mode()
    # A TAB's stdout is the shell's: from here to exit, what user code prints
    # (an init module on import or at exit, a completer during the TAB) goes
    # to /dev/null, and only the words click writes reach the shell. The
    # completers run under QuietCompletionGroup's discarded stdout.
    with contextlib.ExitStack() as answer:
        shell = None
        if completion:
            from ..utils import answer_channel

            shell = answer.enter_context(answer_channel())
            discard_collect_refresh_request()
        reads_cache = completion or sys.argv[1:] in ROOT_HELP_ARGV
        if completion and not cache_stale:
            # Completion must never traceback into the shell: any discovery
            # failure just leaves the cache unset and falls through to the
            # slow path below.
            #
            # The `names` section: every completion source except `otto test`'s
            # NAMES and `-m` is served from it. Those two read each project's test
            # table (`otto.config.collected_tests.completion_view`), when they
            # need it, so `otto ho<TAB>` never looks at the test tree.
            #
            # Through `_cached_names_payload`, exactly as root help does: the
            # `suppress` above covers the READ, and nothing else — the payload it
            # installs is consumed later, inside click, where a malformed
            # `commands` list would traceback into the shell rather than fall
            # through to the slow path.
            with contextlib.suppress(Exception):
                from ..config.project import discover

                set_completion_names(*(_cached_names_payload(discover().projects) or (None,)))
        elif not completion and sys.argv[1:] in ROOT_HELP_ARGV:
            # Root help: the same names, the same reader, contained the same way —
            # a broken cache must cost a full load, not a traceback in front of
            # the help screen. Completion never reaches this branch: its argv
            # tail (`sys.argv[1:] == []`) coincides with a root-help tail, but a
            # bash TAB is never the root help screen.
            with contextlib.suppress(Exception):
                from ..config.project import discover

                set_completion_names(*(_cached_names_payload(discover().projects) or (None,)))

        if get_completion_names() is None:
            # The command's bootstrap requirement: an init-free command is
            # dispatched over the discovered projects, no init module imported.
            # Completion and root help name no command here (their words are
            # empty or a help flag), so they compose everything.
            spec = None if completion else dispatched_spec(sys.argv[1:])
            try:
                from .invoke import composition_for

                result = composition_for(spec)
            except (FileNotFoundError, ValueError, bs.BootstrapError) as e:
                # Env-level discovery failure (bad OTTOPATH / OTTO_* values;
                # pydantic validation errors are ValueErrors): nothing user-specific
                # can load, so there is no degraded help worth rendering — fail
                # loud but CLEAN (one line, no traceback). Per-project config-data
                # errors never reach here: discover() contains a settings file
                # that will not parse, and bootstrap() records a bad [os_profiles]
                # table as that project's load error, as it does a failed init module.
                #
                # BootstrapError joins them for the ONE variety bootstrap raises
                # instead of containing: ``ProjectScopeError``, a project that
                # registered providers without declaring the labs it applies to.
                # That refusal is a message the user is meant to act on — it names
                # the project and prints the TOML block to paste — and a traceback in
                # front of it is noise, not information.
                typer.echo(f"error: {e}", err=True)
                raise SystemExit(1) from e
            _emit_bootstrap_findings(result, completion=completion)
            # From here a resilient resolution judges a group's entries too (the
            # rebuild's walk below, a TAB's parse), quietly under a TAB.
            _set_resilient_judging(completion)
            answer.callback(_set_resilient_judging, None)
            if not completion:
                # From here a registration is judged when it is made. Never
                # under a TAB: a TAB never fails, and its lazy imports may register.
                from functools import partial

                from ..params import set_entry_checker
                from .registry import refuse_bad_entries

                set_entry_checker(partial(refuse_bad_entries, group_of=_resolved_command))
                # Cleared however the invocation ends, the answer's stack unwinding.
                answer.callback(set_entry_checker, None)

            # Only the paths that READ the cache refresh it. Validating it stats
            # every key path, and an ordinary command would pay that on every
            # invocation for a cache it never consults: a round trip per file on
            # a network filesystem. Completion and root help are the readers; a
            # stale bash TAB reaches here with cache_stale set.
            #
            # Writability first: it costs no key-set stats, and when no entry could
            # be stored (the cache is off, an inventory with no stable fingerprint)
            # the validity check is skipped too. Off bypasses the cache and deletes
            # nothing: old files stay until `otto cache clear` / `prune`.
            if reads_cache and _cache_is_writable(result.projects):
                from ..config.completion_cache import cache_is_stale
                from ..config.corpus_snapshot import corpus_snapshot

                # The validity check and the shim's stat triples ask about the same
                # key paths; the scope makes that one stat per path.
                with corpus_snapshot():
                    # Filled by the validity check, consumed by the write: each
                    # section's key set is hashed at most once per invocation, and
                    # the scope makes each path's stat one syscall.
                    section_digests: dict[str, str] = {}
                    if cache_is_stale(result.projects, digests=section_digests):
                        with contextlib.suppress(OSError):
                            write_completion_cache(
                                result.projects,
                                digests=section_digests,
                                # A contained bootstrap error means registration did not
                                # finish, so what was just collected is a PARTIAL picture
                                # of this workspace. Storing it untainted would serve that
                                # partial answer from every later `--help` and TAB until
                                # the TTL — and not even then in practice, because the
                                # broken file's stats are stable until someone edits it,
                                # so the digest never moves. Written-but-never-served is
                                # what keeps the next run on the full path, where the
                                # framed warning is printed again.
                                #
                                # Both sections, not just `names`. The taint is about the
                                # WORKSPACE the collect ran against, and `errors` carries
                                # discovery failures too: a project whose `settings.toml`
                                # will not parse is absent from `result.projects` entirely,
                                # so its instructions are missing from `names` and its
                                # test table from the shim's `tables`.
                                tainted=bool(result.errors),
                            )

        from ..errors import OttoError
        from .invoke import print_error, record_entered_argv, render_instrumentation_refusal

        record_entered_argv(sys.argv)
        try:
            with contextlib.redirect_stdout(shell) if shell else contextlib.nullcontext():
                app()
        except OttoError as e:
            # THE BOUNDARY FRAME. Every exception otto defines is a sentence
            # written for the person who typed the command — it names the host,
            # the project, the file to edit. A leaf that forgets to catch its own
            # therefore does not merely look untidy: the message the taxonomy
            # exists to deliver arrives buried under a stack trace of otto's
            # internals, and the reader's takeaway is "otto crashed".
            #
            # Leaves still catch what they can say something BETTER about (a usage
            # hint, a different exit code); this is the floor under the ones that
            # do not, so a new pattern-walking command cannot ship with a traceback
            # for its empty-selection case the way `otto monitor` and `otto cov`
            # both did.
            #
            # Deliberately NOT a bare `except Exception`: anything that is not an
            # OttoError is either click's own control flow (SystemExit, Exit,
            # ClickException — none of them subclasses) or a genuine bug, and a
            # bug's traceback is the most useful thing otto can print about it.
            #
            # The stack is not DESTROYED, only demoted: an OttoError raised from
            # somewhere it has no business being is a bug, and the maintainer
            # chasing it needs the frames. Debug logging prints them, and both log
            # files always keep them. The files take the FULL message: a coverage
            # refusal's plain verdict listing lives in `str(e)`, and a log file
            # cannot hold the table the console gets instead.
            record_one_line_failure(e, f"error: {e}")
            # A coverage refusal carries its per-product verdicts as structure as
            # well as text; on a console those render as the rounded table and the
            # error line keeps only the headline. Here rather than in a leaf
            # because `otto test --cov` raises it from inside `run_tests`, which
            # the leaf deliberately does not catch — this frame is the one place
            # every coverage-running verb passes through. Anything else comes back
            # as its own full message, unchanged.
            print_error(f"error: {render_instrumentation_refusal(e)}")
            raise SystemExit(1) from e
        except BaseException as e:
            # A crash, an Exception or a leaked `asyncio.CancelledError` alike: the
            # same failure goes to both log files, written as soon as the logging
            # listener reaches it, and `render_crash` prints it once on stderr
            # (Typer's own pretty traceback is off) before the exit status 1.
            #
            # The three exits that are not failures pass untouched. Click's own
            # control flow never lands here as anything else: in standalone mode a
            # usage error, `typer.Exit`, `--help` and Ctrl-C all leave `app()` as
            # SystemExit, and an interrupt otto raises itself is a
            # KeyboardInterrupt.
            if isinstance(e, (SystemExit, KeyboardInterrupt, GeneratorExit)):
                raise
            from ..logger.management import record_command_failure

            record_command_failure(e, f"uncaught {type(e).__name__} ended the command")
            render_crash(e)
            raise SystemExit(1) from e
        finally:
            # The record belongs to this invocation: an in-process caller that
            # drives the app next (a test, an embedding) must not inherit it.
            record_entered_argv(None)
            if completion:
                # After the answer is printed: a completer that answered from a
                # table with moved files asked for the refresh behind it.
                spawn_requested_refresh()
