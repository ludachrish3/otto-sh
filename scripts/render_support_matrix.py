"""Render the host conformance results page, the host families page and the command contract pages.

Run from the root of the checkout::

    uv run python -m scripts.render_support_matrix           # write the pages
    uv run python -m scripts.render_support_matrix --check   # report only, write nothing

(``-m`` and not a path, so that the ``tests`` imports below resolve.)

The conformance page has two tables of one shape, a promise by a kind of host. What is expected
comes from the tree alone (``tests/conformance/expected.toml``, through ``_promise.py``); what was
measured comes from one run's results file (``scripts/conformance_results.py``), which a release
carries and no commit does. :data:`VOICE` is how each promise is said to a reader. The other pages
are declarations of the tree, committed and compared byte for byte.
"""

import argparse
import ast
import functools
import json
import os
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast, get_args

from scripts.conformance_results import FAILED, NOT_ASKED, NOT_COVERED, REFUSED, WORKED
from scripts.docs_build_stamp import BuildStamp, build_stamp
from scripts.release_bed import RESULTS_FILE
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.support_matrix import (
    CONTAINERS,
    SURFACES,
    discover_contracts,
    row_of,
)
from tests.conformance._entry import entries_declared
from tests.conformance._nc_rungs import NETCAT

if TYPE_CHECKING:
    # The product is reached at RUNTIME only from inside the two functions that
    # need it, for the ``sys.path`` reason the module docstring gives; these are
    # for the annotations alone.
    from collections.abc import Callable, Collection, Sequence
    from enum import Enum

    from otto.host.capability_grid import HostCapabilities, HostFamily
    from otto.host.command_frame import CommandFrame
    from otto.host.limitation import Limitation
    from otto.result import CommandResult
    from tests.conformance._expected import Entry
    from tests.conformance._promise import PromisedItem, RoutePromise
    from tests.conformance._resolved import ResolvedCell

RESULTS_VARIABLE = "OTTO_CONFORMANCE_RESULTS"
"""Names the results file whose table the page shows: a release's offline documentation sets it."""

PAGE_PATH = CHECKOUT_ROOT / "docs" / "architecture" / "support-matrix.md"
"""The rendered page.

GIT-IGNORED and regenerated on every Sphinx build (``docs/conf.py``'s
``builder-inited`` hook, beside ``_generate_docs_media``), the same standing
``docs/_static/generated/`` has. Committing it would put a second copy of every verdict
in the tree, and the copy that goes stale is the one nothing runs.
"""

FAMILIES_PAGE_PATH = CHECKOUT_ROOT / "docs" / "cli" / "host" / "families.md"
"""The rendered host-families page.

COMMITTED, unlike :data:`PAGE_PATH`, and for the opposite reason. Its source is
the tree itself -- the ``capabilities`` declaration on each host class -- so a
reader of the repository can see the promise without building the docs, and
``tests/unit/test_support_matrix.py`` re-renders it and compares byte for byte,
so a declaration edited without regenerating this page reds. It carries no
date and no measurement, which is what makes a byte comparison meaningful.
"""

COMMAND_CONTRACTS_DIR = CHECKOUT_ROOT / "docs" / "command-contracts"
"""The rendered command contract pages: ``index.md``, the overview, and one page per command.

The pages are :func:`render_command_contracts`' answer; which entry goes on
which page is :data:`ENTRY_VOICE`. COMMITTED, for the reason
:data:`FAMILIES_PAGE_PATH` is: their sources are the tree's own declarations
(the ``entries`` marker on each command contract, and every
:class:`~otto.host.limitation.Limitation` on a built-in frame, session or
console setting), they carry no date and no measurement, and
``tests/unit/test_support_matrix.py`` compares them byte for byte.
"""


@dataclass(frozen=True)
class Branch:
    """A narrower form of a surface's promise, on the cells it holds for.

    A command page prints each one under "Where a device gets a narrower promise".
    """

    when: "Callable[[ResolvedCell], bool]"
    """Whether it is this form that holds on a cell the contract is asked of."""

    capability: str
    """The verb phrase completing "you can ...", without the exception :attr:`declared_by` names."""

    declared_by: str = ""
    """The declaration behind it, as ``module:attr.path``
    (``otto.host.command_frame:ZephyrFrame.exact_output``); empty where none is. It must resolve
    to a :class:`~otto.host.limitation.Limitation` (:func:`declaration_problems`), whose own
    ``affects`` and ``reason`` :func:`branch_capability` appends."""

    kinds: "tuple[str, ...]" = ()
    """The cell kinds (:data:`HOST_KIND_VOICE`'s keys) it holds on, where they name the device."""

    where: str = ""
    """The devices it covers, in a reader's words, where neither of the other two says it."""


@dataclass(frozen=True)
class Unproven:
    """One part of a surface's promise its contract runs on no device, in a reader's words.

    For a contract whose arms run on every host but not every arm on every
    host: the page says it as a numbered note, as a domain's narrowing does.
    """

    short: str
    """The few words the promise table's **Not checked** cell carries."""

    text: str
    """The note's full sentence, with the reason and what checks it instead."""

    kinds: "list[str]" = dataclass_field(default_factory=list)
    """The host kinds (:data:`HOST_KIND_VOICE` keys) the note is about; empty for every host.

    An entry that reaches none of them does not carry the note."""

    entries: "tuple[str, ...]" = ()
    """The entries whose page says the part this is about; empty for every entry."""


@dataclass(frozen=True)
class Voice:
    """How to say one surface's promise to someone holding a device."""

    narrowed: str
    """Why the contract leaves out the devices outside its domain.

    Held to the rule it explains (:func:`narrowing_mismatch`): each code token must appear in the
    contract's ``applicable_cell``, and one must be something that function's body reads."""

    capability: str = ""
    """A verb phrase completing "you can ...": the promise where no :attr:`branches` form holds.
    Empty where no page prints one: of a transfer, and where each entry has its own words."""

    reader_narrowed: str = ""
    """:attr:`narrowed` for a first-time user, on the command contract page, where
    the suite's own vocabulary means nothing; empty when :attr:`narrowed` already
    reads plainly. Not pinned to the domain rule's tokens, as :attr:`narrowed` is:
    it is the same fact, rewritten, beside the clause that is pinned, so a change
    to the rule meets both (:func:`reader_narrowed`)."""
    entry_capabilities: "dict[str, str]" = dataclass_field(default_factory=dict)
    """:attr:`capability` as the page of one entry says it, by entry, where the entry's items
    ask only a part of it: a page promises through an entry what is checked through it."""
    reader_entry_narrowed: "dict[str, str]" = dataclass_field(default_factory=dict)
    """Why the domain drops an ENTRY on hosts that entry reaches, for the same reader, by entry;
    one not here has :attr:`reader_narrowed`'s reason (:func:`reader_entry_narrowed`)."""
    unproven: "list[Unproven]" = dataclass_field(default_factory=list)
    """The parts of the promise the contract proves on no device, each a note on the page."""
    gaps: "tuple[str, ...]" = ()
    """The :data:`~otto.host.userland.GAPS` records (by ``surface``) that break this
    promise on some device. A known failure of the row links to them
    (:func:`known_failure_lines`)."""
    branches: "tuple[Branch, ...]" = ()
    """The narrower forms of :attr:`capability`, at most one on any cell."""
    unpaged_not_checked: "tuple[str, ...]" = ()
    """Where the promise is not checked through an entry that has no command page
    (:func:`unpaged_entry_paragraphs`), in a reader's words: what the hosts the
    suite reaches cannot show, beside the hosts it does check, which are read from
    the suite. Each sentence names the reason and, where one is filed, its issue."""


_LOGIN_LANDS = (
    "log in to a host with `otto host <id> login`, also with `--user` naming a user the host "
    "reaches, and land in a shell that is that user: asking who you are answers that user"
)

_LOGIN_FILE_REFUSED = (
    "for a different user who is not root, a file that only the account you connected as may "
    "read is refused to that user"
)

_LOGIN_DENIED = (
    "`--user` naming a user whose own login the server refuses is denied by name, and otto "
    "starts no `su` in its place"
)

_IDENTITY_LOGIN = f"{_LOGIN_LANDS}, and, {_LOGIN_FILE_REFUSED}; {_LOGIN_DENIED}"

KNOWN_GAPS_HEADING = "Known gaps (not device limitations)"
"""The heading over an entry's known failures, on its command page and under its promise."""

_ON_A_CONSOLE = (
    "a named session there would be a second connection to a console that serves one client"
)
"""Why no named session is asked on a console that serves one client."""


def _identity_capability(ways: str) -> str:
    """Say what the identity contract promises of a command sent as another user by *ways*."""
    return (
        f"send a command as another user -- with {ways}, or as root with `sudo=True` -- and have "
        "it run as "
        "that user: asking who it runs as answers that user, a file only the login may "
        "read is refused to that user and read once anyone may read it, and a file only "
        "root may read is read as root; `sudo=True` with a second user's name runs as root "
        "with that user as `SUDO_USER`, or is refused where sudo refuses that user. "
        '`user="root"` runs '
        "as root where the host declares a password for root. A user whose own login the server "
        "refuses is denied by name: the call does not go through root or `su`, and the next "
        "command answers as the login"
    )


_IDENTITY_CAPABILITY = _identity_capability(
    "`user=`, inside `as_user()`, on a named session after `switch_user`"
)
"""What the identity contract lets a page say where the host has another user to reach, of every
entry together."""

_IDENTITY_OF_A_CALL = _identity_capability("`user=`, inside `as_user()`")
"""The same of `run` and `exec`, whose items name the user on the call or around it."""


def _hidden_frame_capability(ways: str) -> str:
    """Say what the hidden-frame contract promises of a command run as another user by *ways*."""
    return (
        f"run a command as another user -- {ways}, with `sudo=True`, or as a user reached "
        "through a "
        "login proxy -- and read its output with none of otto's markers in it, on the "
        "console or in `console.log` and `verbose.log`"
    )


_HIDDEN_FRAME_OF_A_CALL = _hidden_frame_capability("with `user=`, inside `as_user()`")
"""What `run` and `exec` promise of it."""


def _output_arm(name: str) -> "Callable[[ResolvedCell], bool]":
    """Whether a cell's output cases are those of the arm *name* (``OutputArm``)."""

    def holds(cell: "ResolvedCell") -> bool:
        from tests.conformance._frame_stimuli import cases_of

        return cases_of(cell).arm.name == name

    return holds


def _asked_terminal(value: "bool | None", family: str) -> "Callable[[ResolvedCell], bool]":
    """Whether a cell of the host family *family* is asked for a terminal by *value*."""
    return lambda cell: cell.terminal is value and cell.family == family


def _asked_for_none(offered: bool) -> "Callable[[ResolvedCell], bool]":
    """Whether a cell is asked for no terminal, and its host is or is not one that offers that."""

    def holds(cell: "ResolvedCell") -> bool:
        from tests.conformance._entry import offers_no_terminal

        return cell.terminal is False and offers_no_terminal(cell) is offered

    return holds


def _on_a_console(cell: "ResolvedCell") -> bool:
    """Whether the cell's host is reached over a console, whose one shell `exec` shares."""
    from tests.conformance._entry import on_console

    return on_console(cell)


