"""Render ``docs/cli/host/users.md`` and its kind-of-host pages from the identity record.

The pages say what otto does for a named user on every host verb, per kind of
host and kind of user: ``users.md`` holds the promise, a summary for each kind
of host's plain scenario, the breaks and the refusals; each kind of host's page
under ``users/`` holds every cell, one section per kind of user. Every cell is
read from the committed record in ``tests/unit/host_record/record/`` (each
scenario's file and ``_steps.json``), and every verdict on it from the record's
own readings: ``_classify`` for the class of a refusal and ``_guarantee`` for
the calls that break the promise. The renderer holds only the words, each
table of them pinned to the record by a test in both directions.

Run from the checkout root::

    uv run python -m scripts.render_identity_page           # write the pages
    uv run python -m scripts.render_identity_page --check   # report only

The pages are committed. ``tests/unit/docs/test_identity_page.py`` fails when one
differs from what the record generates, is missing, or is left over.
"""

import argparse
import json
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.host_record import _classify, _guarantee
from tests.unit.host_record._generate import (
    KINDS_NOT_DECLARED,
    NOT_ITS_BACKEND,
    NOT_MODELLED,
    NOT_SIMULATED,
    not_run_of,
)
from tests.unit.host_record._guarantee import CARRIAGE_STEPS, ON_A_HANDLE, on_handle
from tests.unit.host_record._outcome import REFUSED
from tests.unit.host_record._store import committed_records
from tests.unit.host_record.calls import KIND_NOT_DECLARED
from tests.unit.host_record.calls_command import EXPECTS_ALONE
from tests.unit.host_record.scenarios import scenarios

PAGE_PATH = CHECKOUT_ROOT / "docs" / "cli" / "host" / "users.md"
"""The committed page: the promise, the summary, the breaks, the refusals, what is left out."""

HOST_DIR = PAGE_PATH.parent / "users"
"""Where each kind of host's committed page goes: its setups and every cell."""

BREAKS_PATH = HOST_DIR / "breaks.md"
"""The committed page of the breaks, the refusals and what the runs leave out."""

TITLE = "Acting as a user"
"""The pages' title: ``users.md``'s whole, and the start of every other page's."""

STAND_INS = "in-memory stand-ins for a host"
"""What the runs were made against, as every page says it."""

ISSUE_URL = "https://github.com/ludachrish3/otto-sh/issues/"
"""Where an issue number points."""

# -- the vocabulary: every word a cell holds -------------------------------------------------

Words = str | Callable[[dict[str, Any]], str] | None

STEP_WORDS: dict[str, Words] = {
    # how otto got in, and who it became
    "ssh-connect": "`ssh` login as `{account}`",
    "ssh-refused": "`ssh` login as `{account}` refused",
    "line-login": "line login as `{account}`",
    "process-start": "local shell as `{as}`",
    "docker-exec": "`docker exec` on the parent as `{as}`",
    "docker-shell": "container shell as `{as}`",
    "prompt-answered": "gave {password}",
    "switched": "`su` to `{to}`",
    "switch-refused": "`su` to `{to}` refused ({why})",
    "elevated": "`{by}` to `{to}`",
    "sudo-refused": "`sudo` refused ({why})",
    # as whom the work ran
    "ran": "ran as `{as}`",
    "scp": "`scp` carried as `{as}`",
    "sftp-put": "`sftp` carried as `{as}`",
    "sftp-get": "`sftp` carried as `{as}`",
    "shell-put-chunk": "`shell` carried as `{as}`",
    "shell-get-chunk": "`shell` carried as `{as}`",
    "ftp": lambda s: f"`ftp` carried as `{s.get('as') or s.get('account')}`",
    "nc-connect": "`nc` carried as `{as}`",
    "nc-sender-connect": lambda s: (
        f"`nc` carried as `{s['as']}`" if s.get("as") else "`nc` carried from the host"
    ),
    "program-started": "program as `{as}`",
    "device-fs-read": "device shell read",
    "device-fs-write": "device shell write",
    "device-fs-rm": "device shell remove",
    "device-fs-trunc": "device shell truncate",
    # carriage and bookkeeping: not a means, said by the steps above
    "channel-open": None,
    "channel-close": None,
    "channel-exit": None,
    "channel-write-refused": None,
    "environment": None,
    "handshake": None,
    "resync": None,
    "userland-probed": None,
    "opened-with": None,
    "prompt": None,
    "returned": None,
    "line-connect": None,
    "line-login-prompt": None,
    "line-logout": None,
    "line-close": None,
    "ssh-close": None,
    "sftp-open": None,
    "sftp-close": None,
    "ftp-connect": None,
    "ftp-data": None,
    "ftp-close": None,
    "nc-serve": None,
    "nc-closed": None,
    "program-command": None,
    "program-quit": None,
    "process-eof": None,
    "process-signal": None,
    "process-write-refused": None,
    "terminal-said": None,
    "terminal-shown": None,
    "terminal-typed": None,
    "terminal-end-of-input": None,
    "terminal-restored": None,
    "typed": None,
}
"""Each step kind the record holds: its words in a cell, or ``None`` for a step that is not
a means (a channel opening, a probe, the terminal's traffic). A template reads the step's
fields, and ``{password}`` the words :func:`password_words` gives its credential."""

COMMAND_STEPS: frozenset[str] = frozenset({"ran", "program-started"})
"""The steps that run a command or a program: with ``_guarantee.CARRIAGE_STEPS`` (the steps
that carry a payload), the steps that are the work itself."""

WORK_STEPS: frozenset[str] = CARRIAGE_STEPS | COMMAND_STEPS
"""The steps that are the work itself. A completed call with none of them says so."""

OUTCOME_WORDS: dict[str, str] = {
    "completed": "completed",
    "failed": "failed",
    "failed-after-attempt": "failed after an attempt",
    "refused": "refused",
    "no-such-option": "no such option",
    "declined": "declined",
    "setup-declined": "the setup declined",
}
"""Each outcome the record holds, in words."""

ENDED_BEFORE_WORK: frozenset[str] = frozenset(
    {"refused", "declined", "setup-declined", "no-such-option", "failed-after-attempt", "failed"}
)
"""The outcomes a call may reach with no work done: a refusal, a decline, no such option, a
failure the world answered first, or a failed result returned before the work (``sudo``
refusing the user). Only a completed call must show its work."""

NO_WORK = "no work step shown"
"""What a cell says of a completed call whose steps hold none of :data:`WORK_STEPS`."""

NOT_RUN_WORDS: dict[str, str] = {
    NOT_MODELLED: "backend not simulated",
    NOT_ITS_BACKEND: "not its backend",
    NOT_SIMULATED: "not simulated yet",
    KINDS_NOT_DECLARED: "no such user here",
    KIND_NOT_DECLARED: "needs a user this setup lacks",
    EXPECTS_ALONE: "changes nothing alone",
}
"""Each reason a record gives for a call it lacks, as a cell says it."""

NOT_OFFERED = "not offered"
"""A transfer the host does not offer, which the record therefore never lists."""
NOT_MADE = "not tried"
"""A call the runs did not try with that user (``sudo`` on ``login``)."""
AS_RUN = "as `exec`"
"""A cell identical, word for word, to the same user's ``run`` cell on the same scenario."""
SOURCE_WORDS: dict[str, str] = {
    "credential": "`{owner}`'s declared password",
    "world": "`{owner}`'s own password, which no credential holds",
    "call": "the password handed to the call",
    "unnamed": "a password otto was never handed",
}
"""Where a password came from (``_generate.PASSWORD_SOURCES``), in words; ``{owner}`` is the
account whose it is."""

PROMPT_MEANS: dict[str, str | None] = {
    "switched": "su",
    "switch-refused": "su",
    "elevated": None,
    "sudo-refused": "sudo",
}
"""The steps that say which means a password prompt was for: the switch or elevation that
follows the answer on the same channel; ``None``: the step's ``by`` says."""

ENDS_SHORT: dict[str, str] = {
    "same result": "ends the same once fixed",
    "different result": "a different result once fixed",
    "works": "works once fixed",
    "refused": "refused once fixed",
    "fails at the login": "fails at the login once fixed",
    "fails at the write": "fails at the write once fixed",
}
"""Each ending of ``_guarantee.ENDS``, short enough for a table cell; the breaks list uses
``ENDS``' own phrase."""

REFUSED_WORD = "refused"
"""A refused call that also breaks the promise: the break says what changes, not its class."""

SHELL_AS = "interactive shell as"
WRITTEN_AS = "file written as"
SECOND_LOGIN = "second login"
"""Legend keys for a cell's closing words, and for a cell that logs in twice."""

LOGIN_STEPS: frozenset[str] = frozenset({"ssh-connect", "line-login"})
"""The steps that log in to the host: two in one cell mean the call opened its own login."""

REFUSED_BY_HOST = "which the host refuses"
"""Said of a password whose ``accepts`` for the prompt's means is false."""

CLASS_WORDS: dict[str, str] = {
    _classify.CANNOT: "refused: cannot be done on this host",
    _classify.RULED: "refused by design",
    _classify.NOT_BUILT: "refused: not built yet",
    _classify.UNCLASSIFIED: "refused: undecided whether this stays",
}
"""Each class of refusal, as a cell and its heading say it."""

TODAY = "today"
"""Said after a broken call's outcome: that is how it ends now, not how it should."""

AS_TODAY = "same result"
"""The ending of ``_guarantee.ENDS`` whose result does not change once the break is fixed."""

FAILS = "fails"
"""A summary verdict of a call that failed, before the step it failed at."""

USER_SYMBOL = "<user>"
LOGIN_SYMBOL = "<login>"
SESSION_SYMBOL = "<session>"
"""What a refusal's message says in place of an account or a session name the record states."""

AWAITS_MARKER = "ending_awaits_ruling"
"""The ``Break`` attribute that marks a row run whose ending awaits the maintainer's ruling;
read with a default, so a reading without it marks none."""

AWAITS = "awaits a ruling"
"""A row run's ending, for the pages, while it awaits a ruling: its cell names no ending."""


PREDICTION = [
    "How a call ends *once fixed* is a prediction: what the design says the call will do",
    "after the fix, read from the design by rule, not something the runs observed. Follow",
    "it on the break's issue. Where the ending awaits a ruling, a cell says *breaks Bn*",
    "with no ending.",
]
"""Said once on ``users.md`` and once on the breaks page: what an ending is."""


def ending_words(end: str) -> str:
    """Say how a call ends once fixed (``_guarantee.ENDS``'s phrase), or that it awaits a ruling."""
    return "how it ends once fixed awaits a ruling" if end == AWAITS else _guarantee.ENDS[end]


ROUTE = "by a route that will change"
"""A summary verdict whose every break ends as today: the result is right, the way is not."""

