"""The owned-file fixture, against a host that records every call and keeps files in memory.

What it places, proves and removes, in which order, elevated, and never
through ``user=``; and what each failure raises: a fixture fault before the
body, the body's own error after it, and a cleanup failure only once the body
has passed.
"""

import asyncio
import contextlib
import dataclasses
import gc
import logging
import re
import weakref
from pathlib import Path
from typing import cast

import pytest

from otto.host.host import BaseHost
from otto.result import CommandResult, NotRunResult, Results, Status
from tests._fixtures.profiles import Cell
from tests.conformance import _identity, _owned_files
from tests.conformance._mints import watch_mints
from tests.conformance._owned_files import (
    OWNER_AND_MODE_TEMPLATE,
    OwnedFile,
    OwnedFileError,
    UnrecoveredError,
    judge_read,
    judge_refused,
    opened_up,
    owned_dir,
    owned_file,
    owner_and_mode,
)
from tests.conformance._resolved import ResolvedCell
from tests.conformance._vocabulary import POSIX

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _watched() -> None:
    watch_mints()


_SCRATCH = Path("/recorded-scratch")
_CREATING = r"sh -c 'umask 077 && set -C && echo (\S+) > (\S+)'"
_OWNING = r"sh -c 'chown (\S+) (\S+) && chmod (\d+) \S+'"
_LOGIN = "owner-login"


def _resolved() -> ResolvedCell:
    return ResolvedCell(
        cell=Cell("recorded", "ssh", "scp"),
        kind="recorded",
        open_host=contextlib.nullcontext,  # type: ignore[arg-type]
        remote_scratch=None,
        vocabulary=POSIX,
        family="unix",
        login=_LOGIN,
    )


def _owned(host: "_RecordingHost", *, owner: str):
    """:func:`owned_file` on *host*, under the recorded scratch directory."""
    return owned_file(cast("BaseHost", host), _resolved(), _SCRATCH, owner=owner)


class _RecordingHost:
    """A host whose ``run`` records each call and answers over files kept in memory.

    *answers* replaces the modelled answer of every command whose first word
    it names, with ``(output, retcode)``.
    """

    name = "recorded"

    def __init__(
        self,
        answers: "dict[str, tuple[str, int]] | None" = None,
        *,
        not_run: "frozenset[str]" = frozenset(),
        timed_out: "frozenset[str]" = frozenset(),
    ) -> None:
        self.answers = answers or {}
        # The first words whose commands a dry run would decline: answered NotRunResult.
        self.not_run = not_run
        # The first words whose commands answer what they would, then run out of time.
        self.timed_out = timed_out
        self.calls: "list[tuple[str, dict]]" = []
        self.files: "dict[str, tuple[str, int, str]]" = {}

    async def run(self, command: str, **kwargs) -> Results:
        self.calls.append((command, kwargs))
        if command.split(maxsplit=1)[0] in self.not_run:
            return Results.collect(
                items=[NotRunResult(status=Status.NotRun, command=command, retcode=-1)]
            )
        output, retcode = self._answer(command, root=kwargs.get("sudo", False))
        status = Status.Success if retcode == 0 else Status.Failed
        result = CommandResult(
            status=status,
            output=output,
            command=command,
            retcode=retcode,
            timed_out=command.split(maxsplit=1)[0] in self.timed_out,
        )
        return Results.collect(items=[result])

    def _answer(self, command: str, *, root: bool) -> "tuple[str, int]":
        word = command.split(maxsplit=1)[0]
        if word in self.answers:
            return self.answers[word]
        if created := re.fullmatch(_CREATING, command):
            if created[2] in self.files:
                return f"sh: {created[2]}: cannot overwrite existing file", 2
            self.files[created[2]] = (created[1], 0o600, "root")
            return "", 0
        if owned := re.fullmatch(_OWNING, command):
            if not root:
                return "chown: operation not permitted", 1
            token, _, _ = self.files[owned[2]]
            self.files[owned[2]] = (token, int(owned[3], 8), owned[1])
            return "", 0
        if stat := re.fullmatch(r"stat -c '%U %a' (\S+)", command):
            _, mode, owner = self.files[stat[1]]
            return f"{owner} {mode:o}", 0
        if read := re.fullmatch(r"cat (\S+)", command):
            return self.files[read[1]][0], 0
        if chmod := re.fullmatch(r"chmod 644 (\S+)", command):
            token, _, owner = self.files[chmod[1]]
            self.files[chmod[1]] = (token, 0o644, owner)
            return "", 0
        if removed := re.fullmatch(r"rm (?:-r )?(\S+)", command):
            return ("", 0) if self.files.pop(removed[1], None) else ("rm: cannot remove", 1)
        if there := re.fullmatch(r"test -e (\S+)", command):
            return "", 0 if there[1] in self.files else 1
        raise AssertionError(f"the fixture sent a command this host does not model: {command!r}")

    def words(self) -> "list[str]":
        """The first word of each command, in order."""
        return [command.split()[0] for command, _ in self.calls]