#: surface id -> how to say it in plain language. Keyed by the ids
#: :data:`tests._fixtures.support_matrix.SURFACES` declares: a surface with no voice here
#: fails the docs build (:func:`tree_mismatch`).
VOICE: "dict[str, Voice]" = {
    "exec-exit-code": Voice(
        capability="run a command and trust the exit code otto hands back",
        narrowed="the contract declares such a device outside its own domain",
    ),
    "exec-framing": Voice(
        capability=(
            "read a command's output without otto's own prompts, echo and markers mixed into it"
        ),
        narrowed="the contract declares such a device outside its own domain",
    ),
    "exec-output-exact": Voice(
        capability=(
            "read a command's output exactly as the command wrote it -- blank lines, "
            "spaces, tabs and carriage returns intact -- with only the one final "
            "newline removed"
        ),
        # The same rule on both arms; what differs is the evidence. A POSIX
        # shell runs the shipped table of chosen bytes, a Zephyr shell only
        # the stock commands its firmware fixes.
        branches=(
            Branch(
                when=_output_arm("UNESCAPED_IAC"),
                # The exception is NOT worded here: :func:`branch_capability`
                # appends the declaration's own `affects` and `reason`.
                capability=(
                    "read a command's output exactly as the command wrote it -- blank "
                    "lines, spaces, tabs and carriage returns intact -- with only the one "
                    "final newline removed"
                ),
                declared_by="otto.host.options:UNESCAPED_IAC",
            ),
            Branch(
                when=_output_arm("FIRMWARE_OUTPUT"),
                capability=(
                    "read a command's output exactly as the device's firmware wrote it, "
                    "with only the one final newline and the colour codes the shell puts "
                    "around its error and warning lines removed (checked against "
                    "recordings of the firmware's own commands, because the Zephyr shell "
                    "has no command that prints text you choose)"
                ),
                kinds=("bed-zephyr",),
            ),
        ),
        narrowed="the contract declares such a device outside its own domain",
    ),
    "frame-output": Voice(
        capability=(
            "read a command's output -- none, one line or many, or a line that only looks "
            "like one of otto's markers -- with none of the markers otto frames each "
            "command with in it, on the console or in `console.log` and `verbose.log`"
        ),
        narrowed="the contract declares such a device outside its own domain",
    ),
    "frame-session": Voice(
        capability=(
            "open a named session with `open_session` and read its commands' output with "
            "none of otto's markers in it, on the console or in `console.log` and "
            "`verbose.log`"
        ),
        narrowed=(
            "the contract declares a host whose console serves one client "
            "(`opens_a_single_client_console`) outside its own domain for now"
        ),
        reader_narrowed=(
            "a named session there would be a second connection to a console that serves "
            "one client; the contract does not dial it, because a refused connection can "
            "leave a Zephyr board refusing every connection until it is restarted"
        ),
    ),
    "frame-identity": Voice(
        entry_capabilities={
            "run": _HIDDEN_FRAME_OF_A_CALL,
            "exec": _HIDDEN_FRAME_OF_A_CALL,
            "session": (
                "switch the session to another user with `switch_user`, and read the output of a "
                "command you then run on it with none of otto's markers in it, on the console or "
                "in `console.log` and `verbose.log`"
            ),
        },
        narrowed=(
            "the contract declares a host with no second user (`switch_user`) and no user "
            "reached through a login proxy (`proxy_users`) outside its own domain"
        ),
        reader_narrowed=(
            "the host declares no second user and no user reached through a login proxy, "
            "so there is no other user to run a command as"
        ),
        reader_entry_narrowed={"session": _ON_A_CONSOLE},
        unproven=[
            Unproven(
                short="otto's sudo prompt line in a `sudo=True` value",
                text=(
                    "With `sudo=True`, where sudo asks for a password, the value may begin "
                    "with a line `otto-sudo-<id>:`, the prompt otto sets. This is measured, "
                    "not promised: `run` has the line, and `exec` has it only where sudo asks "
                    "every time."
                ),
                entries=("run", "exec"),
            ),
            Unproven(
                short="a user reached through a login proxy, where none is declared",
                text=(
                    "Running as a user reached through a login proxy is checked only on hosts "
                    "whose lab entry declares such a user."
                ),
                entries=("run", "exec"),
            ),
        ],
    ),
    "frame-app-shell": Voice(
        capability=(
            "drive an application shell with `AppShell.cmd`, on a session of its own, and read "
            "exactly its replies, with none of otto's markers in any reply, on the console or in "
            "`console.log` and `verbose.log`"
        ),
        narrowed=(
            "the contract declares a host that is neither a unix host (`UNIX`) nor a BusyBox "
            "guest (`BED_BUSYBOX`), or whose console serves one client "
            "(`opens_a_single_client_console`), outside its own domain"
        ),
        reader_narrowed=(
            "an application shell needs a session of its own or a named one, which on a "
            "console that serves one client would be a second connection; and the contract "
            "drives `sh -i`, which it asks only of a unix host or a BusyBox device"
        ),
    ),
    "frame-app-shell-borrowed": Voice(
        capability=(
            "drive an application shell with `AppShell.cmd` on a named session you opened, and "
            "read exactly its replies, with none of otto's markers in any reply, on the console "
            "or in `console.log` and `verbose.log`"
        ),
        narrowed=(
            "the contract declares a host that is neither a unix host (`UNIX`) nor a BusyBox "
            "guest (`BED_BUSYBOX`), or whose console serves one client "
            "(`opens_a_single_client_console`), outside its own domain"
        ),
        reader_narrowed=(
            "an application shell needs a session of its own or a named one, which on a "
            "console that serves one client would be a second connection; and the contract "
            "drives `sh -i`, which it asks only of a unix host or a BusyBox device"
        ),
    ),
    "login-frame": Voice(
        capability=(
            "log in to a host with `otto host <id> login` and see none of otto's markers on "
            "your terminal or in the run's `session.log`"
        ),
        # The contract notes which login its cell made: a direct one, or one as a
        # user reached through a login proxy (`--user`), which only some hosts have.
        unpaged_not_checked=(
            (
                "Not checked on a BusyBox device's console served by QEMU's raw telnet bridge, "
                "where a login currently types stray bytes and drops your first keystroke "
                "(issue #2037)."
            ),
        ),
        narrowed=(
            "the contract declares a host that is neither a unix host (`UNIX`) reached over a "
            "term a person logs in by (`LOGIN_TERMS`), nor an embedded board (`EMBEDDED`), nor "
            "a container (`CONTAINER`) outside its own domain; also outside it are a login "
            "as a user reached through a proxy on a console (`on_console`), and a "
            "unix host's console that declares `UNESCAPED_IAC`, whose server passes the "
            "bridge's window-size frame to the guest as typed bytes and loses the first "
            "keystroke (issue #2037)"
        ),
    ),
    "exec-failure-in-sequence": Voice(
        capability=(
            "trust that a command that failed part-way through a sequence is reported "
            "as a failure rather than as success"
        ),
        narrowed="the contract declares such a device outside its own domain",
    ),
    "exec-signal-exit": Voice(
        capability=(
            "read `retcode` 128+N for a command killed by signal N, as a shell reports it, "
            "and keep using the host afterwards"
        ),
        narrowed="this suite's vocabulary for such a target declares no `signal_kill_command`",
        reader_narrowed=(
            "the Zephyr shell runs each command on its own thread rather than as a "
            "process, so there is no command a signal can kill there"
        ),
    ),
    "exec-isolated": Voice(
        capability=(
            "run an `exec` that starts from the state its session was set up with (a "
            "console's narrower promise is linked below the table), and trust that its "
            "`cd`, "
            "variables, options, `exit` and, where it runs on a terminal, its terminal "
            "settings reach no later `exec`"
        ),
        branches=(
            Branch(
                when=lambda cell: cell.family == "unix" and not _on_a_console(cell),
                where="a host whose `exec` goes through a pooled shell",
                capability=(
                    "run an `exec` that starts from the state its session was set up with "
                    "-- nothing a `run` or an earlier `exec` changed -- and trust that its "
                    "`cd`, variables, options, `exit` and terminal settings reach no later "
                    "`exec`"
                ),
            ),
            Branch(
                when=_on_a_console,
                where="a console",
                capability=(
                    "run an `exec` on the console's one shell, the one `run` uses: it starts "
                    "from `run`'s directory, variables and options, and its `cd`, variables, "
                    "options, `exit` and terminal settings reach no later `exec`. A "
                    "command that kills `$$` kills that shell, so it ends the session as the "
                    "same command from `run` does"
                ),
            ),
        ),
        narrowed="this suite's vocabulary for such a target declares no `state_read_command`",
        reader_narrowed=(
            "otto has not measured whether one `exec` on a Zephyr board can change the "
            "shell state the next one sees, so this is not checked there"
        ),
    ),
    "run-after-exec": Voice(
        capability=(
            "issue an `exec` between two `run` calls and have the second `run` start where the "
            "first left off: the `exec`'s `cd`, variables, options and `exit` do not reach it"
        ),
        narrowed="this suite's vocabulary for such a target declares no `state_read_command`",
        reader_narrowed=(
            "otto has not measured whether an `exec` on a Zephyr board can change the shell "
            "state a later `run` sees, so this is not checked there"
        ),
    ),
    "run-keeps-state": Voice(
        capability=(
            "`cd`, `export` or `set` in one `run` and have the next `run` on that host start there"
        ),
        narrowed="this suite's vocabulary for such a target declares no `state_read_command`",
        reader_narrowed=(
            "otto has not measured how the Zephyr shell's state carries from one `run` to "
            "the next, so this is not checked there"
        ),
    ),
    "exec-stdin": Voice(
        # One promise. Its elevated arm (under `sudo=True`, after a password
        # otto answers) runs on no device: no cell this contract runs on has a
        # sudo that asks a password (tests/conformance/_bed.py, BED_SUDO), so
        # the page states that case under "Undefined" and promises it nowhere.
        capability=(
            "run an `exec` without `expects=` and have its command read end of file on "
            "stdin, rather than wait on a terminal nobody types into"
        ),
        narrowed="this suite's vocabulary for such a target declares no `stdin_eof_command`",
        reader_narrowed=(
            "the Zephyr shell runs each command on its own thread rather than as a "
            "process with a stdin, so there is nothing to read there"
        ),
    ),
    "exec-concurrent": Voice(
        capability=(
            "gather several `exec` calls on one host and have each return its own "
            "command's output, never another call's"
        ),
        narrowed="the contract declares such a device outside its own domain",
    ),
    "exec-cancel": Voice(
        capability=(
            "cancel an `exec` and have otto stop its command before the cancellation "
            "reaches you (on the local machine: its process group terminated, and what is left "
            "in it after the grace killed, as {ref}`What the stop reaches <exec-stop-reach>` "
            "says), with the host answering the next command"
        ),
        narrowed=(
            "this suite's vocabulary for such a target declares no "
            "`exec_pid_long_running_template`, or the cell's `term` is a `console`: on a "
            "single-client console otto cannot watch the command from a second connection, "
            "so the stop is checked by a unit test that models the console"
        ),
        reader_narrowed=(
            "otto checks a cancelled `exec` on a Zephyr board and on a console with unit "
            "tests rather than on a device. The bed firmware has no command that blocks "
            "(issue #1066), and a Zephyr guest is never driven to a cancellation (issue "
            "#260); and a console takes one client, so otto cannot watch the command from a "
            "second connection while it cancels it"
        ),
    ),
    "exec-log": Voice(
        capability=(
            "read the host log and find the lines of each command's `output`, one record "
            "per line, blank lines and a program's own `\\r` kept, under `log=NORMAL` and "
            "`log=QUIET`, and nothing under `log=NEVER`"
        ),
        narrowed="the contract declares such a device outside its own domain",
    ),
    "exec-dry-run": Voice(
        capability=(
            "run a command under a dry run and have it reach no device, getting back a "
            "`NotRun` result with `retcode == -1`, `command` the line a live call "
            "would type, and an `output` that raises `CommandNotRunError`"
        ),
        narrowed=(
            "this suite's vocabulary for such a target declares no `leave_mark_template`, so "
            "nothing on the device could show whether a command ran; there the dry run is "
            "checked by a unit test that drives an open Zephyr session"
        ),
        reader_narrowed=(
            "the Zephyr shell has no stock command that leaves an effect a later command can "
            "read back, so nothing on the device could show whether a command ran; a unit "
            "test checks that a dry run writes nothing to an open Zephyr session"
        ),
    ),
    "exec-options": Voice(
        capability=(
            "pass `expects=`, `sudo=` or `user=` to `run` or `exec`, alone or together, on a "
            "`ShellCommand` or inside `as_user()`, and get the same effect on every entry; "
            "where the device cannot honour an option, the call raises "
            "`UnsupportedOptionError` naming it, and nothing is typed"
        ),
        narrowed="the contract declares such a device outside its own domain",
        unproven=[
            Unproven(
                short="`expects=` on a Zephyr board",
                text=(
                    "On a Zephyr board `expects=` is honoured, but its shell has no command "
                    "that prompts and reads a line, so unit tests check it, not a device."
                ),
                kinds=["bed-zephyr"],
            ),
            Unproven(
                short="switching user without a second user",
                text=(
                    "Switching to another user with `user=` and `as_user()` is checked only "
                    "on hosts whose login has a second user to switch to. Where a host "
                    "refuses `user=`, the refusal is checked on its own: the call raises "
                    "`UnsupportedOptionError` naming the option, and nothing is typed."
                ),
            ),
        ],
    ),
    "identity-command": Voice(
        capability=_IDENTITY_CAPABILITY,
        entry_capabilities={
            "run": _IDENTITY_OF_A_CALL,
            "exec": _IDENTITY_OF_A_CALL,
            "session": (
                "switch the session to another user with `switch_user`, and have the commands you "
                "then run on it run as that user: asking who they run as answers that user, and a "
                "file only the login may read is refused to that user and read once anyone may "
                "read it"
            ),
        },
        branches=(
            Branch(
                when=lambda cell: not cell.targets,
                capability=(
                    "send a command naming no user and have it run as the login, root on "
                    "these devices (they log in as root and declare no other user, so "
                    "running a command as another user is not checked on them)"
                ),
                kinds=("bed-busybox",),
            ),
        ),
        narrowed=(
            "the contract declares a host with no user to reach (`targets`) and no "
            "`ROOT_LOGIN` login, or no `whoami_command`, or no `remote_scratch`, outside its "
            "own domain (`has_a_user_to_ask`)"
        ),
        reader_narrowed=(
            "the host declares no other user to run a command as and its login is not root, "
            "or it has no way to say which user a command runs as, or nowhere to put a file"
        ),
        reader_entry_narrowed={
            "session": (
                "a named session is switched to a second user of the host, which a BusyBox device "
                "does not declare; and it is a connection of its own, which a console that serves "
                "one client refuses"
            )
        },
        unproven=[
            Unproven(
                short="file permissions on the local machine",
                text=(
                    "On the local machine, directly and over `ssh`, only which user a command "
                    "runs as is checked: the second user and root there are stand-ins that "
                    "change the answer to that question alone, so no file permission and no "
                    "`SUDO_USER` is checked."
                ),
            ),
            Unproven(
                short='`user="root"` with a password for root',
                text=(
                    '`user="root"` running as root where the host declares a password for '
                    "root is checked on no device: the GNU/Linux machines in the lab declare "
                    "none, the BusyBox devices log in as root, and on the local machine root "
                    "is a stand-in. Where the login may not become root with `sudo`, its "
                    "`sudo` refusal is checked instead."
                ),
                entries=("run", "exec"),
            ),
            Unproven(
                short="a named session as a login the server refuses",
                text=(
                    "A user the lab declares by login name alone signs in by ssh key or agent. "
                    "That the call is denied where the server refuses that login is checked "
                    "with `user=` and inside `as_user()` on the GNU/Linux machines, not by "
                    "`switch_user` on a named session."
                ),
                entries=("session",),
            ),
            Unproven(
                short="a declared user with no credential, reached through root (issue #2343)",
                text=(
                    "The lab format has no way yet to declare a user who has no credential and "
                    "is to be reached through root (issue #2343), so no call as one is checked."
                ),
            ),
        ],
    ),
    "identity-command-root-refused": Voice(
        capability=(
            "rely on otto to refuse a command with "
            '`user="root"` where the host declares no password for root: it raises '
            "`LoginProxyError` naming root rather than answer the password prompt itself, and the "
            "next command answers as the login"
        ),
        narrowed=(
            "the contract declares a host outside its own domain whose login may not become root "
            "(`root_target`) or whose lab entry declares root's password (`root_by_name`)"
        ),
        reader_narrowed=(
            "the login is root, or may not become root with `sudo`, or the host declares a "
            "password for root; or it has no way to say which user a command runs as; and on the "
            "local machine, directly and over `ssh`, a stand-in `su` asks no password, so there "
            "is no prompt to refuse"
        ),
    ),
    "identity-login": Voice(
        capability=(
            f"{_IDENTITY_LOGIN}; a login reached by switching from an account that is not "
            "root ends when you type `exit`; where the host declares no credential "
            "for root, `--user root` shows you `su`'s password prompt for root, for you to "
            "answer"
        ),
        narrowed=(
            "the contract declares a host outside its own domain that a person does not log "
            "in to by the command line (`cli_login_cell`), that is `hooked`, that cannot "
            "name its user or hold a file (`can_name_and_hold`), or whose login is unknown"
        ),
        unpaged_not_checked=(
            (
                "On a BusyBox device only a login naming no user is checked: it logs in as "
                "root and declares no other user."
            ),
        ),
    ),
    "identity-login-library": Voice(
        capability=(
            "open a login from Python with `host.login()` and land in a shell that is the user "
            "it is for. Where the host's own login is reached through a login proxy, by one "
            "switch or two, that is the proxied login: asking who you are answers it, the shell "
            "was reached through each account the host declares on the way, and the login ends "
            "when you type `exit`. `host.login(user=)` naming a user whose own login the server "
            "refuses is denied by name, with no `su`. An embedded "
            "board has no accounts: there a login naming no user opens the board's shell, and a "
            "command typed at its prompt is answered"
        ),
        narrowed=(
            "the contract declares a host outside its own domain that is not `EMBEDDED` and on "
            "which no login from Python is asked (`logs_in_from_python`), or that has no proxied "
            "login and no login its server refuses (`login_of`)"
        ),
        unpaged_not_checked=(
            (
                "Not checked on a GNU/Linux machine over a console, which serves one client, nor "
                "on a BusyBox device, which logs in as root and declares no other user."
            ),
        ),
    ),
    "identity-login-library-as-user": Voice(
        capability=(
            "open a login from Python with `host.login()` inside `as_user()`, and land in a shell "
            "that is the user the block names"
        ),
        narrowed=(
            "the contract declares a host outside its own domain on which no login from Python is "
            "asked (`logs_in_from_python`), or that has no second user who can log in, for a "
            "block to name (`block_user`)"
        ),
        unpaged_not_checked=(
            (
                "Inside `as_user()` it is checked for one user on each GNU/Linux machine, "
                "one with a login "
                "of their own, from a login that is not itself reached through a proxy."
            ),
        ),
    ),
    "identity-transfer": Voice(
        narrowed=(
            "the contract declares a host outside its own domain whose files are not moved as "
            "users (`moves_files_as_users`), or that has no user to name (`subjects`) and no "
            "proxied login (`is_leg`)"
        ),
    ),
    "identity-transfer-console-refused": Voice(
        narrowed=(
            "the contract declares a host outside its own domain that is not a unix host whose "
            "files are moved as users (`moves_files_as_users`), or whose console owes no user a "
            "refusal (`console_refused_subjects`)"
        ),
    ),
    "typed-input": Voice(
        capability=(
            "type a command holding punctuation, a TAB, UTF-8 text or an unquoted `!word`, "
            "or one ending in a `#` comment, and have the shell receive it byte for byte, "
            "the comment read as a comment"
        ),
        narrowed=(
            "this suite's vocabulary for such a target declares no `typed_checksum_template`"
        ),
        reader_narrowed=(
            "no command of the Zephyr shell reads its own argument back as data, and its line "
            "editor takes a TAB as completion"
        ),
    ),
    "typed-input-bel": Voice(
        capability=(
            "send a command holding a control character a terminal would act on: it reaches a "
            "session without a terminal intact, and on a session with one is refused with "
            "`UntypableCommandError` before anything is typed"
        ),
        narrowed=(
            "this suite's vocabulary for such a target declares no `typed_checksum_template`"
        ),
        reader_narrowed=(
            "no command of the Zephyr shell reads its own argument back as data, and its line "
            "editor takes a TAB as completion"
        ),
    ),
    "terminal-switch": Voice(
        capability=(
            "pass `terminal=True` or `terminal=False` and have the command run with a "
            "terminal or without one, as asked, or see otto refuse the value by name"
        ),
        narrowed="the contract declares such a device outside its own domain",
        # One arm per value and answer: each drawn cell asks for one value.
        branches=(
            Branch(
                when=_asked_terminal(None, "local"),
                where="the local host, whose commands have no terminal by default",
                capability="leave `terminal` unset and have the command run without a terminal",
            ),
            Branch(
                when=_asked_terminal(None, "embedded"),
                where="an embedded host, whose shell has no command that reads the mode",
                capability="leave `terminal` unset and have the command answered",
            ),
            Branch(
                when=_asked_terminal(True, "unix"),
                where="a host that gives a terminal and has a command that reads it (a unix host)",
                capability="pass `terminal=True` and have the command run with a terminal",
            ),
            Branch(
                when=_asked_terminal(True, "embedded"),
                where="an embedded host, whose shell has no command that reads the mode",
                capability="pass `terminal=True` and have the command answered",
            ),
            Branch(
                when=_asked_terminal(True, "local"),
                where="a host with one mode, no terminal (the local host)",
                capability="pass `terminal=True` and see otto refuse the value by name",
            ),
            Branch(
                when=_asked_for_none(offered=True),
                where=(
                    "a host that opens a session without a terminal (ssh, reached directly, "
                    "and the local host)"
                ),
                capability="pass `terminal=False` and have the command run without a terminal",
            ),
            Branch(
                when=_asked_for_none(offered=False),
                where=(
                    "a host with one mode, a terminal (telnet, a console, an embedded host, "
                    "an ssh host reached through a login proxy or with a session setup hook)"
                ),
                capability="pass `terminal=False` and see otto refuse the value by name",
            ),
        ),
    ),
    "terminal-switch-keeps-default": Voice(
        capability=(
            "pass `terminal=True` or `terminal=False` on some calls and have the calls that "
            "leave it unset still answered, and, where the device can tell, in the mode they had"
        ),
        narrowed="the contract declares such a device outside its own domain",
        unproven=[
            Unproven(
                short="the mode itself on a Zephyr board",
                text=(
                    "On a Zephyr board only that the calls that leave `terminal` unset are "
                    "still answered is checked: its shell has no command that reads whether "
                    "it has a terminal."
                ),
                kinds=["bed-zephyr"],
            ),
        ],
    ),
    "transfer-roundtrip": Voice(
        narrowed=(
            "otto reports nowhere to put a file on such a device -- its filesystem "
            "backend answers `supports_transfer` False, so `remote_scratch` is `None` "
            "and there is no roundtrip to watch"
        ),
    ),
    "transfer-mode": Voice(
        narrowed=(
            "otto reports nowhere to put a file on such a device -- its filesystem "
            "backend answers `supports_transfer` False, so `remote_scratch` is `None` and "
            "there is no landed file whose mode could be read back"
        ),
    ),
    "put-placement": Voice(
        narrowed=(
            "the contract declares a host outside its own domain that is not a unix host, "
            "that has nowhere to put a file (`remote_scratch`), whose login is unknown, or "
            "whose file permissions are not real (`proves_files`)"
        ),
    ),
    "transfer-progress": Voice(
        narrowed=(
            "otto reports nowhere to put a file on such a device -- its filesystem "
            "backend answers `supports_transfer` False, so `remote_scratch` is `None` and "
            "there is no transfer whose progress could be watched"
        ),
    ),
    "transfer-recursive": Voice(
        narrowed=(
            "otto reports nowhere to put a file on such a device -- its filesystem "
            "backend answers `supports_transfer` False, so `remote_scratch` is `None` and "
            "there is no tree to put and nothing to read back"
        ),
    ),
    "transfer-concurrent": Voice(
        narrowed=(
            "otto reports nowhere to put a file on such a device -- its filesystem "
            "backend answers `supports_transfer` False, so `remote_scratch` is `None` and "
            "there is no batch to put and nothing to read back"
        ),
    ),
    "transfer-missing-dir": Voice(
        narrowed=(
            "otto reports nowhere to put a file on such a device -- its filesystem "
            "backend answers `supports_transfer` False, so `remote_scratch` is `None` and "
            "there is no directory to transfer into"
        ),
    ),
    "transfer-path-checksum": Voice(
        narrowed=(
            "`in_path_domain` keeps a host with somewhere to put a file, so a device "
            "with nowhere to put one is not asked; and of the rest it keeps a sample "
            "of each kind's cells, every cell of one host and one cell of each other host"
        ),
    ),
    "transfer-path-space": Voice(
        narrowed=(
            "`in_path_domain` keeps a host with somewhere to put a file, so a device "
            "with nowhere to put one is not asked; and of the rest it keeps a sample "
            "of each kind's cells, every cell of one host and one cell of each other host"
        ),
    ),
    "transfer-path-duplicate": Voice(
        narrowed=(
            "`in_path_domain` keeps a host with somewhere to put a file, so a device "
            "with nowhere to put one is not asked; and of the rest it keeps a sample "
            "of each kind's cells, every cell of one host and one cell of each other host"
        ),
    ),
    "transfer-path-relative": Voice(
        narrowed=(
            "`applicable_cell` keeps a unix host in `in_path_domain`: the local host and "
            "an embedded host are not asked, nor a host with nowhere to put a file; and of "
            "the rest it keeps a sample of each kind's cells, every cell of one host and "
            "one cell of each other host"
        ),
    ),
    "transfer-path-relative-user": Voice(
        narrowed=(
            "the contract declares a host outside its own domain that is not a unix host in "
            "`in_path_domain`, whose accounts are not real, or whose login "
            "has no user to name (`asked`); and of the rest it keeps every cell of one host "
            "and one cell of each other host"
        ),
    ),
    "transfer-path-relative-user-console-refused": Voice(
        narrowed=(
            "the contract declares a host outside its own domain that is not a unix host in "
            "`in_path_domain`, or whose console refuses no user inside a block "
            "(`owes_a_block_refusal`)"
        ),
    ),
    "transfer-path-tilde": Voice(
        narrowed=(
            "`applicable_cell` keeps a unix host in `in_path_domain`: the local host and "
            "an embedded host are not asked, nor a host with nowhere to put a file; and of "
            "the rest it keeps a sample of each kind's cells, every cell of one host and "
            "one cell of each other host"
        ),
    ),
    "transfer-path-named-home": Voice(
        narrowed=(
            "`applicable_cell` keeps a unix host in `in_path_domain`: the local host and "
            "an embedded host are not asked, nor a host with nowhere to put a file; and of "
            "the rest it keeps a sample of each kind's cells, every cell of one host and "
            "one cell of each other host"
        ),
    ),
    "transfer-path-semicolon": Voice(
        narrowed=(
            "`applicable_cell` keeps a unix host in `in_path_domain`: the local host and "
            "an embedded host are not asked, nor a host with nowhere to put a file; and of "
            "the rest it keeps a sample of each kind's cells, every cell of one host and "
            "one cell of each other host"
        ),
    ),
    "failure-long-exec": Voice(
        capability=(
            "send a 4,000-character command through `exec` and get its own answer and exit "
            "code back, then the next command's own answer"
        ),
        narrowed=(
            "on the bed, only BusyBox reached over ssh, the one host whose long command has a "
            "known break, by `on_busybox_ssh`"
        ),
        reader_narrowed=(
            "otto checks a long command on a BusyBox device reached over `ssh`, where otto "
            "refuses it today, and on the local machine, directly and over `ssh`, where it passes; "
            "it promises nothing about a long command anywhere else. otto refuses because "
            "the line it would type, the command with otto's own framing added, is longer "
            "than the 4095 characters a terminal delivers intact, and a longer line would be "
            "cut with no error "
            "([run-command-line-length](../architecture/subsystems/busybox-support.md"
            "#run-command-line-length))"
        ),
        gaps=("run-command-line-length",),
    ),
    "failure-container-stop": Voice(
        capability=(
            "time out or cancel an `exec` in a docker container and find its command stopped "
            "inside the container, and the container answers the next command"
        ),
        narrowed=(
            "only a `BED_CONTAINER` cell, by its `kind`: the two containers the suite starts, "
            "an Alpine one and a CentOS one, on the bed only"
        ),
        reader_narrowed=(
            "otto checks this only in two containers its tests start, an Alpine one and a "
            "CentOS one, each on a GNU/Linux machine; no other host is a container"
        ),
    ),
    "answer-follow-up": Voice(
        entry_capabilities={
            **dict.fromkeys(
                ("run", "exec", "session"),
                "issue a command and then another, and read each one's own answer and exit code, "
                "with nothing of an earlier call's left on the line",
            ),
            "app_shell": (
                "issue a command and then another, and read each one's own answer, with nothing "
                "of an earlier call's left on the line"
            ),
        },
        narrowed=(
            "`in_answer_domain` keeps one cell per host and term, so the other cells of a "
            "host and term, which differ only in how files move, are not asked; and "
            "`offers_the_form` leaves a named session out where the console serves one client"
        ),
        reader_entry_narrowed={
            "session": _ON_A_CONSOLE,
            "app_shell": (
                "an application shell is a second connection, which a console that serves one "
                "client refuses, and is asked only of a unix host or a BusyBox device"
            ),
        },
    ),
    "answer-traced-prior": Voice(
        capability=(
            "turn on the shell's trace (`set -x`) and then read, "
            "for the next command and the three after it, each one's exit code and its own "
            "answer among the trace lines, with none of otto's frame in any value"
        ),
        narrowed=(
            "`in_answer_domain` keeps one cell per host and term, and of those a shell that "
            "can trace (`trace_on_command`): a Zephyr shell has no trace; and "
            "`offers_the_form` leaves a named session out where the console serves one client"
        ),
        reader_narrowed="a Zephyr shell has no trace to turn on",
        reader_entry_narrowed={"session": _ON_A_CONSOLE},
    ),
    "answer-traced-at-open": Voice(
        capability=(
            "take a session whose shell a setup hook already set to trace, and read each "
            "command's exit code and its own answer among the trace lines, with none of "
            "otto's frame in any value"
        ),
        narrowed=(
            "`in_answer_domain` keeps one cell per host and term, and of those a shell that "
            "can trace (`trace_on_command`) on a host the venue opens through a setup hook "
            "(`takes_the_hook`): only an ssh login that is not proxied"
        ),
        reader_narrowed=(
            "the suite opens a host through a setup hook only over `ssh`, where you log in "
            "directly, and a Zephyr shell has no trace to turn on"
        ),
    ),
    "answer-first-expect": Voice(
        narrowed=(
            "`in_answer_domain` keeps one cell per host and term, with two cells whose first "
            "expect was measured returning the waiting prompt and its own answer together "
            "(`PROMPT_AND_ANSWER_IN_ROUND_ONE`), of a shell with a prompt pattern "
            "(`shell_prompt_pattern`) and a terminal to print it on "
            "(`has_terminal`): the local host and a BusyBox artifact read a pipe"
        ),
    ),
    "answer-backreference": Voice(
        capability=(
            "answer a prompt with `expects` whose pattern names one of its own groups again by "
            "number, as in `(a)\\1`, have it matched and answered once, and read the next call's "
            "own answer"
        ),
        narrowed=(
            "`in_answer_domain` keeps one cell per host and term whose shell has a command "
            "that reads (`expects_read_twice_command`): a Zephyr shell has none"
        ),
        reader_narrowed="a Zephyr shell has no command that reads its input",
    ),
    "timeout": Voice(
        capability=(
            "give a command a time budget and have a breach reported the same way on every "
            "host, with the process otto started stopped, the call returned once the budget "
            "and otto's bounded cleanup have passed, even when the command closed its output, "
            "and the session usable afterwards"
        ),
        narrowed=(
            "no command there can be made to outlive a budget -- this suite's "
            "vocabulary for such a target declares no `long_running_command`, because "
            "the Zephyr "
            "shell is synchronous on the shell thread, so a stimulus that blocked for "
            "the budget's duration would block the very shell whose survival the other "
            "half of this contract asserts"
        ),
        reader_narrowed=(
            "otto does not test what happens when a Zephyr command runs longer than its "
            "timeout, so it promises nothing about it. The Zephyr shell runs one command "
            "at a time, on its own thread, so a command made to outlive its budget would "
            "block the very shell the test then has to find still answering; and the bed "
            "firmware has no command that blocks for a chosen time (issue #1066)"
        ),
    ),
}

