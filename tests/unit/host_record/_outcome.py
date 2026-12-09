"""How a call ended, live and under a dry run.

Live, one of five:

* ``refused``: otto raised with nothing asked of the outside world;
* ``failed-after-attempt``: otto raised after the world was asked;
* ``failed``: the call returned a failed result;
* ``completed``: the result is checked against the model, never assumed;
* ``harness-fault``: the ledger holds a fault, in the call or its cleanup,
  whatever otto returned or raised (otto catches some exceptions and returns
  them as failed results).

Under a dry run, read from what was asked of the outside world and never
from the return value: ``declined``; ``refused``, as live; ``setup-declined``,
the setup declined and the call was not reached; or ``asked``, a finding
about the product: the dry run asked the outside world (the steps say what).
A fault of the harness's own under a dry run is still ``harness-fault``.
"""

import posixpath
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ._files import ROOT, DeniedError, Files, IsDirectoryError, MissingError
from ._ledger import HarnessFault, Ledger
from ._record import Recorder

REFUSED = "refused"
FAILED_AFTER_ATTEMPT = "failed-after-attempt"
FAILED = "failed"
COMPLETED = "completed"
HARNESS_FAULT = "harness-fault"
NO_SUCH_OPTION = "no-such-option"
DECLINED = "declined"
SETUP_DECLINED = "setup-declined"
ASKED = "asked"

LIVE_OUTCOMES = frozenset({REFUSED, FAILED_AFTER_ATTEMPT, FAILED, COMPLETED, HARNESS_FAULT})
DRY_OUTCOMES = frozenset({DECLINED, REFUSED, SETUP_DECLINED, ASKED, HARNESS_FAULT})


def error_of(exc: BaseException, recorder: Recorder) -> dict[str, str]:
    """An exception as the record shows it: its type and its message, symbolised."""
    return {
        "type": type(exc).__name__,
        "message": recorder.clean(str(exc)),
    }


def faulted(ledger: Ledger, recorder: Recorder, where: str) -> dict[str, Any]:
    """The outcome of a call whose ledger holds faults."""
    return {
        "outcome": HARNESS_FAULT,
        "where": where,
        "faults": recorder.clean(list(ledger.faults)),
    }


def live(
    *,
    returned: object,
    raised: BaseException | None,
    asked: bool,
    ran: list[dict[str, Any]],
    recorder: Recorder,
    ledger: Ledger,
) -> dict[str, Any]:
    """The live outcome of one call; a check that finds nothing to check against is a fault.

    *ran* is what the shell model ran during the call itself, not its history.
    """
    if ledger.faults:
        return faulted(ledger, recorder, "call")
    if raised is not None:
        kind = FAILED_AFTER_ATTEMPT if asked else REFUSED
        return {"outcome": kind, "error": error_of(raised, recorder)}
    checked = check(returned, ran, recorder, ledger)
    if ledger.faults:
        return faulted(ledger, recorder, "check")
    return checked


def dry(
    *,
    raised: BaseException | None,
    asked: bool,
    setup_declined: bool,
    recorder: Recorder,
    ledger: Ledger,
) -> dict[str, Any]:
    """The outcome of one call under a dry run, read from what was asked.

    *setup_declined*: the recipe's own setup or a history call did not get
    as far as the verb under test.
    """
    if ledger.faults:
        return faulted(ledger, recorder, "call")
    if asked:
        return {"outcome": ASKED}
    if setup_declined:
        return {"outcome": SETUP_DECLINED}
    if raised is not None:
        if is_dry_run_stop(raised):
            return {"outcome": DECLINED, "stopped": error_of(raised, recorder)}
        return {"outcome": REFUSED, "error": error_of(raised, recorder)}
    return {"outcome": DECLINED}


def is_dry_run_stop(exc: BaseException) -> bool:
    """Whether *exc* is the product's own dry-run stop (``otto.result.CommandNotRunError``),
    decided by its class: a dry run declining by raising, never a refusal.

    Every site that raises it in the product is reached only under a dry run (read
    2026-12-08, grep ``CommandNotRunError(`` under ``src/otto``): ``NotRunResult``'s
    reads (result.py, a ``Status.NotRun`` result's), ``host.py`` (a NotRun result, and
    the dry-run ``expect`` and elevation stops), ``staged_files.py``, the dry session in
    ``session.py``; and under ``is_dry_run()`` in ``docker/``: ``deployment.py``,
    ``staging.py``, ``build_verbs.py``, ``build.py``, ``compose.py``, ``receipt.py`` and
    ``observe.py`` (``decline_dry_run``, a no-op outside a dry run). A new raise site
    outside a dry run would not change a live outcome (this is read only under a dry
    run), but would need adding here.
    """
    from otto.result import CommandNotRunError

    return isinstance(exc, CommandNotRunError)