async def test_the_file_is_placed_proved_and_removed_as_root_in_order() -> None:
    """One elevated placement, owner and mode, root's read; then the elevated ``rm`` and a read."""
    host = _RecordingHost()
    async with _owned(host, owner="root") as file:
        assert host.words() == ["sh", "sh", "stat", "cat"]
        assert host.files[str(file.path)] == (file.token, 0o600, "root")
        assert file.path.parent == _SCRATCH
    assert host.words() == ["sh", "sh", "stat", "cat", "rm", "test"]
    assert [kwargs for _, kwargs in host.calls] == [{"sudo": True}] * 6
    assert not any("user" in kwargs for _, kwargs in host.calls)
    assert host.files == {}


async def test_the_creation_is_one_exclusive_quoted_shell_word() -> None:
    """An elevated ``run`` appends its command to ``sudo``: each compound must be one word,
    and the creation refuses a name already taken (``set -C``)."""
    host = _RecordingHost()
    async with _owned(host, owner=_LOGIN) as file:
        created, owned = host.calls[0][0], host.calls[1][0]
    assert created == f"sh -c 'umask 077 && set -C && echo {file.token} > {file.path}'"
    assert owned == f"sh -c 'chown {_LOGIN} {file.path} && chmod 600 {file.path}'"
    assert OWNER_AND_MODE_TEMPLATE.format(path=file.path) == host.calls[2][0]


async def test_opened_up_gives_mode_644_and_proves_it() -> None:
    host = _RecordingHost()
    async with _owned(host, owner=_LOGIN) as file:
        await opened_up(cast("BaseHost", host), _resolved(), file)
        assert host.words()[4:] == ["chmod", "stat"]
        assert host.calls[5][1] == {"sudo": True}
        assert host.files[str(file.path)][1] == 0o644


async def test_a_mode_that_did_not_take_is_a_fixture_fault() -> None:
    host = _RecordingHost()
    async with _owned(host, owner=_LOGIN) as file:
        host.answers["chmod"] = ("", 0)
        with pytest.raises(OwnedFileError, match=owner_and_mode(_LOGIN, 0o644)):
            await opened_up(cast("BaseHost", host), _resolved(), file)


async def test_a_failed_creation_raises_before_the_body_and_removes_nothing() -> None:
    """A name this call did not create is never removed by it."""
    host = _RecordingHost({"sh": ("sh: cannot create", 1)})
    with pytest.raises(OwnedFileError, match="must not exist yet"):
        async with _owned(host, owner=_LOGIN):
            pytest.fail("the body ran on a file that was not created")
    assert "rm" not in host.words()