FAMILY_WORDS: dict[tuple[str, str | None], str] = {
    ("unix", "ssh"): "A unix host over ssh",
    ("unix", "telnet"): "A unix host over telnet",
    ("unix", "console"): "A unix host on a console",
    ("local", None): "The local host",
    ("embedded", "telnet"): "An embedded device over telnet",
    ("container", None): "A container",
}
"""Each kind of host (family and term) the record holds, as its page's title."""

ELEVATION_WORDS: dict[str, str] = {
    "sudo": "`sudo` (asks for a password)",
    "sudo-no-password": "`sudo` (does not ask)",
    "su": "`su`",
}
"""Each means of elevation a scenario states, in words."""

SCENARIO_NOTES: dict[str, str] = {
    "unix-ssh-setup-hook": "a session setup hook",
    "unix-ssh-custom-proxy": "a login proxy of its own (`sudo -i`)",
    "unix-ssh-transfer-credential-first": "an `ftp` credential declared first",
    "unix-ssh-sudo-asks-shell": "`sudo`'s shell form declared",
    "unix-ssh-sudo-asks-validate": "only `sudo -v` admitted, and declared",
    "unix-ssh-sudo-asks-probed": "only `sudo -v` admitted, found by the probe",
    "container-on-unix-ssh": "its parent is a unix host over `ssh`",
    "container-on-local": "its parent is the local host",
}
"""What sets a setup apart that its record does not state (a hook, a proxy, `sudo`'s form,
a container's parent). Everything else a setup is called is read from its facts."""

NAMED_WORDS: dict[str, str] = {
    "call": "{user}, named on the call",
    "none": "no user named",
    "declared": "no user named; the service declares {user}",
}
"""A user who holds no credentials (a container's), by how the call named them: the row's
``for.named``, with ``{user}`` its ``for.user``, code-formatted."""

DECLARED_BY_SERVICE = "; the service declares them"
"""Said of a user named on the call whom the setup's service also declares."""

LEFT_OUT: tuple[str, ...] = (
    "a user the host does not have (the call fails after the attempt)",
    "other shell dialects than the default",
    "the local host off POSIX",
    "a console host with no login",
    "one login with two passwords for two protocols",
    "a host reached through a hop (it changes the connection, not who the work is done as)",
    "a built-in `su` with its parameters changed (`login_shell`, the prompt policy)",
    "a `sudo` that remembers an earlier password",
    "conditions on a container's parent beyond its kind",
    "`put` and `get` on the local host and on a container (no transfer there has a stand-in)",
    (
        "`sudo` asking again after a wrong password: the stand-in ends `sudo` at the first wrong"
        " answer, where real `sudo` asks up to three times"
    ),
    "the relay program the local host starts for a terminal session",
    "the terminal leg of `login`",
    "`login`'s keyboard reader, which a pipe stands in for",
    "whatever the shell model does not implement, where it faults rather than guesses",
)
"""What the record leaves out, in the design's own words: a test holds each item to the
design's two lists of what the page must say is left out."""

# -- the tables' shape ----------------------------------------------------------------------

SESSION_SWITCH = "on a named session"
"""The column of a named session (``open_session``): with a user, its ``switch_user()``; with
none, a ``run`` on it."""

CLI = "CLI"
PYTHON = "Python"

VERB_ORDER: tuple[tuple[str, str, str], ...] = (
    ("exec", "`exec`", CLI),
    ("put", "`put`", CLI),
    ("get", "`get`", CLI),
    ("login", "`login`", CLI),
    ("run", "`run`", PYTHON),
    ("handle", SESSION_SWITCH, PYTHON),
    ("app_shell:host", "`AppShell`", PYTHON),
    ("app_shell:handle", "`AppShell` on a named session", PYTHON),
)
"""Every table's order of calls, the command line's first: (column key, or a transfer's verb;
words; whose it is). The summary and the host pages both read it."""

SIDE: dict[str, str] = {key: side for key, _, side in VERB_ORDER}

COLUMNS: tuple[tuple[str, str], ...] = tuple(
    (key, words) for key, words, _ in VERB_ORDER if key not in ("put", "get")
)
"""A host page's command columns, in :data:`VERB_ORDER`: (column key, words)."""

SUMMARY_VERBS: tuple[tuple[str, str], ...] = tuple(
    (key, f"{words} ({side})") for key, words, side in VERB_ORDER if key != "app_shell:handle"
)
"""The summary's columns, in :data:`VERB_ORDER`: (the column key, or the verb of a
transfer's columns, words)."""

REF_COLUMN = "exec"
"""The command line's call: a Python row the same, word for word, says :data:`AS_RUN`."""

SHOWN: dict[frozenset[str], str] = {
    frozenset({"baseline"}): "no user named",
    frozenset({"user"}): "",
    frozenset({"switch_user"}): "",
    frozenset({"sudo"}): "`sudo`",
    frozenset({"sudo", "user"}): "with `sudo`",
}
"""The ``varied`` options a cell is shown for (besides ``as_user:<kind>``), with the words
its row adds to its user's."""

AS_USER_PREFIX = "as_user:"
"""A ``varied`` option naming the enclosing ``as_user()`` block's kind of user."""

NOT_SHOWN: frozenset[str] = frozenset(
    {
        "AppShell.user",
        "as_user",
        "concurrent",
        "declared user",
        "default_dest_dir",
        "exit",
        "expects",
        "history",
        "mode",
        "onto-other",
        "outside mount",
        "password",
        "recursive",
        "relative path",
        "terminal",
    }
)
"""The ``varied`` options that are read for the breaks and refusals but have no cell: a
call with any of them varies something besides its user."""

# -- words ---------------------------------------------------------------------------------


def _fill(words: Words, step: dict[str, Any]) -> str | None:
    if words is None or (isinstance(words, str) and "{" not in words):
        return words
    if isinstance(words, str):
        return words.format_map(step)
    return words(step)


def password_words(name: str, passwords: dict[str, Any], means: str | None = None) -> str:
    """Say whose a named password is and where it came from.

    Read from the scenario's ``passwords`` table, never the name: and that the host refuses
    it, where its ``accepts`` for *means* is false.
    """
    fact = passwords[name]
    owner = fact.get("owner")
    source = fact["source"]
    words = SOURCE_WORDS[source].format(owner=owner)
    if source == "call" and owner:
        words += f", `{owner}`'s"
    if fact.get("scope"):
        words += " for " + " and ".join(f"`{p}`" for p in fact["scope"])
    if means is not None and fact.get("accepts", {}).get(means) is False:
        words += f", {REFUSED_BY_HOST}"
    return words


def _prompt_means(steps: list[dict[str, Any]], at: int) -> str | None:
    """Return the means the password answered at *at* was for.

    The next switch or elevation on its channel says it.
    """
    channel = steps[at].get("channel")
    for step in steps[at + 1 :]:
        if step.get("channel") == channel and step["step"] in PROMPT_MEANS:
            return PROMPT_MEANS[step["step"]] or step["by"]
    return None


def means_of(
    steps: list[dict[str, Any]],
    passwords: dict[str, Any] | None = None,
    *,
    skip: frozenset[str] = frozenset(),
) -> list[str]:
    """Return the means of one run, in order, each said once (steps in *skip* left out)."""
    said: dict[str, None] = {}
    for at, step in enumerate(steps):
        if step["step"] in skip:
            continue
        fields = step
        if step["step"] == "prompt-answered":
            words = password_words(step["credential"], passwords or {}, _prompt_means(steps, at))
            fields = {**step, "password": words}
        words = _fill(STEP_WORDS[step["step"]], fields)
        if words is not None:
            said.setdefault(words, None)
    return list(said)


FAILED_AT: dict[str, str | None] = {
    "ssh-refused": None,
    "switch-refused": None,
    "sudo-refused": None,
    "prompt": "a password prompt otto had no password for",
}
"""The steps a failed call can stop at, latest first: its words in the summary, or ``None``
for the words :data:`STEP_WORDS` gives it."""


def failed_at(steps: list[dict[str, Any]]) -> str | None:
    """Say the step a failed run stopped at: the last of :data:`FAILED_AT` its steps hold."""
    for step in reversed(steps):
        if step["step"] in FAILED_AT:
            return FAILED_AT[step["step"]] or _fill(STEP_WORDS[step["step"]], step)
    return None


def did_work(steps: list[dict[str, Any]]) -> bool:
    """Say whether a run's steps hold any of :data:`WORK_STEPS`."""
    return any(step["step"] in WORK_STEPS for step in steps)


def done_as(outcome: dict[str, Any]) -> str | None:
    """Return the one account a completed outcome shows the work done as, if it shows one.

    A command's checked ``ran_as`` and a put file's checked ``owner``; ``None`` when the
    outcome shows none, or more than one.
    """
    seen = {c["ran_as"] for c in outcome.get("commands", []) if c.get("ran_as")}
    seen |= {f["owner"] for f in outcome.get("files", []) if f.get("owner")}
    return next(iter(seen)) if len(seen) == 1 else None


DONE_VERBS: dict[str, str] = {
    "put": "written as",
    "login": "shell as",
    "run": "ran as",
    "exec": "ran as",
    "handle": "ran as",
    "app_shell": "ran as",
}
"""What a completed call's checked account is, per verb: whom a command ran as, a put's file
was written as, or the interactive shell was. A get's outcome names no reader."""

GET_DONE = ("fetched", "who read it is not shown")
"""A completed get: the runs check the bytes fetched, not whom the source was read as."""

UNSHOWN = ("completed", "whose it was is not shown")
"""A completed call whose result names no account."""

CANNOT_TELL = "the runs cannot tell"

UNDECIDED_WORDS: dict[str, str] = {_guarantee.AWAITING_A_RULING: ""}
"""An undecided cell's reason (``Undecided.reason``) in words; any other reason, and an open
cell, read :data:`CANNOT_TELL`."""

ROOT_WORDS: dict[bool, str] = {False: "the login cannot become root"}
"""What a setup's ``reaches_root.can`` says that its other facts do not."""
"""A cell the reading left open or undecided."""


def done_words(verb: str, who: str | None, account: str | None) -> tuple[str, str | None]:
    """Say a completed call's verdict and what it leaves unshown, as far as its outcome shows."""
    if verb == "get":
        return GET_DONE
    if who is None:
        return UNSHOWN
    return f"{DONE_VERBS[verb]} " + ("that user" if who == account else f"`{who}`"), None


def otto_says(outcome: dict[str, Any]) -> str | None:
    """Return the first sentence of the error otto raised, as code, or ``None``."""
    message = outcome.get("error", {}).get("message")
    if not message:
        return None
    first = message.split(". ", 1)[0].rstrip(".")
    fence = "``" if "`" in first else "`"
    pad = " " if fence == "``" else ""
    return f"otto says {fence}{pad}{first}{pad}{fence}"