#: command page -> its known gaps: measured behaviour otto does not promise
#: and no device limitation explains, in a first-time reader's words. Each
#: renders under that page's "Declared exceptions and undefined behaviour";
#: a key with no page in :data:`COMMAND_PAGES` refuses the build
#: (:func:`_check_page_mapping`).
KNOWN_GAPS: "dict[str, list[str]]" = {
    "run": [
        (
            "On the local machine, a timed-out `run` of a command inside a subshell, or of a "
            "list or loop whose remainder runs long, can end the session: it is marked "
            "unusable, and its working directory and variables are lost; a lone command or "
            "pipeline is stopped and the session kept. What closing that session stops is "
            "on {ref}`What the stop reaches <exec-stop-reach>`, and when a given-up session "
            "is closed is on {ref}`Closing a session <closing-a-session>` (issue #1101)."
        ),
    ],
}


@dataclass(frozen=True)
class DoubleCheck:
    """One promise checked on a double, not on a host: what it says, and where."""

    what: str
    """The promise, in a reader's words."""
    test: str
    """The test that checks it, as ``path::function``."""
    issue: "int | None" = None
    """The issue a strict expected failure carries, or ``None`` where the check passes."""
    only_on: "str | None" = None
    """Where the expected failure is conditional, the interpreters it fails on, in the words
    its reason uses (``"Python 3.11 and later"``); ``None`` where it fails everywhere."""
    params: "tuple[str, ...]" = ()
    """The test's parameter ids this row is about, where rows share one test; empty for
    the whole test."""

    @property
    def checked_by(self) -> str:
        """The test, with the parameters this row is about."""
        return f"{self.test}[{', '.join(self.params)}]" if self.params else self.test


#: Every promise checked on a double, not on a host. A double makes a fault no
#: bed device can be made to repeat (a job notice at a stated place, a channel
#: that drops at one read, a write that never returns), so its verdict is about
#: otto's own reading of that fault, never about a device.
DOUBLE_CHECKS: "tuple[DoubleCheck, ...]" = (
    DoubleCheck(
        "A job-control notice never reaches a command's value, wherever the shell prints it.",
        "tests/unit/host_record/test_job_notices.py::test_no_job_notice_reaches_a_value",
        1668,
    ),
    DoubleCheck(
        "Each kind of connection lost mid-command gives `run` and `exec` the same outcome.",
        "tests/unit/host_record/test_failure_lost_connection.py"
        "::test_each_drop_is_told_alike_by_run_and_exec",
    ),
    DoubleCheck(
        "Every kind of lost connection is told one way on `run` and `exec`.",
        "tests/unit/host_record/test_failure_lost_connection.py"
        "::test_every_drop_is_told_one_way_on_the_route",
        1284,
        params=("run", "exec"),
    ),
    DoubleCheck(
        "A lost connection is never read as the command's own timeout.",
        "tests/unit/host_record/test_failure_lost_connection.py"
        "::test_a_drop_is_never_told_as_the_commands_timeout",
        2190,
        "Python 3.11 and later",
        params=("timed-out",),
    ),
    DoubleCheck(
        "`exec_or_unreachable` reads every kind of lost connection alike.",
        "tests/unit/host_record/test_failure_lost_connection.py"
        "::test_every_drop_is_told_one_way_on_the_route",
        1285,
        params=("exec-or-unreachable",),
    ),
    DoubleCheck(
        "`otto host` exits with one code for every kind of lost connection.",
        "tests/unit/host_record/test_failure_lost_connection.py"
        "::test_every_drop_is_told_one_way_on_the_route",
        1285,
        params=("command-line",),
    ),
    DoubleCheck(
        "`exists`, `ls` and `glob` never answer absent when the host gave no answer.",
        "tests/unit/host_record/test_failure_file_verbs.py"
        "::test_a_file_verb_gives_no_absence_for_no_answer",
        1669,
        params=("exists", "ls", "glob"),
    ),
    DoubleCheck(
        "`read_file` never raises `FileNotFoundError` when the host gave no answer.",
        "tests/unit/host_record/test_failure_file_verbs.py"
        "::test_a_file_verb_gives_no_absence_for_no_answer",
        2191,
        params=("read_file",),
    ),
    DoubleCheck(
        "`otto host probe` reports a login that outlasts its own timeout as that timeout.",
        "tests/unit/host/survey/test_failure_probe_login_timeout.py"
        "::test_a_login_that_outlasts_its_timeout_is_reported_as_that_timeout",
        1341,
    ),
    DoubleCheck(
        "The session handshake's liveness probe ends at its deadline when its write blocks.",
        "tests/unit/host/test_failure_liveness_write.py"
        "::test_a_blocked_probe_write_ends_at_the_deadline",
        2000,
    ),
    DoubleCheck(
        "A container step's teardown reads a dead parent session as no answer, not a refusal.",
        "tests/unit/host/test_failure_container_teardown.py"
        "::test_a_parent_that_gave_no_answer_is_not_read_as_a_refused_staging_root",
        1893,
    ),
    DoubleCheck(
        "A refused credential ends the call, with no wait for the command's timeout.",
        "tests/unit/host_record/test_breaks_have_issues.py"
        "::test_the_wait_after_a_refusal_is_a_break_and_a_direct_refusal_is_not",
        1852,
    ),
    DoubleCheck(
        "A missing means and a refused credential are two refusals, told apart.",
        "tests/unit/host_record/test_refusals_tell_means_from_credential.py"
        "::test_a_missing_means_and_a_refused_credential_are_two_refusals",
        1834,
    ),
)


#: command page -> what a per-host option changes about the command, and what each
#: of its values needs of the host. Not a gap: each value is a promise with a
#: requirement. Each renders under that page's "Per-host forms"; a key with no page
#: in :data:`COMMAND_PAGES` refuses the build (:func:`_check_page_mapping`).
HOST_OPTION_FORMS: "dict[str, list[str]]" = {
    "exec": [
        (
            "An `exec(sudo=True)` sent through a shell session on a host that elevates "
            "with sudo types one of two forms, set per host by `userland_options."
            "sudo_form` ({ref}`sudo-form`). Unset, otto asks the host's sudo "
            '`sudo -l "$SHELL"` once per login, on that login\'s first such `exec`: '
            "`shell` on a yes, `validate` when sudo says not allowed and then holds a "
            "timestamp (`sudo -n -v`); a refusal after the password with no timestamp "
            "fails that `exec` without a second password; any other outcome is "
            "unread, uses `shell` and is asked again. One login's answer is never used "
            "for another. `run(sudo=True)` "
            "does not read it and types "
            "`sudo -S <cmd>` (issue #1086)."
        ),
        (
            "`shell` (the default): one sudo call, `sudo -S \"$SHELL\" -c '<cmd>'`, so "
            "the whole command string runs as root, in a new shell of the login's own "
            "kind (not the pooled shell: its functions, aliases and unexported "
            "variables are not seen). It needs the host's sudoers to allow the "
            "login's shell; "
            "where it does not, the `exec` returns sudo's refusal (status 1) and "
            "nothing runs: set `sudo_form` to `validate` "
            "(`tests/unit/host/test_exec_stdin.py`)."
        ),
        (
            "`validate`: `sudo -S -v`, then `sudo -n <cmd>`, so only the command's "
            "first simple command runs as root. It needs the host's sudo to keep its "
            "timestamp between the two calls; on a sudo with `timestamp_timeout=0` the "
            "password is accepted and the command is then refused (`sudo: a password "
            "is required`, status 1) and does not run: set `sudo_form` to `shell` "
            "(`tests/unit/host/test_exec_stdin.py`)."
        ),
    ],
}


def _capitalise(text: str) -> str:
    """Return *text* with only its first letter raised -- ``capitalize`` lowers the rest."""
    return text[:1].upper() + text[1:]


def _join(parts: "list[str]") -> str:
    """Join ``[a, b, c]`` into ``a, b and c``."""
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    return f"{', '.join(parts[:-1])} and {parts[-1]}"


def _code(values: "list[str]") -> "list[str]":
    """Wrap each value in backticks, so a transport reads as an identifier."""
    return [f"`{value}`" for value in values]


def _esc(text: str) -> str:
    """Escape what a Markdown table row cannot hold literally."""
    return text.replace("|", r"\|")


def branch_capability(branch: Branch) -> str:
    """*branch*'s promise, with the exception its ``declared_by`` names in that declaration's words.

    An arm with no declaration, or a declaration that resolves to no
    :class:`~otto.host.limitation.Limitation` (which :func:`declaration_problems`
    reports), is its own ``capability``.
    """
    from otto.host.limitation import Limitation

    declared = _resolve_declaration(branch.declared_by) if branch.declared_by else None
    if not isinstance(declared, Limitation):
        return branch.capability
    return f"{branch.capability}, except for {declared.affects}: {declared.reason}"


def code_spans(text: str) -> "set[str]":
    """Return the ``code spans`` in *text*."""
    return set(text.split("`")[1::2])


_RULE_HALVES = ("applies", "drawn")
"""The functions a contract module with a draw declares its rule and its draw in.

What the page says about the rule is read from those its :data:`_DOMAIN_PREDICATE` really
uses: one it no longer calls decides nothing.
"""

_DOMAIN_PREDICATE = "applicable_cell"
"""The function a contract module declares to say which drawn cells it is about.

Read from the module by name because that is the name
``tests/conformance/conftest.py``'s ``pytest_generate_tests`` looks up; a module that
declares none narrows nothing, and today the three ``exec`` surfaces share such a
module.
"""


@dataclass(frozen=True)
class _Domain:
    """One contract module's domain rule, as text and as the names it reads."""

    source: str
    """The whole ``applicable_cell`` definition, docstring included, and that of each of
    :data:`_RULE_HALVES` it uses."""

    reads: "frozenset[str]"
    """The attributes its BODY consults, and those of the functions in :attr:`source` with it.

    Its own parameter names are excluded, and so is everything outside the body --
    the signature's annotations, the decorators, the docstring. A clause that named
    ``resolved`` or ``ResolvedCell`` would otherwise satisfy the second check below
    while saying nothing about what the rule actually reads, and a docstring
    contributes no ``Name`` or ``Attribute`` node at all.
    """