async def test_a_name_already_taken_fails_the_fixture_and_what_is_there_survives() -> None:
    """A pre-existing file at the name the fixture draws is left exactly as it was."""
    host = _RecordingHost()
    token = "otto-cf-sentinel"
    with patch_tokens([token, token]):
        host.files[str(_SCRATCH / f"{token}.secret")] = ("sentinel", 0o644, "someone")
        with pytest.raises(OwnedFileError, match="must not exist yet"):
            async with _owned(host, owner=_LOGIN):
                pytest.fail("the body ran on a name that was taken")
    assert host.files == {str(_SCRATCH / f"{token}.secret"): ("sentinel", 0o644, "someone")}
    assert "rm" not in host.words()


@pytest.mark.parametrize(
    ("answers", "match"),
    [
        ({"stat": ("someone 600", 0)}, "expected 'owner-login 600'"),
        ({"cat": ("cat: Permission denied", 1)}, "root could not read back"),
    ],
    ids=["owner and mode", "root's read"],
)
async def test_a_failed_proof_raises_before_the_body_and_still_removes(answers, match) -> None:
    host = _RecordingHost(answers)
    ran = []
    with pytest.raises(OwnedFileError, match=match):
        async with _owned(host, owner=_LOGIN):
            ran.append(True)
    assert ran == [], "the body ran on a file that was not proved"
    assert "rm" in host.words(), "the removal was not attempted"


async def test_a_fixture_fault_says_which_host_the_file_was_placed_through() -> None:
    """The cell's name says its own term, so a fault of the setup host beside it says so."""
    host = _RecordingHost({"cat": ("cat: Permission denied", 1), "rm": ("rm: refused", 1)})
    through = "through its setup host over ssh"

    async def fault(resolved: ResolvedCell) -> str:
        with pytest.raises(OwnedFileError, match="root could not read back") as failed:
            async with owned_file(cast("BaseHost", host), resolved, _SCRATCH, owner=_LOGIN):
                pytest.fail("the body ran on a file that was not proved")
        return str(failed.value)

    judged = dataclasses.replace(_resolved(), cell=Cell("recorded", "telnet", "scp"))
    assert through not in await fault(judged)
    apart = dataclasses.replace(judged, open_setup_host=judged.open_host, setup_term="ssh")
    assert through in await fault(apart)


async def test_a_failed_body_raises_its_own_error_and_the_file_is_removed() -> None:
    host = _RecordingHost()
    with pytest.raises(ValueError, match="the body"):
        async with _owned(host, owner=_LOGIN):
            raise ValueError("the body")
    assert host.files == {}
    assert host.words()[-2:] == ["rm", "test"]


async def test_a_failed_removal_after_a_failed_body_is_logged_not_raised(caplog) -> None:
    host = _RecordingHost({"rm": ("rm: Operation not permitted", 1)})
    with caplog.at_level(logging.ERROR), pytest.raises(ValueError, match="the body"):
        async with _owned(host, owner=_LOGIN):
            raise ValueError("the body")
    assert any("not cleanly removed" in record.getMessage() for record in caplog.records)


async def test_a_failed_removal_after_the_body_passed_fails() -> None:
    host = _RecordingHost({"rm": ("rm: Operation not permitted", 1)})
    with pytest.raises(OwnedFileError, match="answered 1"):
        async with _owned(host, owner=_LOGIN):
            pass


async def test_a_not_run_removal_after_a_failed_body_leaves_the_body_s_failure(caplog) -> None:
    """A removal whose value cannot be read never replaces the body's failure."""
    host = _RecordingHost(not_run=frozenset({"rm"}))
    with caplog.at_level(logging.ERROR), pytest.raises(ValueError, match="the body"):
        async with _owned(host, owner=_LOGIN):
            raise ValueError("the body")
    assert any("not cleanly removed" in record.getMessage() for record in caplog.records)


async def test_a_not_run_removal_after_a_passing_body_fails_as_a_fixture_fault() -> None:
    host = _RecordingHost(not_run=frozenset({"rm"}))
    with pytest.raises(OwnedFileError, match="removing"):
        async with _owned(host, owner=_LOGIN):
            pass