def _escape(text: str) -> str:
    return text.replace("|", "\\|")


def _row_key(row: dict[str, Any]) -> str:
    return row["id"] if row.get("backend") is None else f"{row['id']}@{row['backend']}"


def options_of(row: dict[str, Any]) -> list[str]:
    """Return a row's options (``_guarantee.options_of``), ``as_user:<kind>`` cut to its prefix."""
    return sorted(
        AS_USER_PREFIX if t.startswith(AS_USER_PREFIX) else t for t in _guarantee.options_of(row)
    )


def _column_of(row: dict[str, Any]) -> str:
    verb = row["verb"]
    if verb == "app_shell":
        return "app_shell:handle" if on_handle(row) else "app_shell:host"
    if verb in ("put", "get"):
        return f"{verb}:{row['backend']}"
    return verb


def _column_words(column: str, *, block: bool = False) -> str:
    """Say a column, with whose it is (CLI or Python) unless the call is inside a block."""
    if column.startswith(("put:", "get:")):
        verb, backend = column.split(":", 1)
        words, side = f"`{verb}` over {backend}", SIDE[verb]
    else:
        words, side = dict(COLUMNS)[column], SIDE[column]
    return words if block else f"{words} ({side})"


def _accounts(names: list[str]) -> str:
    return " then ".join(f"`{a}`" for a in names)


def _protocol(scenario: dict[str, Any]) -> str:
    """Return the protocol a setup's own login is made over: its term, or the local host's."""
    return scenario.get("term") or scenario["family"]


def for_words(work: dict[str, Any]) -> str:
    """Say who a call was for and how it named them, from its row's ``for``."""
    return NAMED_WORDS[work["named"]].format(user=f"`{work['user']}`")


def kind_words(kind: dict[str, Any], term: str | None, work: dict[str, Any] | None = None) -> str:
    """Say a kind of user in words.

    From what the record states of its credentials, or for a user with none, from the
    ``for`` of a call made for them (*work*).
    """
    account = kind.get("account")
    if "creds" not in kind:
        if work is None:
            return f"`{account}`" if account else NAMED_WORDS["none"]
        said = for_words(work)
        if kind.get("variant") == "declared" and work["named"] == "call":
            said += DECLARED_BY_SERVICE
        return said
    if kind.get("login"):
        words = "the host's login"
        if kind.get("via"):
            words += ", reached through " + _accounts(kind["via"])
    elif kind.get("via"):
        words = "reached through " + _accounts(kind["via"])
    elif term in kind["creds"]:
        words = "a credential of their own"
    elif kind["creds"]:
        words = "a credential for " + ", ".join(f"`{c}`" for c in kind["creds"]) + " only"
    else:
        words = "no credential"
    accepts = kind.get("accepts", {})
    refused = [p for p, ok in sorted(accepts.items()) if not ok]
    if refused:
        words += ", which the host refuses for " + " and ".join(f"`{p}`" for p in refused)
        taken = [p for p, ok in sorted(accepts.items()) if ok]
        if taken:
            words += " and takes for " + " and ".join(f"`{p}`" for p in taken)
    return f"`{account}`, {words}"


def scenario_words(record: dict[str, Any], *, note: bool = True) -> str:
    """Say what a setup is, from the facts its record states and its note, if any."""
    scenario = record["scenario"]
    said = []
    if scenario.get("users") is False:
        said.append("no accounts")
    for kind in scenario["kinds"]:
        if kind.get("login"):
            login = f"login `{kind['account']}`"
            if kind.get("via"):
                login += " through " + _accounts(kind["via"])
            said.append(login)
            if kind.get("accepts", {}).get("su") is False:
                said.append("`su` refuses the login's credential")
    if "elevation" in scenario:
        means = [ELEVATION_WORDS[m] for m in scenario["elevation"]]
        said.append("has " + " and ".join(means) if means else "has neither `sudo` nor `su`")
    reach = scenario.get("reaches_root")
    if reach is not None and reach["can"] in ROOT_WORDS:
        said.append(ROOT_WORDS[reach["can"]])
    if note and scenario["id"] in SCENARIO_NOTES:
        said.append(SCENARIO_NOTES[scenario["id"]])
    return "; ".join(said) if said else "nothing further stated"


def _host_kind(record: dict[str, Any]) -> tuple[str, str | None]:
    scenario = record["scenario"]
    return (scenario["family"], scenario.get("term"))


def host_slug(host: tuple[str, str | None]) -> str:
    """Return the file stem of a kind of host's page: its family, then its term."""
    return "-".join(part for part in host if part)


# -- placing a call ----------------------------------------------------------------------------

NONE_SECTION = "none"
SUDO_SECTION = "sudo"
ROOT_SWITCH_SECTION = "root-switch"
DECLARED_SECTION = "declared-default"

SECTION_WORDS: dict[str, str] = {
    NONE_SECTION: "No user named",
    SUDO_SECTION: "`sudo`, no user named",
    ROOT_SWITCH_SECTION: "`switch_user()` with no user (root)",
    DECLARED_SECTION: "No user named; the service declares {user}",
}
"""The sections that are not a kind of user, as their headings say them."""


def place(row: dict[str, Any], kinds: list[dict[str, Any]]) -> tuple[str, str] | None:
    """Return a call's section and the words its row adds, or ``None`` for no cell.

    A section is a kind of user, or one of :data:`SECTION_WORDS`. Who the work is for and
    how the user was named are the row's ``for``; its options say whether anything else varies.
    """
    work = row["for"]
    options = [t for t in options_of(row) if t not in (ON_A_HANDLE, AS_USER_PREFIX)]
    kind = row.get("kind")
    if work["block"] is not None and work["named"] == "none":
        mine = [k["kind"] for k in kinds if k.get("account") == work["block"]]
        if options or len(mine) != 1:
            return None
        with_password = work["supplied"] == "as-user-block"
        return mine[0], "inside `as_user()`" + (", with a password" if with_password else "")
    if work["named"] == "declared":
        return (DECLARED_SECTION, "") if options == ["declared user"] else None
    shown = frozenset(options or ["baseline"])
    if shown not in SHOWN:
        return None
    if shown == {"baseline"}:
        return NONE_SECTION, ""
    if shown == {"sudo"}:
        return SUDO_SECTION, ""
    if kind is None:
        return (ROOT_SWITCH_SECTION, "") if shown == {"switch_user"} else None
    return kind, SHOWN[shown]


Placed = dict[tuple[str, str], dict[str, dict[str, Any]]]


def _placed(record: dict[str, Any]) -> tuple[Placed, int]:
    """Each (section, row words)'s calls by column, and the count of calls with no cell.

    The first call the record makes for a row and column is its cell; a later one (the same
    call made again) is read only for the breaks and refusals.
    """
    kinds = record["scenario"]["kinds"]
    placed: Placed = {}
    unplaced = 0
    for row in record["calls"]:
        where = place(row, kinds)
        mine = placed.setdefault(where, {}) if where is not None else None
        if mine is None or _column_of(row) in mine:
            unplaced += 1
            continue
        mine[_column_of(row)] = row
    return placed, unplaced


# -- the readings ----------------------------------------------------------------------------


def _anchor(prefix: str, index: int) -> str:
    return f"users-{prefix}-{index}"


