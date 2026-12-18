"""``otto cache`` — inspect, clear, and prune otto's per-workspace caches.

Thin by design: every filesystem decision lives in
:mod:`otto.config.cache_maintenance` (walk, clear, prune -- see that module's
docstring for the safety argument), and this module is the Typer surface plus
presentation over it.

- ``otto cache info`` -- one table, one row per workspace under
  :func:`~otto.config.home.otto_home`, oldest cache first. Age and the
  "over threshold" count are read off each workspace's OLDEST cache file
  (:attr:`~otto.config.cache_maintenance.WorkspaceInfo.oldest_cache_mtime`),
  not the newest -- ``prune`` decides per FILE, so a workspace with one stale
  file and one fresh one is still something a prune would touch, and
  reporting the newest file's age alone would hide that.
- ``otto cache clear`` -- clears THIS workspace's cache files (the engine
  is :func:`~otto.config.cache_maintenance.clear_workspace` on
  :func:`~otto.config.home.workspace_home`) and the ``declared-lists/`` records
  of its projects (:func:`~otto.config.cache_maintenance.clear_declared`);
  ``--all`` clears every
  workspace's cache files regardless of age, and every record in the home's
  ``inventory-cache/``, ``lab-names/``, and
  ``declared-lists/``,
  via :func:`~otto.config.cache_maintenance.prune` with ``age_blind=True``.
  Either way, a workspace directory is removed only once emptying it of cache
  files leaves nothing behind -- an ``env/`` virtualenv always survives.
- ``otto cache prune`` -- removes cache files older than ``--age`` days
  (default :data:`~otto.config.cache_maintenance.DEFAULT_MAX_AGE_DAYS`,
  matching :func:`~otto.config.cache_maintenance.prune`'s own default) across
  every workspace, each ``lab-names/`` or ``inventory-cache/`` record older than that, and each
  ``declared-lists/`` record older than a day;
  ``--dry-run`` reports what would happen without touching the filesystem.

IMPORT DISCIPLINE: everything from ``otto.config.cache_maintenance`` and
``otto.config.home`` beyond the one small constant below is imported INSIDE
the verb that uses it, matching ``otto.cli.inventory``'s convention -- this
module is registered with a lazy ``"otto.cli.cache:cache_app"`` loader (see
``otto.cli.builtin_commands``), so none of it is paid until ``otto cache ...``
actually dispatches. ``DEFAULT_MAX_AGE_DAYS`` is the one exception: it has to
be resolvable at THIS module's def-time to serve as ``prune``'s ``--age``
default, and it costs nothing to import early -- ``cache_maintenance`` pulls
in stdlib only (see that module's own docstring).
"""

import time
from typing import TYPE_CHECKING, Annotated

import typer
from rich import box
from rich import print as rprint

from ..config.cache_maintenance import DEFAULT_MAX_AGE_DAYS

if TYPE_CHECKING:
    from pathlib import Path

    from ..config.cache_maintenance import MaintenanceReport
    from ..config.completion_cache import CollectChildState, InventoryDescription, SectionStatus
    from ..config.project import Project
    from ..config.user_settings import CacheSetting

cache_app = typer.Typer(
    name="cache",
    no_args_is_help=True,
    help="Inspect, clear, and prune otto's per-workspace caches.",
    context_settings={
        "help_option_names": ["-h", "--help"],
    },
)

_BYTE_UNITS = ((1024**3, "GB"), (1024**2, "MB"), (1024, "KB"))


def _fmt_bytes(n: int) -> str:
    for div, unit in _BYTE_UNITS:
        if n >= div:
            return f"{n / div:.1f}{unit}"
    return f"{n}B"


_AGE_UNITS = ((86400, "d"), (3600, "h"), (60, "m"))


def _fmt_age(seconds: float) -> str:
    whole = int(seconds)
    for div, unit in _AGE_UNITS:
        if whole >= div:
            return f"{whole // div}{unit}"
    return f"{whole}s"


