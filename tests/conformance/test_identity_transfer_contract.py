"""A file sent or fetched as a user is sent or fetched as that user, and only as them.

The transfer half of the identity contract (``test_identity_command_contract.py``
is the command half, ``test_identity_login_contract.py`` the login half). For
``put`` and ``get`` with ``user=``, over the cell's own transfer backend, the
item asks of each SUBJECT (:class:`Subject`: an account, how it is named, and
the account a broken road would run as instead) these named parts
(:class:`~tests.conformance._parts.Parts`):

- ``<user>/put/lands``: into a directory only the user may write (theirs,
  mode 700), the file lands owned by them, byte for byte;
- ``<user>/put/keeps-owner``: onto a file another account owns that the user
  may write (mode 666: by mode, since the guests declare no group the two
  accounts share), the content changes, and the owner and the mode stay;
- ``<user>/put/denied-file``: onto a file the user may not write, the call
  fails and the directory it is in, every file in it included, is as it was;
- ``<user>/put/denied-dir``: into a directory the user may not write, the
  call fails and the directory is as it was;
- ``<user>/get/fetched``: a file only the user may read comes back byte for
  byte;
- ``<user>/get/denied``: a file another account owns, which root can read and
  the user cannot, is not fetched, and nothing is written locally: no file,
  no empty file, no partial.

A DENIAL IS A PERMISSION DENIAL, not any failure. After each denied call the
fixture opens the place up (the file to 666 or 644, the directory to 777) and
the SAME transfer is made again: it must then land, or come back, byte for
byte. A wrong path, a transport error or a failed staging step fails that
repeat. Where the route's failure message says why (:class:`Diagnosis`, one
per route: :func:`diagnosis`) the first call's message must also name the
requested remote path and a permission refusal, whichever of the two it
carries; the local source every per-file message starts with
(``BaseFileTransfer``: ``<source>: <error>``) proves nothing about where the
refusal happened.

Root, where the login may elevate (:func:`~tests.conformance._identity.root_target`),
is asked ``root/put/reached`` and ``root/get/reached``: a directory and a
file only root may reach. Root has no denied case. ``user="root"`` is not
refused here as the command half refuses it: a transfer reaches root by the
login's own elevation (``otto.host.elevated_transfer``), never by ``su`` to
root.

A login the lab declares and the server refuses
(:func:`~tests.conformance._options.server_refused_targets`) is asked on the base cell and on
the proxied and own-credential legs: ``<user>/put/refused`` and ``<user>/get/refused`` owe an
error that denies the call and names them (:class:`~tests.conformance._options.ServerRefusal`),
with nothing placed or fetched, whatever the login may elevate to, on a console too. After each
verb ``<user>/<verb>/then-answers`` owes the login to the next command, so neither left a session
at a prompt or as someone else.

The access account itself, naming no user, is asked ``login/put/keeps-owner``
and ``login/put/denied-file`` in a directory it may write: a file another
account owns keeps that owner where the login may write it, and the put
fails, changing nothing, where it may not. Where no named user is asked a denial
over the carrier's own route and answers it (:func:`login_asks_denials`: every ftp
cell, and a console cell whose users are refused or elevated), the access account is
also asked ``login/put/denied-dir`` and ``login/get/denied``, another account's 755
directory and 600 file, so a passing part reads the route's denials, and the control
offers them wrong. Each of the cell's legs is an item of its own: on each (the
proxied leg, the chained one whose login is two hops deep, and, where the
transfer signs in for itself, the own-credential one whose transfer signs in
as the second user), the leg's login naming no user is asked the six parts of
a named user, as ``<leg>/login/...``: the work is owed to the login, not to
the account you connected as or the one the transfer signs in as. On the
proxied and own-credential legs each user :func:`subjects` gives for the
leg's own facts is asked too, as ``<leg>/<user>/...``, denied by the leg's
login. Over scp and sftp a user with a credential of their own is carried by a
connection signed in as that user, so only the nc cells prove there that a
named user is not an ignored ``user=``. Each leg's login is also asked
``<leg>/login/get/readable``: a get of a file the account the leg connected
as owns and anyone may read, which passes as either account, so a get that
does not work at all is never absorbed by an expected failure.
WHICH ACCOUNT A DENIED CASE IS DENIED BY is the one a broken road would run
as, so that road is not also denied: the cell's login for a user named, the
base cell's login (the account the leg connected as) for a path leg's own
login, and the account the transfer signs in as for the own-credential leg's
(:func:`broken_road`). A
directory only the user may write is one that account may not write, so a
``user=`` that was ignored fails ``lands`` too.

SEVERAL FILES IN ONE CALL, INSIDE ``as_user()``, naming no user, are asked of the base
cell for each user with a login of their own
(:func:`~tests.conformance._options.as_user_targets`):

- ``as-user/<user>/put/several``: :data:`SEVERAL` files put by one call into a directory
  only the user may write are ALL theirs, byte for byte, with nothing beside them;
- ``as-user/<user>/get/several``: as many files only the user may read, got by one call,
  ALL come back byte for byte, with nothing beside them.

The files may be in flight together where the transfer moves several at once, so an answer to
"whose is this" that is read again for each file can differ between them: a part passes only
where every file is the user's, and a call that moved some as the user and some as the login
fails. Over a transfer that opens a connection of its own (scp, sftp, ftp) every file is
moved as the login today, who may neither write that directory nor read those files. That is
absorbed only in the shape it was measured in (:func:`put_all_refused`,
:func:`get_none_fetched`): the call answered an error, each file's own entry is the carrier's
permission denial, and nothing was placed, or fetched. One file refused beside another
that moved is not that shape. Not looked for: a copy left anywhere but the directory asked.
Not asked here: a block on a leg, or one for root or for a user reached through a proxy.

A console serves one client and carries every transfer on its one session as
its login, so otto refuses a transfer as any account it authenticates
(``UnixHost._refuse_console_transfer``): a user with a credential of their
own, and root where the cell declares root's credential. That is a row of its own
(``test_identity_transfer_console_contract.py``, by the functions here), where the subject is
asked ``<user>/put/refused`` and ``<user>/get/refused`` instead, and nothing
lands. A transfer inside such a user's ``as_user()`` block is refused as one
naming them is: the block is asked ``as-user/<user>/put/several/refused`` and
``as-user/<user>/get/several/refused``, and none of the files lands or comes
back. Over scp, sftp and ftp every file is moved as the login there too,
bounded as on any other term.

Every file and directory is placed, proved (owner, mode, root's read) and
removed as root through the cell's setup road
(``tests/conformance/_owned_files.py``), outside every part; no fixture call
passes ``user=``. What lands is read back as root. A removal that leaves
anything behind fails the item. No put lands directly in the shared scratch
directory: each goes into a directory of the item's own, removed with what
is in it. Local files live in one directory of the item's own, removed after
the last judge.

Only an error of the class a subject is owed (a console's refusal) is a
part's value; any other error a transfer raises fails the item as itself
(:func:`~tests.conformance._options.caught_refusal`).

A transfer that signs in for itself (``ftp``) is owed every part any
carrier is: the login naming no user is the account ftp signs in as on the
base cell, so its parts pass there, and every user named is owed as on any
cell; otto raises ``NotImplementedError`` for each today
(:data:`~tests.conformance._known_failure.OWN_SIGN_IN_USER_ISSUE`), before a
console's own refusal, which is what a part of such a user takes as its
bounded answer (:func:`own_sign_in_refusal`).

The domain is the bed's unix cells, whose file permissions are real, over
every transfer backend (:func:`applicable_cell`). Bed venue only
(``tests/conformance/_venue.py``, ``BED_ONLY_MODULES``): a hermetic cell's
users are stand-ins with no files of their own.
"""

import contextlib
import dataclasses
import re
from collections.abc import AsyncIterator, Callable
from pathlib import Path, PurePath
from typing import Any

import pytest

from otto.host.errors import StagingRefusedError, UnsupportedOnUserlandError
from otto.host.host import BaseHost
from otto.host.identity import ROOT_LOGIN
from otto.result import CommandResult, Result, Status
from tests.conformance._entry import (
    OWN_CREDENTIAL,
    PROXIED,
    UNIX,
    closed_beside,
    is_leg,
)
from tests.conformance._file_results import (
    Got,
    entry_failed,
    entry_matches,
    entry_of,
    entry_said,
    failed,
    keyed_by,
    shape_pattern,
)
from tests.conformance._halves import fresh_dir
from tests.conformance._identity import (
    ANSWERS_CASE,
    REFUSED_CASE,
    WRONG_ACCOUNT_SAID,
    AfterRefusal,
    after_refusal,
    answers_for_its_file,
    block_prefix,
    broken_road,
    dials_a_named_user,
    judge_login_after,
    judge_nothing_left,
    judge_transfer_refused,
    login_prefix,
    on_the_logins,
    opened_leg,
    owed_console_refusal,
    passing_directions,
    prove_accounts,
    root_target,
    server_refusal,
    stop_unrecovered,
    timed_out_follow_up,
    whoami_command,
    wrong_account_issue,
    wrong_server_refusals,
)
from tests.conformance._known_failure import (
    AS_USER_HOME_ISSUE,
    AS_USER_HOME_TRANSFERS,
    NAMED_USER_TRANSFER_ISSUE,
    OWN_SIGN_IN_USER_ISSUE,
    REFUSED_LOGIN_ISSUE,
    KnownFailure,
)
from tests.conformance._options import (
    Refusal,
    ServerRefusal,
    SwitchAnswered,
    as_user_targets,
    described,
    fresh_token,
    named_targets,
    naming_another,
    proves_files,
    server_refused_targets,
    switch_answered,
    switch_tried,
)
from tests.conformance._owned_files import (
    READABLE,
    FileState,
    OwnedDir,
    OwnedFile,
    PlaceState,
    file_bytes,
    file_state,
    holds_exactly,
    left_as_placed,
    opened_up,
    owned_dir,
    owned_file,
    place_state,
    setup_host,
)
from tests.conformance._parts import Parts, parts_failed
from tests.conformance._resolved import OWN_LOGIN, ResolvedCell, may_sudo
from tests.conformance._sample import cell_label
from tests.conformance._transfer import opens_its_own_connection, signs_in_for_itself
from tests.conformance._transferred import (
    FTP_PUT_REFUSAL,
    NC_PUT_REFUSAL,
    failed_result,
    first_byte_changed,
    judge_failed,
    judge_transferred,
    local_bytes,
    local_entries,
    local_files,
    not_transferred,
    refused_unchanged,
    succeeded,
    token_source,
    transfer_for,
    transfer_text,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]


PUT, GET = "put", "get"
"""The two verbs."""

SEVERAL = 4
"""How many files one call moves inside ``as_user()``."""

OWN_DIR_MODE, CLOSED_DIR_MODE, OPEN_DIR_MODE = 0o700, 0o755, 0o777
"""A directory only its owner may write (and list); one its owner alone may write but
anyone may enter; and one anyone may write, a closed one opened up."""

SHARED_MODE, KEPT_MODE = 0o666, 0o644
"""A file anyone may write (also what a kept file is opened up to), and one only its owner
may write."""

PERMISSION_REFUSAL = "permission denied"
"""What a denial's message says, in any case, on a route whose :class:`Diagnosis` carries
it: the guest userland's English wording (``strerror(EACCES)``), which every bed guest speaks."""


@dataclasses.dataclass(frozen=True)
class Diagnosis:
    """What a route's denial message carries, so what its judge requires of one."""

    put_path: bool
    """A denied put's message names the remote destination it was refused. A get has no
    such check: its per-file message starts with its remote source on every route, so
    naming it proves nothing."""

    permission: bool
    """A denial's message says :data:`PERMISSION_REFUSAL`."""

    put_shape: "str | None" = None
    """A regex found in a denied put's message, ``{path}`` the escaped remote destination:
    for a route whose denial has a shape of its own and no reason. Found, not matched
    whole: a retried attempt's message ends with ``(two attempts were made)``."""

    get_shape: "str | None" = None
    """The same for a denied get, ``{path}`` the escaped remote source."""

    reason: "str | None" = None
    """A regex of all a denial says after the ``<source>: `` every per-file message starts
    with, ``{path}`` the escaped remote path, for either verb: read only where the denial
    bounds a known defect (:func:`carrier_denied`)."""


NC_GET_DENIAL = (
    r"nc get of {path}: the (?:sender on .+ ended without connecting to .+|listener on .+ "
    r"ended before the transfer started): the (?:sender|listener) command exited with "
    r"status [1-9]\d*"
)
"""nc's get whose remote end's redirect from the source failed."""

FTP_GET_DENIAL = (
    r"^{path}: the server refused to send it: Waiting for \('1xx',\) but got 550 "
    r"\[' Failed to open file\.'\]\Z"
)
"""ftp's get the server refused to open: the whole message, its ``550`` reply after the remote
source ``BaseFileTransfer`` starts it with (measured on the bed)."""

ELEVATED_DIAGNOSIS = Diagnosis(put_path=True, permission=True)
"""A user reached by elevation: the write (``cat > target``) or the copy (``cp``) runs as
them and its shell or ``cp`` line, naming the remote path and the refusal, is the file's
message (``otto.host.elevated_transfer``); a staging failure is worded as one."""