async def test_a_removal_that_answers_success_and_leaves_the_file_fails() -> None:
    host = _RecordingHost({"rm": ("", 0)})
    with pytest.raises(OwnedFileError, match="is still there"):
        async with _owned(host, owner=_LOGIN):
            pass


_JUDGED = OwnedFile(path=Path("/recorded-scratch/a.secret"), token="otto-cf-token", owner="o")


def _result(output: str, retcode: int, *, timed_out: bool = False) -> CommandResult:
    return CommandResult(
        status=Status.Success if retcode == 0 else Status.Failed,
        output=output,
        command="cat /recorded-scratch/a.secret",
        retcode=retcode,
        timed_out=timed_out,
    )


async def test_the_read_judge_passes_the_token_only_from_a_completed_read() -> None:
    """The token with status 0 is a read; the same value from a call that timed out is not."""
    judge_read(_result("otto-cf-token", 0), _JUDGED, "l", "w")
    with pytest.raises(AssertionError, match="could not read"):
        judge_read(_result("otto-cf-token", 0, timed_out=True), _JUDGED, "l", "w")


async def test_the_denial_judge_passes_only_the_refusal_of_the_file_read() -> None:
    """``cat``'s refusal naming this path, status 1; another path's refusal is not a denial."""
    judge_refused(
        _result("cat: /recorded-scratch/a.secret: Permission denied", 1), _JUDGED, "l", "w"
    )
    with pytest.raises(AssertionError, match="read what it should not"):
        judge_refused(
            _result("cat: /recorded-scratch/b.secret: Permission denied", 1), _JUDGED, "l", "w"
        )


@pytest.mark.parametrize("word", ["stat", "cat"])
async def test_a_setup_probe_that_did_not_complete_is_a_fixture_fault(word) -> None:
    """Placement, owner and mode, and root's read each answer what they should, but run out
    of time: the fixture refuses the file before the body runs."""
    host = _RecordingHost(timed_out=frozenset({word}))
    with pytest.raises(OwnedFileError, match="did not complete"):
        async with _owned(host, owner=_LOGIN):
            pytest.fail("the body ran on an unproved file")


@pytest.mark.parametrize(
    ("built", "answer"),
    [
        ({"timed_out": frozenset({"sh"})}, "timed out"),
        ({"answers": {"sh": ("created, and said so", 0)}}, "said so"),
    ],
    ids=["timed out", "status 0 with output"],
)
async def test_an_ambiguous_creation_names_the_path_it_may_leave_and_removes_nothing(
    built, answer
) -> None:
    """A creation that may have made the file is never cleaned up as though it were ours: the
    fixture fails naming the path, and no removal runs."""
    host = _RecordingHost(**built)
    with (
        patch_tokens(["otto-cf-left", "otto-cf-token"]),
        pytest.raises(OwnedFileError, match="may be left there") as failed,
    ):
        async with _owned(host, owner=_LOGIN):
            pytest.fail("the body ran on an unproved file")
    assert f"creating {_SCRATCH / 'otto-cf-left.secret'} answered ambiguously" in str(failed.value)
    assert answer in str(failed.value)
    assert host.words() == ["sh"]


@contextlib.contextmanager
def patch_tokens(tokens: "list[str]"):
    """Make the fixture draw *tokens*, in order, for its names and contents."""
    drawn = iter(tokens)
    original = _owned_files.fresh_token
    _owned_files.fresh_token = lambda: next(drawn)
    try:
        yield
    finally:
        _owned_files.fresh_token = original


async def test_a_removal_judged_absent_only_on_the_userland_s_own_no() -> None:
    """A presence probe that failed with a line (a refused ``sudo``) certifies nothing."""
    host = _RecordingHost({"test": ("sudo: a password is required", 1)})
    with pytest.raises(OwnedFileError, match=r"removing|asking whether"):
        async with _owned(host, owner=_LOGIN):
            pass


