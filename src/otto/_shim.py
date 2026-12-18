"""Console-script entry: answer trivial invocations without importing the CLI.

otto's framework import graph costs ~2400 path syscalls, paid at MODULE IMPORT
— before ``otto.cli.main.entry`` runs a line. Skipping bootstrap inside
``entry`` cannot remove that, because the entry module IS the cost. Moving the
entry point earlier is the only thing that does.

Lives at ``otto._shim``, outside the command package it decides whether to
load. ``otto/__init__.py`` is PEP-562 lazy, so this module's import costs
almost nothing; the 440-module graph arrives only with ``otto.cli.main``.

Both entry paths route here — the ``otto`` console script (``pyproject.toml``'s
``[project.scripts]``) and ``python -m otto`` (``otto/__main__.py``). One fast
path, so the two cannot diverge.

A third trivial invocation is answered here too: a bash TAB
(``_OTTO_COMPLETE=complete_bash``), served from the completion cache by
``otto._shim_complete.answer_or_reason`` when the cache validates (the
shim-completion spec). Nothing is written to stdout before that decision is
made — the same rule the resolver itself follows. When the cache itself is what
failed (not merely a TAB the shim does not model), the outcome's ``stale`` flag
rides along to ``entry()`` so THIS TAB repairs the cache and the next one is
answered from here again. A test-name TAB answered from a table whose files
moved starts the collect child detached, after its answer is written.

``otto skill ...`` is dispatched here as well, to ``otto.cli.skill`` alone: it
installs files the wheel ships, so it must run when no project loads.

Imports nothing from otto at module scope.
"""

# Spec: docs/superpowers/specs/2026-09-04-shim-completion-design.md

import os
import sys

NON_TTY_COLUMNS = 200
"""The width the CLI renders at when no terminal is attached and ``COLUMNS`` is unset."""

NON_TTY_LINES = 25
"""The height given beside :data:`NON_TTY_COLUMNS`: Rich's own fallback, so nothing else changes."""


def _default_columns(
    environ: "dict[str, str]", stdout_columns: "int | None", other_columns: "int | None"
) -> "str | None":
    """Return the value ``COLUMNS`` should hold for the CLI's run; ``None`` means unset.

    *stdout_columns* is stdout's width when it is a usable terminal, and
    *other_columns* the width of stdin or stderr when one is. In order:

    1. a usable ``COLUMNS`` (ASCII digits, at least 1) is kept, whatever the
       descriptors are;
    2. an unusable one is dropped, so ``COLUMNS=0`` never reaches a consumer;
    3. a terminal on stdout sets nothing: Rich and ``shutil`` see it;
    4. else a terminal on stdin or stderr gives its width;
    5. else no terminal gives :data:`NON_TTY_COLUMNS`.
    """
    from ._terminal import usable_columns

    if usable_columns(environ.get("COLUMNS")) is not None:
        return environ["COLUMNS"]
    if stdout_columns is not None:
        return None
    if other_columns is not None:
        return str(other_columns)
    return str(NON_TTY_COLUMNS)


def _default_lines(
    environ: "dict[str, str]", stdout_lines: "int | None", other_lines: "int | None"
) -> "str | None":
    """Return the value ``LINES`` should hold for the CLI's run; ``None`` means leave it as it is.

    Under a forced terminal (``FORCE_COLOR``, ``TTY_COMPATIBLE=1``, or Typer's
    ``GITHUB_ACTIONS`` and ``PY_COLORS``) with ``TERM=dumb``, Rich renders
    80x25 and ignores ``COLUMNS`` unless ``LINES`` is a number too. So
    wherever ``COLUMNS`` is the width (stdout is not a terminal), ``LINES`` is
    given beside it. The arguments mirror :func:`_default_columns`'s. In order:

    1. a terminal on stdout leaves ``LINES`` alone: Rich sees the terminal;
    2. a usable ``LINES`` (as :func:`~otto._terminal.usable_columns` reads it)
       is kept;
    3. else a terminal on stdin or stderr gives its height;
    4. else no terminal gives :data:`NON_TTY_LINES`.
    """
    from ._terminal import usable_columns

    if stdout_lines is not None:
        return None
    if usable_columns(environ.get("LINES")) is not None:
        return environ["LINES"]
    if other_lines is not None:
        return str(other_lines)
    return str(NON_TTY_LINES)


def _apply_columns_default() -> None:
    """Read the descriptors and set ``COLUMNS`` and ``LINES`` per their two policies.

    ``COLUMNS`` is :func:`_default_columns`'s, ``LINES`` :func:`_default_lines`'s.
    """
    from ._terminal import first_usable_terminal_size, usable_terminal_size

    stdout = usable_terminal_size(1)
    # Stdin before stderr: Rich's own probe order. Stdout is step 3's alone.
    other = first_usable_terminal_size((0, 2))
    environ = dict(os.environ)
    value = _default_columns(
        environ,
        None if stdout is None else stdout.columns,
        None if other is None else other.columns,
    )
    if value is None:
        os.environ.pop("COLUMNS", None)
    else:
        os.environ["COLUMNS"] = value
    lines = _default_lines(
        environ,
        None if stdout is None else stdout.lines,
        None if other is None else other.lines,
    )
    if lines is not None:
        os.environ["LINES"] = lines