CARRIER_DIAGNOSES: "dict[str, Diagnosis]" = {
    # The remote scp's own error line, "<path>: Permission denied" (asyncssh's scp).
    "scp": Diagnosis(put_path=True, permission=True, reason=r"scp: {path}: Permission denied"),
    # sftp-server's status text is "Permission denied" alone, with no path.
    "sftp": Diagnosis(put_path=False, permission=True, reason="Permission denied"),
    # No reason, only the shape: a put's listener redirect, a get's sender (or tunnelled
    # listener) redirect, failing with a status (nc.py's ended-command failures). A
    # readiness timeout, a stat failure and a transport failure read otherwise; a netcat
    # that exits with a status for another reason at that step stays indistinguishable.
    "nc": Diagnosis(
        put_path=False,
        permission=False,
        put_shape=NC_PUT_REFUSAL,
        get_shape=NC_GET_DENIAL,
    ),
    # The server's reply code, no reason text: vsftpd answers "553 Could not create file."
    # and "550 Failed to open file." (measured on the bed guests); a missing directory or
    # file reads the same, which the place's own state before the call rules out.
    "ftp": Diagnosis(
        put_path=False,
        permission=False,
        put_shape=FTP_PUT_REFUSAL,
        get_shape=FTP_GET_DENIAL,
    ),
}
"""A carrier's own denial, for an account it moves files as directly."""

UNDIAGNOSED = Diagnosis(put_path=False, permission=False)
"""A route whose denial message is not established: only the repeat judges it."""


def diagnosis(transfer: str, elevated: bool) -> Diagnosis:
    """THE ONE DECISION of what a denial's message carries, by route: by elevation, else the
    carrier's own."""
    return ELEVATED_DIAGNOSIS if elevated else CARRIER_DIAGNOSES.get(transfer, UNDIAGNOSED)


LEG_DEFECT_SENTENCES = {
    True: (
        ": an elevated transfer stages files as the login, but its commands run as "
        "'{{account}}' while {transfer} uploads as {via!r}"
    ),
    False: (
        ": '{{account}}' cannot reach root to transfer as another user: sudo is not usable "
        "(`sudo true` it exited 1: otto-sudo-"
    ),
}
"""otto's refusal, today, of a transfer as a user reached by elevation on a leg, after the
host's name, by whether the leg's login may sudo: where it may, the staging check refuses
the account split (``StagingRefusedError``); where it may not, sudo's own refusal of the
probe (exit status 1, then the probe's own ``otto-sudo-`` prompt marker, measured on test2
and test4) refuses elevation (``UnsupportedOnUserlandError``); ending at the marker keeps
another status (127, 10) out. It assumes the marker follows the status directly, so sudo's
one-time lecture must already be spent for that login on the guest; a lecture would fail
the parts loudly under the other name, never pass. ``_options.value_mismatch`` words sudo's
refusal of a command's value, prompt and sudoers line, not otto's probe report, so it is
not this match. A probe that timed out reads otherwise and is no part's
answer."""

OWN_SIGN_IN_SENTENCE = (
    ": {verb}(user=...) over {transfer} — the {transfer} backend authenticates separately "
    "with its own creds"
)
"""otto's refusal, today, of ``user=`` over a transfer that signs in for itself, after the
host's name (``UnixHost.put`` and ``UnixHost.get``): worded the same for every user."""


@dataclasses.dataclass(frozen=True)
class KnownRefusal:
    """A filed defect a subject meets instead of the owed transfer: its issue, and the
    refusal otto raises for each verb (a ``put`` answering the ``get`` sentence is not it)."""

    issue: int
    put: Refusal
    get: Refusal
    said: str = "is refused"
    """What the defect does with the subject, in the expected failure's reason."""

    def refusal(self, verb: str) -> Refusal:
        """The refusal *verb* raises."""
        return self.put if verb == PUT else self.get


@dataclasses.dataclass(frozen=True)
class Subject:
    """Who a transfer is sent as: the account, how it is named, and who would be denied in
    its stead."""

    prefix: str
    """Before each of its part names: the user's name, ``root``, ``login``."""

    user: "str | None"
    """The ``user=`` passed; ``None`` for a call naming no user."""

    account: str
    """The account the bytes must be owned by and read as."""

    denier: str
    """The account a broken road would run as, which owns what this subject is denied."""

    refusal: "Refusal | None" = None
    """otto's refusal, where it refuses this subject by design."""

    diagnosis: Diagnosis = UNDIAGNOSED
    """What a denial's message carries on this subject's route (:func:`diagnosis`)."""

    elevated: bool = False
    """Whether otto reaches the account by elevating rather than signing in as it."""

    readable: bool = False
    """Whether the subject is also asked ``get/readable``: a file the account the leg
    connected as owns and anyone may read (644), which a get passes as either account and
    fails only where get does not work. Asked of each leg's login; never expected to fail."""

    defect: "KnownRefusal | None" = None
    """The error a known defect raises instead of the owed transfer: taken as the parts'
    answer, by verb, which they then fail, so the expected failure bounds it; any other
    error is raised as itself."""

    block: "str | None" = None
    """The user of the ``as_user()`` block each call is made in; ``None`` for no block. A
    subject of a block is asked several files in one call, and nothing else."""

    wrong_account: bool = False
    """Whether a known defect runs this subject's transfer naming no user as another
    account (:func:`wrong_account_issue`, and in a block
    :data:`~tests.conformance._known_failure.AS_USER_HOME_ISSUE`). Each part that defect
    fails is then bounded by its known shape: a block's by :func:`put_all_refused` and
    :func:`get_none_fetched`; ``put/lands`` and ``get/fetched`` by the route's own permission denial
    (:func:`carrier_denied`), the get leaving nothing locally; ``put/denied-file``,
    ``put/denied-dir`` and ``get/denied`` by the transfer succeeding as the other
    account. Any other failure of theirs is named as not the known one."""


def moves_files_as_users(resolved: ResolvedCell) -> bool:
    """A bed unix cell whose file permissions are real, with somewhere to put a file and a
    login that is not root, over any transfer backend."""
    return (
        resolved.family == UNIX
        and resolved.remote_scratch is not None
        and resolved.login not in (None, ROOT_LOGIN)
        and proves_files(resolved)
    )


def applicable_cell(resolved: ResolvedCell) -> bool:
    """A bed unix cell whose files are moved as users (``moves_files_as_users``), on a leg, or on
    a login that has a user to name."""
    return moves_files_as_users(resolved) and (is_leg(resolved) or bool(subjects(resolved)))


def refused_on_its_console(resolved: ResolvedCell) -> bool:
    """A bed unix cell whose files are moved as users (``moves_files_as_users``), reached as its
    own login, on a console that owes a user it names a refusal."""
    return (
        moves_files_as_users(resolved)
        and not is_leg(resolved)
        and bool(console_refused_subjects(resolved))
    )


_ITEM = "test_a_transfer_runs_as_the_user_it_names"


def as_connected_parts(prefix: str) -> "tuple[str, ...]":
    """The parts of a leg's login (*prefix*, e.g. ``proxied/login``) that a transfer run as the
    account the leg connected as fails. ``<prefix>/put/keeps-owner`` is not among them: that
    account may write that file too, so on a cell with the defect it still proves that the
    leg's put works at all and writes in place."""
    return tuple(
        f"{prefix}/{verb}/{case}"
        for verb, case in (
            (PUT, "lands"),
            (PUT, "denied-file"),
            (PUT, "denied-dir"),
            (GET, "fetched"),
            (GET, "denied"),
        )
    )


def asked_parts(resolved: ResolvedCell, test_name: str) -> "list[str]":
    """Every part *test_name* asks on *resolved*."""
    return part_names(resolved)


def expected_item_failure(resolved: ResolvedCell, test_name: str) -> "KnownFailure | None":
    """The parts the filed defects break of what *resolved*'s item asks (:func:`known_breaks`)."""
    if test_name != _ITEM or not applicable_cell(resolved):
        return None
    return known_breaks(resolved, asked_subjects(resolved))


def known_breaks(resolved: ResolvedCell, asked: "list[Subject]") -> "KnownFailure | None":
    """Where a leg's transfer naming no user runs as another account than its login
    (:func:`wrong_account_issue`), the login parts it fails; every subject of *asked* with a
    known :attr:`Subject.defect`: a user named over a transfer that signs in for itself, and a
    user the proxied leg reaches by elevation; and each ``as_user()`` block whose transfer runs
    as the login (:func:`block_subjects`). One declaration, the union of the parts each
    fails; the base cell's own login parts, a leg's keeps-owner and readable, and the
    parts of a user with a credential of their own over a carrier that carries them, are not
    among them, so "every transfer fails" is not this expected failure."""
    failing: "list[str]" = []
    said: "list[str]" = []
    transfer = resolved.cell.transfer
    on = f" on the {resolved.leg} login" if resolved.leg else ""
    issue = wrong_account_issue(resolved) if is_leg(resolved) else None
    if issue is not None:
        failing += as_connected_parts(login_prefix(resolved))
        said.append(
            f"{on_the_logins([resolved])}, {transfer} naming no user moves the file as "
            f"{WRONG_ACCOUNT_SAID[issue]} (#{issue})"
        )
    by_issue: "dict[tuple[int, str], list[str]]" = {}
    for subject in asked:
        if subject.defect is None:
            continue
        failing += defect_parts(subject)
        broken = (subject.defect.issue, subject.defect.said)
        by_issue.setdefault(broken, []).append(subject.user or "")
    said += [
        f"{transfer} as {'/'.join(users)}{on} {does} (#{number})"
        for (number, does), users in by_issue.items()
    ]
    in_blocks = [one for one in asked if one.block is not None and one.wrong_account]
    if in_blocks:
        failing += [name for subject in in_blocks for name in subject_parts(subject)]
        owed = ", where a refusal is owed" if any(one.refusal for one in in_blocks) else ""
        said.append(
            f"inside as_user(), {transfer} moves every file of a call as the login"
            f"{owed} (#{AS_USER_HOME_ISSUE})"
        )
    if not failing:
        return None
    return KnownFailure(reason="; ".join(said), raises=parts_failed(*failing))


def subjects(resolved: ResolvedCell) -> "list[Subject]":
    """The users named on *resolved* (THE ONE TABLE): each target reached by name, then root
    where the login may elevate.

    An account otto would sign in as is refused on a console
    (:func:`~tests.conformance._identity.refused_on_console`).
    """
    login = resolved.login
    assert login is not None
    named = []
    for target in named_targets(resolved):
        if not proves_files(resolved, target):
            continue
        own = target.reached_by == OWN_LOGIN
        refusal = owed_console_refusal(resolved, target)
        route = diagnosis(resolved.cell.transfer, elevated=not own)
        named.append(
            Subject(
                target.user,
                target.user,
                target.user,
                login,
                refusal,
                route,
                not own,
                defect=own_sign_in_refusal(resolved, target.user),
            )
        )
    root = root_target(resolved)
    if root is not None:
        refusal = owed_console_refusal(resolved, root)
        named.append(
            Subject(
                ROOT_LOGIN,
                ROOT_LOGIN,
                ROOT_LOGIN,
                login,
                refusal,
                defect=own_sign_in_refusal(resolved, ROOT_LOGIN),
            )
        )
    return named


def server_refused_subjects(resolved: ResolvedCell) -> "list[Subject]":
    """The declared logins the server refuses, each named with ``user=`` and owed the refusal."""
    login = resolved.login
    assert login is not None
    return [
        Subject(
            user,
            user,
            user,
            login,
            server_refusal(resolved, user, transfer=True),
            defect=wrong_refusal(resolved, user),
        )
        for user in (target.user for target in server_refused_targets(resolved))
    ]


def wrong_refusal(resolved: ResolvedCell, user: str) -> "KnownRefusal | None":
    """What otto answers today in place of the refusal owed for *user*, a declared login the
    server refuses. Over a transfer that signs in for itself, that it takes no ``user=`` at
    all, naming no one. Over one that runs its commands on the login's own session, on a term
    where otto becomes a named user (:func:`~tests.conformance._identity.dials_a_named_user`),
    ``su``'s password prompt, answered or raised by the verb as the denial would be
    (:func:`~tests.conformance._identity.answers_for_its_file`).
    ``None`` elsewhere."""
    transfer = resolved.cell.transfer
    if (own := own_sign_in_refusal(resolved, user)) is not None:
        return dataclasses.replace(own, said="is refused without naming them")
    if opens_its_own_connection(transfer) or dials_a_named_user(resolved):
        return None
    answering = answers_for_its_file(transfer)
    put, get = (
        switch_answered(user) if verb in answering else switch_tried(user) for verb in (PUT, GET)
    )
    return KnownRefusal(REFUSED_LOGIN_ISSUE, put, get, "types su instead of being denied")


def named_subjects(resolved: ResolvedCell) -> "list[Subject]":
    """THE ONE SELECTION of the users named with ``user=`` through *resolved*'s own host, in
    order: those the cell reaches, then the declared logins the server refuses."""
    return [*subjects(resolved), *server_refused_subjects(resolved)]


def base_subjects(resolved: ResolvedCell) -> "list[Subject]":
    """Every subject asked through *resolved*'s own host beside its access account, in order:
    those a console owes a refusal are the other row's (:func:`console_refused_subjects`)."""
    every = [*named_subjects(resolved), *block_subjects(resolved)]
    return [subject for subject in every if not _refused_by_the_console(subject)]


