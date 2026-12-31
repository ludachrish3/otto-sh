"""What every way of reaching a user owes a person reading the output: none of otto's frame.

The identity half of the frame contract (``test_frame_contract.py`` is the
output half, ``test_frame_session_contract.py`` the named-session half). otto
reaches a user other than the login by several roads, and each one types
something of its own around the command: ``user=`` on a call, an
``as_user()`` scope, a named handle switched with ``switch_user``,
``sudo=True``, and a user the lab declares as reachable only through a login
proxy. A leak was once seen only when the user was reached through a proxy,
so each road is asked once, with one single-line call: the vocabulary's way
of asking who the user is
(:attr:`~tests.conformance._vocabulary.Vocabulary.whoami_command`), read
through :func:`~tests.conformance._framing.clean`. The sinks are judged for
every item by the capture every item of this tree runs inside.

The roads and what each owes are the options table's own
(:func:`~tests.conformance._options.identity_roads`, judged by
:func:`~tests.conformance._options.value_mismatch`): exactly the user, where
``user=`` or ``as_user()`` reach one (the second user, and each user reached
through a proxy); for ``sudo=True``, exactly ``root``,
behind one line of otto's sudo prompt where sudo asks the login its
password, and where the device's sudo asks and then refuses the login
(:attr:`~tests.conformance._resolved.SudoFact.may_sudo`), on ``run`` the prompt
line, sudo's refusal and status 1, and on ``exec`` otto's ``PasswordRefusedError``
(:class:`~tests.conformance._options.Denied`, naming the login; the prompt line's entry
rule is :func:`~tests.conformance._options.elevation_owed`). A road the family declares refused is
``exec-options``' promise and is not asked here.

The named handle after ``switch_user`` is an item of its own, the ``session`` entry's
(not on a console that serves one client, as ``test_frame_session_contract.py`` says).
The confinement of a user reached through a proxy is asked on the ``run`` item alone:
the entry is no part of what it proves. Confinement: a file of
the login's, mode 600, is placed in the cell's remote directory as root
through the cell's setup road (:func:`~tests.conformance._owned_files.owned_file`,
which proves its owner, its mode and root's read of it); the proxy user is
refused it, by the reader's own refusal naming that file
(:func:`~tests.conformance._owned_files.judge_refused`); once it is open to
all the proxy user reads it exactly
(:func:`~tests.conformance._owned_files.judge_read`), so the refusal is shown
to be the mode's doing. That needs real file permissions and a real, known
login, so it is asked only where
:func:`~tests.conformance._options.proves_files` says so.

On the proxied leg a call that names no user must answer the leg's login
(:attr:`~tests.conformance._resolved.ResolvedCell.login`): the one proof on
the bed that the proxy's hop ran.

The domain is the cells with a second user or a user reached through a proxy
(:func:`applicable_cell`): a cell with neither has no road to ask.

Not to be confused with :mod:`otto.testing.conformance`, which asserts that
pluggable backend interfaces conform. This tree is about host contracts.
"""

import contextlib
import dataclasses
from collections.abc import AsyncIterator, Awaitable, Callable
from functools import partial
from pathlib import Path

import pytest

from otto.host.host import BaseHost
from otto.result import CommandResult
from otto.testing import OutputCase
from otto.utils import Status
from tests.conformance._entry import PROXIED, RUN, SESSION, issue, opened
from tests.conformance._frame_stimuli import (
    assert_a_spliced_marker_is_refused,
    assert_every_value_is_compared,
    assert_refused,
    minted_marker_case,
)
from tests.conformance._framing import ids_since
from tests.conformance._identity import (
    run_on_handle,
    switched_handle,
    takes_a_handle,
    whoami_case,
)
from tests.conformance._mints import mint_mark
from tests.conformance._options import (
    Answer,
    OptionArm,
    Refusal,
    answered,
    caught_refusal,
    described,
    identity_roads,
    issue_arm,
    naming_another,
    owed_refusal,
    proves_files,
    value_mismatch,
)
from tests.conformance._output_cases import mismatches
from tests.conformance._owned_files import (
    judge_read,
    judge_refused,
    opened_up,
    owned_file,
    read_command,
    setup_host,
)
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]

SESSION_NAME = "otto-cf-frame-identity"
"""The name the contract opens the named handle it switches under."""


def applicable_cell(resolved: ResolvedCell) -> bool:
    """Whether *resolved* has a road to another user by its entry: a second user or a proxy
    user, and on the ``session`` entry a second user a named handle can be switched to."""
    if resolved.entry == SESSION:
        return takes_a_handle(resolved)
    return resolved.switch_user is not None or bool(resolved.proxy_users)


async def raised_instead(refusal: Refusal, call: "Awaitable[CommandResult]") -> "str | None":
    """Why awaiting *call* did not raise *refusal* (:meth:`Refusal.matches`); ``None`` if it
    did. An error of another class propagates as itself
    (:func:`~tests.conformance._options.caught_refusal`)."""
    try:
        result = await call
    except Exception as error:  # noqa: BLE001 - caught_refusal re-raises any other class
        caught = caught_refusal(error, refusal)
        return None if refusal.matches(caught) else f"{described(caught)}, not {refusal}"
    return f"{answered(result)} instead of raising {refusal}"


