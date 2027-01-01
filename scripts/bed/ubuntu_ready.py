"""What "ready" and "failed" mean for an Ubuntu guest, whichever way its hop is reached.

The runner's bring-up reaches a hop with ``docker exec`` and ``make module-guests`` with ssh; both
ask the functions here, so a guest is ready, or has failed, by one decision. The way to the hop is
a parameter (:data:`OnHop`): a function that runs one command there and answers its status and its
standard output.

This file imports the guest table and ``scripts/bed/common.py`` and nothing else of the project, so
that the lane's command does not reach the runner's bring-up, the guest files or the image store.
"""

from collections.abc import Callable, Sequence
from typing import NamedTuple, TypeVar

from otto.utils import WaitTimeoutError, wait_for
from scripts.bed.common import BedError
from scripts.render_chaos_guest_seed import UbuntuGuest, console_log

STOPPED = ("inactive", "failed")
"""The states of a unit that is not running: a guest that ended, and what a stop is read back as."""
GREP_ANSWERED = (0, 1)
"""The statuses of a ``grep`` that looked: a match, and none. Any other is no answer: 2 could not
read the file, 255 is ssh's own, and a negative one is an ssh that a signal ended."""
CLOUD_INIT_DONE = r"Cloud-init v\. .* finished at"
"""What cloud-init prints to the console when it is done, a ``grep`` pattern."""

UNIT_PROPERTIES = ("LoadState", "UnitFileState", "ActiveState", "NRestarts", "InvocationID")
"""What one ``systemctl show`` reads of a guest's unit."""

CONSOLE_TAILS = (
    'n=$1; log=$2; for f in "$log".* "$log"; do [ -f "$f" ] || continue; '
    'echo "== $f"; tail -n "$n" "$f"; done'
)
"""Prints the last lines of each console file of one guest: the current one and the ones of its
earlier boots (``console.log.1``, ``console.log.2``)."""


class Answer(NamedTuple):
    """What a command run on a hop answered."""

    returncode: int
    stdout: str
    stderr: str = ""


OnHop = Callable[[Sequence[str]], Answer]
"""How a command reaches the guest's hop: it runs there and answers its status and output. It does
not raise for a command that fails; a command that cannot be run answers a status above 1."""

Item = TypeVar("Item")


def unit_state(on: OnHop, unit: str, where: str = "") -> "tuple[dict[str, str], str]":
    """Read *unit*'s :data:`UNIT_PROPERTIES` in one ``systemctl show``.

    Returns the state and an empty string, or an empty state and why it could not be read (*where*
    names the hop in that message).
    """
    command = ["systemctl", "show"]
    for name in UNIT_PROPERTIES:
        command += ["-p", name]
    shown = on([*command, unit])
    state: "dict[str, str]" = {}
    for line in shown.stdout.splitlines():
        name, _, value = line.partition("=")
        state[name] = value
    if shown.returncode != 0 or "ActiveState" not in state:
        return {}, f"the state of {unit} could not be read in {where} (status {shown.returncode})"
    return state, ""


def ready(
    on: OnHop, guest: UbuntuGuest, errors: "list[str] | None" = None, *, where: "str | None" = None
) -> bool:
    """Say whether *guest* is ready: THE one decision of an Ubuntu guest's readiness.

    It is ready when its unit is ``active`` and this start's console says that cloud-init finished.

    The console file is the one the unit writes in its hop and that each start moves away first, so
    the log of an earlier start is another file and is never read. A guest is ready only when its
    state was read: a probe that failed to run is no answer, the guest is not ready, and the reason
    is appended to *errors*. A console that has no such line is no error. *where* names the hop in
    the messages (default: the guest's hop).
    """
    where = where or guest.hop
    state, error = unit_state(on, guest.unit, where)
    if error:
        if errors is not None:
            errors.append(error)
        return False
    if state.get("ActiveState") != "active":
        return False
    done = on(["grep", "-q", CLOUD_INIT_DONE, console_log(guest)])
    if done.returncode not in GREP_ANSWERED:
        if errors is not None:
            errors.append(
                f"{console_log(guest)} could not be read in {where} (status {done.returncode})"
            )
        return False
    return done.returncode == 0


def failure(
    on: OnHop, guest: UbuntuGuest, errors: "list[str] | None" = None, *, where: "str | None" = None
) -> str:
    """Return why *guest* has failed, or an empty string when nothing says it has.

    It has failed when its unit is ``failed`` or ``inactive``, when systemd has restarted the unit
    (a guest that ends is started again by a ``Restart=`` unit, and answers as a healthy one
    though what it held is gone; a restart since the start the bed made is a crash), or when the
    console of this start says ``Kernel panic``. A command that cannot be answered says nothing:
    the wait goes on, its reason is appended to *errors*, and its own time limit ends it.
    """
    where = where or guest.hop
    state, error = unit_state(on, guest.unit, where)
    if error:
        if errors is not None:
            errors.append(error)
        return ""
    return ended(state, guest.unit) or panic_line(on, guest, errors, where=where)


