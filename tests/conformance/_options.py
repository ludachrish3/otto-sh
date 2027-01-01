"""The arms of ``exec-options``: each option of ``run`` and ``exec``, as one call and its answer.

An arm (:class:`OptionArm`) is one call: the options it passes, the command it
issues, and what the call must give back. What it must give back is read from the
expected results (``tests/conformance/expected.toml``, ``exec-options``), never from otto:
an option owes an :class:`Answer` (the value ends with a word the option decides), and one
the file says is refused owes :exc:`~otto.host.errors.UnsupportedOptionError` with nothing
typed.

The stimulus is the cell's vocabulary
(:attr:`~tests.conformance._vocabulary.Vocabulary.prompting_command`,
:attr:`~tests.conformance._vocabulary.Vocabulary.whoami_command`); the users
are the cell's facts (:attr:`~tests.conformance._resolved.ResolvedCell.switch_user`
and its neighbours) and the login the contract measured before the arms ran.
:func:`arms` builds the table, :func:`run_arm` issues one arm through the
cell's entry, and :func:`arm_mismatch` is the one comparison, shared by the
contract and its control.
"""

import ast
import dataclasses
import re
import secrets
from pathlib import PurePath
from typing import Any

from typing_extensions import Self

from otto.errors import OttoError
from otto.host.errors import PasswordRefusedError, UnsupportedOptionError
from otto.host.host import BaseHost, ShellCommand
from otto.host.identity import ROOT_LOGIN
from otto.host.login_proxy import LoginProxyError
from otto.host.privilege import SUDO_PROMPT_SHAPE
from otto.logger.mode import LogMode
from otto.result import CommandResult
from otto.utils import Status
from tests.conformance._cells import RUNNER_LOCAL_KINDS
from tests.conformance._entry import EXEC, RUN, issue
from tests.conformance._expected_at import refusal
from tests.conformance._file_results import entry_said, only_failed_saying
from tests.conformance._log import logged_output, records_containing
from tests.conformance._resolved import (
    ELEVATION,
    OWN_LOGIN,
    PROXY,
    SERVER_REFUSED,
    STAND_IN,
    ResolvedCell,
    SudoFact,
    Target,
)
from tests.conformance._sample import cell_label

REFUSED_USER = "otto-cf-nobody"
"""The user a refusal arm names: a refused ``user=`` is refused whoever it names."""


def fresh_token() -> str:
    """A word no shell prints by itself, fresh per call."""
    return f"otto-cf-{secrets.token_hex(4)}"


Got = CommandResult | BaseException
"""What a call gave back: its value, or an error a judge reads."""


def completed(got: CommandResult) -> bool:
    """Whether *got* did not run out of time.

    A plain result the frame read as never run (rc -1, not timed out) is
    completed: its record arrived, which is a traced shell's known break.
    """
    return not got.timed_out


def answered(result: CommandResult) -> str:
    """*result* as a failure message shows it: its status, whether it timed out, its value."""
    timed = ", timed out" if result.timed_out else ""
    return f"answered {result.retcode}{timed} {result.output!r}"


def described(got: Got) -> str:
    """*got* as a failure message shows it: :func:`answered`, or the error's class and text."""
    if isinstance(got, BaseException):
        return f"raised {type(got).__name__}: {got}"
    return answered(got)


def _account_word(account: str) -> str:
    """A pattern for *account* as a word of its own, never inside another name."""
    return rf"(?<![\w-]){re.escape(account)}(?![\w-])"


def naming_another(text: str, account: str, other: str = "") -> str:
    """*text* with every mention of *account* as a word of its own naming *other* instead
    (:data:`REFUSED_USER` by default): a control's refusal about another account."""
    renamed = re.sub(_account_word(account), other or REFUSED_USER, text)
    if renamed == text:
        raise ValueError(f"{text!r} does not name {account!r}")
    return renamed


NO_PASSWORD_SENTENCE = (
    ": becoming '{account}' asked for a password and this cred has none. Give the '{account}' "
    "cred a 'password', or use a login proxy that does not need one — otto will not answer a "
    "credential prompt with its own probes."
)
"""otto's refusal to become an account whose cred has no password, advice and all, as
``otto.host.login_proxy`` words it after the host's id."""

SUDO_REFUSED_SENTENCE = ": sudo refused '{account}'."
"""otto's refusal when sudo turned the account's password down while otto probed sudo's
form, as ``otto.host.privilege`` words it after the host's name."""

CREDENTIAL_REFUSED_SENTENCE = "password refused for {account} on "
"""otto's refusal when a credential prompt came back after its one answer, as
``otto.host.session`` words it, at the start of the message. Raised for ANY refused
credential prompt, ``su``'s as well as ``sudo``'s: the sentence cannot tell them apart."""


_AFTER_A_NAME = (":", " ")
"""How a sentence begins that the product puts after a host's or a connection's name; any
other starts its message."""

NAME = r"\S+"
"""That name as a regex, where all of a message is matched: one word, so no other text before
a sentence is ever read as it. THE ONE SPELLING, for every shape a name starts."""