class _Reading:
    """Everything the pages say, read once from the records."""

    def __init__(self, records: dict[str, dict[str, Any]]) -> None:
        self.records = records
        bases = {sid for sid, s in scenarios().items() if s.base is None}
        self.entries = sorted(_classify.TABLE, key=lambda e: _classify.CLASSES.index(e.cls))
        """The classification table in the page's order: by class, then as the table lists."""
        self.refusal: dict[tuple[str, str, str], _classify.Entry] = {}
        self.refused_calls: dict[int, set[tuple[str, str]]] = {}
        for sid, record in records.items():
            family = record["scenario"]["family"]
            for refusal in _classify.refusals_of(record, family):
                entry = _classify.entry_for(refusal, _classify.TABLE)
                self.refusal[(sid, refusal.row, refusal.run)] = entry
                index = self.entries.index(entry)
                self.refused_calls.setdefault(index, set()).add((sid, refusal.row))
        self.names = _stand_in_names(records)
        """The names the record states (accounts, session names), which a message symbolises."""
        self.groups: dict[tuple[str, str], list[int]] = {}
        """The refusals by class and symbolised message: the indices of their entries."""
        for index, entry in enumerate(self.entries):
            first = sorted(self.refused_calls.get(index, set()))
            names = _names_of(records[first[0][0]]) if first else self.names
            key = (entry.cls, symbolised(entry.message, names))
            self.groups.setdefault(key, []).append(index)
        self.group_of = {i: n for n, ids in enumerate(self.groups.values(), 1) for i in ids}
        """Each entry's group number: its refusal's number on the page."""
        self.kinds = list(_guarantee.BREAKS)
        self.breaks: dict[tuple[str, str, str], list[str]] = {}
        self.broken: dict[str, set[tuple[str, str]]] = {}
        self.ends: dict[tuple[str, str, str, str], str] = {}
        """How each broken row run ends once fixed, by (scenario, row, run, kind)."""
        self.undecided: dict[tuple[str, str, str], str] = {}
        self.used: set[str] = set()
        """The legend's keys the pages use: each phrase a cell holds, recorded as it is said."""
        self.issues: dict[str, dict[int, set[tuple[str, str]]]] = {}
        """Each kind of break's issues, as its row runs name them, with their calls."""
        for sid, record in records.items():
            reading = _guarantee.reading_of(record, record["steps"])
            for other in [*reading.open, *reading.undecided]:
                reason = getattr(other, "reason", "")
                self.undecided[(sid, other.row, other.run)] = next(
                    (w for k, w in UNDECIDED_WORDS.items() if reason.startswith(k)), CANNOT_TELL
                )
            for brk in reading.breaks:
                kinds = self.breaks.setdefault((sid, brk.row, brk.run), [])
                if brk.kind not in kinds:
                    kinds.append(brk.kind)
                self.broken.setdefault(brk.kind, set()).add((sid, brk.row))
                self.ends[(sid, brk.row, brk.run, brk.kind)] = (
                    AWAITS if getattr(brk, AWAITS_MARKER, False) else _guarantee.ends_of(brk)
                )
                if brk.issue is not None:
                    by = self.issues.setdefault(brk.kind, {})
                    by.setdefault(brk.issue, set()).add((sid, brk.row))
        self.placed = {sid: _placed(record) for sid, record in records.items()}
        self.by_host: dict[tuple[str, str | None], list[str]] = {}
        for sid, record in records.items():
            self.by_host.setdefault(_host_kind(record), []).append(sid)
        self.plain = {
            host: next((s for s in sids if s in bases), sids[0])
            for host, sids in self.by_host.items()
        }
        """Each kind of host's plain scenario: the first that varies no other."""

    def work(self, sid: str, section: str) -> dict[str, Any] | None:
        """Return the ``for`` of a call placed in *section* on *sid*: whom its calls were for."""
        for (where, _), mine in self.placed[sid][0].items():
            if where == section and mine:
                return next(iter(mine.values()))["for"]
        return None

    def accounts(self, sid: str) -> frozenset[str]:
        kinds = self.records[sid]["scenario"]["kinds"]
        return frozenset(k["account"] for k in kinds if k.get("account"))

    def steps(self, sid: str, row: dict[str, Any]) -> list[dict[str, Any]]:
        record = self.records[sid]
        ids = record["sequences"].get(row["live"].get("outside"), [])
        return [record["steps"][s] for s in ids]

    def outcome(self, sid: str, row: dict[str, Any]) -> dict[str, Any]:
        return self.records[sid]["outcomes"][row["live"]["outcome"]]

    def endings(self, sid: str, row: dict[str, Any]) -> dict[str, str]:
        """Each break the call's live run shows, with how it ends once fixed."""
        key = (sid, _row_key(row), "live")
        return {k: self.ends[(*key, k)] for k in self.breaks.get(key, [])}

    def break_marks(self, sid: str, row: dict[str, Any], *, ending: bool = True) -> str:
        return ", ".join(
            f"{{ref}}`B{self.kinds.index(k) + 1} <{_anchor('break', self.kinds.index(k) + 1)}>`"
            + (f" ({ENDS_SHORT[end]})" if ending and end != AWAITS else "")
            for k, end in self.endings(sid, row).items()
        )

    def refusal_link(self, sid: str, row: dict[str, Any], *, broken: bool = False) -> str:
        """Link a refused call to its message.

        By its class, or plainly *refused* when the call also breaks the promise (its class
        is then the break's to say).
        """
        entry = self.refusal[(sid, _row_key(row), "live")]
        number = self.group_of[self.entries.index(entry)]
        words = REFUSED_WORD if broken else CLASS_WORDS[entry.cls]
        self.used.add(words)
        return f"{{ref}}`{words} <{_anchor('refusal', number)}>`"

    def cell(self, sid: str, row: dict[str, Any]) -> str:
        """One call's live run in words: its outcome, its means, and the breaks it shows."""
        outcome = self.outcome(sid, row)
        kind = outcome["outcome"]
        steps = self.steps(sid, row)
        login = row["verb"] == "login"
        passwords = self.records[sid]["scenario"].get("passwords", {})
        said = means_of(steps, passwords, skip=COMMAND_STEPS if login else frozenset())
        who = done_as(outcome)
        if login and who is not None:
            said.append(f"interactive shell as `{who}`")
            self.used.add(SHELL_AS)
        if row["verb"] == "put" and who is not None:
            said.append(f"file written as `{who}`")
            self.used.add(WRITTEN_AS)
        shown = {st["step"] for st in steps if STEP_WORDS[st["step"]] is not None}
        if login:
            shown -= COMMAND_STEPS
        self.used |= {f"step:{k}" for k in shown}
        if sum(st["step"] in LOGIN_STEPS for st in steps) > 1:
            self.used.add(SECOND_LOGIN)
        self.used |= {
            f"source:{passwords[st['credential']]['source']}"
            for st in steps
            if st["step"] == "prompt-answered"
        }
        if any(REFUSED_BY_HOST in words for words in said):
            self.used.add(REFUSED_BY_HOST)
        marks = self.break_marks(sid, row)
        if kind == REFUSED:
            head = self.refusal_link(sid, row, broken=bool(marks))
        else:
            head = OUTCOME_WORDS[kind]
            self.used.add(f"outcome:{kind}")
        if marks:
            head += f" {TODAY}"
            self.used.add(TODAY)
        text = head + (": " + " → ".join(said) if said else "")
        if kind not in ENDED_BEFORE_WORK and not did_work(steps) and not login:
            text += f"; {NO_WORK}"
            self.used.add(NO_WORK)
        if marks:
            text += f"; breaks {marks}"
        return _escape(text)

    def verdict(
        self, sid: str, row: dict[str, Any] | None, account: str | None, missing: str
    ) -> str:
        """Say as whom the call's work was done, or how it ended, and its breaks."""
        if row is None:
            return missing
        outcome = self.outcome(sid, row)
        kind = outcome["outcome"]
        ends = set(self.endings(sid, row).values())
        changes = bool(ends) and ends != {AS_TODAY}
        detail = None
        if kind == REFUSED:
            said = self.refusal_link(sid, row, broken=changes)
        elif kind == "completed":
            said, detail = done_words(row["verb"], done_as(outcome), account)
            self.used.add(said if detail else said.split(" `", 1)[0].removesuffix(" that user"))
        elif kind in ("failed", "failed-after-attempt"):
            said = FAILS
            self.used.add(FAILS)
            detail = (
                "; ".join(d for d in (failed_at(self.steps(sid, row)), otto_says(outcome)) if d)
                or None
            )
        else:
            said = OUTCOME_WORDS[kind]
            self.used.add(f"outcome:{kind}")
        if changes:
            said += f" {TODAY}"
            self.used.add(TODAY)
        if ends == {AS_TODAY}:
            route = f"{ROUTE}: {self.break_marks(sid, row, ending=False)}"
            detail = f"{detail}; {route}" if detail else route
            self.used.add(ROUTE)
        if detail:
            said += f" ({detail})"
        if ends and ends != {AS_TODAY}:
            said += f"; breaks {self.break_marks(sid, row)}"
        elif self.undecided.get((sid, _row_key(row), "live")):
            why = self.undecided[(sid, _row_key(row), "live")]
            said += f"; {why}"
            self.used.add(why)
        return _escape(said)


def _names_of(record: dict[str, Any]) -> dict[str, str]:
    """Return the names one setup's record states, each with its symbol.

    Its login, its other accounts and password owners, and session names.
    """
    scenario = record["scenario"]
    names = {}
    for fact in scenario.get("passwords", {}).values():
        if fact.get("owner"):
            names[fact["owner"]] = USER_SYMBOL
    for kind in scenario["kinds"]:
        if kind.get("account"):
            names[kind["account"]] = USER_SYMBOL
    for kind in scenario["kinds"]:
        if kind.get("login") and kind.get("account"):
            names[kind["account"]] = LOGIN_SYMBOL
    for step in record["steps"].values():
        if step.get("note") == "opened" and step.get("name"):
            names[step["name"]] = SESSION_SYMBOL
    return names


def _stand_in_names(records: dict[str, dict[str, Any]]) -> dict[str, str]:
    """Return every name the records state, each with a symbol (any setup's)."""
    names: dict[str, str] = {}
    for record in records.values():
        names.update(_names_of(record))
    return names


def symbolised(message: str, names: dict[str, str]) -> str:
    """*message* with each quoted name the record states replaced by its symbol."""
    return re.sub(r"'([^']+)'", lambda m: f"'{names[m[1]]}'" if m[1] in names else m[0], message)


def _line(cells: list[str]) -> str:
    return "| " + " | ".join(cells) + " |"


def _mark(sid: str, sids: list[str]) -> str:
    """Return a scenario's short mark on its kind of host's page: ``S1``, ``S2``..."""
    return f"S{sids.index(sid) + 1}"


def _where(where: list[str], sids: list[str]) -> str:
    """Say the scenarios a row holds for in the fewest marks."""
    if len(sids) == 1:
        return "the setup"
    if where == sids:
        return "every setup"
    rest = [s for s in sids if s not in where]
    if len(rest) < len(where):
        return "all but " + ", ".join(_mark(s, sids) for s in rest)
    return ", ".join(_mark(s, sids) for s in where)


def _not_run_cell(record: dict[str, Any], column: str) -> str:
    """Say why a transfer has no call on the scenario, from the record's ``not_run``."""
    verb, backend = column.split(":", 1)
    for reason, ids in sorted(not_run_of(record).items()):
        if any(i.startswith(f"{verb}") and i.endswith(f"@{backend}") for i in ids):
            return NOT_RUN_WORDS[reason]
    return NOT_OFFERED


def _verb_not_run(record: dict[str, Any], verb: str) -> str | None:
    """Say why the record has no call of *verb* at all on the setup, from its ``not_run``."""
    for reason, ids in sorted(not_run_of(record).items()):
        if reason != KINDS_NOT_DECLARED and verb in ids:
            return NOT_RUN_WORDS[reason]
    return None


def _missing(record: dict[str, Any], column: str) -> str:
    """Say why a row has no call in *column*: a verb or backend not run, or a call not made."""
    whole = _verb_not_run(record, column.split(":", 1)[0])
    if whole is not None:
        return whole
    if (
        column.startswith(("put:", "get:"))
        and column.split(":", 1)[1] not in record["scenario"]["backends"]
    ):
        return _not_run_cell(record, column)
    return NOT_MADE


def _transfer_columns(reading: _Reading, sids: list[str]) -> list[str]:
    backends: dict[str, None] = {}
    for sid in sids:
        record = reading.records[sid]
        backends.update(dict.fromkeys(record["scenario"]["backends"]))
        for ids in not_run_of(record).values():
            backends.update(dict.fromkeys(i.split("@", 1)[1] for i in ids if "@" in i))
    return [f"{verb}:{b}" for verb in ("put", "get") for b in backends]


GENERATED = [
    "<!-- GENERATED FILE -- do not edit by hand.",
    "     scripts/render_identity_page.py renders this from the identity record in",
    "     tests/unit/host_record/record/. Run",
    "     `uv run python -m scripts.render_identity_page` to regenerate it;",
    "     tests/unit/docs/test_identity_page.py fails when it is stale. -->",
    "",
]


def _sections(reading: _Reading, sids: list[str]) -> list[str]:
    """Return the host's section keys in page order: no user, each kind, then the rest."""
    order: dict[str, None] = {NONE_SECTION: None}
    for sid in sids:
        order.update(dict.fromkeys(k["kind"] for k in reading.records[sid]["scenario"]["kinds"]))
    order.update(dict.fromkeys((DECLARED_SECTION, SUDO_SECTION, ROOT_SWITCH_SECTION)))
    present = {s for sid in sids for s, _ in reading.placed[sid][0]}
    return [s for s in order if s in present]


def _section_words(reading: _Reading, sids: list[str], section: str) -> dict[str, str]:
    """Each scenario's words for a section's user: the heading takes the first."""
    said = {}
    for sid in sids:
        work = reading.work(sid, section)
        if section in SECTION_WORDS:
            user = f"`{work['user']}`" if work and work.get("user") else ""
            said[sid] = SECTION_WORDS[section].format(user=user)
            continue
        scenario = reading.records[sid]["scenario"]
        for kind in scenario["kinds"]:
            if kind["kind"] == section:
                said[sid] = kind_words(kind, _protocol(scenario), work)
    return said


