"""The owned-file fixture, against a host that records every call and keeps files in memory.

What it places, proves and removes, in which order, elevated, and never
through ``user=``; and what each failure raises: a fixture fault before the
body, the body's own error after it, and a cleanup failure only once the body
has passed.
"""

import contextlib
import logging
import re
from pathlib import Path
from typing import cast

import pytest

from otto.host.host import BaseHost
from otto.result import CommandResult, NotRunResult, Results, Status
from tests._fixtures.profiles import Cell
from tests.conformance import _owned_files
from tests.conformance._mints import watch_mints
from tests.conformance._owned_files import (
    OWNER_AND_MODE_TEMPLATE,
    OwnedFile,
    OwnedFileError,
    judge_read,
    judge_refused,
    opened_up,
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
        if removed := re.fullmatch(r"rm (\S+)", command):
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