@dataclasses.dataclass(frozen=True)
class Refusal:
    """An error a call owes instead of answering: its class, the account refused, and the
    product sentences that name it.

    THE ONE REFUSAL MATCHER, for every judge that reads a product refusal. A
    sentence is a template with ``{account}`` where the product puts the
    account; the error matches where its text holds one sentence filled with
    :attr:`account`, in that position (a sentence starting the template is
    matched at the start of the text). So an error of the right class about
    another account, naming this account elsewhere (in a host id, say), is
    not this refusal. A sentence with no ``{account}`` is a refusal the product words
    the same for every account, matched as written.

    Where :attr:`whole`, the sentence is all the product says after a name with no space in
    it, so an error that goes on to report anything else is not this refusal.
    """

    raises: "type[BaseException]"
    account: str
    sentences: "tuple[str, ...]"
    whole: bool = dataclasses.field(default=False, kw_only=True)

    def _patterns(self) -> "list[str]":
        patterns = []
        for sentence in self.sentences:
            body = re.escape(self.account).join(map(re.escape, sentence.split("{account}")))
            named = sentence.startswith(_AFTER_A_NAME)
            if self.whole:
                patterns.append(rf"^{NAME if named else ''}{body}\Z")
            else:
                patterns.append(body if named else "^" + body)
        return patterns

    def matches(self, got: Any) -> bool:
        """Whether *got*, a call's value or the error it raised, is this refusal: an error."""
        if not isinstance(got, self.raises):
            return False
        text = str(got)
        return any(re.search(pattern, text) for pattern in self._patterns())

    def about(self, verb: str, *files: PurePath) -> "Self":
        """This refusal, of a transfer, a *verb* of *files*: itself, where it is only ever
        raised (:class:`FileRefusal` reads them)."""
        return self

    def spoken(self, host_id: str) -> str:
        """The refusal's first sentence as otto says it about *host_id* (its advice left out)."""
        sentence = self.sentences[0].format(account=self.account)
        return f"{host_id}{sentence}" if sentence.startswith(_AFTER_A_NAME) else sentence + host_id

    def __str__(self) -> str:
        said = " or ".join(repr(one.format(account=self.account)) for one in self.sentences)
        return f"{self.raises.__name__} saying {said}"


SWITCH_BEGUN = re.compile(r"\bbecoming '|\b(?:su|sudo)\b")
"""What otto's text says of another road to an account than a login as them: a switch, which
``otto.host.login_proxy`` words ``becoming '<account>'``, or a command that makes one."""

QUOTED = r"""(?P<quote>['"])(?:\\.|(?!(?P=quote)|\\).)*(?P=quote)"""
"""What a host printed, as otto quotes it: a ``repr`` (``otto.host.console``), as a regex."""

_SEEN = re.compile(rf"(?<=\bSeen: )(?:{QUOTED}|['\"].*)", re.DOTALL)
"""Such a quote in one of otto's messages, or what is left of one that was cut."""

_HEX = "[0-9a-f]"
_WHOLE_QUOTE = re.compile(
    rf"(['\"])(?:[^\\\x00-\x1f]|\\(?:[\\'\"nrt]|x{_HEX}{{2}}|u{_HEX}{{4}}"
    rf"|U000{_HEX}{{5}}|U0010{_HEX}{{4}}))*\1"
)
"""A ``repr`` of a text, whole: no other text is one, and it always parses."""

_ESCAPE = re.compile(
    rf"\\(\\)|\\ ?(?:[abfnrtv]|x(?: ?{_HEX}){{2}}|u(?: ?{_HEX}){{4}}|U(?: ?{_HEX}){{8}})"
)
"""An escape in what is not one whole, a blank within it where a fold came there; or a
backslash of the host's own, group 1."""


def _as_printed(text: str) -> str:
    """*text* with each quote in it (:data:`_SEEN`) as the host printed it, so its line ends and
    control characters are themselves, and a backslash of the host's own is only that. In a
    quote that is no longer whole, cut or folded, every escape is a blank instead."""

    def printed(quote: "re.Match[str]") -> str:
        said = quote.group()
        if _WHOLE_QUOTE.fullmatch(said):
            return ast.literal_eval(said)
        return _ESCAPE.sub(lambda escape: escape.group(1) or " ", said)

    return _SEEN.sub(printed, text)


def fell_back(text: str) -> bool:
    """Whether *text* reports another road to an account than a login as them
    (:data:`SWITCH_BEGUN`), whichever account it is to, what it quotes of a host read as the
    host printed it (:func:`_as_printed`). THE ONE DECISION of what counts as one."""
    return SWITCH_BEGUN.search(_as_printed(text)) is not None


@dataclasses.dataclass(frozen=True)
class FileRefusal(Refusal):
    """A refusal some transfer answers for its file, in a failed result, where another call
    raises it."""

    entry: "str | None" = None
    """The whole of what the file's entry then says after its own ``<file>: ``, as a regex;
    ``None`` where the refusal is raised."""

    files: "tuple[PurePath, ...]" = ()
    """The files the call was asked to move (:meth:`Refusal.about`)."""

    def about(self, verb: str, *files: PurePath) -> "Self":
        """This refusal, of a transfer, a *verb* of *files* and nothing else."""
        return dataclasses.replace(self, files=files)

    def answered(self, got: Any) -> bool:
        """Whether *got* is a transfer that answered this refusal: a failure, with a failed
        entry for each of :attr:`files` and no other, each saying it of its own file, and the
        whole result saying nothing else
        (:func:`~tests.conformance._file_results.only_failed_saying`). A command's value is
        never it: that command ran, whatever it printed."""
        if self.entry is None or isinstance(got, CommandResult):
            return False
        of = {file: rf"^{re.escape(str(file))}: {self.entry}\Z" for file in self.files}
        return only_failed_saying(got, of)