def confined_users(resolved: ResolvedCell) -> "list[str]":
    """The proxy users whose confinement is asked: on the ``run`` item, where file
    permissions are proved (:func:`~tests.conformance._options.proves_files`)."""
    if resolved.entry != RUN or not proves_files(resolved):
        return []
    return [proxy.login for proxy in resolved.proxy_users]


async def assert_the_handle_is_them(
    host: BaseHost, resolved: ResolvedCell, note_observable: "Callable[[str], None]"
) -> None:
    """The ``session`` item: a named handle, once switched, answers as the second user."""
    other = resolved.switch_user
    assert other is not None
    case = whoami_case(resolved, other)
    async with switched_handle(host, SESSION_NAME, other) as session:
        got = await run_on_handle(session, resolved, case.command)
    assert_answers([got], [case], cell_label(resolved))
    note_observable("the user reached down switch_user on a named handle")


def assert_answers(got: "list[CommandResult]", cases: "list[OutputCase]", label: str) -> None:
    """Each of *got* is its case's answer, exact."""
    wrong = mismatches(got, cases)
    assert not wrong, f"{label}: switch_user: {wrong}"


async def assert_confined(
    host: BaseHost, resolved: ResolvedCell, proxy_user: str, scratch: Path
) -> None:
    """*proxy_user* is refused a mode-600 file of the login's, and reads it once it is 644.

    The file is placed, proved and removed as root through the cell's setup
    road (:func:`~tests.conformance._owned_files.owned_file`), never by the
    road under test; the proxy user is refused it, by the reader's refusal of
    that path; once it is open to all the proxy user reads it exactly, so the
    refusal was the mode's and an otto that ran the read as the login or as
    root could not pass.
    """
    label = cell_label(resolved)
    owner = resolved.login
    assert owner is not None, f"{label}: confinement needs the cell's login"
    async with (
        setup_host(host, resolved) as setup,
        owned_file(setup, resolved, scratch, owner=owner) as file,
    ):
        read = read_command(resolved.vocabulary, file.path)
        denied = await issue(host, resolved, read, user=proxy_user)
        await opened_up(setup, resolved, file)
        allowed = await issue(host, resolved, read, user=proxy_user)
    judge_refused(denied, file, label, f"{proxy_user}, at mode 600,")
    judge_read(allowed, file, label, f"{proxy_user}, open to all,")


@pytest.mark.entries("run", "exec", "session")
@pytest.mark.legs("proxied")
@pytest.mark.observable(
    "the value of a command naming the user, sent with user=, inside as_user(), with "
    "sudo=True and as a user reached through a login proxy, and on the session item on a named "
    "handle after switch_user: "
    "the user that road reaches, and none of otto's frame in it or in the console, "
    "console.log or verbose.log; on the proxied leg a call naming no user answers the leg's "
    "login; a proxy user is refused a mode-600 file of the login's and reads it once it is 644"
)
async def test_each_way_in_keeps_the_frame_hidden(
    resolved_cell: ResolvedCell, remote_scratch: Path, note_observable: "Callable[[str], None]"
) -> None:
    """Each road to a user answers what the options table says it owes, with no frame."""
    label = cell_label(resolved_cell)
    async with opened(resolved_cell) as host:
        if resolved_cell.entry == SESSION:
            await assert_the_handle_is_them(host, resolved_cell, note_observable)
            return
        roads = identity_roads(resolved_cell, host)
        wrong: "list[str]" = []
        leg_login = resolved_cell.login if resolved_cell.leg == PROXIED else None
        if leg_login is not None:
            case = whoami_case(resolved_cell, leg_login)
            got = await issue(host, resolved_cell, case.command)
            wrong += [f"no user named: {why}" for why in mismatches([got], [case])]
        for road in roads:
            assert not isinstance(road.expected, type), road
            refusal = owed_refusal(road.expected)
            if refusal is not None:
                why = await raised_instead(refusal, issue_arm(host, resolved_cell, road))
                wrong += [] if why is None else [f"{road.name}: {why}"]
                continue
            got = await issue_arm(host, resolved_cell, road)
            why = value_mismatch(
                road.expected, got.output, got.retcode, timed_out=got.timed_out, exact=True
            )
            wrong += [] if why is None else [f"{road.name}: {why}"]
        assert not wrong, f"{label}: {wrong}"
        confined = confined_users(resolved_cell)
        for proxy_user in confined:
            await assert_confined(host, resolved_cell, proxy_user, remote_scratch)
    note_observable(
        f"the user reached down {', '.join(road.name for road in roads)}"
        + (f"; the leg's login {leg_login!r} with no user named" if leg_login else "")
        + (
            f"; {', '.join(confined)} refused a mode-600 file and let read it at 644"
            if confined
            else ""
        )
    )


