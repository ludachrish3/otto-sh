"""Render ``schemas/support_matrix.json`` into ``docs/architecture/support-matrix.md``.

**A LOOKUP REFERENCE, NOT TEST BOOKKEEPING** (Chris, 2026-08-24). A reader arrives
asking *can otto do X against a device like mine?*, not *what did the suite measure on
Tuesday*. So every cell answers that question first, in plain language, and carries its
provenance second -- the shape
``docs/architecture/subsystems/busybox-support.md`` already uses for the gap registry,
whose third column is "What it means for you".

Run from the checkout root::

    uv run python -m scripts.render_support_matrix           # write the page
    uv run python -m scripts.render_support_matrix --check   # report only, write nothing

``-m`` and not a path, for the reason ``scripts/collate_support_matrix.py`` gives at
length: run as a path, ``sys.path[0]`` is ``scripts/`` and the ``tests`` imports below
would need a bootstrap above them, which is three ``# noqa: E402`` suppressions for a
problem the invocation shape does not have.

═══════════════════════════════════════════════════════════════════════════
WHAT THIS FILE IS ALLOWED TO SAY, AND WHAT IT IS NOT
═══════════════════════════════════════════════════════════════════════════

**The artifact stores no prose about a verdict, deliberately** -- a hand-written
sentence beside a machine-written verdict is the fabrication path spec §5's guards
exist to close, and ``tests/_fixtures/support_matrix.py``'s ``CellCoverage`` docstring
says so: *the phrasing lives in the renderer*. :data:`VOICE` is that phrasing. It
describes a **surface** -- what the promise is, and what a contract narrowing its own
domain means for someone holding the device -- and it never describes a **verdict**.
Which state a cell is in, which devices it rests on and which transports moved are read
from the artifact's fields every time.

**NO FIELD IS RECOVERED BY PARSING ENGLISH.** The transport split is read from
``observed_cells``' own ``element`` / ``term`` / ``transfer`` keys (Task 4b made it
structural precisely so a renderer would not have to split a ``cell_label`` on brackets,
or a pipe-joined ``observable`` on ``" | "``). ``observable`` and ``failure_summary`` are
reproduced VERBATIM and never taken apart.

**THREE STATES, NOT TWO.** ``unaccounted`` -- profile elements minus ``observed_on``
minus ``not_observable`` -- is DERIVED, never stored, and it is rendered separately from
``not_observable``. "Measured on 2 of 4, one device cannot express the observable, one
has never been drawn" and "2 of 4, two cannot express it" are materially different
claims about someone's hardware.
"""

import argparse
import ast
import datetime as dt
import json
import sys
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from pathlib import Path
from typing import TYPE_CHECKING, cast, get_args

from scripts.collate_support_matrix import FAILURE_SUMMARY_LIMIT
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.support_matrix import (
    MATRIX_PATH,
    SURFACES,
    CellCoverage,
    cell_coverage,
    discover_contracts,
    discover_profiles,
)
from tests.conformance._entry import entries_declared
from tests.conformance._known_failure import (
    AS_USER_HOME_ISSUE,
    AS_USER_LOGIN_ISSUE,
    BACKREFERENCE_ISSUE,
    LEFT_LOGIN_ISSUE,
    LOGIN_USER_ISSUE,
    NAMED_USER_TRANSFER_ISSUE,
    NC_LINK_SIZE_ISSUE,
    OWN_CREDENTIAL_TRANSFER_ISSUE,
    OWN_SIGN_IN_USER_ISSUE,
    PROXIED_TRANSFER_ISSUE,
    REFUSED_LOGIN_ISSUE,
    ROOT_REFUSAL_ISSUE,
    TILDE_ISSUE,
    TRACED_AT_OPEN_ISSUE,
    TRACED_PRIOR_ISSUE,
)

if TYPE_CHECKING:
    # The product is reached at RUNTIME only from inside the two functions that
    # need it, for the ``sys.path`` reason the module docstring gives; these are
    # for the annotations alone.
    from collections.abc import Callable, Sequence
    from enum import Enum

    from otto.host.capability_grid import HostCapabilities, HostFamily
    from otto.host.command_frame import CommandFrame
    from otto.host.limitation import Limitation
    from otto.result import CommandResult
    from tests.conformance._resolved import ResolvedCell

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
    """ONE of the observables a surface can offer, and what it lets this page say.

    ★ A SURFACE DOES NOT ALWAYS HAVE ONE PROMISE, and that is spec §5's whole
    argument rather than an edge case: *a surface's observable differs by
    ENVIRONMENT*. ``tests/conformance/_observable.py`` implements it -- a contract
    may narrow its declared observable from inside its own body, because only the
    running test knows which arm the device offered it. ``transfer-mode`` takes such
    an arm: it watches the mode ``stat -c %a`` reads back where the backend carries a
    permission model, and it watches the pre-flight REFUSAL where it does not.

    **Those two are not two spellings of one promise, and a cell whose contract
    watched a refusal must not render as a capability.** MEASURED 2026-08-25: all
    three Zephyr ``transfer-mode`` rows said *"**Yes.** You can put a file and have
    the permission mode you asked for land on it"* about devices on which otto refuses
    a mode outright -- the answer column promising the exact opposite of what the cell
    stored one column over. The observable machinery had captured the branch
    correctly; a CONSTANT :attr:`Voice.capability` then re-aggregated it away, and
    nothing tied the sentence to the field it contradicted.

    ``marker``
        A literal fragment of the observable the contract writes ON THIS ARM, and the
        one question this file ever asks of an ``observable``. **It is not a parse**:
        no field is recovered from it, nothing is split, the text is still reproduced
        verbatim in the evidence, and the answer is a yes/no about which arm ran.
        PINNED -- :func:`promise_mismatch` requires it to appear verbatim in that
        contract's own module, so rewording the arm fails the docs build instead of
        quietly returning the page to the wrong promise.
    ``capability``
        The verb phrase completing "you can ..." on this arm. **Empty means this arm
        watched a refusal**, and no promise may be composed from such a cell.
    ``headline`` / ``instead``
        What the row says in place of a promise, on a refusal arm: the bolded lead,
        and the clause behind it. ``instead``'s code spans are pinned to the contract
        module the same way :attr:`Voice.narrowed`'s are to the domain rule.
    ``grid_word``
        The at-a-glance word for a refusal arm. The grid is read first and by people
        in a hurry, so it may not publish ``works`` for a cell whose row says otto
        refuses -- that is the same false promise one level up.
    ``declared_by``
        The declaration this arm publishes, as ``module:attr.path``
        (``otto.host.command_frame:ZephyrFrame.exact_output``). Empty for an arm no
        :class:`~otto.host.limitation.Limitation` stands behind. When set it must
        resolve to one: :func:`promise_mismatch` reports a name that does not, so a
        renamed or deleted declaration fails the build instead of leaving the page
        citing nothing. The arm's ``capability`` then states the promise WITHOUT the
        exception, and :func:`branch_capability` appends the declaration's own
        ``affects`` and ``reason``, so correcting the declaration corrects the promise.
    ``kinds``
        The cell kinds (:data:`HOST_KIND_VOICE`'s keys) this arm is watched on, for an
        arm no ``declared_by`` places: the contract page names the device from it.
        PINNED to the matrix: ``tests/unit/test_support_matrix.py`` requires it to be
        exactly the kinds of the drawn cells whose observable carries ``marker``.
    ``where``
        The devices this arm covers, in a reader's words, for an arm with no
        ``kinds`` and no ``declared_by``: without it the bullet says "some
        devices", and two such arms read as one.
    """

    marker: str
    capability: str = ""
    headline: str = ""
    instead: str = ""
    grid_word: str = ""
    declared_by: str = ""
    kinds: "tuple[str, ...]" = ()
    where: str = ""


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
class Defect:
    """One filed defect that breaks a surface's promise on some device, in a reader's words.

    For a break that is a bug in otto and not a limit of the device's userland:
    it has an issue and no :data:`~otto.host.userland.GAPS` record.
    """

    issue: int
    """The issue the break is filed as; the contract's expected failure names the same one."""

    text: str
    """What a caller sees and where, as one sentence with no final full stop."""


@dataclass(frozen=True)
class Voice:
    """How to talk about ONE SURFACE to someone holding a device.

    Three strings, none of which may mention a state:

    ``short``
        the column head in the at-a-glance grid.
    ``capability``
        a verb phrase completing "you can ..." -- the promise itself. **Only the
        promise a surface makes UNCONDITIONALLY belongs here**; a surface whose
        contract watches a different observable depending on the device declares
        :attr:`branches` instead, and :func:`promise_of` reads the cell's own
        ``observable`` to pick between them.
    ``narrowed``
        ONE CLAUSE saying what it means that a contract declared some drawn cell
        **outside its own domain**. This is the phrase that keeps ``not-observable``
        from reading as ``broken``, and it is surface-specific because the two live
        narrowings are not the same kind of claim: the transfer contract reads OTTO'S
        answer (``remote_scratch is None`` for exactly the hosts whose filesystem
        reports ``supports_transfer`` False), while the timeout contract reads THIS
        SUITE's (no Zephyr vocabulary declares a ``long_running_command``). The page
        prints the probe beside the claim so a reader can check it rather than trust
        it.

        ★ PINNED TO THE RULE, NOT TO THE DOCSTRING IT READS LIKE. These are
        hand-written sentences, and the drift that matters is a contract's DOMAIN RULE
        changing while the page keeps publishing the old reason. So
        ``tests/unit/test_support_matrix.py`` requires every ``code token`` in this
        clause to appear in that contract's own ``applicable_cell`` source, and
        requires the clause (with ``narrowed_detail``) to name at least one identifier
        the predicate's BODY reads -- ``remote_scratch`` for transfer,
        ``long_running_command`` for timeout. Rename or replace what the rule consults
        and the guard reddens.

        WHAT IS DELIBERATELY NOT PINNED IS THE PROSE ITSELF, and
        ``tests/unit/test_docs_gap_sync.py`` is the precedent rather than the
        counter-example: it says in its own docstring that pinning paragraphs verbatim
        "would buy a copying ritual rather than a check -- it would redden on a typo
        fix and stay green on a lie". The compulsory part is the mechanism named; the
        wording is review's job.

        A SURFACE WHOSE CONTRACT MODULE DECLARES NO ``applicable_cell`` NARROWS
        NOTHING, so its clause can never be rendered -- the three ``exec`` surfaces
        today. Their clause names no mechanism, and the same guard requires that (a
        surface-specific reason from a contract with no domain rule would be a claim
        nothing produced) and that no cell of theirs carries a ``not_observable`` entry.
    ``narrowed_detail``
        the rest of that story, rendered once in the evidence rather than in every
        table cell it applies to. Short by construction is not the same as complete:
        a table sentence that carried the whole explanation crowded out the verdict it
        was explaining.
    """

    short: str
    capability: str
    narrowed: str
    narrowed_detail: str = ""
    reader_narrowed: str = ""
    """:attr:`narrowed` for a first-time user, on the command contract page, where
    the suite's own vocabulary means nothing; empty when :attr:`narrowed` already
    reads plainly. Not pinned to the domain rule's tokens, as :attr:`narrowed` is:
    it is the same fact, rewritten, beside the clause that is pinned, so a change
    to the rule meets both (:func:`reader_narrowed`)."""
    entry_capabilities: "dict[str, str]" = dataclass_field(default_factory=dict)
    """:attr:`capability` as the page of one entry says it, by entry, where the entry's items
    ask only a part of it: a page promises through an entry what is checked through it."""
    asked_in_parts: bool = False
    """Whether the items of one profile ask different parts of :attr:`capability`, by the leg
    their login takes or the user they name. A passing item then proves its parts and not the
    whole, which a mixed row says (:func:`_passing_sentence`)."""
    reader_entry_narrowed: "dict[str, str]" = dataclass_field(default_factory=dict)
    """Why the domain drops an ENTRY on hosts that entry reaches, for the same reader, by entry;
    one not here has :attr:`reader_narrowed`'s reason (:func:`reader_entry_narrowed`)."""
    unproven: "list[Unproven]" = dataclass_field(default_factory=list)
    """The parts of the promise the contract proves on no device, each a note on the page."""
    gaps: "tuple[str, ...]" = ()
    """The :data:`~otto.host.userland.GAPS` records (by ``surface``) that break this
    promise on some device. Each is a known gap on the page of every entry the row
    is checked through, in the record's own words (:func:`_registry_gap_lines`)."""
    defects: "tuple[Defect, ...]" = ()
    """The filed defects that break this promise on some device. Each is a known gap
    on the page of every entry the row is checked through (:func:`_defect_lines`); a
    surface checked through no entry lists them on the support-matrix page, beside the
    failure they predict (:func:`_predicted_words`)."""
    branches: "tuple[Branch, ...]" = ()
    """The observables this surface can offer, when it offers more than one.

    Empty for a surface with a single observable, which is most of them
    (``tests/unit/test_support_matrix.py`` pins how many).
    Non-empty means :attr:`capability` is never used for a MEASURED cell: the cell's
    own stored ``observable`` decides which arm ran, and an observable matching no arm
    -- or more than one -- publishes NO promise and fails the docs build.
    """
    not_observable_here: "dict[str, str]" = dataclass_field(default_factory=dict)
    """What a ``not-observable`` row says, by profile family (a :data:`FAMILY_BLURB`
    key), in place of the shared sentence :func:`meaning` composes from :attr:`narrowed`.

    For a family where the surface's promise is not merely unwatchable but has no
    command behind it at all: the shared sentence says otto refuses nothing there,
    which would be false. Each sentence is the whole of the row's explanation; the
    never-drawn remainder still follows it."""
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
"""The heading over an entry's filed defects, on its command page and under its promise."""

_LEFT_AT_THE_PROMPT = Defect(
    issue=ROOT_REFUSAL_ISSUE,
    text=(
        "After otto refuses `user=` for a user the host declares no password "
        "for, a `run`, or an `exec` over a serial console, leaves its session at "
        "`su`'s password prompt: the next command on that session times out or is "
        "reported as never run, and a serial console stays logged in until it is "
        "logged out"
    ),
)
"""The defect of both rows whose refused call types `su`: a declared login the server refuses,
and root by name."""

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


_EMBEDDED_NO_USERS = (
    "**Refused here.** An embedded board has no other user to run a command as: otto "
    "refuses `user=` and `sudo=` on it with `UnsupportedOptionError`, "
    'declaring "no user accounts on the device shell" and "no `sudo` or `su` on the '
    'device shell", and entering `as_user()` on it raises `NotImplementedError`.'
)
"""What a Zephyr row of a surface about other users says: otto's own refusal, never
"otto refuses nothing here"."""