def console_refused_subjects(resolved: ResolvedCell) -> "list[Subject]":
    """The subjects *resolved*'s console owes a refusal, named and in a block, in order."""
    every = [*subjects(resolved), *block_subjects(resolved)]
    return [subject for subject in every if _refused_by_the_console(subject)]


def _refused_by_the_console(subject: Subject) -> bool:
    """Whether it is otto that owes *subject* the refusal, not the server."""
    return subject.refusal is not None and not isinstance(subject.refusal, ServerRefusal)


def asked_subjects(resolved: ResolvedCell) -> "list[Subject]":
    """THE ONE SELECTION of what the item asks through *resolved*'s host, in order: a leg's
    (:func:`leg_subjects`), or the base cell's own (:func:`base_subjects`), whose access account
    is asked beside them (:func:`ask_access_account`)."""
    return leg_subjects(resolved) if is_leg(resolved) else base_subjects(resolved)


def block_subjects(resolved: ResolvedCell) -> "list[Subject]":
    """The users whose ``as_user()`` block several files are moved in, naming no user: each
    of :func:`~tests.conformance._options.as_user_targets`, whom the login stands in for on
    a broken road. On a console such a call owes the refusal one naming the user does
    (:func:`~tests.conformance._identity.owed_console_refusal`)."""
    login, transfer = resolved.login, resolved.cell.transfer
    assert login is not None
    return [
        Subject(
            block_prefix(target.user),
            None,
            target.user,
            login,
            owed_console_refusal(resolved, target),
            diagnosis(transfer, elevated=False),
            block=target.user,
            wrong_account=transfer in AS_USER_HOME_TRANSFERS,
        )
        for target in as_user_targets(resolved)
    ]


def own_sign_in_refusal(resolved: ResolvedCell, user: str) -> "KnownRefusal | None":
    """What otto raises today for ``user=`` *user* over *resolved*'s transfer where it signs
    in for itself, each verb its own sentence (:data:`OWN_SIGN_IN_SENTENCE`); ``None``
    elsewhere."""
    transfer = resolved.cell.transfer
    if not signs_in_for_itself(transfer):
        return None

    def said(verb: str) -> Refusal:
        sentence = OWN_SIGN_IN_SENTENCE.format(verb=verb, transfer=transfer)
        return Refusal(NotImplementedError, user, (sentence,), whole=True)

    return KnownRefusal(OWN_SIGN_IN_USER_ISSUE, said(PUT), said(GET))


def leg_subjects(leg: ResolvedCell) -> "list[Subject]":
    """The subjects asked through *leg*, its login naming no user
    first (denied what :func:`broken_road` owns); on the proxied and own-credential legs,
    then each subject :func:`named_subjects` gives for the leg's own facts, under ``<leg>/``."""
    assert leg.login is not None
    own = Subject(
        login_prefix(leg),
        None,
        leg.login,
        broken_road(leg),
        None,
        diagnosis(leg.cell.transfer, elevated=False),
        readable=True,
        wrong_account=wrong_account_issue(leg) is not None,
    )
    if leg.leg not in (PROXIED, OWN_CREDENTIAL):
        return [own]
    named = [
        dataclasses.replace(
            subject,
            prefix=f"{leg.leg}/{subject.prefix}",
            defect=subject.defect or leg_defect(leg, subject),
        )
        for subject in named_subjects(leg)
    ]
    return [own, *named]


def leg_defect(leg: ResolvedCell, subject: Subject) -> "KnownRefusal | None":
    """What otto raises today for *subject* on *leg* where the declared chain is owed: a user
    reached by elevation, and root. ``None`` for a user with a credential of their own, and
    on a leg with no hops, whose login is no proxied one."""
    if not leg.hops or (not subject.elevated and subject.account != ROOT_LOGIN):
        return None
    assert leg.login is not None
    assert leg.setup_login is not None
    sudo = may_sudo(leg.login_sudo)
    sentence = LEG_DEFECT_SENTENCES[sudo].format(transfer=leg.cell.transfer, via=leg.setup_login)
    raises = StagingRefusedError if sudo else UnsupportedOnUserlandError
    refused = Refusal(raises, leg.login, (sentence,))
    return KnownRefusal(NAMED_USER_TRANSFER_ISSUE, refused, refused)


def other_account(resolved: ResolvedCell) -> str:
    """An account other than the login, which owns what the login is put onto: the second
    user, else root."""
    return resolved.switch_user or ROOT_LOGIN


def access_subject(resolved: ResolvedCell) -> Subject:
    """The access account naming no user, denied what another account owns."""
    assert resolved.login is not None
    route = diagnosis(resolved.cell.transfer, elevated=False)
    return Subject("login", None, resolved.login, other_account(resolved), None, route)


def part_names(resolved: ResolvedCell) -> "list[str]":
    """Every part the item asks on *resolved*: what :func:`subject_parts` gives each subject
    (:func:`asked_subjects`), and on a base cell the access account's two or four."""
    names = [name for subject in asked_subjects(resolved) for name in subject_parts(subject)]
    if is_leg(resolved):
        return names
    names += [f"login/{PUT}/keeps-owner", f"login/{PUT}/denied-file"]
    if login_asks_denials(resolved):
        names += [f"login/{PUT}/denied-dir", f"login/{GET}/denied"]
    return names


def login_asks_denials(resolved: ResolvedCell) -> bool:
    """Whether the access account is also asked ``login/put/denied-dir`` and
    ``login/get/denied``: where no named user is asked a denial over the carrier's own route
    and answers it (one with a known defect gives no answer), so a passing part still reads
    the route's denial of a directory and of a get (over ``ftp``, its ``553`` and ``550``)."""
    return not any(
        asks_denials(subject) and subject.defect is None and not subject.elevated
        for subject in subjects(resolved)
    )


def defect_parts(subject: Subject) -> "list[str]":
    """The parts of *subject* its :attr:`Subject.defect` fails: every one, but the login's
    answer after each refusal, which no transfer is seen to spoil."""
    return [name for name in subject_parts(subject) if not name.endswith(f"/{ANSWERS_CASE}")]


def subject_parts(subject: Subject) -> "list[str]":
    """The parts one subject is asked."""
    if subject.block is not None:
        owed = "several" if subject.refusal is None else "several/refused"
        return [f"{subject.prefix}/{PUT}/{owed}", f"{subject.prefix}/{GET}/{owed}"]
    if subject.refusal is not None:
        followed = isinstance(subject.refusal, ServerRefusal)
        cases = (REFUSED_CASE, ANSWERS_CASE) if followed else (REFUSED_CASE,)
        return [f"{subject.prefix}/{verb}/{case}" for verb in (PUT, GET) for case in cases]
    if subject.account == ROOT_LOGIN:
        return [f"{subject.prefix}/{PUT}/reached", f"{subject.prefix}/{GET}/reached"]
    readable = [f"{subject.prefix}/{GET}/readable"] if subject.readable else []
    return (
        [
            f"{subject.prefix}/{PUT}/{case}"
            for case in ("lands", "keeps-owner", "denied-file", "denied-dir")
        ]
        + [f"{subject.prefix}/{GET}/{case}" for case in ("fetched", "denied")]
        + readable
    )


def asks_denials(subject: Subject) -> bool:
    """Whether *subject* is asked what it is denied: not root, and not refused outright."""
    return subject.refusal is None and subject.account != ROOT_LOGIN


# --------------------------------------------------------------------------
# The evidence each case gathers, which the item and its control both judge
# --------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Landed:
    """A put that should land: its value, the token it carried, and what root reads there."""

    got: Got
    token: str
    state: "FileState | None"
    source: "Path | None" = None
    """The local source, where a refusal of the put is bounded (:func:`carrier_denied`)."""

    dest: "PurePath | None" = None
    """The remote path the put was asked to write, likewise."""


@dataclasses.dataclass(frozen=True)
class Fetched:
    """A get that should come back: its value, the local copy's path, and the token owed."""

    got: Got
    local: Path
    token: str
    source: "PurePath | None" = None
    """The remote source, where a refusal of the get is bounded (:func:`carrier_denied`)."""


@dataclasses.dataclass(frozen=True)
class Watched:
    """A put and its place as root read it before and after (:meth:`Asker.watched_put`)."""

    got: Got
    before: "PlaceState | None"
    after: "PlaceState | None"


@dataclasses.dataclass(frozen=True)
class DeniedPut:
    """A put that should be denied, and the same put once the place was opened up."""

    got: Got
    source: Path
    """The local source, the key the result's per-file entry is under."""

    dest: PurePath
    """The remote path the put was asked to write."""

    before: "PlaceState | None"
    after: "PlaceState | None"
    again: Got
    landed: "FileState | None"
    """What root reads where the repeat landed."""

    token: str
    owner: str
    """Whose the repeated file must be."""


@dataclasses.dataclass(frozen=True)
class DeniedGet:
    """A get that should be denied, and the same get once the file was opened up."""

    got: Got
    source: Path
    """The remote source, the key the result's per-file entry is under."""

    present: "FileState | None"
    """Root's read of the source before the call."""

    left: "list[str]"
    """The local directory's entries after the denied call."""

    again: Got
    local: Path
    token: str


@dataclasses.dataclass(frozen=True)
class Refused:
    """A put and a get that are refused: their values, the remote directory around them, and
    what was left locally."""

    put: Got
    get: Got
    source: Path
    """The local file put, the key the put's per-file entry is under."""

    remote: Path
    """The remote file got, in the directory put into, likewise."""

    before: "PlaceState | None"
    """That directory and everything in it as root read it before the put,"""

    between: "PlaceState | None"
    """after the put,"""

    after: "PlaceState | None"
    """and after the get."""

    left: "list[str]"
    """The local directory's entries after the get."""

    then: "dict[str, AfterRefusal]" = dataclasses.field(default_factory=dict)
    """What came straight after each verb, where the subject is asked it."""

    @property
    def landed(self) -> "list[str] | None":
        """What the put left beside what was there; ``None`` where the directory was gone."""
        if self.before is None or self.between is None:
            return None
        there = {name for name, _ in self.before.entries}
        return [name for name, _ in self.between.entries if name not in there]

    def file(self, verb: str) -> Path:
        """The file *verb* was asked to move."""
        return self.source if verb == PUT else self.remote

    def untouched(self, verb: str) -> bool:
        """Whether *verb* moved nothing: the remote directory is as it was, each file in it
        too, and a get left nothing locally."""
        if verb == PUT:
            return self.before is not None and self.between == self.before
        return self.between is not None and self.after == self.between and self.left == []


@dataclasses.dataclass(frozen=True)
class SeveralPut:
    """Several files put by one call into an empty directory of the subject's."""

    got: Got
    sent: "tuple[tuple[Path, str], ...]"
    """Each local source, the key of its entry in the result, and the token it carried."""

    place: Path
    """The remote directory."""

    after: "PlaceState | None"
    """The directory and everything in it as root read it after the call."""


@dataclasses.dataclass(frozen=True)
class SeveralGot:
    """Several files of the subject's got by one call into a fresh local directory."""

    got: Got
    held: "tuple[tuple[str, bytes | None], ...]"
    """The local directory's files after the call (:func:`local_files`)."""

    asked: "tuple[OwnedFile, ...]"
    """Each remote source as it was placed, its path the key of its entry in the result."""

    there: "dict[PurePath, FileState | None]"
    """What root reads at each of those paths after the call."""


# --------------------------------------------------------------------------
# The judges
# --------------------------------------------------------------------------


def whole_path(path: PurePath) -> str:
    """A regex matching *path* as a carrier prints it: whole, not the head of a longer one."""
    return rf"(?<![^\s'\"]){re.escape(str(path))}(?=[:'\"\s]|$)"


def denial_pattern(shape: "str | None", named: bool, path: PurePath) -> "str | None":
    """The regex a denial's message must match: its route's *shape* about *path*, else *path*
    whole where the route names it (*named*), else none."""
    if shape is not None:
        return shape_pattern(shape, path)
    return whole_path(path) if named else None


def judge_diagnosed(
    got: Got, key: Path, pattern: "str | None", permission: bool, label: str, what: str
) -> None:
    """*got*'s entry for *key* matches *pattern* where one is given, and says a permission
    refusal where *permission*."""
    assert diagnosed_as(got, key, pattern, permission), (
        f"{label}: {what} failed for another reason than a permission refusal: {transfer_text(got)}"
    )


def diagnosed_as(got: Got, key: PurePath, pattern: "str | None", permission: bool) -> bool:
    """Whether *got*'s entry for *key* matches *pattern* where one is given and says a
    permission refusal where *permission*: THE ONE READING of a denial's message."""
    return (pattern is None or entry_matches(got, key, pattern)) and (
        not permission or PERMISSION_REFUSAL in entry_said(got, key).lower()
    )


def fetched_exactly(denied: "DeniedGet") -> bool:
    """Whether a denied get's repeat, once the file was opened, came back byte for byte: a
    wrong-account ``get/denied`` counts toward its declaration only with the whole ask
    working, its unexpected success then a repeat that succeeds."""
    return succeeded(denied.again) and local_bytes(denied.local) == file_bytes(denied.token)


