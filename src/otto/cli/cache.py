"""``otto cache`` — inspect, clear, and prune otto's per-workspace caches.

Thin by design: every filesystem decision lives in
:mod:`otto.config.cache_maintenance` (walk, clear, prune -- see that module's
docstring for the safety argument), and this module is the Typer surface plus
presentation over it.

- ``otto cache info`` -- one table, one row per workspace under
  :func:`~otto.config.home.otto_home`, oldest cache first. Age and the
  "over threshold" count are read off each workspace's OLDEST cache (a file,
  or an installation's directory of sub-caches;
  :attr:`~otto.config.cache_maintenance.WorkspaceInfo.oldest_cache_mtime`),
  not the newest -- ``prune`` decides per cache, so a workspace with one stale
  cache and one fresh one is still something a prune would touch, and
  reporting the newest one's age alone would hide that. Then THIS workspace:
  which installation's records directory it reads, a line per completion
  sub-cache (:func:`otto.subcache.describe`: present,
  age, TTL, last check, last stale reason, build time, last failed build)
  and whether its refresher runs, read from the records alone.
- ``otto cache clear`` -- clears THIS workspace's caches (the engine
  is :func:`~otto.config.cache_maintenance.clear_workspace` on
  :func:`~otto.config.home.workspace_home`: its sub-caches, the one-file
  cache's leftovers and the remote cache) and the ``declared-lists/`` records
  of its projects (:func:`~otto.config.cache_maintenance.clear_declared`);
  ``--all`` clears every
  workspace's caches regardless of age, and every record in the home's
  ``inventory-cache/``,
  ``lab-names/`` (:data:`~otto.config.cache_maintenance.LAB_NAMES_DIRNAME`) and
  ``declared-lists/``,
  via :func:`~otto.config.cache_maintenance.prune` with ``age_blind=True``.
  Either way, a running refresher's lock and requests stay, and a workspace
  directory is removed only once emptying it of caches leaves nothing behind
  -- an ``env/`` virtualenv always survives.
- ``otto cache prune`` -- removes caches older than ``--age`` days
  (default :data:`~otto.config.cache_maintenance.DEFAULT_MAX_AGE_DAYS`,
  matching :func:`~otto.config.cache_maintenance.prune`'s own default) across
  every workspace -- an installation's directory of sub-caches by when it was last
  written, and the one-file cache's leftovers whatever their age -- each
  ``lab-names/`` or ``inventory-cache/`` record older than that, and each ``declared-lists/`` record
  older than a day;
  ``--dry-run`` reports what would happen without touching the filesystem.
- ``otto cache enable`` / ``disable`` -- set ``[cache] enabled`` in the user
  settings file (:func:`~otto.config.user_settings.set_cache_enabled`), which
  writes or removes the home's switch-off sentinel the TAB reads
  (:func:`otto.home_root.cache_disabled`); no cache is deleted.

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
    from ..config.project import Project
    from ..config.user_settings import CacheSetting
    from ..subcache import SubcacheStatus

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


def _who_acts(status: "SubcacheStatus", tab_does: str, commands_do: str) -> str:
    """Word who acts on *status*'s sub-cache next, from the registry (``built_for_tab``).

    A TAB that reads it (*tab_does*), when one builds it; nothing, while its
    gate is closed; else only the commands that observe it (*commands_do*):
    no TAB ever queues ``tunnels`` or ``docker_observed``.
    """
    if status.built_for_tab:
        return f"the next TAB that reads it {tab_does}"
    if status.gate is not None:
        return f"not built while nothing supplies it ({status.gate})"
    return f"only the commands that observe it {commands_do}"


def _subcache_line(status: "SubcacheStatus") -> str:
    """Word one sub-cache's line: its standing, from its record (:func:`otto.subcache.describe`).

    ``<id>: present, <age> old, ttl <ttl>, checked <ago> ago[, last stale:
    <reason> <ago> ago], built in <seconds>s``, then why the refresher would
    check or rebuild it now, when it would, and its last failed build. A
    record is served whatever its age: one that is due is checked or rebuilt
    behind the next TAB that reads it, unless no TAB builds it
    (:func:`_who_acts`).
    """
    if status.present:
        bits = [
            "present",
            f"{_fmt_age(status.age or 0.0)} old",
            f"ttl {_fmt_age(status.ttl_seconds)}",
            f"checked {_fmt_age(status.checked_ago or 0.0)} ago",
        ]
        if status.reason is not None:
            when = "" if status.reason_ago is None else f" {_fmt_age(status.reason_ago)} ago"
            bits.append(f"last stale: {status.reason}{when}")
        bits.append(f"built in {status.build_seconds or 0.0:.1f}s")
        if status.inputs is not None:
            bits.append(f"{status.inputs} inputs tracked")
        text = ", ".join(bits)
        if status.due is not None:
            text += f"; due ({status.due}): {_who_acts(status, 'has it checked', 'rewrite it')}"
    elif status.on_disk:
        text = f"unreadable; {_who_acts(status, 'rebuilds it', 'rewrite it')}"
    else:
        text = f"missing; {_who_acts(status, 'builds it', 'write it')}"
    if status.failure is not None:
        text += f"; last build failed {_fmt_age(status.failure_ago or 0.0)} ago: {status.failure}"
    return f"{status.id}: {text}"


def _installation() -> str:
    """Word which installation the records directory belongs to: otto's version and location."""
    from ..home_root import INSTALL_DIR, OTTO_VERSION

    return f"otto {OTTO_VERSION} at {INSTALL_DIR}"