def _section_table(
    reading: _Reading, sids: list[str], section: str, columns: list[str], only: str
) -> tuple[list[str], int]:
    """One table of a section: its calls with row words *only*, scenarios grouped."""
    grouped: dict[tuple[str, str, str], list[str]] = {}
    for sid in sids:
        record = reading.records[sid]
        placed, _ = reading.placed[sid]
        for (where, extra), mine in placed.items():
            if where != section or extra != only or not any(c in mine for c in columns):
                continue
            ref = reading.cell(sid, mine[REF_COLUMN]) if REF_COLUMN in mine else None
            for column in columns:
                if column in mine:
                    text = reading.cell(sid, mine[column])
                    if SIDE.get(column, CLI) == PYTHON and text == ref:
                        text = AS_RUN
                        reading.used.add(AS_RUN)
                else:
                    text = _missing(record, column)
                    if text == NOT_MADE:
                        continue
                    reading.used.add(text)
                label = _column_words(column, block=bool(only))
                grouped.setdefault((label, text, column), []).append(sid)
    order = {c: i for i, c in enumerate(columns)}
    rows = sorted(grouped.items(), key=lambda item: order[item[0][2]])
    lines = [_line(["Call", "Setups", "What otto did"]), _line(["---"] * 3)]
    lines += [_line([label, _where(where, sids), text]) for (label, text, _), where in rows]
    return lines, len(rows)


def _cli_sentence(reading: _Reading, host: tuple[str, str | None], section: str) -> str | None:
    """Say, for the command-line reader, what ``exec`` does for a section's user.

    On the plain setup, and what Python's ``run`` does: both from their cells. ``None``
    where the plain setup has no ``exec`` for the section.
    """
    sid = reading.plain[host]
    mine = reading.placed[sid][0].get((section, ""), {})
    if REF_COLUMN not in mine:
        return None
    work = mine[REF_COLUMN]["for"]
    named = f" --user {work['user']}" if work["named"] == "call" and work.get("user") else ""
    if section == SUDO_SECTION:
        named += " --sudo"
    kind = next(
        (k for k in reading.records[sid]["scenario"]["kinds"] if k["kind"] == section), None
    )
    account = kind.get("account") if kind else None
    said = f"On the command line, `exec{named}`: " + reading.verdict(
        sid, mine[REF_COLUMN], account, NOT_MADE
    )
    steps = means_of(
        reading.steps(sid, mine[REF_COLUMN]),
        reading.records[sid]["scenario"].get("passwords", {}),
    )
    if steps:
        said += "; its steps: " + _escape(" → ".join(steps))
    if "run" in mine:
        said += ". Python's `run`: " + reading.verdict(sid, mine["run"], account, NOT_MADE)
    return said + "."


def _host_page(reading: _Reading, host: tuple[str, str | None]) -> tuple[str, int]:
    """Render a kind of host's page (its scenario key and a section per user); count rows."""
    sids = reading.by_host[host]
    lines = [
        *GENERATED,
        f"# {TITLE}: {FAMILY_WORDS[host][0].lower()}{FAMILY_WORDS[host][1:]}",
        "",
        "*Reference.*",
        "",
        *STAND_INS_NOTE,
        "What otto did on this kind of host for each kind of user, and with no user named,",
        f"run against {STAND_INS}. How to read a",
        "cell and the promise are on {doc}`../users`; what each break and refusal is, on",
        "{doc}`breaks`.",
        "",
        "## Setups",
        "",
        "A setup is one way the runs configured this kind of host. S1 is the plain one,",
        "which most readers want.",
        "",
    ]
    if len(sids) > 1:
        lines += [
            "Each other setup varies one condition. A row says which it holds for: *every*",
            "setup, *all but* some, or the ones it names.",
            "",
        ]
    lines += _not_simulated(reading, sids)
    lines += [
        f"- {_mark(sid, sids)}: {scenario_words(reading.records[sid])} (`{sid}`)" for sid in sids
    ]
    lines.append("")
    total = 0
    transfer = _transfer_columns(reading, sids)
    for section in _sections(reading, sids):
        words = _section_words(reading, sids, section)
        heading = next(iter(words.values()))
        lines += [f"## {heading[0].upper()}{heading[1:]}", ""]
        lines += [
            f"On {_mark(sid, sids)} the user is {said}."
            for sid, said in words.items()
            if said != heading
        ]
        if any(said != heading for said in words.values()):
            lines.append("")
        cli = _cli_sentence(reading, host, section)
        if cli:
            lines += [cli, ""]
        extras = list(
            dict.fromkeys(e for sid in sids for (w, e) in reading.placed[sid][0] if w == section)
        )
        for title, columns in (("Commands", [c for c, _ in COLUMNS]), ("Transfers", transfer)):
            parts = []
            for extra in sorted(extras, key=lambda e: (e != "", e)):
                table, count = _section_table(reading, sids, section, columns, extra)
                if count:
                    parts += [f"#### {extra[0].upper()}{extra[1:]}", ""] if extra else []
                    parts += [*table, ""]
                    total += count
            if parts:
                lines += [f"### {title}", "", *parts]
    return "\n".join(lines).rstrip() + "\n", total


def _summary(reading: _Reading) -> list[str]:
    """For each kind of host's plain scenario, a verdict per kind of user and verb."""
    lines: list[str] = []
    for host, sids in reading.by_host.items():
        sid = reading.plain[host]
        record = reading.records[sid]
        record["scenario"]
        placed, _ = reading.placed[sid]
        others = len(sids) - 1
        target = f"users/{host_slug(host)}"
        link = (
            f"{{doc}}`every cell, and how it differs on {_count(others, 'other setup')} <{target}>`"
        )
        if not others:
            link = f"{{doc}}`every cell <{target}>`"
        lines += [
            f"### {FAMILY_WORDS[host]}",
            "",
            f"The plain setup: {scenario_words(record)}. See {link}.",
            "",
            _line(["User", *[w for _, w in SUMMARY_VERBS]]),
            _line(["---"] * (len(SUMMARY_VERBS) + 1)),
        ]
        transfer = _transfer_columns(reading, [sid])
        for section, label, account in _summary_rows(reading, sid):
            mine = placed.get((section, ""), {})
            cells = []
            for key, _ in SUMMARY_VERBS:
                if key in ("put", "get"):
                    by: dict[str, list[str]] = {}
                    for column in (c for c in transfer if c.startswith(f"{key}:")):
                        missing = _missing(record, column)
                        if column not in mine:
                            reading.used.add(missing)
                        said = reading.verdict(sid, mine.get(column), account, missing)
                        by.setdefault(said, []).append(column.split(":", 1)[1])
                    if not by:
                        said = _verb_not_run(record, key) or NOT_MADE
                        reading.used.add(said)
                        cells.append(said)
                    elif len(by) == 1:
                        cells.append(next(iter(by)))
                    else:
                        cells.append(
                            "; ".join(
                                f"{', '.join(f'`{x}`' for x in b)}: {s}" for s, b in by.items()
                            )
                        )
                else:
                    missing = _verb_not_run(record, key.split(":", 1)[0]) or NOT_MADE
                    if key not in mine:
                        reading.used.add(missing)
                    cells.append(reading.verdict(sid, mine.get(key), account, missing))
            lines.append(_line([label, *cells]))
        lines.append("")
    return lines


def _summary_rows(reading: _Reading, sid: str) -> list[tuple[str, str, str | None]]:
    """Return the summary's rows on a setup: (section, label, account the work is for).

    No user named first, then each kind of user, then calls whose user the service declares.
    """
    scenario = reading.records[sid]["scenario"]
    present = {section for section, extra in reading.placed[sid][0] if extra == ""}
    kinds = [k["kind"] for k in scenario["kinds"]]
    rows: list[tuple[str, str, str | None]] = []
    if NONE_SECTION in present and NONE_SECTION not in kinds:
        rows.append((NONE_SECTION, NAMED_WORDS["none"], None))
    for kind in scenario["kinds"]:
        work = reading.work(sid, kind["kind"])
        rows.append(
            (kind["kind"], kind_words(kind, _protocol(scenario), work), kind.get("account"))
        )
    if DECLARED_SECTION in present:
        work = reading.work(sid, DECLARED_SECTION)
        if work is not None:
            rows.append((DECLARED_SECTION, for_words(work), work["user"]))
    return rows


PAGE_TERMS: dict[str, str] = {"guarantee": "promise"}
"""Words in a break's sentence the pages say otherwise: the pages call the guarantee *the
promise*."""


def _sentence(text: str) -> str:
    for word, ours in PAGE_TERMS.items():
        text = text.replace(word, ours)
    return _escape(text)


def _breaks_section(reading: _Reading) -> list[str]:
    """Each kind of break once: its target, sentence, issue, where it shows and its calls."""
    lines = []
    for index, kind in enumerate(reading.kinds, start=1):
        entry = _guarantee.BREAKS[kind]
        calls = reading.broken.get(kind, set())
        hosts = _hosts_of(reading, calls)
        own = {entry.issue} if entry.issue is not None else set()
        by = reading.issues.get(kind, {})
        numbers = sorted(set(by) | own)
        issue = ", ".join(
            f"[#{n}]({ISSUE_URL}{n})"
            + (f" ({_count(len(by[n]), 'call')})" if entry.issue is None else "")
            for n in numbers
        )
        endings: dict[str, set[tuple[str, str]]] = {}
        for (sid, row, _run, k), end in reading.ends.items():
            if k == kind:
                endings.setdefault(end, set()).add((sid, row))
        lines += [
            f"({_anchor('break', index)})=",
            (
                f"**B{index}.** {_sentence(entry.sentence)} Issue: {issue}. Shows on "
                f"{_count(len(hosts), 'kind')} of host: {', '.join(hosts) or 'none'}, in "
                f"{_count(len(calls), 'call')}."
            ),
            "",
            *(
                f"- {_count(len(c), 'call')}: {ending_words(end)}."
                for end, c in sorted(endings.items())
            ),
            "",
        ]
    return lines


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" + ("" if n == 1 else "s")


def _hosts_of(reading: _Reading, calls: set[tuple[str, str]]) -> list[str]:
    sids = {sid for sid, _ in calls}
    return [FAMILY_WORDS[h].lower() for h, mine in reading.by_host.items() if sids & set(mine)]