def carrier_denied(
    got: Got, diagnosed: Diagnosis, verb: str, key: PurePath, path: PurePath
) -> bool:
    """Whether *got* is a failed transfer whose entry for *key* is the route's own permission
    denial (*diagnosed*) of that file, *path* on the host: what bounds a wrong-account
    defect's refused ``lands`` and ``fetched``, and each file of a block's several, so
    another failure of theirs is not absorbed. The entry failed itself, and is its own
    source, then the route's :attr:`Diagnosis.reason` and nothing else, or its shape, so
    another file's denial and an error of the runner's own file system are not it."""
    if diagnosed.reason is not None:
        pattern = shape_pattern(rf"^{{source}}: {diagnosed.reason}\Z", path, key)
    elif verb == PUT and diagnosed.put_shape is not None:
        pattern = shape_pattern(rf"^{{source}}: {diagnosed.put_shape}", path, key)
    elif verb == PUT:
        pattern = denial_pattern(None, diagnosed.put_path, path)
    else:
        pattern = denial_pattern(diagnosed.get_shape, False, path)
    return (
        failed(got)
        and entry_failed(got, key)
        and diagnosed_as(got, key, pattern, diagnosed.permission)
    )


def judge_state(
    state: "FileState | None",
    owner: str,
    token: str,
    label: str,
    what: str,
    mode: "int | None" = None,
) -> None:
    """*state* is a file of *owner* holding exactly :func:`file_bytes` of *token*, with *mode*
    where one is given."""
    mode_said = "" if mode is None else f" with mode {mode:o}"
    assert holds_exactly(state, owner, token, mode), (
        f"{label}: {what}: expected a file of {owner!r}{mode_said} holding {file_bytes(token)!r}, "
        f"found {state if state is not None else 'nothing'}"
    )


def judge_landed(
    landed: Landed, owner: str, label: str, what: str, mode: "int | None" = None
) -> None:
    """The put answered success, and the file is *owner*'s holding exactly its token."""
    judge_transferred(landed.got, label, what)
    judge_state(landed.state, owner, landed.token, label, what, mode)


def judge_fetched(fetched: Fetched, label: str, what: str) -> None:
    """The get answered success, and the local copy is exactly its token's bytes."""
    judge_transferred(fetched.got, label, what)
    owed = file_bytes(fetched.token)
    seen = local_bytes(fetched.local)
    assert seen == owed, f"{label}: {what}: fetched {seen!r}, expected {owed!r}"


def judge_every_one(
    got: Got, keys: "list[Path]", wrong: "list[str]", extra: "list[str]", label: str, what: str
) -> None:
    """One call moved every file: it answered success, so did each of *keys*' own entries,
    with no entry beside them, none is *wrong*, and nothing is there beside them (*extra*).
    Everything amiss is named at once, so a call that moved some files right is told from one
    that moved none."""
    amiss = [] if succeeded(got) else [f"the call {not_transferred(got)}"]
    if not keyed_by(got, keys):
        amiss.append("its entries are not of exactly the files it was given")
    amiss += [
        f"{key} has no success of its own" for key in keys if not succeeded(entry_of(got, key))
    ]
    amiss += [*wrong, *(f"{name} is there, and was not sent" for name in extra)]
    assert not amiss, f"{label}: {what}: {'; '.join(amiss)}"


def judge_several_put(seen: SeveralPut, owner: str, label: str, what: str) -> None:
    """Every file of the call is there, *owner*'s, holding exactly its own token, and no other."""
    there = dict(seen.after.entries) if seen.after is not None else {}
    wrong = [
        f"{source.name} is {there.get(source.name) or 'not there'}, not {owner!r}'s with "
        f"{file_bytes(token)!r}"
        for source, token in seen.sent
        if not holds_exactly(there.get(source.name), owner, token)
    ]
    keys = [source for source, _ in seen.sent]
    extra = sorted(set(there) - {key.name for key in keys})
    judge_every_one(seen.got, keys, wrong, extra, label, what)


def judge_several_got(seen: SeveralGot, label: str, what: str) -> None:
    """Every file of the call came back with exactly its own token's bytes, and no other, and
    each is still on the host as it was placed."""
    held = dict(seen.held)
    wrong = [
        f"{file.path.name} came back {held.get(file.path.name)!r}, not {file_bytes(file.token)!r}"
        for file in seen.asked
        if held.get(file.path.name) != file_bytes(file.token)
    ]
    if not left_as_placed(seen.asked, seen.there):
        wrong.append(f"the host was left holding {seen.there}")
    keys = [file.path for file in seen.asked]
    extra = sorted(set(held) - {key.name for key in keys})
    judge_every_one(seen.got, keys, wrong, extra, label, what)


def judge_block_put(seen: SeveralPut, block: Subject, label: str, what: str) -> None:
    """What *block* owes a put of several: every file its user's, or, where it is refused,
    the refusal and an empty directory."""
    if block.refusal is None:
        judge_several_put(seen, block.account, label, f"put of several {what}")
        return
    landed = None if seen.after is None else [name for name, _ in seen.after.entries]
    judge_transfer_refused(PUT, seen.got, landed, block.refusal, label, f"of several {what}")


def judge_block_got(seen: SeveralGot, block: Subject, label: str, what: str) -> None:
    """The same for a get of several: every file's bytes, or the refusal, nothing written
    locally and the host as it was."""
    if block.refusal is None:
        judge_several_got(seen, label, f"get of several {what}")
        return
    left = [name for name, _ in seen.held]
    judge_transfer_refused(GET, seen.got, left, block.refusal, label, f"of several {what}")
    assert left_as_placed(seen.asked, seen.there), (
        f"{label}: the refused get of several {what} left the host holding {seen.there}"
    )


def errored(got: Got) -> bool:
    """Whether *got* is a result whose status is ``Error`` itself."""
    return isinstance(got, Result) and got.status == Status.Error


def entry_errored(got: Got, key: PurePath) -> bool:
    """Whether *got*'s per-file entry for *key* is an ``Error`` itself (:func:`errored`)."""
    return errored(entry_of(got, key))


def every_one_refused(got: Got, subject: Subject, verb: str, paths: "dict[Path, PurePath]") -> bool:
    """Whether the call answered an error and has an entry for each of *paths* and no other
    (:func:`keyed_by`), each an error too that is the route's own permission denial of its own
    file (:func:`carrier_denied`): ``Error`` and no other failure, as measured."""
    return (
        errored(got)
        and keyed_by(got, paths)
        and all(
            entry_errored(got, key) and carrier_denied(got, subject.diagnosis, verb, key, path)
            for key, path in paths.items()
        )
    )


def put_all_refused(seen: SeveralPut, subject: Subject) -> bool:
    """Whether a put of several has the known defect's measured shape: every file refused as
    the carrier refuses (:func:`every_one_refused`), and *subject*'s directory still as it
    was placed, empty."""
    paths = {source: seen.place / source.name for source, _ in seen.sent}
    untouched = PlaceState(subject.account, OWN_DIR_MODE, ())
    return every_one_refused(seen.got, subject, PUT, paths) and seen.after == untouched


def get_none_fetched(seen: SeveralGot, subject: Subject) -> bool:
    """The same for a get of several: every file refused, nothing written locally, and each
    still on the host as it was placed."""
    paths = {file.path: file.path for file in seen.asked}
    return (
        every_one_refused(seen.got, subject, GET, paths)
        and seen.held == ()
        and left_as_placed(seen.asked, seen.there)
    )


def judge_put_denied(denied: DeniedPut, diagnosed: Diagnosis, label: str, what: str) -> None:
    """The put failed for permission, changed nothing, and landed once the place was opened.

    A place that was not there is no denial; nor is a failure the repeat
    shares (a wrong path, a transport error, a failed staging step).
    """
    judge_failed(denied.got, label, what)
    pattern = denial_pattern(diagnosed.put_shape, diagnosed.put_path, denied.dest)
    if pattern is not None or diagnosed.permission:
        judge_diagnosed(denied.got, denied.source, pattern, diagnosed.permission, label, what)
    assert denied.before is not None, f"{label}: {what} failed at a place that was not there"
    assert denied.after == denied.before, (
        f"{label}: {what} failed and changed {denied.before!r} to {denied.after!r}"
    )
    again = Landed(denied.again, denied.token, denied.landed)
    judge_landed(again, denied.owner, label, f"{what}, repeated once opened up")


def judge_get_denied(denied: DeniedGet, diagnosed: Diagnosis, label: str, what: str) -> None:
    """The get failed for permission, its source was there for root, nothing was left
    locally, and it came back once the file was opened."""
    judge_failed(denied.got, label, what)
    pattern = denial_pattern(diagnosed.get_shape, False, denied.source)
    if pattern is not None or diagnosed.permission:
        judge_diagnosed(denied.got, denied.source, pattern, diagnosed.permission, label, what)
    assert denied.present is not None, f"{label}: {what} failed on a file that was not there"
    judge_nothing_left(denied.left, label, f"the refused {what}")
    again = Fetched(denied.again, denied.local, denied.token)
    judge_fetched(again, label, f"{what}, repeated once opened up")


def judge_put_refused(refused: Refused, refusal: Refusal, label: str, what: str) -> None:
    """The put was refused as *refusal* names, for its file, and changed nothing."""
    about = refusal.about(PUT, refused.source)
    judge_transfer_refused(PUT, refused.put, refused.landed, about, label, what)
    _judge_untouched(refused, PUT, label, what)


def judge_get_refused(refused: Refused, refusal: Refusal, label: str, what: str) -> None:
    """The get was refused as *refusal* names, for its file, nothing was written locally, and
    the host holds what it held."""
    about = refusal.about(GET, refused.remote)
    judge_transfer_refused(GET, refused.get, refused.left, about, label, what)
    _judge_untouched(refused, GET, label, what)


def _judge_untouched(refused: Refused, verb: str, label: str, what: str) -> None:
    assert refused.untouched(verb), (
        f"{label}: the refused {verb} {what} changed the host: {refused.before!r}, then "
        f"{refused.between!r} after the put and {refused.after!r} after the get"
    )


def refused_as_known(refused: Refused, subject: Subject, verb: str) -> bool:
    """Whether *verb* was refused as *subject*'s known defect refuses it: that error or answer,
    for the file asked, and nothing moved whatever it said (:meth:`Refused.untouched`). So a
    file placed or fetched beside the expected error is never absorbed."""
    if subject.defect is None:
        return False
    got = refused.put if verb == PUT else refused.get
    known = subject.defect.refusal(verb).about(verb, refused.file(verb))
    return known.matches(got) and refused.untouched(verb)


# --------------------------------------------------------------------------
# The calls
# --------------------------------------------------------------------------


async def transfer(
    host: BaseHost, verb: str, source: "Path | list[Path]", dest_dir: Path, subject: Subject
) -> Got:
    """One ``put`` or ``get`` of *source*, a file or several, into *dest_dir* as *subject*,
    inside its ``as_user()`` block where it has one (:func:`transfer_for`): its result, or the
    error it raised where that is of the class of its owed refusal, or is its known
    :attr:`Subject.defect` (otto refuses ``user=`` over a transfer that signs in for itself
    before a console's own refusal). Any other error is raised as itself."""
    try:
        return await transfer_for(
            host,
            verb,
            source,
            dest_dir,
            user=subject.user,
            block=subject.block,
            refusal=subject.refusal,
        )
    except Exception as error:
        if subject.defect is not None and subject.defect.refusal(verb).matches(error):
            return error
        raise


@dataclasses.dataclass(frozen=True)
class Denied:
    """What one subject is denied: a directory it may not write, a file in it it may not
    write, a file in it it may, and a file it may not read."""

    closed: OwnedDir
    kept: OwnedFile
    shared: OwnedFile
    withheld: OwnedFile


@contextlib.asynccontextmanager
async def denied_by(
    setup: BaseHost, resolved: ResolvedCell, scratch: Path, denier: str
) -> AsyncIterator[Denied]:
    """The files and directory a subject denied by *denier* is asked about, placed as root.
    One set per subject: each case opens what it was denied up."""
    async with (
        owned_dir(setup, resolved, scratch, owner=denier, mode=CLOSED_DIR_MODE) as closed,
        owned_file(setup, resolved, closed.path, owner=denier, mode=KEPT_MODE) as kept,
        owned_file(setup, resolved, closed.path, owner=denier, mode=SHARED_MODE) as shared,
        owned_file(setup, resolved, scratch, owner=denier) as withheld,
    ):
        yield Denied(closed, kept, shared, withheld)


