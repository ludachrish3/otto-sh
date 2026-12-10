"""First-party top-level command registrations — otto's own composition list.

The direct analog of the backend registries' ``_register_builtin_*``
functions: otto's seventeen subcommand groups travel the same public
:func:`~otto.cli.registry.register_cli_command` path a third-party plugin
uses, with lazy ``"module:attr"`` loaders so nothing imports until dispatch.
Every one is scoped by omission except the five that act on no project's
scope (``init``, ``env``, ``cache``, ``skill`` and ``log``), which say
``scoped=False``. ``lab`` is scoped too, but its ``render`` and ``explain``
verbs opt out per leaf.

:mod:`otto.cli.registry` calls :func:`register_builtin_commands` as it loads,
so importing the registry lists every built-in. The dependency runs one way at
import time: this module imports nothing at module scope, and reaches the
registry only when the function runs.
"""


def register_builtin_commands() -> None:
    """Register otto's built-in subcommand groups (idempotent)."""
    from .registry import CLI_COMMANDS, register_cli_command

    if "init" in CLI_COMMANDS:
        return
    register_cli_command(
        "init",
        "otto.cli.init:init_command",
        help="Scaffold a new otto project or validate an existing one.",
        lab_free=True,
        output_dir=False,
        gate=False,
        # Unscoped: the doctor checks every project and every lab source,
        # whatever the active projects declare.
        scoped=False,
        # The body owns -n: `--migrate-declared` previews what it would write,
        # and every other `otto init -n` stops before scaffolding anything
        # (otto.cli.invoke.stop_dry_run), exactly as the seam stopped it.
        dry_run_preview=True,
    )
    register_cli_command(
        "env",
        "otto.cli.env:env_app",
        help="Create and maintain this workspace's orchestration environment.",
        lab_free=True,
        output_dir=False,
        gate=False,
        # Unscoped: the environment serves every project in the workspace.
        scoped=False,
        # F5: deliberately NO dry_run_preview. The lab-free dry-run seam stops
        # `otto env create -n` before the body and exits 0 -- creating nothing.
        # Opting out of that seam would let -n build a venv. (`otto init` opts
        # out, and its body keeps the same guarantee itself.)
    )
    register_cli_command(
        "host",
        "otto.cli.host:host_app",
        help="Run commands and transfer files on the lab hosts in this run's scope.",
    )
    register_cli_command(
        "cache",
        "otto.cli.cache:cache_app",
        help="Inspect, clear, and prune otto's per-workspace caches.",
        # Settings-only, like reservation/inventory/schema: every verb acts
        # purely on the filesystem under OTTO_HOME, never a lab or a live
        # host, and produces no output-dir artifacts of its own (a report
        # goes to stdout). output_dir=False is not just documentation here --
        # left at the True default, `otto cache clear` would create an
        # output directory in the course of freeing disk space.
        lab_free=True,
        output_dir=False,
        gate=False,
        # Unscoped: the caches hold every project's and every lab's entries.
        scoped=False,
    )
    register_cli_command(
        "run",
        "otto.cli.run:run_app",
        help="Run a registered instruction on the lab.",
        # Every leaf under `otto run` must be `async def`. @instruction checks
        # its own callers, but a directly-registered InstructionEntry, an
        # @run_app.command(), or a sub-group added with add_typer all reach
        # here without passing it; this covers them at invocation.
        async_leaves=True,
    )
    register_cli_command(
        "test",
        "otto.cli.test:test_app",
        help="Run tests by name, by marker expression, or all of them.",
    )
    register_cli_command(
        "docker",
        "otto.cli.docker:docker_app",
        help="Build images and deploy use-case stacks on docker-capable lab hosts.",
        # Gated like host/run/test: every verb that contacts a docker host runs
        # the reservation gate first. A verb that reads only configuration
        # (`use-cases`) opts out per-leaf with `__cli_gate__ = False`.
    )
    register_cli_command(
        "link",
        "otto.cli.link:link_app",
        help="Inspect and impair the lab's static links.",
        # Short-lived host-touching group like tunnel: no per-invocation
        # output directory of its own.
        output_dir=False,
        # Owns its own dry run (spec §2), same terms as tunnel: `link impair -n`
        # resolves placements and directions from configuration, prints the
        # exact `tc` command lines it would issue, names the lockout refusals it
        # could not make, and `_exec` raises `LinkNotMeasuredError` rather than
        # letting a device fact be invented. That preview is the reason the
        # flag exists.
        dry_run_preview=True,
        # Uses the lab, yet offers no registered options class's flags: its
        # verbs drive the lab's own wiring, not a project's code.
        accepts_options=False,
    )
    register_cli_command(
        "tunnel",
        "otto.cli.tunnel:tunnel_app",
        help="Create, list, and remove host-resident bidirectional tunnels.",
        # Short-lived like reservation: discovery/teardown touch hosts (and are
        # reservation-gated, like host/run/test) but the group needs no
        # per-invocation output directory of its own.
        output_dir=False,
        # Owns its own dry run (spec §2): every tunnel verb already
        # short-circuits at the device boundary on `is_dry_run()` and renders a
        # `DryRunPlan` (`would:` / `not checked:`), and the two `_device_*`
        # funnels raise `TunnelNotMeasuredError` if anything tries to read a
        # device fact anyway. Stopping at the seam would replace that plan with
        # the generic block and delete the shipped preview.
        dry_run_preview=True,
        # Uses the lab, yet offers no registered options class's flags: its
        # verbs drive the lab's own wiring, not a project's code.
        accepts_options=False,
    )
    register_cli_command(
        "monitor",
        "otto.cli.monitor:monitor_app",
        help="Launch an interactive performance dashboard.",
        # monitor opens its lab per-branch: reviewing a saved `<source>` export
        # reads a local file and never touches live hardware or a lab, so it is
        # both gate-exempt and lab-free by design, while `--live` collection
        # still requires a lab and the gate, and runs the one shared live-lab
        # opening (otto.cli.invoke.open_live_lab: session, lab, refusals, gate)
        # that command_preamble runs for every other command. Uniform gate=True/lab_free=False
        # here would gate/lab-require the review branch too, which is a
        # behavior regression — and was, in fact, exactly the bug this
        # lab_free=True fixed (review mode hard-required --lab despite never
        # touching a lab).
        gate=False,
        lab_free=True,
    )
    register_cli_command(
        "cov",
        "otto.cli.cov:cov_app",
        help="Generate coverage reports from otto test --cov output.",
        # Standard per-invocation output dirs apply to `cov get` and `cov
        # report`; `clean` opts out per-leaf via its `__cli_output_dir__`
        # marker in otto/cli/cov.py. `get` and `clean` reach lab hosts and are
        # gated; `report` is local and opts out via `__cli_gate__ = False`.
    )
    register_cli_command(
        "reservation",
        "otto.cli.reservation:reservation_app",
        help="Inspect and verify lab reservations.",
        # Reservation queries need the backend + identity (project settings), not
        # the lab, and never a live host: `whoami` runs with no lab at all;
        # `check` loads the lab itself — lazily, loudly — because the lab
        # defines the required-resource list.
        lab_free=True,
        output_dir=False,
        gate=False,
    )
    register_cli_command(
        "inventory",
        "otto.cli.inventory:inventory_app",
        help="Inspect, export and diff the configured host inventory.",
        # Settings-only, like reservation: spec §8 resolves the process
        # inventory from the active projects' [inventory] tables and the user
        # settings file, never from a lab, and no verb touches a host or
        # writes to the inventory.
        lab_free=True,
        output_dir=False,
        gate=False,
    )
    register_cli_command(
        "lab",
        "otto.cli.lab:lab_app",
        help="List, show and inspect labs.",
        # Settings-only, like inventory: `list` and `render` need no lab, and
        # no verb touches a host, so the group needs no --lab, no reservation
        # gate and no output directory. A verb that reads a lab loads it
        # itself: `show` from its positional LAB or root -l, `explain` from -l.
        # Lab-free, so no verb accepts registered options, as a positional-LAB
        # verb must not (`install_lab_selection`).
        lab_free=True,
        output_dir=False,
        gate=False,
        # Scoped by omission, decided per verb: `render` and `explain` are
        # unscoped (`SCOPED_ATTR = False` in otto.cli.lab) because they
        # diagnose what every source makes of its files, whatever the active
        # projects declare; every other `lab` verb is scoped.
    )
    register_cli_command(
        "schema",
        "otto.cli.schema:schema_app",
        help="Export JSON Schema for lab.json / settings.toml / reservations / inventory.",
        lab_free=True,
        output_dir=False,
        gate=False,
    )
    register_cli_command(
        "skill",
        "otto.cli.skill:skill_app",
        help="Install otto's agent skills into a project for AI coding agents.",
        # Installs files the wheel ships: no lab, no host, no output directory.
        # The console entry answers `otto skill` before any project loads
        # (otto._shim); this registration is what lists it in `otto --help`.
        lab_free=True,
        output_dir=False,
        gate=False,
        # Unscoped: it reads no project's configuration at all.
        scoped=False,
    )
    register_cli_command(
        "log",
        "otto.cli.log:log_app",
        help="Work on the log files of a run that has ended.",
        # Reads a run directory and writes one file in it: no lab, no host,
        # and no output directory of its own (it is given one).
        lab_free=True,
        output_dir=False,
        gate=False,
        # Unscoped: a run's log files belong to no project's configuration.
        scoped=False,
    )


def builtin_command_names() -> list[str]:
    """Return the first-party command names, in the order ``otto --help`` lists them.

    The names :func:`register_builtin_commands` itself registered, by ORIGIN,
    never a hand-typed list that drifts the moment a group is added, renamed
    or removed. Not every name in the registry: a third-party plugin — or a
    test that registered one in the same process — is not a first-party
    group. Registers the built-ins first (idempotent), so the answer does not
    depend on who imported the registry before.
    """
    from .registry import CLI_COMMANDS

    register_builtin_commands()
    return [name for name in CLI_COMMANDS.names() if CLI_COMMANDS.origin(name=name) == __name__]
