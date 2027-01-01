"""The one shape both conformance venues resolve their cells to.

A module of its own, and the reason is an import EDGE rather than tidiness.
``tests/conformance/_cells.py`` is the HERMETIC venue: it imports the tier-2
chaos lane's loopback ``sshd`` fixtures and the BusyBox artifact matrix at
module level, because that is the machinery it stands its cells up with. While
:class:`ResolvedCell` lived there, every importer of the BED venue's resolver
got that machinery as well -- MEASURED before the split, ``import
tests.conformance._bed`` pulled in ``tests.integration.chaos._sshd`` and
``tests.integration.chaos._target``, for the sake of a dataclass with three
fields. ``tests/unit/test_conformance_bed.py`` holds that separation with a
subprocess import probe, and with a positive control that keeps the probe
honest by pointing it at a module which does still drag them in.

The edge also turned into a CYCLE the moment ``resolve_space()`` stopped
raising for the bed venue and started dispatching to ``_bed.bed_space()``:
``_cells`` then imports ``_bed``, and ``_bed`` imported ``_cells`` for the
shape. Measured, with the shape still in ``_cells``::

    ImportError: cannot import name 'ResolvedCell' from partially initialized
    module 'tests.conformance._cells' (most likely due to a circular import)

So this module must stay a leaf: the shape, and the names its annotations
need -- ``Vocabulary`` among them, which is itself a leaf holding only frozen
data (``tests/conformance/_vocabulary.py``). Anything that stands a host UP
belongs in the venue that stands it up -- put a fixture import here and both
venues inherit it again, which is the condition the split was made to end.

Not to be confused with :mod:`otto.testing.conformance`, which asserts that
pluggable BACKEND INTERFACES conform. This tree is about HOST CONTRACTS.
"""

from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from pathlib import Path

from otto.host.host import BaseHost
from otto.host.identity import ROOT_LOGIN
from tests._fixtures.profiles import Cell
from tests.conformance._vocabulary import Vocabulary


@dataclass(frozen=True)
class ProxyUser:
    """A user a cell's login can become only through a login proxy, as the lab entry declares it.

    Kept here, beside the shape that carries it, so this module stays a leaf;
    :func:`~tests.conformance._entry.proxy_users_on` reads it off an entry.
    """

    login: str
    proxy: str
    via: str


@dataclass(frozen=True)
class SudoFact:
    """What one account's sudo does on one host, as the device is provisioned.

    A fact of the device, not of the lab entry: the entry says who may log
    in, the device's sudoers says who may elevate and whether they are asked.
    A cell and its proxied leg read it per ``(element, login)`` from a venue's
    table (``tests/conformance/_bed.py``, ``BED_SUDO``) through one resolver
    (:func:`~tests.conformance._entry.cell_sudo`).
    """

    asks_password: bool
    """Whether sudo asks this account its password (no ``NOPASSWD``)."""

    may_sudo: bool
    """Whether this account may run sudo at all."""

    keeps_timestamp: bool
    """Whether sudo, once answered, does not ask again for a while (sudo's default
    timestamp); False where it asks every time (``timestamp_timeout=0``)."""


def may_sudo(fact: "SudoFact | None") -> bool:
    """Whether the account *fact* describes may run sudo; False where there is no fact."""
    return fact is not None and fact.may_sudo


OWN_LOGIN = "own-login"
"""A target reached as an account with a login of its own (a proxy-less cred)."""

PROXY = "proxy"
"""A target reached only through a login proxy the lab entry declares."""

ELEVATION = "elevation"
"""root, reached by elevating the cell's login."""

SERVER_REFUSED = "server-refused"
"""A target the lab entry declares by its login name alone, which the format reads as a login by
ssh key or agent, and whose server takes neither: the account has no password and no key."""

STAND_IN = "stand-in"
"""The hermetic venue's simulated user: a name ``id`` reports, with no account behind it."""


@dataclass(frozen=True)
class Target:
    """A user a cell's login can name other than itself, as the cell's facts declare it."""

    user: str
    """The account's name."""

    reached_by: str
    """How the cell reaches it: :data:`OWN_LOGIN`, :data:`PROXY`, :data:`SERVER_REFUSED`,
    :data:`ELEVATION` or :data:`STAND_IN`."""

    sudo: "SudoFact | None" = None
    """What sudo does for this account, from the venue's table; ``None`` where the venue
    has no fact for it (a proxy user, one the server refuses, and root, who needs none)."""

    via: "str | None" = None
    """The account a :data:`PROXY` target's proxy is typed from; ``None`` for any other."""