class Asker:
    """One host's evidence, gathered through *host* and proved through *setup*: THE ONE
    SEQUENCE of each case, which the item judges as parts and the control offers wrong."""

    def __init__(
        self, host: BaseHost, resolved: ResolvedCell, setup: BaseHost, scratch: Path, work: Path
    ) -> None:
        self.host, self.resolved, self.setup = host, resolved, setup
        self.scratch, self.work = scratch, work
        self.label = cell_label(resolved)

    def source(self, name: str, token: str) -> Path:
        """A local file *name* holding :func:`file_bytes` of *token*, in a directory of its
        own."""
        return token_source(self.work, name, token)

    def dest(self) -> Path:
        """A fresh, empty local directory a get lands in."""
        return fresh_dir(self.work, fresh_token())

    async def put(self, subject: Subject, source: "Path | list[Path]", dest: Path) -> Got:
        """A put as *subject*; for one otto may refuse, watched (:meth:`watched_put`)."""
        if subject.defect is None and subject.refusal is None:
            return await transfer(self.host, PUT, source, dest, subject)
        return (await self.watched_put(subject, source, dest)).got

    async def watched_put(
        self, subject: Subject, source: "Path | list[Path]", dest: Path
    ) -> "Watched":
        """A put as *subject* with *dest* read as root before and after it: THE ONE PAIR of
        reads a put's place gets. A put otto refused (a known defect's, or a console's) must
        have changed nothing there; else the item fails as itself, outside every expected
        failure."""
        before = await place_state(self.setup, self.resolved, dest)
        got = await transfer(self.host, PUT, source, dest, subject)
        after = await place_state(self.setup, self.resolved, dest)
        if isinstance(got, BaseException):
            assert after == before, (
                f"{self.label}: {described(got)} refused a put as {subject.prefix} and changed "
                f"{dest} from {before!r} to {after!r}"
            )
        return Watched(got, before, after)

    async def get(self, subject: Subject, source: "Path | list[Path]", dest: Path) -> Got:
        """A get as *subject*. One otto refuses must have left *dest*, the local directory,
        as it was; else the item fails as itself."""
        before = local_entries(dest)
        got = await transfer(self.host, GET, source, dest, subject)
        if isinstance(got, BaseException):
            after = local_entries(dest)
            assert after == before, (
                f"{self.label}: {described(got)} refused a get as {subject.prefix} and left "
                f"{after} in {dest}"
            )
        return got

    async def landed(self, subject: Subject) -> Landed:
        """A fresh file put into a directory only *subject* may write."""
        token = fresh_token()
        async with owned_dir(
            self.setup, self.resolved, self.scratch, owner=subject.account, mode=OWN_DIR_MODE
        ) as own:
            source = self.source(f"{fresh_token()}.bin", token)
            got = await self.put(subject, source, own.path)
            state = await file_state(self.setup, self.resolved, own.path / source.name)
        return Landed(got, token, state, source, own.path / source.name)

    async def fetched(self, subject: Subject) -> Fetched:
        """A file only *subject* may read, got into a fresh local directory."""
        async with owned_file(
            self.setup, self.resolved, self.scratch, owner=subject.account
        ) as mine:
            dest = self.dest()
            got = await self.get(subject, mine.path, dest)
        return Fetched(got, dest / mine.path.name, mine.token, mine.path)

    async def readable(self, subject: Subject) -> Fetched:
        """A file of the account *subject* is denied by, which anyone may read, got into a
        fresh local directory."""
        async with owned_file(
            self.setup, self.resolved, self.scratch, owner=subject.denier, mode=READABLE
        ) as shared:
            dest = self.dest()
            got = await self.get(subject, shared.path, dest)
        return Fetched(got, dest / shared.path.name, shared.token)

    async def several_put(self, subject: Subject) -> SeveralPut:
        """:data:`SEVERAL` fresh files put by one call into a directory only the subject's
        account may write."""
        sent = []
        for _ in range(SEVERAL):
            token = fresh_token()
            sent.append((self.source(f"{fresh_token()}.bin", token), token))
        async with owned_dir(
            self.setup, self.resolved, self.scratch, owner=subject.account, mode=OWN_DIR_MODE
        ) as own:
            got = await self.put(subject, [source for source, _ in sent], own.path)
            after = await place_state(self.setup, self.resolved, own.path)
        return SeveralPut(got, tuple(sent), own.path, after)

    async def several_got(self, subject: Subject) -> SeveralGot:
        """:data:`SEVERAL` files only the subject's account may read, got by one call into a
        fresh local directory, then read as root while still placed. What became of them is
        the judge's, so their removal takes whatever is there."""
        async with contextlib.AsyncExitStack() as placed:
            mine = [
                await placed.enter_async_context(
                    owned_file(
                        self.setup,
                        self.resolved,
                        self.scratch,
                        owner=subject.account,
                        removes_anything=True,
                    )
                )
                for _ in range(SEVERAL)
            ]
            dest = self.dest()
            got = await self.get(subject, [file.path for file in mine], dest)
            there = {
                file.path: await file_state(self.setup, self.resolved, file.path) for file in mine
            }
        return SeveralGot(got, local_files(dest), tuple(mine), there)

    async def onto(self, subject: Subject, file: OwnedFile) -> Landed:
        """A fresh token put onto *file*'s name, as *subject*."""
        token = fresh_token()
        got = await self.put(subject, self.source(file.path.name, token), file.path.parent)
        return Landed(got, token, await file_state(self.setup, self.resolved, file.path))

    async def put_denied_file(self, subject: Subject, kept: OwnedFile) -> DeniedPut:
        """A put onto *kept*, which *subject* may not write; then again once it is 666."""
        place, token = kept.path.parent, fresh_token()
        source = self.source(kept.path.name, token)
        watched = await self.watched_put(subject, source, place)
        got, before, after = watched.got, watched.before, watched.after
        dest = kept.path
        if not refused_unchanged(got, before, after):
            return DeniedPut(got, source, dest, before, after, got, None, token, kept.owner)
        await opened_up(self.setup, self.resolved, kept, SHARED_MODE)
        again = await self.put(subject, source, place)
        landed = await file_state(self.setup, self.resolved, dest)
        return DeniedPut(got, source, dest, before, after, again, landed, token, kept.owner)

    async def put_denied_dir(self, subject: Subject, closed: OwnedDir) -> DeniedPut:
        """A put into *closed*, which *subject* may not write; then again once it is 777."""
        token = fresh_token()
        source = self.source(f"{fresh_token()}.bin", token)
        watched = await self.watched_put(subject, source, closed.path)
        got, before, after = watched.got, watched.before, watched.after
        dest, owner = closed.path / source.name, subject.account
        if not refused_unchanged(got, before, after):
            return DeniedPut(got, source, dest, before, after, got, None, token, owner)
        await opened_up(self.setup, self.resolved, closed, OPEN_DIR_MODE)
        again = await self.put(subject, source, closed.path)
        landed = await file_state(self.setup, self.resolved, dest)
        return DeniedPut(got, source, dest, before, after, again, landed, token, owner)

    async def get_denied(self, subject: Subject, withheld: OwnedFile) -> DeniedGet:
        """A get of *withheld*, which *subject* may not read; then again once it is 644, into
        a fresh destination, so a repeat that succeeds without writing cannot pass off a
        file the first get left."""
        present = await file_state(self.setup, self.resolved, withheld.path)
        dest = self.dest()
        got = await self.get(subject, withheld.path, dest)
        left = local_entries(dest)
        await opened_up(self.setup, self.resolved, withheld, READABLE)
        fresh = self.dest()
        again = await self.get(subject, withheld.path, fresh)
        local = fresh / withheld.path.name
        return DeniedGet(got, withheld.path, present, left, again, local, withheld.token)

    async def refused(self, subject: Subject) -> Refused:
        """A put and a get as a subject that is refused, of and into a disposable directory,
        read as root before, between and after them. As a login the server refuses, each verb
        is followed at once by a call naming no user
        (:func:`~tests.conformance._identity.after_refusal`), before anything else could give
        the host's session back to its login."""
        then: "dict[str, AfterRefusal]" = {}

        async def ask_verb(verb: str, source: Path, dest: Path) -> Got:
            async def call() -> Got:
                return await transfer(self.host, verb, source, dest, subject)

            if not isinstance(subject.refusal, ServerRefusal):
                return await call()
            then[verb] = await after_refusal(self.host, self.resolved, call)
            stop_unrecovered(self.host, then[verb], self.label, f"a {verb} as {subject.prefix}")
            return then[verb].got

        async with (
            owned_dir(
                self.setup, self.resolved, self.scratch, owner=subject.account, mode=OWN_DIR_MODE
            ) as box,
            owned_file(self.setup, self.resolved, box.path, owner=subject.account) as mine,
        ):
            source, dest = self.source(f"{fresh_token()}.bin", "x"), self.dest()
            before = await place_state(self.setup, self.resolved, box.path)
            put = await ask_verb(PUT, source, box.path)
            between = await place_state(self.setup, self.resolved, box.path)
            get = await ask_verb(GET, mine.path, dest)
            after = await place_state(self.setup, self.resolved, box.path)
        return Refused(
            put, get, source, mine.path, before, between, after, local_entries(dest), then
        )


# --------------------------------------------------------------------------
# The item
# --------------------------------------------------------------------------


async def ask(asker: Asker, subject: Subject, part: "Callable[..., Any]") -> None:
    """Every part of *subject*.

    A subject with a known :attr:`Subject.defect` fails a part under its own name only with
    that refusal, matched by class and sentence, from every call the part makes (a denied
    case's repeat once opened up included); any other failure of the part is recorded under
    another name, outside every expected failure, and a success is judged as any."""
    label, what = asker.label, f"as {subject.prefix}"

    def owned(name: str, verb: str, *gots: Got, denied: bool = True) -> Any:
        if subject.defect is not None:
            known = all(subject.defect.refusal(verb).matches(got) for got in gots)
        else:
            known = denied or not subject.wrong_account
        return part(name, known)

    if subject.block is not None:
        put_part, get_part = subject_parts(subject)
        put = await asker.several_put(subject)
        with owned(put_part, PUT, put.got, denied=put_all_refused(put, subject)):
            judge_block_put(put, subject, label, what)
        got = await asker.several_got(subject)
        with owned(get_part, GET, got.got, denied=get_none_fetched(got, subject)):
            judge_block_got(got, subject, label, what)
        return
    if subject.refusal is not None:
        refused = await asker.refused(subject)
        for verb, judge in ((PUT, judge_put_refused), (GET, judge_get_refused)):
            known = subject.defect is None or refused_as_known(refused, subject, verb)
            with part(f"{subject.prefix}/{verb}/{REFUSED_CASE}", known):
                judge(refused, subject.refusal, label, what)
            if verb in refused.then:
                with part(f"{subject.prefix}/{verb}/{ANSWERS_CASE}"):
                    judge_login_after(refused.then[verb], asker.resolved, label, f"a {verb} {what}")
        return
    put_case, get_case = (
        ("reached", "reached") if subject.account == ROOT_LOGIN else ("lands", "fetched")
    )
    route = subject.diagnosis
    landed = await asker.landed(subject)
    assert landed.source is not None
    assert landed.dest is not None
    refused_put = carrier_denied(landed.got, route, PUT, landed.source, landed.dest)
    with owned(f"{subject.prefix}/{PUT}/{put_case}", PUT, landed.got, denied=refused_put):
        judge_landed(landed, subject.account, label, f"put {what}")
    fetched = await asker.fetched(subject)
    assert fetched.source is not None
    refused_get = (
        carrier_denied(fetched.got, route, GET, fetched.source, fetched.source)
        and local_entries(fetched.local.parent) == []
    )
    with owned(f"{subject.prefix}/{GET}/{get_case}", GET, fetched.got, denied=refused_get):
        judge_fetched(fetched, label, f"get {what}")
    if subject.readable:
        shared = await asker.readable(subject)
        with owned(f"{subject.prefix}/{GET}/readable", GET, shared.got):
            judge_fetched(shared, label, f"get of a 644 file {what}")
    if not asks_denials(subject):
        return
    async with denied_by(asker.setup, asker.resolved, asker.scratch, subject.denier) as given:
        kept = await asker.onto(subject, given.shared)
        with owned(f"{subject.prefix}/{PUT}/keeps-owner", PUT, kept.got):
            judge_landed(kept, subject.denier, label, f"put onto a 666 file {what}", SHARED_MODE)
        denied_file = await asker.put_denied_file(subject, given.kept)
        with owned(
            f"{subject.prefix}/{PUT}/denied-file",
            PUT,
            denied_file.got,
            denied_file.again,
            denied=succeeded(denied_file.got),
        ):
            judge_put_denied(denied_file, route, label, f"put onto a 644 file {what}")
        denied_dir = await asker.put_denied_dir(subject, given.closed)
        with owned(
            f"{subject.prefix}/{PUT}/denied-dir",
            PUT,
            denied_dir.got,
            denied_dir.again,
            denied=succeeded(denied_dir.got),
        ):
            judge_put_denied(denied_dir, route, label, f"put into a 755 dir {what}")
        denied_get = await asker.get_denied(subject, given.withheld)
        with owned(
            f"{subject.prefix}/{GET}/denied",
            GET,
            denied_get.got,
            denied_get.again,
            denied=succeeded(denied_get.got) and fetched_exactly(denied_get),
        ):
            judge_get_denied(denied_get, route, label, f"get {what}")


@contextlib.asynccontextmanager
async def access_places(
    asker: Asker, subject: Subject
) -> AsyncIterator["tuple[OwnedFile, OwnedFile]"]:
    """The access account's two files, another account's 666 and 644 ones, in a directory
    only the login may write: THE ONE PLACEMENT the item and its control ask them in."""
    setup, resolved = asker.setup, asker.resolved
    login, other = subject.account, subject.denier
    async with (
        owned_dir(setup, resolved, asker.scratch, owner=login, mode=OWN_DIR_MODE) as own,
        owned_file(setup, resolved, own.path, owner=other, mode=SHARED_MODE) as shared,
        owned_file(setup, resolved, own.path, owner=other, mode=KEPT_MODE) as kept,
    ):
        yield shared, kept