# ==========================================================================
# POSITIVE CONTROL -- proof that this observable CAN GO RED on this cell
# ==========================================================================


def control_road(resolved: ResolvedCell, host: BaseHost) -> OptionArm:
    """The road the control of a ``run`` or an ``exec`` item takes: ``user=`` the
    second user, else the first proxy user."""
    road = next((one for one in identity_roads(resolved, host) if "user" in one.kwargs), None)
    assert road is not None, f"{cell_label(resolved)}: no user= road to take"
    return road


def assert_the_roads_judge_refuses(got: CommandResult, user: str, label: str) -> None:
    """The judge of each road takes *got* as *user*'s answer, and refuses it with its word, its
    status or its completion alone wrong."""

    def why(one: CommandResult) -> "str | None":
        return value_mismatch(
            Answer(user), one.output, one.retcode, timed_out=one.timed_out, exact=True
        )

    assert why(got) is None, f"{label}: {why(got)}"
    for planted in (
        dataclasses.replace(got, output=f"{got.output}x"),
        dataclasses.replace(got, retcode=got.retcode + 1),
        dataclasses.replace(got, timed_out=True),
    ):
        assert why(planted) is not None, f"{label}: the road's judge took {planted!r}"


async def assert_a_road_owed_a_refusal_is_judged(refusal: Refusal, label: str) -> None:
    """The judge of a road that owes *refusal* (:func:`raised_instead`) takes that error raised,
    and refuses a call that answered and the same error about another account."""

    async def raising(said: str) -> CommandResult:
        raise refusal.raises(said)

    async def answering() -> CommandResult:
        return CommandResult(status=Status.Success, output=refusal.account, command="c", retcode=0)

    said = refusal.spoken("host")
    why = await raised_instead(refusal, raising(said))
    assert why is None, f"{label}: {why}"
    misnamed = naming_another(said, refusal.account)
    for what, call in (("an answer", answering), ("another account's", lambda: raising(misnamed))):
        why = await raised_instead(refusal, call())
        assert why is not None, f"{label}: {what} was taken for {refusal}"


@contextlib.asynccontextmanager
async def _as_another_user(
    host: BaseHost, resolved: ResolvedCell
) -> "AsyncIterator[tuple[str, Callable[[str], Awaitable[CommandResult]]]]":
    """Another user, and a call sent as them by the item's own entry: on a handle switched to
    them for the ``session`` item, else down ``user=`` (:func:`control_road`)."""
    if resolved.entry == SESSION:
        other = resolved.switch_user
        assert other is not None
        async with switched_handle(host, SESSION_NAME, other) as session:
            yield other, partial(run_on_handle, session, resolved)
        return
    user = control_road(resolved, host).kwargs["user"]
    yield user, lambda command: issue(host, resolved, command, user=user)


@pytest.mark.entries("run", "exec", "session")
@pytest.mark.legs("proxied")
@pytest.mark.positive_control("frame-identity")
@pytest.mark.frame_leak_expected(
    "the control has the host print a marker minted in the item as another user, to prove "
    "the value check refuses it and the console, console.log and verbose.log each show it"
)
async def test_control_a_frame_printed_as_another_user_is_refused_and_seen_in_every_sink(
    resolved_cell: ResolvedCell,
) -> None:
    """The contract's control, as another user by the item's own entry.

    Three calls as the other user: the who-am-I command, exact, and refused
    once it is made wrong, the one before it right
    (:func:`~tests.conformance._frame_stimuli.assert_every_value_is_compared`),
    so is a road's own judge (:func:`~tests.conformance._options.value_mismatch`), and that of
    each road that owes a refusal instead (:func:`assert_a_road_owed_a_refusal_is_judged`); that
    value
    with a BEGIN line of an id its session minted spliced in, which
    :func:`~tests.conformance._framing.clean` must refuse; and the plant of a
    marker minted in this item, which ``clean`` must refuse and the item's
    frame verdict requires in the console, ``console.log`` and
    ``verbose.log``. Nothing is written on the far side.
    """
    label = cell_label(resolved_cell)
    mark = mint_mark()
    async with (
        opened(resolved_cell) as host,
        _as_another_user(host, resolved_cell) as (user, send),
    ):
        case = whoami_case(resolved_cell, user)
        got = await send(case.command)
        assert_every_value_is_compared(got, case, label)
        assert_the_roads_judge_refuses(got, user, label)
        roads = [] if resolved_cell.entry == SESSION else identity_roads(resolved_cell, host)
        for refusal in filter(None, (owed_refusal(road.expected) for road in roads)):
            await assert_a_road_owed_a_refusal_is_judged(refusal, label)
        assert_a_spliced_marker_is_refused(got, case.command, resolved_cell, ids_since(mark))
        injected = minted_marker_case(resolved_cell.vocabulary)
        await assert_refused(
            send(injected.command),
            label,
            f"the minted marker printed as {user}",
        )
