"""The bed's chrooted ftp cell: test3's second ftp server, whose root is not the host's.

The server (``tests/_fixtures/guest/ftp_jail.sh``) chroots each login to
``<jail root>/<login>``, so the host path ``<jail root>/<login>/<writable>``
is ``/<writable>`` to the server. otto holds no mapping between the two: a
transfer sends the host path, which the server does not have. The cell shows
that gap; its known failures are declared by the modules that draw it.

Not a lab element, for the reason the container cells are not
(``tests/conformance/_container_cells.py``): a lab element would enter every
contract's space and a profile column. Drawn only by a module that sets
``FTP_JAIL_CELLS = True`` (``tests/conformance/conftest.py``), and
unpublished: its element is in no profile column, so the collator discards its
records. A bed cell only; :func:`ftp_jail_space` is empty elsewhere.

The host is the bed's own opener for test3 over ssh, with the ftp transfer
pinned to the jail's port. The cell's scratch directory is the host path of the
bed login's writable directory: what a command reads, and what a transfer to
the same file would have to name.
"""

import contextlib
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from pathlib import Path

from otto.host.host import BaseHost
from tests._fixtures.ftp_jail import SCRIPT, ftp_jail
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.profiles import Cell
from tests.conformance._bed import (
    _opener_for,
    _scratch_for,
    _unpinned_bed_host,
    bed_login,
    bed_route_facts,
    bed_vocabulary,
)
from tests.conformance._entry import family_of
from tests.conformance._resolved import ResolvedCell
from tests.conformance._venue import BED, current_venue

BED_FTP_JAIL = "bed-ftp-jail"
"""The venue kind of the chrooted ftp cell: what its label starts with."""

_TERM = "ssh"
_TRANSFER = "ftp"


@dataclass(frozen=True)
class FtpJailCell:
    """The chrooted ftp cell, as stated: no lab entry holds it."""

    element: str
    """The cell's element: no ``:``, which a cell label separates its fields with."""

    parent: str
    """The bed element the server runs on, reached over ``ssh``."""

    port: int
    """The port the chrooted server listens on."""


FTP_JAIL_CELL = FtpJailCell(element="test3-ftpjail", parent="test3", port=ftp_jail().port)


def server_dir() -> Path:
    """The writable directory by the server's own path: the same for every login."""
    return Path("/", ftp_jail().writable)


def transfer_dir(resolved: ResolvedCell, remote_scratch: Path) -> Path:
    """Where a control's own transfer names *resolved*'s scratch directory.

    The server's own path on the chrooted cell, where a host path names
    nothing; *remote_scratch* on every other cell.
    """
    return server_dir() if resolved.kind == BED_FTP_JAIL else remote_scratch


def _jail_login(element: str) -> str:
    """The login *element*'s ssh session authenticates as, read off its lab entry."""
    login = bed_login(element, _TERM)
    if login is None:
        raise ValueError(f"{element!r} names no login over {_TERM}")
    return login


def _host_dir(spec: FtpJailCell) -> Path:
    """The host path of the bed login's writable directory on *spec*'s server."""
    jail = ftp_jail()
    return Path(jail.root, _jail_login(spec.parent), jail.writable)


def _not_provisioned(spec: FtpJailCell) -> str:
    """What a failed open says, naming the provisioning in case that is the cause."""
    script = SCRIPT.relative_to(CHECKOUT_ROOT).as_posix()
    return (
        f"could not open {spec.element} ({spec.parent} port {spec.port}); if the chrooted "
        f"server is not provisioned, run `vagrant provision {spec.parent} --provision-with "
        f'"{spec.parent} ftp-jail"` ({script})'
    )


def _opener(spec: FtpJailCell) -> "Callable[[], AbstractAsyncContextManager[BaseHost]]":
    """Open *spec*'s parent through the bed's opener, its ftp transfer on the jail's port."""
    open_parent = _opener_for(
        Cell(spec.parent, _TERM, _TRANSFER), options={"ftp_options": {"port": spec.port}}
    )

    @contextlib.asynccontextmanager
    async def opener() -> "AsyncIterator[BaseHost]":
        opened = False
        try:
            async with open_parent() as host:
                opened = True
                yield host
        except Exception as exc:
            if opened:
                raise
            raise RuntimeError(_not_provisioned(spec)) from exc

    return opener


def _resolved(spec: FtpJailCell) -> ResolvedCell:
    """*spec* as a cell: its parent's vocabulary, family, login and route, the jail's scratch
    directory."""
    parent_cell = Cell(spec.parent, _TERM, _TRANSFER)
    return ResolvedCell(
        cell=Cell(spec.element, _TERM, _TRANSFER),
        kind=BED_FTP_JAIL,
        open_host=_opener(spec),
        remote_scratch=_scratch_for(_host_dir(spec)),
        vocabulary=bed_vocabulary(spec.parent),
        family=family_of(_unpinned_bed_host(spec.parent)),
        login=_jail_login(spec.parent),
        parent=spec.parent,
        route_facts=bed_route_facts([parent_cell])[parent_cell],
    )


def all_ftp_jail_cells() -> "list[ResolvedCell]":
    """The chrooted ftp cell, whichever venue is selected."""
    return [_resolved(FTP_JAIL_CELL)]


def ftp_jail_space(venue: "str | None" = None) -> "list[ResolvedCell]":
    """The bed's :func:`all_ftp_jail_cells`; none in another *venue* (default: the selected)."""
    return all_ftp_jail_cells() if (venue or current_venue()) == BED else []