def switch_tried(account: str) -> Refusal:
    """What otto does today, on some roads, as a declared login the server refuses: it types
    ``su`` for them, and raises its refusal of the password prompt it is asked, whole."""
    return Refusal(LoginProxyError, account, (NO_PASSWORD_SENTENCE,), whole=True)


@dataclasses.dataclass(frozen=True)
class SwitchAnswered(FileRefusal):
    """The same (:func:`switch_tried`), as ``nc``'s put answers it: in a failed result, and
    never raised."""

    def matches(self, got: Any) -> bool:
        """Whether *got* answered it for its file."""
        return self.answered(got)


def switch_answered(account: str) -> SwitchAnswered:
    """:class:`SwitchAnswered` for *account*: the file's entry is all that
    :func:`switch_tried` raises."""
    said = re.escape(NO_PASSWORD_SENTENCE.format(account=account))
    return SwitchAnswered(
        LoginProxyError, account, (NO_PASSWORD_SENTENCE,), whole=True, entry=NAME + said
    )


@dataclasses.dataclass(frozen=True)
class ServerRefusal(FileRefusal):
    """What a call owes as a declared login the server refuses: the denial its route gives,
    naming the account, with no other road tried (:func:`fell_back`).

    One denial a route, whole, of exactly one class, and nothing else is one
    (:func:`~tests.conformance._identity.server_refusal` gives each route's): another error
    that names the account, a denial of another account that mentions this one, or another
    file's denial is not. Every error of the call is an answer for this to read
    (:attr:`raises`). :attr:`sentences` holds one denial as its route words it, ``{host}`` and
    ``{account}`` to fill in, for a control to offer and a failure to show.
    """

    denies: "type[BaseException]" = OttoError
    """The class the denial itself has."""

    shape: str = ""
    """The whole denial as a regex, ``{account}`` where the product names the account."""

    answering: "frozenset[str]" = frozenset()
    """The verbs of a transfer that meets the denial while it moves one file, and so answers it
    for that file; every other call meets it before that, and raises it."""

    def about(self, verb: str, *files: PurePath) -> "Self":
        """This denial, of a transfer, a *verb* of *files* and nothing else, in the one form
        that *verb* gives it (:attr:`answering`)."""
        entry = self._shaped() if verb in self.answering else None
        return dataclasses.replace(self, files=files, entry=entry)

    def _shaped(self) -> str:
        """:attr:`shape` for :attr:`account`."""
        return self.shape.replace("{account}", re.escape(self.account))

    def answered(self, got: Any) -> bool:
        """Whether *got* is a transfer that answered this denial (:meth:`FileRefusal.answered`),
        what each file's entry says of its own file being it (:meth:`worded`)."""
        return super().answered(got) and all(
            self.worded(entry_said(got, file).removeprefix(f"{file}: ")) for file in self.files
        )

    def matches(self, got: Any) -> bool:
        """Whether *got* is that denial, in the form the call gives it: answered for each file
        where :attr:`entry` is set, and else raised."""
        if self.entry is not None:
            return self.answered(got)
        return type(got) is self.denies and self.worded(str(got))

    def worded(self, text: str) -> bool:
        """Whether *text* is the whole denial, saying of no other road (:func:`fell_back`), the
        host's own quoted words included. THE ONE PREDICATE, for an error and for a file's
        entry, which what the transfer says of the whole call repeats."""
        return re.fullmatch(self._shaped(), text) is not None and not fell_back(text)

    def spoken(self, host_id: str) -> str:
        """The denial as its route words it about *host_id*."""
        return self.sentences[0].format(host=host_id, account=self.account)

    def error(self, host_id: str) -> BaseException:
        """The denial as its route raises it about *host_id*, for a control to offer."""
        return self.denies(self.spoken(host_id))

    def __str__(self) -> str:
        said = self.spoken("<host>")
        return f"{self.denies.__name__} saying {said!r}, with no switch or sudo tried"


def owed_refusal(owed: "object") -> "Refusal | None":
    """The refusal *owed* says the call raises, if it is a :class:`Denied` that raises one:
    THE ONE SELECTION of a refusal from what an arm or a part owes."""
    return owed.refusal() if isinstance(owed, Denied) else None


def caught_refusal(error: Exception, refusal: "Refusal | None") -> Exception:
    """*error*, where it is of *refusal*'s class, for the judge to read; else raised as itself.

    THE ONE POLICY for an error a refused call raises: of the owed class, it is
    judged (and fails the item where it is not :meth:`Refusal.matches`);
    of any other class, it propagates.
    """
    if refusal is not None and isinstance(error, refusal.raises):
        return error
    raise error


@dataclasses.dataclass(frozen=True)
class Answer:
    """What an honoured arm owes: its ``output`` ends with :attr:`word`."""

    word: str
    """The last word of the value: the answer typed, or the user the command ran as.

    A word, not the whole value: a pooled shell's sudo prompt
    (``otto-sudo-<letters>:``) and a prompting command's own prompt come
    ahead of it on the line.
    """

    logged_nothing: bool = False
    """The host log must receive no output line of the call (a ``log=NEVER`` command's)."""

    sudo_prompted: "bool | None" = None
    """Set on an arm that runs ``sudo``, and then the value is compared whole.

    True where sudo asks the login its password: the value is one line of the
    prompt otto sets (:data:`~otto.host.privilege.SUDO_PROMPT_SHAPE`), which
    the terminal echoes ahead of the command's output, then exactly
    :attr:`word` (measured: ``tests/measurements/a2_exec_frame/test1_ssh_test.txt``).
    False where it does not ask: exactly :attr:`word`. ``None`` on an arm that
    runs no sudo: the value ends with :attr:`word`.
    """


