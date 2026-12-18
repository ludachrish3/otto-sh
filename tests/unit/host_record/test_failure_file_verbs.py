"""A file verb never answers "absent" when the host gave no answer.

A double row: ``exists``, ``ls``, ``glob`` and ``read_file`` on the real ``UnixHost`` over
the ssh double, each on a path of its own. Three stimuli take the answer
away: the connection drops at the read that frames the verb's command
(``lost``, proved delivered there before judging), and the verb's own
command comes back timed out (``timed-out``) or as a dead session's result
(``dead``), handed in at the verb's seam, ``exec_own``, which proves it was
handed the verb's command once.

Whether a verb raises or returns for no answer waits on the shape ruling,
so the judge refuses only absence. The absence each verb gives today
(``False``, ``[]``; ``read_file`` raises ``FileNotFoundError``) raises
:class:`AbsentForNoAnswer`; a ``FileNotFoundError`` from another verb is an
absence not measured and fails as itself. Any other ``OttoError`` or
``OSError`` raised is taken; any other exception fails the test as itself.
"""

import errno
import secrets

import pytest

from otto.errors import OttoError
from otto.host import file_ops
from otto.host.errors import HostUnreachableError
from otto.host.shell_quote import path_operand
from tests.unit.host._faults import answering_at, assert_handed_once, dead_result, timed_out

from ._drops import assert_raised_once, dropping, on_the_double
from ._shell import Script

VERBS = ("exists", "ls", "glob", "read_file")


class AbsentForNoAnswer(AssertionError):  # noqa: N818 - named for what was found
    """A verb answered "absent" for no answer; raised only by :func:`judge_not_absent`."""


ABSENT: "dict[str, object]" = {
    "exists": False,
    "ls": [],
    "glob": [],
    "read_file": FileNotFoundError,
}
"""What each verb answers today for no answer: the answer it gives for an absent path, or
for ``read_file``, the absence it raises."""

ANSWERS = {"exists": bool, "ls": list, "glob": list, "read_file": str}
"""The type of what each verb returns: a returned answer of another type is no answer of
this verb's."""

PATH = "/tmp/otto-cf-fv-asked"
"""The path the controls ask about."""


def measured_absence(verb: str, path: str = PATH) -> object:
    """The absence *verb* gives today for *path*, as a value or a raise."""
    measured = ABSENT[verb]
    if isinstance(measured, type):
        return measured(f"read_file({path!r}) failed: ")
    return measured


def names_the_path(raised: BaseException, path: str) -> bool:
    """*raised* is read_file's measured failure for *path*: its message starts as the product
    words it. An ``OSError`` given an explicit ``filename`` renders as ``[Errno ...] ...:
    'filename'``, so no such exception starts this way: the prefix refuses it too."""
    return str(raised).startswith(f"read_file({path!r}) failed:")


def judge_not_absent(verb: str, answer: object, path: str) -> None:
    """Refuse the absence measured for *path*; take a raise that is no absence; any other
    answer fails as itself."""
    if isinstance(answer, BaseException):
        if type(answer) is ABSENT[verb] and names_the_path(answer, path):
            raise AbsentForNoAnswer(f"{verb} raised {answer!r} for no answer")
        assert not isinstance(answer, FileNotFoundError), (
            f"{verb} raised {answer!r}: an absence not measured today"
        )
        if not isinstance(answer, (OttoError, OSError)):
            raise answer
        return
    assert type(answer) is ANSWERS[verb], f"{verb} answered {answer!r}: not this verb's answer"
    if answer == ABSENT[verb]:
        raise AbsentForNoAnswer(f"{verb} answered {answer!r} for no answer")


class _Call:
    """One verb on one fresh path: its call, its command text and its scripted answers."""

    def __init__(self, verb: str) -> None:
        self.verb = verb
        self.dir = f"/tmp/otto-cf-fv-{secrets.token_hex(4)}"
        self.command = {
            "exists": f"test -e {path_operand(self.dir)}",
            "ls": f"ls -1 {path_operand(self.dir)}",
            "glob": (
                f'for p in {self.dir}/*; do if [ -e "$p" ]; then printf \'%s\\n\' "$p"; fi; done'
            ),
            "read_file": f"base64 {path_operand(self.dir)}",
        }[verb]
        self.present = {"exists": True, "ls": ["a"], "glob": [f"{self.dir}/a"], "read_file": "a"}[
            verb
        ]
        self.printed = {
            "exists": "",
            "ls": "a\n",
            "glob": f"{self.dir}/a\n",
            "read_file": "YQ==\n",
        }[verb]

    def script(self, status: int = 0) -> Script:
        printed = self.printed if status == 0 else ""
        return Script("ran", self.command, lambda shell, holes: (printed, status))

    async def __call__(self, host) -> object:
        arg = f"{self.dir}/*" if self.verb == "glob" else self.dir
        return await getattr(host, self.verb)(arg)