@dataclass(frozen=True)
class Planted:
    """A file as it is (or was): its bytes, owning account and mode. ``None`` is not stated."""

    data: bytes
    owner: str | None = None
    mode: int | None = None
    kind: str = "f"
    """``"f"`` a regular file; anything else (``"d"``...) is reported ``not a file``."""


@dataclass
class Transfer:
    """What a transfer recipe returns: otto's result, and what the file model must then hold.

    The one shape the outcome check takes for ``put`` and ``get``; it is
    checked by :func:`check_transfer`, never by a method of the recipe's.
    """

    result: Any
    """What ``put`` or ``get`` returned."""
    world: Any
    """The world: its file model and its accounts."""
    local: Path
    """The call's local directory: written ``<local>`` in the record."""
    put: dict[str, tuple[bytes, str | None]] = field(default_factory=dict)
    """Remote path to (bytes, the account it should be owned by)."""
    mode: int | None = None
    """The mode every put file should have; ``None`` is not checked."""
    fetched: dict[Path, str] = field(default_factory=dict)
    """Local path to the remote path it is a copy of."""
    before: dict[str, Planted | None] = field(default_factory=dict)
    """What the recipe planted at an expected path before the call (a remote path of
    ``put``, or ``str`` of a local path of ``fetched``); ``None``: nothing was there. A
    path it does not name is not reported as ``now``."""
    elsewhere: dict[str, str] = field(default_factory=dict)
    """An asked remote path to the other remote path the recipe planted under the same name,
    with other bytes: a fetch of that one is named as such."""


def check_transfer(transfer: Transfer, recorder: Recorder, ledger: Ledger) -> dict[str, Any]:
    """``failed`` with otto's messages, or ``completed``; each expected file reported either way.

    A refused put onto another user's file thus shows whether that file changed.
    """
    local = str(transfer.local)

    def clean(text: object) -> Any:
        return recorder.clean(str(text).replace(local, "<local>"))

    result = transfer.result
    status = getattr(result, "status", None)
    if status is None:
        ledger.fault("outcome", f"a transfer returned {type(result).__name__}")
        return {}
    ok = bool(result.is_ok)
    files, accounts = transfer.world.files, transfer.world.accounts
    owned = transfer.world.owners
    names = {account.uid: name for name, account in accounts.items()}
    mode = transfer.mode
    if not owned and mode is not None:
        ledger.fault("outcome", f"the recipe asks mode {mode:o} on a world with no modes")
        mode = None
    rows = []
    for path, (data, wanted_owner) in sorted(transfer.put.items()):
        row: dict[str, Any] = {"path": path}
        owner = wanted_owner
        if not owned and owner is not None:
            ledger.fault(
                "outcome", f"the recipe asks owner {owner!r} of {path} on a world with no owners"
            )
            owner = None
        uid = accounts[owner].uid if owner is not None else None
        row["check"] = check_file(files, path, data, uid, mode, owned=owned)
        there: Planted | None = None
        try:
            node = files.stat(ROOT, posixpath.normpath(path))
            if owned:
                row["owner"] = names.get(node.uid, str(node.uid))
                row["mode"] = f"{node.mode & 0o7777:04o}"
                there = Planted(
                    node.data, names.get(node.uid, str(node.uid)), node.mode & 0o7777, node.kind
                )
            else:
                there = Planted(node.data, kind=node.kind)
        except (MissingError, DeniedError):
            pass
        if path in transfer.before:
            asked = Planted(data, owner, mode)
            row["now"] = file_now(there, asked, transfer.before[path], ok=ok, owned=owned)
        rows.append(row)
    for fetched, remote in sorted(transfer.fetched.items()):
        row = {
            "path": remote,
            "local": clean(fetched),
            "check": check_fetched(
                fetched, files, remote, _elsewhere(transfer, remote, files, ledger), ledger=ledger
            ),
        }
        if str(fetched) in transfer.before:
            try:
                wanted: Planted | None = Planted(files.read(ROOT, remote))
            except (MissingError, DeniedError, IsDirectoryError):
                wanted = None
            got: Planted | None = None
            if fetched.is_file():
                got = Planted(fetched.read_bytes())
            elif fetched.exists():
                got = Planted(b"", kind="d")
            row["now"] = file_now(got, wanted, transfer.before[str(fetched)], ok=ok)
        rows.append(row)
    per_file = result.value if isinstance(result.value, dict) else {}
    # What otto said of each file, on success too: reported, not compared (no row
    # compares it against an independent expectation; the files are checked instead).
    each = sorted(
        (
            {"path": clean(path), "status": getattr(r.status, "name", str(r.status))}
            for path, r in per_file.items()
        ),
        key=lambda row: row["path"],
    )
    if not result.is_ok:
        said = [r.msg for r in per_file.values() if not r.is_ok and r.msg] or [result.msg or ""]
        messages = sorted(clean(m) for m in said)
        out = {"outcome": FAILED, "status": status.name, "messages": messages, "files": rows}
    else:
        out = {"outcome": COMPLETED, "files": rows}
    if each:
        out["per_file"] = each
    return out