@dataclasses.dataclass(frozen=True)
class Denied:
    """What ``sudo=True`` owes where sudo asks the login its password and then refuses it.

    The device's fact (:attr:`~tests.conformance._resolved.SudoFact.may_sudo`
    False), measured on the bed (legs test2 and test4, 2026-12-11): on
    ``run``, no exception, one prompt line, then ``<login> is not in the
    sudoers file.``, with status 1; on ``exec``, otto raises :attr:`raises`
    (:exc:`~otto.host.errors.PasswordRefusedError`), its declared error for a
    sudo that turned the password down.
    """

    login: str
    """The account sudo refuses."""

    raises: "type[Exception] | None" = None
    """The error the call raises instead of answering; ``None`` where it answers."""

    def refusal(self) -> "Refusal | None":
        """The error the call owes, naming :attr:`login`; ``None`` where it answers."""
        if self.raises is None:
            return None
        return Refusal(
            self.raises, self.login, (SUDO_REFUSED_SENTENCE, CREDENTIAL_REFUSED_SENTENCE)
        )


def value_mismatch(
    expected: "Answer | Denied",
    value: str,
    retcode: int,
    *,
    timed_out: bool,
    exact: bool = False,
) -> "str | None":
    """Why *value* and *retcode* are not what *expected* owes; ``None`` if they are.

    The one judgment of a value a user or sudo arm gives back, shared by
    ``exec-options`` (:func:`arm_mismatch`), ``frame-identity`` and the
    identity contract. A call that ran out of time (*timed_out*) owes
    nothing it could pass: the value and status of a call that did not
    complete are never an answer or a refusal. A sudo value
    (:attr:`Answer.sudo_prompted` set, or :class:`Denied`) is compared whole;
    any other value ends with the word, or with *exact* is the word.
    """
    if timed_out:
        return f"timed out with ({value!r}, {retcode}): the call did not complete"
    lines = value.split("\n")
    if isinstance(expected, Denied):
        refusal = rf"{re.escape(expected.login)} is not in the sudoers file\."
        if not (
            len(lines) == 2
            and SUDO_PROMPT_SHAPE.fullmatch(lines[0])
            and re.fullmatch(refusal, lines[1])
            and retcode == 1
        ):
            return f"got ({value!r}, {retcode}), expected a sudo prompt, then {refusal!r}, and 1"
        return None
    if retcode != 0:
        return f"got ({value!r}, {retcode}), expected status 0"
    if expected.sudo_prompted:
        if len(lines) == 2 and SUDO_PROMPT_SHAPE.fullmatch(lines[0]) and lines[1] == expected.word:
            return None
        return f"got {value!r}, expected a sudo prompt line, then exactly {expected.word!r}"
    if expected.sudo_prompted is False or exact:
        return None if value == expected.word else f"got {value!r}, expected {expected.word!r}"
    if not _ends_with_word(value, expected.word):
        return f"value {value!r} does not end with {expected.word!r}"
    return None


@dataclasses.dataclass(frozen=True)
class OptionArm:
    """One call of ``exec-options``, and what it must give back."""

    name: str
    """The arm's name in the observable note and in a failure."""

    kwargs: "dict[str, Any]"
    """The options the call passes."""

    command: "str | ShellCommand"
    """The command it issues."""

    expected: "Answer | Denied | type[UnsupportedOptionError]"
    """An :class:`Answer` where the host honours the option, else the refusal."""

    scope_user: "str | None" = None
    """Issued inside ``host.as_user(user=scope_user)``, or after it (:attr:`after_scope`)."""

    after_scope: bool = False
    """Issued after the :attr:`scope_user` scope is left, not inside it."""

    refused_options: "list[str]" = dataclasses.field(default_factory=list)
    """A refusal arm's options the host declares refused: the refusal must name one of them.

    For a two-option arm both may be refused, and the refusal names either.
    """

    elevates_as: "Target | None" = None
    """The account whose ``sudo`` the arm elevates through, where it names one:
    :func:`run_arm` first has that account's sudo ask again
    (:func:`forget_sudo_timestamp`)."""

    token: "str | None" = None
    """A refusal arm's command prints this fresh word, so a record holding it
    means the command was typed (:attr:`Outcome.recorded`)."""


@dataclasses.dataclass(frozen=True)
class Outcome:
    """What one arm's call gave back."""

    value: "str | None"
    """The result's output; ``None`` when the call raised."""

    raised: "BaseException | None"
    """What the call raised, or ``None``."""

    logged: "list[str]"
    """The output lines the host log received during the call."""

    typed_nothing: bool
    """A plain command after the call answered exactly what it answered before."""

    succeeded: bool = False
    """The call's result was ``Status.Success`` with ``retcode`` 0."""

    retcode: "int | None" = None
    """The result's own status; ``None`` when the call raised."""

    timed_out: bool = False
    """The result ran out of time."""

    recorded: "list[str]" = dataclasses.field(default_factory=list)
    """Every record of otto's loggers, at any level, that held the arm's
    :attr:`OptionArm.token` during the call: a refusal that typed its command."""


OPTIONS_ROW = "exec-options"
OPTION_PARTS = (
    "expects",
    "ShellCommand",
    "sudo",
    "expects+sudo",
    "user",
    "as_user",
    "as_user+user",
    "after as_user",
    "sudo+user",
)
"""The parts of the options item, one per arm of :func:`arms`, in the order they run."""