#: surface id -> how to say it in plain language. Keyed by the ids
#: :data:`tests._fixtures.support_matrix.SURFACES` declares, and
#: ``tests/unit/test_support_matrix.py`` requires the two key sets to be EQUAL -- a
#: surface added to the tree with no voice here fails the docs build rather than
#: rendering as a blank column, which is this item's own defect shape.
VOICE: "dict[str, Voice]" = {
    "exec-exit-code": Voice(
        short="exit code",
        capability="run a command and trust the exit code otto hands back",
        narrowed="the contract declares such a device outside its own domain",
    ),
    "exec-framing": Voice(
        short="output framing",
        capability=(
            "read a command's output without otto's own prompts, echo and markers mixed into it"
        ),
        narrowed="the contract declares such a device outside its own domain",
    ),
    "exec-output-exact": Voice(
        short="exact output",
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
                marker="every row of the table",
                capability=(
                    "read a command's output exactly as the command wrote it -- blank "
                    "lines, spaces, tabs and carriage returns intact -- with only the one "
                    "final newline removed"
                ),
            ),
            Branch(
                marker="as a console that does not escape 0xFF carries them",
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
                marker="the stock commands whose output this firmware fixes",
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
        short="frame hidden",
        capability=(
            "read a command's output -- none, one line or many, or a line that only looks "
            "like one of otto's markers -- with none of the markers otto frames each "
            "command with in it, on the console or in `console.log` and `verbose.log`"
        ),
        narrowed="the contract declares such a device outside its own domain",
    ),
    "frame-session": Voice(
        short="session frame hidden",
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
        short="identity frame hidden",
        not_observable_here={
            # The words otto declares: tests/unit/test_support_matrix.py holds them to
            # otto.host.embedded_host's own limitations.
            "zephyr-": _EMBEDDED_NO_USERS,
        },
        capability=_hidden_frame_capability(
            "with `user=`, inside `as_user()`, on a named session after `switch_user`"
        ),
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
        short="app shell frame hidden",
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
        short="borrowed app shell frame hidden",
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
        short="login frame hidden",
        capability=(
            "log in to a host with `otto host <id> login` and see none of otto's markers on "
            "your terminal or in the run's `session.log`"
        ),
        # The contract notes which login its cell made: a direct one, or one as a
        # user reached through a login proxy (`--user`), which only some hosts have.
        branches=(
            Branch(
                marker="; logged in directly",
                where="a host you log in to directly",
                capability=(
                    "log in to a host with `otto host <id> login` and see none of otto's "
                    "markers on your terminal or in the run's `session.log`"
                ),
            ),
            Branch(
                marker="; logged in through a login proxy",
                where="a host whose lab entry declares a user reached through a login proxy",
                capability=(
                    "log in to a host with `otto host <id> login`, also as a user reached "
                    "through a login proxy (`--user`), and see none of otto's markers on your "
                    "terminal or in the run's `session.log`"
                ),
            ),
        ),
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
        short="failure in a sequence",
        capability=(
            "trust that a command that failed part-way through a sequence is reported "
            "as a failure rather than as success"
        ),
        narrowed="the contract declares such a device outside its own domain",
    ),
    "exec-signal-exit": Voice(
        short="signal exit",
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
        short="exec isolation",
        capability=(
            "run an `exec` that starts from the state its session was set up with (a "
            "console's narrower promise is linked below the table), and trust that its "
            "`cd`, "
            "variables, options, `exit` and, where it runs on a terminal, its terminal "
            "settings reach no later `exec`"
        ),
        branches=(
            Branch(
                marker="; no terminal on this session",
                where="the local host, whose `exec` session has no terminal",
                capability=(
                    "run an `exec` that starts from the state its session was set up with "
                    "-- nothing a `run` or an earlier `exec` changed -- and trust that its "
                    "`cd`, variables, options and `exit` reach no later `exec`"
                ),
            ),
            Branch(
                marker="and a 1,400-character exec: the terminal kept",
                where="a host whose `exec` goes through a pooled shell",
                capability=(
                    "run an `exec` that starts from the state its session was set up with "
                    "-- nothing a `run` or an earlier `exec` changed -- and trust that its "
                    "`cd`, variables, options, `exit` and terminal settings reach no later "
                    "`exec`"
                ),
            ),
            Branch(
                marker="on run's shell, whose directory and variables exec sees",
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
        short="run after exec",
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
        short="run keeps state",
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
        short="exec stdin",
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
        short="concurrent exec",
        capability=(
            "gather several `exec` calls on one host and have each return its own "
            "command's output, never another call's"
        ),
        narrowed="the contract declares such a device outside its own domain",
    ),
    "exec-cancel": Voice(
        short="cancelled exec",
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
        narrowed_detail=(
            "**None of this says a cancel is broken on such a device** -- it says the "
            "surface has no observable there, which is why the cell is `not-observable` "
            "rather than `measured-broken`."
        ),
    ),
    "exec-log": Voice(
        short="host log",
        capability=(
            "read the host log and find the lines of each command's `output`, one record "
            "per line, blank lines and a program's own `\\r` kept, under `log=NORMAL` and "
            "`log=QUIET`, and nothing under `log=NEVER`"
        ),
        narrowed="the contract declares such a device outside its own domain",
    ),
    "exec-dry-run": Voice(
        short="dry run",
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
        narrowed_detail=(
            "**None of this says a dry run reaches such a device** -- a dry run is otto's own "
            "code on every host; the surface has no device-side witness there, which is why "
            "the cell is `not-observable` rather than `measured-broken`."
        ),
        reader_narrowed=(
            "the Zephyr shell has no stock command that leaves an effect a later command can "
            "read back, so nothing on the device could show whether a command ran; a unit "
            "test checks that a dry run writes nothing to an open Zephyr session"
        ),
    ),
    "exec-options": Voice(
        short="options",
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
        short="runs as the user",
        not_observable_here={
            # The words otto declares: tests/unit/test_support_matrix.py holds them to
            # otto.host.embedded_host's own limitations.
            "zephyr-": _EMBEDDED_NO_USERS,
        },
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
            Branch(marker="for each user the cell can reach", capability=_IDENTITY_CAPABILITY),
            Branch(
                marker="no user to reach from the login",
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
        narrowed_detail=(
            "A host whose login has no other user to become, and is not root, has nothing "
            "to ask. The file checks need a directory on the host to put the file in."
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
        defects=(
            Defect(
                issue=REFUSED_LOGIN_ISSUE,
                text=(
                    "For a user the lab declares by login name alone, whose login the server "
                    "refuses, only `exec` with `user=` over `ssh` is denied as that login; "
                    "`run`, `as_user()`, and `exec` over `telnet` or a serial console type `su` "
                    "instead, and fail on its password prompt"
                ),
            ),
            _LEFT_AT_THE_PROMPT,
        ),
    ),
    "identity-command-root-refused": Voice(
        short="root by name refused",
        capability=(
            "rely on otto to refuse a command with "
            '`user="root"` where the host declares no password for root: it raises '
            "`LoginProxyError` naming root rather than answer the password prompt itself, and the "
            "next command answers as the login"
        ),
        not_observable_here={
            "zephyr-": _EMBEDDED_NO_USERS,
            "busybox-": (
                "**Cannot be measured here, and that is not the same as broken.** A BusyBox "
                "device logs in as root, so there is no root for otto to become."
            ),
        },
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
        defects=(_LEFT_AT_THE_PROMPT,),
    ),
    "identity-login": Voice(
        short="login lands as the user",
        capability=(
            f"{_IDENTITY_LOGIN}; a login reached by switching from an account that is not "
            "root ends when you type `exit`; where the host declares no credential "
            "for root, `--user root` shows you `su`'s password prompt for root, for you to "
            "answer"
        ),
        branches=(
            Branch(
                marker="a login naming a user it lands as",
                where="a user the login reaches",
                capability=f"{_LOGIN_LANDS}, and, {_LOGIN_FILE_REFUSED}",
            ),
            Branch(
                marker="a login naming no user",
                where="a login with no `--user`",
                capability=(
                    "log in to a host with `otto host <id> login` and land in a shell that is the "
                    "host's login"
                ),
            ),
            Branch(
                marker="a login naming a user whose login the server refuses",
                where="a user whose own login the server refuses",
                capability=(
                    "name that user with `--user` and be denied by name, with no `su` started in "
                    "their place"
                ),
            ),
            Branch(
                marker="a login naming root where no credential is declared for it",
                where="root, where the host declares no credential for root",
                capability=(
                    "use `--user root` and get `su`'s password prompt for root, for you to answer"
                ),
            ),
        ),
        not_observable_here={
            "zephyr-": _EMBEDDED_NO_USERS,
        },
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
        reader_narrowed=(
            "a person does not log in to the host with `otto host <id> login` over `ssh`, "
            "`telnet` or a serial console otto can drive, or it has no way to say which user "
            "you are, or nowhere to put a file, or it declares no login"
        ),
        defects=(
            Defect(
                issue=LOGIN_USER_ISSUE,
                text=(
                    "`--user` is refused by otto, before it connects, for a different account "
                    "with a credential of its own (so where the server would refuse that login, "
                    "the server is not asked), "
                    "for a user otto would reach by switching from an account other than the "
                    "one you connected as, and for root where the host declares no credential "
                    "for it (you should get `su`'s password prompt instead). `--user` works for "
                    "the account you connected as and for a user otto reaches by switching from it"
                ),
            ),
            Defect(
                issue=LEFT_LOGIN_ISSUE,
                text=(
                    "Typing `exit` in a login reached through a login proxy drops you to the "
                    "shell of the account you connected as instead of ending the login"
                ),
            ),
        ),
    ),
    "identity-login-library": Voice(
        short="login from Python",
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
        not_observable_here={
            "busybox-": (
                "**Cannot be measured here, and that is not the same as broken.** A BusyBox "
                "device logs in as root and declares no other user, so there is no one else for "
                "a login to be for."
            ),
        },
        narrowed=(
            "the contract declares a host outside its own domain that is not `EMBEDDED` and on "
            "which no login from Python is asked (`logs_in_from_python`), or that has no proxied "
            "login and no login its server refuses (`login_of`)"
        ),
        reader_narrowed=(
            "the host is a unix machine reached over a console, which serves one client, or has "
            "no other user to log in as: a BusyBox device logs in as root and declares no second "
            "user"
        ),
        unpaged_not_checked=(
            (
                "Not checked on a GNU/Linux machine over a console, which serves one client, nor "
                "on a BusyBox device, which logs in as root and declares no other user."
            ),
        ),
        defects=(
            Defect(
                issue=LEFT_LOGIN_ISSUE,
                text=(
                    "Where the host's own login is reached through a login proxy, typing `exit` "
                    "drops you to the shell of the account the last switch was made from "
                    "instead of ending the login"
                ),
            ),
            Defect(
                issue=LOGIN_USER_ISSUE,
                text=(
                    "`host.login(user=)` naming a different account with a credential of its own "
                    "is refused by otto before it connects, so where the server would refuse "
                    "that login, the server is not asked"
                ),
            ),
        ),
    ),
    "identity-login-library-as-user": Voice(
        short="login from Python in as_user()",
        capability=(
            "open a login from Python with `host.login()` inside `as_user()`, and land in a shell "
            "that is the user the block names"
        ),
        not_observable_here={
            "zephyr-": _EMBEDDED_NO_USERS,
            "busybox-": (
                "**Cannot be measured here, and that is not the same as broken.** A BusyBox "
                "device logs in as root and declares no other user, so there is no user for a "
                "block to name."
            ),
        },
        narrowed=(
            "the contract declares a host outside its own domain on which no login from Python is "
            "asked (`logs_in_from_python`), or that has no second user who can log in, for a "
            "block to name (`block_user`)"
        ),
        reader_narrowed=(
            "the host is reached over a console, which serves one client, or has no other user "
            "with a login of their own: a BusyBox device logs in as root and declares no second "
            "user, and an embedded board has no accounts"
        ),
        unpaged_not_checked=(
            (
                "Inside `as_user()` it is checked for one user on each GNU/Linux machine, "
                "one with a login "
                "of their own, from a login that is not itself reached through a proxy."
            ),
        ),
        defects=(
            Defect(
                issue=AS_USER_LOGIN_ISSUE,
                text=(
                    "Inside `as_user()`, `host.login()` opens a shell that is the host's login, "
                    "not the user the block names"
                ),
            ),
        ),
    ),
    "identity-transfer": Voice(
        short="transfer as the user",
        asked_in_parts=True,
        not_observable_here={
            # The text otto raises: tests/unit/test_support_matrix.py holds it to
            # otto.host.embedded_host's own message.
            "zephyr-": (
                "**Refused here.** An embedded board has no other user to move a file as: "
                "otto refuses `user=` on a put or a get with `NotImplementedError`, saying "
                '"transfer ownership follows the connection\'s own identity".'
            ),
            "busybox-": (
                "**Cannot be measured here, and that is not the same as broken.** A BusyBox "
                "device logs in as root and declares no other user, so no account's own "
                "permissions are there to decide a put or a get; no run has been able to look."
            ),
        },
        capability=(
            "put a file to a host or get one from it as another user, with `user=`, and have "
            "that user's own permissions decide it: a put lands where only that user may "
            "write and a get reads what only that user may read, byte for byte; where that "
            "user may not write or read, the call fails and changes nothing, on the host or "
            "locally. Ownership follows: a new file belongs to that user, and another "
            "account's file that a user other than root overwrites keeps its owner and its "
            "mode. As root, a "
            "place only root may reach is reached. With no user named, a put onto another "
            "account's file obeys the login's own permissions. As a user whose own login the "
            "server refuses, the call is denied by name and moves nothing. Through a "
            "login proxy, a put or get naming no user is the proxied login's, not the account "
            "you connected as, through one hop or two; and one naming a user is that user's. "
            "Over `ftp`, which signs in with a credential of its own, the same holds; where "
            "the host gives `ftp` a credential of another account, a put or get naming no "
            "user is still the login's. Inside `as_user()`, one call that moves several files "
            "moves every one of them as the user the block names"
        ),
        narrowed=(
            "the contract declares a host outside its own domain whose files are not moved as "
            "users (`moves_files_as_users`), or that has no user to name (`subjects`) and no "
            "proxied login (`is_leg`)"
        ),
        reader_narrowed=(
            "the host has no other user to name: a BusyBox device logs in as root and "
            "declares no second user; or it has no file permissions to check, as an "
            "embedded board"
        ),
        defects=(
            Defect(
                issue=PROXIED_TRANSFER_ISSUE,
                text=(
                    "Through a login proxy, a put or get naming no user over a transfer that "
                    "opens a connection of its own (`scp`, `sftp`, `ftp`) runs as the account "
                    "you connected as, not the proxied login"
                ),
            ),
            Defect(
                issue=NAMED_USER_TRANSFER_ISSUE,
                text=(
                    "Through a login proxy, a put or get naming root, or a user the host "
                    "declares as reached through another account, is refused; over `nc` on a "
                    "`telnet` login, one naming a user whose declared login the server refuses "
                    "types `su` instead of being denied as that login"
                ),
            ),
            Defect(
                issue=OWN_CREDENTIAL_TRANSFER_ISSUE,
                text=(
                    "Where the host gives `ftp` a credential of another account, a put or "
                    "get naming no user runs as that account, not the login"
                ),
            ),
            Defect(
                issue=OWN_SIGN_IN_USER_ISSUE,
                text=(
                    "Over `ftp`, a put or get naming any user is refused with "
                    "`NotImplementedError`, which does not name the user"
                ),
            ),
            Defect(
                issue=AS_USER_HOME_ISSUE,
                text=(
                    "Inside `as_user()`, a put or get over a transfer that opens a connection "
                    "of its own (`scp`, `sftp`, `ftp`) moves every file as the login, not as "
                    "the user the block names"
                ),
            ),
        ),
        unproven=[
            Unproven(
                short="the `shell` transfer with a second user",
                text=(
                    "The `shell` transfer is checked on no host with a user to name: only the "
                    "BusyBox devices carry it, and they declare no second user."
                ),
            ),
            Unproven(
                short="several files inside `as_user()` for a proxied user or root, or on a "
                "proxied login",
                text=(
                    "Inside `as_user()`, a call that moves several files is checked only for a "
                    "user with a login of their own, not for one reached through a proxy, nor "
                    "for root. It is not checked from a login that is itself reached through a "
                    "proxy."
                ),
            ),
            Unproven(
                short="a login the server refuses, inside `as_user()`",
                text=(
                    "A put or get as a user the lab declares by login name alone, a login by "
                    "ssh key or agent, must be denied by name and move nothing where the server "
                    "refuses that login. That is checked with `user=`, not inside `as_user()`."
                ),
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
    "identity-transfer-console-refused": Voice(
        short="console refuses a transfer as the user",
        capability=(
            "rely on otto to refuse a transfer over a serial console as a user it would sign in "
            "as, and as root where the host declares root's credential, since the console carries "
            "every transfer as its login: a put or a get with `user=`, and one call that moves "
            "several files inside that user's `as_user()` block, is refused naming the user, and "
            "nothing is moved"
        ),
        not_observable_here={
            "zephyr-": (
                "**Not checked here.** An embedded board has no accounts, so there is no user to "
                "name."
            ),
            "busybox-": (
                "**Cannot be measured here, and that is not the same as broken.** A BusyBox "
                "device logs in as root and declares no other user, so there is no user to refuse."
            ),
        },
        narrowed=(
            "the contract declares a host outside its own domain that is not a unix host whose "
            "files are moved as users (`moves_files_as_users`), or whose console owes no user a "
            "refusal (`console_refused_subjects`)"
        ),
        reader_narrowed=(
            "the host is not reached over a serial console, or declares no other user with a "
            "login of their own"
        ),
        defects=(
            Defect(
                issue=AS_USER_HOME_ISSUE,
                text=(
                    "Inside `as_user()` on a serial console, a put or get over a transfer that "
                    "opens a connection of its own (`scp`, `sftp`, `ftp`) is not refused: it "
                    "moves every file as the login"
                ),
            ),
            Defect(
                issue=OWN_SIGN_IN_USER_ISSUE,
                text=(
                    "Over `ftp`, a put or get naming any user is refused with "
                    "`NotImplementedError`, which does not name the user"
                ),
            ),
        ),
    ),
    "typed-input": Voice(
        short="typed input",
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
        short="typed control character",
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
        short="terminal switch",
        capability=(
            "pass `terminal=True` or `terminal=False` and have the command run with a "
            "terminal or without one, as asked, or see otto refuse the value by name"
        ),
        narrowed="the contract declares such a device outside its own domain",
        # One arm per value and answer: each drawn cell asks for one value.
        branches=(
            Branch(
                marker="terminal unset: a terminal",
                where="a host whose commands have a terminal by default (any but the local host)",
                capability="leave `terminal` unset and have the command run with a terminal",
            ),
            Branch(
                marker="terminal unset: no terminal",
                where="the local host, whose commands have no terminal by default",
                capability="leave `terminal` unset and have the command run without a terminal",
            ),
            Branch(
                marker="terminal unset: answered",
                where="an embedded host, whose shell has no command that reads the mode",
                capability="leave `terminal` unset and have the command answered",
            ),
            Branch(
                marker="terminal=True: a terminal",
                where="a host that gives a terminal and has a command that reads it (a unix host)",
                capability="pass `terminal=True` and have the command run with a terminal",
            ),
            Branch(
                marker="terminal=True: answered",
                where="an embedded host, whose shell has no command that reads the mode",
                capability="pass `terminal=True` and have the command answered",
            ),
            Branch(
                marker="terminal=True: refused by name",
                where="a host with one mode, no terminal (the local host)",
                capability="pass `terminal=True` and see otto refuse the value by name",
            ),
            Branch(
                marker="terminal=False: no terminal",
                where=(
                    "a host that opens a session without a terminal (ssh, reached directly, "
                    "and the local host)"
                ),
                capability="pass `terminal=False` and have the command run without a terminal",
            ),
            Branch(
                marker="terminal=False: refused by name",
                where=(
                    "a host with one mode, a terminal (telnet, a console, an embedded host, "
                    "an ssh host reached through a login proxy or with a session setup hook)"
                ),
                capability="pass `terminal=False` and see otto refuse the value by name",
            ),
        ),
    ),
    "terminal-switch-keeps-default": Voice(
        short="default session kept",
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
        short="file roundtrip",
        capability="put a file on the device and get the same bytes back",
        narrowed=(
            "otto reports nowhere to put a file on such a device -- its filesystem "
            "backend answers `supports_transfer` False, so `remote_scratch` is `None` "
            "and there is no roundtrip to watch"
        ),
        narrowed_detail=(
            "That is a property of the device rather than a defect, and it is otto's own "
            "answer rather than this suite's judgement. What such a target owes a caller "
            "of `put` is a clear error rather than a half-written file, and "
            "`tests/integration/host/test_host_contract.py::"
            "test_no_filesystem_backend_surfaces_clear_error` asserts exactly that "
            "against these same devices."
        ),
    ),
    "transfer-mode": Voice(
        short="file mode",
        capability="put a file and have the permission mode you asked for land on it",
        # ★ THE ONE SURFACE WHOSE CONTRACT WATCHES TWO DIFFERENT THINGS. Which arm a
        # cell took is the cell's own `observable`, written by the run; see `Branch`.
        branches=(
            Branch(
                marker="reads back on the host after put(mode=",
                capability=("put a file and have the permission mode you asked for land on it"),
            ),
            Branch(
                marker="because it declares no permission model",
                headline="No -- and otto says so rather than pretending.",
                instead=(
                    "such a device carries no permission model at all: its transfer "
                    "backend answers `supports_mode` False, so what a run watched here "
                    "is otto's own refusal -- `put` fails before anything transfers, "
                    "per file as well as overall, rather than landing the file with "
                    "bits you did not ask for"
                ),
                grid_word="refused",
            ),
        ),
        narrowed=(
            "otto reports nowhere to put a file on such a device -- its filesystem "
            "backend answers `supports_transfer` False -- so there is no landed file "
            "whose mode could be read back"
        ),
        narrowed_detail=(
            "That is a property of the device rather than a defect, and it is otto's own "
            "answer rather than this suite's judgement: `remote_scratch` is `None` for "
            "exactly the hosts whose filesystem reports `supports_transfer` False."
        ),
    ),
    "put-placement": Voice(
        short="put onto a file",
        capability=(
            "put a file onto one that already exists and know what is left there: either the "
            "existing file is written in place, so its owner, its mode and its other names "
            "stay and a symbolic link leads on to the new bytes, or it is replaced by a new "
            "file of the account that put it, so the owner and mode it had are gone, another "
            "name of it keeps the old bytes, and a symbolic link becomes a plain file, its "
            "target untouched. Which of the two is the promise for root and for the `shell` "
            "transfer is not yet decided; this page shows what each does today"
        ),
        # Two results, both today's, neither a refusal: which arm a cell ran is the cell's
        # own `observable`, written by the run from the contract's table (`TODAY`).
        branches=(
            Branch(
                marker=(
                    "a user's put is written in place; root, reached by elevation, replaces the "
                    "file with a new one of its own"
                ),
                capability=(
                    "put a file onto one that already exists and know what is left there "
                    "today, though which result is the promise for root is not yet decided: a "
                    "user's put writes the existing file in place, so its owner, its mode and "
                    "its other names stay, a symbolic link leads on to the new bytes, and a "
                    "program that is running is not overwritten (the put fails and changes "
                    "nothing); root's put, reached by elevation, replaces the file with a new "
                    "one of root's, mode 644, so another name of the old file keeps the old "
                    "bytes and a symbolic link becomes a plain file, its target untouched"
                ),
                where="GNU/Linux machines over `scp`, `sftp` and `nc`",
            ),
            Branch(
                marker=(
                    "a user's put is written in place; root is not asked: this transfer takes "
                    "no `user=`"
                ),
                capability=(
                    "put a file onto one that already exists and know what is left there: a "
                    "user's put writes the existing file in place, so its owner, its mode and "
                    "its other names stay, a symbolic link leads on to the new bytes, and a "
                    "program that is running is not overwritten (the put fails and changes "
                    "nothing)"
                ),
                where=(
                    "GNU/Linux machines over `ftp`, where root is not asked because the "
                    "transfer takes no `user=`"
                ),
            ),
            Branch(
                marker="root's put replaces the file with a new one",
                capability=(
                    "put a file onto one that already exists and know what is left there "
                    "today, though which result is the promise for the `shell` transfer is not "
                    "yet decided: root's put replaces the file with a new one of root's, mode "
                    "644, so the owner and mode it had are gone, another name of the old file "
                    "keeps the old bytes, a symbolic link becomes a plain file, its target "
                    "untouched, and a program that is running keeps running while the new file "
                    "takes its name"
                ),
                where="BusyBox devices over the `shell` transfer",
            ),
            Branch(
                marker="root's put is written in place",
                capability=(
                    "put a file onto one that already exists and know what is left there "
                    "today, though which result is the promise for root is not yet decided: "
                    "root's put writes the existing file in place, so its owner, its mode and "
                    "its other names stay, a symbolic link leads on to the new bytes, and a "
                    "program that is running is not overwritten (the put fails and changes "
                    "nothing)"
                ),
                where="BusyBox devices over `nc`",
            ),
        ),
        not_observable_here={
            "zephyr-": (
                "**Not checked here.** An embedded board has no accounts, modes or links for a "
                "put onto an existing file to keep, so this contract does not run on it."
            ),
        },
        narrowed=(
            "the contract declares a host outside its own domain that is not a unix host, "
            "that has nowhere to put a file (`remote_scratch`), whose login is unknown, or "
            "whose file permissions are not real (`proves_files`)"
        ),
        reader_narrowed=(
            "the host has no file permissions, owners or links to keep, as an embedded board"
        ),
        defects=(
            Defect(
                issue=NC_LINK_SIZE_ISSUE,
                text=(
                    "Over `nc`, a put onto a symbolic link by an account that writes in place "
                    "(the login, or root signed in as itself) writes the new bytes to the "
                    "link's target, then reports a failure: a size mismatch between the bytes "
                    "sent and the link's own length; root reached by elevation replaces the "
                    "link instead, and that put reports success"
                ),
            ),
        ),
        unproven=[
            Unproven(
                short="other users, proxied logins, links that lead nowhere, an interrupted put",
                text=(
                    "A put onto an existing file is checked for the login and for root only: "
                    "a user named with `user=` other than root, a login reached through a "
                    "proxy, a sticky directory, a symbolic link that leads nowhere and a put "
                    "interrupted part way are checked on no host."
                ),
            ),
        ],
    ),
    "transfer-progress": Voice(
        short="progress",
        capability=(
            "watch a transfer's progress bar and trust that it moves with the bytes -- "
            "it never starts past one stride, never runs ahead of the total, and finishes"
        ),
        narrowed=(
            "otto reports nowhere to put a file on such a device -- its filesystem "
            "backend answers `supports_transfer` False -- so there is no transfer "
            "whose progress could be watched"
        ),
        narrowed_detail=(
            "The same narrowing as the two transfer surfaces above, read from the same "
            "answer: `remote_scratch` is `None` for exactly those hosts."
        ),
    ),
    "transfer-recursive": Voice(
        short="tree roundtrip",
        capability=(
            "put a whole directory tree on the device and get it back with its nesting, "
            "its file contents and its empty directories intact"
        ),
        # ★ THE SECOND SURFACE WHOSE CONTRACT WATCHES TWO DIFFERENT THINGS, and the
        # same shape as `transfer-mode`'s: a device otto walks no tree for is watched
        # REFUSING, and a refusal is not a quiet spelling of the promise.
        branches=(
            Branch(
                marker="get(recursive=True) reads back",
                capability=(
                    "put a whole directory tree on the device and get it back with its "
                    "nesting, its file contents and its empty directories intact"
                ),
            ),
            Branch(
                marker="raises for recursive=True",
                headline="No -- and otto says so rather than pretending.",
                # SAYS ONLY WHAT THAT ARM ASSERTS, which is a `raises` and
                # nothing else: what otto did or did not transfer first is not
                # watched there, so this may not claim it.
                instead=(
                    "otto implements no recursive transfer for such a device: what a run "
                    "watched here is `put(recursive=True)` raising "
                    "`NotImplementedError` rather than a tree landing"
                ),
                grid_word="refused",
            ),
        ),
        narrowed=(
            "otto reports nowhere to put a file on such a device -- its filesystem "
            "backend answers `supports_transfer` False -- so there is no tree to put "
            "and nothing to read back"
        ),
        narrowed_detail=(
            "The same narrowing as the three transfer surfaces above, read from the same "
            "answer: `remote_scratch` is `None` for exactly those hosts."
        ),
    ),
    "transfer-concurrent": Voice(
        short="batch",
        capability=(
            "put a batch of files larger than the protocol's concurrency cap and get every "
            "one back, whether the files move together or one at a time"
        ),
        narrowed=(
            "otto reports nowhere to put a file on such a device -- its filesystem "
            "backend answers `supports_transfer` False -- so there is no batch to put "
            "and nothing to read back"
        ),
        narrowed_detail=(
            "The same narrowing as the transfer surfaces above, read from the same "
            "answer: `remote_scratch` is `None` for exactly those hosts."
        ),
    ),
    "transfer-missing-dir": Voice(
        short="missing dir",
        capability=(
            "put or get a file into a directory that does not exist and trust the answer -- "
            "a refusal, or the file landed inside the directory, never the file standing in "
            "for the directory under a success that names a path that is not there"
        ),
        narrowed=(
            "otto reports nowhere to put a file on such a device -- its filesystem "
            "backend answers `supports_transfer` False -- so there is no directory to "
            "transfer into"
        ),
        narrowed_detail=(
            "The same narrowing as the transfer surfaces above, read from the same "
            "answer: `remote_scratch` is `None` for exactly those hosts."
        ),
    ),
    "transfer-path-checksum": Voice(
        short="halves",
        capability=(
            "trust a put and a get separately: a put is read back by a checksum the "
            "host computes, and a get fetches a file the host's own shell placed; on an "
            "embedded host that read is the same shell command otto's get uses"
        ),
        narrowed=(
            "`in_path_domain` keeps a host with somewhere to put a file, so a device "
            "with nowhere to put one is not asked; and of the rest it keeps a sample "
            "of each kind's cells, every cell of one host and one cell of each other host"
        ),
        narrowed_detail=(
            "A device with no filesystem has no scratch directory, as for the transfer "
            "surfaces above. A path means the same to a backend on every host of a "
            "kind, so of the rest the surface runs every cell of the kind's host with "
            "the most cells and the first cell of each other host."
        ),
    ),
    "transfer-path-space": Voice(
        short="spaced name",
        capability=(
            "put or get a file whose name holds a space and get one file of exactly "
            "that name, with nothing at either half of it"
        ),
        narrowed=(
            "`in_path_domain` keeps a host with somewhere to put a file, so a device "
            "with nowhere to put one is not asked; and of the rest it keeps a sample "
            "of each kind's cells, every cell of one host and one cell of each other host"
        ),
        narrowed_detail=(
            "A device with no filesystem has no scratch directory, as for the transfer "
            "surfaces above. A path means the same to a backend on every host of a "
            "kind, so of the rest the surface runs every cell of the kind's host with "
            "the most cells and the first cell of each other host."
        ),
    ),
    "transfer-path-duplicate": Voice(
        short="same name",
        capability=(
            "send two sources with one name in one put or get and have the later "
            "refused, with the earlier's bytes left in place"
        ),
        narrowed=(
            "`in_path_domain` keeps a host with somewhere to put a file, so a device "
            "with nowhere to put one is not asked; and of the rest it keeps a sample "
            "of each kind's cells, every cell of one host and one cell of each other host"
        ),
        narrowed_detail=(
            "A device with no filesystem has no scratch directory, as for the transfer "
            "surfaces above. A path means the same to a backend on every host of a "
            "kind, so of the rest the surface runs every cell of the kind's host with "
            "the most cells and the first cell of each other host."
        ),
    ),
    "transfer-path-relative": Voice(
        short="relative path",
        capability=(
            "give a relative remote path and have a put land in the login's home, or "
            "under `default_dest_dir` when the host sets one, and a get read from the home"
        ),
        narrowed=(
            "`applicable_cell` keeps a unix host in `in_path_domain`: the local host and "
            "an embedded host are not asked, nor a host with nowhere to put a file; and of "
            "the rest it keeps a sample of each kind's cells, every cell of one host and "
            "one cell of each other host"
        ),
        narrowed_detail=(
            "A relative path, `~` and a `;` are read by a unix login's shell or its "
            "transfer server, so only a unix host is asked: the local host copies on this "
            "machine and an embedded host has no login home. A path means the same to a "
            "backend on every host of a kind, so the surface runs every cell of the "
            "kind's host with the most cells and the first cell of each other host."
        ),
    ),
    "transfer-path-relative-user": Voice(
        short="relative path as a user",
        asked_in_parts=True,
        capability=(
            "give a relative remote path with a user named, with `user=` or inside "
            "`as_user()`, and have the put land in that user's home, owned by them, and "
            "nowhere else, and the get read that user's home, not the login's. What a user "
            "whose home does not exist is owed is not yet decided: today a put and a get "
            "with `user=` fail, naming the home, and nothing is left on the host or locally. "
            "With no user named, through a login proxy, the home is the proxied login's, not that "
            "of the account you connected as, through one hop or two; and where the host gives "
            "`ftp` a credential of another account, it is still the login's. On both kinds of "
            "login a path that starts with `~`, a put to `~` or a get of a file under it, means "
            "that same home"
        ),
        not_observable_here={
            "zephyr-": (
                "**Not checked here.** An embedded board has no accounts and no homes, so "
                "there is no user to name."
            ),
            "busybox-": (
                "**Cannot be measured here, and that is not the same as broken.** A BusyBox "
                "device logs in as root and declares no other user, so there is no other "
                "home for a path to be taken from."
            ),
        },
        narrowed=(
            "the contract declares a host outside its own domain that is not a unix host in "
            "`in_path_domain`, whose accounts are not real, or whose login "
            "has no user to name (`asked`); and of the rest it keeps every cell of one host "
            "and one cell of each other host"
        ),
        narrowed_detail=(
            "A path means the same to a backend on every host of a kind, so the surface runs "
            "every cell of the kind's host with the most cells and the first cell of each "
            "other host."
        ),
        reader_narrowed=(
            "the host has no other user to name: a BusyBox device logs in as root and "
            "declares no second user, and an embedded board has no accounts"
        ),
        defects=(
            Defect(
                issue=AS_USER_HOME_ISSUE,
                text=(
                    "Inside `as_user()`, a put or get over a transfer that opens a connection "
                    "of its own (`scp`, `sftp`, `ftp`) takes a relative path from the login's "
                    "home, and moves the file as the login"
                ),
            ),
            Defect(
                issue=PROXIED_TRANSFER_ISSUE,
                text=(
                    "Through a login proxy, a put or get naming no user over `scp`, `sftp` or "
                    "`ftp` takes a relative path from the home of the account you connected "
                    "as, and moves the file as that account; so do a get by `scp`, and a put or "
                    "get by `ftp`, of a path that spells the home `~`"
                ),
            ),
            Defect(
                issue=OWN_CREDENTIAL_TRANSFER_ISSUE,
                text=(
                    "Where the host gives `ftp` a credential of another account, a put or get "
                    "naming no user takes a relative path, or one that spells the home `~`, "
                    "from that account's home, and moves the file as that account"
                ),
            ),
            Defect(
                issue=TILDE_ISSUE,
                text=(
                    "Through a login proxy, a put to `~` over `scp`, `sftp` or `nc`, and a get "
                    "from under `~` over `sftp` or `nc`, fail: the `~` is sent as written, and "
                    "no file or directory has that name"
                ),
            ),
        ),
        unproven=[
            Unproven(
                short="`as_user()` for a user reached through a proxy, or root",
                text=(
                    "Inside `as_user()`, a relative path is checked only for a user with a "
                    "login of their own: one reached through a login proxy, and root, are "
                    "checked on no host."
                ),
            ),
            Unproven(
                short="a login the server refuses, and `~` for a named user",
                text=(
                    "A relative path as a user the lab declares by login name alone, whose "
                    "login the server refuses, is checked on no host. A path that spells the "
                    "home `~` is checked with no user named, not with `user=` or inside "
                    "`as_user()`."
                ),
            ),
            Unproven(
                short=(
                    "a user named from a login reached through a proxy, or beside a "
                    "transfer credential of its own"
                ),
                text=(
                    "Where the login itself is reached through a login proxy, or the host gives "
                    "`ftp` a credential of another account, a relative path is checked with no "
                    "user named: with `user=`, or inside `as_user()`, it is checked there on no "
                    "host."
                ),
            ),
        ],
    ),
    "transfer-path-relative-user-console-refused": Voice(
        short="console refuses a relative path as a user",
        capability=(
            "rely on otto to refuse a put or a get by a relative remote path inside `as_user()` "
            "over a serial console, for a user it would sign in as: the call is refused naming "
            "the user, and nothing is placed or fetched"
        ),
        not_observable_here={
            "zephyr-": (
                "**Not checked here.** An embedded board has no accounts, so there is no user to "
                "name."
            ),
            "busybox-": (
                "**Cannot be measured here, and that is not the same as broken.** A BusyBox "
                "device logs in as root and declares no other user, so there is no user to refuse."
            ),
        },
        narrowed=(
            "the contract declares a host outside its own domain that is not a unix host in "
            "`in_path_domain`, or whose console refuses no user inside a block "
            "(`owes_a_block_refusal`)"
        ),
        reader_narrowed=(
            "the host is not reached over a serial console, or declares no other user with a "
            "login of their own"
        ),
        defects=(
            Defect(
                issue=AS_USER_HOME_ISSUE,
                text=(
                    "Inside `as_user()` on a serial console, a put or get over `scp`, `sftp` or "
                    "`ftp` is not refused: it takes a relative path from the login's home, and "
                    "moves the file as the login"
                ),
            ),
        ),
    ),
    "transfer-path-tilde": Voice(
        short="tilde",
        capability=(
            "put or get with a remote path that starts with `~` and have it taken as the "
            "login's home, even when `default_dest_dir` is set"
        ),
        narrowed=(
            "`applicable_cell` keeps a unix host in `in_path_domain`: the local host and "
            "an embedded host are not asked, nor a host with nowhere to put a file; and of "
            "the rest it keeps a sample of each kind's cells, every cell of one host and "
            "one cell of each other host"
        ),
        narrowed_detail=(
            "A relative path, `~` and a `;` are read by a unix login's shell or its "
            "transfer server, so only a unix host is asked: the local host copies on this "
            "machine and an embedded host has no login home. A path means the same to a "
            "backend on every host of a kind, so the surface runs every cell of the "
            "kind's host with the most cells and the first cell of each other host."
        ),
        defects=(
            Defect(
                issue=TILDE_ISSUE,
                text=(
                    "`~` is taken as a directory of that name on a put or a get over `sftp`, `nc` "
                    "and `shell`, and on a put over `scp`; over `ftp`, only on a put with "
                    "`default_dest_dir` set"
                ),
            ),
        ),
    ),
    "transfer-path-named-home": Voice(
        short="named home",
        capability=(
            "put or get with a remote path that starts with `~name` and see otto refuse it, "
            "with nothing moved"
        ),
        narrowed=(
            "`applicable_cell` keeps a unix host in `in_path_domain`: the local host and "
            "an embedded host are not asked, nor a host with nowhere to put a file; and of "
            "the rest it keeps a sample of each kind's cells, every cell of one host and "
            "one cell of each other host"
        ),
        narrowed_detail=(
            "A relative path, `~` and a `;` are read by a unix login's shell or its "
            "transfer server, so only a unix host is asked: the local host copies on this "
            "machine and an embedded host has no login home. A path means the same to a "
            "backend on every host of a kind, so the surface runs every cell of the "
            "kind's host with the most cells and the first cell of each other host."
        ),
        defects=(
            Defect(
                issue=TILDE_ISSUE,
                text="`~name` is taken as a directory of that name, over every transfer",
            ),
        ),
    ),
    "transfer-path-semicolon": Voice(
        short="semicolon",
        capability=(
            "put or get a file whose name holds a `;` and get one file of exactly that "
            "name, with nothing after the `;` run on the host"
        ),
        narrowed=(
            "`applicable_cell` keeps a unix host in `in_path_domain`: the local host and "
            "an embedded host are not asked, nor a host with nowhere to put a file; and of "
            "the rest it keeps a sample of each kind's cells, every cell of one host and "
            "one cell of each other host"
        ),
        narrowed_detail=(
            "A relative path, `~` and a `;` are read by a unix login's shell or its "
            "transfer server, so only a unix host is asked: the local host copies on this "
            "machine and an embedded host has no login home. A path means the same to a "
            "backend on every host of a kind, so the surface runs every cell of the "
            "kind's host with the most cells and the first cell of each other host."
        ),
    ),
    "failure-long-exec": Voice(
        short="long exec",
        capability=(
            "send a 4,000-character command through `exec` and get its own answer and exit "
            "code back, then the next command's own answer; on a BusyBox device reached over "
            "`ssh` otto refuses such a command today before sending it, with "
            "`UnsupportedOnUserlandError` (issue #1223)"
        ),
        narrowed=(
            "on the bed, only BusyBox reached over ssh, the one host whose long command has a "
            "known break, by `on_busybox_ssh`"
        ),
        narrowed_detail=(
            "Every other host's long command is asked by no contract here. In the hermetic "
            "venue every cell shows the check passing a host that answers."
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
        short="container stop",
        capability=(
            "time out or cancel an `exec` in a docker container and find its command stopped "
            "inside the container; today otto does not do this: the command keeps running "
            "inside the container after the call returns (issue #1200), and the container "
            "answers the next command"
        ),
        narrowed=(
            "only a `BED_CONTAINER` cell, by its `kind`: the two containers the suite starts, "
            "an Alpine one and a CentOS one, on the bed only"
        ),
        narrowed_detail=(
            "A container is in no profile column, so this surface draws no cell of the page."
        ),
        reader_narrowed=(
            "otto checks this only in two containers its tests start, an Alpine one and a "
            "CentOS one, each on a GNU/Linux machine; no other host is a container"
        ),
    ),
    "answer-follow-up": Voice(
        short="own answer",
        capability=(
            "issue a command and then another, and read each one's own answer and exit code "
            "(an application shell gives none), with nothing of an earlier call's left on the "
            "line"
        ),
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
        reader_narrowed=(
            "a named session and an application shell are a second connection, which a console "
            "that serves one client refuses; and an application shell is asked only of a unix "
            "host or a BusyBox device"
        ),
        reader_entry_narrowed={
            "session": _ON_A_CONSOLE,
            "app_shell": (
                "an application shell is a second connection, which a console that serves one "
                "client refuses, and is asked only of a unix host or a BusyBox device"
            ),
        },
        narrowed_detail=(
            "A command's answer does not depend on the transfer backend, so the surface "
            "collapses that axis and still reaches every host over every term it offers. "
            "A console that serves one client runs no named session and no application shell."
        ),
    ),
    "answer-traced-prior": Voice(
        short="traced answer",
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
        defects=(
            Defect(
                issue=TRACED_PRIOR_ISSUE,
                text=(
                    "After `set -x`, every other command reads as never run, each answer arrives "
                    "with a later command's, and otto's own markers show in the logs"
                ),
            ),
        ),
    ),
    "answer-traced-at-open": Voice(
        short="traced at open",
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
        defects=(
            Defect(
                issue=TRACED_AT_OPEN_ISSUE,
                text=(
                    "On a shell a setup hook set to trace, every other command reads as never "
                    "run, its answer arrives with the next one's, and otto's own markers show in "
                    "the logs"
                ),
            ),
        ),
    ),
    "answer-first-expect": Voice(
        short="own round",
        capability=(
            "`send` a command and `expect` the shell's prompt, round after round on a host "
            "just opened, and read each round's own text up to the prompt that followed it, "
            "never the prompt that was already waiting"
        ),
        narrowed=(
            "`in_answer_domain` keeps one cell per host and term, with two cells whose first "
            "expect was measured returning the waiting prompt and its own answer together "
            "(`PROMPT_AND_ANSWER_IN_ROUND_ONE`), of a shell with a prompt pattern "
            "(`shell_prompt_pattern`) and a terminal to print it on "
            "(`has_terminal`): the local host and a BusyBox artifact read a pipe"
        ),
    ),
    "answer-backreference": Voice(
        short="backreference",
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
        defects=(
            Defect(
                issue=BACKREFERENCE_ISSUE,
                text=(
                    "A pattern of `expects` that names one of its own groups again by number, as "
                    "in `(a)\\1`, is refused with "
                    "`re.error`"
                ),
            ),
        ),
    ),
    "timeout": Voice(
        short="timeout",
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
        narrowed_detail=(
            "Driving a single-client console to a timeout and then asserting the session "
            "recovered is also the sequence that has wedged guests before (issue #260). "
            "**None of this says otto's timeouts are broken on such a device** -- it "
            "says the surface has no observable there, which is why the cell is "
            "`not-observable` rather than `measured-broken`. Unlike the transfer "
            "contract's narrowing, this one is the SUITE's answer, not otto's: otto does "
            'not describe a userland as "can be made to block".'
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

#: How an ``observed_cells`` outcome reads to someone who does not run the suite.
#: ``xfailed`` is a STRICT xfail: a failure the suite predicted, which is a different
#: statement from a surprise. Whose failure it is (a registered gap, a filed defect, or
#: neither) is :func:`_predicted_words`' to say, never this table's.
OUTCOME_VOICE = {
    "passed": "passed",
    "xfailed": "failed as the suite expected",
    "failed": "**FAILED, and nothing predicted it**",
}

#: Which axis of ``(element, term, transfer)`` varies, and the English that reads right
#: for it. "over `nc`" for a transfer backend, "on `bb1161`" for a device -- swapping
#: the two produces a sentence that is grammatical and wrong.
AXIS_PHRASE = {
    "transfer": "over {}",
    "term": "over the {} console",
    "element": "on {}",
    "entry": "through {}",
}

_AXES = ("element", "term", "transfer")

_ENTRY_AXIS = "entry"
"""The axis a command contract's drawn cells carry, and only theirs: see :func:`split_of`."""

#: How many distinct values the grid will name before it gives up and says
#: "partly broken". Two fits a table cell; a list of five does not.
_GRID_VALUE_BUDGET = 2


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


@dataclass(frozen=True)
class Split:
    """One cell's drawn cells, grouped by what they answered.

    ★ THE FIELD THAT STOPS A SCALAR VERDICT LYING. One device can answer two
    things: for example, a ``transfer-roundtrip`` cell whose roundtrip works over
    `shell` and fails over `nc` would be ``measured-broken``, and rendered as a bare
    red cell it would tell a reader transfer is broken on that device, which is false.
    Every field here comes from ``observed_cells``' own keys.
    """

    entries: "list[dict]"
    varying: "list[str]"
    by_outcome: "dict[str, list[dict]]"

    @property
    def uniform(self) -> bool:
        """Whether every drawn cell answered the same thing."""
        return len(self.by_outcome) <= 1

    def phrase(self, outcome: str) -> str:
        """Name where *outcome* was seen, by the axis that actually varies."""
        return _where(self.by_outcome.get(outcome, []), self.varying)


def _where(entries: "list[dict]", varying: "list[str]") -> str:
    """Name where *entries* were seen, by the axis that varies: "over `nc`", "on `test1`"."""
    if not entries:
        return ""
    if len(varying) == 1 and varying[0] in AXIS_PHRASE:
        values = sorted({entry[varying[0]] for entry in entries})
        return AXIS_PHRASE[varying[0]].format(_join(_code(values)))
    labels = sorted({entry["cell_label"] for entry in entries})
    noun = "drawn cell" if len(labels) == 1 else "drawn cells"
    return f"on the {noun} " + _join(_code(labels))


def split_of(cell: dict) -> Split:
    """Group *cell*'s ``observed_cells`` by outcome, and note which axes vary.

    ``entry`` (how a command was issued: ``run``, ``exec``) is an
    axis only when EVERY drawn cell carries one, which is exactly a command
    contract's cell; a transfer cell carries none and splits as it always has.

    Where one axis varies but does not tell the outcomes apart (two outcomes on
    the same value of it, say a base and a proxied ``run``), no axis is named
    and every route is named by its full cell label (:func:`_where`), so a
    predicted and a surprising failure are never worded alike.
    """
    entries = list(cell.get("observed_cells", []))
    axes = list(_AXES)
    if entries and all(entry.get(_ENTRY_AXIS) for entry in entries):
        axes.append(_ENTRY_AXIS)
    varying = [axis for axis in axes if len({entry[axis] for entry in entries}) > 1]
    by_outcome: "dict[str, list[dict]]" = {}
    for entry in entries:
        by_outcome.setdefault(entry["outcome"], []).append(entry)
    if len(varying) == 1:
        seen = [{entry[varying[0]] for entry in group} for group in by_outcome.values()]
        if any(a & b for i, a in enumerate(seen) for b in seen[i + 1 :]):
            varying = []
    return Split(entries=entries, varying=varying, by_outcome=by_outcome)


def _devices(count: int) -> str:
    """Count devices as ``1 device`` / ``4 devices``, so no sentence says "device(s)"."""
    return f"{count} device" if count == 1 else f"{count} devices"


def _all_drawn(count: int) -> str:
    """Say a whole cell's drawn cells, never as "the 1 drawn cells".

    A profile whose device offers exactly one ``(console, transfer)`` route has ONE
    drawn cell, and every `zephyr-2.7` and `zephyr-4.4` row is such a row -- so the
    plural is not a rare shape here, it is a third of the page. Task 6b fixed this
    class one clause over, in the control citation, and left these.
    """
    return "its only drawn cell" if count == 1 else f"every one of the {count} drawn cells"


def _all_of(count: int) -> str:
    """Say "the only one" / "all 4", so no evidence bullet reads "all 1"."""
    return "the only one" if count == 1 else f"all {count}"


def _coverage_note(coverage: CellCoverage) -> str:
    """Say ``all 4 devices`` / ``2 of 4 devices`` / ``no device``, for the verdict column."""
    total, rests_on = len(coverage.elements), len(coverage.observed_on)
    if rests_on == 0:
        return "no device"
    if rests_on == total:
        return "its only device" if total == 1 else f"all {_devices(total)}"
    return f"{rests_on} of {_devices(total)}"


def grid_token(surface_id: str, cell: dict, coverage: CellCoverage) -> str:
    """Say one at-a-glance cell: short, and never uniform when the evidence is not.

    ``` `shell` only ``` rather than ``broken`` is the whole reason this function
    exists: the reader scanning the grid for a BusyBox device must not have to open a
    section to learn that the failure is one transport wide.

    ★ AND IT DELIBERATELY DOES NOT CONSULT THE ROUTE'S ``positive_control``, which is
    a judgement worth stating rather than leaving to be noticed. A grid token reports
    WHERE THE CONTRACT PASSED -- a fact read straight off ``outcome`` and true whether
    or not a control backed it. The word that needs a control is the PROMISE, *"you
    can ..."*, and that lives in :func:`meaning`, which does gate on the citation. A
    table cell cannot carry a nodeid, so holding the grid to the citation rule would
    mean suppressing a measured fact rather than qualifying a claim.

    ★ IT DOES CONSULT THE CELL'S OWN OBSERVABLE, and that is a different judgement. A
    citation is evidence FOR a claim; an observable says WHICH CLAIM was measured at
    all. The grid is read first and by people in a hurry, so publishing ``works`` under
    a column headed *file mode* for a device on which otto refuses a mode is the same
    false promise :class:`Branch` records one level down -- and it is worse here,
    because a reader who trusts the grid never opens the section that would correct it.
    """
    status = cell["status"]
    if status == "untested":
        return "untested"
    if status == "not-observable":
        return "not observable"
    partial = (
        ""
        if not (coverage.not_observable or coverage.unaccounted)
        else (f" ({len(coverage.observed_on)} of {len(coverage.elements)})")
    )
    promise = promise_of(surface_id, cell)
    if not promise.capability:
        return f"{promise.grid_word}{partial}"
    if status == "measured-ok":
        return f"works{partial}"
    split = split_of(cell)
    passed = split.by_outcome.get("passed", [])
    if not passed:
        return f"broken{partial}"
    if len(split.varying) == 1 and split.varying[0] in AXIS_PHRASE:
        values = sorted({entry[split.varying[0]] for entry in passed})
        if len(values) <= _GRID_VALUE_BUDGET:
            return f"{_join(_code(values))} only{partial}"
    return f"partly broken{partial}"


def _remainder_sentences(surface_id: str, coverage: CellCoverage) -> "list[str]":
    """Say what the verdict does NOT rest on: cannot-be-measured, and never-drawn.

    Two sentences and never one. Folding "no run has drawn this device yet" into
    "this device cannot express the observable" is the error §5 names in its other
    direction, and it is the difference between a blank and a measurement.
    """
    said: "list[str]" = []
    if coverage.not_observable:
        said.append(
            f"{_join(_code(coverage.not_observable))} could not be measured: "
            f"{VOICE[surface_id].narrowed}"
        )
    if coverage.unaccounted:
        said.append(
            f"{_join(_code(coverage.unaccounted))} "
            f"{'has' if len(coverage.unaccounted) == 1 else 'have'} never been drawn by "
            f"any run, so nothing at all is claimed about "
            f"{'it' if len(coverage.unaccounted) == 1 else 'them'} -- that is a blank, "
            f"not a verdict"
        )
    return said


def _tail(sentences: "list[str]") -> str:
    """Join the remainder clauses on, each as a sentence of its own."""
    if not sentences:
        return ""
    return " " + ". ".join(_capitalise(sentence) for sentence in sentences) + "."


@dataclass(frozen=True)
class Promise:
    """What ONE CELL's own observable lets this page say about it.

    Either :attr:`capability` is set and the row may make the promise, or it is empty
    and the row says :attr:`headline` + :attr:`instead` instead. Never both.
    """

    capability: str = ""
    headline: str = ""
    instead: str = ""
    grid_word: str = ""


_UNINTERPRETED = Promise(
    headline="Measured, and deliberately not interpreted.",
    instead=(
        "a run passed here, but what it watched matches none of the observables this "
        "page carries a promise for, so this row claims nothing beyond the record "
        "beneath it"
    ),
    grid_word="not interpreted",
)
"""What a cell whose observable fits no declared arm is allowed to say.

FAIL CLOSED, and never back to the surface's own promise -- an observable this file
cannot place is exactly the state in which the constant published a sentence nobody
had checked. :func:`promise_mismatch` reports the same cell, so ``make docs`` fails
before publishing one. This is what the page says if one reaches it anyway, and it
can: the renderer runs from ``docs/conf.py`` over whatever ``schemas/support_matrix.json``
holds and validates nothing, so a hand-edit reaches it at build time.
"""

_UNWATCHED_STATES = frozenset({"untested", "not-observable"})
"""The two states whose sentences are ABOUT the promise not having been watched.

A WHITELIST, and that direction is the whole point. :func:`promise_of` keeps the
surface's promise for these and fails closed for everything else, so a fifth status
added to the schema tomorrow reaches the fail-closed arm rather than the fall-back
one. Written as "not in this set" and never as "is a measured one" for that reason.
"""


def promise_of(surface_id: str, cell: dict) -> Promise:
    """Answer what *cell*'s OWN observable licenses, not what its surface promises at large.

    ★ THE LINE THAT WAS MISSING. :func:`meaning` composed "**Yes.** You can {capability}"
    from a per-surface CONSTANT, so a cell could store an observable saying otto refuses
    the thing and still publish the promise. Nothing related the sentence to the field,
    and no guard could see it.

    A surface with one observable is unchanged: its promise is unconditional and
    :attr:`Voice.capability` is it. A surface with declared :attr:`Voice.branches` is
    answered from the CELL, and a cell that matches no arm -- or two -- gets no promise.

    ``untested`` and ``not-observable`` cells carry no observable, and they are the two
    states whose sentences are ABOUT the promise not having been watched. Those keep the
    surface's promise: "no run has yet asked whether you can ..." is true of the surface
    whichever arm a future run would take.

    ★ AND EVERY OTHER STATE WITHOUT AN OBSERVABLE FAILS CLOSED. The schema requires
    ``observable`` on both ``measured-*`` states, so a MEASURED cell without one cannot
    be collated -- it can only be hand-edited in. MEASURED 2026-08-25 before this
    branch existed: deleting the key from `transfer-mode` x `zephyr-2.7` returned the
    surface's constant, and the page published *"**Yes.** You can put a file and have
    the permission mode you asked for land on it"* about a device that refuses one --
    the ORIGINAL blocking defect, resurrected, with :func:`promise_mismatch` answering
    ``[]`` and the build green. The absent field is exactly the state in which this
    file knows least about a cell, so it is the last state that may license a promise.
    """
    voice = VOICE[surface_id]
    if not voice.branches:
        return Promise(capability=voice.capability)
    if not cell.get("observable"):
        if cell.get("status") in _UNWATCHED_STATES:
            return Promise(capability=voice.capability)
        return _UNINTERPRETED
    arms = arms_of(surface_id, cell)
    if any(arm.promise is _UNINTERPRETED for arm in arms):
        return _UNINTERPRETED
    if len(arms) == 1:
        return arms[0].promise
    return _PER_CELL


@dataclass(frozen=True)
class Arm:
    """The drawn cells of one cell that watched the same :class:`Branch`, and its promise."""

    promise: Promise
    cells: "list[dict]"


_PER_CELL = Promise(
    headline="It depends on how you reach the device.",
    grid_word="varies",
)
"""What :func:`promise_of` answers for a cell whose drawn cells ran different arms.

Not a promise of its own: :func:`meaning` sees it and says one line per
:class:`Arm` instead, each naming the drawn cells it applies to.
"""


def _watched(cell: dict, entry: dict) -> "str | None":
    """Return what drawn cell *entry* of *cell* watched: its own ``observable``.

    Falls back to the cell-level one for an entry that carries none, the
    shape every drawn cell had before each carried its own.
    """
    return entry.get("observable") or cell.get("observable")


def _arm_matching(voice: "Voice", observable: "str | None") -> "Branch | None":
    """Return the ONE declared arm *observable* names, or ``None`` for zero or two."""
    matched = [branch for branch in voice.branches if observable and branch.marker in observable]
    return matched[0] if len(matched) == 1 else None


def arms_of(surface_id: str, cell: dict) -> "list[Arm]":
    """Group *cell*'s drawn cells by the arm each one's own observable names.

    In declaration order; the drawn cells matching no arm, or two, group under
    :data:`_UNINTERPRETED`, last. A cell with no drawn cells is answered from
    its cell-level observable alone, as one arm with no cells.
    """
    voice = VOICE[surface_id]
    entries = list(cell.get("observed_cells", []))
    if not entries:
        branch = _arm_matching(voice, cell.get("observable"))
        return [Arm(promise=_promise_for(branch), cells=[])]
    grouped: "dict[int, list[dict]]" = {}
    for entry in entries:
        branch = _arm_matching(voice, _watched(cell, entry))
        index = len(voice.branches) if branch is None else voice.branches.index(branch)
        grouped.setdefault(index, []).append(entry)
    return [
        Arm(
            promise=_promise_for(voice.branches[index] if index < len(voice.branches) else None),
            cells=grouped[index],
        )
        for index in sorted(grouped)
    ]


def branch_capability(branch: Branch) -> str:
    """*branch*'s promise, with the exception its ``declared_by`` names in that declaration's words.

    An arm with no declaration, or a declaration that resolves to no
    :class:`~otto.host.limitation.Limitation` (which :func:`promise_mismatch`
    reports), is its own ``capability``.
    """
    from otto.host.limitation import Limitation

    declared = _resolve_declaration(branch.declared_by) if branch.declared_by else None
    if not branch.capability or not isinstance(declared, Limitation):
        return branch.capability
    return f"{branch.capability}, except for {declared.affects}: {declared.reason}"


def _promise_for(branch: "Branch | None") -> Promise:
    """Return what one arm licenses; :data:`_UNINTERPRETED` for no arm."""
    if branch is None:
        return _UNINTERPRETED
    return Promise(
        capability=branch_capability(branch),
        headline=branch.headline,
        instead=branch.instead,
        grid_word=branch.grid_word,
    )


def _scope(coverage: CellCoverage) -> str:
    """Name WHERE a verdict was watched: the devices, its only one, or all of them."""
    if len(coverage.observed_on) != len(coverage.elements):
        return f"on {_join(_code(coverage.observed_on))}"
    if len(coverage.elements) == 1:
        return "on its only device"
    return f"on all {_devices(len(coverage.elements))} in this profile"


def has_command_pages(voice: "Voice") -> bool:
    """Whether *voice*'s surface is checked through command entries.

    Those entries' pages list its defects under their known gaps
    (:func:`_defect_lines`); a surface with none has its defects listed on this
    page instead (:func:`_predicted_words`).
    """
    surface_id = next(sid for sid, one in VOICE.items() if one is voice)
    surface = next(one for one in SURFACES if one.id == surface_id)
    return bool(entries_declared(surface.contract))


def _predicted_words(voice: "Voice") -> str:
    """Whose news a predicted failure of *voice*'s surface is, claiming no more than is known.

    Three ways: a filed defect of otto's, named by its issue
    (:func:`defect_mark`), where the surface carries a :class:`Defect` (and, for a
    surface with no command page, its words too, :func:`has_command_pages`); a gap
    in otto's userland registry, where it names one (:attr:`Voice.gaps`); and
    otherwise neither, only that the contract predicts it and its expected
    failure gives the reason. Attributed by surface, not by cell: a cell
    records that its failure was predicted, not which declaration predicted
    it, so a surface carrying both a :class:`Defect` and a registry gap would
    attribute every predicted cell to the defect. No surface carries both.
    """
    if voice.defects:
        if has_command_pages(voice):
            marks = " ".join(defect_mark(defect) for defect in voice.defects)
            return (
                f"a failure the suite predicted, because it is a filed defect of otto's "
                f"{marks}, named on the command pages"
            )
        listed = "; ".join(f"{defect.text} {defect_mark(defect)}" for defect in voice.defects)
        if len(voice.defects) == 1:
            return (
                "a failure the suite predicted, because it is a filed defect of otto's, "
                f"listed here because no command page lists it: {listed}"
            )
        return (
            "a failure the suite predicted because of these filed defects of otto's, "
            f"listed here because no command page lists them: {listed}"
        )
    if voice.gaps:
        return (
            "a failure the suite predicted, because otto already carries this as a "
            "registered gap ({doc}`subsystems/busybox-support`)"
        )
    return (
        "a failure the suite predicted: its contract declares it expected, and the reason "
        "is on that expected failure"
    )


_UNPREDICTED = "**a failure nothing predicted**: no contract declares it expected"


def _failure_words(voice: "Voice", broken: "list[dict]", varying: "list[str]") -> str:
    """Whose news the failing drawn cells *broken* are, grouped by outcome.

    All predicted: :func:`_predicted_words`. All surprises: that nothing
    predicted them. Both: each group named where it was seen, so one surprise
    never relabels a failure a contract declares expected.
    """
    surprise = [entry for entry in broken if entry["outcome"] == "failed"]
    expected = [entry for entry in broken if entry["outcome"] != "failed"]
    if not surprise:
        return _predicted_words(voice)
    if not expected:
        return _UNPREDICTED
    return (
        f"{_UNPREDICTED} {_where(surprise, varying)}; {_where(expected, varying)}, "
        f"{_predicted_words(voice)}"
    )


def meaning(surface_id: str, cell: dict, coverage: CellCoverage, *, profile_id: str = "") -> str:
    """Compose the "What it means for you" column from the cell's own fields.

    ★ THE PROMISE FOLLOWS THE CELL'S OWN OBSERVABLE. Which sentence a measured cell
    gets is :func:`promise_of`'s answer, read from what the run said it watched, and
    not a constant belonging to the column heading. See :class:`Branch` for the defect
    that made this necessary.

    *profile_id* is the cell's column: a ``not-observable`` cell of a family its
    surface has its own sentence for (:attr:`Voice.not_observable_here`) says that.
    """
    voice = VOICE[surface_id]
    promise = promise_of(surface_id, cell)
    status = cell["status"]
    if status == "untested":
        return (
            f"**Not measured.** No run has yet asked whether you can {voice.capability} "
            f"here. `untested` means untested, **not unsupported**: otto does not refuse "
            f"it, and the first run against such a device is the measurement."
        )
    remainder = _remainder_sentences(surface_id, coverage)
    if status == "not-observable":
        # Only the never-drawn half of the remainder: the could-not-be-measured half IS
        # this cell, and repeating it would read as though a SECOND set of devices had
        # also been excluded. A not-observable cell CAN still have undrawn devices --
        # `not_observable` need not exhaust the profile -- and that has to be said.
        never_drawn = remainder[-1:] if coverage.unaccounted else []
        own = voice.not_observable_here.get(profile_family(profile_id) or "")
        if own:
            return own + _tail(never_drawn)
        return (
            f"**Cannot be measured here, and that is not the same as broken.** The "
            f"promise -- that you can {voice.capability} -- has nothing on such a device "
            f"to be watched against: {voice.narrowed}. otto refuses nothing here; no run "
            f"has been able to look." + _tail(never_drawn)
        )
    tail = _tail(remainder)
    split = split_of(cell)
    passed = split.by_outcome.get("passed", [])
    broken = [
        entry
        for outcome, group in split.by_outcome.items()
        if outcome != "passed"
        for entry in group
    ]
    # NAMED AS SOMEBODY ELSE'S NEWS, at the point of use, per failing route: a row
    # that did not say whose a predicted failure is would read as though this page
    # had discovered it, and one surprise must not relabel a predicted failure.
    predicted = _failure_words(voice, broken, split.varying)
    if promise is _PER_CELL:
        # ★ A LIMITATION ON ONE TERM OR ONE ENTRY IS PUBLISHED WHERE IT APPLIES. The
        # drawn cells ran different arms, so no one sentence is true of the whole
        # cell; each arm gets its own, naming the drawn cells it covers.
        lines = [_arm_sentence(arm, split.varying, voice) for arm in arms_of(surface_id, cell)]
        return f"**{promise.headline}** " + " ".join(lines) + tail
    if not promise.capability:
        # ★ THIS CELL'S CONTRACT WATCHED SOMETHING THAT IS NOT THE PROMISE, so no
        # sentence here contains "you can". Every other branch below composes one,
        # which is why this returns before any of them rather than qualifying them:
        # a hardened return protects a branch, and only an early return protects an
        # action. The outcome is still reported, because the run really did happen.
        if status == "measured-ok":
            saw = f"{_all_drawn(len(split.entries))} passed"
        elif passed:
            saw = (
                f"it held {split.phrase('passed')} and failed "
                f"{_where(broken, split.varying)} -- {predicted}"
            )
        else:
            saw = f"every drawn cell failed -- {predicted}"
        return (
            f"**{promise.headline}** {_capitalise(promise.instead)}. Watched "
            f"{_scope(coverage)}, and {saw}.{tail}"
        )
    uncited = [entry for entry in passed if not entry.get("positive_control")]
    if status == "measured-ok":
        if uncited:
            # ★ THE SAME RULE AS THE MIXED ROW BELOW, ON THE STATUS THAT MAKES THE
            # STRONGER CLAIM. MEASURED 2026-08-25: stripping the citations from a
            # `measured-ok` cell left this branch saying "**Yes.** You can put a file
            # on the device and get the same bytes back" DIRECTLY ABOVE its own
            # evidence line "*Positive control:* **none** ... so the pass there is an
            # observation and not a guarantee" -- the page contradicting itself in one
            # section. Task 6b found that shape on a mixed cell and closed it there;
            # `meaning` and `_control_lines` now read the SAME predicate, so the two
            # halves cannot disagree whatever the artifact holds.
            return (
                f"**It passed, and nothing proved it could fail there.** No positive "
                f"control passed {_where(uncited, split.varying)}, so that result is an "
                f"observation rather than a guarantee -- watched {_scope(coverage)}, and "
                f"{_all_drawn(len(split.entries))} passed.{tail}"
            )
        return (
            f"**Yes.** You can {promise.capability} -- watched {_scope(coverage)}, and "
            f"{_all_drawn(len(split.entries))} passed.{tail}"
        )
    if passed:
        if uncited:
            # ★ A POSITIVE CLAIM NEEDS A CONTROL, AND THIS ROUTE HAS NONE.
            # "You can do this over `shell`" is a `measured-ok`-strength claim
            # about one route, and MEASURED 2026-08-25 all ten mixed cells made
            # it while citing nothing -- the cell-level field cannot be written
            # for a mixed cell, so the passing route's control was collected
            # and discarded. The evidence is now per route, and where it is
            # missing the page reports what was seen instead of promising it.
            return (
                f"**It passed {split.phrase('passed')}, and nothing proved it could "
                f"fail there.** No positive control passed "
                f"{_where(uncited, split.varying)}, so that result is an observation "
                f"rather than a guarantee; {_where(broken, split.varying)} it fails -- "
                f"{predicted}.{tail}"
            )
        return (
            f"**Only {split.phrase('passed')}.** "
            f"{_passing_sentence(surface_id, promise, split, _where(broken, split.varying))} "
            f"it fails -- "
            f"{predicted}. Nothing here says the device cannot do it at all.{tail}"
        )
    return (
        f"**No.** Every drawn cell failed when asked to {promise.capability} -- {predicted}.{tail}"
    )


def _passing_sentence(surface_id: str, promise: Promise, split: Split, broken: str) -> str:
    """Say what the passed drawn cells of a mixed cell prove, up to *broken*, where it fails.

    The items of one entry may ask only a part of the promise
    (:attr:`Voice.entry_capabilities`), and so may the items of one leg or user
    (:attr:`Voice.asked_in_parts`). "You can <the whole promise>" on such a route
    would promise what no item asked there.
    """
    voice = VOICE[surface_id]
    offered = {promise.capability}
    if promise.capability == voice.capability:
        offered = {
            entry_capability(surface_id, entry.get(_ENTRY_AXIS, ""))
            for entry in split.by_outcome["passed"]
        }
    if voice.asked_in_parts or len(offered) > 1:
        return (
            f"Each way of reaching the device is asked the parts of this promise that it can "
            f"show, and every part asked there held. The whole promise is that you can "
            f"{promise.capability}. {_capitalise(broken)}"
        )
    return f"You can {offered.pop()} {split.phrase('passed')}; {broken}"


def _arm_sentence(arm: Arm, varying: "list[str]", voice: "Voice") -> str:
    """Say what ONE arm of a per-cell cell means, for the drawn cells it covers.

    The same rules as :func:`meaning`'s whole-cell sentences, one arm wide: a
    refusal arm never says "you can", and a pass with no positive control on
    it is an observation, not a promise.
    """
    where = _capitalise(_where(arm.cells, varying))
    passed = [entry for entry in arm.cells if entry["outcome"] == "passed"]
    broken = [entry for entry in arm.cells if entry["outcome"] != "passed"]
    predicted = _failure_words(voice, broken, varying)
    promise = arm.promise
    if not promise.capability:
        if not broken:
            saw = "it passed"
        elif passed:
            saw = (
                f"it held {_where(passed, varying)} and failed {_where(broken, varying)} "
                f"-- {predicted}"
            )
        else:
            saw = f"it failed -- {predicted}"
        return f"{where}: {promise.headline} {_capitalise(promise.instead)}, and {saw}."
    if broken and passed:
        return (
            f"{where}: you can {promise.capability} {_where(passed, varying)}; "
            f"{_where(broken, varying)} it fails -- {predicted}."
        )
    if broken:
        return f"{where}: it fails when asked to {promise.capability} -- {predicted}."
    uncited = [entry for entry in passed if not entry.get("positive_control")]
    if uncited:
        return (
            f"{where}: it passed, but no positive control passed "
            f"{_where(uncited, varying)}, so that is an observation rather than a guarantee."
        )
    return f"{where}: you can {promise.capability}."


def _evidence(surface_id: str, cell: dict, coverage: CellCoverage) -> "list[str]":
    """List the provenance bullets under a profile's table: what each verdict rests on."""
    status = cell["status"]
    title = next(surface.title for surface in SURFACES if surface.id == surface_id)
    head = f"- **{title}** -- `{status}`"
    if status == "untested":
        return [f"{head}. No record; nothing measured."]
    head += (
        f", {_coverage_note(coverage)}, measured {cell['as_of']} (UTC) "
        f"in the `{cell['venue']}` venue."
    )
    lines = [head]
    if "observable" in cell:
        lines.append(f"  - *What was watched:* {cell['observable']}")
    split = split_of(cell)
    if split.entries:
        if split.uniform:
            outcome = next(iter(split.by_outcome))
            lines.append(
                f"  - *Drawn cells:* {_all_of(len(split.entries))} {OUTCOME_VOICE[outcome]}."
            )
        else:
            parts = [
                f"{split.phrase(outcome)} {OUTCOME_VOICE[outcome]}"
                for outcome in sorted(split.by_outcome)
            ]
            lines.append(f"  - *Drawn cells:* {_join(parts)}.")
    lines.extend(
        f"  - *Not observable on* `{entry['element']}`: probed "
        f"`{entry['probed']}` -> {entry['probe_result']}"
        for entry in cell.get("not_observable", [])
    )
    if cell.get("not_observable") and VOICE[surface_id].narrowed_detail:
        lines.append(f"  - *Why that is not a failure:* {VOICE[surface_id].narrowed_detail}")
    if coverage.unaccounted:
        lines.append(
            f"  - *Never drawn:* {_join(_code(coverage.unaccounted))} -- no run has "
            f"reached {'it' if len(coverage.unaccounted) == 1 else 'them'} yet."
        )
    if "probed" in cell and not cell.get("not_observable"):
        # Only when the per-element list did NOT already say it. The cell-level
        # `probed` is the semicolon-joined union of those probes, so printing both
        # is the same evidence twice and buries the part a reader needs.
        lines.append(f"  - *Probed:* `{cell['probed']}` -> {cell['probe_result']}")
    if "failure_summary" in cell:
        # Reproduced VERBATIM, never re-punctuated -- it is evidence. The one thing
        # added is a note when the collate step CUT it, which is a length comparison
        # against that step's own constant rather than a reading of the text.
        cut = (
            " *(cut short by the collate step at "
            f"{FAILURE_SUMMARY_LIMIT} characters; the whole text is in the observation "
            "record the run left behind)*"
            if len(cell["failure_summary"]) >= FAILURE_SUMMARY_LIMIT
            else ""
        )
        lines.append(f"  - *What failed:* {cell['failure_summary']}{cut}")
    if "nodeid" in cell:
        lines.append(f"  - *Contract:* `{cell['nodeid']}`")
    lines += _control_lines(cell, split)
    return lines


def _control_lines(cell: dict, split: Split) -> "list[str]":
    """Cite the control behind every route this page claims positively.

    ★ THE CITATION FOLLOWS THE CLAIM. A ``measured-ok`` cell makes one claim
    about the whole cell and cites the cell-level ``positive_control``; the
    collate step cannot write that field unless EVERY contributing route was
    controlled, so one nodeid stands for all of them and the line says how
    many. A mixed cell makes a claim about ONE ROUTE -- *"only over
    ``shell``"* -- and MEASURED 2026-08-25 it cited nothing at all, because the
    cell-level field is unwritable there. Those cite per route.

    A passing route with NO citation is named as such rather than passed over
    in silence: :func:`meaning` has already downgraded the sentence above from
    a promise to an observation, and a reader looking for the reason must find
    it in the evidence rather than have to notice the wording changed.
    """
    uncited = [
        entry for entry in split.by_outcome.get("passed", []) if not entry.get("positive_control")
    ]
    # EVERY CITED ROUTE, WHATEVER IT ANSWERED. A control that passed on a route
    # whose CONTRACT failed is not noise: it says the instrument could tell a
    # wrong answer from a right one there, so the failure is the product's and
    # not the check's blindness. Dropping those would be a silent omission of
    # evidence the artifact holds, which is this page's own subject.
    cited = [entry for entry in split.entries if entry.get("positive_control")]
    if not cited and not uncited:
        return (
            [f"  - *Positive control:* `{cell['positive_control']}`"]
            if "positive_control" in cell
            else []
        )
    lines: "list[str]" = []
    if uncited:
        lines.append(
            f"  - *Positive control:* **none** {_where(uncited, split.varying)} -- so the "
            f"pass there is an observation and not a guarantee."
        )
    if cited and not uncited and split.uniform and "positive_control" in cell:
        # ONE NODEID STANDS FOR ALL OF THEM HERE, and the clause says how many
        # rather than leaving a reader to assume a single route was controlled:
        # the collate step cannot write the cell-level field unless EVERY
        # contributing route had a control of its own pass on it.
        others = len(cited) - 1
        head = f"  - *Positive control:* `{cell['positive_control']}`"
        if others == 1:
            head += " -- and the other drawn cell carries a control of its own."
        elif others > 1:
            head += (
                f" -- and each of the other {others} drawn cells carries a control of its "
                f"own, on its own route."
            )
        lines.append(head)
    else:
        lines += [
            f"  - *Positive control {_where([entry], split.varying)}:* "
            f"`{entry['positive_control']}`"
            for entry in cited
        ]
    return lines


def _slug(profile_id: str) -> str:
    """Build a Sphinx label for a profile section. Dots out, so the ref is unambiguous."""
    return "matrix-profile-" + profile_id.replace(".", "-")


def axes_mismatch(matrix: dict) -> "list[str]":
    """List every way the artifact's axes disagree with the ones THIS TREE declares.

    ★ SPEC §5'S FAIL-ON-UNDECLARED, and it is a build FAILURE rather than a warning:
    ``docs/conf.py`` raises on a non-zero exit, so a renamed profile or a deleted
    contract stops ``make docs`` instead of publishing a verdict about something that
    no longer exists. The tree is asked three questions, not one -- the contract
    modules (by AST walk), :data:`~tests._fixtures.support_matrix.SURFACES`, and
    :func:`~tests._fixtures.support_matrix.discover_profiles` -- because a surface can
    go missing from any of them independently.
    """
    problems: "list[str]" = []
    declared = {surface.contract for surface in SURFACES}
    walked = set(discover_contracts())
    for contract in sorted(declared - walked):
        problems.append(
            f"SURFACES declares the contract {contract!r}, which the tree no longer has"
        )
    for contract in sorted(walked - declared):
        problems.append(f"the tree has a contract {contract!r} that SURFACES does not declare")

    tree_surfaces = {surface.id: surface for surface in SURFACES}
    artifact_surfaces = {entry["id"]: entry for entry in matrix["surfaces"]}
    for surface_id in sorted(set(artifact_surfaces) - set(tree_surfaces)):
        problems.append(f"the artifact holds a surface {surface_id!r} the tree no longer declares")
    for surface_id in sorted(set(tree_surfaces) - set(artifact_surfaces)):
        problems.append(f"the tree declares a surface {surface_id!r} the artifact has no row for")
    for surface_id in sorted(set(tree_surfaces) & set(artifact_surfaces)):
        for field in ("title", "contract"):
            was = artifact_surfaces[surface_id][field]
            now = getattr(tree_surfaces[surface_id], field)
            if was != now:
                problems.append(
                    f"surface {surface_id!r}: the artifact's {field} is {was!r}, "
                    f"the tree's is {now!r}"
                )

    tree_profiles = {profile.id: list(profile.elements) for profile in discover_profiles()}
    artifact_profiles = {entry["id"]: list(entry["elements"]) for entry in matrix["profiles"]}
    for profile_id in sorted(set(artifact_profiles) - set(tree_profiles)):
        problems.append(f"the artifact holds a profile {profile_id!r} the tree no longer declares")
    for profile_id in sorted(set(tree_profiles) - set(artifact_profiles)):
        problems.append(
            f"the tree declares a profile {profile_id!r} the artifact has no column for"
        )
    for profile_id in sorted(set(tree_profiles) & set(artifact_profiles)):
        if artifact_profiles[profile_id] != tree_profiles[profile_id]:
            problems.append(
                f"profile {profile_id!r}: the artifact's devices are "
                f"{artifact_profiles[profile_id]}, the tree's are {tree_profiles[profile_id]}"
            )

    for surface_id in sorted(set(tree_surfaces) & set(artifact_surfaces)):
        row = matrix["cells"].get(surface_id, {})
        for profile_id in sorted(set(tree_profiles) & set(artifact_profiles)):
            if profile_id not in row:
                problems.append(f"the artifact has no cell for {surface_id!r} x {profile_id!r}")

    for surface_id in sorted(set(tree_surfaces) - set(VOICE)):
        problems.append(
            f"surface {surface_id!r} has no entry in scripts/render_support_matrix.py's VOICE, "
            f"so the page could only render it as a blank column"
        )
    for surface_id in sorted(set(VOICE) - set(tree_surfaces)):
        problems.append(f"VOICE describes a surface {surface_id!r} the tree no longer declares")
    for profile_id in sorted(tree_profiles):
        if profile_blurb(profile_id) is None:
            problems.append(
                f"profile {profile_id!r} matches no family in "
                f"scripts/render_support_matrix.py's FAMILY_BLURB, so its section could "
                f"only describe nothing"
            )
    return problems


def code_spans(text: str) -> "set[str]":
    """Answer the ``code spans`` in *text* -- what the narrowing pin below is written in.

    A split on backticks rather than a regex, because
    ``tests/unit/test_support_matrix.py`` bans ``re`` from this file outright: a
    renderer that reached for one would be recovering an artifact FIELD by parsing
    English, which is the failure Task 4b made ``observed_cells`` structural to
    prevent. This reads :data:`VOICE`, which is this file's own hand-written prose
    and not a field of anything, and it reads it in order to CHECK it.
    """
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


def narrowing_mismatch(matrix: dict) -> "list[str]":
    """List every way :data:`VOICE`'s narrowing prose has come loose from its RULE.

    ★ WHY THIS EXISTS. A ``not-observable`` cell renders a hand-written clause saying
    WHY a contract put those devices outside its domain, and nothing tied that sentence
    to the predicate it describes. The drift that matters is not a docstring edit: it is
    the DOMAIN RULE changing while the page keeps publishing the old reason, which is
    the one direction a reader cannot detect -- the verdict, the device list and the
    probe would all still be right.

    TWO CHECKS, AND THEY FAIL ON DIFFERENT MISTAKES.

    1. **Every code span in the clause must appear in that contract's own
       ``applicable_cell``.** So the page may not name a mechanism the rule does not
       mention, and renaming what the rule consults reddens the build.
    2. **The clause (with its detail) must name at least one identifier the
       predicate's BODY reads.** Check 1 alone is satisfied by a clause that names
       nothing at all, which is this item's signature defect: a guard that a vacuous
       input passes. Today that identifier is ``remote_scratch`` for all three
       transfer surfaces and ``long_running_command`` for timeout.

    A MODULE THAT DECLARES NO ``applicable_cell`` NARROWS NOTHING, so its surfaces can
    never render the clause at all. Those are held to the mirror of the same rule: the
    clause must name no mechanism, and no cell of that surface may carry a
    ``not_observable`` entry -- if one ever does, this file is publishing a reason
    nothing produced.

    THE PROSE ITSELF IS DELIBERATELY NOT PINNED, and
    ``tests/unit/test_docs_gap_sync.py`` is the precedent: pinning paragraphs verbatim
    "would buy a copying ritual rather than a check -- it would redden on a typo fix and
    stay green on a lie".
    """
    problems: "list[str]" = []
    for surface in SURFACES:
        voice = VOICE.get(surface.id)
        if voice is None:
            continue  # `axes_mismatch` owns the missing-entry report.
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
            for profile_id, cell in sorted(matrix["cells"].get(surface.id, {}).items()):
                if cell.get("not_observable"):
                    problems.append(
                        f"{surface.id!r} x {profile_id!r} carries a not_observable "
                        f"entry, but {module.name} declares no {_DOMAIN_PREDICATE}() "
                        f"to have excluded anything"
                    )
            continue
        for span in sorted(spans):
            if span not in rule.source:
                problems.append(
                    f"surface {surface.id!r}: its narrowing clause names `{span}`, "
                    f"which {module.name}'s {_DOMAIN_PREDICATE}() does not mention -- "
                    f"the page would be publishing a reason the rule no longer gives"
                )
        named = code_spans(f"{voice.narrowed} {voice.narrowed_detail}")
        if not named & rule.reads:
            problems.append(
                f"surface {surface.id!r}: its narrowing prose names none of the "
                f"identifiers {module.name}'s {_DOMAIN_PREDICATE}() actually reads "
                f"({sorted(rule.reads)}), so nothing ties the reason to the rule"
            )
    return problems


def promise_mismatch(matrix: dict) -> "list[str]":
    """List every way a surface's PROMISE has come loose from what its contract watches.

    ★ WHY THIS EXISTS. :data:`VOICE`'s ``capability`` was a per-surface CONSTANT, and
    :func:`meaning` composed "**Yes.** You can {capability}" from it for every
    ``measured-ok`` cell. Three published rows therefore promised the OPPOSITE of what
    the cell beside them had stored: `transfer-mode` on all three Zephyr profiles said
    *you can have the permission mode land on the file*, while the cell's own
    ``observable`` said what was watched was otto REFUSING a mode. Nothing in this file
    or in the suite related the sentence to the field, so no guard could see it.

    FOUR CHECKS, EACH FAILING ON A DIFFERENT MISTAKE.

    1. **Every arm's ``marker`` appears verbatim in that contract's own module.** The
       marker is the one question this file asks of an ``observable``, so rewording the
       arm that writes it must fail the build rather than silently returning the page
       to the wrong promise.
    2. **A refusal arm is complete**: it declares the headline, the clause and the grid
       word, and it declares no capability. Half a refusal arm renders an empty bold
       lead or a blank grid cell, which is the missing-entry defect this item keeps
       finding one level down.
    3. **Every code span in a refusal arm's ``instead`` appears in that module.** The
       rule :func:`narrowing_mismatch` applies to the other piece of hand-written prose
       on this page, applied to this one: the page may not name a mechanism the
       contract does not.
    4. **Every measured cell's own ``observable`` matches exactly ONE declared arm** --
       and a measured cell HAS one. Zero arms means a contract grew an arm nobody
       described; two means the markers do not discriminate; no observable at all means
       nothing on the cell says what was watched. In each case the page cannot tell
       which promise the cell licenses, and :func:`promise_of` publishes none -- this
       makes that a build failure rather than a quiet degradation.

    A SURFACE WITH ONE OBSERVABLE DECLARES NO ARMS and is skipped: its promise is
    unconditional, and there is nothing for a cell to disagree with.
    """
    problems: "list[str]" = []
    for surface in SURFACES:
        voice = VOICE.get(surface.id)
        if voice is None or not voice.branches:
            continue  # `axes_mismatch` owns the missing-entry report.
        module = CHECKOUT_ROOT / surface.contract.split("::")[0]
        source = module.read_text(encoding="utf-8")
        for branch in voice.branches:
            declaration = _declaration_problem(surface.id, branch)
            if declaration:
                problems.append(declaration)
            if branch.marker not in source:
                problems.append(
                    f"surface {surface.id!r}: it tells an observable arm apart by "
                    f"{branch.marker!r}, which {module.name} no longer writes -- the "
                    f"page would place every cell on whichever arm still matches"
                )
            if branch.capability:
                if branch.headline or branch.instead or branch.grid_word:
                    problems.append(
                        f"surface {surface.id!r}: the arm {branch.marker!r} declares a "
                        f"capability AND a refusal; a cell licenses one or the other"
                    )
                continue
            if not (branch.headline and branch.instead and branch.grid_word):
                problems.append(
                    f"surface {surface.id!r}: the refusal arm {branch.marker!r} is "
                    f"incomplete -- a refusal needs a headline, a clause and a grid "
                    f"word, or the row and the grid publish a blank"
                )
            for span in sorted(code_spans(branch.instead)):
                if span not in source:
                    problems.append(
                        f"surface {surface.id!r}: the arm {branch.marker!r} tells a "
                        f"reader about `{span}`, which {module.name} does not mention"
                    )
        for profile_id, cell in sorted(matrix["cells"].get(surface.id, {}).items()):
            observable = cell.get("observable")
            if not observable:
                # ★ THE OTHER HALF OF THE FAIL-CLOSED. A bare `continue` here made the
                # missing field the ONE way past both defences at once: `promise_of`
                # fell back to the surface's promise and this check walked past the
                # cell, so a hand-edit deleting the key published the promise with a
                # green build. Fail-closed rendering alone would only downgrade the
                # row; reporting it is what stops `make docs`.
                if cell.get("status") not in _UNWATCHED_STATES:
                    problems.append(
                        f"{surface.id!r} x {profile_id!r}: it is {cell.get('status')!r} "
                        f"and declares no observable, so nothing says which of the "
                        f"{len(voice.branches)} observables VOICE declares for this "
                        f"surface it watched -- the page cannot tell which promise, if "
                        f"any, this cell licenses"
                    )
                continue
            # PER DRAWN CELL: each one's own observable picks its arm, so each must
            # pick exactly one. A cell with no drawn cells is asked as a whole.
            drawn = [
                (f" on {entry['cell_label']!r}", _watched(cell, entry))
                for entry in cell.get("observed_cells", [])
            ] or [("", observable)]
            for where, watched in drawn:
                matched = [b for b in voice.branches if watched and b.marker in watched]
                if len(matched) != 1:
                    problems.append(
                        f"{surface.id!r} x {profile_id!r}{where}: its observable matches "
                        f"{len(matched)} of the {len(voice.branches)} observables VOICE "
                        f"declares for this surface, not 1 -- the page cannot tell which "
                        f"promise, if any, this cell licenses"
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


def _declaration_problem(surface_id: str, branch: Branch) -> "str | None":
    """Report *branch*'s ``declared_by`` when it names no :class:`Limitation`."""
    from otto.host.limitation import Limitation

    if not branch.declared_by:
        return None
    if isinstance(_resolve_declaration(branch.declared_by), Limitation):
        return None
    return (
        f"surface {surface_id!r}: the arm {branch.marker!r} publishes the declaration "
        f"{branch.declared_by!r}, which does not resolve to a Limitation -- the page "
        f"would cite a limitation nothing declares"
    )


def _states_section() -> "list[str]":
    """Render the four states, each answering "what does this mean for me"."""
    return [
        "## How to read a verdict",
        "",
        "`measured-ok`",
        ": A run drove the promise against a device in this profile, watched the thing the",
        "  promise is about, and it held. The cell names that **observable** and the",
        "  **positive control** that proves the observable can go red -- see",
        "  {ref}`what that is worth, and where it stops <matrix-guarantee>`.",
        "",
        "`measured-broken`",
        ": A run drove it and watched it fail, and the cell carries what the failure said.",
        "  Read the row rather than the word: a cell here can be broken over one transport",
        "  and fine over another, and a failure here may be one otto **already has",
        "  registered** rather than news. Each row says which, and the count is below.",
        "",
        "`not-observable`",
        ": **A measurement, not the absence of one.** The contract that owns this surface",
        "  declared the device outside its own domain -- there is nothing on that device the",
        "  promise could be watched against. It does not mean otto refuses, and it does not",
        "  mean the surface is broken; each cell below names the exact probe and what it",
        "  answered, so you can check rather than trust.",
        "",
        "`untested`",
        ": Nobody has run it against this profile. otto does **not** block it -- it runs, and",
        "  the outcome is the measurement this cell is waiting for. **`untested` means",
        "  untested, not unsupported**, the same stance",
        "  {doc}`subsystems/busybox-support` takes: blocking an untested surface would turn",
        '  "we do not know" into "does not work", which is a lie in the expensive direction.',
        "",
        "```{warning}",
        "**Two things one word cannot say, and both are on this page rather than behind it.**",
        "",
        "1. **A verdict is scalar; the measurement is not.** The bed measures an",
        "   `(device, console, transfer backend)` cell, and one device can answer two",
        "   different things -- for example, file transfer that works over `shell` and",
        "   fails over `nc` on one device. So every cell whose drawn cells disagreed says",
        "   which ones did what,",
        "   read from the artifact's own per-cell fields rather than recovered from prose.",
        "2. **A profile is not capability-uniform.** A verdict may rest on some of a",
        "   profile's devices and not others, and there are two different reasons a device",
        "   can be missing: it **cannot express the observable**, or **no run has drawn it",
        "   yet**. Those are different claims about your hardware and they are never merged",
        "   here -- a blank is not a refusal, and a refusal is not a blank.",
        "```",
        "",
    ]


def _currency_section(matrix: dict, rendered_on: "dt.date") -> "list[str]":
    """Render staleness FIRST and loud (ruling of 2026-08-24, Chris).

    Nothing refreshes this artifact. Every row's currency depends on a person running
    ``make conformance-bed`` on the one machine with a lab attached, and a confidently
    rendered three-month-old verdict is worse than a blank -- so the dates come before
    the grid rather than in a footnote after it.
    """
    dates = sorted(
        cell["as_of"]
        for row in matrix["cells"].values()
        for cell in row.values()
        if "as_of" in cell
    )
    counts: "dict[str, int]" = {}
    for row in matrix["cells"].values():
        for cell in row.values():
            counts[cell["status"]] = counts.get(cell["status"], 0) + 1
    total = sum(counts.values())
    spread = (
        "no cell carries a date yet"
        if not dates
        else f"measured **{dates[0]}**"
        if dates[0] == dates[-1]
        else f"measured between **{dates[0]}** and **{dates[-1]}**"
    )
    tally = ", ".join(f"{counts[state]} `{state}`" for state in sorted(counts))
    return [
        "```{warning}",
        "**Read the dates before you read the verdicts. Nothing on this page refreshes",
        "itself.**",
        "",
        f"The {total} cells below were {spread} (**UTC**, not local time -- a run late on one",
        "evening dates to the next day). Today's mix: " + tally + ".",
        "",
        "Every one of them came from `make conformance-bed`, which needs a physical lab of",
        "VMs and QEMU guests and therefore runs on **one developer machine**, by hand. CI",
        "cannot re-measure a single row: it has no lab. So a cell is exactly as current as",
        "the last time somebody ran the bed lane and committed the result, and a date that",
        "has drifted months into the past is telling you the truth about how much you should",
        "trust the verdict beside it.",
        "",
        f"This page was rendered on {rendered_on.isoformat()} from",
        "`schemas/support_matrix.json`; subtract to get the age of any row.",
        "```",
        "",
    ]


def _guarantee_section() -> "list[str]":
    """Render what green means, and three honest limits on it."""
    return [
        "(matrix-guarantee)=",
        "",
        "## What a `measured-ok` cell guarantees",
        "",
        "A cell may not say `measured-ok` without naming two things: the **observable** it",
        "watched, and a **positive control** -- a test that deliberately makes that",
        "observable go red, and that is required to *fail* on a host where the observable",
        "cannot move. Without the control a contract that asserted nothing at all would",
        "publish green, which is the guards-that-cannot-fail defect promoted into a",
        "*published* artifact -- worse than the silent version, because a matrix is what",
        "people read instead of the tests.",
        "",
        "**And the rule follows the claim down to the route.** A `measured-broken` row that",
        "still says *only over `shell`* is making a `measured-ok`-strength promise about one",
        "route, so that route names its own control, on its own drawn cell -- not merely one",
        "run somewhere on the same device. A device can offer four transfer backends, and a",
        "control that proved the check could fail over `scp` says nothing about `nc`. Where a",
        "route passed and no control passed beside it, the collate step refuses the cell",
        "outright; if such a cell ever reaches this page anyway, the row reports what was",
        "seen and stops short of promising it.",
        "",
        "Three limits, stated plainly, because a reference that overstates its own strength",
        "is the exact thing this one was built to prevent:",
        "",
        "- **The controls are protected from vacuity by a construction, not by a",
        "  discovery.** Each control is driven against a fake host in both directions: it",
        "  must pass where the observable moves and *fail* where it cannot. Before that",
        "  harness existed, every vacuous form of every control passed every other guard in",
        '  the suite. "Nothing survives being made vacuous" is therefore a **built** result',
        "  rather than a found one, and the catcher is itself a construction that could be",
        "  wrong.",
        "- **A control vouches for the instrument, not for the product.** It proves the",
        "  assertion beside it can tell a right answer from a wrong one on that cell. It",
        "  does not widen the promise to devices the run never touched -- which is why a",
        "  cell may only cite a control parametrized on a device its own verdict rests on.",
        "- **The check that no verdict was hand-written runs on the dev VM only.** A guard",
        "  re-collates the committed cells from the records a bed run leaves behind and",
        "  requires them to match. Those records live in a git-ignored directory, so in CI",
        "  and in a fresh checkout that guard is **inert** -- it makes a weaker, always-true",
        "  claim rather than reporting success for a check nobody ran. The schema, the",
        "  per-device accounting and the positive-control resolution are checked everywhere;",
        "  reproducibility from raw records is not.",
        "",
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

    The import is local for the reason the module docstring gives about
    ``sys.path``: every other import here is stdlib, ``scripts`` or ``tests``,
    and this is the only line in the file that reaches into the product.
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
        "changes only when a host class does; this page's *measured* cells change when the",
        "bed does. A declared promise that a device does not keep is a bug in either the",
        "declaration or the device, and the conformance suite tells which.",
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


def _registered_gaps_section(matrix: dict) -> "list[str]":
    """Say whose news the broken cells are, and the division of labour that follows.

    RENDERED AT ZERO BROKEN CELLS TOO, with a zero-state rather than by dropping
    the heading. The section's real subject is not the cells: it is the RULE that
    a predicted red cell here is a re-measurement of something otto already
    knows (a registered gap, a filed defect, or a failure its contract declares
    expected), and the division of labour that keeps this page and
    {doc}`subsystems/busybox-support` from restating each other. A page that
    stopped naming its registry the day everything passed would invite exactly
    the drift that note exists to prevent, and it would take the rule out of the
    reader's hands on the day the next red cell appears.
    """
    broken = [
        cell
        for row in matrix["cells"].values()
        for cell in row.values()
        if cell["status"] == "measured-broken"
    ]
    predicted = [
        cell
        for cell in broken
        if cell.get("observed_cells")
        and all(
            entry["outcome"] != "failed"
            for entry in cell["observed_cells"]
            if entry["outcome"] != "passed"
        )
        and any(entry["outcome"] == "xfailed" for entry in cell["observed_cells"])
    ]
    if broken:
        opening = [
            f"{len(broken)} of these cells read `measured-broken`, and **{len(predicted)} of them",
            "failed in a way the suite predicted** -- a strict `xfail`, which the lane treats as a",
            "hard error if it ever *passes*. A predicted failure is either a gap of the device's",
            "userland that otto registers ({data}`~otto.host.userland.GAPS`), documents, and",
            "refuses or adapts to at the call sites that consult it; a filed defect of otto's",
            "own, named with its issue on the command pages; or a failure its contract declares",
            "expected, for the reason that declaration gives. Each row says which.",
            "",
            "**So this page did not discover them.** It re-measures them, independently and",
            "with a date, from the opposite end: the registry is what otto *knows*, and these",
            "cells are what a run *saw*. A support matrix that quietly omitted a surface otto",
            "knows is broken would be lying by omission, so they are published here too -- but",
            "they are somebody else's news, and the row says so.",
        ]
    else:
        opening = [
            "**None of these cells reads `measured-broken`.** Every contract held on every",
            "device the last run drew it on, so there is nothing in the grid below for this",
            "section to attribute -- and the rule it states is what the day one of them turns",
            "red will be read against, so it stays.",
            "",
            "**That day, this page will not have discovered the defect.** A red cell here is",
            "normally a strict `xfail` -- a failure the suite predicted, which the lane treats",
            "as a hard error if it ever *passes* -- and a prediction means otto already knows",
            "the failure: either a gap of the device's userland in its own registry",
            "({data}`~otto.host.userland.GAPS`), documented and refused or adapted to at the",
            "call sites that consult it; a filed defect of otto's own, named with its issue",
            "on the command pages; or a failure its contract declares expected, for the reason",
            "that declaration gives. This page would be re-measuring it, independently and with",
            "a date, from the opposite",
            "end: the registry is what otto *knows*, a cell is what a run *saw*. A matrix that",
            "quietly omitted a surface otto knows is broken would be lying by omission, so such",
            "a cell is published here too -- but it is somebody else's news, and the row says",
            "so.",
        ]
    return [
        "## Known failures, and whose news they are",
        "",
        *opening,
        "",
        "```{note}",
        "**Division of labour with {doc}`subsystems/busybox-support`, so the two do not",
        "drift.** That page is the readable rendering of {data}`~otto.host.userland.GAPS`: one",
        "record per *surface otto refuses or adapts at a call site*, what otto does about it,",
        "which call sites are wired, and who would close it. It is the authority on **otto's",
        "behaviour when it meets a device it cannot fully serve**.",
        "",
        "This page is a **dated measurement across a grid**: which of otto's conformance",
        "contracts held, on which devices, on which day, with what watched. It is the",
        "authority on **what a run last saw**, and on nothing else.",
        "",
        "The two share two words. `measured-broken` and `untested` are spelled the same in",
        "`otto.host.userland` and in `schemas/support-matrix.schema.json`, and they mean the",
        "same thing in both -- but they belong to different registries and are written by",
        "different things. There, a human records a surface and otto reads the record at a",
        "call site to decide whether to refuse. Here, a collate step writes a state from run",
        "output and nothing in `src/otto/` ever reads it. This page adds two states the gap",
        "registry does not have (`measured-ok`, `not-observable`); the gap registry covers",
        "surfaces this page has no contract for. Neither restates the other, and a fact about",
        "otto's refusal behaviour belongs there, not here.",
        "```",
        "",
    ]


def _deviations_section() -> "list[str]":
    """Name the spec requirement this item consciously does not meet, and why."""
    return [
        "## What this page deliberately does not do",
        "",
        "**Spec §5 asks the collate step to also fold in observation artifacts downloaded",
        "from the nightly `conformance-hermetic` CI job, recorded as `venue: ci-hermetic`.",
        "That is not implemented, and the omission is a decision rather than an oversight.**",
        "",
        "The profile axis on this page is built from the *bed labs'* devices. The hermetic",
        "venue's cells name things that are in no lab at all -- `local`, `loopback`, and a set",
        "of BusyBox *artifacts* that are executed under the runner's own `bash` rather than",
        "being a device with an ash shell. Every hermetic observation therefore names an",
        "element no column on this page holds, and folding one in would mean **inventing a",
        "column, or filing a result about a runner-shell run under a real guest's name**.",
        "Either would publish a verdict about hardware from a run that never touched it,",
        "which is the failure this whole artifact exists to prevent.",
        "",
        "So the collate step **discards hermetic records loudly** -- it prints how many and",
        "why -- and `ci-hermetic`, while still a legal venue in the schema, is produced by no",
        "code path. Every cell here reads `bed`. If the hermetic venue ever gains devices with",
        "a lab entry to derive a userland from, this is the requirement to revisit.",
        "",
    ]


#: profile id (exact) or id PREFIX -> what that userland is, for someone who has one.
#: Prefix-matched so a sixth BusyBox or a fourth Zephyr release needs no edit here --
#: but an id matching NO family is reported by :func:`axes_mismatch` and fails the docs
#: build, rather than rendering a section that describes nothing.
FAMILY_BLURB = {
    "gnu": "a GNU coreutils userland with `bash` -- the world otto grew up in",
    "busybox-": (
        "a BusyBox {version} userland: one multi-call binary supplying `ash` and every "
        "applet, with no `bash` and no coreutils behind it"
    ),
    "zephyr-": (
        "a Zephyr {version} target: an RTOS shell over a console, with no POSIX userland "
        "underneath it at all"
    ),
}


def profile_family(profile_id: str) -> "str | None":
    """Return the :data:`FAMILY_BLURB` key *profile_id* belongs to, or ``None`` for none."""
    if profile_id in FAMILY_BLURB:
        return profile_id
    return next(
        (
            prefix
            for prefix in FAMILY_BLURB
            if prefix.endswith("-") and profile_id.startswith(prefix)
        ),
        None,
    )


def profile_blurb(profile_id: str) -> "str | None":
    """Describe this userland, or answer ``None`` if the tree grew an undescribed family."""
    family = profile_family(profile_id)
    if family is None:
        return None
    return FAMILY_BLURB[family].format(version=profile_id[len(family) :])


def _grid(matrix: dict) -> "list[str]":
    """Render the orientation table: profiles down, surfaces across.

    PROFILES ARE THE ROWS on purpose. A reader arrives holding a device, so the thing
    they can name is the userland -- one row, read left to right, is "what otto can do
    with something like mine". Surfaces as rows would make them scan a column for a
    thing they had to identify first.
    """
    heads = [VOICE[surface.id].short for surface in SURFACES]
    lines = [
        "(matrix-grid)=",
        "",
        "## Conformance table",
        "",
        "One row is one kind of device. Follow it across to see what a run last saw, then",
        "read that profile's section for the sentence behind the word -- **this table is",
        "orientation, not the answer**.",
        "",
        "| Device profile | " + " | ".join(heads) + " |",
        "| --- | " + " | ".join(["---"] * len(heads)) + " |",
    ]
    for profile in matrix["profiles"]:
        cells = []
        for surface in SURFACES:
            cell = matrix["cells"][surface.id][profile["id"]]
            coverage = cell_coverage(matrix, surface.id, profile["id"])
            cells.append(_esc(grid_token(surface.id, cell, coverage)))
        name = "{ref}`" + profile["id"] + " <" + _slug(profile["id"]) + ">`"
        lines.append(f"| {name} | " + " | ".join(cells) + " |")
    lines += [
        "",
        "`works`",
        ": every drawn cell passed, on every device in the profile.",
        "",
        "`` `x` only ``",
        ": it works over `x` and fails elsewhere. **Not a broken surface** -- a surface with",
        "  a working route and a broken one, and the section names both.",
        "",
        "`partly broken`",
        ": some drawn cells passed and some failed, and no one transport, console or device",
        "  separates them (or too many do to fit here). **Not a broken surface** either --",
        "  the section names every drawn cell on each side.",
        "",
        "`broken`",
        ": every drawn cell failed. Read the section for whether otto already knew.",
        "",
        "`refused`",
        ": otto **refuses** the request on these devices rather than doing it wrongly, and a",
        "  run confirmed that refusal held. The contract passed -- what it watched was the",
        "  refusal and not the capability -- so this is neither a defect nor a blank. The",
        "  section says what you get instead.",
        "",
        "`varies`",
        ": the verdict differs between the drawn cells of this device -- one console,",
        "  transport or way of issuing a command (`run`, `exec`) gets one",
        "  answer and another gets a different one. The device's section gives one line per",
        "  answer and names where each applies.",
        "",
        "`not interpreted`",
        ": a run passed, but what it watched matches none of the observables this page",
        "  carries a promise for, so the grid says nothing and the section reproduces the",
        "  record. The documentation build normally fails before publishing one of these.",
        "",
        "`(k of n)`",
        ": a suffix on any word above -- the verdict rests on `k` of the profile's `n`",
        "  devices rather than on all of them. The section says what happened to the rest,",
        "  and whether they *could not* be measured or simply *have not been*.",
        "",
        "`not observable`",
        ": nothing on these devices can express what the promise is about. Not a refusal and",
        "  not a failure.",
        "",
        "`untested`",
        ": no run has looked. **Not** a statement that it does not work.",
        "",
    ]
    return lines


def _profile_section(matrix: dict, profile: dict) -> "list[str]":
    """Render one profile: what the device is, the seven answers, then the evidence."""
    profile_id = profile["id"]
    elements = list(profile["elements"])
    lines = [
        f"({_slug(profile_id)})=",
        "",
        f"### {profile_id}",
        "",
        _capitalise(profile_blurb(profile_id) or "")
        + f". Measured on {_devices(len(elements))} in otto's test bed: "
        + f"{_join(_code(elements))}.",
        "",
        "| Surface | Verdict | What it means for you |",
        "| --- | --- | --- |",
    ]
    for surface in SURFACES:
        cell = matrix["cells"][surface.id][profile_id]
        coverage = cell_coverage(matrix, surface.id, profile_id)
        verdict = f"`{cell['status']}`"
        if cell["status"] != "untested":
            # Separated by a literal middot rather than a `<br>` or an entity: raw
            # inline HTML is a builder-dependent node, and `make docs` runs the
            # doctest builder over this page as well as the html one.
            verdict += f" · {_coverage_note(coverage)} · {cell['as_of']}"
        lines.append(
            f"| {_esc(surface.title)} | {verdict} | "
            f"{_esc(meaning(surface.id, cell, coverage, profile_id=profile_id))} |"
        )
    lines += ["", "**What each verdict rests on:**", ""]
    for surface in SURFACES:
        cell = matrix["cells"][surface.id][profile_id]
        coverage = cell_coverage(matrix, surface.id, profile_id)
        lines += _evidence(surface.id, cell, coverage)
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


def _provenance_section() -> "list[str]":
    """Explain how a verdict gets here, and what stops a wrong one."""
    return [
        "## How this page is produced",
        "",
        "1. `make conformance-bed` runs otto's conformance contracts against every drawn",
        "   `(device, console, transfer backend)` cell of the lab. Each item leaves one",
        "   observation record carrying its outcome, read from pytest's own report at",
        "   teardown rather than from inside the test body.",
        "2. The collate step (`scripts/collate_support_matrix.py`, also `make",
        "   support-matrix`) folds those records into `schemas/support_matrix.json`. It is",
        "   the **only** thing in the codebase that may write a `measured-*` verdict; it cannot",
        "   run `git`; and a run that did not draw a cell leaves that cell byte-identical,",
        "   so a sampled run can never quietly downgrade the matrix.",
        "3. The release commits the result (`make release-matrix`), but only when no cell",
        "   got worse: a new `measured-broken`, or a lost `measured-ok`, is refused and",
        "   stays a person's call. CI never commits a verdict, and no workflow runs the",
        "   collate step -- CI has no lab to run it against.",
        "4. This page is rendered from the committed artifact on every documentation build",
        "   (`scripts/render_support_matrix.py`, hooked from `docs/conf.py`).",
        "",
        "**The renderer refuses to publish a stale grid.** Before writing anything it asks",
        "the tree what surfaces and profiles it declares today -- by walking the conformance",
        "modules, by reading the surface table, and by resolving every lab device's userland",
        "-- and any disagreement with the artifact's axes **fails the documentation build**.",
        "A renamed profile or a deleted contract stops `make docs` rather than leaving a",
        "verdict on this page about something that no longer exists.",
        "",
        "**The one thing on this page that is written by hand is checked too.** Where a row",
        "says a device *could not be measured*, the reason beside it is a sentence somebody",
        "wrote -- and the build requires every mechanism that sentence names to appear in",
        "the contract's own domain rule, and requires the sentence to name at least one",
        "thing that rule really reads. A rule that changes without its reason therefore",
        "fails the build instead of leaving this page explaining a decision otto no longer",
        "makes. What is **not** checked is the wording itself: pinning prose verbatim would",
        "redden on a typo fix and stay green on a lie, so the exact probe is printed beside",
        "every such claim for you to check rather than trust.",
        "",
        "See {doc}`testing` for where the conformance lane sits among otto's other suites.",
        "",
    ]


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
        "**declares** in its `capabilities` object. What a run **measured** against",
        "real hardware, cell by cell, is in {doc}`../../architecture/support-matrix`.",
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

    @property
    def not_checked_short(self) -> "list[str]":
        """The same places, one per :attr:`not_checked` note, in the table's few words."""
        return [note.short for note in self.notes]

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
}


def entry_capability(surface_id: str, entry: str) -> str:
    """Return what *surface_id* promises through *entry*, completing "you can ..."."""
    voice = VOICE[surface_id]
    return voice.entry_capabilities.get(entry, voice.capability)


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
    from tests.conformance._obligations import row_of, selection_for

    asked = {row.surface_id: selection_for(row_of(row.surface_id)) for row in rows}
    return [
        name
        for name, one in asked.items()
        if set(PATH_LEGS) & set(one.legs) or "proxy" in one.logins
    ]


def _in_a_container(rows: "list[ContractRow]") -> "list[str]":
    """Return the ids of *rows* whose domain has the suite's containers."""
    from tests._fixtures.support_matrix import CONTAINERS
    from tests.conformance._obligations import row_of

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
        for branch in VOICE[row.surface_id].branches[1:]
        if branch.capability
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
}


def _host_kind_lines(cells: "list[ResolvedCell]") -> "list[str]":
    """List the overview's kinds of host, glossed and tagged with where each runs.

    Each names the terms the suite reaches it over, read from *cells*.
    """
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
            if HOST_KIND_GLOSS[kind][1] is not needs_lab:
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
    and the filed defects that break it (:attr:`Voice.defects`), which a command page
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
            defects = _defect_lines([entry], [row])
            if defects:
                lines += ["", f"{KNOWN_GAPS_HEADING}:", ""]
                lines += [f"- {line}" for line in defects]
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
        "({doc}`/cli/host/exec`, {ref}`the host exit codes <host-exit-codes>`). From",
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
        "Whether a promise held, device by device, is in the",
        "{doc}`support matrix </architecture/support-matrix>`.",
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
        "`failure-container-stop` is broken: a timed-out or cancelled `exec` leaves",
        "its command running inside the container today (issue #1200). Nothing else",
        "on these pages is promised for a container.",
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
    if any(VOICE[row.surface_id].gaps or VOICE[row.surface_id].defects for row in own):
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
        *_registry_gap_lines(entries, rows),
        *_defect_lines(entries, rows),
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


#: Where a userland gap record is rendered, relative to ``docs/command-contracts/``.
_GAP_REGISTRY_PAGE = "../architecture/subsystems/busybox-support.md"


def _registry_gap_lines(entries: "list[str]", rows: "list[ContractRow]") -> "list[str]":
    """One known-gap line per :attr:`Voice.gaps` record of a row checked through *entries*.

    The sentence is the record's first sentence (its ``reason`` up to the first
    ``". "``), linked to the record's own section, so the fact has one home.
    """
    from otto.host.userland import GAPS

    by_surface = {gap.surface: gap for gap in GAPS}
    lines = []
    for row in rows:
        if not set(entries) & set(row.entries):
            continue
        for surface in VOICE[row.surface_id].gaps:
            if surface not in by_surface:
                raise ValueError(f"{row.surface_id!r} names gap {surface!r}, which GAPS lacks")
            sentence = _capitalise(by_surface[surface].reason.split(". ", 1)[0])
            lines.append(
                f"`{row.surface_id}`: {sentence} ([`{surface}`]({_GAP_REGISTRY_PAGE}#{surface}))."
            )
    return lines


def defect_mark(defect: Defect) -> str:
    """Name *defect*'s issue the way a known-gap line ends, which is how a reader finds it."""
    return f"(issue #{defect.issue})"


def _defect_lines(entries: "list[str]", rows: "list[ContractRow]") -> "list[str]":
    """One known-gap line per :attr:`Voice.defects` record of a row checked through *entries*."""
    return [
        f"`{row.surface_id}`: {defect.text} {defect_mark(defect)}."
        for row in rows
        if set(entries) & set(row.entries)
        for defect in VOICE[row.surface_id].defects
    ]


def host_option_forms_label(command: str) -> str:
    """Name the cross-reference label of *command*'s per-host forms list."""
    return f"{command_page_label(command)}-host-forms"


def known_gaps_label(command: str) -> str:
    """Name the cross-reference label of *command*'s known-gaps list."""
    return f"{command_page_label(command)}-known-gaps"


def render(matrix: dict, *, rendered_on: "dt.date | None" = None) -> str:
    """Render the whole page, refusing a matrix whose axes the tree no longer backs."""
    problems = axes_mismatch(matrix)
    if problems:
        raise ValueError(
            "refusing to render a support matrix the tree no longer backs:\n  "
            + "\n  ".join(problems)
        )
    rendered_on = rendered_on or dt.datetime.now(dt.timezone.utc).date()
    lines = [
        "<!-- GENERATED FILE -- do not edit by hand.",
        "     scripts/render_support_matrix.py renders this from schemas/support_matrix.json",
        "     on every Sphinx build (docs/conf.py, builder-inited). Edits are overwritten. -->",
        "",
        "# Host conformance results: the support matrix",
        "",
        "**Which of otto's promises were tested on a device like mine, and did they hold?**",
        "This page is the results table of otto's host contract conformance tests, per kind",
        f"of host: {len(matrix['surfaces'])} surfaces across {len(matrix['profiles'])} device",
        "profiles, for GNU/Linux, BusyBox and Zephyr. The overview is under",
        "{ref}`Conformance table <matrix-grid>`; the section of each profile holds the",
        "verdicts, where a promise that was tested and failed is `measured-broken`.",
        "",
        "No verdict is a judgement: every one in the matrix was produced by a run against a",
        "real target, folded into `schemas/support_matrix.json` by the one script allowed to",
        "write one, and rendered here at build time.",
        "",
        "A **surface** is one promise otto makes -- that an exit code comes back intact, that",
        "a file survives a roundtrip, that a command over budget fails the documented way. A",
        "**profile** is a userland: the GNU world, one of five BusyBox releases, one of three",
        "Zephyr releases. A **device** is one element of otto's test bed standing for that",
        "userland -- a VM or a QEMU guest. Profiles are **not** capability-uniform, which is",
        "why several verdicts below rest on some of a profile's devices and not others, and",
        "say so.",
        "",
        "One device is usually **drawn more than once**. otto offers a device a menu of",
        "consoles and file-transfer backends, and the bed runs every contract against every",
        "combination it offers -- so a profile holding a single device can still have two",
        "drawn cells, and a four-device profile thirty-two. That is why a cell can be green",
        "on one route and red on another, and why the counts below distinguish *devices*",
        "from *drawn cells*.",
        "",
        "What each command promise means for a command's result, and the declared",
        "exceptions to it, are on {ref}`Command contracts <command-contracts>`.",
        "",
    ]
    lines += _currency_section(matrix, rendered_on)
    lines += _states_section()
    lines += _guarantee_section()
    lines += _progress_promises_section()
    lines += _registered_gaps_section(matrix)
    lines += _grid(matrix)
    lines += ["## The profiles", "", "One section per userland, in the artifact's own order.", ""]
    for profile in matrix["profiles"]:
        lines += _profile_section(matrix, profile)
    lines += _double_checks_section()
    lines += _deviations_section()
    lines += _provenance_section()
    return "\n".join(lines).rstrip() + "\n"


def main(argv: "list[str]") -> int:
    """Render the page, or report why the artifact and the tree disagree."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--matrix", type=Path, default=MATRIX_PATH)
    parser.add_argument("--page", type=Path, default=PAGE_PATH)
    parser.add_argument("--families-page", type=Path, default=FAMILIES_PAGE_PATH)
    parser.add_argument("--contracts-dir", type=Path, default=COMMAND_CONTRACTS_DIR)
    parser.add_argument(
        "--check",
        action="store_true",
        help="report axis disagreement and a stale committed page, and write nothing",
    )
    args = parser.parse_args(argv)
    matrix = json.loads(args.matrix.read_text(encoding="utf-8"))
    problems = axes_mismatch(matrix) + narrowing_mismatch(matrix) + promise_mismatch(matrix)
    if problems:
        print(
            f"{args.matrix} no longer matches the tree it describes:\n  " + "\n  ".join(problems),
            file=sys.stderr,
        )
        return 1
    committed = {
        args.families_page: render_families(),
        **{args.contracts_dir / name: text for name, text in render_command_contracts().items()},
    }
    if args.check:
        # The families and contract pages are COMMITTED, so --check can compare
        # them; the matrix page is git-ignored and regenerated, so there is
        # nothing to compare.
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
        if stale:
            return 1
        print(f"{args.matrix}: axes agree with the tree; wrote nothing (--check)")
        return 0
    args.page.parent.mkdir(parents=True, exist_ok=True)
    args.page.write_text(render(matrix), encoding="utf-8")
    cells = sum(len(row) for row in matrix["cells"].values())
    print(f"{args.page}: rendered {cells} cells")
    for path, text in committed.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        print(f"{path}: rendered from the tree's declarations")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