def _domain_rule(module: Path) -> "_Domain | None":
    """*module*'s ``applicable_cell``, with the halves it uses, or ``None`` if it has none.

    Read by AST rather than by import: this runs inside a Sphinx build, and importing
    a conformance module there would drag pytest's collection machinery into the docs
    build for a question about source text. A half is used in one of the two forms the
    modules have: called by its name (``applies(resolved)``), or handed to a call by position
    (``in_answer_domain(resolved, drawn)``). A module that takes a sibling's rule by
    assignment (``applicable_cell = _home.refused_in_a_block``) has that function's.
    """
    module, wanted = _assigned_rule(module) or (module, _DOMAIN_PREDICATE)
    text = module.read_text(encoding="utf-8")
    functions = {
        node.name: node
        for node in ast.parse(text).body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    predicate = functions.get(wanted)
    if predicate is None:
        return None
    # Called, or handed to a call that applies it.
    used = {
        name.id
        for call in ast.walk(predicate)
        if isinstance(call, ast.Call)
        for name in (call.func, *call.args)
        if isinstance(name, ast.Name)
    }
    halves = [functions[name] for name in _RULE_HALVES if name in used and name in functions]
    rule = [*halves, predicate]
    reads = {
        child.attr if isinstance(child, ast.Attribute) else child.id
        for node in rule
        for statement in node.body
        for child in ast.walk(statement)
        if isinstance(child, (ast.Attribute, ast.Name))
    } - {argument.arg for node in rule for argument in node.args.args}
    return _Domain(
        source="\n".join(ast.get_source_segment(text, node) or "" for node in rule),
        reads=frozenset(reads),
    )


def _assigned_rule(module: Path) -> "tuple[Path, str] | None":
    """Return the file and the function *module* assigns to :data:`_DOMAIN_PREDICATE`.

    Imported by its name or through its module; ``None`` where the module assigns none.
    """
    body = ast.parse(module.read_text(encoding="utf-8")).body
    value = next(
        (
            node.value
            for node in body
            if isinstance(node, ast.Assign)
            and [ast.unparse(target) for target in node.targets] == [_DOMAIN_PREDICATE]
        ),
        None,
    )
    if value is None:
        return None
    through, _, name = ast.unparse(value).rpartition(".")
    for node in body:
        for alias in node.names if isinstance(node, ast.ImportFrom) else ():
            if (alias.asname or alias.name) == (through or name):
                source = f"{node.module}.{alias.name}" if through else str(node.module)
                return CHECKOUT_ROOT / f"{source.replace('.', '/')}.py", name or alias.name
    raise ValueError(f"{module.name}: nothing it imports is its {_DOMAIN_PREDICATE}")


def tree_mismatch() -> "list[str]":
    """Say where the rows, the contracts in the tree and :data:`VOICE` are not the same set."""
    rows = {surface.contract for surface in SURFACES}
    contracts = set(discover_contracts())
    ids = {surface.id for surface in SURFACES}
    return [
        *(f"SURFACES has the contract {one!r}, the tree does not" for one in rows - contracts),
        *(f"the tree has the contract {one!r}, SURFACES does not" for one in contracts - rows),
        *(f"the row {one!r} has no words in VOICE" for one in ids - set(VOICE)),
        *(f"VOICE has words for {one!r}, which is no row" for one in set(VOICE) - ids),
    ]


def narrowing_mismatch() -> "list[str]":
    """List each reason :data:`VOICE` gives for a narrowing that its RULE does not give.

    The rule changes, and the page goes on with the old reason: a reader cannot see that. So every
    code span of the clause must appear in the contract's ``applicable_cell``, and the clause must
    name something the rule's body reads. A module with no such function narrows nothing, and its
    clause may name no mechanism. The wording itself is a reviewer's business.
    """
    problems: "list[str]" = []
    for surface in SURFACES:
        voice = VOICE.get(surface.id)
        if voice is None:
            continue  # `tree_mismatch` says so.
        module = CHECKOUT_ROOT / surface.contract.split("::")[0]
        rule = _domain_rule(module)
        spans = code_spans(voice.narrowed)
        if rule is None:
            if spans:
                problems.append(
                    f"surface {surface.id!r}: its narrowing clause names "
                    f"{sorted(spans)}, but {module.name} declares no "
                    f"{_DOMAIN_PREDICATE}() -- it narrows nothing, so that reason "
                    f"describes something no run can produce"
                )
            continue
        for span in sorted(spans):
            if span not in rule.source:
                problems.append(
                    f"surface {surface.id!r}: its narrowing clause names `{span}`, "
                    f"which {module.name}'s {_DOMAIN_PREDICATE}() does not mention -- "
                    f"the page would be publishing a reason the rule no longer gives"
                )
        if not spans & rule.reads:
            problems.append(
                f"surface {surface.id!r}: its narrowing prose names none of the "
                f"identifiers {module.name}'s {_DOMAIN_PREDICATE}() actually reads "
                f"({sorted(rule.reads)}), so nothing ties the reason to the rule"
            )
    return problems


def _resolve_declaration(name: str) -> object:
    """Return the object ``module:attr.path`` *name* names; ``None`` if it names nothing."""
    import importlib

    module_name, _, path = name.partition(":")
    attributes = path.split(".")
    if not module_name or not all(attributes):
        return None  # ":X", "m:", "m:a..b": no module, or an empty attribute.
    try:
        target: object = importlib.import_module(module_name)
    except (ImportError, ValueError, TypeError):
        # ImportError: no such module; ValueError: an empty module name
        # ("a..b" -> ""); TypeError: a relative name (".x") with no package.
        return None
    for attribute in attributes:
        target = getattr(target, attribute, None)
        if target is None:
            return None
    return target


def declaration_problems() -> "list[str]":
    """Name each ``declared_by`` of :data:`VOICE` that resolves to no :class:`Limitation`."""
    from otto.host.limitation import Limitation

    return [
        f"surface {surface_id!r} publishes the declaration {branch.declared_by!r}, which does not "
        f"resolve to a Limitation"
        for surface_id, voice in VOICE.items()
        for branch in voice.branches
        if branch.declared_by
        and not isinstance(_resolve_declaration(branch.declared_by), Limitation)
    ]


def _progress_promises_section() -> "list[str]":
    """Render each backend's DEFAULT progress stride, read off the registry.

    DERIVED, like every other verdict on this page: one row per registered
    backend, both arms and the note read off the class's own
    ``ProgressGranularity``. ``tests/unit/test_support_matrix.py``'s
    ``test_the_page_renders_every_backends_progress_promise_from_the_registry``
    pins the two against each other in both directions, so a declaration edited
    without this page, or a row typed by hand, reds.

    THE CLASS ATTRIBUTE AND NOT ``effective_progress_granularity()``, and the
    prose below says so rather than leaving a reader to assume otherwise.
    The registry's metadata states the CLASS's declaration (and the registry
    refuses a class that disagrees with it); the instance method needs a built
    backend, which needs a host's option tables, which a page
    rendered at documentation-build time has none of. The DEFAULT promise is
    therefore the only thing this page can honestly publish -- and the one
    backend a configuration moves (``scp``, whose stride is the ``block_size``
    its ``ScpOptions`` hand ``asyncssh``) is named, so the reader is told where
    the default stops being the answer.

    The import is local: the product is imported only where it is read.
    """
    from otto.host.transfer import TRANSFER_BACKENDS

    def cell(arm: "int | None") -> str:
        return "one event at completion" if arm is None else f"{arm:,} bytes"

    lines = [
        "(matrix-progress-promises)=",
        "",
        "## Transfer progress: what each backend promises",
        "",
        "The `progress` column measures the bar against a promise each backend makes in",
        "code (a `ProgressGranularity` on the backend class): the **stride**, the most the",
        "bar may advance between two ticks, in each direction. A backend that promises a",
        "stride moves `3 x stride + 17` bytes under the contract and must tick at least",
        "four times, never beginning past one stride and always finishing on the total.",
        "*One event at completion* means the bar goes straight to done when the transfer",
        "does -- a whole-file transfer with nothing to observe in between -- and the note",
        "beside it says why.",
        "",
        "**These are the defaults.** Each row is the declaration on the backend's own",
        "class, which is all a page rendered with no host in hand can know. One of them",
        "moves with your configuration: `scp` promises whatever `block_size` reaches",
        "`asyncssh`, so a value set in `scp_options` -- as the field, or through `extra`,",
        "which is applied last and wins -- replaces the default below, and it is that",
        "configured value a run measures the bar against.",
        "",
        "{doc}`../cli/host/families` is the declared counterpart for the host verbs:",
        "what each host family promises for `user=`, progress and session identity, read",
        "off the host classes the same way this table is read off the backends. That page",
        "changes only when a host class does. A declared promise that a device does not keep",
        "is a bug in either the declaration or the device, and the conformance suite tells",
        "which.",
        "",
        "| backend | put stride | get stride | note |",
        "|---|---|---|---|",
    ]
    for name in sorted(TRANSFER_BACKENDS.names()):
        granularity = TRANSFER_BACKENDS.peek(name=name).metadata.progress_granularity
        lines.append(
            f"| `{name}` | {cell(granularity.put)} | {cell(granularity.get)} | {granularity.note} |"
        )
    lines.append("")
    return lines


def _double_checks_section() -> "list[str]":
    """List each promise checked on a double, not on a host (:data:`DOUBLE_CHECKS`)."""
    lines = [
        "## Checked on a double, not on a host",
        "",
        "These promises are checked against a stand-in for the host, because the fault they",
        "are about is one no device can be made to repeat. A row with an issue fails today",
        "and that issue fixes it; a row with none holds.",
        "",
        "| Promise | Issue | Checked by |",
        "| --- | --- | --- |",
    ]
    for check in DOUBLE_CHECKS:
        issue = f"#{check.issue}" if check.issue is not None else "holds"
        if check.only_on:
            issue += f" ({check.only_on} only)"
        lines.append(f"| {_esc(check.what)} | {issue} | `{check.checked_by}` |")
    lines.append("")
    return lines


def _transfer_cell(capabilities: "HostCapabilities") -> str:
    """Name what moves this family's bytes, preferring the registry's own answer.

    ``transfer_family`` names a ``BaseFileTransfer.host_families`` key, so the
    backends are LISTED off the registry and a backend added to a family shows
    up here with no edit. ``transfer`` is the declared fallback for the two
    families that select no registered backend by name — see the field
    docstrings on ``HostCapabilities``.
    """
    from otto.host.transfer import TRANSFER_BACKENDS

    if not capabilities.transfer_family:
        return capabilities.transfer
    names = [
        name
        for name in sorted(TRANSFER_BACKENDS.names())
        if capabilities.transfer_family in TRANSFER_BACKENDS.peek(name=name).metadata.host_families
    ]
    return _join(_code(names))


def _meaning_rows(members: "Sequence[Enum]") -> "list[str]":
    """One ``| value | meaning |`` row per enum member, read off member ``__doc__``.

    The meanings are NOT retyped here. Each member carries its own sentence
    (``UserSupport.__new__`` attaches it), which is the single place the
    vocabulary is defined; this renders it.
    """
    return [f"| `{member.value}` | {(member.__doc__ or '').strip()} |" for member in members]


_FAMILY_HOME_DOCS = {"container": "../docker/index"}
"""Families whose selection has a CLI home page, linked from the "how selected" cell."""


def render_families() -> str:
    """Render the host-families page from the ``capabilities`` on each host class.

    DECLARED, not measured — the counterpart to everything else this module
    renders. Every cell below is read off a frozen ``HostCapabilities`` on a
    host class; nothing here consults a run, an artifact or a date, which is
    why this page can be committed and compared byte for byte.
    """
    from otto.host.capability_grid import SessionIdentity, UserSupport, shipped_host_families

    families = shipped_host_families()
    lines = [
        "<!-- GENERATED FILE -- do not edit by hand.",
        "     scripts/render_support_matrix.py renders this from the `capabilities`",
        "     declaration on each host class, on every Sphinx build (docs/conf.py,",
        "     builder-inited). Edits are overwritten. -->",
        "",
        "# Host families",
        "",
        "*Reference.*",
        "",
        "What each family of host declares for `run`, `exec`, `put` and `get`: its",
        "`user=` answer, session identity and transfer backends. What a command's exit",
        "code, output and timeout mean on each kind of host is",
        "{ref}`Command contracts <command-contracts>`.",
        "",
        "The kinds of host do not all answer the four verbs the same way. A serial",
        "console has no second user to become; a container has no credentials for one;",
        "a unix box has both. Each row below is what that family's host class",
        "**declares** in its `capabilities` object. What is expected of each kind of host,",
        "and what a release measured, is in {doc}`../../architecture/support-matrix`.",
        "Whether `--user` works on your kind of host, and how otto becomes that user, is in",
        "{doc}`users`: what otto did when run against simulated hosts, not yet measured on a",
        "real one.",
        "",
        "A class registered from your own repository must declare one too:",
        "`register_host_class` refuses a class without it.",
        "",
        "## What the `user=` answers mean",
        "",
        "| answer | what it means |",
        "|---|---|",
    ]
    lines += _meaning_rows(list(UserSupport))
    lines += [
        "",
        "## Where a session's identity comes from",
        "",
        "`run` drives a **persistent** session; `exec`, `put` and `get` are stateless. So",
        "`run(user=)` is a question about an identity that already exists, and each family",
        "answers it one of the ways below.",
        "",
        "| identity | what it means |",
        "|---|---|",
    ]
    lines += _meaning_rows(list(SessionIdentity))
    lines += [
        "",
        "## The families",
        "",
        "**Progress bar** is about the family's own transfer leg: whether the bytes move",
        "through a backend that can report while they are moving. Per-backend strides",
        "are published with the backends themselves, in {ref}`matrix-progress-promises`.",
        "",
        (
            "| family | how selected | `run(user=)` | `exec(user=)` | `put(user=)` "
            "| `get(user=)` | progress bar | session identity | transfer | note |"
        ),
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for family in families:
        caps = family.capabilities
        selector = family.selector
        if family.name in _FAMILY_HOME_DOCS:
            selector += f" (see {{doc}}`{_FAMILY_HOME_DOCS[family.name]}`)"
        lines.append(
            f"| `{family.name}` | {selector} "
            f"| `{caps.run_user.value}` | `{caps.exec_user.value}` "
            f"| `{caps.put_user.value}` | `{caps.get_user.value}` "
            f"| {'yes' if caps.show_progress else 'no'} "
            f"| `{caps.session_identity.value}` | {_transfer_cell(caps)} | {caps.note} |"
        )
    lines += [
        "",
        "The CLI pages for the verbs themselves — {doc}`exec`,",
        "{doc}`put`, {doc}`get` — say how to pass `--user`; this",
        "page says what each family will do with it.",
        "",
    ]
    return "\n".join(lines).rstrip() + "\n"


@dataclass(frozen=True)
class ContractRow:
    """One command contract: the surface it backs, and the entries it is checked through."""

    surface_id: str
    capabilities: "dict[str, str]"
    """The promise each of :attr:`entries` makes, by entry (:func:`entry_capability`)."""
    contract: str
    entries: "list[str]"
    notes: "list[NotChecked]" = dataclass_field(default_factory=list)
    """Where the promise is NOT checked: the kinds of host outside the contract's
    domain (for every entry), and each declared entry's ineligible hosts (for that
    entry). Empty only when every host the suite reaches is checked through every entry."""

    @property
    def not_checked(self) -> "list[str]":
        """Each of :attr:`notes`' full sentences, in a reader's words."""
        return [note.text for note in self.notes]

    def notes_for(self, entry: str) -> "list[NotChecked]":
        """Return the notes that apply to *entry*: the domain's, and *entry*'s own.

        A "not on" note is left out when one of *entry*'s "only on" notes
        already rules its hosts out: a reader told an entry runs only on
        SSH hosts needs no note that it skips a Zephyr board. A note that names
        no host (:attr:`Voice.unproven`) is never ruled out.
        """
        mine = [note for note in self.notes if note.entry in (None, entry)]
        only = [note.hosts for note in mine if note.only]
        return [
            note
            for note in mine
            if note.only or not note.hosts or not any(not (note.hosts & hosts) for hosts in only)
        ]


#: The kinds of host the conformance suite reaches, as a reader names them. Keyed
#: by a cell's ``kind`` (``tests/conformance/_cells.py``, ``_bed.py``);
#: :func:`contract_rows` raises on a kind with no words here, so a new venue kind
#: cannot reach the page unnamed.
HOST_KIND_VOICE = {
    "bed-unix": "a GNU/Linux machine",
    "bed-busybox": "a BusyBox device",
    "bed-zephyr": "a Zephyr board",
    "local": "the local machine",
    "loopback-ssh": "the local machine logged in to over SSH",
    "busybox-artifact": "BusyBox's applets run on the local machine",
    "bed-container": "a docker container",
    "bed-ftp-jail": "a GNU/Linux machine whose FTP server keeps its clients in one directory",
}


def entry_capability(surface_id: str, entry: str) -> str:
    """Return what *surface_id* promises through *entry*, completing "you can ..."."""
    voice = VOICE[surface_id]
    words = voice.entry_capabilities.get(entry, voice.capability)
    if not words:
        raise ValueError(f"the row {surface_id!r} has no words for what it promises of {entry!r}")
    return words


def reader_entry_narrowed(surface_id: str, entry: str) -> str:
    """Say why a domain drops *entry* where that entry reaches, in a reader's words."""
    return VOICE[surface_id].reader_entry_narrowed.get(entry) or reader_narrowed(surface_id)


def reader_narrowed(surface_id: str) -> str:
    """Why *surface_id*'s contract leaves some hosts out, in a first-time user's words."""
    voice = VOICE[surface_id]
    return voice.reader_narrowed or voice.narrowed


def _host_phrase(kind: str, term: str) -> str:
    """Name one ``(kind, term)`` for a reader: "a BusyBox device over `telnet`"."""
    words = HOST_KIND_VOICE.get(kind)
    if words is None:
        raise ValueError(f"cell kind {kind!r} has no words in HOST_KIND_VOICE")
    if term == "local" or kind == "loopback-ssh":
        return words
    return f"{words} over `{term}`"


def _suite_cells() -> "list[ResolvedCell]":
    """Every cell the conformance suite can draw: the hermetic venue's and the bed's."""
    from tests.conformance._bed import bed_space
    from tests.conformance._cells import hermetic_space

    return [*hermetic_space(), *bed_space()]


def _domain_of(contract: str) -> "Callable[[ResolvedCell], bool] | None":
    """Where *contract* can be asked at all: its module's rule, and nothing of a venue's draw.

    A cell a draw leaves out is measured by another of its host, so it is no gap of the page.
    """
    from tests.conformance._entry import module_of
    from tests.conformance._obligations import applicability

    rule = applicability(module_of(contract))
    return None if rule is None else rule.applies


def _asked_cells(contract: str, cells: "list[ResolvedCell]") -> "list[ResolvedCell]":
    """*cells* in every variant *contract*'s marks ask for, whatever its module's draw keeps."""
    from tests.conformance._entry import selected_cells, selection_of

    return selected_cells(cells, selection_of(contract))


@dataclass(frozen=True)
class NotChecked:
    """One place a promise is not checked: a table cell's few words, and its note."""

    short: str
    """The words the promise table's **Not checked** cell carries, beside the note number."""

    text: str
    """The note's full sentence, with the reason."""

    entry: "str | None" = None
    """The one entry this note is about; ``None`` for a domain note, which holds for every entry."""

    hosts: "frozenset[tuple[str, str]]" = frozenset()
    """The ``(kind, term)`` pairs the note names: where it is checked for an
    :attr:`only` note, else where it is not."""

    only: bool = False
    """Whether the note says where the promise IS checked ("Checked only on ...")."""


def collected_cells(
    contract: str,
    cells: "list[ResolvedCell]",
    *,
    applies: "Callable[[ResolvedCell], bool] | None",
) -> "list[ResolvedCell]":
    """Return the cells *contract* is collected on: crossed with its entries, then its domain.

    Only from the venue it is collected in (:func:`venue_cells`).
    """
    asked = _asked_cells(contract, venue_cells(contract, cells))
    return [cell for cell in asked if applies is None or applies(cell)]


def _through_a_proxied_login(rows: "list[ContractRow]") -> "list[str]":
    """Return the ids of *rows* asked on a leg with a login path, or of a user behind a proxy."""
    from tests.conformance._entry import PATH_LEGS
    from tests.conformance._obligations import selection_for

    asked = {row.surface_id: selection_for(row_of(row.surface_id)) for row in rows}
    return [
        name
        for name, one in asked.items()
        if set(PATH_LEGS) & set(one.legs) or "proxy" in one.logins
    ]


def _in_a_container(rows: "list[ContractRow]") -> "list[str]":
    """Return the ids of *rows* whose domain has the suite's containers."""
    return [row.surface_id for row in rows if CONTAINERS in row_of(row.surface_id).domain.spaces]


def venue_cells(contract: str, cells: "list[ResolvedCell]") -> "list[ResolvedCell]":
    """Return the cells of *cells* that a venue *contract*'s module is collected in.

    A module the conformance suite collects on the bed alone
    (``tests/conformance/_venue.py``, ``BED_ONLY_MODULES``) reaches only the
    kinds of host on the lab's test bed (:data:`HOST_KIND_GLOSS`); every other
    module reaches every cell.
    """
    from tests.conformance._venue import BED_ONLY_MODULES

    module = contract.split("::", maxsplit=1)[0].rsplit("/", maxsplit=1)[-1]
    if module not in BED_ONLY_MODULES:
        return list(cells)
    return [cell for cell in cells if HOST_KIND_GLOSS[cell.kind][1]]


def not_checked(
    surface_id: str,
    contract: str,
    cells: "list[ResolvedCell]",
    *,
    applies: "Callable[[ResolvedCell], bool] | None",
) -> "list[str]":
    """Say where *contract*'s promise is not checked: :func:`not_checked_notes`' sentences."""
    return [note.text for note in not_checked_notes(surface_id, contract, cells, applies=applies)]


def not_checked_notes(
    surface_id: str,
    contract: str,
    cells: "list[ResolvedCell]",
    *,
    applies: "Callable[[ResolvedCell], bool] | None",
) -> "list[NotChecked]":
    """Say where *contract*'s promise is not checked, from what the suite collects.

    Read through the suite's own functions: :func:`~tests.conformance._entry.selected_cells`
    crosses each cell with the declared entries it admits (``entries_of``), and
    *applies* is the contract's domain rule, applied to that space as
    ``tests/conformance/conftest.py``'s ``pytest_generate_tests`` does. A host
    kind no collected cell reaches is outside the domain, and the clause says
    why in :func:`reader_narrowed`'s words; an entry that reaches fewer hosts
    than the domain names where it is, or is not, checked. So does a contract
    asked only on the lab's test bed (:func:`venue_cells`), of the hosts beside it.
    """
    from tests.conformance._entry import ENTRY_REASON, project

    declared = entries_declared(contract)
    universe = project(cells)
    reachable = _asked_cells(contract, cells)
    collected = collected_cells(contract, cells, applies=applies)
    notes: "list[NotChecked]" = []
    # The domain note speaks only of hosts some declared entry reaches: a host
    # every entry withholds is not checked for the entry's reason, below.
    every = {(cell.kind, cell.cell.term) for cell in reachable}
    withheld = {(cell.kind, cell.cell.term) for cell in universe} - every
    everywhere = [cell for cell in reachable if applies is None or applies(cell)]
    domain = {(cell.kind, cell.cell.term) for cell in everywhere}
    outside_kinds = sorted(
        {kind for kind, _ in every} - {kind for kind, _ in domain}, key=list(HOST_KIND_VOICE).index
    )
    partly = sorted({pair for pair in every - domain if pair[0] not in outside_kinds})
    if outside_kinds or partly:
        names = [HOST_KIND_VOICE[kind] for kind in outside_kinds]
        names += [_host_phrase(*pair) for pair in partly]
        notes.append(
            NotChecked(
                hosts=frozenset(every - domain),
                short=f"not on {_join(names)}",
                text=(
                    f"Not checked on {_join(names)}, so not promised there: "
                    f"{reader_narrowed(surface_id)}."
                ),
            )
        )
    not_in_the_lab = domain - {(cell.kind, cell.cell.term) for cell in collected}
    if not_in_the_lab:
        names = _join([_host_phrase(*pair) for pair in sorted(not_in_the_lab)])
        notes.append(
            NotChecked(
                hosts=frozenset(not_in_the_lab),
                short=f"not on {names}",
                text=(
                    f"Not checked on {names}, so not promised there: the suite asks this only of "
                    "the hosts on the lab's test bed."
                ),
            )
        )
        domain -= not_in_the_lab
    for entry in declared:
        checked = {(cell.kind, cell.cell.term) for cell in collected if cell.entry == entry}
        missing = (domain | withheld) - checked
        if not missing:
            continue
        # A host the entry reaches but the domain drops for that entry is not
        # checked for the domain's reason, not the entry's: each gets its note.
        admitted = {(cell.kind, cell.cell.term) for cell in reachable if cell.entry == entry}
        for left_out, among, reason in (
            (missing - admitted, admitted, ENTRY_REASON.get(entry)),
            (missing & admitted, checked, reader_entry_narrowed(surface_id, entry)),
        ):
            if left_out:
                notes.append(_entry_note(entry, among=among, left_out=left_out, reason=reason))
    for unproven in VOICE[surface_id].unproven:
        about = frozenset(pair for pair in every if pair[0] in unproven.kinds)
        if not unproven.kinds or about:
            notes += [
                NotChecked(short=unproven.short, text=unproven.text, entry=entry, hosts=about)
                for entry in unproven.entries or (None,)
            ]
    return notes


def _entry_note(
    entry: str,
    *,
    among: "set[tuple[str, str]]",
    left_out: "set[tuple[str, str]]",
    reason: "str | None",
) -> NotChecked:
    """Say that *entry* is checked on *among* and not on *left_out*, by the shorter list.

    The note sits in *entry*'s own table, so it does not name the entry. An
    "only on" list is named in the note alone, and the table cell says "only on
    some hosts" beside its number: a list of hosts appears once on a page.
    """
    order = list(HOST_KIND_VOICE)
    only = bool(among) and len(among) <= len(left_out)
    pairs = among if only else left_out
    phrases = [
        _host_phrase(*pair) for pair in sorted(pairs, key=lambda p: (order.index(p[0]), p[1]))
    ]
    text, short = (
        (f"Checked only on {_join(phrases)}", "only on some hosts")
        if only
        else (f"Not checked on {_join(phrases)}", f"not on {_join(phrases)}")
    )
    return NotChecked(
        short=short,
        text=f"{text}{f': {reason}' if reason else ''}.",
        entry=entry,
        hosts=frozenset(pairs),
        only=only,
    )


def contract_rows(cells: "list[ResolvedCell] | None" = None) -> "list[ContractRow]":
    """Every surface whose contract declares entries, in :data:`SURFACES` order.

    The entries are :func:`~tests.conformance._entry.entries_declared`'s answer,
    the one reader of the ``entries`` marker; where each is not checked is
    :func:`not_checked`'s, over *cells* (the suite's own, by default).
    """
    cells = _suite_cells() if cells is None else cells
    return [
        ContractRow(
            surface_id=surface.id,
            capabilities={entry: entry_capability(surface.id, entry) for entry in entries},
            contract=surface.contract,
            entries=entries,
            notes=notes,
        )
        for surface in SURFACES
        if (entries := entries_declared(surface.contract))
        for notes in [
            not_checked_notes(
                surface.id, surface.contract, cells, applies=_domain_of(surface.contract)
            )
        ]
    ]


@dataclass(frozen=True)
class DeclaredLimitation:
    """One :class:`~otto.host.limitation.Limitation`, and every place that declares it.

    One object declared in two places is ONE record naming both, so a reader
    meets it once.
    """

    frames: "list[str]"
    """The dialect names of the command frames declaring it as ``exact_output``."""

    sessions: "list[str]"
    """The keys of :data:`~otto.host.session.SESSION_EXEC_LIMITATIONS` that declare it:
    a shell session's ``exec`` takes it."""

    limitation: "Limitation"

    consoles: "list[str]"
    """The ``console_options`` settings declaring it, as ``escapes_iac: false``
    (:attr:`~otto.host.options.ConsoleOptions.declared_limitations`)."""

    families: "list[str]" = dataclass_field(default_factory=list)
    """The host families whose :class:`~otto.host.capability_grid.HostCapabilities`
    declare it as a refused option (``sudo``, ``expects`` or ``user_refusal``)."""

    @property
    def where(self) -> str:
        """Name the declaring frames, sessions and console settings for a reader."""
        parts = []
        if self.frames:
            plural = "s" if len(self.frames) > 1 else ""
            parts.append(f"the {_join(_code(self.frames))} command frame{plural}")
        if self.sessions:
            parts.append("a session with a terminal")
        if self.consoles:
            settings = _join(_code([f"console_options.{name}" for name in self.consoles]))
            parts.append(f"a console whose host record sets {settings}")
        if self.families:
            plural = "ies" if len(self.families) > 1 else "y"
            parts.append(f"the {_join(_code(self.families))} host famil{plural}")
        return _join(parts)


def _builtin_frames() -> "list[type[CommandFrame]]":
    """Resolve the frame classes otto ships, read off ``BUILTIN_FRAMES`` alone.

    Never off ``FRAME_CLASSES``: that registry also holds a caller's frames,
    and a built-in name a caller overwrote would answer with the caller's class.
    """
    from otto.host.command_frame import BUILTIN_FRAMES

    return [cast("type[CommandFrame]", frame.ref.resolve()) for frame in BUILTIN_FRAMES]


def declared_limitations(
    *,
    frames: "list[type[CommandFrame]] | None" = None,
    sessions: "dict[str, Limitation] | None" = None,
    consoles: "dict[str, Limitation] | None" = None,
    families: "list[HostFamily] | None" = None,
) -> "list[DeclaredLimitation]":
    """Every limitation declared on *frames*, *sessions*, *consoles* and *families*: otto's own.

    Each source defaults to otto's own declarations.

    Grouped by object identity, in first-declared order (frames, then
    sessions, then console settings, then host families): a frame's is its
    ``exact_output``, a session's are
    :data:`~otto.host.session.SESSION_EXEC_LIMITATIONS`, a console
    setting's is :attr:`ConsoleOptions.declared_limitations
    <otto.host.options.ConsoleOptions.declared_limitations>`, and a family's
    are its refused options' (:class:`~otto.host.capability_grid.HostCapabilities`
    ``sudo``, ``expects`` and ``user_refusal``).
    """
    from otto.host.capability_grid import RunOption, shipped_host_families
    from otto.host.options import ConsoleOptions
    from otto.host.session import SESSION_EXEC_LIMITATIONS

    frames = _builtin_frames() if frames is None else frames
    sessions = SESSION_EXEC_LIMITATIONS if sessions is None else sessions
    consoles = ConsoleOptions.declared_limitations if consoles is None else consoles
    families = shipped_host_families() if families is None else families
    grouped: "dict[int, DeclaredLimitation]" = {}

    def record(limitation: "Limitation") -> DeclaredLimitation:
        return grouped.setdefault(
            id(limitation),
            DeclaredLimitation(frames=[], sessions=[], consoles=[], limitation=limitation),
        )

    for frame in frames:
        if frame.exact_output is not None:
            record(frame.exact_output).frames.append(frame.type_name)
    for name, limitation in sessions.items():
        record(limitation).sessions.append(name)
    for name, limitation in consoles.items():
        value = "true" if ConsoleOptions.declaring_value(name) else "false"
        record(limitation).consoles.append(f"{name}: {value}")
    for family in families:
        caps = family.capabilities
        for limitation in (caps.option_limitation(option=o) for o in get_args(RunOption)):
            if limitation is not None and family.name not in record(limitation).families:
                record(limitation).families.append(family.name)
    return list(grouped.values())


_KIND_VOICE = {
    "device": "device: the device cannot do it",
    "library": "library: a library otto builds on behaves this way",
}


def exception_label(item: "DeclaredLimitation") -> str:
    """Name the page label of *item*'s section, read off its title (what, and where)."""
    title = exception_title(item).lower()
    return "-".join(["exception", *"".join(c if c.isalnum() else " " for c in title).split()])


def exception_title(item: DeclaredLimitation) -> str:
    """Title *item*'s section with the promise it affects, and where."""
    return f"{_capitalise(item.limitation.affects)}, on {item.where}"


def _not_checked_cell(row: ContractRow, entry: str, notes: "list[str]") -> str:
    """Say in *entry*'s table where *row* is not checked: each place in words, then its note.

    "`exec` only on ... (note 2); not on a Zephyr board (note 3)", read off
    :meth:`ContractRow.notes_for` *entry*, numbered by their place in the page's
    *notes*; "--" for none.
    """
    own = sorted(row.notes_for(entry), key=lambda note: notes.index(note.text))
    if not own:
        return "--"
    return "; ".join(f"{note.short} (note {notes.index(note.text) + 1})" for note in own)


def _narrower_promise(
    surface_id: str, branch: Branch, limitations: "list[DeclaredLimitation]"
) -> str:
    """One bullet: the device *branch* applies to, then its promise.

    The device is the declaration's own place (:attr:`DeclaredLimitation.where`)
    for an arm a declaration stands behind, else its :attr:`Branch.kinds` in
    :data:`HOST_KIND_VOICE`'s words. The exception's own words stay in its
    section, reached by link; an arm whose declaration is not among
    *limitations* (a test's override) keeps them inline instead, through
    :func:`branch_capability`. On a Zephyr board the bullet also names the
    exact colour sequences the frame removes
    (:data:`~otto.host.command_frame.ZEPHYR_LEVEL_SEQUENCES`), which is what
    otto always does there, not something unmeasured.
    """
    from otto.host.command_frame import ZEPHYR_LEVEL_SEQUENCES
    from otto.host.limitation import Limitation

    declared = _resolve_declaration(branch.declared_by) if branch.declared_by else None
    item = next((i for i in limitations if i.limitation is declared), None)
    if isinstance(declared, Limitation) and item is not None:
        return (
            f"On {item.where}, `{surface_id}` does not cover {declared.affects}.\n"
            f"  - Otherwise you can {_esc(branch.capability.rstrip('.'))}.\n"
            f"  - What is lost: {{ref}}`{_capitalise(declared.affects)} <{exception_label(item)}>`."
        )
    where = (
        _join([HOST_KIND_VOICE[kind] for kind in branch.kinds]) or branch.where or "some devices"
    )
    bullet = (
        f"On {where}, `{surface_id}` holds in a narrower form.\n"
        f"  - You can {_esc(branch_capability(branch).rstrip('.'))}."
    )
    if "bed-zephyr" in branch.kinds:
        sequences = _join(
            [f"`{seq.encode('unicode_escape').decode('ascii')}`" for seq in ZEPHYR_LEVEL_SEQUENCES]
        )
        bullet += (
            f"\n  - The colour codes removed are exactly {sequences}, wherever they occur in "
            "the output, so a command that writes one of those sequences itself loses it."
        )
    return bullet


@dataclass(frozen=True)
class ZephyrRecorded:
    """What the recorded Zephyr transcripts show, read off the recordings themselves."""

    releases: "list[str]"
    """Every Zephyr release a recording was made on."""

    empty_on: "list[str]"
    """The releases on which some recorded command's ``value`` is empty."""

    leading_spaces: bool
    """Whether some recorded ``value`` has a line that starts with a space."""

    trailing_spaces: bool
    """Whether some recorded ``value`` has a line that ends with a space."""


def zephyr_recorded() -> ZephyrRecorded:
    """Read :class:`ZephyrRecorded` off ``tests/unit/host/shell_transcripts/*.json``."""
    from tests._fixtures.shell_transcripts import recordings

    zephyr = [data for data in recordings().values() if data["release"].startswith("zephyr-")]
    values = [(data["release"], entry["value"]) for data in zephyr for entry in data["commands"]]
    lines = [line for _, value in values for line in value.split("\n")]
    return ZephyrRecorded(
        releases=sorted({data["release"] for data in zephyr}),
        empty_on=sorted({release for release, value in values if value == ""}),
        leading_spaces=any(line.startswith(" ") for line in lines),
        trailing_spaces=any(line.endswith(" ") for line in lines),
    )


def _release_words(releases: "list[str]") -> str:
    """``["zephyr-2.7", "zephyr-3.7"]`` as "Zephyr 2.7 and 3.7"."""
    numbers = [release.removeprefix("zephyr-") for release in releases]
    return f"Zephyr {_join(numbers)}" if numbers else ""


def _zephyr_unrecorded(recorded: "ZephyrRecorded | None" = None) -> str:
    """Say what output on a Zephyr board is undefined, from what the recordings show.

    The caveats of ``tests/unit/host/shell_transcripts/README.md``, said from the
    recordings' own data where they are data: on which releases empty output
    was recorded, and whether a line with spaces at either end ever was.
    """
    recorded = zephyr_recorded() if recorded is None else recorded
    unmeasured = [
        "a `\\r` the program itself writes",
        "output that does not end with a newline",
    ]
    without_empty = [r for r in recorded.releases if r not in recorded.empty_on]
    if without_empty:
        seen = (
            f" (on {_release_words(recorded.empty_on)} a command with no output was "
            "recorded, and it arrives as nothing)"
            if recorded.empty_on
            else ""
        )
        unmeasured.append(f"empty output on {_release_words(without_empty)}{seen}")
    if not recorded.trailing_spaces:
        kept = (
            " (spaces at the start of a line, as `help` writes, are recorded and kept)"
            if recorded.leading_spaces
            else ""
        )
        unmeasured.append(f"spaces at the end of a line{kept}")
    if not recorded.leading_spaces:
        unmeasured.append("spaces at the start of a line")
    unmeasured += [
        "an info-level coloured line",
        "plain output followed by an error line",
        (
            "a `\\r\\n` the command writes itself (seen once, not recorded: `log status` "
            "arrives as `\\r\\r\\n`)"
        ),
    ]
    return (
        "- On a Zephyr board, output that no recording of a firmware command shows "
        "(`tests/unit/host/shell_transcripts/README.md`): "
        + "; ".join(unmeasured)
        + ". Exact output is promised there only for the firmware's own commands, as above."
    )


@dataclass(frozen=True)
class EntryVoice:
    """How one entry reaches the command contract pages: on whose page, in what words."""

    page: str
    """The :data:`COMMAND_PAGES` key whose page carries this entry's promises."""

    lead: str
    """The words a promise row on that page reads under: "With `exec` you can"."""

    heading: str = ""
    """The section of the page this entry's table sits under; empty for the page's own command."""

    about: "tuple[str, ...]" = ()
    """What this entry is, said under :attr:`heading` before its table."""


#: Which command page each entry's promises are on: THE entry -> page mapping.
#: Keyed by the entry vocabulary of ``tests/conformance/_entry.py``;
#: :func:`render_command_contracts` raises on a command entry (``ALL_ENTRIES``) with no
#: line here, so a new one cannot reach the suite without a page. Any other entry is a
#: section of the page it maps to, or is in :data:`UNPAGED_ENTRY_VOICE`.
ENTRY_VOICE = {
    "run": EntryVoice(page="run", lead="With `run` you can"),
    "exec": EntryVoice(page="exec", lead="With `exec` you can"),
    "session": EntryVoice(
        page="run",
        lead="On a named session you can",
        heading="What a named session promises",
        about=(
            "`host.open_session(name)` opens a further shell session on the host, and you",
            "run a command on it with the session's own `run`.",
        ),
    ),
    "app_shell": EntryVoice(
        page="run",
        lead="In an application shell you can",
        heading="What an application shell promises",
        about=(
            "An application shell is a program with a prompt of its own, such as a database",
            "client, that you enter on a session and send commands to with its own `run`.",
        ),
    ),
}


@dataclass(frozen=True)
class CommandPage:
    """One command's page under ``docs/command-contracts/``: the words only it says."""

    title: str
    """The page's heading."""

    summary: str
    """What the command does, in the overview's list of commands."""

    opening: "tuple[str, ...]"
    """The page's first sentences: what the command is, and how you issue it."""

    session_rules: "tuple[str, ...]" = ()
    """Which session the command takes, as markdown lines."""

    session_cases: "tuple[SessionCase, ...]" = ()
    """The same, as one case per line: rendered after :attr:`session_rules`, and
    each driven through otto's real session choice by
    ``tests/unit/host/test_exec_session_choice.py``, so a change of choice fails
    a test."""


@dataclass(frozen=True)
class SessionCase:
    """One case a command page lists: which session the command takes, and when."""

    id: str
    """What is decided, the key ``tests/unit/host/test_exec_session_choice.py``
    builds its hosts by: ``shared``, ``pooled-terminal``, ``pooled-no-terminal``
    or ``container``."""

    session: str
    """The session, in a reader's words."""

    when: str
    """When the command takes it, in a reader's words."""

    note: str = ""
    """A sentence printed after the case, such as that part of it is not tested."""


#: The cases the ``exec`` page lists, each a line of that page and a test case.
EXEC_SESSION_CASES = (
    SessionCase(
        "shared",
        "the host's one persistent shell session, the one `run` uses",
        "the host is reached over `console` (a console serves one client), or is an "
        "embedded host such as a Zephyr board, whatever the call needs; concurrent "
        "calls take turns on it. On a console a call with a `user` switches the "
        "session to that user for the call and back; an embedded host refuses `user`",
    ),
    SessionCase(
        "pooled-terminal",
        "a shell session otto keeps for `exec` beside the one `run` uses, with a terminal",
        "the host is reached over `telnet`; or over `ssh` where the call has a "
        "terminal: `terminal` unset or `True`, or a call that needs one (it passes "
        "`expects` (patterns otto answers while the command runs, such as a password "
        "prompt) or `sudo=True`), runs as a "
        "`user` otto cannot log in as directly, the host's login is **proxied** (otto "
        "logs in as one account and then switches to the one it runs as; "
        "[Credentials and login proxies]"
        "(../configuration/host-sources.md#credentials-and-login-proxies)), or the "
        "host declares a **session-setup hook** (project code otto runs on every "
        "shell session it opens; {ref}`Session setup <per-host-session-setup>`); a "
        "call with a `user` runs in a session opened as that user, over their own SSH "
        "connection where they have SSH credentials of their own",
        note=(
            "What the suite checks through a proxied login is under "
            "{ref}`What is not covered at all <command-contracts-not-covered>`."
        ),
    ),
    SessionCase(
        "pooled-no-terminal",
        "a shell session otto keeps for `exec` beside the one `run` uses, without a terminal",
        "the host is reached over `ssh`, the call passes `terminal=False` and none of "
        "the cases above applies, including "
        "`exec(user=...)` for a user with SSH credentials of their own, over an SSH "
        "connection as that user; or the host is the local host, whose sessions read "
        "a pipe (each call opens one of its own and closes it after)",
    ),
    SessionCase(
        "container",
        "`docker exec` through the container's parent host, as one of the parent's own "
        "`exec` calls",
        "the host is a docker container",
    ),
)


def _session_case_lines(cases: "tuple[SessionCase, ...]") -> "list[str]":
    """*cases* as markdown: one bullet per case."""
    return [
        f"- {_capitalise(case.session)}: when {case.when}.{f' {case.note}' if case.note else ''}"
        for case in cases
    ]


#: Every command with a contract page, in the order the overview lists them. A
#: command's page carries the entries :data:`ENTRY_VOICE` maps to its key.
COMMAND_PAGES = {
    "run": CommandPage(
        title="`run`: a command in the host's session",
        summary="sends a command to the host's one persistent shell session",
        opening=(
            "`run` sends a command to the host's one persistent shell session, so what",
            "one command changes there (the working directory, a variable) is still",
            "there for the next. You call it from Python, as",
            "{meth}`Host.run <otto.host.host.Host.run>`; the CLI has no `run`.",
        ),
        session_rules=(
            "`run` always uses the host's one persistent shell session, whatever the",
            "host's term. On an embedded host, such as a Zephyr board, that session is",
            "the board's one console session.",
        ),
    ),
    "exec": CommandPage(
        title="`exec`: a one-off command",
        summary="runs a one-off command, on a session of its own or the host's one session",
        opening=(
            "`exec` runs a one-off command. On most hosts it runs on a session of its",
            "own and shares nothing with `run`. On a console it starts from what `run`",
            "left and leaves nothing behind. On an embedded host it shares `run`'s",
            "session too; a Zephyr shell, whose frame does not isolate, keeps what",
            "it changes (not measured on a board)",
            "({ref}`what an exec shares with run <exec-session>`,",
            "{ref}`shell state <exec-frame-shell-state>`). From the",
            "CLI it is `otto host <id> exec` ({doc}`/cli/host/exec`); from",
            "Python, {meth}`Host.exec <otto.host.host.Host.exec>`.",
        ),
        session_cases=EXEC_SESSION_CASES,
    ),
}

COMMAND_CONTRACTS_LABEL = "command-contracts"
"""The overview page's label: what another page links to for the general rules."""


def command_page_label(command: str) -> str:
    """Name the label of *command*'s page: ``command-contract-exec``."""
    return f"command-contract-{command}"


def _contract_page_header(source: str) -> "list[str]":
    """Return the generated-file comment every command contract page opens with."""
    return [
        "<!-- GENERATED FILE -- do not edit by hand.",
        "     scripts/render_support_matrix.py (render_command_contracts) renders this",
        f"     from {source}.",
        "     Regenerate with `uv run python -m scripts.render_support_matrix`;",
        "     edits are overwritten. -->",
        "",
    ]


def entries_on_page(command: str) -> "list[str]":
    """Return the entries :data:`ENTRY_VOICE` puts on *command*'s page, in entry order."""
    from tests.conformance._entry import DECLARABLE_ENTRIES

    return [
        entry
        for entry in DECLARABLE_ENTRIES
        if entry in ENTRY_VOICE and ENTRY_VOICE[entry].page == command
    ]


def _check_page_mapping() -> None:
    """Refuse an entry with no page, or a page no entry reaches."""
    from tests.conformance._entry import ALL_ENTRIES

    problems = [
        f"entry {e!r} has no line in ENTRY_VOICE" for e in ALL_ENTRIES if e not in ENTRY_VOICE
    ]
    problems += [
        f"entry {entry!r} maps to {voice.page!r}, which COMMAND_PAGES does not hold"
        for entry, voice in ENTRY_VOICE.items()
        if voice.page not in COMMAND_PAGES
    ]
    problems += [
        f"known gap keyed to {command!r}, which COMMAND_PAGES does not hold"
        for command in KNOWN_GAPS
        if command not in COMMAND_PAGES
    ]
    problems += [
        f"per-host forms keyed to {command!r}, which COMMAND_PAGES does not hold"
        for command in HOST_OPTION_FORMS
        if command not in COMMAND_PAGES
    ]
    problems += [
        f"command page {command!r} carries no entry"
        for command in COMMAND_PAGES
        if not any(voice.page == command for voice in ENTRY_VOICE.values())
    ]
    if problems:
        raise ValueError(
            "the command contract pages cannot be laid out:\n  " + "\n  ".join(problems)
        )


def _narrowed(rows: "list[ContractRow]") -> "list[tuple[str, Branch]]":
    """Every ``(surface id, arm)`` whose promise is narrower on some device than its row says.

    Only a row checked through some entry with a command page: the section speaks of
    "a command's page", and an entry with none says its own arms in its paragraph
    (:func:`unpaged_entry_paragraphs`).
    """
    return [
        (row.surface_id, branch)
        for row in rows
        if _paged(row)
        for branch in VOICE[row.surface_id].branches
    ]


def _paged(row: "ContractRow") -> bool:
    """Whether *row* is checked through some entry that has a command page."""
    return any(entry in ENTRY_VOICE for entry in row.entries)


def render_command_contracts(
    *,
    rows: "list[ContractRow] | None" = None,
    limitations: "list[DeclaredLimitation] | None" = None,
    cells: "list[ResolvedCell] | None" = None,
) -> "dict[str, str]":
    """Render every page of ``docs/command-contracts/``, keyed by file name.

    DECLARED, like :func:`render_families`: read off the ``entries`` marker on
    each command contract (:func:`contract_rows`) and the limitations the
    built-in frames, shell sessions and console settings declare
    (:func:`declared_limitations`). ``index.md`` is the overview, holding what
    every command shares; each :data:`COMMAND_PAGES` key gets a page carrying
    the entries :data:`ENTRY_VOICE` maps to it. *rows*, *limitations* and
    *cells* (the suite's cells, which *rows* and the proxied-login sentence are
    read from) replace a source, for a test.
    """
    _check_page_mapping()
    cells = _suite_cells() if cells is None else cells
    rows = contract_rows(cells) if rows is None else rows
    limitations = declared_limitations() if limitations is None else limitations
    labels = [exception_label(item) for item in limitations]
    if len(set(labels)) != len(labels):
        raise ValueError(f"two declared limitations share a section label: {labels}")
    pages = {"index.md": render_contracts_overview(rows, limitations, cells)}
    for command in COMMAND_PAGES:
        pages[f"{command}.md"] = render_command_page(command, rows, limitations)
    return pages


#: What each kind of host the suite reaches is, for a first-time reader, and
#: whether it needs the lab (``True``: on the lab's test bed) or runs on the
#: machine running the suite (``False``). Keyed as :data:`HOST_KIND_VOICE`;
#: :func:`render_contracts_overview` raises on a kind with no line here.
HOST_KIND_GLOSS = {
    "bed-unix": ("a full Linux system, with the GNU tools and bash", True),
    "bed-busybox": (
        "a small Linux system whose commands and shell (ash) all come from BusyBox",
        True,
    ),
    "bed-zephyr": (
        "a small board running the Zephyr operating system, driven through its own shell",
        True,
    ),
    "local": ("the machine otto itself runs on", False),
    "loopback-ssh": ("the same machine, reached over SSH as if it were remote", False),
    "busybox-artifact": (
        (
            "BusyBox's commands (its applets) put on the `PATH` of a `run` session on the "
            "local machine, standing in for a BusyBox device without a lab"
        ),
        False,
    ),
    "bed-container": ("started on a lab host and reached through it, for some promises only", True),
    "bed-ftp-jail": (
        "where an absolute path names another file to `ftp` than to every other command",
        True,
    ),
}


def _host_kind_lines(cells: "list[ResolvedCell]") -> "list[str]":
    """List the overview's kinds of host, glossed and tagged with where each runs.

    Each names the terms the suite reaches it over, read from *cells*. A kind that is in none of
    them (a container, which only some promises are asked of) has its own words on the page.
    """
    asked = {cell.kind for cell in cells}
    missing = [kind for kind in HOST_KIND_VOICE if kind not in HOST_KIND_GLOSS]
    if missing:
        raise ValueError(f"host kinds with no words in HOST_KIND_GLOSS: {missing}")
    terms: "dict[str, set[str]]" = {}
    for cell in cells:
        if cell.cell.term != "local" and cell.kind != "loopback-ssh":
            terms.setdefault(cell.kind, set()).add(cell.cell.term)
    lines = []
    for needs_lab, place in ((False, "Needing no lab:"), (True, "On the lab's test bed:")):
        lines += [f"{place}", ""]
        for kind, words in HOST_KIND_VOICE.items():
            if HOST_KIND_GLOSS[kind][1] is not needs_lab or kind not in asked:
                continue
            over = f" Reached over {_join(_code(sorted(terms[kind])))}." if kind in terms else ""
            lines.append(f"- **{_capitalise(words)}**: {HOST_KIND_GLOSS[kind][0]}.{over}")
        lines.append("")
    return lines


#: Words the pages use that a newcomer may not know, glossed once on the overview.
GLOSSARY = {
    "lab": "the hosts a project describes in its lab file, which otto connects to",
    "test bed": "the virtual machines and emulated boards otto's own lab tests against",
    "ash": "BusyBox's shell",
    "BusyBox applets": "the small commands BusyBox provides, one program standing in for many",
    "echo": "a terminal sending back each character typed, so it shows on screen",
    "IAC": (
        "the telnet byte 0xFF, which starts a telnet command; `escapes_iac` in a "
        "console's settings says whether its server doubles a 0xFF the command wrote"
    ),
    "proxied login": (
        "otto logs in as one account, then switches to the one it runs as "
        "([Credentials and login proxies]"
        "(../configuration/host-sources.md#credentials-and-login-proxies))"
    ),
    "session-setup hook": (
        "project code otto runs on every shell session it opens "
        "({ref}`Session setup <per-host-session-setup>`)"
    ),
}


def _signalled() -> "CommandResult":
    """Build the failed result of a command killed by SIGTERM, as a shell reports it."""
    import signal as _signal

    from otto.host.exit_status import exit_status_of
    from otto.result import CommandResult
    from otto.utils import Status

    # A nonzero exit status means `Failed`: product code has no shared owner for that decision yet.
    return CommandResult(status=Status.Failed, retcode=exit_status_of(-_signal.SIGTERM))


def _timed_out_example() -> "CommandResult":
    """Build a timed-out result with the one function that builds every one."""
    from otto.host.session import ExecOutput, timed_out_result

    return timed_out_result(cmd="sleep 60", timeout=5.0, output=ExecOutput())


def exception_link(item: DeclaredLimitation) -> str:
    """Link *item*'s section on the overview, with readable text.

    A role's explicit text cannot carry a code span, so the text is the
    section's title with its backticks dropped.
    """
    return f"{{ref}}`{exception_title(item).replace('`', '')} <{exception_label(item)}>`"


def _line_budget_link(limitations: "list[DeclaredLimitation]") -> str:
    """Link the line-length exception's section: the one place its rule is stated."""
    from otto.host.session import LINE_BUDGET_LIMITATION

    item = next((i for i in limitations if i.limitation is LINE_BUDGET_LIMITATION), None)
    return exception_link(item) if item else "[Declared exceptions](#declared-exceptions)"


def _not_checked_example(rows: "list[ContractRow]") -> str:
    """Say where one promise is or is not checked, read off the first note in *rows* with hosts.

    An "only on" note is preferred, since it lists where the promise holds.
    """
    order = list(HOST_KIND_VOICE)
    found = [
        (r, n)
        for r in rows
        if _paged(r)
        for n in r.notes
        if n.hosts and (n.entry is None or n.entry in ENTRY_VOICE)
    ]
    found.sort(key=lambda pair: not pair[1].only)
    if not found:
        return "a promise a command's page marks as not checked somewhere."
    row, note = found[0]
    pairs = sorted(note.hosts, key=lambda p: (order.index(p[0]), p[1]))
    where = _join([_host_phrase(*pair) for pair in pairs])
    through = f" through `{note.entry}`" if note.entry else ""
    if note.only:
        return f"`{row.surface_id}` is checked{through} only on {where}."
    return f"`{row.surface_id}` is not checked{through} on {where}."


#: The entries a contract may declare that have no command page, as the overview
#: names them: a heading, and why the entry has no page.
#: :func:`unpaged_entry_paragraphs` raises on such an entry with no line here.
UNPAGED_ENTRY_VOICE = {
    "login": (
        "Login",
        (
            "`otto host <id> login` hands your terminal to the host's shell and gives you "
            "no command's result, so it has no page of its own"
        ),
    ),
}


def _hosts_by_terms(pairs: "set[tuple[str, str]]") -> str:
    """Name ``(kind, term)`` *pairs* for a reader, kinds sharing their terms named together.

    "a GNU/Linux machine and a BusyBox device over `ssh` and `telnet`, and on a
    GNU/Linux machine over `console`": the widest group first.
    """
    order = list(HOST_KIND_VOICE)
    kinds_by_term: "dict[str, set[str]]" = {}
    for kind, term in pairs:
        kinds_by_term.setdefault(term, set()).add(kind)
    groups: "dict[tuple[str, ...], list[str]]" = {}
    for term in sorted(kinds_by_term):
        kinds = tuple(sorted(kinds_by_term[term], key=order.index))
        groups.setdefault(kinds, []).append(term)
    ranked = sorted(groups.items(), key=lambda group: (-len(group[0]), order.index(group[0][0])))
    return ", and on ".join(
        f"{_join([HOST_KIND_VOICE[kind] for kind in kinds])} over {_join(_code(terms))}"
        for kinds, terms in ranked
    )


def unpaged_entry_paragraphs(rows: "list[ContractRow]", cells: "list[ResolvedCell]") -> "list[str]":
    """Return the overview's lines for each declared entry that has no command page.

    Per such entry, a heading (:data:`UNPAGED_ENTRY_VOICE`) and one paragraph per
    promise checked through it: the promise, where it is checked through a direct
    login and through a proxied one (read from the cells the contract is collected
    on, :func:`collected_cells`), where it is not (:attr:`Voice.unpaged_not_checked`),
    and its known failures (:func:`known_failure_lines`), which a command page
    would list under its known gaps.
    """
    from tests.conformance._entry import is_leg

    by_entry: "dict[str, list[ContractRow]]" = {}
    for row in rows:
        for entry in row.entries:
            if entry not in ENTRY_VOICE:
                by_entry.setdefault(entry, []).append(row)
    missing = sorted(entry for entry in by_entry if entry not in UNPAGED_ENTRY_VOICE)
    if missing:
        raise ValueError(
            f"entries with no command page and no line in UNPAGED_ENTRY_VOICE: {missing}"
        )
    lines: "list[str]" = []
    for entry, own in by_entry.items():
        heading, why = UNPAGED_ENTRY_VOICE[entry]
        lines += [f"### {heading}", "", f"{_capitalise(why)}."]
        for row in own:
            collected = [
                cell
                for cell in collected_cells(row.contract, cells, applies=_domain_of(row.contract))
                if cell.entry == entry
            ]
            direct = {(cell.kind, cell.cell.term) for cell in collected if not is_leg(cell)}
            proxied = {(cell.kind, cell.cell.term) for cell in collected if is_leg(cell)}
            sentences = [f"`{row.surface_id}`: you can {row.capabilities[entry]}."]
            if direct:
                sentences.append(f"Checked on {_hosts_by_terms(direct)}.")
            if proxied:
                sentences.append(
                    "A login as another user through a login proxy (`--user`) is checked "
                    f"only on hosts that declare such a user: {_hosts_by_terms(proxied)}."
                )
            sentences += list(VOICE[row.surface_id].unpaged_not_checked)
            lines += ["", " ".join(sentences)]
            # With no page, the entry's known gaps are listed here, under its promise.
            failing = known_failure_lines([row.surface_id], entry=entry)
            if failing:
                lines += ["", f"{KNOWN_GAPS_HEADING}:", ""]
                lines += [f"- {line}" for line in failing]
        lines.append("")
    return lines


def render_contracts_overview(
    rows: "list[ContractRow]",
    limitations: "list[DeclaredLimitation]",
    cells: "list[ResolvedCell]",
) -> str:
    """Render ``docs/command-contracts/index.md``: what every command's contract shares."""
    from otto.host.host import DEFAULT_COMMAND_TIMEOUT

    timed_out = _timed_out_example()
    signalled = _signalled()
    lines = _contract_page_header(
        "the `entries` marker on each command contract and the limitations\n"
        "     declared on otto's built-in command frames, shell sessions and console settings"
    )
    lines += [
        f"({COMMAND_CONTRACTS_LABEL})=",
        "",
        "# Command contracts",
        "",
        "A **command contract** is a promise otto makes about the result of a",
        "command you run on a host -- its exit code, its output, its timeout --",
        "together with the test that checks it. This page holds what every command",
        "shares. Each command's own page, listed below, says which promises are",
        "checked through it, and where.",
        "",
        "## Three words",
        "",
        "| Word | Means | Examples |",
        "| --- | --- | --- |",
        "| **term** | how otto reaches the host | `ssh`, `telnet`, `console` |",
        "| **entry** | which call you made | `run`, `exec` |",
        (
            "| **session** | which shell session the command then ran on | listed in "
            "[Which session your command takes](#which-session-your-command-takes) |"
        ),
        "",
        "A host's term is set in its record in the lab file",
        "({doc}`Host options </configuration/host-options>`). The session follows from",
        "the term, the entry and the call's arguments; each command's page says how.",
        "Other words these pages use:",
        "",
        *[f"- **{word}**: {meaning}." for word, meaning in GLOSSARY.items()],
        "",
        "## What you see",
        "",
        "From the CLI, `otto host <id> exec` shows the command's output as it runs and",
        (
            f"exits with the command's exit code, or {timed_out.exit_code} when the "
            "command never finished."
        ),
        "A timed-out command prints `Command timed out after <N>s` as an error, after",
        "the output it wrote before the budget expired, and the exit code is",
        f"{timed_out.exit_code}",
        "({doc}`/cli/host/exec`, {ref}`the host exit codes <host-exit-codes>`). When",
        "the shell did not answer otto's interrupt either (a console whose far end",
        "died), the error goes on to say that the session is dead",
        "({ref}`the timed-out result <timed-out-command-result>`). From",
        "Python, `run` and `exec` hand back a {class}`~otto.result.CommandResult` whose",
        "fields hold the same answers: `retcode` is the command's own return code,",
        "`exit_code` is what the CLI exits with, and `output` is the text. For",
        "example (the result built here stands for what `await host.exec(...)`",
        "returns):",
        "",
        "```{doctest}",
        ">>> from otto.result import CommandResult",
        ">>> from otto.utils import Status",
        ">>> result = CommandResult(",
        '...     status=Status.Success, retcode=0, output="hello"',
        "... )",
        ">>> result.retcode, result.timed_out, result.output",
        "(0, False, 'hello')",
        "```",
        "",
        "## The commands covered",
        "",
        *[
            f"- {{doc}}`{command} <{command}>`: {page.summary}."
            for command, page in COMMAND_PAGES.items()
        ],
        "",
        "A command not listed here has no contract yet: nothing on these pages is",
        "promised for it.",
        "",
        "```{toctree}",
        ":hidden:",
        "",
        *COMMAND_PAGES,
        "```",
        "",
        *unpaged_entry_paragraphs(rows, cells),
        "(command-contracts-checked)=",
        "",
        "## How otto checks a contract",
        "",
        "Each promise has a test in otto's conformance suite. The suite runs the test",
        "once through each entry it declares, on each **kind of host** below. Some",
        "need no lab and run on the machine running the suite; the rest are on the",
        "lab's **test bed**, the virtual machines and emulated boards otto's own lab",
        "tests against.",
        "",
        *_host_kind_lines(cells),
        "What is expected of each kind of host, and what a release measured, is in the",
        "{doc}`support matrix </architecture/support-matrix>`, and what is known to fail on",
        "each kind of host is under {ref}`Known failures <known-failures>` there.",
        "",
        "(command-contracts-promise-id)=",
        "",
        "Each promise has a **Promise id**: a fixed name, shared by every command's",
        "page and by the support matrix. The `exec-` at the start of most ids is",
        "historical; it does not mean the `exec` command.",
        "",
        "## Which session your command takes",
        "",
        "otto picks the session for each call. `run` always takes the host's one",
        "persistent shell session; `exec` takes one of these:",
        "",
        *[f"- {_capitalise(case.session)}." for case in EXEC_SESSION_CASES],
        "",
        "Each command's page says when it takes each.",
        "",
        "(command-contracts-not-promised)=",
        "",
        "## How to read what is not promised",
        "",
        "A promise holds where it is checked, unless a declared exception says",
        "otherwise. Anything else is not promised, in one of three ways:",
        "",
        "1. **Not checked.** The promise exists, but no test covers this kind of host",
        "   or this entry, so it is not promised there. A command's page says where,",
        "   beside each promise, with a numbered note saying why. For example,",
        f"   {_not_checked_example(rows)}",
        "2. **A declared exception.** The device, or a library otto is built on (such",
        "   as telnetlib3), makes the promise impossible, and otto says so in its",
        "   code. Each is listed [below](#declared-exceptions) with its measurements.",
        "   For example, a long line typed into a terminal is cut.",
        "3. **Undefined.** There is no promise at all, because no device has been",
        "   measured behaving this way. Each is listed under",
        "   [Undefined](#undefined-never-measured-so-not-promised). For example, what",
        "   a tab looks like on a terminal that turns tabs into spaces.",
        "",
        "## What the output and timeout promises mean",
        "",
        "What a command's output holds, line by line, is defined in",
        "{ref}`What a command's output holds <command-output-contract>`.",
        "",
        f"The time budget is the call's `timeout`: {DEFAULT_COMMAND_TIMEOUT:g} seconds by",
        "default ({data}`~otto.host.host.DEFAULT_COMMAND_TIMEOUT`), for `run` and",
        "`exec` alike, and `--timeout` on the CLI. A command that outlives it does",
        f"not raise. Its result has `timed_out` set to `{timed_out.timed_out}`, `status`",
        f"`Status.{timed_out.status.name}`, `retcode` `{timed_out.retcode}` (the command",
        "never finished, so it has no exit code of its own) and `exit_code`",
        f"`{timed_out.exit_code}`; `otto host <id> exec` exits {timed_out.exit_code}.",
        "Its `output` begins with the timeout line (for a 5-second budget,",
        f"`{timed_out.output.splitlines()[0]}`); the rest of its shape is in",
        "{ref}`Timed out <timed-out-command-result>`. `retcode` `-1` also means",
        "other things, so `timed_out` is the field that tells a timeout apart",
        "([The Result family](../architecture/utilities/results.md#the-result-family)).",
        "",
        "On a Zephyr board a command's `retcode` is the firmware's own return value,",
        "in negative-errno style (`-8` for an unknown command), not a POSIX exit",
        "status, and a failed command's `exit_code` is that same negative value",
        "([Exit codes](../architecture/utilities/results.md#exit-codes) says the one",
        "value it cannot carry).",
        "",
        f"A command that fails has `status` `Status.{signalled.status.name}`, and its `exit_code`",
        "is its `retcode`. One killed by signal N fails the same way, with `retcode`",
        f"128+N: `kill -TERM` reads `{signalled.retcode}`, and `exit_code`",
        f"`{signalled.exit_code}`",
        "({ref}`A command killed, timed out or interrupted <command-ends-abnormally>`).",
        "",
    ]
    narrower = _narrowed(rows)
    if narrower:
        lines += [
            "(command-contracts-narrower)=",
            "",
            "## Where a device gets a narrower promise",
            "",
            "On these devices the promise a test can check is narrower than a command's",
            "page says, and only the narrower one is promised there, for every command:",
            "",
        ]
        # A device with several narrower forms of one promise is one bullet that lists them.
        forms: "dict[str, list[str]]" = {}
        for surface_id, branch in narrower:
            where, _, form = _narrower_promise(surface_id, branch, limitations).partition("\n")
            forms.setdefault(where, []).append(form)
        lines += ["\n".join([f"- {where}", *said]) for where, said in forms.items()]
        lines.append("")
    lines += ["(command-contracts-not-covered)=", "", "## What is not covered at all", ""]
    if not any(cell.proxied_login for cell in cells):
        if any(cell.proxied is not None for cell in cells):
            lines += [
                "No host the conformance suite reaches has a **proxied** login of its",
                "own. The suite gives some of its hosts one, and checks these promises",
                "through it:",
                f"{_join(_code(_through_a_proxied_login(rows)))}.",
                "Every other promise on these pages is covered through a proxied login by",
                "unit tests only.",
                "",
            ]
        else:
            lines += [
                "No host the conformance suite reaches has a **proxied** login, so the",
                "session a proxied login takes is covered by unit tests only, and none of",
                "the promises on these pages is checked through it.",
                "",
            ]
    lines += [
        "A docker container's `exec` is designed to follow its parent host's session",
        "({ref}`What a command's output holds <command-output-contract>`). otto's tests",
        "reach two containers, an Alpine one and a CentOS one, and check these",
        "promises there:",
        f"{_join(_code(_in_a_container(rows)))}.",
        "There `login-frame` is checked for a login from Python, with",
        "{meth}`~otto.host.BaseHost.login`, and not for `otto host <id> login`.",
        "Nothing else on these pages is promised for a container.",
        "",
    ]
    lines += [
        "## Declared exceptions",
        "",
        "Where a device's firmware or shell, or a library otto is built on, makes a",
        "promise impossible, otto declares the exception in its code, next to what",
        "it applies to. Each is described once, here; a command's page links the ones",
        "that apply to it.",
        "",
    ]
    if limitations:
        kinds = list(dict.fromkeys(item.limitation.kind for item in limitations))
        # A Kind column only while the kinds differ: one kind on every row says nothing.
        mixed = len(kinds) > 1
        lines += [
            "| Exception |" + (" Kind |" if mixed else "") + " In short |",
            "| --- |" + (" --- |" if mixed else "") + " --- |",
        ]
        lines += [
            f"| {exception_link(item)} |"
            + (f" {_KIND_VOICE.get(item.limitation.kind, item.limitation.kind)} |" if mixed else "")
            + f" {_esc(item.limitation.summary or item.limitation.reason)} |"
            for item in limitations
        ]
        lines += [
            "",
            "Each section below gives the exception's **kind**: "
            + "; ".join(f"{_KIND_VOICE.get(kind, kind)}" for kind in _KIND_VOICE)
            + ".",
        ]
        for item in limitations:
            lines += [
                "",
                f"({exception_label(item)})=",
                "",
                f"### {exception_title(item)}",
                "",
                (
                    f"Where: {item.where}. Kind: "
                    f"{_KIND_VOICE.get(item.limitation.kind, item.limitation.kind)}."
                ),
                "",
                item.limitation.reason,
                "",
                "Measured (the lab detail, for the evidence):",
                "",
            ]
            lines += [f"- {measurement}" for measurement in item.limitation.measured_on]
    else:
        lines.append("None declared.")
    lines += [
        "",
        "(command-contracts-undefined)=",
        "",
        "## Undefined: never measured, so not promised",
        "",
        "These are not declared exceptions, because no device has been measured",
        "producing them:",
        "",
        "- A terminal that changes line endings in a way otto cannot undo exactly.",
        "  The session reports its line-ending mapping as `unknown(...)`",
        "  (`otto host <id> probe` prints it), returns the output as it arrived, and",
        "  logs a warning once. What a command's output looks like there is not",
        "  promised.",
        "- A tab a command writes, on a terminal that turns tabs into spaces, where",
        "  otto could not switch that off (with `stty tab0`; the device has no `stty`,",
        "  or its `stty` refuses). The session reports its mapping with",
        "  `, tabs expanded` after it, logs a warning once, and the tab arrives as",
        "  spaces.",
        "- Output after a command changes its own terminal settings on a shell",
        "  session, whether `run` or `exec` reached it: for example",
        "  `stty -onlcr`, which stops the terminal turning a newline into `\\r\\n`, or",
        "  a program that leaves the terminal in raw mode, passing every byte through",
        "  unchanged. The session measured its terminal when it opened and does not",
        "  measure again until a new session opens",
        "  ({ref}`What a command's output holds <command-output-contract>`).",
        _zephyr_unrecorded(),
        "- An `exec(sudo=True)` whose sudo or su asks for a password that otto answers,",
        "  where no device measures it. Password sudo over `ssh` is measured on the",
        "  lab's test1 (sudo's default timestamp) and test3 (`timestamp_timeout=0`):",
        "  the command reads end of file. Password sudo over `telnet` or on a console,",
        "  and password su on any host (every lab host that elevates with su",
        "  logs in as root), are checked only against a stand-in sudo and su.",
        "  Whether the password prompt otto answers appears in the returned value is",
        "  not promised either, for `run` and `exec` alike.",
        "  On BusyBox 1.16.1, an `exec` for which otto answers a password",
        "  is expected to fail with that shell's `Bad file descriptor` (status 2): otto",
        "  keeps the terminal for the password on file descriptor 3 (`3<&0`), and",
        "  BusyBox 1.16.1's shell refuses to copy file descriptor 0. The refusal of",
        "  `3<&0` itself was seen on the lab's BusyBox 1.16.1 device on 2026-11-14;",
        "  the password case has not been run on a device. An `exec` for which otto",
        "  answers no password does not open file descriptor 3 and runs there.",
        "- After a timed-out command on an ssh `exec`, or on a shell session (`run`, or an",
        "  `exec` through a shell session), what happens to the processes the command",
        "  started other than the one otto stops has never been measured.",
        "- A command whose output reproduces this session's own end record (the session",
        "  marker, optionally `B` or `N`, digits, `__`), or a time budget that expires",
        "  while that record is arriving: its value and status are not promised",
        "  (issue #1103).",
        "- How long a line the Zephyr shell itself accepts. Its command buffer is a",
        "  firmware build setting (`CONFIG_SHELL_CMD_BUFF_SIZE`) and has never been",
        "  measured. Where otto sizes its own lines on a Zephyr board it uses the",
        f"  Linux terminal's limit ({_line_budget_link(limitations)}), which is not a",
        "  measurement of any Zephyr board.",
    ]
    if rows:
        lines += [
            "",
            "## For contributors: which test checks each promise",
            "",
            "By promise id:",
            "",
        ]
        lines += [f"- `{row.surface_id}`: `{row.contract}`" for row in rows]
        lines += [
            "",
            "The suite also checks `exec` on an SSH host that declares a session-setup",
            "hook marking each session it sets up: such a host has no session without a",
            "terminal, and the mark shows the hook ran as the user the session is for.",
            "Those cells' labels name their kind with `-hooked`.",
        ]
    lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _entry_table(entry: str, rows: "list[ContractRow]", notes: "list[str]") -> "list[str]":
    """*entry*'s promise table: one row per contract checked through it, under its lead-in."""
    own = [row for row in rows if entry in row.entries]
    if not own:
        return [f"No promise is checked through `{entry}` yet."]
    lines = [
        (
            f"| {ENTRY_VOICE[entry].lead} | Not checked "
            "| {ref}`Promise id <command-contracts-promise-id>` |"
        ),
        "| --- | --- | --- |",
    ]
    lines += [
        f"| {_esc(row.capabilities[entry])} | {_esc(_not_checked_cell(row, entry, notes))} "
        f"| `{row.surface_id}` |"
        for row in own
    ]
    if _narrowed(own):
        lines += [
            "",
            "On some devices a promise above is narrower: see",
            "{ref}`Where a device gets a narrower promise <command-contracts-narrower>`.",
        ]
    if known_failure_lines([row.surface_id for row in own], entry=entry):
        label = known_gaps_label(ENTRY_VOICE[entry].page)
        lines += [
            "",
            "On some devices a promise above has a known gap: see",
            f"{{ref}}`Known gaps <{label}>`.",
        ]
    return lines


def render_command_page(
    command: str, rows: "list[ContractRow]", limitations: "list[DeclaredLimitation]"
) -> str:
    """Render *command*'s page: its sessions, and the promises of each entry mapped to it."""
    page = COMMAND_PAGES[command]
    entries = entries_on_page(command)
    notes = list(
        dict.fromkeys(
            note.text
            for entry in entries
            for row in rows
            if entry in row.entries
            for note in row.notes_for(entry)
        )
    )
    lines = _contract_page_header(
        f"the `entries` marker on each command contract checked\n     through `{command}`"
    )
    lines += [
        f"({command_page_label(command)})=",
        "",
        f"# {page.title}",
        "",
        "*Reference.*",
        "",
        *page.opening,
        "The rules every command shares -- what a contract is, what its promises",
        "mean, and how to read what is not promised -- are on",
        f"{{ref}}`Command contracts <{COMMAND_CONTRACTS_LABEL}>`.",
        "",
        f"## Which session `{command}` takes",
        "",
        *page.session_rules,
        *_session_case_lines(page.session_cases),
        "",
        f"## What `{command}` promises",
        "",
        f"Each promise below is checked through `{command}` on every kind of host the",
        "conformance suite reaches ({ref}`the list <command-contracts-checked>`), except",
        "where its **Not checked** column says otherwise; the numbered notes below say why.",
        "",
        *_entry_table(command, rows, notes),
    ]
    for entry in entries:
        voice = ENTRY_VOICE[entry]
        if entry == command or not any(entry in row.entries for row in rows):
            continue
        lines += [
            "",
            f"## {voice.heading}",
            "",
            *voice.about,
            "",
            *_entry_table(entry, rows, notes),
        ]
    lines += ["", "## Where a promise is not checked", ""]
    lines += [f"{number}. {note}" for number, note in enumerate(notes, start=1)]
    if not notes:
        lines.append(
            "Every promise on this page is checked on every kind of host the suite reaches."
        )
    lines += [
        "",
        "## Declared exceptions and undefined behaviour",
        "",
        f"These declared exceptions apply to `{command}`; each is described on",
        f"{{ref}}`Command contracts <{COMMAND_CONTRACTS_LABEL}>`:",
        "",
    ]
    lines += [f"- {exception_link(item)}" for item in limitations] or ["- None declared."]
    lines += [
        "",
        f"What is never measured, so not promised, for `{command}` as for every command:",
        "{ref}`Undefined <command-contracts-undefined>`.",
        "",
    ]
    gaps = [
        *KNOWN_GAPS.get(command, []),
        *dict.fromkeys(
            line
            for entry in entries
            for line in known_failure_lines([row.surface_id for row in rows], entry=entry)
        ),
    ]
    if gaps:
        lines += [f"({known_gaps_label(command)})=", f"### {KNOWN_GAPS_HEADING}", ""]
        lines += [f"- {gap}" for gap in gaps]
        lines.append("")
    forms = HOST_OPTION_FORMS.get(command, [])
    if forms:
        lines += [f"({host_option_forms_label(command)})=", "### Per-host forms", ""]
        lines += [f"- {form}" for form in forms]
    return "\n".join(lines).rstrip() + "\n"


#: Where a userland gap record is rendered, relative to ``docs/command-contracts/`` and, just as
#: well, to ``docs/architecture/``.
_GAP_REGISTRY_PAGE = "../architecture/subsystems/busybox-support.md"


@functools.cache
def _bed_failures() -> "list[tuple[Entry, frozenset[tuple[str, str]]]]":
    """Every known failure of a contract that an asked route of the bed has, in the file's order.

    Each with where: the kinds of host it is on and the entries it fails through. Of every route
    that is asked, drawn or not, so no list depends on what a run drew.
    """
    from tests.conformance import _expected
    from tests.conformance._promise import failing_routes
    from tests.conformance._venue import BED

    found: "dict[int, set[tuple[str, str]]]" = {}
    for entry, cell in failing_routes(BED):
        found.setdefault(id(entry), set()).add((cell.kind, cell.entry))
    return [
        (entry, frozenset(found[id(entry)]))
        for listed in _expected.entries().values()
        for entry in listed
        if id(entry) in found
    ]


def known_failure_lines(
    surface_ids: "Collection[str]", *, kind: "str | None" = None, entry: "str | None" = None
) -> "list[str]":
    """One line per known failure of *surface_ids*: THE ONE RENDERING of what is known to fail.

    With *kind*, only what fails on that kind of host; with *entry*, only what fails through that
    entry. A surface with a registered gap links to its record, which says why.
    """
    lines = [
        f"`{one.behaviour}`: {_capitalise(one.says)} ("
        + ", ".join(
            [f"issue #{one.issue}"]
            + [f"[`{gap}`]({_GAP_REGISTRY_PAGE}#{gap})" for gap in VOICE[one.behaviour].gaps]
        )
        + ")."
        for one, where in _bed_failures()
        if one.behaviour in surface_ids
        and any(kind in (None, a_kind) and entry in (None, an_entry) for a_kind, an_entry in where)
    ]
    return list(dict.fromkeys(lines))


# --- the two tables: a promise by a kind of host ------------------------------------------------


@functools.cache
def _bed_items() -> "tuple[PromisedItem, ...]":
    """Every item the bed can be asked, with what the expected results say of it."""
    from tests.conformance._promise import promised_items
    from tests.conformance._venue import BED

    return tuple(promised_items(BED))


def _bed_kinds() -> "list[str]":
    """Return the kinds of host the bed has, in :data:`HOST_KIND_VOICE`'s order."""
    return [kind for kind in HOST_KIND_VOICE if HOST_KIND_GLOSS[kind][1]]


_KIND_HEADS = {
    "bed-unix": "GNU/Linux",
    "bed-busybox": "BusyBox",
    "bed-zephyr": "Zephyr",
}
"""The column head of each kind of host that has one in the tables."""


NOT_COVERED_HERE = "not covered"
"""What both tables say of a promise that no test asks of a kind of host."""


def _few(kind: str, cell: "Callable[[str, str], str]") -> str:
    """Return the line under a table of a kind of host that few promises are asked of."""
    said: "dict[str, list[str]]" = {}
    for surface in SURFACES:
        if (word := cell(surface.id, kind)) != NOT_COVERED_HERE:
            said.setdefault(word, []).append(surface.id)
    if not said:
        return f"- On {HOST_KIND_VOICE[kind]}, every promise is {NOT_COVERED_HERE}."
    facts = "; ".join(f"{_join(_code(ids))}: {word}" for word, ids in said.items())
    rest = f"every other promise is {NOT_COVERED_HERE} there."
    return f"- On {HOST_KIND_VOICE[kind]}, {facts}; {rest}"


def _by_kind(
    cell: "Callable[[str, str], str]", beside: "Callable[[str], str]" = lambda _: ""
) -> "list[str]":
    """Return the one shape of both tables: *cell* of each promise and each kind of host.

    *beside* is what stands beside the promise's own words. A kind of host that few promises
    are asked of has a line under the table and no column.
    """
    kinds = list(_KIND_HEADS)
    return [
        "| Promise | " + " | ".join(_KIND_HEADS[kind] for kind in kinds) + " |",
        "| --- |" + " --- |" * len(kinds),
        *(
            f"| `{surface.id}`: {_esc(surface.title)}{beside(surface.id)} | "
            + " | ".join(cell(surface.id, kind) for kind in kinds)
            + " |"
            for surface in SURFACES
        ),
        "",
        *(_few(kind, cell) for kind in _bed_kinds() if kind not in _KIND_HEADS),
        "",
    ]


KNOWN_TO_FAIL = "known to fail"
PARTLY_REFUSED = "partly refused"


def _expected_word(promise: "RoutePromise") -> str:
    """Return what one route does: a failure goes before a refusal, and that before no test."""
    said = [set(says) for says in promise.parts.values()]
    if promise.leaks or any("fails" in one for one in said):
        return KNOWN_TO_FAIL
    if any("refuses" in one for one in said):
        return "refused" if all("refuses" in one for one in said) else PARTLY_REFUSED
    return "works, partly covered" if any("not_covered" in one for one in said) else "works"


def _expected_cell(surface_id: str, kind: str) -> str:
    """Return the one word of every route, or that they differ, with a link to what says how."""
    asked = [
        one.promise
        for one in _bed_items()
        if one.promise.behaviour == surface_id and one.resolved.kind == kind
    ]
    if not asked:
        return NOT_COVERED_HERE
    if not any(promise.drawn for promise in asked):
        return "not drawn"
    words = {_expected_word(promise) for promise in asked}
    if words == {"works"}:
        return "works"
    word = words.pop() if len(words) == 1 else "differs by route"
    return f"{{ref}}`{word} <{_known_failures_label(kind)}>`"


def _narrower(surface_id: str, *, in_docs: bool = True) -> str:
    """Return what stands beside a promise that is narrower somewhere: a link, or words."""
    if not VOICE[surface_id].branches:
        return ""
    if in_docs:
        return " ({ref}`narrower on some hosts <command-contracts-narrower>`)"
    return " (narrower on some hosts: see Command contracts in the docs)"


def expected_table() -> "list[str]":
    """Return what otto promises on each kind of host, from the expected results alone."""
    return _by_kind(_expected_cell, _narrower)


def _measured_word(route: "dict[str, Any]") -> str:
    """Return what one route did. A part that failed goes before whatever else passed."""
    found = set(route["parts"].values())
    if FAILED in found or route["beside"]:
        return FAILED
    if REFUSED in found:
        return REFUSED if found == {REFUSED} else PARTLY_REFUSED
    return WORKED if WORKED in found else NOT_MEASURED


NOT_MEASURED = "not measured"


def measured_table(results: "dict[str, Any]", *, in_docs: bool = True) -> "list[str]":
    """Return what one run measured, by kind of host: how many routes worked, of how many.

    A green run is one where everything is as expected, so what failed in it was known to.
    Outside the docs, as in a job's summary, no link of theirs works, so none is given.
    """
    kind_of = {
        (one.promise.behaviour, one.promise.route): one.resolved.kind for one in _bed_items()
    }
    failed = KNOWN_TO_FAIL if results["green"] else "failed"
    words = {
        FAILED: failed,
        REFUSED: "refused as documented",
        PARTLY_REFUSED: PARTLY_REFUSED,
        NOT_MEASURED: NOT_MEASURED,
    }
    found: "dict[tuple[str, str], Counter[str]]" = defaultdict(Counter)
    without: "dict[tuple[str, str], dict[str, None]]" = defaultdict(dict)
    for route in results["routes"]:
        kind = kind_of[route["behaviour"], route["route"]]
        found[route["behaviour"], kind][_measured_word(route)] += 1
        for part, said in route["parts"].items():
            if said in (NOT_ASKED, NOT_COVERED):
                without[route["behaviour"], kind][part] = None

    def cell(surface_id: str, kind: str) -> str:
        counts = found[surface_id, kind]
        if not counts:
            return NOT_COVERED_HERE
        rest = [f"{counts[one]} {word}" for one, word in words.items() if counts[one]]
        return ", ".join([f"{counts[WORKED]} of {counts.total()} worked", *rest])

    lines = [
        f"Measured on {results['date']} at commit `{results['commit'][:12]}`, on every route a "
        "run draws: " + ("as expected." if results["green"] else "**not as expected**."),
        "",
        *_by_kind(cell, functools.partial(_narrower, in_docs=in_docs)),
    ]
    netcat = [_measured_word(one) for one in results["routes"] if one["behaviour"] == NETCAT]
    if netcat:
        page = "{doc}`../cli/host/netcat-compatibility`" if in_docs else "the netcat page"
        said = f"Netcat: {netcat.count(WORKED)} of {len(netcat)} checks gave what {page} lists."
        lines += [said, ""]
    if without:
        lines += [
            "Not measured, because nothing can ask it there or because an earlier part had failed:",
            "",
            *(
                f"- `{name}` on {HOST_KIND_VOICE[kind]}: {_join(_code(list(parts)))}"
                for (name, kind), parts in without.items()
            ),
            "",
        ]
    return lines


RELEASES_URL = "https://github.com/ludachrish3/otto-sh/releases"
_FIRST_MEASURED = (0, 24)
"""The first release with that asset."""


def _measured_section(
    results: "dict[str, Any] | None", stamp: BuildStamp, version: str
) -> "list[str]":
    """Show the measured table, or link the file of the release this page is about."""
    head = ["(matrix-measured)=", "", "## What a release measured", ""]
    if results is not None:
        return [*head, *measured_table(results)]
    if tuple(int(one) for one in version.split(".")[:2]) < _FIRST_MEASURED:
        return [
            *head,
            "From 0.24 on, each release carries what was measured for it, as the file",
            f"`{RESULTS_FILE}`. The hosted page then links that file here, and the offline",
            "documentation of the release shows it as a table.",
            "",
        ]
    if stamp.is_release and stamp.base_tag:
        which, where = f"This release ({stamp.base_tag})", f"download/{stamp.base_tag}"
        since: "list[str]" = []
    else:
        which, where = "The last release", "latest/download"
        since = [
            "They say nothing of what changed since, while the table above is of this version."
        ]
    return [
        *head,
        f"{which} was measured before it was published, on every route a run draws, at the commit",
        "it was made from: only the changelog, the version number and the results table of the",
        "kernel module library changed after that. The results are its file",
        f"[`{RESULTS_FILE}`]({RELEASES_URL}/{where}/{RESULTS_FILE}): the commit and, for each",
        "promise and route, what each part did. This hosted page links the file; the offline",
        "documentation of a release shows its table here.",
        *since,
        "",
    ]


def _documented_lines(kind: str, said: str) -> "list[str]":
    """One line for each entry of the expected results of the sort *said* that holds on *kind*.

    A part that is known to fail does not hold, whatever else is said of it: an entry that holds
    nowhere on *kind* has no line, and one that fails on some routes says so.
    """
    held: "dict[int, tuple[Entry, set[bool]]]" = {}
    for one in _bed_items():
        if one.resolved.kind == kind:
            for part, entry in one.owners[said].items():
                fails = "fails" in one.promise.parts[part]
                held.setdefault(id(entry), (entry, set()))[1].add(fails)
    return [
        f"- `{entry.behaviour}`: {_capitalise(entry.says)}."
        + (" Not on every route: the list above says where it fails." if True in fails else "")
        for entry, fails in held.values()
        if False in fails
    ]


def _differences_by_kind() -> "list[str]":
    """Say, for each kind of host that has any, what fails, is refused or is not covered there."""
    lines: "list[str]" = []
    for kind in _bed_kinds():
        words = HOST_KIND_VOICE[kind]
        fails = [f"- {line}" for line in known_failure_lines(list(VOICE), kind=kind)]
        groups = [
            ("This is known to fail:", fails),
            ("This is refused, as documented:", _documented_lines(kind, "refuses")),
            ("This is not covered by any test:", _documented_lines(kind, "not_covered")),
        ]
        if not any(found for _, found in groups):
            continue
        title = "Known failures on" if fails else "Exceptions on"
        lines += [f"({_known_failures_label(kind)})=", "", f"### {title} {words}", ""]
        gloss = f"{_capitalise(words)} here is {HOST_KIND_GLOSS[kind][0]}."
        lines += [gloss + _tested_on(kind), ""]
        for head, found in groups:
            if found:
                lines += [head, "", *found, ""]
    return lines


_SYSTEM_NAMES = {"busybox": "BusyBox", "zephyr": "Zephyr"}
"""How a reader writes the system that a userland of the lab data (``busybox-1.28.1``) names."""


def _tested_on(kind: str) -> str:
    """Return the sentence that names the versions a run tests on *kind*.

    Empty where the lab data gives no version, as of a GNU/Linux machine. The netcat checks are
    left out, as on the rest of the page: they have one of their own.
    """
    from tests.conformance._route import profile_for

    drawn = {
        profile_for(one.resolved.cell.element)
        for one in _bed_items()
        if one.resolved.kind == kind and one.promise.drawn and one.promise.behaviour != NETCAT
    }
    found: "dict[str, list[str]]" = {}
    for profile in drawn:
        system, _, version = profile.partition("-")
        if version:
            found.setdefault(_SYSTEM_NAMES[system], []).append(version)
    said = [
        f"{system} {_join(sorted(versions, key=lambda one: [int(n) for n in one.split('.')]))}"
        for system, versions in found.items()
    ]
    return f" Tested on {_join(said)}." if said else ""


def _failing_kinds() -> "list[str]":
    """Return the kinds of host on which something is known to fail."""
    return [kind for kind in HOST_KIND_VOICE if known_failure_lines(list(VOICE), kind=kind)]


def _known_failures_label(kind: str) -> str:
    """Name the cross-reference label of what differs on *kind*."""
    return f"known-failures-{kind}"


def host_option_forms_label(command: str) -> str:
    """Name the cross-reference label of *command*'s per-host forms list."""
    return f"{command_page_label(command)}-host-forms"


def known_gaps_label(command: str) -> str:
    """Name the cross-reference label of *command*'s known-gaps list."""
    return f"{command_page_label(command)}-known-gaps"


def render(results: "dict[str, Any] | None" = None, *, stamp: BuildStamp, version: str) -> str:
    """Render the whole conformance page; *results* is the file of a run, where there is one."""
    failing = [
        f"{{ref}}`{HOST_KIND_VOICE[kind]} <{_known_failures_label(kind)}>`"
        for kind in _failing_kinds()
    ]
    known = (
        [
            "{ref}`Known failures <known-failures>` lists what is known to fail on",
            f"{_join(failing)}.",
        ]
        if failing
        else ["No failure is known on any kind of host."]
    )
    lines = [
        "<!-- GENERATED FILE -- do not edit by hand.",
        "     scripts/render_support_matrix.py renders this from tests/conformance/expected.toml",
        "     on every Sphinx build (docs/conf.py, builder-inited). Edits are overwritten. -->",
        "",
        "# Host conformance results: the support matrix",
        "",
        "**Which of otto's promises were tested on a device like mine, and did they hold?**",
        "This page is the results table of otto's host contract conformance tests, per kind",
        "of host: GNU/Linux, BusyBox and Zephyr devices, docker containers, and an FTP server",
        "that keeps its clients in one directory. {ref}`What is expected <matrix-grid>` says what",
        "holds on each, and {ref}`what a release measured <matrix-measured>` says what was seen",
        "on real targets before that release.",
        *known,
        "",
        "A change that can touch these promises runs the tests on real targets, virtual machines",
        "and emulated boards, and may only land while the results are exactly the expected ones. A",
        "known failure that stops failing is a difference too, so the lists here stay current.",
        "Other changes do not run them, and a release's results are of the commit that was",
        "measured for it.",
        "",
        "A **promise** is one thing otto says about a command, a session or a transfer: that an",
        "exit code comes back intact, that a file survives a round trip. A **route** is one way to",
        "ask it: the device, how otto reaches it (`ssh`, `telnet`, a console), how the file is",
        "sent and who logs in. One device has many routes, and a promise can hold on one and fail",
        "on another.",
        "",
        "What each command promise means for a command's result, and the declared",
        "exceptions to it, are on {ref}`Command contracts <command-contracts>`.",
        "",
        "(matrix-grid)=",
        "",
        "## What is expected",
        "",
        *expected_table(),
        "- **works**: the promise holds on every route.",
        "- **works, partly covered**: the same, of the parts that a test can ask there. The link",
        "  says which ones no test asks.",
        "- **refused**: otto refuses the request there, by name.",
        "- **partly refused**: otto refuses one part of the request there, by name.",
        "- **known to fail**: a defect of otto, filed as an issue.",
        "- **differs by route**: not every route has the same answer. The link says which one has",
        "  which.",
        "- **not covered**: no test asks it there. The notes on a command's own page say why.",
        "- **not drawn**: a test can ask it there, and no run does.",
        "",
        *_measured_section(results, stamp, version),
        "(known-failures)=",
        "",
        "## Known failures, and what is refused, by kind of host",
        "",
        "A known failure is a defect of otto, with its issue; where the cause is a gap of the",
        "device's userland that otto registers ({data}`~otto.host.userland.GAPS`), the line links",
        "that record too. {doc}`subsystems/busybox-support` is the page of those gaps: what otto",
        "refuses or adapts where it is called.",
        "",
        *_differences_by_kind(),
        *_progress_promises_section(),
        *_double_checks_section(),
        "## How this page is made",
        "",
        "The expected results are one reviewed file, `tests/conformance/expected.toml`. A run of",
        "the suite leaves a record of each item, and `scripts/conformance_results.py` holds the",
        "records to that file: every item must be there once, and must say what the file says.",
        "No measured result is committed. {doc}`testing` says where the suite runs.",
        "",
    ]
    return "\n".join(lines).rstrip() + "\n"


def main(argv: "list[str]") -> int:
    """Render the pages, or report where the tree's own declarations disagree."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--page", type=Path, default=PAGE_PATH)
    parser.add_argument("--families-page", type=Path, default=FAMILIES_PAGE_PATH)
    parser.add_argument("--contracts-dir", type=Path, default=COMMAND_CONTRACTS_DIR)
    parser.add_argument(
        "--check",
        action="store_true",
        help="report a disagreement and a stale committed page, and write nothing",
    )
    args = parser.parse_args(argv)
    problems = tree_mismatch() + narrowing_mismatch() + declaration_problems()
    if problems:
        print("the pages and the tree disagree:\n  " + "\n  ".join(problems), file=sys.stderr)
        return 1
    committed = {
        args.families_page: render_families(),
        **{args.contracts_dir / name: text for name, text in render_command_contracts().items()},
    }
    if args.check:
        # The conformance page is git-ignored, so there is nothing to compare it with.
        stale = [
            path
            for path, text in committed.items()
            if not path.exists() or path.read_text(encoding="utf-8") != text
        ]
        # A page no command generates any more (a renamed or removed one) is stale too.
        if args.contracts_dir.is_dir():
            stale += sorted(set(args.contracts_dir.glob("*.md")) - set(committed))
        for path in stale:
            print(
                f"{path} is not what the tree would generate; "
                f"re-run `uv run python -m scripts.render_support_matrix` and commit it",
                file=sys.stderr,
            )
        return 1 if stale else 0
    given = os.environ.get(RESULTS_VARIABLE)
    results = json.loads(Path(given).read_text(encoding="utf-8")) if given else None
    page = render(results, stamp=build_stamp(), version=metadata.version("otto-sh"))
    for path, text in {args.page: page, **committed}.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        print(f"{path}: rendered")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