async def _answer(monkeypatch, verb: str, stimulus: str) -> "tuple[object, str]":
    """What *verb* gives under *stimulus*, once the stimulus is proved delivered, and the
    path it asked about."""
    call = _Call(verb)
    where = f"{verb} {stimulus}"
    if stimulus == "lost":
        fault = ConnectionResetError(errno.ECONNRESET, "reset")
        drop = dropping(monkeypatch, call.command, fault)
        answer = await on_the_double(monkeypatch, [call.script()], call, where)
        assert_raised_once(drop, call.command, ConnectionResetError)
        return answer, call.dir
    handed = answering_at(
        monkeypatch, file_ops, {"timed-out": timed_out, "dead": dead_result}[stimulus]
    )
    answer = await on_the_double(monkeypatch, [call.script()], call, where)
    assert_handed_once(handed, call.command)
    return answer, call.dir


_ANSWERS_ABSENT = pytest.mark.xfail(
    strict=True,
    raises=AbsentForNoAnswer,
    reason="a file verb answers absent when the session gave no answer (#1669)",
)
_READ_RAISES_ABSENT = pytest.mark.xfail(
    strict=True,
    raises=AbsentForNoAnswer,
    reason="read_file raises FileNotFoundError when the session gave no answer (#2191)",
)


@pytest.mark.asyncio
@pytest.mark.parametrize("stimulus", ["lost", "timed-out", "dead"])
@pytest.mark.parametrize(
    "verb",
    [
        pytest.param(v, marks=_READ_RAISES_ABSENT if v == "read_file" else _ANSWERS_ABSENT)
        for v in VERBS
    ],
)
async def test_a_file_verb_gives_no_absence_for_no_answer(monkeypatch, verb, stimulus):
    judge_not_absent(verb, *await _answer(monkeypatch, verb, stimulus))


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", VERBS)
async def test_the_unfaulted_verb_answers_its_scripted_value(monkeypatch, verb):
    call = _Call(verb)
    assert await on_the_double(monkeypatch, [call.script()], call, verb) == call.present


# ---------------------------------------------------------------------------
# Controls
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("verb", VERBS)
def test_control_the_judge_refuses_the_measured_absence(verb):
    with pytest.raises(AbsentForNoAnswer):
        judge_not_absent(verb, measured_absence(verb), PATH)


OTHER_ABSENCE = {"exists": [], "ls": False, "glob": False, "read_file": []}
"""Another verb's absence, given to each verb."""


@pytest.mark.parametrize("verb", VERBS)
def test_control_another_absence_fails_as_itself(verb):
    mentions = FileNotFoundError(f"read_file('/tmp/another') failed: near {PATH!r}")
    elsewhere = FileNotFoundError(f"read_file({PATH!r}) failed: ")
    elsewhere.filename = "/tmp/another"
    for other in (
        FileNotFoundError(errno.ENOENT, "gone", "/tmp/x"),
        measured_absence("read_file", "/tmp/another"),
        mentions,
        elsewhere,
    ):
        with pytest.raises(AssertionError, match="not measured") as refused:
            judge_not_absent(verb, other, PATH)
        assert not isinstance(refused.value, AbsentForNoAnswer)
    for other in (OTHER_ABSENCE[verb], 0):
        with pytest.raises(AssertionError, match="not this verb's answer") as refused:
            judge_not_absent(verb, other, PATH)
        assert not isinstance(refused.value, AbsentForNoAnswer)


PRESENT = {"exists": True, "ls": ["x"], "glob": ["/tmp/x"], "read_file": "a"}


@pytest.mark.parametrize("verb", VERBS)
def test_control_the_judge_takes_a_present_answer_and_a_raise(verb):
    judge_not_absent(verb, PRESENT[verb], PATH)
    judge_not_absent(verb, HostUnreachableError("host 'box' unreachable"), PATH)
    judge_not_absent(verb, OSError(errno.EHOSTUNREACH, "no route to host"), PATH)


def test_control_an_exception_that_is_no_answer_fails_as_itself():
    with pytest.raises(ValueError, match="a bug"):
        judge_not_absent("exists", ValueError("a bug"), PATH)


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", VERBS)
async def test_control_a_real_absence_still_reads_absent(monkeypatch, verb):
    call = _Call(verb)
    answer = await on_the_double(monkeypatch, [call.script(status=1)], call, verb)
    with pytest.raises(AbsentForNoAnswer):
        judge_not_absent(verb, answer, call.dir)