class _DirsToo(_RecordingHost):
    """The same, which makes and lists an empty directory too, kept among the files."""

    def _answer(self, command: str, *, root: bool) -> "tuple[str, int]":
        if made := re.fullmatch(r"sh -c 'umask 077 && mkdir (\S+)'", command):
            self.files[made[1]] = ("", 0o700, "root")
            return "", 0
        if command.startswith("sh -c 'ls -1A "):
            return _owned_files.LISTED, 0
        return super()._answer(command, root=root)


class _Device:
    """A host with one set of files, and what was sent to it through each connection: the
    judged one, and any opened anew, which answers as *login*, cannot open where not *opens*,
    cannot remove where not *removes*, and fails to close where not *closes*."""

    def __init__(
        self,
        term: str,
        *,
        login: str = _LOGIN,
        opens: bool = True,
        removes: bool = True,
        closes: bool = True,
    ) -> None:
        self.judged = _DirsToo()
        self.apart: "list[_RecordingHost]" = []
        self.opens = opens
        self.closes = closes
        self.answers = {"id": (login, 0)} | ({} if removes else {"rm": ("rm: refused", 1)})
        self.resolved = dataclasses.replace(
            _resolved(), cell=Cell("recorded", term, "scp"), open_host=self.opened
        )

    @contextlib.asynccontextmanager
    async def opened(self):
        if not self.opens:
            raise ConnectionError("no second connection")
        host = _DirsToo(self.answers)
        host.files = self.judged.files
        self.apart.append(host)
        yield host
        if not self.closes:
            raise ConnectionError("the close failed")


_STOPPED = "the session was not left as found"


def _not_recovered(host: _RecordingHost) -> UnrecoveredError:
    """What stops an item once *host*'s session could not be left as found, as recorded."""
    state = _owned_files.record_unrecovered(cast("BaseHost", host), OSError("closing failed"))
    return UnrecoveredError(_STOPPED, state)


async def _stopped_in(
    placing, setup: _RecordingHost, resolved: ResolvedCell, judged: "_RecordingHost | None" = None
) -> "tuple[UnrecoveredError, str, list[str]]":
    """What a placement of *placing* raises where its body could not leave the session as
    found, *judged*'s, or *setup*'s where that is the one: the error, the path placed, and the
    first words sent through *setup* after it."""
    path, calls = "", 0

    async def stopped() -> None:
        nonlocal path, calls
        host = cast("BaseHost", setup)
        async with placing(host, resolved, _SCRATCH, owner=_LOGIN, mode=0o700) as placed:
            path, calls = str(placed.path), len(setup.calls)
            raise _not_recovered(judged or setup)

    with pytest.raises(UnrecoveredError, match=_STOPPED) as failed:
        await stopped()
    return failed.value, path, setup.words()[calls:]


_PLACING = pytest.mark.parametrize("placing", [owned_file, owned_dir])


@_PLACING
async def test_after_an_unrecovered_session_a_new_connection_removes_what_was_placed(
    placing,
) -> None:
    """On a base cell, whose judged host is its setup road: proved to be the login first."""
    device = _Device("ssh")
    error, _path, sent = await _stopped_in(placing, device.judged, device.resolved)
    assert sent == [], "sent through the unrecovered session"
    assert [host.words() for host in device.apart] == [["id", "rm", "test"]]
    assert device.judged.files == {}
    assert str(error) == _STOPPED


@_PLACING
@pytest.mark.parametrize(
    ("facts", "asked"),
    [
        ({"opens": False}, []),
        ({"removes": False}, [["id", "rm"]]),
        ({"login": "someone"}, [["id"]]),
    ],
    ids=["no connection", "no removal", "someone else"],
)
async def test_what_a_new_connection_could_not_remove_is_named_in_the_error(
    placing, facts, asked
) -> None:
    device = _Device("ssh", **facts)
    error, path, sent = await _stopped_in(placing, device.judged, device.resolved)
    assert sent == []
    assert [host.words() for host in device.apart] == asked
    assert [*device.judged.files] == [path]
    assert path in str(error)