def _print_removed(paths: "list[Path]", *, verb: str = "removed") -> None:
    """Print `clear`'s per-file report: one line per removed file, or "nothing to remove"."""
    if not paths:
        typer.echo("nothing to remove")
        return
    for f in paths:
        typer.echo(f"{verb} {f}")


def _report_removal(report: "MaintenanceReport") -> None:
    """Print a named-file removal, then name each file it could not remove and exit 1.

    Bare `clear` owes the user the truth: a file left in place is not
    "nothing to remove".
    """
    if report.files_removed or not report.failures:
        _print_removed(report.files_removed)
    for f in report.failures:
        typer.echo(f"could not remove {f}", err=True)
    if report.failures:
        raise typer.Exit(1)


def _cache_state_line(setting: "CacheSetting") -> str:
    """Return the ``cache: on|off (<source>)`` line `info` opens with and the verbs announce."""
    return f"cache: {'on' if setting.on else 'off'} ({setting.source})"


def _toggle(enabled: bool) -> None:
    """Run `enable` / `disable`: set the switch and announce it.

    Neither verb touches a workspace: off bypasses the cache, it deletes
    nothing (old files stay until `clear` / `prune`). A broken settings file
    or an unwritable home is the user's to fix, so it is one error line and
    exit 1, never a traceback.
    """
    from ..config.user_settings import set_cache_enabled, user_settings_path

    path = user_settings_path()
    try:
        setting = set_cache_enabled(enabled)
    except (ValueError, OSError) as e:
        # An OSError names a temporary file; the settings file is what the user must fix.
        typer.echo(str(e) if isinstance(e, ValueError) else f"{path}: {e}", err=True)
        raise typer.Exit(1) from e
    typer.echo(_cache_state_line(setting))
    typer.echo(str(path))


@cache_app.command("enable")
def enable() -> None:
    """Turn otto's cache on."""
    _toggle(True)


@cache_app.command("disable")
def disable() -> None:
    """Turn otto's cache off; old cache files stay until clear or prune."""
    _toggle(False)


def _print_prune_report(report: "MaintenanceReport", *, dry_run: bool) -> None:
    """Print the full maintenance-report summary: a line per file, then totals.

    Shared by `prune` and `clear --all` -- both run the same
    `cache_maintenance.prune` engine underneath, so both owe the caller the
    same signal: what was (or, under `dry_run`, would be) removed, whether
    any directory emptied out and went with it, and how many workspaces were
    kept and why. `clear`'s BARE form does not use this: `clear_workspace`
    never touches a directory or an age cutoff, so `dirs_removed` and both
    `retained_*` lists are always empty for it -- a per-file report
    (`_print_removed`) says everything there is to say.

    `dry_run` tenses EVERY clause that describes an action, not just the verb
    printed per file -- a bytes-freed total is exactly as hypothetical as the
    removal it was computed from, so it reads "would free", not "freed".
    """
    verb = "would remove" if dry_run else "removed"
    _print_removed(report.files_removed, verb=verb)

    freed = _fmt_bytes(report.bytes_freed)
    bytes_phrase = f"would free {freed}" if dry_run else f"{freed} freed"
    bits = [f"{len(report.files_removed)} file(s)", bytes_phrase]
    if report.dirs_removed:
        dir_verb = "would be removed" if dry_run else "removed"
        bits.append(f"{len(report.dirs_removed)} dir(s) {dir_verb}")
    # retained_young and retained_nonempty are DISJOINT (see MaintenanceReport's
    # docstring) -- a workspace is counted for exactly ONE cause below, never
    # both, which is what makes this why-split safe to render straight off the
    # two list lengths. The finer split the spec defers is INSIDE
    # retained_nonempty (env/ virtualenv vs. a file this process could not
    # delete) -- that one genuinely needs a report change, since
    # MaintenanceReport doesn't distinguish the two causes today.
    young_n = len(report.retained_young)
    nonempty_n = len(report.retained_nonempty)
    kept = young_n + nonempty_n
    if kept:
        why = []
        if young_n:
            why.append(f"{young_n} young")
        if nonempty_n:
            why.append(f"{nonempty_n} non-empty")
        bits.append(f"{kept} workspace(s) kept: {', '.join(why)}")
    typer.echo(", ".join(bits))


