"""Run otto's ``login`` with every marker id it mints written to a file.

    python -m tests.conformance._login_child --mints <file> [--plant] cli <otto argv...>
    python -m tests.conformance._login_child --mints <file> [--plant] container \\
        <parent element> <container name> <output dir>
    python -m tests.conformance._login_child --mints <file> [--plant] library \\
        <element> <term> <transfer> <leg or -> <block or -> <user or -> <output dir>

A ``login`` runs in a process of its own, on a pseudo-terminal, so the ids its
sessions mint are not the test process's. This wrapper installs the same
recorder the test process uses (``_mints.watch_mints``) with a sink that
appends each id and a newline to *file* in one flushed write, then runs otto
exactly as its console script does; otto's ``SystemExit`` is the process's.
``_login_capture.read_mints`` reads the file back.

Ahead of otto's entry point it imports the mint watch (``_mints``, which
loads otto's frame module and ``otto.host.shell_liveness`` with what they
import) and, only under ``--plant``, the product's mint; the other forms'
own imports wait for them to be chosen. otto's other modules load in the order
they do under the console script.

The ``container`` form is one layer down, :meth:`BaseHost.login
<otto.host.host.BaseHost.login>` itself: a container reaches the command line
only through a project's compose file, which the bed's container cells have
none of. It does what the command line does around a ``login``, in a library
caller's words: it installs otto's logging into *output dir*, made a run
directory as the command line makes its own, opens the parent and the
container's host the way the suite's container cells do
(``tests/conformance/_container_cells.py``, :func:`open_running`, which starts
nothing), stamps *output dir* on the run's policy, which is where the login
writes its ``session.log``, awaits ``login()``, closes both hosts and stops
the logging, which writes out what is queued.

The ``library`` form does the same (:func:`_logged_login`) on a unix or an embedded cell of
the bed, for a library caller's login: on a leg, which is a copy of the lab entry made by the
suite and in no lab file, inside ``as_user()``, which has no command-line form, or on the
cell itself, naming a user or none. The child resolves the bed's cells again and opens the
one its arguments name (or its leg) the suite's own way (``ResolvedCell.open_host``); ``-``
stands for no leg, no block, or no user.

With ``--plant`` one marker is minted through the product's own mint before
otto starts, so its id is the file's first line. It is used for nothing here:
a control makes it appear and proves the capture sees it.
"""

import sys
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

from otto._shim import main as otto_main
from tests._fixtures.paths import OTTO_BIN
from tests.conformance._mints import watch_mints

if TYPE_CHECKING:
    from otto.host.host import BaseHost
    from tests.conformance._resolved import ResolvedCell

#: The word that ends this wrapper's own arguments in the command-line form; otto's follow it.
CLI = "cli"

#: The word that ends them in the container form; the container's three follow it.
CONTAINER = "container"

#: The word that ends them in the library form; the cell's coordinates, the block's user,
#: the user named and the output directory follow it (:func:`library_argv`).
LIBRARY = "library"

#: Stands for no leg, no block, or no user, in the library form.
UNSET = "-"

#: How many arguments follow each form's word; the command line's are otto's own.
_TAKES = {CONTAINER: 3, LIBRARY: 7}

_USAGE = (
    "usage: python -m tests.conformance._login_child --mints <file> [--plant] "
    "(cli <argv...> | container <parent element> <container name> <output dir> | "
    "library <element> <term> <transfer> <leg or -> <block or -> <user or -> <output dir>)"
)


def _parse(argv: "list[str]") -> "tuple[Path, bool, str, list[str]]":
    """The mint file, whether to plant, the form and its arguments, from this wrapper's *argv*."""
    split = next((at for at, word in enumerate(argv) if word in (CLI, *_TAKES)), None)
    if split is None:
        raise SystemExit(_USAGE)
    own, form, rest_argv = argv[:split], argv[split], argv[split + 1 :]
    plant = "--plant" in own
    rest = [word for word in own if word != "--plant"]
    if len(rest) != 2 or rest[0] != "--mints":
        raise SystemExit(_USAGE)
    if len(rest_argv) != _TAKES.get(form, len(rest_argv)):
        raise SystemExit(_USAGE)
    return Path(rest[1]), plant, form, rest_argv


def _recorder(out: TextIO) -> "Callable[[str], None]":
    """A mint sink appending each id to *out* as one flushed line."""

    def record(session_id: str) -> None:
        out.write(f"{session_id}\n")
        out.flush()

    return record