def honours(resolved: ResolvedCell, option: str) -> bool:
    """Whether *resolved*'s host honours *option* (``expects``, ``sudo`` or ``user``, which
    stands for ``as_user()`` too), as the expected results say; where not, the call owes
    :exc:`~otto.host.errors.UnsupportedOptionError` and types nothing."""
    return refusal(resolved, OPTIONS_ROW, option) is None


def _expects(prompt: str, answer: str) -> "list[tuple[str, str]]":
    return [(re.escape(prompt), f"{answer}\n")]


def _refused_arm(name: str, kwargs: "dict[str, Any]", resolved: ResolvedCell) -> OptionArm:
    """The arm that owes a refusal naming each option of *kwargs* the host does not honour."""
    token = fresh_token()
    return OptionArm(
        name,
        kwargs,
        resolved.vocabulary.distinct_answer_template.format(token=token),
        UnsupportedOptionError,
        refused_options=[option for option in kwargs if not honours(resolved, option)],
        token=token,
    )


def elevation_owed(
    word: str, fact: "SudoFact | None", *, account: str, asked: bool, on_exec: bool
) -> "Answer | Denied":
    """What a ``sudo=True`` call owes when *account* runs it: the one rule, for any account.

    Where *fact* says *account* may not sudo, :class:`Denied` (raising
    :exc:`~otto.host.errors.PasswordRefusedError` on *on_exec*). Else *word*,
    behind otto's prompt line where sudo asks *account* its password (*asked*,
    and the fact says it asks): on ``run`` always, on ``exec`` only where sudo
    asks every time (:attr:`~tests.conformance._resolved.SudoFact.keeps_timestamp`
    False), since ``exec`` answers the password while probing sudo's form
    (measured on the bed, 2026-12-11: leg test1 gave bare ``root`` on ``exec``,
    the prompt line then ``root`` on ``run``; leg test3, which asks every time,
    gave the prompt line on both). A missing fact is a sudo that never asks.
    """
    if fact is not None and not fact.may_sudo:
        return Denied(account, raises=PasswordRefusedError if on_exec else None)
    prompted = (
        asked and fact is not None and fact.asks_password and not (on_exec and fact.keeps_timestamp)
    )
    return Answer(word, sudo_prompted=prompted)


def sudo_arm(resolved: ResolvedCell, whoami: str) -> OptionArm:
    """The ``sudo=True`` arm *resolved*'s facts decide, on a host that honours sudo.

    :func:`elevation_owed` for the cell's login
    (:attr:`~tests.conformance._resolved.ResolvedCell.login_sudo`; asked where
    :attr:`~tests.conformance._resolved.ResolvedCell.password_sudo`). A cell
    that says sudo asks and has no fact is refused, since what sudo then does
    is unknown.
    """
    return OptionArm("sudo", {"sudo": True}, whoami, login_elevation_owed(resolved, ROOT_LOGIN))


def login_elevation_owed(resolved: ResolvedCell, word: str) -> "Answer | Denied":
    """:func:`elevation_owed` for *resolved*'s own login running ``sudo=True``, answering *word*."""
    return elevation_owed(
        word,
        _known_sudo(resolved),
        account=resolved.login or "",
        asked=resolved.password_sudo,
        on_exec=resolved.entry == EXEC,
    )


def named_targets(resolved: ResolvedCell) -> "list[Target]":
    """The targets reached by name: every one but root, which is reached by elevation, and a
    login the server refuses, which nothing reaches (:func:`server_refused_targets`).

    THE ONE SELECTION of the users a ``user=`` or ``as_user()`` road names, for
    the options table (:func:`identity_roads`) and the identity contract.
    """
    others = (ELEVATION, SERVER_REFUSED)
    return [target for target in resolved.targets if target.reached_by not in others]


def server_refused_targets(resolved: ResolvedCell) -> "list[Target]":
    """The targets the lab entry declares as a login their server refuses.

    THE ONE SELECTION of them, for the contracts that ask one beside the users of
    :func:`named_targets`: every call as one owes :class:`ServerRefusal`, whatever the login
    may elevate to.
    """
    return [target for target in resolved.targets if target.reached_by == SERVER_REFUSED]


def as_user_targets(resolved: ResolvedCell) -> "list[Target]":
    """The targets with a login of their own.

    THE ONE SELECTION of the users a file is moved, or a login opened, for inside
    ``as_user()``: what a block naming a user reached through a proxy does with a file
    differs by transfer today, and root's cannot be entered where the lab entry declares no
    password for root.
    """
    return [target for target in named_targets(resolved) if target.reached_by == OWN_LOGIN]


def proves_files(resolved: ResolvedCell, target: "Target | None" = None) -> bool:
    """Whether file permissions are proved for *target* (or the login) on *resolved*.

    Not on a cell that runs on the runner, whose elevation is a stand-in; not
    where the login or *target* is a stand-in; not where the login is unknown,
    since the file it is refused is the login's. Also whether ``sudo`` naming
    *target* is a real one, which may ask *target* its password.
    """
    return (
        resolved.kind not in RUNNER_LOCAL_KINDS
        and not resolved.login_stand_in
        and resolved.login is not None
        and (target is None or target.reached_by != STAND_IN)
    )


def second_user_target(resolved: ResolvedCell) -> "Target | None":
    """The second user's target, where its sudo fact is known."""
    return next(
        (
            t
            for t in resolved.targets
            if t.user == resolved.switch_user and t.reached_by != PROXY and t.sudo is not None
        ),
        None,
    )