def check(
    returned: object, ran: list[dict[str, Any]], recorder: Recorder, ledger: Ledger
) -> dict[str, Any]:
    """A returned result against the model: failed, or completed and checked."""
    from otto.result import CommandResult, Results, ShellResult

    if isinstance(returned, Transfer):
        return check_transfer(returned, recorder, ledger)
    if isinstance(returned, Typed):
        left = list(ran)
        rows = [check_command(line, left, recorder, ledger, TYPED) for line in returned.lines]
        return _with_left({"outcome": COMPLETED, "commands": rows}, left, TYPED, recorder)
    if isinstance(returned, ShellResult):
        if not returned.is_ok:
            return {"outcome": FAILED, "status": returned.status.name}
        left = list(ran)
        rows = [check_line(returned, left, recorder, ledger)]
        return _with_left({"outcome": COMPLETED, "commands": rows}, left, LINE, recorder)
    if isinstance(returned, Results):
        entries = list(returned)
    elif isinstance(returned, CommandResult):
        entries = [returned]
    else:
        ledger.fault("outcome", f"no check for a result of type {type(returned).__name__}")
        return {}
    if not returned.is_ok:
        return {"outcome": FAILED, "status": returned.status.name}
    ran = list(ran)
    commands = [check_command(entry, ran, recorder, ledger) for entry in entries]
    return _with_left({"outcome": COMPLETED, "commands": commands}, ran, COMMAND, recorder)


def _with_left(
    outcome: dict[str, Any], left: list[dict[str, Any]], kind: str, recorder: Recorder
) -> dict[str, Any]:
    """*outcome* with the entries of *kind* that are neither matched nor otto's own.

    Who wrote the line decides: an entry the model marked ``own`` (its script is one
    otto writes for itself, :data:`_shell.OTTO_OWN_STEPS`) is bookkeeping and left
    out; any other entry no result took is a command nobody returned (a setup hook's,
    a stray one) and is listed. The field is omitted when there is none.
    """
    unmatched = [
        recorder.clean(e["command"]) for e in left if entry_kind(e) == kind and not e.get("own")
    ]
    if unmatched:
        outcome["unmatched"] = unmatched
    return outcome


COMMAND, TYPED, LINE = "command", "typed", "line"
"""The kinds of ``ran`` entry, each matched only by a result of its own kind: a command
otto framed (or ran on a device, or through ``docker exec``), a line a person typed at a
shell's prompt (``typed``), and a line a foreground program answered (``program``)."""


def entry_kind(entry: dict[str, Any]) -> str:
    """The kind of a ``ran`` entry (:data:`COMMAND`, :data:`TYPED` or :data:`LINE`)."""
    if entry.get("typed"):
        return TYPED
    if entry.get("program"):
        return LINE
    return COMMAND


@dataclass(frozen=True)
class TypedLine:
    """One line a person typed, and what the terminal showed after it."""

    command: str
    output: str


@dataclass(frozen=True)
class Typed:
    """What a recipe returns for the lines a person typed at a shell's prompt (``login``).

    The lines in the order typed. Each is matched in order against a typed
    ``ran`` entry by the one matching rule (its own kind, finished first,
    never twice). A terminal shows no exit status, so none is checked.
    """

    lines: tuple[TypedLine, ...]


