"""``otto log`` — work on the log files of a run that has already ended.

One verb today: ``otto log sort <output_dir>`` rebuilds a run directory's
``synchronous.log`` from its ``verbose.log``. A run writes that file itself
as it closes its log files; a run that crashed or was killed never got
there, and this is how its log is regrouped afterwards.

Thin by design: :func:`otto.logger.synchronous.write_synchronous_log` builds
the file for both, so the two give the same file from the same
``verbose.log``. This module is the Typer surface and the error lines.

It reads a directory and writes one file in it: no lab, no host, no project
and no output directory of its own.
"""

from pathlib import Path
from typing import Annotated

import typer

log_app = typer.Typer(
    name="log",
    no_args_is_help=True,
    help="Work on the log files of a run that has ended.",
    context_settings={
        "help_option_names": ["-h", "--help"],
    },
)


@log_app.callback()
def _log() -> None:
    """Work on the log files of a run that has ended."""


@log_app.command("sort")
def sort(
    output_dir: Annotated[
        Path,
        typer.Argument(
            help="The run's output directory: the one that holds verbose.log.",
            show_default=False,
        ),
    ],
) -> None:
    """Rebuild a run's synchronous.log: its verbose.log, grouped by host instead of by time.

    A run writes synchronous.log as it ends. Use this for a run that crashed
    or was killed before that; it replaces a synchronous.log already there.
    """
    from ..layout import VERBOSE_LOG
    from ..logger.synchronous import write_synchronous_log

    if not output_dir.is_dir():
        typer.echo(f"{output_dir}: not a directory", err=True)
        raise typer.Exit(1)
    if not (output_dir / VERBOSE_LOG).is_file():
        typer.echo(f"{output_dir}: no {VERBOSE_LOG} here; name a run's output directory", err=True)
        raise typer.Exit(1)
    try:
        written = write_synchronous_log(output_dir.resolve())
    except OSError as e:
        typer.echo(f"{output_dir}: {e}", err=True)
        raise typer.Exit(1) from e
    typer.echo(str(written))
