"""The tables the reading of the guarantee judges by: the verdicts it gives, each kind of
break with its sentence and issue, the endings a fixed call has, and the words and step
texts it reads. :mod:`._guarantee` reads a record against them; the docs page renders them.
"""

from dataclasses import dataclass, field
from typing import Any

from . import _classify

ROOT = "root"
TRANSFER_VERBS = frozenset({"put", "get"})
LIVE, DRY = "live", "dry"

# -- the verdicts ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Break:
    scenario: str
    row: str
    """The row's key (``_record.row_key``): the call id, ``@<backend>`` for a per-backend call."""
    run: str
    part: int
    kind: str
    evidence: str
    today: str = ""
    """The row run's outcome today (``completed``, ``failed``, ``refused`` ...)."""
    ends: str = ""
    """How the call ends once the break is fixed: a key of :data:`ENDS`, one per row run
    (read it with :func:`ends_of`)."""
    issue: int | None = None
    """The issue that fixes this break: the kind's, or for a verb not built the row's own."""
    ending_awaits_ruling: bool = False
    """The row run's ending waits on the maintainer's ruling: :attr:`ends` is empty and
    :func:`ends_of` says so."""


ENDS: dict[str, str] = {
    "same result": "will end as it does today once fixed; only the way otto gets there changes",
    "different result": "will still complete once fixed, with the result the promise asks for",
    "works": "will work once fixed",
    "refused": "will be refused once fixed, by a refusal that names what is missing",
    "fails at the login": "will fail once fixed, when the host refuses the user's own login",
    "fails at the write": "will fail once fixed, when the host denies the user the write",
}
"""The closed set of endings a fixed call has, each with the phrase a reader sees."""


AWAITING_AN_ENDING = "awaiting a ruling"
"""What :func:`ends_of` gives for a row run whose ending waits on the maintainer."""
ENDINGS_AWAITING_A_RULING: frozenset[tuple[str, str, str]] = frozenset(
    {
        ("unix-ssh-login-without-password", "login-user-credential-scoped-to-telnet", "live"),
        ("unix-ssh-login-without-password", "login-user-no-credential", "live"),
        ("unix-ssh-login-without-password", "login-user-root-no-credential", "live"),
        ("unix-ssh-proxied-login", "login-user-credential-scoped-to-telnet", "live"),
        ("unix-ssh-proxied-login", "login-user-no-credential", "live"),
        ("unix-ssh-proxied-login", "login-user-root-no-credential", "live"),
        ("unix-ssh-su-only", "login-user-credential-scoped-to-telnet", "live"),
        ("unix-ssh-su-only", "login-user-no-credential", "live"),
        ("unix-ssh-su-only", "login-user-root-no-credential", "live"),
        ("unix-ssh-transfer-credential-first", "get-in-as-user-own-credential@ftp", "live"),
        ("unix-ssh-transfer-credential-first", "get-user-login@ftp", "dry"),
        ("unix-ssh-transfer-credential-first", "get-user-login@ftp", "live"),
        ("unix-ssh-transfer-credential-first", "get-user-own-credential@ftp", "dry"),
        ("unix-ssh-transfer-credential-first", "get-user-own-credential@ftp", "live"),
        ("unix-ssh-transfer-credential-first", "put-in-as-user-own-credential@ftp", "live"),
        ("unix-ssh-transfer-credential-first", "put-user-login-onto-other@ftp", "dry"),
        ("unix-ssh-transfer-credential-first", "put-user-login-onto-other@ftp", "live"),
        ("unix-ssh-transfer-credential-first", "put-user-login@ftp", "dry"),
        ("unix-ssh-transfer-credential-first", "put-user-login@ftp", "live"),
        ("unix-ssh-transfer-credential-first", "put-user-own-credential-onto-other@ftp", "dry"),
        ("unix-ssh-transfer-credential-first", "put-user-own-credential-onto-other@ftp", "live"),
        ("unix-ssh-transfer-credential-first", "put-user-own-credential@ftp", "dry"),
        ("unix-ssh-transfer-credential-first", "put-user-own-credential@ftp", "live"),
    }
)
"""The row runs (scenario, row, run) whose ending waits on the maintainer, pinned exactly:
a ``login`` naming a user to whom no means exists where the host has ``su`` (9), and an
ftp transfer naming a user whose own ftp credential the host refuses (14); a user whose
own declared login is refused ends at that login under either ruling and is not here."""


