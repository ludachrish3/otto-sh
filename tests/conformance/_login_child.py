"""Run otto's ``login`` with every marker id it mints written to a file.

    python -m tests.conformance._login_child --mints <file> [--plant] cli <otto argv...>
    python -m tests.conformance._login_child --mints <file> [--plant] container \\
        <parent element> <container name> <output dir>

A ``login`` runs in a process of its own, on a pseudo-terminal, so the ids its
sessions mint are not the test process's. This wrapper installs the same
recorder the test process uses (``_mints.watch_mints``) with a sink that
appends each id and a newline to *file* in one flushed write, then runs otto
exactly as its console script does; otto's ``SystemExit`` is the process's.
``_login_capture.read_mints`` reads the file back.

Ahead of otto's entry point it imports the mint watch (``_mints``, which
loads otto's frame module and ``otto.host.shell_liveness`` with what they
import) and, only under ``--plant``, the product's mint; the container form's
own imports wait for it to be chosen. otto's other modules load in the order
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

With ``--plant`` one marker is minted through the product's own mint before
otto starts, so its id is the file's first line. It is used for nothing here:
a control makes it appear and proves the capture sees it.
"""

import sys
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

from otto._shim import main as otto_main
from tests._fixtures.paths import OTTO_BIN
from tests.conformance._mints import watch_mints

#: The word that ends this wrapper's own arguments in the command-line form; otto's follow it.
CLI = "cli"

#: The word that ends them in the container form; the container's three follow it.
CONTAINER = "container"

_USAGE = (
    "usage: python -m tests.conformance._login_child --mints <file> [--plant] "
    "(cli <argv...> | container <parent element> <container name> <output dir>)"
)


def _parse(argv: "list[str]") -> "tuple[Path, bool, str, list[str]]":
    """The mint file, whether to plant, the form and its arguments, from this wrapper's *argv*."""
    split = next((at for at, word in enumerate(argv) if word in (CLI, CONTAINER)), None)
    if split is None:
        raise SystemExit(_USAGE)
    own, form, rest_argv = argv[:split], argv[split], argv[split + 1 :]
    plant = "--plant" in own
    rest = [word for word in own if word != "--plant"]
    if len(rest) != 2 or rest[0] != "--mints":
        raise SystemExit(_USAGE)
    if form == CONTAINER and len(rest_argv) != 3:
        raise SystemExit(_USAGE)
    return Path(rest[1]), plant, form, rest_argv


def _recorder(out: TextIO) -> "Callable[[str], None]":
    """A mint sink appending each id to *out* as one flushed line."""

    def record(session_id: str) -> None:
        out.write(f"{session_id}\n")
        out.flush()

    return record


def _container_login(parent: str, name: str, output_dir: Path) -> None:
    """``login()`` on the running container *name* on *parent*, its run written to *output_dir*.

    The module docstring gives the sequence. Imported here, not at the top,
    so the command-line form loads otto as its console script does.

    ``BaseHost.login`` returns nothing: no status of the remote shell comes
    back. So this form's exit status 0 says only that ``login()`` raised
    nothing, and a caller learns that the login worked from what the
    terminal showed (a typed command answered), not from the status.
    """
    import asyncio

    from otto.invocation import installed_policy
    from otto.layout import make_run_dir
    from otto.logger import management
    from otto.session.logs import install_logging
    from tests.conformance._container_cells import open_running

    async def login() -> None:
        async with open_running(parent, name) as host:
            policy = installed_policy()
            if policy is None:
                raise RuntimeError("the container's opener installed no run policy")
            policy.output_dir = output_dir
            await host.login()

    make_run_dir(output_dir)
    install_logging(output_dir=output_dir)
    try:
        asyncio.run(login())
    finally:
        management.reset()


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