@dataclass(frozen=True)
class RouteFacts:
    """What the venue that resolved a cell knows of the way to its host, beyond the cell's pair.

    Read by ``tests/conformance/_route.py`` (``route_of``), which joins it with the
    cell's own fields and the call into a route.
    """

    venue: str
    """The venue that resolved the cell (``tests/conformance/_venue.py``)."""

    host_id: str
    """The id otto gives the host."""

    host_class: str
    """The registered name of the host class otto builds, never a profile over it."""

    path: "tuple[str, ...]"
    """The hosts dialed before this one, in order; a container's is ``("parent", <its
    parent's element and id>)``."""

    command_frame: str
    """The registered name of the frame commands are typed in."""

    landing_frame: str
    """The registered name of the frame of the shell a session lands in."""

    login_chain: "tuple[str, ...] | None" = None
    """The accounts the session's login goes through, the first logged in to directly and
    each later one as ``<proxy>:<account>``; ``None`` where the login has none that resolves,
    a host with no login included."""

    declared_chains: "Mapping[str, tuple[str, ...] | None]" = field(default_factory=dict)
    """The chain of each account the lab entry itself declares over the cell's term, which is
    what a login that names an account walks; ``None`` for one whose chain does not resolve.
    A leg's are its base cell's: the entry is the same one."""

    switches: "Mapping[str, tuple[str, ...]]" = field(default_factory=dict)
    """How a session open as the login becomes each other account the lab entry declares over
    the cell's term, a ``<proxy>:<account>`` for each switch: what a call that switches an open
    session walks after :attr:`login_chain`. A leg's are its own."""

    transfer_login: "str | None" = None
    """The account the cell's transfer signs in as, where it signs in for itself. Set on every
    such cell, where :attr:`ResolvedCell.transfer_login` is set on a leg only."""

    container: "str | None" = None
    """The image of the container the host is; ``None`` for a device."""