def target_elevation_owed(resolved: ResolvedCell, target: Target, word: str) -> "Answer | Denied":
    """:func:`elevation_owed` for ``sudo=True`` naming *target*, answering *word*.

    Asked its password where *target*'s sudo is a real one (:func:`proves_files`).
    """
    return elevation_owed(
        word,
        target.sudo,
        account=target.user,
        asked=proves_files(resolved, target),
        on_exec=resolved.entry == EXEC,
    )


async def forget_sudo_timestamp(
    host: BaseHost,
    resolved: ResolvedCell,
    label: str,
    owed: "Answer | Denied",
    fact: "SudoFact | None",
    *,
    account: "str | None" = None,
) -> None:
    """Have sudo ask again before a ``run`` call judged to owe its prompt line; a fixture step.

    *owed* is what the judged call owes and *fact* is the sudo fact of the
    account that elevates: the login, or *account* where the call names one,
    whose own timestamp the vocabulary's reset command must clear, so the step
    runs as it. Only where *owed* is a prompted answer, sudo keeps its
    timestamp, and the call goes down ``run``: an earlier elevated call has
    then answered the password, and the judged one would print no prompt
    line. ``exec`` is left alone, since what it owes already counts the
    timestamp (:func:`elevation_owed`).
    """
    command = resolved.vocabulary.forget_sudo_command
    prompted = isinstance(owed, Answer) and bool(owed.sudo_prompted)
    if not (prompted and resolved.entry == RUN and fact is not None and fact.keeps_timestamp):
        return
    assert command is not None, f"{label}: the vocabulary names no command that resets sudo"
    kwargs: "dict[str, Any]" = {"user": account} if account is not None else {}
    got = await issue(host, resolved, command, **kwargs)
    ok = not got.timed_out and got.retcode == 0
    assert ok, f"{label}: `{command}` as {account or 'the login'} {answered(got)}"


def sudo_user_arm(resolved: ResolvedCell, whoami: str) -> "OptionArm | None":
    """``sudo=True`` with ``user=`` the second user, where that user's sudo fact is known.

    Owes :func:`target_elevation_owed` for the second user: root, behind
    otto's prompt line where its sudo asks, or :class:`Denied` where it may
    not sudo.
    """
    target = second_user_target(resolved)
    if target is None:
        return None
    return OptionArm(
        "sudo+user",
        {"sudo": True, "user": target.user},
        whoami,
        target_elevation_owed(resolved, target, ROOT_LOGIN),
        elevates_as=target,
    )


def _known_sudo(resolved: ResolvedCell) -> "SudoFact | None":
    """*resolved*'s login's sudo fact; refused where sudo asks and the fact is unknown.

    A cell whose sudo asks a password
    (:attr:`~tests.conformance._resolved.ResolvedCell.password_sudo`) must
    carry the fact that says what sudo then does: a venue that has no row for
    the login does not guess one.
    """
    fact = resolved.login_sudo
    if fact is None and resolved.password_sudo:
        raise ValueError(
            f"{cell_label(resolved)}: sudo asks this cell's login a password, and the venue "
            f"has no sudo fact for it; what sudo then does is unknown, not a default"
        )
    return fact


USER_ROAD, AS_USER_ROAD = "user", "as_user"
NAMED_ROADS = (USER_ROAD, AS_USER_ROAD)
"""The roads that reach a user by name, in the order they are asked: ``user=`` on the
call, then an ``as_user()`` scope. THE ONE DESCRIPTION: the options table
(:func:`user_arms`) and the identity contract each build their own road type from it."""


def user_arms(other: str, whoami: str, *, named: bool = False) -> "tuple[OptionArm, OptionArm]":
    """The ``user=`` arm and the ``as_user()`` arm for *other*, in :data:`NAMED_ROADS` order.

    Named ``user`` and ``as_user`` for the cell's second user; with *named*,
    ``user=OTHER`` and ``as_user=OTHER``, for a user beside it (a proxy user).
    """
    suffix = f"={other}" if named else ""
    built = {
        USER_ROAD: OptionArm(f"{USER_ROAD}{suffix}", {"user": other}, whoami, Answer(other)),
        AS_USER_ROAD: OptionArm(
            f"{AS_USER_ROAD}{suffix}", {}, whoami, Answer(other), scope_user=other
        ),
    }
    first, second = (built[road] for road in NAMED_ROADS)
    return first, second


def identity_roads(resolved: ResolvedCell) -> "list[OptionArm]":
    """The honoured roads to another user on *resolved*, built by this table's own builders.

    ``user=`` and ``as_user()`` each user the cell can reach by name
    (:attr:`~tests.conformance._resolved.ResolvedCell.targets`: the second
    user, then each user the lab declares reached through a proxy), where the
    family honours a user; ``sudo=True`` where it honours sudo
    (:func:`sudo_arm`), which is how root is reached here. A refused road is
    ``exec-options``' promise, not asked here.
    """
    whoami = resolved.vocabulary.whoami_command
    if whoami is None:
        return []
    roads: "list[OptionArm]" = []
    if honours(resolved, "user"):
        for target in named_targets(resolved):
            roads += user_arms(target.user, whoami, named=target.reached_by == PROXY)
    if honours(resolved, "sudo"):
        roads.append(sudo_arm(resolved, whoami))
    return roads


