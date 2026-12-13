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
``user=`` or ``as_user()`` reach one; for ``sudo=True``, exactly ``root``,
behind one line of otto's sudo prompt where sudo asks the login its
password, and where the device's sudo asks and then refuses the login
(:attr:`~tests.conformance._resolved.SudoFact.may_sudo`), on ``run`` the prompt
line, sudo's refusal and status 1, and on ``exec`` otto's ``PasswordRefusedError``
(:class:`~tests.conformance._options.Denied`; the prompt line's entry rule is
:func:`~tests.conformance._options.sudo_prompts`). A road the family declares refused is
``exec-options``' promise and is not asked here.

Two roads are asked on the ``run`` entry's item alone, since neither goes
through the entry: the named handle after ``switch_user`` (not on a console
that serves one client, as ``test_frame_session_contract.py`` says), and
the confinement of a user reached through a proxy. Confinement: the login
places a file in the cell's remote directory, mode 600, and reads it back
exactly; the proxy user is refused it; after ``chmod 644`` the proxy user
reads it exactly, so the refusal is shown to be the mode's doing. That needs
the login to be a real account, so it is not asked where the login is the
hermetic stand-in (:attr:`~tests.conformance._resolved.ResolvedCell.login_stand_in`).

On the proxied leg a call that names no user must answer the leg's login
(:attr:`~tests.conformance._resolved.ResolvedCell.login`): the one proof on
the bed that the proxy's hop ran.

The domain is the cells with a second user or a user reached through a proxy
(:func:`applicable_cell`): a cell with neither has no road to ask.

Not to be confused with :mod:`otto.testing.conformance`, which asserts that
pluggable backend interfaces conform. This tree is about host contracts.
"""

from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from otto.host.host import BaseHost
from otto.result import CommandResult
from otto.testing import OutputCase
from tests.conformance._console_safety import opens_a_single_client_console
from tests.conformance._entry import RUN, issue, opened
from tests.conformance._frame_stimuli import (
    assert_a_spliced_marker_is_refused,
    assert_refused,
    minted_marker_case,
)
from tests.conformance._framing import (
    clean,
    ids_since,
    judge_removals,
    remove_keeping_value,
)
from tests.conformance._mints import mint_mark
from tests.conformance._options import (
    Denied,
    OptionArm,
    fresh_token,
    honours_user,
    identity_roads,
    issue_arm,
    value_mismatch,
)
from tests.conformance._output_cases import mismatches
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]

SESSION_NAME = "otto-cf-frame-identity"
"""The name the contract opens the named handle it switches under."""


def applicable_cell(resolved: ResolvedCell) -> bool:
    """Whether *resolved* has a road to another user: a second user or a proxy user."""
    return resolved.switch_user is not None or bool(resolved.proxy_users)


def whoami_case(resolved: ResolvedCell, user: str) -> OutputCase:
    """The vocabulary's who-am-I command, whose exact value as *user* is *user*."""
    whoami = resolved.vocabulary.whoami_command
    assert whoami is not None, (
        f"{cell_label(resolved)}: its vocabulary has no command that names the user, but the "
        f"cell has a second user or a proxy user"
    )
    return OutputCase(id=f"as {user}", command=whoami, writes=f"{user}\n".encode())


async def raised_instead(
    error: "type[Exception]", call: "Awaitable[CommandResult]"
) -> "str | None":
    """Why awaiting *call* did not raise *error*; ``None`` if it did."""
    try:
        result = await call
    except error:
        return None
    return f"answered {result.output!r} ({result.retcode}) instead of raising {error.__name__}"


def switches_a_handle(resolved: ResolvedCell, host: BaseHost) -> bool:
    """Whether the named-handle road is asked: on the ``run`` item, where a handle may open."""
    return (
        resolved.entry == RUN
        and resolved.switch_user is not None
        and honours_user(host)
        and not opens_a_single_client_console(resolved)
    )


def confined_users(resolved: ResolvedCell) -> "list[str]":
    """The proxy users whose confinement is asked: on the ``run`` item, with a real login."""
    if resolved.entry != RUN or resolved.login_stand_in:
        return []
    return [proxy.login for proxy in resolved.proxy_users]