def ends_of(row_run: Break) -> str:
    """How *row_run* ends once its breaks are fixed: a key of :data:`ENDS`, or
    :data:`AWAITING_AN_ENDING`."""
    if row_run.ending_awaits_ruling:
        return AWAITING_AN_ENDING
    if row_run.ends not in ENDS:
        raise ValueError(f"{row_run.row}: no ending")
    return row_run.ends


@dataclass(frozen=True)
class Open:
    scenario: str
    row: str
    run: str
    evidence: str


@dataclass(frozen=True)
class Undecided:
    scenario: str
    row: str
    run: str
    part: int
    reason: str


@dataclass(frozen=True)
class NotApplicable:
    """A row run the promise says nothing about: a dry run that declined, or an option the
    verb does not have."""

    scenario: str
    row: str
    run: str
    reason: str


@dataclass(frozen=True)
class Met:
    scenario: str
    row: str
    run: str
    why: str


@dataclass
class Reading:
    breaks: list[Break] = field(default_factory=list)
    open: list[Open] = field(default_factory=list)
    undecided: list[Undecided] = field(default_factory=list)
    met: list[Met] = field(default_factory=list)
    """Live calls that did what the promise asks, or ended at a refusal or failure it
    requires."""
    not_applicable: list[NotApplicable] = field(default_factory=list)
    read: int = 0
    """The row runs read: each is in exactly one of met, not applicable, open, undecided, or
    the breaks."""
    rules: set[str] = field(default_factory=set)
    """The names of the :data:`TEXT_RULES` and :data:`STEP_TEXT` entries that matched."""

    @property
    def broken(self) -> int:
        """The row runs with at least one break."""
        return len({(b.row, b.run) for b in self.breaks})


@dataclass(frozen=True)
class BreakEntry:
    sentence: str
    part: int
    issue: int | None = None
    """The issue that fixes the kind; ``None`` where each row's issue is its own (a verb not
    built: the issue of the row's ``_classify`` entry, on :attr:`Break.issue`)."""