@cache_app.command("info")
def info() -> None:
    """List every workspace's cache footprint, oldest cache first."""
    from rich.table import Table

    from ..config.cache_maintenance import iter_workspaces
    from ..config.user_settings import cache_enabled
    from ..console import id_column, literal_cell
    from ..home_root import home_from_env, otto_home

    typer.echo(_cache_state_line(cache_enabled()))
    home = otto_home()
    # Asks the one reader of OTTO_HOME whether it decided the home (an empty
    # OTTO_HOME counts as unset there, as it does for otto_home()), rather than
    # a parallel presence-in-environ check that could drift from it.
    origin = "from $OTTO_HOME" if home_from_env() is not None else "default"
    typer.echo(f"home: {home} ({origin})")

    workspaces = iter_workspaces(home)
    if not workspaces:
        typer.echo("no cached workspaces")
        _print_this_workspace()
        return

    now = time.time()
    table = Table(box=box.ROUNDED)
    id_column(table, "key")
    table.add_column("cache size", justify="right")
    table.add_column("cache age", justify="right")
    table.add_column("env?")
    table.add_column("extra entries", justify="right")

    total_bytes = 0
    over_threshold = 0
    for ws in workspaces:
        total_bytes += ws.cache_bytes
        # The OLDEST file, not the newest: `prune` decides per file, so a
        # workspace with one fresh cache file and one stale one is still
        # something a prune would act on. Reporting the newest file's age
        # here would under-report what "over threshold" actually means.
        if ws.oldest_cache_mtime is None:
            age_cell = "—"
        else:
            age = now - ws.oldest_cache_mtime
            age_cell = _fmt_age(age)
            if age > DEFAULT_MAX_AGE_DAYS * 86400:
                over_threshold += 1
        table.add_row(
            literal_cell(ws.key),
            _fmt_bytes(ws.cache_bytes),
            age_cell,
            "yes" if ws.has_env else "",
            str(ws.extra_entries),
        )
    rprint(table)
    typer.echo(
        f"{len(workspaces)} workspace(s), {_fmt_bytes(total_bytes)} total, "
        f"{over_threshold} older than {DEFAULT_MAX_AGE_DAYS:g}d"
    )
    _print_this_workspace()


_SECTION_STATE_HEAD = {
    "fresh": "fresh — TAB is served from it",
    "stale": "stale — a key file changed since it was written",
    "expired": "expired — older than its TTL",
    "tainted": (
        "tainted — written while startup reported errors, so it is never served: "
        "every TAB runs the full load until the error is fixed"
    ),
    "outdated": "outdated — written by an older otto",
    "unreadable": "unreadable — corrupt",
    "missing": "missing — no entry yet",
}


def _section_state_text(status: "SectionStatus", inventory: "InventoryDescription") -> str:
    """Word the `completion names` line: the standing, and what happens next — truthfully.

    "The next TAB rebuilds it" holds only while an entry CAN be written. A
    broken declaration, or an inventory that cannot report freshness, makes
    the digest ephemeral so nothing is stored (completion_cache R18): the
    standing then stays whatever it is until the inventory is fixed, and the
    line says so rather than promising a write that cannot happen.
    """
    text = _SECTION_STATE_HEAD.get(status.state, status.state)
    if status.state not in ("fresh", "tainted"):
        if inventory.blocker is not None:
            text += f"; nothing is written while the inventory {inventory.blocker}"
        elif status.state == "missing":
            text += "; any TAB or otto command writes one"
        else:
            text += "; the next TAB rebuilds it"
    if status.generated_at is not None and status.state in ("fresh", "stale"):
        text += f" (written {_fmt_age(time.time() - status.generated_at)} ago)"
    return text


