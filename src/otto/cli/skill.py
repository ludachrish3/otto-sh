"""otto skill — install otto's agent skills into a project for AI coding agents.

Commands:
    otto skill install [--claude] [--path DIR] [--check]

The skills ship in otto's wheel; :mod:`otto._agent_skills` owns the copy, the
links and the check, and this module only parses arguments and prints.

The console entry (:mod:`otto._shim`) answers ``otto skill ...`` through
:func:`run_standalone`, before the full CLI and its project bootstrap load, so
a bad ``OTTOPATH`` or a project that fails to load never stops it, and no
project code is imported. The same app is registered as a built-in command, so
``otto --help`` lists it. :mod:`otto._agent_skills` is imported only when a
command runs, so a help screen loads this module alone.
"""

from pathlib import Path
from typing import Annotated, NoReturn

import typer

_HELP = "Install otto's agent skills into a project for AI coding agents."

HINT = (
    "For agents that load no skills on their own, add to their instructions: "
    "for otto work, read .agents/skills/<name>/SKILL.md"
)
"""Printed after an install: the one line for a harness that discovers no skills."""


def _no_project_note(path: Path) -> str:
    """Return the note an install into a directory with no ``.otto/`` prints."""
    return (
        f"note: no otto project found in {path.absolute()} (it has no .otto/); "
        "installed the skills anyway"
    )


skill_app = typer.Typer(
    name="skill",
    no_args_is_help=True,
    help=_HELP,
    # Run standalone by the shim, Typer would otherwise offer its own
    # completion installer, which the root path does not.
    add_completion=False,
    pretty_exceptions_enable=False,
    context_settings={
        "help_option_names": ["-h", "--help"],
    },
)


@skill_app.callback()
def skill_callback() -> None:
    """Install otto's agent skills into a project for AI coding agents."""


@skill_app.command("install")
def install(
    claude: Annotated[
        bool,
        typer.Option(
            "--claude",
            help="Also link each skill into .claude/skills/, where Claude Code looks.",
        ),
    ] = False,
    path: Annotated[
        Path, typer.Option("--path", file_okay=False, help="Project root to operate on.")
    ] = Path(),
    check: Annotated[
        bool,
        typer.Option(
            "--check",
            help="Write nothing; exit 1 naming each skill (or link) that differs.",
        ),
    ] = False,
) -> None:
    """Copy otto's agent skills into .agents/skills/ under the project root.

    Each skill is reported as installed, upgraded (it differed from this otto's
    version) or unchanged. Anything in the way that otto did not install, such
    as a skill of your own with the same name, is refused before anything is
    written.
    """
    from .._agent_skills import SkillInstallError, install_skills

    try:
        if check:
            _check(path, claude=claude)
        else:
            for report in install_skills(path, claude=claude):
                typer.echo(f"{report.outcome}  {report.name}")
            if not (path / ".otto").is_dir():
                typer.echo(_no_project_note(path), err=True)
            typer.echo(HINT)
    except SkillInstallError as e:
        typer.echo(f"error: {e}", err=True)
        raise SystemExit(1) from None


def _check(path: Path, *, claude: bool) -> None:
    """Print each problem as ``<kind>  <name>  <path>`` and exit 1, or say all match."""
    from .._agent_skills import SKILL_NAMES, check_skills

    problems = check_skills(path, claude=claude)
    for problem in problems:
        typer.echo(f"{problem.kind}  {problem.name}  {problem.path}")
    if problems:
        raise SystemExit(1)
    typer.echo(f"all {len(SKILL_NAMES)} skills match this otto's own")


def run_standalone(argv: list[str]) -> NoReturn:
    """Run ``otto skill`` with *argv* (the words after ``skill``), then exit.

    The console entry's bypass: nothing of the full CLI, and no project, loads.
    """
    skill_app(args=argv, prog_name="otto skill")
    # Click's standalone mode always exits; this keeps the contract if it ever does not.
    raise SystemExit(0)