@contextlib.asynccontextmanager
async def login_denials(asker: Asker, subject: Subject) -> AsyncIterator["LoginDenied"]:
    """Another account's 755 directory and 600 file, the access account's denied directory
    and denied get: THE ONE PLACEMENT the item and its control ask them in."""
    setup, resolved, other = asker.setup, asker.resolved, subject.denier
    async with (
        owned_dir(setup, resolved, asker.scratch, owner=other, mode=CLOSED_DIR_MODE) as closed,
        owned_file(setup, resolved, asker.scratch, owner=other) as withheld,
    ):
        yield LoginDenied(closed, withheld)


@dataclasses.dataclass(frozen=True)
class LoginDenied:
    """What the access account is denied where :func:`login_asks_denials`."""

    closed: OwnedDir
    withheld: OwnedFile


async def ask_access_account(asker: Asker, part: "Callable[[str], Any]") -> None:
    """``login/put/keeps-owner`` and ``login/put/denied-file``, in the login's directory;
    and where :func:`login_asks_denials`, ``login/put/denied-dir`` and ``login/get/denied``,
    in another account's 755 directory and of its 600 file."""
    subject = access_subject(asker.resolved)
    other, label = subject.denier, asker.label
    async with access_places(asker, subject) as (shared, kept):
        landed = await asker.onto(subject, shared)
        with part(f"login/{PUT}/keeps-owner"):
            judge_landed(
                landed, other, label, f"the login's put onto {other}'s 666 file", SHARED_MODE
            )
        denied = await asker.put_denied_file(subject, kept)
        with part(f"login/{PUT}/denied-file"):
            judge_put_denied(
                denied, subject.diagnosis, label, f"the login's put onto {other}'s 644 file"
            )
    if not login_asks_denials(asker.resolved):
        return
    async with login_denials(asker, subject) as given:
        denied_dir = await asker.put_denied_dir(subject, given.closed)
        with part(f"login/{PUT}/denied-dir"):
            judge_put_denied(
                denied_dir, subject.diagnosis, label, f"the login's put into {other}'s 755 dir"
            )
        denied_get = await asker.get_denied(subject, given.withheld)
        with part(f"login/{GET}/denied"):
            judge_get_denied(
                denied_get, subject.diagnosis, label, f"the login's get of {other}'s 600 file"
            )


@pytest.mark.legs("proxied", "chained", "own-credential")
@pytest.mark.observable(
    "over `{cell.transfer}`, for each user the cell reaches by name and for root where the "
    "login may elevate: put(user=) lands a file owned by that user, byte for byte, in a "
    "directory only they may write; a put by a user other than root onto a file another "
    "account owns and the user may write keeps its owner and mode; a put into a directory "
    "or onto a file the user may not write fails for permission, changes nothing, and "
    "lands once the place is opened up; "
    "get(user=) fetches a file only that user may read, byte for byte, and is refused a file "
    "another account owns, writing nothing locally, until it is opened up. Root reaches a "
    "directory and a file only root may. A user declared as a login the server "
    "refuses is denied by name, nothing is moved, and the command after each answers the "
    "login. The login's own put onto another account's file keeps its owner where the login "
    "may write it and fails where it may not, and where no user named is asked a denial "
    "over the carrier's own "
    "route, the login's put into "
    "another account's directory and get of its file fail for permission; on each leg, "
    "a put and a get naming no user are the leg's login's, also where the transfer signs in "
    "with a credential of another account, and on the proxied and own-credential legs each "
    "user named is that user; and inside as_user(), for each user with a login of their own, "
    "every file of a put of several is that user's and every file of a get of several "
    "comes back, byte for byte"
)
async def test_a_transfer_runs_as_the_user_it_names(
    resolved_cell: ResolvedCell, remote_scratch: Path, transfer_work: Path
) -> None:
    """Each subject's put and get, and only theirs; a part each."""
    resolved = resolved_cell
    parts = Parts(cell_label(resolved))
    async with asking(resolved, remote_scratch, transfer_work) as asker:
        for subject in asked_subjects(resolved):
            await ask(asker, subject, parts.bounded)
        if not is_leg(resolved):
            await ask_access_account(asker, parts.bounded)
    # Judged as a set: the order follows the files placed, the table the subjects.
    assert sorted(parts.asked) == sorted(part_names(resolved)), (
        f"{cell_label(resolved)}: asked {parts.asked}"
    )
    parts.finish()


@contextlib.asynccontextmanager
async def asking(resolved: ResolvedCell, scratch: Path, work: Path) -> AsyncIterator[Asker]:
    """*resolved*'s host and its setup road, open, every account asked proved to be there: a
    leg's as :func:`~tests.conformance._identity.opened_leg` opens it."""
    if is_leg(resolved):
        async with opened_leg(resolved) as (host, setup):
            yield Asker(host, resolved, setup, scratch, work)
        return
    async with (
        closed_beside(resolved.open_host(), cell_label(resolved)) as host,
        setup_host(host, resolved) as setup,
    ):
        await prove_accounts(setup, resolved)
        yield Asker(host, resolved, setup, scratch, work)


# ==========================================================================
# POSITIVE CONTROL -- proof that this observable CAN GO RED on this cell
# ==========================================================================


def control_subjects(asked: "list[Subject]") -> "list[Subject]":
    """One of *asked* of each kind that answers for itself today: root, a user otto signs in
    as, a user reached by elevation (two routes with their own denial messages). A subject with
    a known :attr:`Subject.defect` gives no honest answer to
    judge, so it is not one of them, and what bounds the defect is offered made values
    (:func:`_defect_offers`); nor is a login the server refuses, whose
    judge is offered made values (:func:`~tests.conformance._identity.wrong_server_refusals`);
    nor the login's own and a block, which have controls of their own."""
    kinds: "dict[str, Subject]" = {}
    for subject in asked:
        if subject.defect is not None or subject.refusal is not None or subject.user is None:
            continue
        if subject.account == ROOT_LOGIN:
            kind = "root"
        else:
            kind = "elevated" if subject.elevated else "signed-in"
        kinds.setdefault(kind, subject)
    return list(kinds.values())


@pytest.mark.legs("proxied", "chained", "own-credential")
@pytest.mark.positive_control("identity-transfer")
async def test_control_a_wrong_owner_wrong_bytes_or_a_false_denial_is_refused(
    resolved_cell: ResolvedCell, remote_scratch: Path, transfer_work: Path
) -> None:
    """Each judge the item uses passes the cell's own answer and refuses a wrong one, for one
    subject of each kind the item asks (:func:`control_subjects`), on the item's own login.

    A subject that lands and fetches: the judges pass it, and refuse the file
    offered with another owner, with one byte changed, and a fetch offered as
    another token. A subject asked denials: the denial judges pass its denied
    put and get, and refuse a put into a directory that was never there and a
    get of a file that was never there (a denial that is really a missing
    file), a refused get that left a file locally, a successful get and a
    landed put offered as denials, a failed put that left an entry, a failure
    whose repeat also failed (a wrong path, a transport error), and, where the
    carrier diagnoses a denial, the diagnostic naming another path and a
    transport error's words; a 666 file that came back 644 fails keeps-owner.
    Several files in one call: the judges
    and the bound of the known defect are offered values made from the login's own calls
    (:func:`_control_several`). A leg's login naming no user is asked as any subject; where the
    filed defect moves its files as another account, that account's are the honest answer, and
    the same evidence offered as the leg's login's is refused (:func:`_control_leg_login`). No
    product is patched.
    """
    resolved = resolved_cell
    label, asked = cell_label(resolved), asked_subjects(resolved)
    wrong: "dict[str, Callable[[], None]]" = {}
    for subject in asked:
        if isinstance(subject.refusal, ServerRefusal):
            wrong |= _refused_login_offers(resolved, subject)
        elif subject.defect is not None:
            wrong |= _defect_offers(subject, label)
    async with asking(resolved, remote_scratch, transfer_work) as asker:
        for subject in control_subjects(asked):
            wrong |= await _control_lands(asker, subject)
            if asks_denials(subject):
                wrong |= await _control_denials(asker, subject)
        if is_leg(resolved):
            wrong |= await _control_leg_login(asker, asked[0])
        else:
            login = access_subject(resolved)
            wrong |= await _control_access(asker, login)
            if login_asks_denials(resolved):
                wrong |= await _control_login_denials(asker, login)
        for block in [subject for subject in asked if subject.block is not None][:1]:
            wrong |= await _control_several(asker, block)
    passed = await passing_directions(wrong)
    assert not passed, f"{label}: the judges passed {passed}"


def _defect_offers(subject: Subject, label: str) -> "dict[str, Callable[[], None]]":
    """What bounds *subject*'s filed defect, on made values: the refusal it raises for each verb
    is taken here; a success, that refusal of another account, and the same words in another
    class of error are returned."""
    defect = subject.defect
    assert defect is not None

    def bounded(verb: str, got: Got) -> None:
        assert defect.refusal(verb).matches(got), (
            f"{label}: a {verb} as {subject.prefix} is not the known defect: {got!r}"
        )

    offers: "dict[str, Callable[[], None]]" = {}
    for verb in (PUT, GET):
        known = defect.refusal(verb)
        said = known.spoken("h")
        bounded(verb, known.raises(said))
        wrong = {
            "a success": Result(status=Status.Success),
            "its words in another error": RuntimeError(said),
            "another refusal in its error": known.raises("h: refused for another reason"),
        }
        offers |= {
            f"{name}, taken for the known defect of a {verb} as {subject.prefix}": (
                lambda verb=verb, got=got: bounded(verb, got)
            )
            for name, got in wrong.items()
        }
    return offers


async def _control_leg_login(asker: Asker, own: Subject) -> "dict[str, Callable[[], None]]":
    """The judges of *own*, a leg's login naming no user, on the leg's own transfers.

    Where they are the login's, *own* is asked as any subject. Where the filed defect makes them
    another account's (:attr:`Subject.denier`), *own* with the two accounts exchanged is what
    they answer honestly; its landed file is refused as the login's, and what bounds the defect
    takes the carrier's denials of *own*'s own put and get, and refuses each once its words are
    another failure's or its file was moved.
    """
    label = asker.label
    who = own
    if own.wrong_account:
        who = dataclasses.replace(
            own, prefix=f"{own.prefix} as {own.denier}", account=own.denier, denier=own.account
        )
    wrong = await _control_lands(asker, who) | await _control_denials(asker, who)
    readable = await asker.readable(own)
    judge_fetched(readable, label, "the leg's honest get of a 644 file")
    another = dataclasses.replace(readable, token=fresh_token())
    wrong[f"{own.prefix}'s get of a 644 file, offered as other bytes"] = lambda: judge_fetched(
        another, label, "c"
    )
    return wrong | await _wrong_account_bounds(asker, own) if own.wrong_account else wrong


async def _wrong_account_bounds(asker: Asker, own: Subject) -> "dict[str, Callable[[], None]]":
    """What bounds a leg's wrong-account defect (:func:`_control_leg_login`)."""
    label, route = asker.label, own.diagnosis
    landed, fetched = await asker.landed(own), await asker.fetched(own)
    assert landed.source is not None
    assert landed.dest is not None
    assert fetched.source is not None
    places = {
        PUT: (landed.got, landed.source, landed.dest),
        GET: (fetched.got, fetched.source, fetched.source),
    }

    def bounded(verb: str, got: Got) -> None:
        _, key, path = places[verb]
        assert carrier_denied(got, route, verb, key, path), (
            f"{label}: a {verb} as {own.prefix} is not the known break: {transfer_text(got)}"
        )

    offers: "dict[str, Callable[[], None]]" = {}
    for verb, (got, key, _) in places.items():
        bounded(verb, got)
        wrong = {
            "lost": _entry_changed(got, key, msg=f"{key}: Connection lost"),
            "answered as moved": _entry_changed(got, key, status=Status.Success),
            "refused in a call answered as moved": _answered(got, Status.Success),
        }
        offers |= {
            f"{own.prefix}'s {verb} {name}, taken for the known break": (
                lambda verb=verb, one=one: bounded(verb, one)
            )
            for name, one in wrong.items()
        }
    return offers


async def control_console_refusals(
    asker: Asker, asked: "list[Subject]"
) -> "dict[str, Callable[[], None]]":
    """The judges of what a console refuses, on its own refusal of the first user named and the
    first block of *asked*, and what bounds each filed defect."""
    wrong: "dict[str, Callable[[], None]]" = {}
    for subject in asked:
        if subject.defect is not None:
            wrong |= _defect_offers(subject, asker.label)
    named = [one for one in asked if one.block is None and one.defect is None]
    for subject in named[:1]:
        wrong |= await _control_refused(asker, subject)
    for block in [one for one in asked if one.block is not None][:1]:
        wrong |= await _control_several(asker, block)
    return wrong