def _classes_section(reading: _Reading) -> list[str]:
    lines = []
    numbered = list(reading.groups.items())
    for cls in _classify.CLASSES:
        rows = [(n, key[1], ids) for n, (key, ids) in enumerate(numbered, 1) if key[0] == cls]
        lines += [f"### {CLASS_WORDS[cls][0].upper()}{CLASS_WORDS[cls][1:]}", ""]
        if not rows:
            lines += ["None.", ""]
            continue
        for number, message, ids in rows:
            entries = [reading.entries[i] for i in ids]
            issues = sorted({e.issue for e in entries if e.issue})
            issue = "".join(f" Issue: [#{i}]({ISSUE_URL}{i})." for i in issues)
            dry = " Under a dry run only." if all(e.dry_only for e in entries) else ""
            whats = list(dict.fromkeys(e.what for e in entries if e.what))
            what = "".join(f" Not built: {w[0].lower()}{w[1:].rstrip('.')}." for w in whats)
            calls = len(set().union(*(reading.refused_calls.get(i, set()) for i in ids)))
            lines += [
                f"({_anchor('refusal', number)})=",
                f"#### R{number}",
                "",
                "```text",
                message,
                "```",
                "",
                f"In {_count(calls, 'call')}.{what}{issue}{dry}",
                "",
            ]
    return lines


VERB_WORDS: dict[str, str] = {
    "run": "`run`",
    "exec": "`exec`",
    "handle": "a named session's `run`",
    "app_shell": "`AppShell`",
    "put": "`put`",
    "get": "`get`",
    "login": "`login`",
}
"""Each verb the runs hold, in the pages' words."""

OPTION_WORDS: dict[str, str] = {
    "baseline": "nothing else",
    "user": "a named user",
    "switch_user": "`switch_user()`",
    "sudo": "`sudo`",
    AS_USER_PREFIX: "an enclosing `as_user()`",
    "as_user": "`as_user()` on the session",
    ON_A_HANDLE: "a named session",
    "AppShell.user": "the user its class names",
    "concurrent": "two files at once",
    "declared user": "the service's declared user",
    "default_dest_dir": "the host's default destination directory set",
    "exit": "`exit` typed to leave",
    "expects": "an answer to a prompt (`expects`)",
    "history": "a second call after a first",
    "mode": "a file mode",
    "onto-other": "a destination file another user owns",
    "outside mount": "a path outside the device's mount",
    "password": "a password on the call",
    "recursive": "a directory",
    "relative path": "a relative path",
    "terminal": "no terminal",
}
"""Each ``varied`` option the runs hold, in words: what a call with no cell varies."""


def _call_words(row: dict[str, Any]) -> str:
    """Say a call with no cell in words: its verb and the options it varies."""
    said = " and ".join(OPTION_WORDS[t] for t in options_of(row))
    return f"{VERB_WORDS[row['verb']]} with {said}"


def _scenarios_words(reading: _Reading, host: tuple[str, str | None], sids: list[str]) -> str:
    """Say which of a kind of host's scenarios a row holds for, in words."""
    plain = reading.plain[host]
    others = len([s for s in sids if s != plain])
    said = ["the plain setup"] if plain in sids else []
    if others:
        said.append(_count(others, "other setup"))
    return " and ".join(said)


def _dry_differences(reading: _Reading) -> list[str]:
    """List calls refused live with nothing asked of the world that a dry run does not refuse.

    Grouped as the host pages are: by kind of host, call and what the dry run did, with its
    users and the scenarios it holds for.
    """
    found: dict[tuple[tuple[str, str | None], str, str], tuple[dict[str, None], list[str]]] = {}
    calls = 0
    for host, sids in reading.by_host.items():
        for sid in sids:
            record = reading.records[sid]
            placed, _ = reading.placed[sid]
            where = {
                id(row): (key, column)
                for key, mine in placed.items()
                for column, row in mine.items()
            }
            words = {
                k["kind"]: kind_words(
                    k, _protocol(record["scenario"]), reading.work(sid, k["kind"])
                )
                for k in record["scenario"]["kinds"]
            }
            words.update({k: _section_words(reading, [sid], k)[sid] for k in SECTION_WORDS})
            for row in record["calls"]:
                live, dry = row.get("live"), row.get("dry")
                if live is None or dry is None:
                    continue
                if record["outcomes"][live["outcome"]]["outcome"] != REFUSED:
                    continue
                if record["sequences"].get(live.get("outside")):
                    continue
                dry_outcome = record["outcomes"][dry["outcome"]]["outcome"]
                if dry_outcome == REFUSED:
                    continue
                calls += 1
                key, column = where.get(id(row), (None, None))
                if key is None or column is None:
                    call = _call_words(row)
                    user = words[row["kind"]] if row.get("kind") else SECTION_WORDS[NONE_SECTION]
                else:
                    section, extra = key
                    call = _column_words(column) + (f", {extra}" if extra else "")
                    user = words[section]
                users, scen = found.setdefault((host, call, OUTCOME_WORDS[dry_outcome]), ({}, []))
                users[user] = None
                if sid not in scen:
                    scen.append(sid)
    if not found:
        return ["None: every call refused live with nothing asked is refused under a dry run too."]
    lines = [
        f"{_count(calls, 'call')}, grouped by kind of host, call and what the dry run did.",
        "",
        _line(["Kind of host", "Call", "Under a dry run", "Called for", "Where"]),
        _line(["---"] * 5),
    ]
    for (host, call, said), (users, scen) in found.items():
        where = _scenarios_words(reading, host, scen)
        lines.append(_line([FAMILY_WORDS[host], call, said, " · ".join(users), where]))
    return lines


PROMISE = [
    "When a call names a user, it should look as if that user, holding credentials of",
    "their own for everything, did the work, with nothing in between. That covers `run`,",
    "`exec`, a named session, an `AppShell`, `put`, `get`, `login`, and the commands otto",
    "types itself to carry a transfer. These pages call this *the promise*. In detail:",
    "",
    "- A command, an interactive shell, the read of a file you `get` and the final write",
    "  of a file you `put` are the user's, with that user's permissions. Carrying the file",
    "  and staging it on the way may be done by other accounts.",
    "- With no user named, the work is for the user of the innermost enclosing",
    "  `as_user()`, or on a container the service's declared user, or else the host's",
    "  login.",
    "- Where a user's credential declares a login of their own, otto uses it. A user whose",
    "  own login the server refuses is a refused credential, and the call ends there.",
    "- A user other than root with no credential that applies is reached by a plain",
    "  switch where it is not challenged; otherwise through root.",
    "- Where the host has the user, a permitted way of being them exists, and that way can",
    "  be combined with what the call needs, the call is not refused. Otherwise it is",
    "  refused before the payload is carried, and the refusal names what is missing.",
    "- What fails after that (a permission changed, a connection lost) is a failure of",
    "  the run, not a refusal. A denial by the host comes at the final write and changes",
    "  nothing at the destination.",
    "- Nothing is let through that leaves the work done as another account.",
]
"""What a named user is promised: the page's subject, in the design's words for a user."""

PROMISE_SOURCES: tuple[str, ...] = (
    "## What `user=` guarantees",
    "holding credentials of their own for everything, did the work, with nothing in between",
    "the commands otto types itself to carry a transfer",
    "Carriage and the stage may belong to other accounts",
    "the user of the innermost enclosing `as_user()`",
    "on a container, the service's declared user",
    "A user whose own login the server refuses is a refused credential, and the call ends there",
    "a plain switch where it is not challenged",
    "otherwise through root",
    "and that means can be combined with what the call needs, the call is not refused",
    "A refusal comes before the payload is carried, and names what is missing",
    "is a failure of the run, cleaned up, and not a refusal",
    "comes at the final write and changes nothing at the destination",
    "Nothing is let through that leaves the work done as another account",
)
"""The design's sentences :data:`PROMISE` says in a user's words: a test holds each to the
design, so the promise says no more than it does."""

RUNS = "the runs"
"""The pages' word for what they are read from: each call made once against stand-ins."""


STAND_INS_NOTE = [
    "```{important}",
    "What otto did against simulated hosts, not yet measured on a real one: see",
    "{ref}`what that means <users-stand-ins>`.",
    "```",
    "",
]
"""The one-sentence caveat at the top of every generated page."""

STEP_MEANINGS: dict[str, str] = {
    "ssh-connect": "an `ssh` login, and its account",
    "ssh-refused": "an `ssh` login the host refused",
    "line-login": "a login on a telnet or console line, and its account",
    "process-start": "a shell started on the local host, and its account",
    "docker-exec": "`docker exec` on the container's parent, and as whom",
    "docker-shell": "a shell in the container, and its account",
    "prompt-answered": "a password prompt, answered: whose password, the next lines say",
    "switched": "a switch of user with `su`",
    "switch-refused": "a switch with `su` that the host refused, and why",
    "elevated": "a switch of user with the means named (`sudo` or `su`)",
    "sudo-refused": "a `sudo` the host refused, and why",
    "ran": "who a command ran as",
    "scp": "who carried the file over `scp`",
    "sftp-put": "who carried the file over `sftp`",
    "sftp-get": "who carried the file over `sftp`",
    "shell-put-chunk": "who carried the file through the shell",
    "shell-get-chunk": "who carried the file through the shell",
    "ftp": "who carried the file over `ftp`",
    "nc-connect": "who carried the file over `nc`",
    "nc-sender-connect": "who carried the file over `nc`, from the host's side",
    "program-started": "who a program ran as",
    "device-fs-read": "the device shell read the file (the device has one identity)",
    "device-fs-write": "the device shell wrote the file",
    "device-fs-rm": "the device shell removed the file",
    "device-fs-trunc": "the device shell truncated the file",
}
"""What each step a cell can show means: one per step kind that has words."""

EXAMPLE = {
    "account": "alice",
    "as": "alice",
    "to": "bob",
    "by": "sudo",
    "why": "password",
    "password": "…",
}
"""The fields a step's words are shown with in the legend."""

OUTCOME_MEANINGS: dict[str, str] = {
    "completed": "the call returned its result",
    "failed": "the call returned a failed result",
    "failed-after-attempt": "the call raised an error after it had started the work",
    "refused": "otto refused the call before carrying anything: the link goes to its message",
    "no-such-option": "the call has no such option on this kind of host",
    "declined": "a dry run stopped at the call and contacted nothing",
    "setup-declined": "a dry run stopped before the call, at a step it needed first",
}
"""What each outcome a cell starts with means."""


