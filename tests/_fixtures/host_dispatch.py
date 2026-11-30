"""Drive ``otto --lab x -R host <id> <command>`` over a real lab of the given hosts.

:func:`invoke_host` is the one host-dispatch harness of the CLI tests. The lab
build is patched to a ``Lab`` holding *hosts* (keyed by id), and bootstrap to
*projects*; nothing patches ``otto.fleet.get_host`` or the host-class lookup,
so the id the command line names is looked up for real: an id the lab does
not hold gets today's "No host with ID", and a project host class gets its
own verb menu. The CLI session and the output directory are patched away, so
nothing is written and no host is dialled beyond what its own session does.
"""

import contextlib
import contextvars
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import typer
from typer.testing import CliRunner

if TYPE_CHECKING:
    from click.testing import Result

    from otto.config.project import Project
    from otto.host import Host

LAB_ARGV = ["--lab", "x"]
"""The lab an invocation selects when its words name none."""

_LAB_WORDS = ("-l", "--lab")


def invoke_host(
    monkeypatch: Any,
    hosts: "Mapping[str, Host]",
    argv: "list[str]",
    *,
    projects: "Sequence[Project]" = (),
    entry: bool = False,
) -> "Result":
    """Run ``otto --lab x -R <argv>`` over a lab holding *hosts*, and return the result.

    *argv* follows ``-R`` (the reservation check skipped): root options such
    as ``-n``, ``--probe`` or ``-E a``, then ``host``, the host id and the
    command with its words, so ``["host", "r1", "install", "--debug-level",
    "3"]``. ``--lab x`` goes first unless *argv* names a lab itself
    (``-l alpha1``, for a selection); whatever it names, the lab built is
    named so and holds *hosts*, each under its key and stamped as read from
    it. Bootstrap answers with *projects*, and that result is published as a
    finished composition's is.

    With *entry*, the run goes through ``otto.cli.main.entry()``, the console
    script, so its boundary renders a failure as the user sees it (an
    ``error:`` line, exit 1) and the startup findings are printed; otherwise
    through ``otto.cli.main.app``.
    """
    from otto.cli.main import app
    from otto.inventory import InventoryView
    from otto.labs.loader import Lab
    from otto.session.lab import BuiltLab
    from tests._fixtures.bootstrap_seam import install_composed, patch_bootstrap

    install_composed(monkeypatch, patch_bootstrap(monkeypatch, list(projects)))

    def build(projects: Any, labs: "list[str]", **_kw: Any) -> BuiltLab:
        for host in hosts.values():
            host.source_lab = labs[0]  # as a lab load stamps each host it reads
        lab = Lab(name="+".join(labs), component_names=list(labs), hosts=dict(hosts))
        return BuiltLab(lab=lab, view=InventoryView.of_default(inventory=None))

    monkeypatch.setattr("otto.session.lab.build_lab_and_view", build)
    names_a_lab = any(w in _LAB_WORDS or w.startswith("--lab=") for w in argv)
    words = [*([] if names_a_lab else LAB_ARGV), "-R", *argv]
    with contextlib.ExitStack() as stack:
        stack.enter_context(patch("otto.cli.invoke.ensure_cli_session"))
        stack.enter_context(patch("otto.logger.management.create_output_dir"))
        if not entry:
            return CliRunner().invoke(app, words)
        return _through_entry(monkeypatch, words)


def _through_entry(monkeypatch: Any, words: "list[str]") -> "Result":
    """Run ``otto <words>`` through the console script's ``entry()``, in a fresh context."""
    wrapper = typer.Typer()

    @wrapper.command()
    def otto_entry() -> None:
        from otto.cli.main import entry

        entry()

    monkeypatch.setattr("sys.argv", ["otto", *words])
    return contextvars.Context().run(CliRunner().invoke, wrapper, [])