@_PLACING
async def test_a_fault_closing_the_new_connection_is_logged_beside_its_removal(
    placing, caplog
) -> None:
    """What was placed is gone, so nothing says that it may still be there."""
    device = _Device("ssh", closes=False)
    with caplog.at_level(logging.ERROR):
        error, path, _sent = await _stopped_in(placing, device.judged, device.resolved)
    assert device.judged.files == {}
    assert str(error) == _STOPPED
    assert f"{path} was removed" in caplog.text
    assert "the close failed" in caplog.text


@_PLACING
async def test_the_new_connection_is_opened_as_the_cell_s_kind_needs(placing) -> None:
    """A hooked cell's plain opener is not its road."""
    device = _Device("ssh")

    def plain():
        raise AssertionError("a hooked cell was opened without its hook")

    hooked = dataclasses.replace(
        device.resolved, hooked=True, open_shell_host=device.opened, open_host=plain
    )
    await _stopped_in(placing, device.judged, hooked)
    assert [host.words() for host in device.apart] == [["id", "rm", "test"]]
    assert device.judged.files == {}


@_PLACING
async def test_after_an_unrecovered_session_a_console_is_sent_nothing(placing) -> None:
    """Its one client is the session that could not be left as found."""
    device = _Device("console")
    error, path, sent = await _stopped_in(placing, device.judged, device.resolved)
    assert (sent, device.apart) == ([], [])
    assert [*device.judged.files] == [path]
    assert path in str(error)


@_PLACING
@pytest.mark.parametrize("term", ["ssh", "console"])
@pytest.mark.parametrize("removes", [True, False], ids=["removed", "its removal fails"])
async def test_after_an_unrecovered_session_a_setup_host_of_its_own_removes_what_was_placed(
    removes, placing, term
) -> None:
    """The session that was not left as found is not its own, so the removal goes through it;
    where that fails, the error that stops the item names what is still there."""
    device = _Device(term)
    road = _DirsToo({} if removes else {"rm": ("rm: refused", 1)})
    resolved = dataclasses.replace(device.resolved, open_setup_host=device.opened)
    error, path, sent = await _stopped_in(placing, road, resolved, device.judged)
    assert device.apart == []
    if removes:
        assert sent == ["rm", "test"]
        assert road.files == {}
        assert str(error) == _STOPPED
        return
    assert sent == ["rm"]
    assert [*road.files] == [path]
    assert len(error.state.outstanding) == 1
    assert path in str(error)
    assert "rm: refused" in str(error)


async def test_everything_left_by_an_unrecovered_session_is_named() -> None:
    """Placements one in the other, on a console: the one error names both."""
    device = _Device("console")
    setup, paths = cast("BaseHost", device.judged), []

    async def stopped() -> None:
        async with (
            owned_file(setup, device.resolved, _SCRATCH, owner=_LOGIN) as file,
            owned_dir(setup, device.resolved, _SCRATCH, owner=_LOGIN, mode=0o700) as folder,
        ):
            paths.extend([str(folder.path), str(file.path)])
            raise _not_recovered(device.judged)

    with pytest.raises(UnrecoveredError) as failed:
        await stopped()
    assert len(failed.value.state.outstanding) == len(paths)
    assert all(path in str(failed.value) for path in paths)