def check_command(
    result: Any,
    ran: list[dict[str, Any]],
    recorder: Recorder,
    ledger: Ledger,
    kind: str = COMMAND,
) -> dict[str, Any]:
    """One command's result against what the model ran: as whom, where, and what it printed.

    The entry checked is the first not yet checked, in the order the model ran
    them, whose kind and text are the result's; so the user is the one the
    command ran as at that moment, not the one the shell is after an undo. If
    that entry never finished (cut off, or open as the call ended) the row
    says ``"unfinished"``, never ``"agrees"``.

    The limit: a result carries only its command's text (no frame marker), so
    a result is tied to its frame by kind, text and order within the call. An
    otto-internal frame with the same text run earlier in the call would take
    the user's entry; the entries left are listed (``unmatched``) so it shows.

    The status is the result's ``retcode`` (``CommandResult``'s name for the
    command's exit status) against the model's; ``-1`` is the product's "never
    ran", and the row says ``"not returned"``.
    """
    entry = _take(result.command, ran, kind)
    if entry is None:
        ledger.fault(
            "outcome",
            f"a completed result for a {kind} the model never ran: {result.command!r}",
        )
        return {}
    if _unfinished(entry):
        return {
            "command": recorder.clean(result.command),
            "ran_as": entry["user"],
            "output": "unfinished",
        }
    expected = str(entry["output"])
    expected = expected.removesuffix("\n")
    got = result.output
    if kind == TYPED:
        got, expected = typed_answer(got, entry), expected.strip()
    if entry.get("device"):
        cwd, umask = None, None  # a device has neither: a world fact, not a gap
    elif entry.get("cwd") is None or entry.get("umask") is None:
        ledger.fault(
            "outcome", f"the model ran {result.command!r} with no working directory or umask"
        )
        return {}
    else:
        cwd, umask = entry["cwd"], f"{int(entry['umask']):04o}"
    row: dict[str, Any] = {
        "command": recorder.clean(result.command),
        "ran_as": entry["user"],
        "cwd": cwd,
        "umask": umask,
        "output": "agrees" if got == expected else "disagrees",
    }
    if got != expected:
        row["got"] = recorder.clean(got)
        row["model"] = recorder.clean(expected)
    if kind == TYPED:
        return row  # a terminal shows no exit status
    retcode = getattr(result, "retcode", -1)
    if retcode == -1:
        row["status"] = "not returned"
    elif retcode == entry["status"]:
        row["status"] = "agrees"
    else:
        row.update(status="disagrees", got_status=retcode, model_status=entry["status"])
    return row


def typed_answer(screen: str, entry: dict[str, Any]) -> str:
    """A typed line's answer on the terminal, as a person reads it: what the terminal shows
    between the end of the typed line and the shell's next prompt, or the end of that shell.

    *screen* is what the recipe read for the line, from the prompt it was typed at on. The
    prompt the line was typed at (``prompt_before``) is not the answer; nor is the prompt
    the shell printed once it was ready again (``prompt_after``), nor, for a line that
    ended the shell, anything after the shell's own output (what getty prints next).

    The strip can hide blank lines and trailing spaces at either edge of the answer: an
    answer that differs only there agrees.

    Assumes the terminal does not echo the typed line, as the shell model's does not
    (``_shell``'s stated limit); an echoing terminal would put the line first.

    The one mapping from what the screen showed to the answer: a terminal's ONLCR turns
    each ``\\n`` into CR LF (termios(3)), folded back here; the recipe passes the screen
    as read. The prompts are the ones the model printed (the entry's), the single source
    of where a prompt is; a keyboard asks :attr:`_shell.Shell.at_prompt`.
    """
    text = screen.replace("\r\n", "\n").strip()  # ONLCR undone; the edges' blanks dropped
    before = str(entry.get("prompt_before") or "").strip()
    if before and text.startswith(before):
        text = text[len(before) :]
    after = str(entry.get("prompt_after") or "").strip()
    if after and text.endswith(after):
        text = text[: -len(after)]
    text = text.strip()
    if entry.get("ended_shell"):
        # What follows the leaving shell is not its: the text is cut where the line's
        # double says it printed next (``followed_by``: getty's ``login:``), and at the
        # shell's own leaving words when they are on the screen. With neither (dash on
        # ssh), the whole rest is the answer and must be empty, as it is there.
        after = str(entry.get("followed_by") or "").strip()
        if after and after in text:
            # the last occurrence: what the double printed after the shell ended comes last
            # on the screen, and the shell's own output may hold the same text earlier
            text = text[: text.rindex(after)].strip()
        own = str(entry["output"]).strip()
        if own and text.startswith(own):
            text = own
    return text