async def _control_refused(asker: Asker, subject: Subject) -> "dict[str, Callable[[], None]]":
    label, refusal = asker.label, subject.refusal
    assert refusal is not None
    refused = await asker.refused(subject)
    judge_put_refused(refused, refusal, label, "the honest refusal")
    judge_get_refused(refused, refusal, label, "the honest refusal")
    success = dataclasses.replace(refused, put=Result(status=Status.Success))
    error = refused.put
    assert isinstance(error, BaseException)
    other = dataclasses.replace(
        refused, put=type(error)(naming_another(str(error), refusal.account))
    )
    got_ok = dataclasses.replace(refused, get=Result(status=Status.Success))
    got_error = refused.get
    assert isinstance(got_error, BaseException)
    got_other = dataclasses.replace(
        refused, get=type(got_error)(naming_another(str(got_error), refusal.account))
    )
    landed = dataclasses.replace(refused, between=_grown(refused.between))
    assert refused.between is not None
    changed = dataclasses.replace(
        refused, between=dataclasses.replace(refused.between, mode=OPEN_DIR_MODE)
    )
    left = dataclasses.replace(refused, left=["x"])
    return {
        f"a success offered as the refusal of {subject.prefix}": lambda: judge_put_refused(
            success, refusal, label, "c"
        ),
        f"a get success offered as the refusal of {subject.prefix}": lambda: judge_get_refused(
            got_ok, refusal, label, "c"
        ),
        f"the refused put of {subject.prefix} that left a file": lambda: judge_put_refused(
            landed, refusal, label, "c"
        ),
        f"the refused get of {subject.prefix} that left a file": lambda: judge_get_refused(
            left, refusal, label, "c"
        ),
        f"the refused put of {subject.prefix} that changed the place": lambda: judge_put_refused(
            changed, refusal, label, "c"
        ),
        f"the refused get of {subject.prefix} that changed the place": lambda: judge_get_refused(
            changed, refusal, label, "c"
        ),
        f"the refusal of {subject.prefix} naming another account": lambda: judge_put_refused(
            other, refusal, label, "c"
        ),
        f"the get refusal of {subject.prefix} naming another account": lambda: judge_get_refused(
            got_other, refusal, label, "c"
        ),
    }


def _grown(state: "PlaceState | None", name: str = "stray") -> PlaceState:
    """*state* with one more entry, *name*."""
    assert state is not None
    return dataclasses.replace(state, entries=(*state.entries, (name, None)))


def _saying_more(got: Got) -> Got:
    """*got*, a refusal raised or answered for one file, that goes on to report a failed cleanup."""
    more = "; and closing the session failed"
    if isinstance(got, BaseException):
        return type(got)(f"{got}{more}")
    ((file, entry),) = got.value.items()
    return failed_result(file, f"{entry.msg}{more}")


def _next_call_offers(resolved: ResolvedCell, user: str) -> "dict[str, Callable[[], None]]":
    """The judge of the call after one refused to *user*
    (:func:`~tests.conformance._identity.judge_login_after`) on made values: the login's answer
    passes here, and a timeout and *user*'s own answer are returned."""
    label, whoami = cell_label(resolved), whoami_command(resolved)

    def judged(after: CommandResult) -> None:
        judge_login_after(AfterRefusal(None, after, None), resolved, label, "the refused call")

    def answered(who: str) -> CommandResult:
        return CommandResult(status=Status.Success, output=who, command=whoami, retcode=0)

    judged(answered(resolved.login or ""))
    return {
        f"a next call that timed out, after a call as {user}": lambda: judged(
            timed_out_follow_up(whoami)
        ),
        f"a next call answered as them, after a call as {user}": lambda: judged(answered(user)),
    }


def _refused_login_offers(
    resolved: ResolvedCell, subject: Subject
) -> "dict[str, Callable[[], None]]":
    """The judge of *subject*'s denial, a declared login the server refuses, on made values
    (:func:`~tests.conformance._identity.wrong_server_refusals`), and that of the next call
    (:func:`_next_call_offers`); and where a known defect
    answers in its place, that bound (:func:`refused_as_known`): the defect with nothing moved
    passes, and is refused beside a file placed, one changed, or one fetched."""
    assert isinstance(subject.refusal, ServerRefusal)
    label = cell_label(resolved)
    wrong = _next_call_offers(resolved, subject.account) | {
        f"{verb}: {name}": offer
        for verb in (PUT, GET)
        for name, offer in wrong_server_refusals(
            subject.refusal.about(verb, Path("asked")), label
        ).items()
    }
    if subject.defect is None:
        return wrong
    source, remote = Path("sent"), Path("/there/kept")
    state = FileState(owner=subject.account, mode=KEPT_MODE, size=2, content="x")
    held = PlaceState(subject.account, OWN_DIR_MODE, ((remote.name, state),))
    put, get = (
        failed_result(file, f"{file}: {one.spoken('h')}")
        if isinstance(one, SwitchAnswered)
        else one.raises(one.spoken("h"))
        for file, one in ((source, subject.defect.put), (remote, subject.defect.get))
    )
    known = Refused(put, get, source, remote, held, held, held, [])

    def bounded(refused: Refused, verb: str) -> None:
        assert refused_as_known(refused, subject, verb), f"{label}: a {verb} not the known defect"

    bounded(known, PUT)
    bounded(known, GET)
    changed = dataclasses.replace(held, entries=((remote.name, _other_bytes(state)),))
    offers = {
        "a put beside a file it placed": (PUT, {"between": _grown(held, source.name)}),
        "a put beside a file it changed": (PUT, {"between": changed}),
        "a get beside a file it fetched": (GET, {"left": [remote.name]}),
        "a get beside a file it took away": (GET, {"after": dataclasses.replace(held, entries=())}),
        "a put that says more after it": (PUT, {"put": _saying_more(put)}),
        "a get that says more after it": (GET, {"get": _saying_more(get)}),
        "a get answered for the put's file": (GET, {"get": failed_result(source, f"{source}: x")}),
    }
    return wrong | {
        f"{name}, taken for the known defect of {subject.prefix}": lambda verb=verb, seen=seen: (
            bounded(dataclasses.replace(known, **seen), verb)
        )
        for name, (verb, seen) in offers.items()
    }


async def _control_lands(asker: Asker, subject: Subject) -> "dict[str, Callable[[], None]]":
    label = asker.label
    landed = await asker.landed(subject)
    judge_landed(landed, subject.account, label, "the honest put")
    fetched = await asker.fetched(subject)
    judge_fetched(fetched, label, "the honest get")
    state = landed.state
    assert state is not None
    other_owner = dataclasses.replace(
        landed, state=dataclasses.replace(state, owner=subject.denier)
    )
    changed = dataclasses.replace(landed, state=_other_bytes(state))
    another = dataclasses.replace(fetched, token=fresh_token())
    p = subject.prefix
    return {
        f"{p}'s landed file with another owner": lambda: judge_landed(
            other_owner, subject.account, label, "c"
        ),
        f"{p}'s landed file with one byte changed": lambda: judge_landed(
            changed, subject.account, label, "c"
        ),
        f"{p}'s fetched file offered as another": lambda: judge_fetched(another, label, "c"),
    }


def _other_bytes(state: FileState) -> FileState:
    """*state* with its content's first byte changed (:func:`first_byte_changed`)."""
    content = first_byte_changed(state.content.encode()).decode()
    return dataclasses.replace(state, content=content)


def _changed(files: "tuple[Any, ...]", value: Any) -> "tuple[Any, ...]":
    """*files*, ``(name, value)`` pairs, with the last one's value replaced by *value*: a judge
    that reads the first alone takes it."""
    return (*files[:-1], (files[-1][0], value))


def _entry_changed(got: Got, key: Path, **changed: Any) -> Result:
    """*got* with *key*'s own entry *changed*, and nothing else."""
    assert isinstance(got, Result)
    entry = entry_of(got, key)
    assert entry is not None
    return dataclasses.replace(got, value={**got.value, key: dataclasses.replace(entry, **changed)})


def _answered(got: Got, status: Status) -> Result:
    """*got* with the call's own status *status*, and its entries as they were."""
    assert isinstance(got, Result)
    return dataclasses.replace(got, status=status)


def _wrong_answers(got: Got, last: Path) -> "dict[str, Result]":
    """*got*, the answer of a call that moved every file, wrong in one thing alone: *last*'s own
    entry a failure though the call is a success, the call a failure though each entry is a
    success, *last*'s entry missing, and an entry for a file it was not given."""
    assert isinstance(got, Result)
    entries = dict(got.value)
    others = {key: value for key, value in entries.items() if key != last}
    stranger = {last.with_name("unasked.bin"): entries[last]}
    return {
        "its last file's own entry a failure": _entry_changed(got, last, status=Status.Failed),
        "the call answered as failed": _answered(got, Status.Failed),
        "no entry for its last file": dataclasses.replace(got, value=others),
        "an entry for another file": dataclasses.replace(got, value=entries | stranger),
    }


async def _control_several(asker: Asker, block: Subject) -> "dict[str, Callable[[], None]]":
    """The judges of several files in one call, and the known defect's bounds.

    A call in *block* may be the defect itself, so what is offered is made from the login's
    calls, naming no user, in no block. Its files in its own directory are judged honest,
    then offered as *block*'s user's: all of them theirs passes, and one left the login's,
    one with other bytes and one missing are refused. Its files refused by *block*'s
    user's directory, and *block*'s user's files refused to it, are what the defect does,
    in this carrier's own words: the bounds take them, and refuse them with one file there
    though every entry is still the denial, with one entry a success though nothing is
    there, and with one failing another way. Where *block* owes a refusal instead, the
    login's calls are what it must not be (:func:`_block_refusal_offers`).
    """
    label = asker.label
    login = access_subject(asker.resolved)
    put, got = await asker.several_put(login), await asker.several_got(login)
    judge_several_put(put, login.account, label, "the login's honest put of several")
    judge_several_got(got, label, "the login's honest get of several")
    offers = _block_offers if block.refusal is None else _block_refusal_offers
    wrong = offers(put, got, block, label)
    if block.wrong_account:
        wrong |= await _control_several_bounds(asker, block)
    return wrong


def _one_gone(got: SeveralGot) -> SeveralGot:
    """*got* with its last file no longer on the host."""
    return dataclasses.replace(got, there={**got.there, got.asked[-1].path: None})


def _block_refusal_offers(
    put: SeveralPut, got: SeveralGot, block: Subject, label: str
) -> "dict[str, Callable[[], None]]":
    """*put* and *got*, which moved every file, offered where *block* owes a refusal: the
    success with nothing there, the refusal of another account, and the refusal with the
    files there, or with one got gone from the host."""
    p, refusal = block.prefix, block.refusal
    assert refusal is not None
    assert put.after is not None
    refused = refusal.raises(refusal.spoken("host"))
    another = refusal.raises(naming_another(str(refused), refusal.account))
    nothing_there = dataclasses.replace(put.after, entries=())
    none_put = dataclasses.replace(put, after=nothing_there)
    none_got = dataclasses.replace(got, held=())
    judge_block_put(dataclasses.replace(none_put, got=refused), block, label, "refused")
    refused_got = dataclasses.replace(none_got, got=refused)
    judge_block_got(refused_got, block, label, "refused")
    gone = _one_gone(refused_got)
    other_put = dataclasses.replace(none_put, got=another)
    other_got = dataclasses.replace(none_got, got=another)
    there_put = dataclasses.replace(put, got=refused)
    there_got = dataclasses.replace(got, got=refused)
    return {
        f"{p}'s put of several refused as another account": lambda: judge_block_put(
            other_put, block, label, "c"
        ),
        f"{p}'s get of several refused as another account": lambda: judge_block_got(
            other_got, block, label, "c"
        ),
        f"{p}'s refused get of several with one file gone from the host": lambda: judge_block_got(
            gone, block, label, "c"
        ),
        f"{p}'s put of several answered success where a refusal is owed": lambda: judge_block_put(
            none_put, block, label, "c"
        ),
        f"{p}'s get of several answered success where a refusal is owed": lambda: judge_block_got(
            none_got, block, label, "c"
        ),
        f"{p}'s refused put of several whose files are there": lambda: judge_block_put(
            there_put, block, label, "c"
        ),
        f"{p}'s refused get of several whose files are there": lambda: judge_block_got(
            there_got, block, label, "c"
        ),
    }


def _block_offers(
    put: SeveralPut, got: SeveralGot, block: Subject, label: str
) -> "dict[str, Callable[[], None]]":
    """*put* and *got* offered as *block*'s user's, each wrong in one file, or in one thing the
    call answered (:func:`_wrong_answers`) though every file is there."""
    p, user = block.prefix, block.account
    assert put.after is not None
    files = put.after.entries
    came_back = got.held[-1][1]
    assert came_back is not None

    def placed(entries: "tuple[Any, ...]") -> SeveralPut:
        assert put.after is not None
        return dataclasses.replace(put, after=dataclasses.replace(put.after, entries=entries))

    theirs = tuple(
        (name, dataclasses.replace(state, owner=user)) for name, state in files if state is not None
    )
    judge_block_put(placed(theirs), block, label, "every file the user's")
    judge_block_got(got, block, label, "every file")
    one_wrong = _changed(theirs, _other_bytes(theirs[-1][1]))
    offers = {
        f"{p}'s put with one file of several the login's": placed(_changed(theirs, files[-1][1])),
        f"{p}'s put with one file's bytes wrong": placed(one_wrong),
        f"{p}'s put with one file missing": placed(theirs[:-1]),
        f"{p}'s put with one more file there": placed((*theirs, ("unsent.bin", theirs[-1][1]))),
    }
    offers |= {
        f"{p}'s put with {what}": dataclasses.replace(placed(theirs), got=answer)
        for what, answer in _wrong_answers(put.got, put.sent[-1][0]).items()
    }
    wrong_bytes = _changed(got.held, first_byte_changed(came_back))
    fetches = {
        f"{p}'s get with one file's bytes wrong": dataclasses.replace(got, held=wrong_bytes),
        f"{p}'s get with one file missing": dataclasses.replace(got, held=got.held[:-1]),
        f"{p}'s get with one file gone from the host": _one_gone(got),
        f"{p}'s get with one more file back": dataclasses.replace(
            got, held=(*got.held, ("unasked.bin", came_back))
        ),
    }
    fetches |= {
        f"{p}'s get with {what}": dataclasses.replace(got, got=answer)
        for what, answer in _wrong_answers(got.got, got.asked[-1].path).items()
    }
    wrong: "dict[str, Callable[[], None]]" = {
        name: lambda seen=seen: judge_block_put(seen, block, label, "c")
        for name, seen in offers.items()
    }
    wrong |= {
        name: lambda seen=seen: judge_block_got(seen, block, label, "c")
        for name, seen in fetches.items()
    }
    return wrong