@pytest.mark.parametrize("term", ["ssh", "console"])
@pytest.mark.parametrize("during", ["the refused call", "the recovery"])
@pytest.mark.parametrize("then", ["nothing", "a second cancellation", "another error"])
async def test_no_cleanup_goes_through_a_session_that_was_not_recovered(
    then, during, term, monkeypatch
) -> None:
    """Whatever is on its way out by then: the call is cancelled, or cancelled while the device
    is left as found, and something between the two placements may raise over that."""
    device, cancelled = _Device(term), asyncio.CancelledError("first")
    setup, sent = cast("BaseHost", device.judged), []
    over = {
        "nothing": None,
        "a second cancellation": asyncio.CancelledError("second"),
        "another error": OSError("something else"),
    }[then]

    async def refused() -> None:
        sent.append(len(device.judged.calls))
        raise cancelled if during == "the refused call" else ConnectionError("lost")

    async def recover(*_args) -> None:
        raise ConnectionError("closing failed") if during == "the refused call" else cancelled

    @contextlib.asynccontextmanager
    async def between():
        try:
            yield
        finally:
            if over is not None:
                raise over

    async def stopped() -> None:
        async with (
            owned_dir(setup, device.resolved, _SCRATCH, owner=_LOGIN, mode=0o700),
            between(),
            owned_file(setup, device.resolved, _SCRATCH, owner=_LOGIN),
        ):
            await _identity.after_refusal(setup, device.resolved, refused, "a call")

    monkeypatch.setattr(_identity, "leave_as_found", recover)
    with pytest.raises(type(over or cancelled)) as failed:
        await stopped()
    assert failed.value is (over or cancelled)
    assert sent == [len(device.judged.calls)], "sent through the unrecovered session"
    if term == "ssh":
        assert [host.words() for host in device.apart] == [["id", "rm", "test"]] * 2
        assert device.judged.files == {}
        return
    state = _owned_files.unrecovered(setup)
    assert state is not None
    assert device.apart == []
    assert len(state.outstanding) == len(device.judged.files) == 2
    assert all(path in "\n".join(state.outstanding) for path in device.judged.files)


async def test_a_cleanup_that_is_cancelled_names_what_it_may_leave(caplog) -> None:
    """The inner removal is stopped: its path is reported, and the outer one still goes apart."""
    device, setup_calls = _Device("ssh"), []
    setup = cast("BaseHost", device.judged)
    honest = device.opened

    @contextlib.asynccontextmanager
    async def opened():
        async with honest() as host:
            if len(device.apart) == 1:
                raise asyncio.CancelledError("second")
            yield host

    async def stopped() -> None:
        resolved = dataclasses.replace(device.resolved, open_host=opened)
        async with (
            owned_dir(setup, resolved, _SCRATCH, owner=_LOGIN, mode=0o700),
            owned_file(setup, resolved, _SCRATCH, owner=_LOGIN) as file,
        ):
            setup_calls.extend([str(file.path), len(device.judged.calls)])
            _owned_files.record_unrecovered(setup, ConnectionError("closing failed"))
            raise asyncio.CancelledError("first")

    with caplog.at_level(logging.ERROR), pytest.raises(asyncio.CancelledError):
        await stopped()
    path, calls = setup_calls
    assert len(device.judged.calls) == calls
    assert [host.words() for host in device.apart] == [[], ["id", "rm", "test"]]
    state = _owned_files.unrecovered(setup)
    assert state is not None
    assert [path in left for left in state.outstanding] == [True]
    assert path in caplog.text


async def test_what_is_recorded_of_a_host_is_that_host_s_and_goes_with_it(monkeypatch) -> None:
    """Kept by identity, since a product host is a dataclass equal to any built alike."""

    @dataclasses.dataclass
    class Alike:
        name: str = "h"

    host, other = Alike(), Alike()
    assert host == other
    state = _owned_files.record_unrecovered(cast("BaseHost", host), OSError("closing failed"))
    assert _owned_files.unrecovered(cast("BaseHost", host)) is state
    assert _owned_files.unrecovered(cast("BaseHost", other)) is None
    # An identity used again once its host is gone, whose record is not yet dropped.
    stale = (weakref.ref(cast("BaseHost", host)), state)
    monkeypatch.setitem(_owned_files._UNRECOVERED, id(other), stale)
    assert _owned_files.unrecovered(cast("BaseHost", other)) is None
    monkeypatch.undo()
    del host, stale
    gc.collect()
    assert all(one is not state for _host, one in _owned_files._UNRECOVERED.values())