BREAKS: dict[str, BreakEntry] = {
    "work-without-user-not-for-login": BreakEntry(
        "With no user named, the work is done as another account than the host's login: a "
        "`put`'s file is another account's, a `get` reads the source as another account, or the"
        " payload is carried as another account.",
        1,
        1823,
    ),
    "transfer-ignores-as-user": BreakEntry(
        "Inside `as_user()`, a `put` or `get` is carried, read or written as another account "
        "than the block's user.",
        1,
        1823,
    ),
    "as-user-transfer-for-another-user-fails": BreakEntry(
        "A `put` or `get` naming a user inside an `as_user()` block for another user fails with"
        " `StagingRefusedError`.",
        2,
        1823,
    ),
    "switches-to-the-user-it-already-is": BreakEntry(
        "Asked to be the account the session already is, otto does work to become it: it types "
        "`su` to that account, or demands root to transfer as it.",
        2,
        1833,
    ),
    "switch-typed-where-the-user-can-log-in": BreakEntry(
        "For a user with a credential of their own that the server accepts, a command, an "
        "application shell, a transfer or a `login` for them (named on the call or by "
        "`as_user()`) types a switch to that user in another account's session, in this call or"
        " in the earlier call that built the session it reuses (or fails trying), instead of "
        "doing the work on a login of theirs.",
        2,
        1823,
    ),
    "refused-login-does-not-end-the-call": BreakEntry(
        "For a user whose own declared login the server refuses (root here), otto reaches them "
        "another way (a switch, or the login and elevation) instead of ending at the refusal.",
        2,
        1823,
    ),
    "transfer-goes-through-root-not-the-chain": BreakEntry(
        "A `put` or `get` as a user whose credential declares a chain is placed through root, "
        "never through the chain; where the login cannot reach root it fails.",
        2,
        1823,
    ),
    "no-credential-user-not-reached-through-root": BreakEntry(
        "A user with no credential that applies (root included) is not reached through root "
        "where the login can elevate: the call fails asking for a password.",
        2,
        1823,
    ),
    "as-user-password-not-used-by-every-operation": BreakEntry(
        "A password given to `as_user()` answers the block's own switch but not the `su` typed "
        "by an operation inside it, which is never answered; the operation fails (asking for a "
        "password, unable to probe the userland, or with a bare failed result).",
        2,
        1823,
    ),
    "su-missing-blamed-on-a-password": BreakEntry(
        'On a host with no `su`, a switch to a user with no other means fails saying "a '
        'rejected password is the usual cause", instead of a refusal saying `su` is missing.',
        2,
        1834,
    ),
    "sudo-right-missing-not-told-from-a-wrong-password": BreakEntry(
        "When `sudo` refuses the user for a missing right (not in sudoers, or no password to "
        "give), otto does not say so: it fails listing a wrong password among possible causes, "
        "or returns a bare failed result.",
        2,
        1834,
    ),
    "declared-login-not-tried": BreakEntry(
        "For a user with a declared credential of their own (root here), otto never tries that "
        "login: it types a switch in the login's session, and the call fails there.",
        2,
        1823,
    ),
    "user-option-fails-after-an-attempt": BreakEntry(
        "On an embedded device, an application shell given a user, or a named session's "
        "`switch_user()` or `as_user()`, starts and then fails, instead of refusing the user "
        "before anything is done.",
        5,
        1826,
    ),
    "sudo-runs-part-of-the-command-unelevated": BreakEntry(
        "With `sudo=True`, only the first command of a compound command runs as root; the rest "
        "runs as the user.",
        2,
        1086,
    ),
    "container-session-refuses-a-switch": BreakEntry(
        "A switch of user on a container's named session (`switch_user()`, `as_user()`, an "
        "application shell's user) is refused, where it should be a `su` typed in the "
        "container.",
        2,
        1826,
    ),
    "login-ignores-as-user": BreakEntry(
        "`login` inside `as_user()` opens as the host's login, not as the block's user.",
        3,
        1823,
    ),
    "login-user-refused-as-a-direct-login": BreakEntry(
        "`login --user U` is refused as a direct login otto does not open, before any login is "
        "tried, whatever U's means: it is not the guarantee's refusal, which names the missing "
        "means.",
        3,
        1823,
    ),
    "login-replays-a-chain-without-its-password": BreakEntry(
        "`login --user` for a user reached through a custom proxy fails asking for the via "
        "account's password, which `run` has and the login bridge does not pass.",
        2,
        736,
    ),
    "relative-get-not-under-default-dest-dir": BreakEntry(
        "With the host's `default_dest_dir` set, a relative `get` reads the file from the "
        "user's home, not from under that directory, where a relative `put` writes.",
        4,
        1835,
    ),
    "relative-get-resolves-against-the-device-root": BreakEntry(
        "On an embedded device, a relative `get` asks the device for the bare name, which it "
        "resolves against its root, while a relative `put` writes under the mount.",
        4,
        1835,
    ),
    "ftp-refuses-a-named-user": BreakEntry(
        "`put` and `get` with a named user over `ftp` are refused.",
        5,
        1823,
    ),
    "console-transfer-refuses-another-user": BreakEntry(
        "On a console, a `put` or `get` as a user other than the host's login is refused.",
        5,
        1823,
    ),
    "verb-not-built-on-this-kind-of-host": BreakEntry(
        "A verb or a session is not built on this kind of host, and otto says so: "
        + "; ".join(sorted({e.what for e in _classify.TABLE if e.cls == _classify.NOT_BUILT}))
        + ".",
        5,
    ),
    "refused-credential-waits-for-the-timeout": BreakEntry(
        "After the host refuses a credential (`sudo=True` or `user=`), otto does not end the "
        "call at that refusal: it waits out the command's timeout or starts new work on the "
        "host.",
        2,
        1852,
    ),
}
"""Each kind of break: a sentence true of every row of the kind, its part, and its issue."""

UNSEEN_PARTS: dict[str, int] = {
    "command-not-as-user": 3,
    "put-not-written-as-user": 4,
    "get-read-as-another-account": 4,
    "refused-after-the-payload-was-carried": 5,
}
"""Kinds the reading finds that today's record does not hold, with their parts. A row of one
has no :data:`BREAKS` entry, so the test of every kind fails on it until it gets one."""

CHANGE_KINDS: tuple[tuple[str, str], ...] = (
    ("'login --user U works where", "login-user-refused-as-a-direct-login"),
    ("'login --user U is refused as an unknown login", "login-user-refused-as-a-direct-login"),
    ("'put and get with user= over ftp are refused", "ftp-refuses-a-named-user"),
    ("'On a console, a transfer as a user other", "console-transfer-refuses-another-user"),
)
"""The kind of break for each change-table line a ``_classify`` entry quotes, matched by the
line's opening words; a change line no entry matches is a fault of this table."""

