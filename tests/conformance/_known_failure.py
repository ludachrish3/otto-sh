"""One item's known failure, as a contract module's ``expected_item_failure`` hook declares it.

A known failure is declared on one item, never on a whole cell: a defect that
breaks one item on a cell leaves the control beside it passing, so marking
every item drawn there would mark the control too. The declaration is bounded
by the exception the defect raises: a different failure of the same item stays
a failure.
"""

from dataclasses import dataclass

from otto.host.transfer.registry import TRANSFER_BACKENDS
from tests.conformance._transfer import opens_its_own_connection


@dataclass(frozen=True)
class KnownFailure:
    """A known product defect that fails one item on one cell, with one exception."""

    reason: str
    """The defect, naming its issue, as the expected failure is reported."""

    raises: "type[BaseException]"
    """The exception the defect fails the item with; any other failure is not absorbed."""


ROOT_REFUSAL_ISSUE = 2211
"""The filed defect: after otto refuses ``user="root"``, the session it ran on is left at
``su``'s password prompt. THE ONE DECLARATION, read by the identity contract's expected
failure and by the command pages' :class:`~scripts.render_support_matrix.Defect`."""


LOGIN_USER_ISSUE = 1823
"""The filed defect: ``login --user U`` is refused unless U's chain starts from the account
the connection is opened as, so a user with a credential of their own, and root, are refused.
Read by the login identity contract's expected failure and by its
:class:`~scripts.render_support_matrix.Defect`."""

NAMED_USER_TRANSFER_ISSUE = LOGIN_USER_ISSUE
"""The same filed defect, as a transfer meets it: a named user is that user on run, exec,
put, get and login, so on a leg a transfer as a user the declared chain reaches is owed,
and otto refuses it. Read by the transfer identity contract's expected failure."""

REFUSED_LOGIN_ISSUE = LOGIN_USER_ISSUE
"""The same filed defect, as a declared login the server refuses meets it: otto types ``su``
for them where it does not open a connection as them, instead of the call being denied. Read
by the command identity contract's expected failure and the transfer one's."""

LEFT_LOGIN_ISSUE = 1995
"""The filed defect: leaving a login reached through a proxy with ``exit`` drops to the
login's own shell instead of ending the login. Read as :data:`LOGIN_USER_ISSUE` is."""

PROXIED_TRANSFER_ISSUE = 2275
"""The filed defect: on a proxied login, a ``put`` or ``get`` naming no user over a carrier
that opens a connection of its own (scp and sftp their ssh one, ftp the one it signs in on)
runs as the account you connected as, not the login. Read by the transfer identity
contract's expected failure and, for a relative path, by the named user's path
contract's."""

OWN_CREDENTIAL_TRANSFER_ISSUE = 2283
"""The filed defect: where a lab entry scopes a credential to a transfer that signs in for
itself (ftp), a ``put`` or ``get`` naming no user runs as that credential's account, not
the login the session is. Read as :data:`PROXIED_TRANSFER_ISSUE` is."""

OWN_SIGN_IN_USER_ISSUE = 2284
"""The filed defect: ``put`` and ``get`` with ``user=`` over a transfer that signs in for
itself (ftp) raise ``NotImplementedError`` for every user, nothing placed. Read by the
transfer identity contract's expected failure."""

TRACED_PRIOR_ISSUE = 1906
"""The filed defect: after `set -x` on a shell, every other call reads as never run, each answer
arrives a call late or more, and otto's frame reaches the logs. Read by the traced answer
contract's expected failure and leak, and by its
:class:`~scripts.render_support_matrix.Defect`."""

TRACED_AT_OPEN_ISSUE = 1986
"""The filed defect: the same on a shell a setup hook set to trace. Read as
:data:`TRACED_PRIOR_ISSUE` is."""

BACKREFERENCE_ISSUE = 1683
"""The filed defect: otto composes the patterns of ``expects`` into one, in which a numbered
backreference is refused. Read as :data:`TRACED_PRIOR_ISSUE` is."""

TILDE_ISSUE = 1722
"""The filed defect: a ``~`` in a remote path is sent as written by some transfers, and no
shell expands it. Read by the tilde contract's expected failure and, on a leg, by the named
user's path contract's."""

AS_USER_HOME_ISSUE = 2306
"""The filed defect: over a transfer that opens a connection of its own (scp, sftp, ftp), a
``put`` or a ``get`` inside ``as_user()`` runs as the login, in the login's home, on a
console too, where it is not refused as one with ``user=`` is. Read by
the named user's path contract's expected failure, by the transfer identity contract's for
several files in one call, and by the :class:`~scripts.render_support_matrix.Defect` of
each."""

AS_USER_HOME_TRANSFERS = tuple(filter(opens_its_own_connection, TRANSFER_BACKENDS.names()))
"""The transfers :data:`AS_USER_HOME_ISSUE` is met over: each that opens a connection of its
own (:func:`~tests.conformance._transfer.opens_its_own_connection`)."""

AS_USER_LOGIN_ISSUE = 2320
"""The filed defect: ``host.login()`` inside ``as_user()`` opens as the host's login, not the
block's user. Read by the library login's contract's expected failure and by its
:class:`~scripts.render_support_matrix.Defect`."""

NC_LINK_SIZE_ISSUE = 2290
"""The filed defect: a ``put`` over ``nc`` onto a symbolic link writes the link's target
correctly, then reports a failure, a size mismatch between the bytes sent and the size it
reads back. Read by the put placement contract's expected failure and by its
:class:`~scripts.render_support_matrix.Defect`."""