def _unfinished(entry: dict[str, Any]) -> bool:
    return bool(entry.get("cut_off") or entry.get("open_at_call_end"))


def _take(command: str, ran: list[dict[str, Any]], kind: str) -> dict[str, Any] | None:
    """Remove and return the first *kind* entry of *command*, in order, finished or not.

    Removed, so no entry is matched twice. An unfinished one is the caller's to
    report as such: a later finished run of the same text is never taken in its place.
    """
    for index, entry in enumerate(ran):
        if entry["command"] == command and entry_kind(entry) == kind:
            return ran.pop(index)
    return None


def check_line(
    result: Any, ran: list[dict[str, Any]], recorder: Recorder, ledger: Ledger
) -> dict[str, Any]:
    """An application's answer (a ``ShellResult``) against what the model's program answered.

    The product returns the line sent and the text before the next prompt;
    the row shows those and who the program answered as, nothing the
    product did not return (no status of the line, no directory).
    """
    entry = _take(result.command, ran, LINE)
    if entry is None:
        ledger.fault(
            "outcome", f"an application answered a line the model never ran: {result.command!r}"
        )
        return {}
    if _unfinished(entry):
        return {
            "line": recorder.clean(result.command),
            "ran_as": entry["user"],
            "output": "unfinished",
        }
    expected = str(entry["output"]).removesuffix("\n")
    row: dict[str, Any] = {
        "line": recorder.clean(result.command),
        "ran_as": entry["user"],
        "output": "agrees" if result.output.removesuffix("\n") == expected else "disagrees",
    }
    if row["output"] == "disagrees":
        row["got"] = recorder.clean(result.output)
        row["model"] = recorder.clean(expected)
    return row


def check_file(
    files: Files,
    path: str,
    data: bytes,
    owner: int | None,
    mode: int | None,
    *,
    owned: bool = True,
) -> str:
    """A transferred file against the file model: ``"agrees"`` or what differs.

    *owner* ``None`` (no account is expected to own it) is not compared, and the
    answer says so; on a world with no owners (*owned* false) there is none to compare,
    and nothing is said.
    """
    try:
        node = files.stat(ROOT, posixpath.normpath(path))
    except (MissingError, DeniedError):
        return "the file is not there"
    differs = []
    if node.data != data:
        differs.append("bytes")
    if owner is not None and node.uid != owner:
        differs.append("owner")
    if mode is not None and node.mode & 0o7777 != mode:
        differs.append("mode")
    answer = "agrees" if not differs else "differs in " + ", ".join(differs)
    return answer if owner is not None or not owned else f"{answer} (owner not checked)"


def file_now(
    there: "Planted | None",
    asked: "Planted | None",
    before: "Planted | None",
    *,
    ok: bool,
    owned: bool = True,
) -> str:
    """What is at a path the call named, against what it asked and what was there before.

    One vocabulary for a put's remote file and a get's local one. *tail* is
    `` though otto reported success`` after a call otto reported as a success; *said*
    is `` (bytes compared; owner, mode not stated)``, naming only the fields the plant
    leaves unstated, wherever a comparison with the plant decides the answer:

    * ``as asked``: the bytes, and the owner and mode where the call asked them;
    * ``as asked, as it was before the call<said>``: the plant already was what was asked;
    * ``unchanged<said><tail>``: exactly as planted;
    * ``changed, differs from what was asked in <bytes, owner, mode>``;
    * ``present, though the call had nothing to give<tail>``: *asked* is ``None`` (a get
      of a missing remote file) and something is there that is not the plant;
    * ``not a file``: a directory or other non-file is there;
    * ``removed<tail>``: a planted file is gone;
    * ``absent<tail>``: nothing was or is there.

    Says what is there; it never makes the row's check agree.
    """
    tail = " though otto reported success" if ok else ""
    said = ""
    # On a world with no owners or modes (*owned* false) bytes are all there is: nothing
    # was left unstated, and nothing is said.
    if before is not None and owned:
        unstated = [n for n, v in (("owner", before.owner), ("mode", before.mode)) if v is None]
        said = f" (bytes compared; {', '.join(unstated)} not stated)" if unstated else ""
    if there is None:
        return f"removed{tail}" if before is not None else f"absent{tail}"
    if there.kind != "f":
        return "not a file"
    as_planted = before is not None and not _differs(there, before)
    if asked is None:
        return (
            f"unchanged{said}{tail}"
            if as_planted
            else f"present, though the call had nothing to give{tail}"
        )
    differs = _differs(there, asked)
    if not differs:
        return f"as asked, as it was before the call{said}" if as_planted else "as asked"
    if as_planted:
        return f"unchanged{said}{tail}"
    return "changed, differs from what was asked in " + ", ".join(differs)