def _refresher_line(workspace: "Path") -> str:
    """Word whether this workspace's refresher runs (:func:`otto.subcache_refresh.running`)."""
    from ..subcache_refresh import running

    owner = running(str(workspace))
    if owner is None:
        return "refresher: not running"
    text = f"refresher: running (pid {owner.pid} on {owner.host}, {owner.beat} build(s) started"
    if owner.beat_at is not None:
        text += f", last beat {_fmt_age(max(0.0, time.time() - owner.beat_at))} ago"
    return text + ")"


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


def _print_this_workspace() -> None:
    """Explain what completion offers for the CURRENT workspace, and what it left out.

    The outlet for completion's best-effort contract (``otto.labs.drops``): a
    TAB never warns, so this is where "why does my host not complete" gets
    answered — each sub-cache's standing (:func:`otto.subcache.describe`:
    its age, TTL, last check, last stale reason and build time) and whether
    the refresher runs, the inventory as completion resolves it, the lab
    files each source read, the hosts the ``labs_hosts`` sub-cache offers and
    every entry the enumeration dropped, with its reason. Reads the records
    whatever their standing, and stats no input: a stale record still
    records the LAST enumeration, which is what the question is about.

    Nothing to say without a workspace (no ``OTTOPATH``, no project): the
    home-wide listing above already covered the rest.
    """
    from ..config.completion_cache import describe_inventory, subcache_dir, workspace_cache_home
    from ..config.home import workspace_key
    from ..config.project import discover
    from ..subcache import describe, read_record, record_path

    projects = discover().projects
    if not projects:
        return
    now = time.time()
    workspace = workspace_cache_home()
    directory = None if workspace is None else subcache_dir(workspace)
    typer.echo(f"this workspace: {workspace_key([r.root for r in projects])}")
    if workspace is None or directory is None:
        typer.echo("  sub-caches: off; completion runs live")
        record = None
    else:
        typer.echo(f"  records: {directory.relative_to(workspace).as_posix()} ({_installation()})")
        for status in describe(str(directory), now):
            typer.echo(f"  {_subcache_line(status)}")
        typer.echo(f"  {_refresher_line(workspace)}")
        record = read_record(record_path(str(directory), "labs_hosts"))
    typer.echo(f"  docker observed: {_docker_observed_text(projects)}")
    typer.echo(f"  inventory: {describe_inventory(projects).text}")
    from ..config.cache_sections import describe_lab_sources
    from ..host.os_profile import ProfileContext

    profiles = ProfileContext.from_projects(projects=projects)
    for project in projects:
        for label, files in describe_lab_sources(project, profiles=profiles):
            typer.echo(f"  lab files ({label}): {files}")
    if record is None:
        typer.echo("  hosts offered: unknown — no entry to read")
        return
    payload = record.payload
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
        if drop.get("timed_out") is True:
            # The TTL the builder stored for this record, capped because of this drop.
            typer.echo(
                f"      a deadline: this answer is rebuilt after {_fmt_age(record.ttl_seconds)}, "
                "behind the next TAB that reads it"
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