def _docker_observed_text(projects: "list[Project]") -> str:
    """Word the `docker observed` line: hosts whose last-seen docker names are still vouched for."""
    from ..config.completion_cache import read_docker_observed, read_docker_observed_hosts

    observed = {h: read_docker_observed(projects, h) for h in read_docker_observed_hosts(projects)}
    with_images = [h for h, s in observed.items() if s.image_refs]
    with_containers = [h for h, s in observed.items() if s.container_names]
    parts = []
    if with_images:
        parts.append(f"images on {', '.join(with_images)}")
    if with_containers:
        parts.append(f"containers on {', '.join(with_containers)}")
    return "; ".join(parts) if parts else "nothing observed"


def _collect_child_text(state: "CollectChildState") -> str:
    """Word the `collect child` line: whether one runs, and whether one may start."""
    if state.lock_age is None:
        text = "idle"
    elif state.lock_is_stale:
        text = (
            f"none running; its lock is {_fmt_age(state.lock_age)} old, left by one that died, "
            "and the next one takes it over"
        )
    else:
        text = f"running (it took the lock {_fmt_age(state.lock_age)} ago)"
    if state.cooling_down and state.cooldown_age is not None:
        from ..config.completion_cache import COLLECT_COOLDOWN_SECONDS

        left = max(COLLECT_COOLDOWN_SECONDS - state.cooldown_age, 0)
        cooling = (
            f"cooling down — the last one failed {_fmt_age(state.cooldown_age)} ago "
            f"({state.cooldown_reason or 'no reason recorded'}); "
            f"none starts for another {_fmt_age(left)}"
        )
        text = cooling if text == "idle" else f"{text}; {cooling}"
    return text


def _print_this_workspace() -> None:
    """Explain what completion offers for the CURRENT workspace, and what it left out.

    The outlet for completion's best-effort contract (``otto.labs.drops``): a
    TAB never warns, so this is where "why does my host not complete" gets
    answered — the section's standing, the inventory as completion resolves
    it, the lab files each source read, the hosts the cache offers and every
    entry the enumeration dropped, with its reason. Reads the ``names``
    entry whatever its standing: a stale entry still records the LAST
    enumeration, which is what the question is about.

    The ``shim`` line is the SAME validator the console script runs on a TAB,
    so it says whether the next TAB is answered without loading otto and, if
    not, the exact reason (a stale key file, an opaque inventory, an expired
    or tainted entry). It touches the marker like a TAB does. The ``test
    names`` line runs the checks a test-name TAB adds (each project's test
    table and its ``env``, a few ``stat`` calls whatever the corpus size):
    served, with when the tables were last checked and when the next check
    is due, or handed over to a seed, and why. The ``collect child`` line is
    that check's lock and cooldown: a detached child fails silently, and
    this is where its failure shows.

    Nothing to say without a workspace (no ``OTTOPATH``, no project): the
    home-wide listing above already covered the rest.
    """
    from .._shim_complete import inspect_shim, inspect_tests
    from ..config.completion_cache import (
        _cache_path,
        collect_child_state,
        describe_inventory,
        inspect_section,
    )
    from ..config.home import workspace_key
    from ..config.project import discover

    projects = discover().projects
    if not projects:
        return
    status = inspect_section(projects, "names")
    inventory = describe_inventory(projects)
    typer.echo(f"this workspace: {workspace_key([r.root for r in projects])}")
    typer.echo(f"  completion names: {_section_state_text(status, inventory)}")
    cache_path = _cache_path()  # None only when the cache is off
    shim_text = inspect_shim(cache_path) if cache_path is not None else "handing over — cache off"
    typer.echo(f"  shim: {shim_text}")
    tests_text = inspect_tests(cache_path) if cache_path is not None else "handing over — cache off"
    typer.echo(f"  test names: {tests_text}")
    typer.echo(f"  collect child: {_collect_child_text(collect_child_state())}")
    typer.echo(f"  docker observed: {_docker_observed_text(projects)}")
    typer.echo(f"  inventory: {inventory.text}")
    from ..config.cache_sections import describe_lab_sources
    from ..host.os_profile import ProfileContext

    profiles = ProfileContext.from_projects(projects=projects)
    for project in projects:
        for label, files in describe_lab_sources(project, profiles=profiles):
            typer.echo(f"  lab files ({label}): {files}")
    payload = status.payload
    if payload is None:
        typer.echo("  hosts offered: unknown — no entry to read")
        return
    raw_hosts = payload.get("hosts")
    hosts = [str(h) for h in raw_hosts] if isinstance(raw_hosts, list) else []
    offered = f"  hosts offered: {len(hosts)}"
    typer.echo(f"{offered} — {' '.join(hosts)}" if hosts else offered)
    raw_drops = payload.get("host_drops")
    drops = raw_drops if isinstance(raw_drops, list) else []
    if not drops:
        typer.echo("  dropped: none")
        return
    typer.echo(f"  dropped: {len(drops)} — not offered, and why:")
    for drop in drops:
        if not isinstance(drop, dict):
            continue
        typer.echo(f"    [{drop.get('project')}] {drop.get('where')}: {drop.get('reason')}")
        if drop.get("timed_out") is True and status.state == "fresh":
            # The TTL the writer stored for this entry, capped because of this drop.
            # Only a fresh entry is being served, so only it carries the promise.
            typer.echo(
                f"      a deadline: this answer is served for at most {_fmt_age(status.ttl)}, "
                "then a TAB asks again"
            )