def _logged_login(
    opener: "Callable[[], AbstractAsyncContextManager[BaseHost]]",
    output_dir: Path,
    as_user: "str | None" = None,
    user: "str | None" = None,
) -> None:
    """``login()`` on the host *opener* opens, naming *user* where one is given, and inside
    ``as_user(user=as_user)`` where one is given, its run written to *output_dir*: THE ONE
    SEQUENCE of both library forms.

    The module docstring gives the sequence. ``BaseHost.login`` returns nothing: no
    status of the remote shell comes back. So the exit status 0 says only that ``login()``
    raised nothing, and a caller learns that the login worked from what the terminal showed
    (a typed command answered), not from the status.
    """
    import asyncio

    from otto.invocation import installed_policy
    from otto.layout import make_run_dir
    from otto.logger import management
    from otto.session.logs import install_logging

    async def login() -> None:
        async with opener() as host:
            policy = installed_policy()
            if policy is None:
                raise RuntimeError("the host's opener installed no run policy")
            policy.output_dir = output_dir
            if as_user is None:
                await host.login(user=user)
                return
            async with host.as_user(user=as_user):
                await host.login(user=user)

    make_run_dir(output_dir)
    install_logging(output_dir=output_dir)
    try:
        asyncio.run(login())
    finally:
        management.reset()


def _container_login(parent: str, name: str, output_dir: Path) -> None:
    """:func:`_logged_login` on the running container *name* on *parent*.

    Imported here, not at the top, so the command-line form loads otto as its
    console script does.
    """
    from tests.conformance._container_cells import open_running

    _logged_login(partial(open_running, parent, name), output_dir)


def library_argv(
    resolved: "ResolvedCell",
    output_dir: Path,
    *,
    as_user: "str | None" = None,
    user: "str | None" = None,
) -> "list[str]":
    """The library form's arguments for a login on *resolved*, a base cell or a leg:
    what :func:`cell_at` finds it by, then the block's user, the user named and
    *output_dir*."""
    cell = resolved.cell
    where = [cell.element, cell.term, cell.transfer, resolved.leg or UNSET]
    return [*where, as_user or UNSET, user or UNSET, str(output_dir)]


def cell_at(element: str, term: str, transfer: str, leg: str) -> "ResolvedCell":
    """The bed cell of those coordinates, resolved again here, or its *leg* where one is
    named (:data:`UNSET` for the cell itself). Reaches no host.

    Raises:
        ValueError: the bed offers no such cell, or two
            (:func:`~tests.conformance._bed.resolved_bed_cell`), or the cell has no such leg.
    """
    from tests.conformance._bed import resolved_bed_cell
    from tests.conformance._entry import leg_of

    base = resolved_bed_cell(element, term, transfer)
    if leg == UNSET:
        return base
    found = leg_of(base, leg)
    if found is None:
        raise ValueError(f"the bed's cell {element}:{term}:{transfer} has no leg {leg!r}")
    return found


def _library_login(
    element: str, term: str, transfer: str, leg: str, block: str, user: str, output_dir: str
) -> None:
    """:func:`_logged_login` on the cell :func:`cell_at` finds, as :func:`library_argv` wrote
    its arguments."""
    resolved = cell_at(element, term, transfer, leg)
    as_user, named = (None if word == UNSET else word for word in (block, user))
    _logged_login(resolved.open_host, Path(output_dir), as_user, named)


def main() -> None:
    """Record the mints to the file, plant if asked, then run the login its form names."""
    mints, plant, form, rest = _parse(sys.argv[1:])
    # Open for the life of the process and never closed here: a mint made
    # while otto shuts down must still find the file open rather than raise
    # into the terminal being judged. The interpreter closes it at exit.
    out = mints.open("a")
    watch_mints(_recorder(out))
    if plant:
        from otto.host.shell_liveness import probe_markers

        probe_markers()
    if form == CONTAINER:
        parent, name, output_dir = rest
        _container_login(parent, name, Path(output_dir))
        return
    if form == LIBRARY:
        _library_login(*rest)
        return
    # The console script's own argv0. Under ``-m`` nothing is dropped from
    # ``sys.path`` by otto (its first entry is the working directory, not the
    # script's), so the checkout stays importable in the child.
    sys.argv = [str(OTTO_BIN), *rest]
    # Click names the program "python -m <package>.<argv0>" when ``__main__``
    # has a package, as it does under ``-m``; without one it names argv0, as
    # for the console script, so usage and error text match the binary's.
    sys.modules["__main__"].__package__ = None
    otto_main()


if __name__ == "__main__":
    sys.exit(main())