def _legend(reading: _Reading) -> list[str]:
    """Return the legend, generated from the phrases the pages use: each explained once."""
    items: list[tuple[str, str, str]] = [
        (
            "ran as",
            "*ran as that user*, *ran as `x`*",
            "the checked result shows the command ran as the named user, or as another account",
        ),
        ("written as", "*written as that user*", "the checked result shows whose the file is"),
        ("shell as", "*shell as that user*", "the interactive shell `login` gives was that user's"),
        (
            "fetched",
            f"*{GET_DONE[0]} ({GET_DONE[1]})*",
            (
                "a `get` is checked for the bytes it"
                " fetched; whom the source was read as shows only as a break"
            ),
        ),
        ("completed", f"*{UNSHOWN[0]} ({UNSHOWN[1]})*", "the result names no account"),
        (
            FAILS,
            f"*{FAILS} (…)*",
            (
                "the call failed: the brackets name the step it stopped at"
                " and the first sentence of what otto said"
            ),
        ),
        (
            REFUSED_WORD,
            f"*{REFUSED_WORD} {TODAY}; breaks Bn*",
            (
                "otto refused the call, and the"
                " refusal is itself the break: the link goes to otto's message"
            ),
        ),
        *[(w, f"*{w}*", m) for w, m in CLASS_MEANINGS.items()],
        (
            ROUTE,
            f"*… ({ROUTE}: Bn)*",
            (
                "the call ends as the promise says, but otto gets there"
                " in a way the promise does not allow; fixing Bn changes only the way"
            ),
        ),
        (
            TODAY,
            f"*… {TODAY}; breaks Bn (… once fixed)*",
            (
                "how the call ends today, and the"
                " break that changes how it ends; the brackets after Bn say how it ends once fixed"
            ),
        ),
        (CANNOT_TELL, f"*{CANNOT_TELL}*", f"the promise could not be read from {RUNS}"),
        (NOT_MADE, f"*{NOT_MADE}*", f"{RUNS} did not make that call for that user"),
        (NOT_OFFERED, f"*{NOT_OFFERED}*", "the host does not offer that backend"),
        *[(w, f"*{w}*", NOT_RUN_MEANINGS[r]) for r, w in NOT_RUN_WORDS.items()],
        *[(f"outcome:{k}", f"*{w}*", OUTCOME_MEANINGS[k]) for k, w in OUTCOME_WORDS.items()],
        *[
            (f"step:{k}", f"*{_fill(w, EXAMPLE)}*", STEP_MEANINGS[k])
            for k, w in STEP_WORDS.items()
            if w is not None
        ],
        *[
            (f"source:{k}", f"*gave {w.format(owner='bob')}*", SOURCE_MEANINGS[k])
            for k, w in SOURCE_WORDS.items()
        ],
        (
            REFUSED_BY_HOST,
            f"*{REFUSED_BY_HOST}*",
            "the host refuses that password for the switch or `sudo` it answered",
        ),
        (SHELL_AS, f"*{SHELL_AS} `x`*", "on `login`, whose the shell you get is"),
        (
            WRITTEN_AS,
            f"*{WRITTEN_AS} `x`*",
            (
                "on `put`, whose the file is once written. Who"
                " *carried* it may be another account: the promise allows that"
            ),
        ),
        (
            SECOND_LOGIN,
            "*`ssh` login as `alice` → `ssh` login as `bob`*",
            (
                "the first login is"
                " the host's own connection, which every call opens; the second is the call's own"
                " login as the user"
            ),
        ),
        (
            AS_RUN,
            f"*{AS_RUN}*",
            "the cell is the same, word for word, as the `exec` row of the same table",
        ),
        (NO_WORK, f"*{NO_WORK}*", "the call completed, and none of its steps is the work"),
    ]
    keys = [k for k, _, _ in items]
    unknown = reading.used - set(keys)
    if unknown:
        raise KeyError(f"phrases with no legend entry: {sorted(unknown)}")
    said: dict[str, str] = {}
    for key, phrase, meaning in items:
        if key in reading.used:
            said.setdefault(phrase, meaning)
    return [f"- {phrase}: {meaning}." for phrase, meaning in said.items()]


CLASS_MEANINGS: dict[str, str] = {
    CLASS_WORDS[_classify.CANNOT]: "the device or a library makes it impossible",
    CLASS_WORDS[_classify.RULED]: "refused on purpose",
    CLASS_WORDS[_classify.NOT_BUILT]: "an issue exists to build it",
    CLASS_WORDS[_classify.UNCLASSIFIED]: "refused today; whether it should stay is not decided",
}
"""What each class of refusal means to a reader."""

NOT_RUN_MEANINGS: dict[str, str] = {
    NOT_MODELLED: "the host offers that backend; the runs do not simulate it",
    NOT_ITS_BACKEND: "the call names a backend this setup does not have",
    NOT_SIMULATED: "the host has the verb; the runs do not simulate it yet",
    KINDS_NOT_DECLARED: "the setup has no such kind of user",
    KIND_NOT_DECLARED: "the call needs a kind of user this setup does not declare",
    EXPECTS_ALONE: "no command here answers a prompt, so `expects` alone changes nothing",
}
"""What each reason a record gives for a call it lacks means."""

SOURCE_MEANINGS: dict[str, str] = {
    "credential": "the password a credential in the lab declares for that user (*for `ssh`*:"
    " the credential is scoped to it)",
    "world": "the host's password for that user, which no credential in the lab holds",
    "call": "a `password=` on the call, a named session's method or an enclosing `as_user()`",
    "unnamed": "otto typed a password it was never given",
}
"""What each source of a password means."""


def _snippets(reading: _Reading) -> list[str]:
    """One lab-file `creds` entry per kind of user, in the syntax host-sources documents."""
    host = ("unix", "ssh")
    scenario = reading.records[reading.plain[host]]["scenario"]
    rows = []
    for kind in sorted(scenario["kinds"], key=lambda k: not k.get("login")):
        entry = cred_entry(kind, host[1])
        if entry is None:
            continue
        said = kind_words(kind, host[1])
        shown = f"`{json.dumps(entry, ensure_ascii=False)}`" if entry else "no entry for them"
        if kind.get("login"):
            shown += ", first in the list: the first entry is the default login"
        rows.append(_line([said, shown]))
    return [
        _line(["Row", "In the host's `creds`"]),
        _line(["---", "---"]),
        *dict.fromkeys(rows),
    ]


def cred_entry(kind: dict[str, Any], term: str) -> dict[str, Any] | None:
    """Return the `creds` entry a kind of user stands for, or ``{}`` for none.

    Read from the kind's facts: its credentials, its route (``via``) and what the host
    accepts. ``None`` for a user with no credentials table (a container's).
    """
    if "creds" not in kind:
        return None
    account = kind["account"]
    if kind.get("via"):
        entry = {"login": account, "proxy": "su", "via": kind["via"][-1]}
        if kind.get("accepts", {}).get("su"):
            entry["password"] = "…"  # noqa: S105 -- a placeholder the page shows
        return entry
    if term in kind["creds"]:
        return {"login": account, "password": "…"}
    if kind["creds"]:
        return {"login": account, "password": "…", "protocols": list(kind["creds"])}
    return {}


def _find_your_row(reading: _Reading) -> list[str]:
    """Tell a reader which row is theirs: the names are examples; one worked command."""
    host = ("unix", "ssh")
    record = reading.records[reading.plain[host]]
    kinds = record["scenario"]["kinds"]
    names = ", ".join(dict.fromkeys(f"`{k['account']}`" for k in kinds if k.get("account")))
    own = next(k for k in kinds if not k.get("login") and host[1] in k.get("creds", []))
    row = kind_words(own, host[1])
    return [
        f"The users in the tables ({names}) are examples. Find your row by how the user is",
        "declared in the host's `creds` in your lab ({doc}`../../configuration/host-sources`,",
        "{ref}`cred-protocols`):",
        "",
        *_snippets(reading),
        "",
        f"For example, on a unix host over `ssh` where `{own['account']}` has a credential of",
        "their own,",
        "",
        "```bash",
        f'otto --lab my_lab host router1 exec "whoami" --user {own["account"]}',
        "```",
        "",
        f"is the row {row}, column `exec`.",
        "",
    ]


AFFECTS_ORDER: tuple[str, ...] = ("completed", "failed", "failed-after-attempt", REFUSED)
"""The order of *What affects you today*: a call that completes today but whose result will
change once fixed first (it gives no sign), then one that fails, then one otto refuses."""

CLI_COLUMNS: tuple[str, ...] = ("exec", "put", "get", "login")
"""The verbs the command line has."""


def _verbs_over(verbs: dict[str, dict[str, None]]) -> str:
    """Say verbs with the backends each was called over: verbs over the same ones together."""
    by: dict[tuple[str, ...], list[str]] = {}
    for verb, backends in verbs.items():
        by.setdefault(tuple(b for b in backends if b), []).append(f"`{verb}`")
    return "; ".join(
        " and ".join(names) + (" over " + ", ".join(f"`{b}`" for b in over) if over else "")
        for over, names in by.items()
    )


def _affects(reading: _Reading) -> list[str]:
    """Return the breaks a command-line user meets whose result changes once fixed.

    On each kind of host's plain setup, in :data:`AFFECTS_ORDER`: one line each.
    """
    found: dict[tuple[tuple[str, str | None], str, str], dict[str, Any]] = {}
    for host in reading.by_host:
        sid = reading.plain[host]
        for section, label, _ in _summary_rows(reading, sid):
            for (where, extra), mine in reading.placed[sid][0].items():
                if where != section or extra:
                    continue
                for column, row in mine.items():
                    verb = column.split(":", 1)[0]
                    if verb not in CLI_COLUMNS:
                        continue
                    for kind, end in reading.endings(sid, row).items():
                        if end == AS_TODAY:
                            continue
                        outcome = reading.outcome(sid, row)
                        today = outcome["outcome"]
                        if today not in AFFECTS_ORDER:
                            continue
                        seen = found.setdefault(
                            (host, kind, end),
                            {"verbs": {}, "users": {}, "today": today, "row": row, "sid": sid},
                        )
                        backend = column.split(":", 1)[1] if ":" in column else ""
                        seen["verbs"].setdefault(verb, {})[backend] = None
                        seen["users"][label] = None
                        seen.setdefault("rows", set()).add((sid, _row_key(row)))
                        if AFFECTS_ORDER.index(today) < AFFECTS_ORDER.index(seen["today"]):
                            seen.update(today=today, row=row, sid=sid)
    hosts = list(reading.by_host)
    ordered = sorted(
        found.items(),
        key=lambda item: (
            AFFECTS_ORDER.index(item[1]["today"]),
            hosts.index(item[0][0]),
            reading.kinds.index(item[0][1]),
        ),
    )
    lines = []
    for (host, kind, end), seen in ordered:
        number = reading.kinds.index(kind) + 1
        verbs = _verbs_over(seen["verbs"])
        users = "; ".join(seen["users"])
        outcome = reading.outcome(seen["sid"], seen["row"])
        if seen["today"] == REFUSED:
            today = f"{reading.refusal_link(seen['sid'], seen['row'], broken=True)} today"
        elif seen["today"] == "completed":
            today = "completes today"
        else:
            says = otto_says(outcome)
            today = f"{FAILS} today" + (f" ({says})" if says else "")
        ends = ending_words(end)
        entry = _guarantee.BREAKS[kind]
        own = {entry.issue} if entry.issue is not None else set()
        mine = {n for n, calls in reading.issues.get(kind, {}).items() if calls & seen["rows"]}
        numbers = sorted(mine | own)
        issues = ", ".join(f"[#{n}]({ISSUE_URL}{n})" for n in numbers)
        lines.append(
            f"- {FAMILY_WORDS[host]}, {verbs}, for {users}: {_escape(today)}; {ends}."
            f" {{ref}}`B{number} <{_anchor('break', number)}>`, {issues}."
        )
    return lines