@cache_app.command("clear")
def clear(
    all_workspaces: Annotated[
        bool,
        typer.Option(
            "--all",
            help="Clear every workspace's cache files, not just this one's, "
            "and all inventory snapshots, lab names and declared lists.",
        ),
    ] = False,
) -> None:
    """Clear this workspace's cache files and declared lists; `--all` clears every workspace's too.

    Bare, this never removes the workspace directory itself; it also removes the
    home's `declared-lists/` records (each rendered products or dev tools list)
    of this workspace's projects. `--all` clears every workspace's cache files
    regardless of age, and every record in the home's `inventory-cache/`, `lab-names/` (each scoped
    jsonnet source's last known lab names) and `declared-lists/`, and removes a
    workspace directory once it is empty; an `env/` virtualenv always keeps its
    directory.
    """
    # Developer note: bare keeps the workspace directory because it must exist
    # regardless of what else lives in it.
    if all_workspaces:
        from ..config.cache_maintenance import prune as run_prune
        from ..config.home import otto_home

        report = run_prune(otto_home(), age_blind=True)
        # The full summary, not just the per-file lines: `--all` can rmdir a
        # workspace directory outright, and printing only `files_removed`
        # left that with zero signal -- a directory can vanish and the
        # operator is never told.
        _print_prune_report(report, dry_run=False)
    else:
        from ..config.cache_maintenance import clear_declared, clear_workspace
        from ..config.home import otto_home, workspace_home
        from ..models.settings import OttoEnvSettings

        report = clear_workspace(workspace_home())
        clear_declared(otto_home(), OttoEnvSettings().ottopath, report=report)
        _report_removal(report)


@cache_app.command("prune")
def prune(
    age: Annotated[
        float,
        typer.Option(
            "--age",
            help=f"Cache files older than this many days are pruned "
            f"(default {DEFAULT_MAX_AGE_DAYS:g}); declared lists go after one day.",
        ),
    ] = DEFAULT_MAX_AGE_DAYS,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Report what would be pruned without removing anything."),
    ] = False,
) -> None:
    """Remove cache files, inventory snapshots and lab names older than --age days.

    A `lab-names/` record (a scoped jsonnet source's last known lab names)
    or an inventory snapshot ages like a cache file. A `declared-lists/` record (a
    rendered products or dev tools list) goes after one day, or after --age
    when that is shorter.
    """
    from ..config.cache_maintenance import prune as run_prune
    from ..config.home import otto_home

    report = run_prune(otto_home(), max_age_days=age, dry_run=dry_run)
    _print_prune_report(report, dry_run=dry_run)