async def assert_confined(
    host: BaseHost, resolved: ResolvedCell, proxy_user: str, scratch: Path
) -> None:
    """*proxy_user* is refused a mode-600 file of the login's, and reads it once it is 644.

    The login places the file (``umask 077``) and reads it back exactly, so
    it exists and is the login's to read; the proxy user is refused it; after
    ``chmod 644`` the proxy user reads it exactly, so the refusal was the
    mode's and an otto that ran the read as the login or as root could not
    pass. The removal goes through the ``run`` session the body holds, in a
    ``finally`` whose value is judged only once the body has passed.
    """
    label = cell_label(resolved)
    token = fresh_token()
    path = scratch / f"{fresh_token()}.secret"
    read = f"cat {path}"
    removals: "list[tuple[CommandResult, str]]" = []
    try:
        placed = await issue(host, resolved, f"(umask 077; printf '%s\\n' {token} > {path})")
        assert (placed.output, placed.retcode) == ("", 0), f"{label}: placing: {placed.output!r}"
        own = await issue(host, resolved, read)
        assert (own.output, own.retcode) == (token, 0), f"{label}: the login read {own.output!r}"
        denied = await issue(host, resolved, read, user=proxy_user)
        opened_up = await issue(host, resolved, f"chmod 644 {path}")
        assert opened_up.retcode == 0, f"{label}: chmod answered {opened_up.output!r}"
        allowed = await issue(host, resolved, read, user=proxy_user)
    finally:
        await remove_keeping_value(host, f"rm -f {path}", removals, on_run=True)
    assert denied.retcode != 0, f"{label}: {proxy_user} read a mode-600 file of the login's"
    assert token not in denied.output, f"{label}: {proxy_user} was shown {denied.output!r}"
    assert (allowed.output, allowed.retcode) == (token, 0), (
        f"{label}: {proxy_user} could not read the file once it was 644: {allowed.output!r} "
        f"({allowed.retcode}), so the refusal was not the mode's doing"
    )
    judge_removals(removals, label)


@pytest.mark.entries("run", "exec")
@pytest.mark.legs("proxied")
@pytest.mark.observable(
    "the value of a command naming the user, sent with user=, inside as_user(), on a named "
    "handle after switch_user, with sudo=True and as a user reached through a login proxy: "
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
        roads = identity_roads(resolved_cell, host)
        wrong: "list[str]" = []
        if resolved_cell.login is not None:
            case = whoami_case(resolved_cell, resolved_cell.login)
            got = await issue(host, resolved_cell, case.command)
            wrong += [f"no user named: {why}" for why in mismatches([got], [case])]
        for road in roads:
            assert not isinstance(road.expected, type), road
            if isinstance(road.expected, Denied) and road.expected.raises is not None:
                why = await raised_instead(
                    road.expected.raises, issue_arm(host, resolved_cell, road)
                )
                wrong += [] if why is None else [f"{road.name}: {why}"]
                continue
            got = await issue_arm(host, resolved_cell, road)
            why = value_mismatch(road.expected, got.output, got.retcode, exact=True)
            wrong += [] if why is None else [f"{road.name}: {why}"]
        handle = switches_a_handle(resolved_cell, host)
        if handle:
            other = resolved_cell.switch_user
            assert other is not None
            case = whoami_case(resolved_cell, other)
            async with host.open_session(SESSION_NAME) as session:
                await session.switch_user(user=other)
                got = clean((await session.run(case.command)).only, resolved_cell, case.command)
            wrong += [f"switch_user: {why}" for why in mismatches([got], [case])]
        assert not wrong, f"{label}: {wrong}"
        confined = confined_users(resolved_cell)
        for proxy_user in confined:
            await assert_confined(host, resolved_cell, proxy_user, remote_scratch)
    note_observable(
        f"the user reached down {', '.join(road.name for road in roads)}"
        + (", switch_user on a named handle" if handle else "")
        + (
            f"; the leg's login {resolved_cell.login!r} with no user named"
            if resolved_cell.login
            else ""
        )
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
    """The road the control takes: ``user=`` the second user, else the first proxy user."""
    road = next((one for one in identity_roads(resolved, host) if "user" in one.kwargs), None)
    assert road is not None, f"{cell_label(resolved)}: no user= road to take"
    return road


@pytest.mark.entries("run", "exec")
@pytest.mark.legs("proxied")
@pytest.mark.positive_control("frame-identity")
@pytest.mark.frame_leak_expected(
    "the control has the host print a marker minted in the item as another user, to prove "
    "the value check refuses it and the console, console.log and verbose.log each show it"
)
async def test_control_a_frame_printed_as_another_user_is_refused_and_seen_in_every_sink(
    resolved_cell: ResolvedCell,
) -> None:
    """The contract's control, down ``user=``.

    Three calls as the other user: the who-am-I command, exact; that value
    with a BEGIN line of an id its session minted spliced in, which
    :func:`~tests.conformance._framing.clean` must refuse; and the plant of a
    marker minted in this item, which ``clean`` must refuse and the item's
    frame verdict requires in the console, ``console.log`` and
    ``verbose.log``. Nothing is written on the far side.
    """
    label = cell_label(resolved_cell)
    mark = mint_mark()
    async with opened(resolved_cell) as host:
        road = control_road(resolved_cell, host)
        user = road.kwargs["user"]
        case = whoami_case(resolved_cell, user)
        got = await issue(host, resolved_cell, case.command, user=user)
        assert mismatches([got], [case]) == [], f"{label}: {got.output!r} ({got.retcode})"
        assert_a_spliced_marker_is_refused(got, case.command, resolved_cell, ids_since(mark))
        injected = minted_marker_case(resolved_cell.vocabulary)
        await assert_refused(
            issue(host, resolved_cell, injected.command, user=user),
            label,
            f"the minted marker printed as {user}",
        )