def _drop_script_dir() -> None:
    """Take the console script's own directory off ``sys.path``.

    A console script runs with its directory (the venv's ``bin/``) at
    ``sys.path[0]``, so every top-level import that lives elsewhere costs a
    stat there first: about a hundred per command, each a round trip when the
    venv is on NFS. Nothing otto imports lives in ``bin/``. CPython resolves
    the script's symlinks before it computes that entry, so both sides are
    compared resolved. Under ``python -m otto`` the entry is the working
    directory instead, which a user may rely on, and it does not match.
    """
    if sys.path and sys.argv and sys.argv[0]:
        script_dir = os.path.dirname(os.path.realpath(sys.argv[0]))
        if os.path.realpath(sys.path[0]) == script_dir:
            del sys.path[0]


def main() -> None:
    """Answer ``--version``, a bash TAB or ``otto skill`` here; else hand off to the full CLI."""
    _drop_script_dir()

    # Exact match, never membership: `otto host put --version` is a real
    # subcommand invocation that needs the registry.
    if sys.argv[1:] == ["--version"]:
        from .version import get_version

        # Builtin print, not rich's — and the two are NOT interchangeable:
        # rich's ReprHighlighter colourises a version string on a TTY, so the
        # same binary would disagree with itself depending on which path
        # answered. `otto.cli.main.version_callback` carries the full
        # rationale and prints plainly for the same reason. Importing rich
        # here would also pay back the cost this module exists to avoid.
        # T201 exists to keep LIBRARY code off stdout; this module is the
        # console script itself, and stdout is its entire contract.
        print(f"otto version: {get_version()}")  # noqa: T201
        raise SystemExit(0)

    cache_stale = False
    if os.environ.get("_OTTO_COMPLETE") == "complete_bash":
        # A bash TAB: answered from the completion cache by the standard
        # library alone when the cache validates
        # (docs/superpowers/specs/2026-09-04-shim-completion-design.md);
        # anything else falls through to the full path below, which is always
        # right.
        from ._shim_complete import answer_or_reason, spawn_refresh

        environ = dict(os.environ)
        outcome = answer_or_reason(environ)
        cache_stale = outcome.stale
        text = None if outcome.items is None else "\n".join(outcome.items)
        if text is not None:
            try:
                # What Typer's echo of comp.complete() prints: the values joined
                # by newlines, plus one trailing newline.
                sys.stdout.write(text + "\n")
                sys.stdout.flush()
            except UnicodeEncodeError:
                # An ASCII-configured stdout (no PEP 538/540 coercion) and a
                # non-ASCII candidate: click's echo degrades with
                # errors="replace" where this would traceback into the user's
                # shell mid-TAB. TextIOWrapper encodes before it buffers, so
                # NOTHING was written and the full path below can answer the
                # same TAB the way click does.
                pass
            else:
                if outcome.refresh is not None:
                    # A test-name TAB answered from a table with moved paths: the
                    # collect child re-reads them, started only now that the
                    # shell has its answer, and never waited for.
                    spawn_refresh(outcome.refresh, environ)
                raise SystemExit(0)

    # pydantic looks for its plugins on the first model build by opening
    # every installed distribution's entry_points.txt: one file operation per
    # installed package, each a network round trip when the venv is on NFS.
    # otto ships no pydantic plugin and uses none, so the CLI turns the scan
    # off before anything can build a model. It is set here, not in
    # `otto/__init__.py`, so library use of otto never changes the caller's
    # environment; every process the CLI starts inherits it. setdefault
    # keeps a value the user already set: an empty PYDANTIC_DISABLE_PLUGINS
    # turns the plugins, and the scan, back on.
    os.environ.setdefault("PYDANTIC_DISABLE_PLUGINS", "__all__")

    # The CLI's width: with no terminal attached and no usable COLUMNS, Rich,
    # Typer and pytest all fall back to 80 columns, cutting tables, help and
    # test summaries. The CLI sets COLUMNS for its run instead (a usable value
    # the user set is kept; an unusable one is dropped). It is set here, not
    # in `otto/__init__.py`, so library use of otto never changes the caller's
    # environment, and every process the CLI starts inherits it, as it would
    # under `export COLUMNS=200`. It is a launch-time snapshot: a later
    # resize of a terminal on stdin or stderr is not followed. THE ORDER IS
    # LOAD-BEARING: Rich reads COLUMNS once, in `Console.__init__`, so this
    # runs before the CLI graph can build its first console.
    _apply_columns_default()

    # `otto skill` installs files that ship in the wheel; it needs no project,
    # and the agent fixing a project that fails to load is the one that runs
    # it. So it is answered here, before the full CLI bootstraps every project
    # on OTTOPATH: no project, and no project code, is ever imported for it.
    # Exact first word, like --version: `otto --lab x skill` takes the full path.
    if sys.argv[1:2] == ["skill"]:
        from .cli.skill import run_standalone

        run_standalone(sys.argv[2:])

    from .cli.main import entry

    # The console script owns its process, so `entry` may set the startup
    # heap aside for the command's collections
    # (`otto.cli.main._set_startup_heap_aside`). Said here, never decided in
    # `entry`: a caller that runs `entry()` inside its own process keeps its
    # collector as it was.
    entry(cache_stale=cache_stale, owns_process=True)