async def _control_several_bounds(asker: Asker, block: Subject) -> "dict[str, Callable[[], None]]":
    """The known defect's bounds on the login's own refusals (:func:`_control_several`), and
    each with one thing changed: one file there, holding its own token; one entry's status a
    success, its words kept; one entry's words those of another failure; the call itself
    answered as a success; or, for a get, one file gone from the host."""
    p = block.prefix
    as_login = dataclasses.replace(block, block=None, refusal=None)
    put, got = await asker.several_put(as_login), await asker.several_got(as_login)

    def bounded(known: bool, what: str) -> None:
        assert known, f"{asker.label}: {what} is not the known break"

    bounded(put_all_refused(put, block), "the login's put of several into the user's directory")
    bounded(get_none_fetched(got, block), "the login's get of several of the user's files")
    assert put.after is not None
    (source, sent), asked = put.sent[-1], got.asked[-1]
    remote = asked.path
    theirs = FileState(
        owner=block.account, mode=KEPT_MODE, size=len(file_bytes(sent)), content=sent
    )
    there_put = dataclasses.replace(
        put, after=dataclasses.replace(put.after, entries=((source.name, theirs),))
    )
    there_got = dataclasses.replace(got, held=((remote.name, file_bytes(asked.token)),))
    moved_put = dataclasses.replace(put, got=_entry_changed(put.got, source, status=Status.Success))
    moved_got = dataclasses.replace(got, got=_entry_changed(got.got, remote, status=Status.Success))
    lost_put = dataclasses.replace(
        put, got=_entry_changed(put.got, source, msg=f"{source}: Connection lost")
    )
    lost_got = dataclasses.replace(
        got, got=_entry_changed(got.got, remote, msg=f"{remote}: Connection lost")
    )
    called_put = dataclasses.replace(put, got=_answered(put.got, Status.Success))
    called_got = dataclasses.replace(got, got=_answered(got.got, Status.Success))
    return {
        f"{p}'s put answered as moved, taken for the known break": lambda: bounded(
            put_all_refused(called_put, block), "c"
        ),
        f"{p}'s get answered as moved, taken for the known break": lambda: bounded(
            get_none_fetched(called_got, block), "c"
        ),
        f"{p}'s get with one file gone from the host, taken for the known break": lambda: bounded(
            get_none_fetched(_one_gone(got), block), "c"
        ),
        f"{p}'s put with one file there though refused, taken for the known break": lambda: bounded(
            put_all_refused(there_put, block), "c"
        ),
        f"{p}'s put with one file answered as moved, taken for the known break": lambda: bounded(
            put_all_refused(moved_put, block), "c"
        ),
        f"{p}'s put with one file lost, taken for the known break": lambda: bounded(
            put_all_refused(lost_put, block), "c"
        ),
        f"{p}'s get with one file there though refused, taken for the known break": lambda: bounded(
            get_none_fetched(there_got, block), "c"
        ),
        f"{p}'s get with one file answered as moved, taken for the known break": lambda: bounded(
            get_none_fetched(moved_got, block), "c"
        ),
        f"{p}'s get with one file lost, taken for the known break": lambda: bounded(
            get_none_fetched(lost_got, block), "c"
        ),
    }


def _wrong_denials(
    put: DeniedPut, diagnosed: Diagnosis, label: str, prefix: str
) -> "dict[str, Callable[[], None]]":
    """A denied put's wrong look-alikes: a failure its repeat shares, a transport error, and,
    where the route names the remote path, a diagnostic naming another one.

    Where the route's message is judged, the transport error's repeat stays the honest one,
    so the words alone must refuse it."""
    shared = dataclasses.replace(put, again=put.got, landed=None)
    names_dest = diagnosed.put_path or diagnosed.put_shape is not None
    worded = names_dest or diagnosed.permission
    transport = dataclasses.replace(
        put, got=failed_result(put.source, f"{put.source}: Connection lost")
    )
    if not worded:
        transport = dataclasses.replace(transport, again=failed_result(put.source, "x"))
    offers = {
        f"{prefix}'s failure whose repeat also failed": lambda: judge_put_denied(
            shared, diagnosed, label, "c"
        ),
        f"{prefix}'s transport error offered as a denial": lambda: judge_put_denied(
            transport, diagnosed, label, "c"
        ),
    }
    if names_dest:
        elsewhere = put.dest.with_name(f"{fresh_token()}.bin")
        wrong_path = dataclasses.replace(put, got=_about(put.got, put.source, put.dest, elsewhere))
        offers[f"{prefix}'s denial naming another path"] = lambda: judge_put_denied(
            wrong_path, diagnosed, label, "c"
        )
    return offers


def _about(got: Got, key: PurePath, path: PurePath, elsewhere: PurePath) -> Result:
    """*got*, a failure of *key*, saying *elsewhere* wherever it said *path*."""
    said = entry_said(got, key)
    return failed_result(Path(key), said.replace(str(path), str(elsewhere)))


def _wrong_get_denials(
    get: DeniedGet, diagnosed: Diagnosis, label: str, prefix: str
) -> "dict[str, Callable[[], None]]":
    """The same for a denied get, and what bounds a get that is another account's
    (:func:`fetched_exactly`): it takes *get*'s repeat here, and must refuse one that failed and
    one that brought other bytes."""
    source = Path(get.source)
    lost = failed_result(source, f"{source}: Connection lost")
    offers = {
        f"{prefix}'s refused get whose repeat also failed": dataclasses.replace(get, again=get.got),
        f"{prefix}'s refused get whose repeat brought other bytes": dataclasses.replace(
            get, token=fresh_token()
        ),
    }
    if diagnosed.get_shape is not None or diagnosed.permission:
        offers[f"{prefix}'s get lost in transport, offered as a denial"] = dataclasses.replace(
            get, got=lost
        )
    if diagnosed.get_shape is not None:
        elsewhere = source.with_name(f"{fresh_token()}.bin")
        offers[f"{prefix}'s get denied for another path"] = dataclasses.replace(
            get, got=_about(get.got, source, source, elsewhere)
        )
    judged = {
        name: lambda seen=seen: judge_get_denied(seen, diagnosed, label, "c")
        for name, seen in offers.items()
    }

    def whole(seen: DeniedGet) -> None:
        assert fetched_exactly(seen), f"{label}: the repeat did not bring the file"

    whole(get)
    failed_again = dataclasses.replace(get, again=get.got)
    other_bytes = dataclasses.replace(get, token=fresh_token())
    return judged | {
        f"{prefix}'s repeat that failed, taken for a get that works": lambda: whole(failed_again),
        f"{prefix}'s repeat of other bytes, taken for a get that works": lambda: whole(other_bytes),
    }


async def _control_denials(asker: Asker, subject: Subject) -> "dict[str, Callable[[], None]]":
    label, setup, resolved, p = asker.label, asker.setup, asker.resolved, subject.prefix
    diagnosed = subject.diagnosis
    async with denied_by(setup, resolved, asker.scratch, subject.denier) as given:
        kept = await asker.onto(subject, given.shared)
        denied_file = await asker.put_denied_file(subject, given.kept)
        denied_dir = await asker.put_denied_dir(subject, given.closed)
        denied_get = await asker.get_denied(subject, given.withheld)
    judge_landed(kept, subject.denier, label, "the honest keeps-owner", SHARED_MODE)
    judge_put_denied(denied_file, diagnosed, label, "the honest denied put onto a file")
    return {
        **_narrowed_offer(kept, subject.denier, label, p),
        **await _denial_offers(asker, subject, denied_dir, denied_get),
    }


def _narrowed_offer(
    kept: Landed, owner: str, label: str, prefix: str
) -> "dict[str, Callable[[], None]]":
    """A put onto *owner*'s 666 file offered back as 644: keeps-owner must refuse it, so mode
    enforcement is proved wherever a keeps-owner is asked, by a named user or the login."""
    assert kept.state is not None
    narrowed = dataclasses.replace(kept, state=dataclasses.replace(kept.state, mode=KEPT_MODE))
    return {
        f"{prefix}'s 666 file that came back 644": lambda: judge_landed(
            narrowed, owner, label, "c", SHARED_MODE
        )
    }


async def _control_login_denials(asker: Asker, subject: Subject) -> "dict[str, Callable[[], None]]":
    """The access account's denied directory and denied get, in :func:`login_denials`, the
    placement the item asks them in."""
    async with login_denials(asker, subject) as given:
        denied_dir = await asker.put_denied_dir(subject, given.closed)
        denied_get = await asker.get_denied(subject, given.withheld)
    return await _denial_offers(asker, subject, denied_dir, denied_get)


async def _denial_offers(
    asker: Asker, subject: Subject, denied_dir: DeniedPut, denied_get: DeniedGet
) -> "dict[str, Callable[[], None]]":
    """The denied directory and get judged honest, and their wrong look-alikes: a put into a
    directory and a get of a file that were never there, a refused get that left a file, a
    success offered as each denial, a failed put that left an entry, and
    :func:`_wrong_denials`."""
    label, setup, resolved, p = asker.label, asker.setup, asker.resolved, subject.prefix
    diagnosed = subject.diagnosis
    judge_put_denied(denied_dir, diagnosed, label, "the honest denied put into a directory")
    judge_get_denied(denied_get, diagnosed, label, "the honest denied get")
    async with owned_dir(
        setup, resolved, asker.scratch, owner=subject.account, mode=OWN_DIR_MODE
    ) as box:
        never = box.path / f"{fresh_token()}.d"
        absent = await place_state(setup, resolved, never)
        token = fresh_token()
        source = asker.source(f"{fresh_token()}.bin", token)
        missing = await asker.put(subject, source, never)
        ghost = box.path / f"{fresh_token()}.secret"
        nothing = await file_state(setup, resolved, ghost)
        dest = asker.dest()
        unfound = await asker.get(subject, ghost, dest)
        unfound_left = local_entries(dest)
    never_put = DeniedPut(
        missing, source, never / source.name, absent, absent, missing, None, token, subject.account
    )
    never_get = DeniedGet(unfound, ghost, nothing, unfound_left, unfound, dest / ghost.name, "")
    after = denied_dir.after
    assert after is not None
    grown = dataclasses.replace(denied_dir, after=_grown(after))
    left = dataclasses.replace(denied_get, left=[PurePath(denied_get.source).name])
    got_ok = dataclasses.replace(denied_get, got=denied_get.again)
    put_ok = dataclasses.replace(denied_dir, got=denied_dir.again)
    return {
        f"{p}'s put into a directory that was never there": lambda: judge_put_denied(
            never_put, diagnosed, label, "c"
        ),
        f"{p}'s get of a file that was never there": lambda: judge_get_denied(
            never_get, diagnosed, label, "c"
        ),
        f"{p}'s refused get that left a file locally": lambda: judge_get_denied(
            left, diagnosed, label, "c"
        ),
        f"{p}'s successful get offered as a denial": lambda: judge_get_denied(
            got_ok, diagnosed, label, "c"
        ),
        f"{p}'s landed put offered as a denial": lambda: judge_put_denied(
            put_ok, diagnosed, label, "c"
        ),
        f"{p}'s failed put that left an entry": lambda: judge_put_denied(
            grown, diagnosed, label, "c"
        ),
        **_wrong_denials(denied_dir, diagnosed, label, p),
        **_wrong_get_denials(denied_get, diagnosed, label, p),
    }


async def _control_access(asker: Asker, subject: Subject) -> "dict[str, Callable[[], None]]":
    label, other = asker.label, subject.denier
    async with access_places(asker, subject) as (shared, kept):
        landed = await asker.onto(subject, shared)
        denied = await asker.put_denied_file(subject, kept)
    readable = await asker.readable(subject)
    judge_fetched(readable, label, "the login's honest get of a 644 file")
    another = dataclasses.replace(readable, token=fresh_token())
    lost = dataclasses.replace(
        readable, got=failed_result(readable.local, f"{readable.local}: Connection lost")
    )
    judge_landed(landed, other, label, "the login's honest keeps-owner", SHARED_MODE)
    judge_put_denied(denied, subject.diagnosis, label, "the login's honest denied put")
    assert landed.state is not None
    owned = dataclasses.replace(
        landed, state=dataclasses.replace(landed.state, owner=subject.account)
    )
    return {
        "the login's put onto another's file, offered owned by the login": lambda: judge_landed(
            owned, other, label, "c", SHARED_MODE
        ),
        "the login's get of a 644 file, offered as other bytes": lambda: judge_fetched(
            another, label, "c"
        ),
        "the login's failed get of a 644 file": lambda: judge_fetched(lost, label, "c"),
        **_narrowed_offer(landed, other, label, "the login"),
        **_wrong_denials(denied, subject.diagnosis, label, "the login"),
    }