def arms(resolved: ResolvedCell, *, login: "str | None") -> "list[OptionArm]":
    """Every arm *resolved*'s route gives a stimulus for, in the order they run.

    *login* is the user a plain whoami answered on this host before any arm,
    or ``None`` where the vocabulary has no whoami. An honoured option whose
    stimulus the userland lacks has no arm (:func:`unrun_notes` says so); a
    refused option always has one, since its refusal needs no stimulus.
    """
    words = resolved.vocabulary
    prompting, prompt, whoami = words.prompting_command, words.prompt_text, words.whoami_command
    expects_ok, sudo_ok, user_ok = (honours(resolved, one) for one in ("expects", "sudo", "user"))
    other = resolved.switch_user
    built: "list[OptionArm]" = []

    if not expects_ok:
        built.append(_refused_arm("expects", {"expects": _expects("x", "y")}, resolved))
    elif prompting is not None and prompt is not None:
        token = fresh_token()
        built.append(
            OptionArm("expects", {"expects": _expects(prompt, token)}, prompting, Answer(token))
        )
        own, call = fresh_token(), fresh_token()
        built.append(
            OptionArm(
                "ShellCommand",
                {"expects": _expects(prompt, call), "log": LogMode.NORMAL},
                ShellCommand(cmd=prompting, expects=_expects(prompt, own), log=LogMode.NEVER),
                Answer(own, logged_nothing=True),
            )
        )
    if not sudo_ok:
        built.append(_refused_arm("sudo", {"sudo": True}, resolved))
    elif whoami is not None:
        built.append(sudo_arm(resolved, whoami))
        prompting_whoami = words.prompting_whoami_command
        if expects_ok and prompting_whoami is not None and prompt is not None:
            # The effective user and the answer, so the arm cannot pass with
            # sudo ignored where the login is not root (unrun_notes says so).
            token = fresh_token()
            built.append(
                OptionArm(
                    "expects+sudo",
                    {"expects": _expects(prompt, token), "sudo": True},
                    prompting_whoami,
                    Answer(f"{ROOT_LOGIN} {token}"),
                )
            )
    if not user_ok:
        built.append(_refused_arm("user", {"user": REFUSED_USER}, resolved))
    elif whoami is not None and other is not None:
        user, as_user = user_arms(other, whoami)
        built.append(user)
        if login is not None:
            built += [
                as_user,
                OptionArm(
                    "as_user+user",
                    {"user": login},
                    whoami,
                    Answer(login),
                    scope_user=other,
                ),
                OptionArm(
                    "after as_user", {}, whoami, Answer(login), scope_user=other, after_scope=True
                ),
            ]
    if not (sudo_ok and user_ok):
        built.append(_refused_arm("sudo+user", {"sudo": True, "user": REFUSED_USER}, resolved))
    elif whoami is not None and (sudo_user := sudo_user_arm(resolved, whoami)) is not None:
        built.append(sudo_user)
    return built


def unrun_notes(resolved: ResolvedCell, *, login: "str | None") -> "list[str]":
    """Why this cell skips an arm, or runs one that cannot discriminate; in a reader's words."""
    words = resolved.vocabulary
    notes: "list[str]" = []
    if honours(resolved, "expects") and words.prompting_command is None:
        notes.append(
            "expects= is honoured but this userland has no command that prompts and reads a "
            "line, so it is asserted by the unit tests, not here"
        )
    honoured_users = honours(resolved, "user") and words.whoami_command is not None
    if honoured_users and resolved.switch_user is None:
        notes.append("the login has no second user, so user= and as_user() are not run")
    if (
        honoured_users
        and resolved.switch_user is not None
        and honours(resolved, "sudo")
        and second_user_target(resolved) is None
    ):
        notes.append("what sudo does for the second user is unknown here, so sudo+user is not run")
    if (
        honoured_users
        and resolved.switch_user is not None
        and honours(resolved, "sudo")
        and not resolved.switch_user_may_sudo
        and second_user_target(resolved) is not None
    ):
        notes.append("the second user may not run sudo here, so sudo+user owes sudo's refusal")
    if (
        honoured_users
        and resolved.switch_user is not None
        and honours(resolved, "sudo")
        and resolved.switch_user_may_sudo
        and resolved.switch_user_stand_in
    ):
        notes.append("sudo+user is proved by the stand-in sudo only on this cell")
    if honoured_users and resolved.switch_user_stand_in:
        notes.append(
            f"the second user {resolved.switch_user!r} is a stand-in: `su - USER` sets the "
            "identity `id` reports, with no login, rc or profile of theirs"
        )
    if login == ROOT_LOGIN and honours(resolved, "sudo"):
        notes.append(
            "the login is root, so the sudo and expects+sudo arms cannot tell an elevation "
            "from none"
        )
    return notes


async def _plain_answer(host: BaseHost, resolved: ResolvedCell, token: str) -> str:
    command = resolved.vocabulary.distinct_answer_template.format(token=token)
    return (await issue(host, resolved, command)).output


async def issue_as(
    host: BaseHost,
    resolved: ResolvedCell,
    command: "str | ShellCommand",
    *,
    scope_user: "str | None" = None,
    after_scope: bool = False,
    **kwargs: Any,
) -> Any:
    """Issue *command* through *resolved*'s entry with *kwargs*, inside ``as_user(scope_user)``
    where one is named, or just after leaving it (*after_scope*).

    THE ONE DISPATCH of a call down a road to a user, for the options arms and
    the identity contract's roads.
    """
    if scope_user is None:
        return await issue(host, resolved, command, **kwargs)
    async with host.as_user(user=scope_user):
        if not after_scope:
            return await issue(host, resolved, command, **kwargs)
    return await issue(host, resolved, command, **kwargs)