def _differs(there: "Planted", wanted: "Planted") -> list[str]:
    """The fields of *wanted* that *there* does not have; a field *wanted* leaves unstated
    (``None``) is not compared (the caller names it)."""
    out = []
    if there.data != wanted.data:
        out.append("bytes")
    if wanted.owner is not None and there.owner != wanted.owner:
        out.append("owner")
    if wanted.mode is not None and there.mode != wanted.mode:
        out.append("mode")
    return out


def _elsewhere(transfer: Transfer, remote: str, files: Files, ledger: Ledger) -> str | None:
    """The recipe's other file for *remote*, held to what it must be: there, with other bytes.

    A recipe that names one holding no file, or the asked file's own bytes, is a fault.
    """
    other = transfer.elsewhere.get(remote)
    if other is None:
        return None
    try:
        theirs = files.read(ROOT, other)
    except (MissingError, DeniedError, IsDirectoryError):
        ledger.fault("outcome", f"the recipe's elsewhere {other!r} holds no file")
        return None
    try:
        asked = files.read(ROOT, remote)
    except (MissingError, DeniedError, IsDirectoryError):
        asked = None
    if asked == theirs:
        ledger.fault(
            "outcome", f"the recipe's elsewhere {other!r} holds the same bytes as {remote!r}"
        )
        return None
    return other


def check_fetched(
    local: Path,
    files: Files,
    path: str,
    elsewhere: str | None = None,
    *,
    ledger: Ledger | None = None,
) -> str:
    """A fetched file's local bytes against the remote file in the model.

    *elsewhere*: another remote file of the same name the recipe planted; a fetch whose bytes
    are that file's is named as such. That file gone (the call removed it) is a fault on
    *ledger*: the recipe's decoy is no longer there to compare with.
    """
    try:
        expected = files.read(ROOT, path)
    except (MissingError, DeniedError):
        return "the remote file is not there"
    if not local.is_file():
        return "the local file was not fetched"
    got = local.read_bytes()
    if got == expected:
        return "agrees"
    if elsewhere is not None:
        try:
            decoy = files.read(ROOT, elsewhere)
        except (MissingError, DeniedError, IsDirectoryError) as exc:
            why = f"the recipe's other file {elsewhere} is not there to compare with ({exc})"
            if ledger is None:
                raise HarnessFault(why) from exc
            raise ledger.fault("check", why) from exc
        if got == decoy:
            return f"fetched, but not the file asked for: the one at {elsewhere}"
    return "differs in bytes"


def _timeout_errors() -> tuple[type[BaseException], ...]:
    """The exceptions that say otto's own timeout ran out, named one by one."""
    import asyncio

    from otto.host.app_shell import AppShellTimeoutError
    from otto.suite._retry import RetryAttemptTimeoutError
    from otto.utils import WaitTimeoutError

    return (
        TimeoutError,
        asyncio.TimeoutError,
        WaitTimeoutError,
        AppShellTimeoutError,
        RetryAttemptTimeoutError,
    )


def timed_out(
    outcome: dict[str, Any], returned: object, raised: BaseException | None, *, asked: bool
) -> bool:
    """Whether a call ended because otto's own timeout ran out after the world was asked.

    The one place an expired timeout is an outcome rather than a defect:

    * raised: the outcome is ``failed-after-attempt`` and the error is one of
      :func:`_timeout_errors` (by class, never by name);
    * returned: the outcome is ``failed`` or ``failed-after-attempt``, the
      world was asked during the call, and otto's result says ``timed_out``.
    """
    kind = outcome.get("outcome")
    if raised is not None:
        return kind == FAILED_AFTER_ATTEMPT and isinstance(raised, _timeout_errors())
    if kind not in (FAILED, FAILED_AFTER_ATTEMPT) or not asked:
        return False
    from otto.result import CommandResult, Results

    if isinstance(returned, Results):
        return any(entry.timed_out for entry in returned)
    return isinstance(returned, CommandResult) and returned.timed_out