TEXT_RULES: dict[str, tuple[str, str]] = {
    "staging-refused": ("type", "StagingRefusedError"),
    "container-user-fixed": ("message", "a container session's user is fixed"),
    "cannot-reach-root": ("message", "cannot reach root to transfer as another user"),
    "no-password-for-switch": ("message", "asked for a password and this cred has none"),
    "transition-did-not-take": ("message", "the transition did not take"),
    "no-password-for-via": ("message", "whom sudo asks"),
    "sudo-turned-it-down": ("message", "otto gave the password once and sudo turned"),
    "no-elevation-mechanism": ("message", "provides no elevation mechanism"),
    "not-on-these-sessions": ("message", "is not supported on this host's sessions"),
}
"""Every rule that reads otto's words: name -> (the error's field, its text). A type matches
whole, a message by containing the text."""

STEP_TEXT: dict[str, str] = {
    "su-to": r"^su -(?: (\S+))?$",
    "stage": r"/otto-xfer-",
    "docker-user": r" -u ",
    "bare-name": r"^fs read [^/\s]+$",
    "fetched-elsewhere": r"^fetched, but not the file asked for: the one at (\S+)$",
}
"""Every rule that reads the text of a step (a typed line, a path, a command): name -> a
regular expression."""

REFUSED_CREDENTIAL = {"ssh-refused": None, "switch-refused": "password", "sudo-refused": "password"}
"""The steps that show the host refusing a credential, with the ``why`` that makes it one
(``None``: any)."""
REOPENING_STEPS = frozenset({"ssh-connect", "elevated", "switched"})
"""Steps after a refused credential that reach the account another way: the call did not
end at the refusal, which other kinds read."""
NEW_WORK_STEPS = frozenset({"channel-open", "ran", "userland-probed", "program-command"})
"""Steps after a refused credential that start new work on the host. A ``typed`` step is new
work too, unless the next step on its channel returns from a switch: that is otto leaving a
switch it made, the refusal's own unwinding (:func:`_guarantee.unwinds`)."""
MISSING_MEANS = frozenset({"not in sudoers", "a password is required", "no password was provided"})
"""The ``why`` of a ``sudo-refused`` step that says a means is missing: never a refused
credential."""

OPENING_STEPS = frozenset(
    {
        "ssh-connect",
        "ssh-refused",
        "channel-open",
        "line-connect",
        "line-login",
        "process-start",
        "ftp-connect",
        "nc-connect",
        "nc-serve",
        "nc-sender-connect",
        "sftp-open",
        "docker-exec",
        "docker-shell",
    }
)
"""Steps that open a connection or a channel in this call."""
CARRIAGE_STEPS = frozenset(
    {
        "scp",
        "sftp-put",
        "sftp-get",
        "ftp-data",
        "nc-connect",
        "nc-sender-connect",
        "shell-put-chunk",
        "shell-get-chunk",
        "device-fs-write",
        "device-fs-read",
    }
)
"""The steps that carry a payload, each stating it in its ``carries`` (direction and path)
and who carried it in its ``as``: the one statement of the set, which the generation's
test (``test_carriage``) holds to the record's."""
NATIVE_CARRIERS = frozenset({"scp", "sftp"})
"""The backends whose carrier is a program the login runs, not a command a switched shell
types: what they carry is the login's until something hands it over."""
CHANNEL_ACCOUNT = (
    "a channel is at the account a step says it runs ``as``, or where a ``switched`` or "
    "``returned`` step leaves it (``to``)"
)
"""What a channel's account is: the one statement both the reading and its test follow."""
HANDLE_VERBS = frozenset({"handle"})
BY_TODAY = "by today"
"""A kind whose ending follows today's: where today's call completed, its result (or only
its route) is what changes; where it did not, it works."""
BY_MEANS = "by the user's means"
"""It works where the user has a means (an accepted login of their own, a chain, or a login
that reaches root); else it is refused, naming what is missing."""
BY_USERS = "by the host's users"
"""Refused where a user is named on a host with no users; else it works."""