def _main_page(reading: _Reading) -> str:
    summary = _summary(reading)
    affects = _affects(reading)
    legend = _legend(reading)
    lines = [
        *GENERATED,
        f"# {TITLE}",
        "",
        "*Reference.*",
        "",
        *STAND_INS_NOTE,
        "What otto does when you run a command, copy a file or log in as another user",
        "(`--user`, `user=`, `as_user()`, `sudo`), for each kind of host and each kind of",
        "user.",
        "",
        "On the command line, `otto host <host> exec`, `put`, `get` and `login` each take",
        "`--user` ({doc}`exec`, {doc}`put`, {doc}`get`, {doc}`login`), and `exec` also takes",
        "`--sudo`. `run`, named sessions, `AppShell`, `as_user()` and `sudo=` are Python",
        "only ({doc}`index`, {doc}`capabilities/privilege`). A *named session* is one from",
        "`open_session()` ({ref}`named-sessions-vs-exec`); an `AppShell` drives a program",
        "with a prompt of its own ({doc}`../../extend/drive-an-application`); `nc` and",
        "`shell` are ways to carry a file, beside `scp`, `sftp` and `ftp`",
        "({doc}`connections`).",
        "",
        "(users-stand-ins)=",
        "",
        f"Each call on these pages was made once against {STAND_INS}: simulated hosts",
        "inside otto's test suite. *Checked* means checked against the simulation. Only a",
        "real host can confirm the work was done as that user, and nothing here has been",
        f"measured on one yet. These pages call those calls *{RUNS}*.",
        "",
        "How a user is declared, and what `user=` means on each family, is on",
        "{doc}`capabilities/privilege` and {doc}`families`. Where the promise is broken",
        "today, and every refusal, is on {doc}`users/breaks`.",
        "",
        "## The promise",
        "",
        *PROMISE,
        "",
        "## What affects you today",
        "",
        "The breaks a command-line call meets whose result changes once fixed, on the plain",
        "setup of each kind of host only: a host's page shows what its other setups add.",
        "First a call that completes today but will end otherwise (it gives no sign), then",
        "one that fails, then one otto refuses.",
        "",
        *(affects or ["None."]),
        "",
        "## Summary",
        "",
        "For the plain setup of each kind of host (the one the others vary), each kind of",
        "user and each verb, as a live call: the command line's verbs first, then Python's.",
        "Calls inside `as_user()`, `sudo` with a user, and the other setups of a host",
        "(`sudo`'s form, a hook, a proxied login, no `su`, ...) are on each host's page.",
        f"*{SESSION_SWITCH.capitalize()}*: with a user, `switch_user()` on the session; with",
        "none, a `run` on it. Each phrase in a cell is explained under",
        "[How to read a cell](#how-to-read-a-cell).",
        "",
        *_find_your_row(reading),
        *summary,
        "## How to read a cell",
        "",
        "A cell on a kind of host's page starts with how the call ended, then the steps",
        "otto took, joined by →, each said once, in the order it first took them. A",
        "summary cell says only how the call ended and whose the work was. Each phrase the",
        "pages use:",
        "",
        *legend,
        "",
        *PREDICTION,
    ]
    return "\n".join(lines).rstrip() + "\n"


def _not_simulated(reading: _Reading, sids: list[str]) -> list[str]:
    """Say which verbs no setup of a host simulates, from the records' ``not_run``."""
    verbs = [
        verb
        for verb in dict.fromkeys(k.split(":", 1)[0] for k, _ in SUMMARY_VERBS)
        if all(_verb_not_run(reading.records[sid], verb) for sid in sids)
    ]
    if not verbs:
        return []
    said = {_verb_not_run(reading.records[sids[0]], v) for v in verbs}
    words = " and ".join(f"`{v}`" for v in verbs)
    return [f"{words}: {', '.join(sorted(w for w in said if w))}, so no table shows them.", ""]


def _also_breaks(reading: _Reading) -> str:
    """Say which undecided refusals are also breaks of the promise: those a cell links plainly."""
    numbers = []
    for number, ((cls, _), ids) in enumerate(reading.groups.items(), 1):
        if cls != _classify.UNCLASSIFIED:
            continue
        calls = set().union(*(reading.refused_calls.get(i, set()) for i in ids))
        if any(reading.breaks.get((sid, row, "live")) for sid, row in calls):
            numbers.append(f"R{number}")
    if not numbers:
        return ""
    return f"Of these, {', '.join(numbers)} also break the promise: the break says what changes."


def _breaks_page(reading: _Reading) -> str:
    unclassified = [
        ids for (cls, _), ids in reading.groups.items() if cls == _classify.UNCLASSIFIED
    ]
    unclassified_calls = len(
        set().union(*(reading.refused_calls.get(i, set()) for ids in unclassified for i in ids))
    )
    calls = sum(len(r["calls"]) for r in reading.records.values())
    unplaced = sum(unplaced for _, unplaced in reading.placed.values())
    undecided = CLASS_WORDS[_classify.UNCLASSIFIED]
    lines = [
        *GENERATED,
        f"# {TITLE}: breaks and refusals",
        "",
        "*Reference.*",
        "",
        *STAND_INS_NOTE,
        "Where otto breaks the promise on {doc}`../users` today, every refusal it prints",
        f"when a call names a user, and what {RUNS} leave out. All of it was read from",
        f"calls made against {STAND_INS}, not measured on a real host.",
        "",
        "The pages show each user with the call's other options left as they are.",
        f"Of the {calls} calls tried, {unplaced} vary something else (a terminal, a mode, a",
        "password on the call, an earlier call): they are read for the breaks and refusals",
        "below but have no cell.",
        "",
        "## Breaks of the promise",
        "",
        "Each way a call breaks the promise today, with the issue that fixes it, the kinds",
        "of host it shows on, in how many calls, and how those calls end once it is fixed.",
        "A call counts once, whether its live run or its dry run shows the break, and the",
        "same call is counted once on each setup of a host that tries it. A count is not",
        "how common a break is.",
        "",
        *PREDICTION,
        "",
        *_breaks_section(reading),
        "## Refusals",
        "",
        "Each refusal as otto prints it, by why it is refused, with its issue where it has",
        f"one, and in how many calls, counted as above. `{USER_SYMBOL}` and",
        f"`{SESSION_SYMBOL}` stand for the user and the session the call named.",
        f"{_count(len(unclassified), 'refusal')}, in {_count(unclassified_calls, 'call')}, are",
        f"*{undecided}*. {_also_breaks(reading)}",
        "",
        *_classes_section(reading),
        "## Refusals that only follow earlier calls",
        "",
        f"These need an earlier call on the same host, so {RUNS} do not try them.",
        "",
        *(f"- {what}" for what, _ in _classify.EARLIER_HISTORY),
        "",
        "## Under a dry run",
        "",
        "A call refused live with nothing asked of the host, that a dry run does not refuse.",
        "*Declined*: the dry run stopped at the call and contacted nothing. *The setup",
        "declined*: the dry run stopped before the call, at a step it needed first (an",
        "`as_user()` block, for example). *Where*: the plain setup, the others, or both.",
        "",
        *_dry_differences(reading),
        "",
        f"## What {RUNS} leave out",
        "",
        *(f"- {item[0].upper()}{item[1:]}." for item in LEFT_OUT),
    ]
    return "\n".join(lines).rstrip() + "\n"


def render_identity_pages(records: dict[str, dict[str, Any]]) -> dict[Path, str]:
    """Render every page from *records*: ``users.md`` and one page per kind of host.

    Args:
        records: Scenario id -> its whole record (a variant's rows resolved) with the
            ``steps`` table, in the order the scenarios are listed (what
            :func:`~tests.unit.host_record._store.committed_records` returns).

    Returns:
        Each page's path -> its text, ending in a newline.
    """
    reading = _Reading(records)
    pages = {HOST_DIR / f"{host_slug(h)}.md": _host_page(reading, h)[0] for h in reading.by_host}
    pages[BREAKS_PATH] = _breaks_page(reading)
    pages[PAGE_PATH] = _main_page(reading)
    return pages


def rendered_rows(records: dict[str, dict[str, Any]]) -> dict[str, int]:
    """Return each kind of host's page stem with its rendered table rows."""
    reading = _Reading(records)
    return {host_slug(h): _host_page(reading, h)[1] for h in reading.by_host}


def render_identity_page(records: dict[str, dict[str, Any]]) -> str:
    """Render ``users.md`` alone from *records* (:func:`render_identity_pages` has them all)."""
    return render_identity_pages(records)[PAGE_PATH]


def stale(pages: dict[Path, str], host_dir: Path) -> list[str]:
    """Say what differs between *pages* and the files on disk: stale, missing, orphaned."""
    found = []
    for path, text in pages.items():
        if not path.exists():
            found.append(f"{path}: missing")
        elif path.read_text(encoding="utf-8") != text:
            found.append(f"{path}: stale")
    if host_dir.is_dir():
        found += [f"{path}: orphan" for path in sorted(host_dir.glob("*.md")) if path not in pages]
    return found


def _relocated(pages: dict[Path, str], page: Path, host_dir: Path) -> dict[Path, str]:
    """*pages* with ``users.md`` at *page* and the host pages under *host_dir*."""
    return {
        (page if path == PAGE_PATH else host_dir / path.name): text for path, text in pages.items()
    }


def main(argv: "list[str]") -> int:
    """Write the pages, or with ``--check`` report whether the committed ones are stale."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--page", type=Path, default=PAGE_PATH)
    parser.add_argument("--host-dir", type=Path, default=None)
    parser.add_argument(
        "--check",
        action="store_true",
        help="report a stale, missing or orphaned page and write nothing",
    )
    args = parser.parse_args(argv)
    host_dir = args.host_dir or args.page.parent / args.page.stem
    pages = _relocated(render_identity_pages(committed_records()), args.page, host_dir)
    if args.check:
        problems = stale(pages, host_dir)
        if problems:
            for problem in problems:
                print(problem, file=sys.stderr)
            print(
                "re-run `uv run python -m scripts.render_identity_page` and commit the pages",
                file=sys.stderr,
            )
            return 1
        print(f"{args.page} and {host_dir}: up to date")
        return 0
    host_dir.mkdir(parents=True, exist_ok=True)
    for path in sorted(host_dir.glob("*.md")):
        if path not in pages:
            path.unlink()
    for path, text in pages.items():
        path.write_text(text, encoding="utf-8")
    print(f"{args.page} and {host_dir}: rendered")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