async def issue_arm(host: BaseHost, resolved: ResolvedCell, arm: OptionArm) -> Any:
    """Issue *arm*'s call through *resolved*'s entry, inside its ``as_user()`` scope if any."""
    return await issue_as(
        host,
        resolved,
        arm.command,
        scope_user=arm.scope_user,
        after_scope=arm.after_scope,
        **arm.kwargs,
    )


async def run_arm(host: BaseHost, resolved: ResolvedCell, arm: OptionArm) -> Outcome:
    """Issue *arm* through *resolved*'s entry, with a plain command before and after it.

    The plain command prints a fresh token
    (:attr:`~tests.conformance._vocabulary.Vocabulary.distinct_answer_template`);
    its answer after the arm must equal its answer before, so a refusal that
    typed something onto a shared line shows in the next command's value. A
    refusal arm's own command prints its :attr:`OptionArm.token`, and every
    record of otto's loggers that holds it during the call is kept: a refusal
    that typed its command shows there, on every venue. Only
    :exc:`~otto.host.errors.UnsupportedOptionError` is caught: any other
    failure is the cell's, raised as it came, but the error a :class:`Denied`
    arm owes. An arm that elevates as a named account first has that
    account's sudo ask again (:attr:`OptionArm.elevates_as`).
    """
    if arm.elevates_as is not None and isinstance(arm.expected, (Answer, Denied)):
        await forget_sudo_timestamp(
            host,
            resolved,
            f"{cell_label(resolved)}: {arm.name}",
            arm.expected,
            arm.elevates_as.sudo,
            account=arm.elevates_as.user,
        )
    token = fresh_token()
    before = await _plain_answer(host, resolved, token)
    raised: "BaseException | None" = None
    value: "str | None" = None
    succeeded = False
    retcode: "int | None" = None
    timed_out = False
    with logged_output(host) as logged, records_containing(arm.token or token) as recorded:
        try:
            result = await issue_arm(host, resolved, arm)
        except UnsupportedOptionError as refused:
            raised = refused
        except Exception as error:  # noqa: BLE001 - caught_refusal re-raises any other class
            raised = caught_refusal(error, owed_refusal(arm.expected))
        else:
            value = result.output
            succeeded = (result.status, result.retcode) == (Status.Success, 0)
            retcode, timed_out = result.retcode, result.timed_out
    after = await _plain_answer(host, resolved, token)
    return Outcome(
        value=value,
        raised=raised,
        logged=[found.text for found in logged],
        typed_nothing=before == after and token in before,
        succeeded=succeeded,
        retcode=retcode,
        timed_out=timed_out,
        recorded=list(recorded) if arm.token is not None else [],
    )


def _ends_with_word(value: str, word: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(word)}$", value) is not None


def arm_mismatch(arm: OptionArm, outcome: Outcome) -> "str | None":
    """Why *outcome* is not what *arm* owes; ``None`` if it is."""
    if not isinstance(arm.expected, (Answer, Denied)):
        wrong = []
        if not isinstance(outcome.raised, UnsupportedOptionError):
            wrong.append(f"returned {outcome.value!r} instead of raising UnsupportedOptionError")
        elif outcome.raised.option not in arm.refused_options:
            wrong.append(
                f"refused {outcome.raised.option}=, not one of {arm.refused_options}, "
                "the options this host declares refused"
            )
        if outcome.recorded:
            wrong.append(f"the command was typed: {outcome.recorded!r}")
        if outcome.logged:
            wrong.append(f"logged {outcome.logged!r}")
        if not outcome.typed_nothing:
            wrong.append("the next plain command answered differently, so something was typed")
        return f"{arm.name}: {'; '.join(wrong)}" if wrong else None
    refusal = owed_refusal(arm.expected)
    if refusal is not None:
        if refusal.matches(outcome.raised):
            return None
        got = f"raised {outcome.raised!r}" if outcome.raised is not None else repr(outcome.value)
        return f"{arm.name}: {got}, expected {refusal}"
    if outcome.raised is not None:
        return f"{arm.name}: raised {outcome.raised!r}, expected {arm.expected!r}"
    assert outcome.value is not None
    if isinstance(arm.expected, Denied):
        assert outcome.retcode is not None
        why = value_mismatch(
            arm.expected, outcome.value, outcome.retcode, timed_out=outcome.timed_out
        )
        return None if why is None else f"{arm.name}: {why}"
    if not outcome.succeeded:
        return f"{arm.name}: the call did not succeed (value {outcome.value!r})"
    why = value_mismatch(arm.expected, outcome.value, 0, timed_out=outcome.timed_out)
    if why is not None:
        return f"{arm.name}: {why}"
    if arm.expected.logged_nothing and outcome.logged:
        return f"{arm.name}: a log=NEVER command logged {outcome.logged!r}"
    return None


def login_answered(result: CommandResult) -> "str | None":
    """The account a who-am-I call answered: its last line, where it completed with status 0
    and printed one; else ``None``. THE ONE READING of a who-am-I answer."""
    if not completed(result) or result.retcode != 0 or not result.output:
        return None
    return result.output.splitlines()[-1]


async def measured_login(host: BaseHost, resolved: ResolvedCell) -> "str | None":
    """The user a plain whoami answers on *host*; ``None`` where the vocabulary has none."""
    whoami = resolved.vocabulary.whoami_command
    if whoami is None:
        return None
    result = await issue(host, resolved, whoami)
    login = login_answered(result)
    assert login is not None, f"{cell_label(resolved)}: `{whoami}` {answered(result)}"
    return login