KIND_ENDS: dict[str, str] = {
    "work-without-user-not-for-login": BY_TODAY + ": different result",
    "transfer-ignores-as-user": BY_TODAY + ": different result",
    "as-user-transfer-for-another-user-fails": "works",
    "switches-to-the-user-it-already-is": BY_TODAY + ": same result",
    "switch-typed-where-the-user-can-log-in": BY_TODAY + ": same result",
    "refused-login-does-not-end-the-call": "fails at the login",
    "transfer-goes-through-root-not-the-chain": BY_TODAY + ": same result",
    "no-credential-user-not-reached-through-root": "works",
    "as-user-password-not-used-by-every-operation": "works",
    "su-missing-blamed-on-a-password": "refused",
    "sudo-right-missing-not-told-from-a-wrong-password": "refused",
    "refused-credential-waits-for-the-timeout": "same result",
    "declared-login-not-tried": "fails at the login",
    "user-option-fails-after-an-attempt": "refused",
    "sudo-runs-part-of-the-command-unelevated": "different result",
    "container-session-refuses-a-switch": "works",
    "login-ignores-as-user": "different result",
    "login-user-refused-as-a-direct-login": BY_MEANS,
    "login-replays-a-chain-without-its-password": "works",
    "relative-get-not-under-default-dest-dir": "different result",
    "relative-get-resolves-against-the-device-root": "works",
    "ftp-refuses-a-named-user": "works",
    "console-transfer-refuses-another-user": "works",
    "verb-not-built-on-this-kind-of-host": BY_USERS,
    "command-not-as-user": BY_TODAY + ": different result",
    "put-not-written-as-user": BY_TODAY + ": different result",
    "get-read-as-another-account": BY_TODAY + ": different result",
    "refused-after-the-payload-was-carried": "refused",
}
"""Every kind's ending once fixed, in one place: an ending of :data:`ENDS`, or a rule
(:data:`BY_TODAY`, :data:`BY_MEANS`, :data:`BY_USERS`) that
:meth:`_guarantee._Verdict.kind_ending` reads against the row run. The row run's own facts
come first (:meth:`_guarantee._Verdict.ending`)."""
END_ORDER = (
    "fails at the login",
    "fails at the write",
    "refused",
    "works",
    "different result",
    "same result",
)
"""Where a row run's kinds would end differently, the first of them in this order holds."""
NOTHING_CHECKED = "completed, with no check in the record to read"
"""The reason a completed call is met with no positive evidence: counted, and pinned."""
OPEN_TOO = "root's result onto an existing file is an open question here too"
"""Said on a break's evidence where the row is also one of the open results."""


def options_of(row: dict[str, Any]) -> set[str]:
    """What the row varies, as the record states it."""
    return set(row["varied"].split("+"))


NAMED = {
    "call": "call",
    "handle": "call",
    "declared": "call",
    "app-shell-class": "class",
    "none": "none",
}
"""The row's ``for.named``, as the reading groups it: ``call`` (named on the call, a handle's
switch, a container's declared user), ``class`` (an application shell class's user), ``none``
(no user named; ``block`` where an ``as_user()`` block names one)."""
ON_A_HANDLE = "on a handle"
RELATIVE = "relative path"
DEFAULT_DEST_DIR = "default_dest_dir"
BASELINE = "baseline"
OUTSIDE_MOUNT = "outside mount"
"""The ``varied`` tokens the reading uses: the row's own words for these facts."""


def on_handle(row: dict[str, Any]) -> bool:
    """The call is on a handle the caller holds (a named session, a borrowed application shell):
    the one place this is read."""
    return row["verb"] in HANDLE_VERBS or ON_A_HANDLE in options_of(row)


def relative_of(row: dict[str, Any]) -> str | None:
    """``"default_dest_dir"`` or ``"plain"`` for a relative path, ``None`` otherwise: the one place
    a row's relative-path facts are read."""
    options = options_of(row)
    if RELATIVE not in options:
        return None
    return DEFAULT_DEST_DIR if DEFAULT_DEST_DIR in options else "plain"


def part_of(kind: str) -> int:
    return BREAKS[kind].part if kind in BREAKS else UNSEEN_PARTS[kind]


def kind_of_change(change: str) -> str:
    found = [kind for words, kind in CHANGE_KINDS if words in change]
    if len(found) != 1:
        raise ValueError(f"no single kind of break for the change {change!r}")
    return found[0]