@dataclass(frozen=True)
class ResolvedCell:
    """A cell a venue can actually stand up, and how.

    Frozen because of what spec s4 asks the sampler to do with these: log the
    cell it drew, then hand it to the contract assertions. A cell that could be
    rewritten in between would let the log name one cell while another was
    measured.
    """

    cell: Cell
    kind: str
    open_host: Callable[[], AbstractAsyncContextManager[BaseHost]]
    remote_scratch: "Callable[[Path], Path] | None"
    """Where a transfer to this cell's host may land, given the test's own ``tmp_path``.

    THREE STATES, and the third is the one that needed a ruling. A callable
    that ignores its argument and answers a DEVICE path is the bed venue's
    answer; a callable that answers a directory under the runner's
    ``tmp_path`` is the hermetic venue's, whose far side IS the runner's own
    filesystem; and ``None`` means this cell's host has nowhere to put a file
    at all.

    A CALLABLE rather than a plain path because the hermetic venue's answer
    cannot exist at resolve time: its remote directory is a per-test
    ``tmp_path``, and the space is resolved once at conftest import. The bed's
    answer is a fixed device path that ignores the argument, which is why the
    parameter is spelled as unused there.

    ``None`` is otto's own answer rather than this suite's judgement. Every
    cell that carries it is an
    :class:`~otto.host.embedded_host.EmbeddedHost` whose
    :class:`~otto.host.embedded_filesystem.EmbeddedFileSystem` reports
    ``supports_transfer`` False -- the same property
    ``otto.host.transfer.console.ConsoleFileTransfer`` short-circuits both
    ``run_put`` and ``run_get`` on. A contract that needs a remote directory
    declares that domain and parametrizes over the cells that have one; see
    ``tests/conformance/test_transfer_contract.py``. Excluding the cell from a
    CONTRACT is not excluding it from the SPACE: a Zephyr guest reports a
    single ``(term, console)`` pair, so dropping the cell would delete the
    guest and take its exec and timeout coverage with it.

    REQUIRED, with no default. A default of ``None`` would file every cell a
    future venue resolves as "has nowhere to put a file", and the transfer
    contract would then narrow to nothing while every other contract still
    passed -- a venue silently losing a contract, which is the failure this
    suite exists to make impossible.
    """

    vocabulary: Vocabulary
    """The spellings this cell's userland answers the contracts in.

    REQUIRED, with no default, for the same reason ``remote_scratch`` is: a
    default of :data:`~tests.conformance._vocabulary.POSIX` would hand every
    cell a future venue resolves bash's spellings, and a userland that has
    none of them would go red for a reason that reads as a product bug. A
    venue must SAY what dialect its cells answer in.

    What varies here is the STIMULUS and its expected values. The property
    each contract asserts is identical across every cell, which
    ``tests/unit/test_conformance_bed.py`` proves by running each contract
    against a scripted host under every vocabulary -- honest hosts pass under
    all of them, and each lying host fails under all of them.
    """

    entry: str = ""
    """How a command reaches this cell's host: ``""`` for an entry-less cell
    (every contract not marked ``@pytest.mark.entries``), else ``run`` or
    ``exec`` (``tests/conformance/_entry.py``)."""

    hooked: bool = False
    """Whether this cell's host is the one :attr:`open_shell_host` opens: the
    HOOKED-SSH cell kind (``tests/conformance/_entry.py``, :func:`space_for`).
    Its ``exec`` takes a pooled session the hook set up, which cannot be one
    without a terminal, and its sessions carry the marking hook's mark, so a
    contract can prove the hook ran as the user a session is for."""

    family: str = ""
    """``"unix"``, ``"embedded"``, ``"local"`` or ``"container"``: the host family
    the venue built this cell's host as, read from the lab entry it built it
    from (a container cell's from its descriptor,
    ``tests/conformance/_container_cells.py``). What a cell's contracts expect
    is decided by this and the term, never by asking the host's own resolver."""

    proxied_login: bool = False
    """Whether this cell's login on its term goes through another user (a
    cred with a ``proxy``, replayed as ``proxy_hops``). NOT a network ``hop``:
    a jump host does not change which session an ``exec`` takes."""

    password_sudo: bool = False
    """Whether ``exec(sudo=True)`` on this cell makes sudo ask for a password
    otto answers: the login the cell uses has a password and is not root
    (:func:`~tests.conformance._entry.password_sudo_on`), and the device's
    sudo asks it (no ``NOPASSWD``). Set by the venues beside
    :attr:`proxied_login`."""

    switch_user: str | None = None
    """A second user this cell's login can become, read off the lab entry
    (:func:`~tests.conformance._entry.switch_user_on`), or ``None``: the user
    an ``exec(user=...)`` arm runs as. Set by the venues beside
    :attr:`proxied_login`. The hermetic venue names the stand-in's user
    where the entry names none (``tests/conformance/_cells.py``)."""

    proxy_users: tuple[ProxyUser, ...] = ()
    """The users this cell's login can become only through a login proxy, read off
    the lab entry (:func:`~tests.conformance._entry.proxy_users_on`). Set by the
    bed venue; empty on a hermetic cell, whose resolved entry declares none (the
    stand-in's cred is added by its opener, after resolution)."""

    server_refused_users: tuple[str, ...] = ()
    """The users the lab entry declares as a login their server refuses, read off it
    (:func:`~tests.conformance._entry.server_refused_users_on`). Set by the bed venue, on a leg
    from its transformed entry; empty on a hermetic cell, whose entry declares none."""

    switch_user_direct: bool = False
    """Whether :attr:`switch_user` has a login of its own (a proxy-less cred), so a
    plain ``exec(user=...)`` on a raw ssh channel connects as them rather than
    opening a shell that switches. True on the bed, whose second user is read
    off the entry by :func:`~tests.conformance._entry.switch_user_on`; False for
    the hermetic stand-in, reached by ``su`` from the login."""

    switch_user_stand_in: bool = False
    """Whether :attr:`switch_user` is the hermetic venue's stand-in: a name the stand-in
    ``su - USER`` sets as the identity ``id`` reports, in a shell with no login, rc
    or profile of theirs. A contract that proves more about the user than their
    identity does not run its user arm on such a cell."""

    switch_user_sudo: "SudoFact | None" = None
    """What sudo does for :attr:`switch_user`: a fact of the device, set by the venue
    from its table (``tests/conformance/_bed.py``, ``BED_SUDO``; the hermetic
    stand-in's ``sudo`` lets anyone, ``tests/conformance/_cells.py``,
    ``STAND_IN_SUDO``). ``None`` where the cell has no second user."""

    open_shell_host: "Callable[[], AbstractAsyncContextManager[BaseHost]] | None" = None
    """The same host as :attr:`open_host`, built with a registered marking
    ``session_setup`` hook, which sends every ``exec`` to a pooled session
    with a terminal. Set by both venues for ``ssh`` cells without a proxied
    login (the one shape whose ``exec`` otherwise takes a session without a
    terminal); ``None`` elsewhere. A cell :attr:`hooked` is opened by it."""

    leg: str = ""
    """``""`` for a cell reached as its venue resolved it, else the name of the leg it
    is (``proxied``, ``chained`` or ``own-credential``; ``tests/conformance/_entry.py``).
    The label carries it, so a leg never shares a label, an id or an observation record
    with its base cell."""

    hops: "tuple[str, ...]" = ()
    """On a leg, the accounts its session passes through before its :attr:`login`, the
    one it connected as first: ``(vagrant,)`` on the bed's proxied leg, ``(vagrant,
    mysql)`` on its chained leg. Empty on a cell that is no leg, and on the
    own-credential leg, whose session logs in as its login directly."""

    transfer_login: "str | None" = None
    """On a leg whose transfer signs in for itself (``ftp``), the account it signs in as,
    read off the leg's lab entry by this suite's own reading
    (:func:`~tests.conformance._entry.transfer_login_on`): the second user on the
    own-credential leg, the account the session connected as on a path leg. ``None`` on a
    leg whose transfer rides the session or its ssh connection, and on a cell that is no
    leg."""

    proxied: "ResolvedCell | None" = None
    """This cell's proxied leg, built by its venue at resolution from the same lab
    entry with the login switched (:func:`~tests.conformance._entry.leg_cell`),
    or ``None`` where it has none. Contracts reach it through
    :func:`~tests.conformance._entry.leg_of`; the command-contracts page reads it
    (``scripts/render_support_matrix.py``) only to say whether any cell has one."""

    chained: "ResolvedCell | None" = None
    """This cell's chained leg, its login two hops deep, built as :attr:`proxied` is;
    ``None`` where it has none. Reached only through :func:`~tests.conformance._entry.leg_of`."""

    own_credential: "ResolvedCell | None" = None
    """This cell's own-credential leg: the same login, its transfer signed in as the second
    user by a credential scoped to the transfer's protocol
    (:func:`~tests.conformance._entry.own_credential_cell`); ``None`` where it has none.
    Reached only through :func:`~tests.conformance._entry.leg_of`."""

    login_stand_in: bool = False
    """Whether this cell's login is the hermetic venue's stand-in user, reached by the
    stand-in ``su - USER``: a name ``id`` reports, in a shell with no login, rc,
    home or profile of theirs. True only on the hermetic proxied leg; a contract
    that proves more about the login than its identity does not run there."""

    login: "str | None" = None
    """The account this cell's session ends up as, read off its lab entry (a leg's
    off its transformed entry) by :func:`~tests.conformance._entry.login_on`: what
    ``id -un`` must answer with no user named. Set on every cell a venue resolves
    from a lab entry, base cell and leg alike. ``None`` where there is no lab
    entry login: a local host, an embedded board, and a container, entered as its
    image's default user. Whether a cell is a leg is :attr:`leg`, never this."""

    login_sudo: "SudoFact | None" = None
    """What sudo does for the cell's login on this device, from the venue's table
    (:func:`~tests.conformance._entry.cell_sudo`). ``None`` where the table has
    no row because none is needed: a root login, a host with no login, or a cell
    whose venue keeps no table for it (a container, the ftp jail). The hermetic
    cells with a login carry the stand-in ``sudo``'s fact, which never asks
    (``tests/conformance/_cells.py``, ``STAND_IN_SUDO``). The root target
    (:attr:`targets`) is read from this. :attr:`password_sudo` means sudo asks
    the login's password and then runs; a login that is asked and then refused
    (``may_sudo`` False) has ``password_sudo`` False and says so here."""

    root_by_name: bool = False
    """Whether ``user="root"`` can be answered on this cell: on the bed, whether its lab
    entry declares root with a password over the term
    (:func:`~tests.conformance._entry.root_cred_on`); True on every hermetic cell,
    whose stand-in ``su`` asks no password. Where False, otto refuses the call by
    design. A leg keeps its base cell's answer: the transform moves no root cred."""

    open_setup_host: "Callable[[], AbstractAsyncContextManager[BaseHost]] | None" = None
    """How a contract reaches this cell's device to place and remove files as root,
    apart from the host it judges; ``None`` means through the judged host itself.

    On a bed cell over another term than ``ssh`` it is the device's own ``ssh``, where
    the lab entry offers that and no hop (``tests/conformance/_bed.py``, ``setup_cell``);
    ``None`` on every other base cell, whose own login is then the setup road, so a console
    that serves one client never gets a second. A bed leg has its base cell's, or that
    cell's :attr:`open_host` where it has none: the leg's own login may be unable to
    elevate (test2 refuses ``test``), and the base login can. A hermetic leg gets none: its
    login is the stand-in, and no contract places a file there."""

    setup_login: "str | None" = None
    """The login :attr:`open_setup_host` declares, where it is set: on the bed, the base
    cell's :attr:`login`. A contract that asks the setup road who it is judges the
    answer against this, never adopts it."""

    setup_term: "str | None" = None
    """The term :attr:`open_setup_host` goes over, where it is set: what a fault of that host
    is reported with, since the cell's own name says the judged host's."""

    parent: "str | None" = None
    """The bed element whose host this cell reaches, where that is not :attr:`cell`'s own
    element: a container cell's, and the chrooted ftp cell's, name the element they run on.
    ``None`` on every other cell. Which part of the bed selection owns a cell is decided from
    :attr:`host_element` (``tests/conformance/_venue.py``, ``part_of_element``)."""

    terminal: "bool | None" = None
    """The ``terminal`` value the item asks for; ``None`` where its call names none."""

    asked_login: "str | None" = None
    """The account the item's call names (``--user``, ``login(user=)``), where the item is one of
    several that each name another; ``None`` where its call names none."""

    route_facts: "RouteFacts | None" = None
    """The way to this cell's host, as its venue states it; ``None`` on a cell a test models,
    which has no lab entry to read it from and no route."""

    @property
    def placed_through_judged_host(self) -> bool:
        """Whether files are placed and removed through the judged host itself: the cell has no
        host of its own for it (:attr:`open_setup_host`)."""
        return self.open_setup_host is None

    @property
    def host_element(self) -> str:
        """The bed element this cell needs: :attr:`parent` where it has one, else its own."""
        return self.parent or self.cell.element

    @property
    def switch_user_may_sudo(self) -> bool:
        """Whether :attr:`switch_user` may run ``sudo``: a read of :attr:`switch_user_sudo`."""
        return may_sudo(self.switch_user_sudo)

    @property
    def targets(self) -> "tuple[Target, ...]":
        """The users this cell's login can name other than itself, derived from its facts.

        The second user (:attr:`switch_user`; :data:`STAND_IN` where it is the
        hermetic stand-in, else :data:`OWN_LOGIN`, since a venue names no other
        kind), then each proxy user in cred order (:attr:`proxy_users`), then each user the
        server refuses (:attr:`server_refused_users`), then root
        (:data:`ELEVATION`) where the cell's login is known, is not root, and may
        sudo (:attr:`login_sudo`). A cell whose login is root, or that has none,
        has no root target. Derived on every read, so it can never disagree with
        the fields it is read from.
        """
        found: "list[Target]" = []
        if self.switch_user is not None:
            found.append(
                Target(
                    self.switch_user,
                    STAND_IN if self.switch_user_stand_in else OWN_LOGIN,
                    sudo=self.switch_user_sudo,
                )
            )
        found += [Target(proxy.login, PROXY, via=proxy.via) for proxy in self.proxy_users]
        found += [Target(user, SERVER_REFUSED) for user in self.server_refused_users]
        if self.login is not None and self.login != ROOT_LOGIN and may_sudo(self.login_sudo):
            found.append(Target(ROOT_LOGIN, ELEVATION))
        return tuple(found)