def ended(state: "dict[str, str]", unit: str) -> str:
    """Return why *state* (:func:`unit_state`) says *unit* has ended or restarted, or ""."""
    if state.get("ActiveState") in STOPPED:
        return f"{unit} is {state['ActiveState']}"
    restarts = state.get("NRestarts", "0")
    if restarts.isdigit() and int(restarts) > 0:
        return f"{unit} was restarted by systemd {restarts} time(s)"
    return ""


def in_start(state: "dict[str, str]", start: str) -> bool:
    """Say whether *state* (:func:`unit_state`) is of a unit that runs in *start*.

    *start* is an ``InvocationID``. Each start of a unit has its own, whoever made it, so this
    holds where a restart count was set back to zero.
    """
    return state.get("ActiveState") == "active" and state.get("InvocationID") == start


def not_intact(on: OnHop, unit: str, start: str, where: str) -> str:
    """Return why *unit* is not still in *start*, the ``InvocationID`` the bed noted, or "".

    The look after a lane, when no answer is a failure too.
    """
    state, error = unit_state(on, unit, where)
    if error:
        return error
    if in_start(state, start):
        return ""
    now = state.get("ActiveState") or "in no state"
    return ended(state, unit) or f"{unit} is {now}, not in the start that the bed brought up"


def panic_line(
    on: OnHop, guest: UbuntuGuest, errors: "list[str] | None" = None, *, where: "str | None" = None
) -> str:
    """Return the line of the console of *guest*'s current start that says ``Kernel panic``, or "".

    The one look at a console for a panic: the wait for a start and the bed reap ask it. A console
    that cannot be read says nothing and its reason is appended to *errors*.
    """
    where = where or guest.hop
    looked = on(["grep", "-m", "1", "Kernel panic", console_log(guest)])
    if looked.returncode not in GREP_ANSWERED and errors is not None:
        errors.append(
            f"{console_log(guest)} could not be read in {where} (status {looked.returncode})"
        )
    panic = looked.stdout.strip()
    return f"its console says: {panic}" if panic else ""


def console_command(guest: UbuntuGuest, lines: int) -> "list[str]":
    """Return the command that prints the end of every console file of *guest*, on its hop.

    The one spelling of it, for a failed guest, a guest not ready and the diagnostics: the
    boot that matters may be an earlier one, and each is a file of its own.
    """
    return ["sh", "-c", CONSOLE_TAILS, "sh", str(lines), console_log(guest)]


def wait_ready(
    items: "Sequence[Item]",
    *,
    ready: "Callable[[Item, list[str]], bool]",
    failure: "Callable[[Item, list[str]], str]",
    label: "Callable[[Item], str]",
    tails: "Callable[[Sequence[Item]], str]",
    timeout_s: float,
    poll_s: float,
) -> None:
    """Wait until every item is *ready*, watching all of them until the last is.

    Until then every item is watched, those that were ready already too (*failure*): one that
    has failed ends the wait at once with its *tails*, and is not waited for. The time is looked
    at between rounds. Each question has its own limit, so the wait ends at most one round late.
    A round that finds the last item ready ends with a sweep of *failure* over every item, after
    the probes, not before: an item that ended while they ran must not pass as ready, and the
    sweep must be conclusive for every item (one whose state could not be read says nothing, so
    the wait goes on).

    Raises:
        BedError: An item has failed, naming it (*label*) and why, with its tails; or the time ran
            out, naming each item that was not ready, the probe errors and the tails.
    """
    pending = list(items)
    unsure: "list[Item]" = []
    errors: "list[str]" = []

    def done() -> bool:
        errors.clear()
        unsure.clear()
        still: "list[Item]" = []
        for item in pending:
            mine: "list[str]" = []
            if not ready(item, mine):
                still.append(item)
            errors.extend(f"{label(item)}: {line}" for line in mine)
        pending[:] = still
        for item in items:
            mine = []
            why = failure(item, mine)
            if why:
                raise BedError(f"{label(item)} failed: {why}\n{tails([item])}")
            if mine:
                unsure.append(item)
                errors.extend(f"{label(item)}: {line}" for line in mine)
        return not pending and not unsure

    def message() -> str:
        late_items = [item for item in items if item in pending or item in unsure]
        late = ", ".join(label(item) for item in late_items)
        why = "".join(f"\nprobe error: {line}" for line in errors)
        return (
            f"{timeout_s:g} s passed and these guests were not ready: {late}{why}\n"
            f"{tails(late_items)}"
        )

    try:
        wait_for(done, timeout_s, interval=poll_s, on_timeout=message)
    except WaitTimeoutError as exc:
        raise BedError(str(exc)) from exc
