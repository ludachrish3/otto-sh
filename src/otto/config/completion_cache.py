"""The completion data otto collects, and what the commands observe, for the completion sub-caches.

Tab completion invokes ``otto`` just far enough to walk the Typer command
tree. The expensive step during that walk is the user code that populates
dynamic subcommands: bootstrap imports every project's ``init`` modules so
``@instruction()`` decorators and options classes register. For completion all
that is needed is the *names* those registrations produce and the *option
schemas* to complete against, so they are collected once and stored in the
completion sub-caches (:mod:`otto.subcache`: one record per sub-cache under
``<workspace home>/completion/v<SCHEMA>-<hash>/``, built by the background refresher,
:mod:`otto.config.refresher`, from the builders in
:mod:`otto.config.subcache_builders`). A TAB, and the root help screen, read
the records and run no user code.

This module holds:

- the collectors each builder calls (``collect_*``, and the payload functions
  :func:`registered_names`, :func:`projects_payload`, :func:`labs_hosts_payload`
  and :func:`docker_decl_payload`), with the inventory decision they share
  (:func:`inventory_decision`) and the option serialisation
  (:func:`serialize_options`);
- :data:`NAMES_KEYS`, every completion payload key with its validator, which
  the readers check each key by as they read it
  (``otto.cli.completers.cached_names_value``);
- the observed state only commands write: the dynamic tunnel ids
  (:func:`record_tunnel_ids`) and what the docker daemons last said
  (:func:`record_docker_images`, :func:`record_docker_containers`);
- where the sub-caches live (:func:`workspace_cache_home`, :func:`subcache_dir`),
  ``None`` when the ``[cache] enabled`` setting is off;
- the live collect child a test-name completer waits for while the cache is
  off (:func:`run_live_collect_child`).

Test files are never imported for this: test names come only from pytest's
collections, which write each project's test table
(:mod:`otto.config.collected_tests`). :doc:`/architecture/subsystems/completion-cache`
is the design page.

The workspace home is keyed by the normalized ``OTTOPATH`` set under
``~/.otto`` (relocatable with ``OTTO_HOME``), so caching needs no ``OTTO_XDIR``
and one workspace has exactly one cache however many directories otto is
invoked from. ``completion_cache.json``, the one-file cache of schemas up to
39, is no longer read or written; ``otto cache prune`` and ``clear`` remove it.
"""

import contextlib
import hashlib
import inspect
import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, get_args, get_origin

from . import corpus_snapshot

if TYPE_CHECKING:
    import subprocess
    import threading
    from collections.abc import Callable, Collection, Hashable, Mapping, Sequence

    from ..host.os_profile import ProfileContext
    from ..inventory.config import ProtectedPaths
    from ..inventory.view import InventoryView
    from ..labs.composite import CompositeLabRepository
    from ..labs.drops import HostDrop
    from ..labs.protocol import HostSummary, LabScope
    from ..labs.sources import DeclaredLabSource, LabSourceState, PendingLabSource
    from ..link.derive import DeclaredLinkEntry
    from ..reservations.protocol import SupportsUsernameCompletion
    from ..subcache import NamesView
    from .cache_sections import CliCollectors
    from .project import Project


COMPLETION_ENV_VAR = "_OTTO_COMPLETE"

# Bump when the on-disk schema changes in a way older readers can't parse.
# v9: added "labs" and "tests" (sources for --lab / --tests completion).
# v10: added "hosts_by_lab" (lab-scoped `otto host <TAB>` fast path).
# v11: host-ID sources now hash lab.json (renamed from hosts.json), so cached
#      fingerprints reference a different filename.
# v12: lab.json v2 — membership by element pattern, labs declared in the labs
#      table; hosts_by_lab buckets built by the old per-host rule must not be
#      served.
# v13: host summaries may carry an inventory-supplied ip (spec 2026-08-28
#      host-inventory §11); the digest now includes the inventory fingerprint.
# v14: added "docker_use_cases" (source for `otto docker compose
#      build|up|down <TAB>`).
#      The bump is REQUIRED, not cosmetic: the reader of the day defaulted the key with
#      `.get("docker_use_cases", [])`, so a surviving v13 entry would validate
#      as an empty list, `_use_case_completer`'s `isinstance(..., list)` guard
#      would take the CACHE branch, and every tab-complete would offer nothing
#      instead of falling back to a live scan of the projects.
# v15: sections layout — the top-level fingerprint key is GONE. Entries live
#      under {"schema": N, "sections": {name: {fingerprint, generated_at,
#      tainted, payload}}} with a PER-SECTION digest, so a names-only reader
#      can locate and validate its entry without the corpus walk
#      (otto.config.cache_sections). Old fingerprint-keyed files have no
#      "schema"/"sections" keys and miss structurally; the first new write
#      drops their dead entries while carrying the reserved __*__ namespaces
#      forward.
# v16: layout unchanged from v15 — the bump corrects CONTENT. v15 writers
#      misattributed @cli_command-decorated third-party leaves to
#      otto.cli.registry (the decorator's frame) and the built-in filter
#      dropped them from the "commands" payload. The section's digest keys on
#      the PROJECT's files, not on otto's code, so without the bump a surviving
#      v15 entry would keep serving a root help missing those commands for up
#      to the full TTL after the fixed otto ships.
# v17: layout unchanged — CONTENT again. v16 writers enumerated each project's
#      hosts against its OWN [inventory] (else the user file) instead of the
#      process inventory dispatch resolves, so a workspace declaring the
#      inventory in one project and referencing it from another cached a hosts
#      payload missing every referenced host. Same reasoning as v16: the
#      digest keys on the project's files, so without the bump that entry keeps
#      serving the missing hosts for up to the TTL after the fix ships.
# v18: the ``shim`` section — the self-describing entry the console-script
#      shim answers a bash TAB from, keyed on ``names`` U ``tests``, written
#      (at the time) by every real invocation. Also folds in three prior CONTENT-only
#      changes that never got their own bump: the ``tests`` payload gained
#      ``markers`` (a surviving v17 entry would make every ``-m`` TAB fall
#      back to a live corpus scan for a full TTL, because the section would
#      validate but its payload lacks the key the fast path now reads); the
#      marker floor now mixes in otto's OWN ``otto.suite.markers.OTTO_MARKERS``
#      alongside the project-scanned ones, which the project-file digest cannot see
#      (a future addition there needs a bump of its own); and the three
#      ``names`` keys ``host_classes_by_id``, ``projects`` and ``links``.
# v19: layout unchanged — CONTENT. Host identity changed under spec
#      2026-09-05 element-object: positional handles (``dut1`` for the first
#      host of element ``dut``) are gone from the ``host_ids`` payload, and an
#      element's ``id`` no longer appears in a host id. The digest keys on the
#      project's lab files, which did not change, so without the bump a warm v18
#      entry would keep offering handles that no longer dispatch and ids that
#      no host reports, for up to the full TTL after the fix ships.
# v20: names key logins_by_host — the per-host login map ``otto host <id>
#      <verb> --user <TAB>`` reads (login, protocols, proxy off each host's
#      HostSummary, never a password). A surviving v19 entry simply lacks the
#      key; the bump exists so a reader pinned to the schema does not have to
#      special-case its absence on an old entry.
# v21: otto test is a leaf; names payload drops "suites". Test names complete
#      as ``otto test``'s variadic ``NAMES`` from the ``tests`` section, and a
#      rebuild never imports a test file.
# v22: names payload gains "test_options", the test verb's serialised flags,
#      so the Typer fast path offers them on ``otto test --<TAB>``.
# v23: the ``tests`` section is gone, and with it the static name and marker
#      floors: a test-name TAB answers from the per-file tables pytest's
#      collections write (``__collected_tests__``). ``shim`` is derived from
#      ``names`` alone, its payload drops ``tests_digest`` and ``keys`` becomes
#      the one ``names`` key list, and it gains ``tables`` (the projects whose
#      tables a tests site reads). A v22 shim would read a digest-keyed
#      name blob no writer updates any more.
# v24: the root group gains ``--list-products`` / ``--list-tools``; a warm cache
#      learns them on the next rebuild.
# v25: the names payload gains docker_images, docker_services_by_use_case and
#      projects (#570).
# v26: the names payload gains docker_default_parent_by_lab — the parent each
#      lab's docker verbs default to, by the one rule — and the container ids
#      are synthesized under that parent only, not under every docker-capable
#      host. A v25 entry offers ids the lab no longer registers.
# v27: each section entry stores its lab key paths and its TTL class, which
#      the writer computes from the prepared lab sources; a warm reader takes
#      both from the entry and never prepares a source or globs. A v26 entry
#      stores neither.
# v28: the names payload's active-project list is keyed ``active_projects``
#      and each ``host_drops`` entry names its ``project``; both keys were
#      spelled with the old word for a project before. A v27 entry carries
#      the old keys.
# v29: layout unchanged — the shim payload's ``keys`` gain the user settings
#      file, so the shim stops serving within its marker window once
#      ``cache.enabled`` turns off. A v28 entry lacks that key and would keep
#      answering after ``otto cache disable``, which deletes nothing, until
#      another key moved or the TTL ran out. Every workspace rebuilds once.
# v30: each ``host_drops`` entry carries ``timed_out``, and a write whose
#      ``names`` payload holds a deadline drop is stored on the short TTL
#      (#744); the shim reads that stored TTL off its entry, not its payload.
#      A v29 writer stored a host enumeration that missed its deadline, as
#      ``hosts: ["local"]``, for the full TTL. The bump drops EVERY v29 entry,
#      poisoned or not, so every workspace rebuilds once.
# v31: the names payload gains "inventory_names" (the source for
#      `otto inventory … --inventory <TAB>`), and every inventory term (the
#      digest's line, the shim's inventory block, the host enumeration)
#      reads the named-inventory view. The bump is REQUIRED, as v14's was: a
#      surviving v30 entry would validate with no "inventory_names", and the
#      shim would answer every `--inventory` TAB with nothing.
# v32: each "links" row carries "scope" (a scoped jsonnet source's
#      {"names", "prefixes"}, else null), and the readers offer a row only
#      when `otto.link.derive.link_attaches` attaches it, so a scoped link
#      never completes under a lab outside its scope. An id is one row per
#      scope, not one per id. The "labs" names come from each source's status
#      read through the completion view (a jsonnet source's rendered labs). A
#      v31 entry has no scope to test and no templated labs, so it is dropped.
# v33: the by-lab buckets and the live lab filter read one process-wide view of
#      the host summaries (labs unioned across projects, every pattern resolved
#      against every project's declared names). The payload's shape is the
#      same, but a v32 entry holds the narrower buckets, so it is dropped.
# v34: "names" gains "option_candidates" (every options class a command may
#      offer, one row list per class and one use per occurrence) and each
#      covered leaf's tree node "candidates" (indexes into those uses) and
#      "candidates_at" (where their rows go among its params). A
#      command's "options" keep every flag: an option the cache cannot
#      describe is "kind": "opaque" with its completion row, where a v33
#      entry dropped the whole command's flags. "commands" records carry
#      "accepts_options", a function loader's options, and a group's own
#      parameters. "test_options" goes: ``otto test``'s registered flags are
#      candidates like every command's. A v33 entry has none of these, so it
#      is dropped.
# v35: "names" gains "project_scopes" (each project's name, root, declared
#      lab_patterns or null, and satisfied required edges), and instruction
#      rows, command rows and tree nodes carry "admission" / "owners" (who
#      owns the entry) and "scoped": false (an unscoped command). "names"
#      also gains "owners" (each owned payload value's projects), "offered_labs"
#      (the labs ``-l`` offers) and "builtin_markers", and the declared
#      container ids sit under every parent a scoped run may place them on, not
#      only the lab's default. The writer
#      records every project and entry; readers filter by them. A v34 entry
#      has neither, so a reader would show everything under every selection:
#      it is dropped.
# v36: each verb of a host-class view (the tree's "host_classes") that a use
#      covers carries "candidates" and "candidates_at", as a tree leaf does.
#      A v35 view has none, so a TAB on a known host id would under-offer:
#      it is dropped. A verb a class inherits unchanged from a built-in class
#      carries "inherits", that class's name; a view verb without it is
#      rebuilt from its rows (the key's absence is never an error).
# v37: the declared container ids sit under every docker-capable host of a
#      lab, not only the default parent and the hosts a scope targets: any
#      of them can be a `--parent` or a `docker_compose` product's host. The
#      shape is unchanged; a v36 entry would under-offer, so it is dropped.
# v38: layout unchanged — the command tree's CONTENT. The root lost its
#      four lab listing flags, and `otto host` its host listing flag, for
#      `otto lab list` and `otto lab show [LAB]` (#1982). The digest keys on
#      the projects' files, not otto's code, so a surviving v37 entry would
#      offer the removed flags and no `lab show` for up to the full TTL: it is
#      dropped.
# v39: layout unchanged — the ``names`` key set (and so the shim's ``keys``)
#      gains the declared products and dev-tool list files: the ``.otto/``
#      directory (its mtime moves when a default list file appears or goes),
#      the file each list is read from, and, stored with
#      the entry, every file a ``.jsonnet`` list's render may read. A v38 shim
#      entry's ``keys`` lack them, so it would keep answering after a list
#      file or one of its imports changed, until another key moved or the TTL
#      ran out: it is dropped.
# v40: the TAB reads the sub-caches (``otto.subcache``: one record file per
#      sub-cache under ``completion/<store>/``, ``otto.home_root.store_name``),
#      not this file: the shim's ``sections`` read and its markers are gone,
#      and the test tables, the dynamic tunnels and the docker observed state
#      moved to records of their own. Nothing of a v39 file is read or
#      carried over (maintainer ruling, 2026-12-16); ``otto.subcache.SCHEMA``
#      is pinned equal.
SCHEMA_VERSION = 40

# A conftest holds no test of its own, but pytest loads it before collecting
# anything under its directory, so the per-file tables watch every one.
CONFTEST_FILENAME = "conftest.py"

# The TTL a test table's record is written with (``otto.config.collected_tests.write_tables``):
# past it the refresher rebuilds the table whatever its inputs say, so changes
# that move no tracked file's mtime still eventually refresh.
CACHE_TTL_SECONDS = 24 * 60 * 60

# Env var that flips ``otto`` into the live collect child: the process a
# test-name completer starts, and waits for, while the cache is off
# (:func:`run_live_collect_child`). Handled as an early exit in
# :func:`otto.cli.main.entry`, before the normal CLI runs.
DUMP_TESTS_ENV_VAR = "_OTTO_DUMP_TEST_NAMES"

# Env var that flips ``otto`` into the completion refresher
# (:func:`otto.config.refresher.refresher_main`), handled beside the collect
# child in :func:`otto.cli.main.entry`. ``otto.subcache_refresh.REFRESH_ENV_VAR``,
# restated here so a command reads it without loading that module; change both
# (tests/unit/subcache/test_refresh_lock.py pins them equal).
REFRESH_ENV_VAR = "_OTTO_REFRESH"

# The value of DUMP_TESTS_ENV_VAR the live collect child is started with: it
# collects, stores nothing and prints one JSON object,
# ``{"names": [...], "markers": [...]}``, which the waiting parent reads
# (:func:`otto.config.collected_tests.live_collect_main`).
DUMP_TESTS_LIVE = "live"

# Env var carrying the live-mode child the roots of the projects to collect, a
# JSON list of strings (the projects a scoped TAB offers tests of): set only
# by run_live_collect_child when it is given roots, read by live_collect_roots.
# Absent, the child collects every project.
COLLECT_ROOTS_ENV_VAR = "_OTTO_COLLECT_ROOTS"

# Hard cap on the live collect child: a test-name TAB with the cache off blocks
# at most this long (the child stops itself; the waiting parent allows a little
# more before it kills it).
COLLECT_TIMEOUT_SECONDS = 15
_COLLECT_KILL_GRACE_SECONDS = 2

# Python type <-> serialized kind. Kept intentionally small: these are the
# only types whose tab-completion shape (value vs. flag, how many args) a kind
# alone recreates. Any other type is recorded as OPAQUE_KIND, with the
# parameter's completion row beside it (serialize_options).
_TYPE_TO_KIND: dict[Any, str] = {
    str: "str",
    int: "int",
    float: "float",
    bool: "bool",
    Path: "path",
}
_KIND_TO_TYPE: dict[str, Any] = {v: k for k, v in _TYPE_TO_KIND.items()}

OPAQUE_KIND = "opaque"
"""A recorded option whose type no other kind names; its ``"row"`` says how it parses."""


def is_completion_mode() -> bool:
    """Return True when otto is being invoked by shell completion."""
    return bool(os.environ.get(COMPLETION_ENV_VAR))


def workspace_cache_home(home: "Path | None" = None) -> "Path | None":
    """Return the workspace home the completion caches live under; ``None`` when the cache is off.

    ``None`` exactly when :func:`otto.config.user_settings.cache_enabled`
    resolves the ``[cache] enabled`` setting off: the setting is the one
    switch, and resolving it mirrors it into the sentinel the TAB path reads
    (:func:`otto.home_root.cache_disabled`) when it is off. *home* is the
    workspace home when the caller already has it (looking it up resolves
    every project root).

    The workspace home is keyed by the project-root set alone, never by the
    xdir, so running otto from N directories against the same projects shares
    one cache instead of keeping N identical ones.
    """
    # Function-local imports: this module is loaded early during config
    # bootstrap (home reads a fresh OttoEnvSettings, which tests monkeypatch).
    from .home import workspace_home
    from .user_settings import cache_enabled

    if not cache_enabled().on:
        return None
    return home if home is not None else workspace_home()


def subcache_dir(home: "Path | None" = None) -> "Path | None":
    """Return this installation's records directory for the workspace; ``None`` when off.

    The one derivation of it on the otto side. *home* is the workspace home
    when the caller already has it (as for
    :func:`~otto.config.completion_cache.workspace_cache_home`).
    """
    from ..home_root import schema_dir

    workspace = workspace_cache_home(home)
    return None if workspace is None else Path(schema_dir(str(workspace)))


def fill_due(directory: Path, sub_id: str, now: float) -> "str | None":
    """Return why a command that computed *sub_id* should write it at *now*, else ``None``.

    The gate of a command's fill (``otto.config.subcache_store.fill_if_due``):
    ``"missing"`` when the schema *directory* holds no record of *sub_id*,
    ``"expired"`` when its file was last written at least
    :data:`~otto.home_root.DAY_TTL_SECONDS` ago (every write of a record
    follows its build, so its build is at least as old). One ``stat``, and
    nothing is read: a record the refresher checked inside the day is the
    refresher's, whatever its payload, and an ordinary command pays only this
    stat for it. Here, beside :func:`subcache_dir`, because every command
    already loads this module and must not load :mod:`otto.subcache` to ask.
    """
    from ..home_root import day_old, record_path

    try:
        written = Path(record_path(str(directory), sub_id)).stat().st_mtime
    except OSError:
        return "missing"
    return "expired" if day_old(written, now) else None


def _profiles(projects: "Sequence[Project]") -> "ProfileContext":
    """Return the data profiles of *projects*, which every host read of one pass resolves through.

    Computed once per collector over the WHOLE project list, so a host of one
    project may select a table another selected project declares.
    """
    from ..host.os_profile import ProfileContext

    return ProfileContext.from_projects(projects=projects)


def _lab_sources_unfingerprinted(project: "Project", profiles: "ProfileContext") -> bool:
    """Whether a lab source of *project* is unknown, does not prepare or is not file-backed.

    Decided by the prepared source, never by the backend's name, so a
    replacement registered over ``json`` is judged by what it reads. A
    project double with no ``lab_sources`` declares no source.
    """
    from ..labs.errors import LabRepositoryError
    from ..labs.sources import prepared_lab_sources

    if not getattr(project, "lab_sources", None):
        return False
    try:
        states = prepared_lab_sources(project, profiles=profiles)
    except LabRepositoryError:
        return True
    return any(not state.is_known() or not state.is_file_backed() for state in states)


def lab_sources_unfingerprinted(projects: list["Project"]) -> bool:
    """Whether any of *projects*' lab sources reads hosts from somewhere no stat can see.

    A source whose backend is unknown, does not prepare, or is not
    file-backed: no input moves when its hosts do, so the ``labs_hosts``
    sub-cache's TTL (``otto.config.subcache_builders.labs_hosts_ttl_seconds``)
    is the live one.
    """
    profiles = _profiles(projects)
    return any(_lab_sources_unfingerprinted(project, profiles) for project in projects)


def ancestor_conftests(test_dir: Path, root: Path) -> list[Path]:
    """Return the ``conftest.py`` paths ABOVE *test_dir*, up to and including *root*'s own.

    They count because pytest is run with the tests dirs as arguments and the
    project root as rootdir, so a conftest anywhere between them is loaded, and a
    ``pytest_generate_tests`` there parametrizes what gets collected. Returned
    whether or not they exist: a watcher that stats a missing one sees it
    appear. A *test_dir* outside *root* has none.
    """
    from ..utils import is_under  # function-local, like this module's other utils use

    found: list[Path] = []
    for ancestor in test_dir.parents:
        if is_under(ancestor, root):
            found.append(ancestor / CONFTEST_FILENAME)
        if ancestor == root:
            break
    return found


def hash_file(h: "hashlib._Hash", path: Path) -> None:
    """Fold *path*'s ``(path, mtime_ns, size)`` stat triple into digest *h*.

    An absent path folds in as ``missing:<path>`` — deliberately, so the
    digest moves when the file APPEARS — and one that cannot be stat'ed for
    another reason as ``unreadable:<path>``, so the digest also moves when a
    path changes class (:func:`otto.config.corpus_snapshot.classify`, the
    rule the shim's stat pass mirrors). Contents are never read. Under the
    tunnel ids' lab digest (:func:`_lab_paths_digest`) and their scope key
    (:func:`_tunnel_scope_key`).
    """
    st = corpus_snapshot.observe(path)
    if st is None:
        h.update(f"missing:{path}\n".encode())
        return
    if isinstance(st, corpus_snapshot.Unreadable):
        h.update(f"unreadable:{path}\n".encode())
        return
    h.update(f"{path}|{st.st_mtime_ns}|{st.st_size}\n".encode())


def _lab_paths_digest(paths: "list[Path]") -> str:
    """Sha256 over the stat triples of *paths*, in order: the tunnel ids' lab term."""
    h = hashlib.sha256()
    for path in paths:
        hash_file(h, path)
    return h.hexdigest()


def _tunnel_scope_key(projects: list["Project"]) -> str:
    """Sha256 of what a tunnel id depends on besides the lab files: settings and inventory.

    Tunnel ids are discovered by process/argv inspection against the live
    lab (spec 2026-09-25-dispatch-startup-cost-design.md §4.2) — they do not
    depend on test sources at all, so no init module, pytest config or test
    source keys them. The lab files are the other half of the scope: the
    writer stores their key paths and digest with the entry
    (:func:`record_tunnel_ids`), so a reader never prepares a source or globs.

    A source whose backend is not registered reads files nobody can name, so
    it folds in as ``unknown:<label>`` instead: registering its backend later
    moves the key. That is a name lookup in the backend table, not a
    preparation. A project that references a user lab source takes that
    source's options from the user settings file, so its identity
    (:func:`~otto.config.user_settings.user_settings_identity`) folds in once,
    and each reference is judged by the user entry it resolves to.
    """
    h = hashlib.sha256()
    references = False
    for project in sorted(projects, key=lambda r: str(r.root)):
        hash_file(h, project.root / ".otto" / "settings.toml")
        declared = getattr(project, "lab_sources", None) or []
        if declared:
            from ..labs.registry import LAB_REPOSITORIES

            references = references or _has_reference(declared)
            for source in _resolved_or_declared(declared):
                if source.backend not in LAB_REPOSITORIES:
                    h.update(f"unknown:{source.label}\n".encode())
    if references:
        from .user_settings import user_settings_identity

        h.update(f"user_settings:{user_settings_identity()}\n".encode())
    h.update(f"inventory:{inventory_decision(projects).text}\n".encode())
    return h.hexdigest()


def _has_reference(declared: "Sequence[DeclaredLabSource]") -> bool:
    """Whether *declared* holds a reference to a user lab source."""
    # Loaded already: the settings parse that produced *declared* lives there.
    from ..labs.sources import lab_source_references

    return bool(lab_source_references(declared))


def _resolved_or_declared(declared: "Sequence[DeclaredLabSource]") -> "list[PendingLabSource]":
    """Return *declared* with its references resolved; its declared sources alone if one fails.

    A failed reference fails the project's every lab load, so no tunnel ids
    exist to key; the user file's identity (folded in by the caller) still
    moves the key when the reference is fixed.
    """
    from ..labs.errors import LabRepositoryError
    from ..labs.sources import PendingLabSource, resolve_lab_sources

    try:
        return resolve_lab_sources(declared)
    except LabRepositoryError:
        return [source for source in declared if isinstance(source, PendingLabSource)]


def process_inventory_view(projects: "Sequence[Project]") -> "InventoryView | None":
    """Return the process inventory view, or ``None`` when it holds no inventory.

    THE steps that build it: nothing declared is answered without building
    (#2060: :func:`~otto.inventory.declarations.nothing_declared` reads the
    settings through the builder's own readers and imports none of what
    building needs, and raises what the builder would have raised first);
    otherwise the view is built (:func:`~otto.inventory.config.build_inventory_view`),
    and one that names nothing is none. :func:`inventory_decision` is its
    one caller. Raises what building raises.
    """
    from ..inventory.declarations import nothing_declared

    if nothing_declared(projects=projects):
        return None
    from ..inventory.config import build_inventory_view

    view = build_inventory_view(projects=list(projects))
    return view if view.names() else None


class InventoryFiles(NamedTuple):
    """The process inventory's freshness kind, and the files that carry it."""

    kind: str
    """``"none"``, ``"stat"`` or ``"opaque"``."""
    paths: "list[Path]"
    """The files a ``"stat"`` inventory names; empty otherwise."""


@dataclass(frozen=True)
class InventoryDecision:
    """What the process inventory is, decided once: its digest line, and the view it came from."""

    text: str
    """What every digest mixes in."""

    cacheable: bool
    """``False`` when *text* is a one-shot value no later read can ever match (ephemeral)."""

    view: Any = None
    """The view, when there is one and building it and its fingerprint succeeded."""

    failed: bool = False
    """Building the view, or its fingerprint, raised."""

    _files: "list[InventoryFiles]" = field(default_factory=list, compare=False, repr=False)
    """:meth:`files`' one answer, once asked: a provider asked twice may answer twice."""

    def files(self) -> InventoryFiles:
        """Return the inventory's freshness kind and files (spec §3.2), asked of :attr:`view` once.

        ``none`` without an inventory; ``stat`` with the view's
        ``stat_paths()`` (every named inventory's files, ``default``'s alone
        in a view holding only it); ``opaque`` when any inventory names no
        files, or resolving, fingerprinting or ``stat_paths()`` failed. The
        view is asked once per decision, so the record's inputs and its TTL
        (``otto.config.subcache_builders.build_labs_hosts``) read one answer.
        """
        if not self._files:
            self._files.append(self._ask_files())
        return self._files[0]

    def _ask_files(self) -> InventoryFiles:
        from ..inventory.protocol import SupportsStatPaths

        if self.failed:
            return InventoryFiles("opaque", [])
        if self.view is None:
            return InventoryFiles("none", [])
        try:
            # A third-party stat_paths() that raises may never abort a cache write.
            paths = self.view.stat_paths() if isinstance(self.view, SupportsStatPaths) else None
        except Exception:  # noqa: BLE001 — be safe regardless of what failed
            return InventoryFiles("opaque", [])
        return (
            InventoryFiles("opaque", []) if paths is None else InventoryFiles("stat", list(paths))
        )


def inventory_decision(projects: list["Project"]) -> InventoryDecision:
    """Return the process inventory view's freshness signal (spec 2026-08-28 host-inventory §11).

    ``none`` without an inventory; the view's ``fingerprint()`` otherwise
    (:meth:`~otto.inventory.InventoryView.fingerprint`): every named
    inventory's file path/mtime/size or snapshot hash, so a change to any of
    them moves the digest. A view holding only ``default`` passes that
    backend's own value through, so a workspace without ``[[inventories]]``
    keeps its digest. A view that returns ``None`` is not cacheable: mix in
    the clock so the entry never matches — completion stays correct, by
    loading (documented) — and report
    ``cacheable=False`` so no writer stores an entry under it
    (:func:`_fingerprint_is_ephemeral`).

    ``except Exception``, and ``fingerprint()`` INSIDE the guard, for the
    reason :func:`_enumerate_host_summaries` gives: completion never crashes
    the shell. ``construct_inventory`` reports a failing third-party factory
    as an ``InventoryConstructionError``, but a third-party ``fingerprint()`` —
    local state only, by the protocol, but nothing makes it correct — can
    still raise anything at all (an unreadable file, a plain bug), and a
    sub-cache build or a command's observed-state write must not fail over it.

    A FAILURE IS EPHEMERAL TOO (R18), for the same reason a missing
    fingerprint is: an inventory whose freshness probe failed has no stable
    identity to key an entry on. The text still moves the digest — so a
    broken declaration is never served the working one's entry, and the fix
    moves it back — but nothing is STORED under it. Assuming the text stable
    would have staked the cache's boundedness on a third party's error
    strings: a message carrying a timestamp, a request id or a resolved IP is
    ordinary, and every one of them would append a dead entry per invocation,
    which is the growth :func:`_fingerprint_is_ephemeral` exists to stop.

    NOTHING DECLARED IS ANSWERED WITHOUT BUILDING. Most projects declare no
    inventory: :func:`process_inventory_view` answers that case with no
    import of :mod:`otto.inventory.config` (records, host specifications,
    the backend models). It is INSIDE the guard as well: it raises what the
    builder would have raised first, for a settings file that cannot be read.

    The one decision of what the inventory is: the tunnel ids' guard and the
    ``labs_hosts`` sub-cache's inputs and TTL
    (``otto.config.subcache_builders``) all read one :class:`InventoryDecision`
    (:meth:`InventoryDecision.files` for the files).
    """
    try:
        view = process_inventory_view(projects)
        if view is None:
            return InventoryDecision(text="none", cacheable=True)
        fp = view.fingerprint()
    except Exception as e:  # noqa: BLE001 — completion never crashes the shell
        text = f"error:{type(e).__name__}:{e}"
        return InventoryDecision(text=text, cacheable=False, failed=True)
    if fp is None:
        return InventoryDecision(text=f"uncacheable:{time.time_ns()}", cacheable=False, view=view)
    return InventoryDecision(text=fp, cacheable=True, view=view)


def _fingerprint_is_ephemeral(projects: list["Project"]) -> bool:
    """Whether an entry written NOW could never be RELIABLY read back (spec §11).

    Two cases, both from :func:`inventory_decision`: an inventory that
    cannot report freshness gets a clock-stamped digest, which is a miss the
    instant it is written; and one whose freshness probe RAISED has no stable
    identity at all, so whether its digest repeats is a third party's error
    string to decide. Storing under either appends one dead entry per otto
    invocation, forever, into a file every TAB parses and every writer
    rewrites whole — an unbounded cache that never serves a hit, which is
    strictly worse than no cache at all.

    Checked by EVERY digest-keyed writer (the sections, the tunnel ids), not
    just the largest: the payloads differ, the unbounded growth does not.

    Costs one extra inventory resolution per write. Writers run at most once
    per invocation (a rebuild, or a reserved-namespace record) and
    construction does no I/O, so the price is the
    backend's own ``fingerprint()`` — which the digest was going to call
    anyway.
    """
    return not inventory_decision(projects).cacheable


# ---------------------------------------------------------------------------
# Option serialization — convert a live Typer command callback's signature
# into a JSON-safe list of {name, flags, kind, default, help} dicts.
# ---------------------------------------------------------------------------


def _type_to_kind(base: Any) -> str | None:
    """Map a Python type to the cache's ``kind`` tag, or ``None`` if unsupported."""
    from ..params import contains_secret_type  # lazy: only the cache-seed path asks
    from ..utils import unwrap_optional

    base = unwrap_optional(base)
    if base in _TYPE_TO_KIND:
        return _TYPE_TO_KIND[base]
    is_list = get_origin(base) is list
    if is_list and get_args(base) == (str,):
        return "str_list"
    if contains_secret_type(base):
        # A pydantic secret (SecretStr, list[SecretStr], ...) is a string on the
        # command line, so a string is what completion rebuilds.
        return "str_list" if is_list else "str"
    return None


def _json_safe_default(default: Any) -> Any:
    """Coerce a parameter default to a JSON-serializable form."""
    if default is inspect.Parameter.empty or default is Ellipsis:
        return None
    if isinstance(default, Path):
        return str(default)
    if isinstance(default, (str, int, float, bool)) or default is None:
        return default
    # Lists of scalars are the only composite we care to round-trip (str_list).
    if isinstance(default, list):
        try:
            json.dumps(default)
        except TypeError:
            return None
        else:
            return default
    return None


def serialize_options(
    callback: Any,
    *,
    command_name: str,
) -> list[dict[str, Any]]:
    """Convert a Typer command callback's signature into cache-shape dicts, one per parameter.

    Every parameter but a ``typer.Context`` is recorded, so no flag is ever
    dropped: ``{"name", "flags", "kind", "default", "help"}``, each read
    through :func:`otto.params.declared_parameter`, so both of Typer's
    styles give the same record (``flags`` are the spellings the author
    wrote; the default-value style's ``default`` is its info's own). ``kind``
    names the type (``str``, ``int``, ``float``, ``bool``, ``path``,
    ``str_list``); a type none of them names is :data:`OPAQUE_KIND`. Where
    ``kind`` cannot say how the parameter parses (an opaque type, a
    positional argument, or a count or flag that takes no value) the record
    also carries ``"row"``, the completion row a tree node gives
    the parameter Typer builds for it
    (:func:`otto.config.completion_tree.param_rows`): its spellings, whether
    and how many values it takes, and its completion source; ``row["flags"]``
    is empty for an argument. A record whose kind says it all is the same as
    it was before rows existed. A signature that cannot be read gives ``[]``.

    The CLI's command-tree walkers in ``otto.cli.registry`` call it: the walk
    lives with the CLI, which ``otto.config`` never imports, and the cache's
    shape lives here.
    """
    log = logging.getLogger(__name__)
    try:
        sig = inspect.signature(callback)
    except (TypeError, ValueError) as e:  # pragma: no cover — paranoia
        log.debug(
            f"completion-cache: no options for {command_name!r}, signature unreadable: {e!r}",
        )
        return []

    import typer  # lazy: this runs at cache-seed time, not at module import

    from ..params import declared_parameter  # lazy: like the other cache-seed reads

    # The suite runner carries a Typer-injected ``ctx: typer.Context``
    # parameter (used to read run options from ``ctx.meta``). It is not a CLI
    # option, so it is not recorded.
    declared = [p for p in sig.parameters.values() if p.annotation is not typer.Context]
    built: dict[str, dict[str, Any]] | None = None
    options: list[dict[str, Any]] = []
    for param in declared:
        # The one reading of how Typer takes the parameter (otto.params): its
        # info, whichever style wrote it, and whether it is an argument.
        reading = declared_parameter(param)
        info = reading.info
        kind = _type_to_kind(reading.annotation)
        record: dict[str, Any] = {
            "name": param.name,
            "flags": reading.declarations,
            "kind": kind or OPAQUE_KIND,
            # A flag whose help hides its default (``show_default=False``,
            # which otto.params.options_params sets on every sensitive
            # field) never has that default written to disk either.
            "default": (
                None
                if getattr(info, "show_default", True) is False
                else _json_safe_default(reading.default)
            ),
            "help": getattr(info, "help", None) or "",
        }
        # A named kind takes one value per use, or none for a bool: only a
        # tuple takes more, and no kind names a tuple, so it is opaque. A
        # count, or a flag that is not a bool, takes no value whatever its kind.
        valueless = (
            bool(getattr(info, "count", False))
            or getattr(info, "flag_value", None) is not None
            or (bool(getattr(info, "is_flag", None)) and kind != "bool")
        )
        if kind is None or reading.argument or valueless:
            if built is None:
                built = _built_rows(declared, command_name=command_name)
            row = built.get(param.name)
            if row is not None:
                record["row"] = row
        options.append(record)
    return options


def _built_rows(
    params: "list[inspect.Parameter]", *, command_name: str
) -> dict[str, dict[str, Any]]:
    """Return the completion row of each parameter Typer builds for the signature *params*.

    ``{}`` when Typer cannot build them (a type Typer itself does not
    support, a string annotation): the records keep their names and flags.
    """
    from ..errors import is_containable
    from ._typer import carrier
    from .completion_tree import param_rows

    try:
        return param_rows(carrier(params).params)
    except BaseException as e:  # a cache write never fails over one command
        if not is_containable(e):
            raise
        logging.getLogger(__name__).debug(
            f"completion-cache: no completion rows for {command_name!r}: {e!r}"
        )
        return {}


# ---------------------------------------------------------------------------
# Read / write
# ---------------------------------------------------------------------------


class NamesKey(NamedTuple):
    """One ``names`` payload key: what an absent or unusable value reads as."""

    default: "Callable[[], Any] | None"
    """A fresh default for an absent value; ``None`` when the key is required."""


NAMES_KEYS: "dict[str, NamesKey]" = {
    "instructions": NamesKey(list),
    "hosts": NamesKey(list),
    "hosts_by_lab": NamesKey(dict),
    "host_drops": NamesKey(list),
    "docker_hosts": NamesKey(list),
    "docker_use_cases": NamesKey(list),
    "docker_images": NamesKey(list),
    "docker_services_by_use_case": NamesKey(dict),
    "active_projects": NamesKey(list),
    "term_backends": NamesKey(list),
    "transfer_backends": NamesKey(list),
    "usernames": NamesKey(list),
    "commands": NamesKey(list),
    "labs": NamesKey(list),
    "host_classes_by_id": NamesKey(dict),
    "projects": NamesKey(list),
    "links": NamesKey(list),
    "logins_by_host": NamesKey(dict),
    "docker_default_parent_by_lab": NamesKey(dict),
    "inventory_names": NamesKey(list),
    "option_candidates": NamesKey(lambda: {"rows": {}, "uses": []}),
    "project_scopes": NamesKey(list),
    "owners": NamesKey(None),
    "offered_labs": NamesKey(list),
    "builtin_markers": NamesKey(list),
}
"""Every completion payload key, in the order the sub-caches together hold them: THE key list.

Each key is held by one sub-cache (:data:`otto.subcache.SPECS`; ``owners``
split per owned key). What a usable value is, is the sub-caches' one table
(:data:`otto.subcache.PAYLOAD_CHECKS`, asked through
:func:`otto.subcache.key_readable`); a reader reads an absent or unusable
value as its default here (``otto.cli.completers.cached_names_value``);
``owners`` is read per owned key (``otto.cli.completers.offered_values``)
and has no default. ``otto.cli.main``'s ``RAW_ITERATED_NAMES_KEYS`` and
``DELEGATED_NAMES_KEYS`` split them. A new key is one entry here, its check
there and its line in each of those; ``tests/unit/subcache/test_builders.py``
names the site that lacks it.
"""


def names_value(payload: "Mapping[str, Any] | NamesView", key: str) -> Any:
    """Return *payload*'s value for ``names`` key *key*: its default when absent, else as stored.

    *payload* is a mapping or the view of the sub-caches a fast path installed.

    ``None`` for an absent ``owners``, which has no default.
    """
    spec = NAMES_KEYS[key]
    if key in payload:
        return payload[key]
    return None if spec.default is None else spec.default()


def names_key_valid(payload: "Mapping[str, Any] | NamesView", key: str) -> bool:
    """Report whether *payload*'s key *key* is usable (:func:`otto.subcache.key_readable`)."""
    from ..subcache import key_readable

    return key_readable(key, names_value(payload, key))


def host_drops_timed_out(drops: object) -> bool:
    """Whether a ``host_drops`` value holds an enumeration that missed its deadline (#744).

    Read off each drop's ``timed_out`` marker, never the reason text: the
    ``labs_hosts`` sub-cache's TTL
    (``otto.config.subcache_builders.labs_hosts_ttl_seconds``) asks it.
    """
    if not isinstance(drops, list):
        return False
    return any(isinstance(drop, dict) and drop.get("timed_out") is True for drop in drops)


def _atomic_write_json(cache_path: Path, obj: dict[str, Any]) -> None:
    """Write *obj* as JSON to *cache_path* through :func:`otto.utils.atomic_write_bytes`.

    A concurrent reader always sees either the old file or the complete new
    one, never a half-written mix.

    The parent is created by the CALLERS (four sites in this module already do
    it, and did before the cache moved to the workspace home), so this function
    does not repeat it -- the temporary is created in that parent and would
    fail loudly if it were missing.
    """
    from ..utils import atomic_write_bytes  # function-local, like this module's other utils use

    # Compact: every TAB reads whole records, and the spaces after ',' and ':' were
    # a tenth of their bytes.
    text = json.dumps(obj, separators=(",", ":"))
    atomic_write_bytes(cache_path, text.encode())


# ---------------------------------------------------------------------------
# Live-registry introspection (writer side)
# ---------------------------------------------------------------------------


def collect_backend_names() -> dict[str, Any]:
    """Snapshot the registered term + transfer backend names for completion.

    Call after :func:`otto.bootstrap.bootstrap` (or ``import_init_modules``) so
    custom per-project backends are present. Built-ins are always present
    (registered at module import). Each transfer backend carries its
    ``host_families`` so the completer can filter by family (e.g. unix-only
    for ``otto host --transfer``).
    """
    from ..host.connections import TERM_BACKENDS
    from ..host.transfer import TRANSFER_BACKENDS

    return {
        "term_backends": sorted(TERM_BACKENDS.names()),
        "transfer_backends": [
            {"name": name, "host_families": sorted(e.metadata.host_families)}
            for name, e in sorted(TRANSFER_BACKENDS.raw_items(), key=lambda item: item[0])
        ],
    }


def username_backend(projects: list["Project"]) -> "SupportsUsernameCompletion | None":
    """Return the reservation backend whose holders ``--holder`` completes, or ``None``.

    THE decision whether holder names exist: the backend of the first project
    with a ``[reservations]`` section, when it implements
    :class:`~otto.reservations.protocol.SupportsUsernameCompletion`. ``None``
    when no project has one, it does not build, or it lacks the capability
    (the built-in json backend does). :func:`collect_reservation_usernames`
    and the ``holders`` sub-cache (``otto.config.subcache_builders``) both ask
    it.
    """
    from ..reservations.factory import build_backend
    from ..reservations.protocol import SupportsUsernameCompletion

    for project in projects:
        settings = getattr(project, "reservation_settings", None)
        if not settings:
            continue
        try:
            backend = build_backend(settings=settings, project_root=project.root)
        except Exception:  # noqa: BLE001 — completion fallback: a backend that cannot build offers no holders
            return None
        return backend if isinstance(backend, SupportsUsernameCompletion) else None
    return None


def reservation_usernames(backend: "SupportsUsernameCompletion | None") -> list[str]:
    """Return *backend*'s usernames, sorted; ``[]`` without one or when listing fails."""
    if backend is None:
        return []
    try:
        return sorted(backend.list_usernames())
    except Exception:  # noqa: BLE001 — completion fallback, best-effort username list; return empty on any error
        return []


def collect_reservation_usernames(projects: list["Project"]) -> list[str]:
    """Best-effort usernames for ``--holder`` completion (cached).

    The usernames of :func:`username_backend`'s backend, sorted. Runs on the
    slow path; any failure (no backend configured, build error, enumeration
    error, missing capability) yields ``[]`` so completion degrades
    gracefully and never blocks real work.
    """
    return reservation_usernames(username_backend(projects))


#: Default seconds completion will wait for a host source before giving up.
#: A custom `[lab]` backend is allowed to be a networked CMDB, and the
#: documented reason this cache exists is to keep that off the TAB path — but
#: on a cold cache the enumeration DOES run, and an unreachable service would
#: otherwise wedge the shell with no feedback until the user interrupts it.
#: Failing is already contained (an empty list); stalling was not.
HOST_SUMMARY_DEADLINE_SECONDS = 2.0

#: Escape hatch for a backend that is SLOW rather than broken. Giving up on
#: one of those costs the user all host completion until it gets faster, and
#: a module constant leaves an affected team no recourse. Read straight from
#: the environment rather than through OttoEnvSettings, which pulls
#: pydantic_settings + dotenv (26 modules) onto the fast path.
HOST_SUMMARY_DEADLINE_ENV_VAR = "OTTO_COMPLETION_HOST_TIMEOUT"


def _host_summary_deadline() -> float:
    raw = os.environ.get(HOST_SUMMARY_DEADLINE_ENV_VAR)
    if not raw:
        return HOST_SUMMARY_DEADLINE_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return HOST_SUMMARY_DEADLINE_SECONDS
    return value if value > 0 else HOST_SUMMARY_DEADLINE_SECONDS


@dataclass(frozen=True)
class LinkInputsRow:
    """One lab source's declared links, as the completion enumeration collected them."""

    source: str
    """The source's label."""

    entries: list["DeclaredLinkEntry"]
    """Every raw ``links`` entry the source declares, for all of its labs."""

    scope: "LabScope | None"
    """The source's lab scope (:func:`~otto.labs.lab_scope_of`), or ``None`` when it has none."""


@dataclass(frozen=True)
class ProjectEnumeration:
    """What one project's host enumeration produced, and what it left out.

    ``drops`` is the outlet (:mod:`otto.labs.drops`): every entry, file, lab
    or source the best-effort enumeration skipped, with the reason, plus the
    enumeration's own failure or deadline when it had one. Stored beside the
    summaries in the per-process memo so the writer collects every one of
    them from ONE enumeration, one view and so one render per entry, and
    served by ``otto cache info`` from the ``names`` payload.
    """

    summaries: list["HostSummary"] = field(default_factory=list)
    drops: list["HostDrop"] = field(default_factory=list)
    lab_names: list[str] = field(default_factory=list)
    """Every lab the project's sources declare now, sorted (``--lab`` completion).

    Set only by the names-only enumeration (:func:`_project_lab_names`),
    which loads no lab and summarizes no host."""
    link_inputs: list[LinkInputsRow] = field(default_factory=list)
    """Each source's declared links, in source order (``otto link`` completion)."""
    timed_out: bool = False
    """Whether :func:`_bounded` gave up on the enumeration at its deadline."""


def _bounded(
    work: "Callable[[threading.Event], ProjectEnumeration]",
    project: "Project",
    *,
    on_abandon: "Callable[[str], None] | None" = None,
) -> ProjectEnumeration:
    """Run *work*, giving up after :func:`_host_summary_deadline`.

    A daemon thread, so a backend still blocked at process exit cannot keep
    the completion process alive. Deliberately NOT ``signal.alarm``: that is
    main-thread-only and would trample whatever handler the caller installed.
    The thread runs *work* in a fresh :class:`contextvars.Context`, so it
    inherits none of its caller's context (a cancellation, a drop sink) on
    any Python, including one whose threads inherit their creator's.

    *work* is handed an ``abandoned`` event, set when the deadline passes, so
    a probe that finishes LATE can keep quiet — otherwise its own warning
    lands in the middle of whatever command the main thread has moved on to.
    *on_abandon*, when given, is called at that same moment with the
    deadline drop's reason; it must not block, so the deadline holds.

    Catches ``BaseException``, not ``Exception``: the containment that keeps
    completion from crashing the shell lives in the callee, and an escape
    here would reach ``threading.excepthook`` and print a full traceback to
    the user's terminal mid-TAB.
    """
    import contextvars
    import threading

    from ..labs.drops import HostDrop

    deadline = _host_summary_deadline()
    box: list[ProjectEnumeration] = []
    abandoned = threading.Event()

    def _run() -> None:
        with contextlib.suppress(BaseException):  # see the docstring
            box.append(work(abandoned))

    thread = threading.Thread(target=lambda: contextvars.Context().run(_run), daemon=True)
    thread.start()
    _await_worker(thread, deadline)
    if thread.is_alive():
        abandoned.set()
        reason = (
            f"host source did not answer within {deadline}s — offering no hosts for it. "
            f"Raise {HOST_SUMMARY_DEADLINE_ENV_VAR} if it is merely slow."
        )
        if on_abandon is not None:
            on_abandon(reason)
        logging.getLogger(__name__).warning(f"[completion] {project.root}: {reason}")
        return ProjectEnumeration(
            drops=[HostDrop(where=str(project.root), reason=reason, timed_out=True)],
            timed_out=True,
        )
    # `or ProjectEnumeration()` rather than `box[0]`: a work() returning None
    # would otherwise hand every caller a None to read attributes off.
    return (box[0] if box else None) or ProjectEnumeration()


def _await_worker(thread: "threading.Thread", deadline: float) -> None:
    """Wait for *thread* to finish, for at most *deadline* seconds: when :func:`_bounded` gives up.

    The one moment the deadline is decided, apart from the work it bounds,
    so a test can fire it on an event (the worker reaching a gate) rather
    than on how much work fits in a wall-clock window.
    """
    thread.join(deadline)


@dataclass(frozen=True)
class InventoryResolution:
    """The process inventory view as the host enumeration joins against it (spec 2026-08-28 §8).

    ``view`` is what ``build_inventory_view`` returned over EVERY active
    project plus the user file — every named inventory, resolved as dispatch
    resolves them. ``error`` is set instead when that resolution RAISED (a
    broken declaration of any name): every project then enumerates as empty,
    because a broken declaration fails every lab load at dispatch too, and
    an id that cannot dispatch is worse offered than withheld. Neither is
    set for a resolution built by hand with no inventory at all.
    """

    view: "InventoryView | None" = None
    error: "str | None" = None
    protected: "ProtectedPaths | None" = None
    """A failed resolution's protected-file catalog, from the projects' tables.

    Its lab names and links are still read, through :meth:`enumeration_view`,
    whose renders run under this catalog. ``None`` when even it could not be
    read: then nothing renders (:data:`~otto.inventory.config.NO_CATALOG`)."""

    def enumeration_view(self) -> "InventoryView":
        """Return the view the project enumeration reads through: THE fallback decision.

        :attr:`view` when the resolution succeeded; otherwise an empty view
        under :attr:`protected`, so a template renders under the catalog
        dispatch would use, and a view with no catalog renders nothing.
        """
        from ..inventory.view import InventoryView

        if self.view is not None:
            return self.view
        if self.protected is None:
            return InventoryView(inventories={})
        catalog = self.protected
        return InventoryView(inventories={}, protected=lambda: catalog)

    @property
    def memo_key(self) -> "Hashable":
        """Identity for memo keys: the view's ``memo_identity()``, ``none``, or the error.

        The view's identity holds every name's binding (its configuration and
        what it constructed) and the refusing roots, so two selections that
        bind a name differently never share an enumeration, even under one
        display label.
        """
        if self.error is not None:
            return f"error:{self.error}"
        if self.view is None:
            return "none"
        return self.view.memo_identity()


def resolve_process_inventory(projects: "Sequence[Project]") -> InventoryResolution:
    """Resolve the ONE inventory view every project's host enumeration joins against.

    ``build_inventory_view(projects)`` over the whole active set — the same
    resolution, over the same projects, that :func:`otto.context.open_context`
    and the invoke preamble make for dispatch — never per project. It
    constructs every named inventory and does no I/O. Until 2026-09-03 each project
    was enumerated against ``build_inventory([project])``: its OWN declaration,
    else the user file. A workspace whose ``[inventory]`` lives in one project
    and whose referencing hosts live in another therefore dispatched those
    hosts (``otto lab show`` showed them) while completion never offered them,
    and cached that answer for a day. Spec §8 is one resolution per process,
    first hit across the active projects; this is the completion side of it.

    Never raises: a broken declaration is logged ONCE here and recorded on the
    result, so :func:`project_host_summaries` answers empty for every project without
    each of them repeating the warning. The memo key is taken and hashed
    here too, inside the same catch, so :attr:`InventoryResolution.memo_key`
    cannot raise later on the TAB path (a third-party label that is not
    hashable, say).
    """
    from ..inventory.config import build_inventory_view

    try:
        view = build_inventory_view(projects=list(projects))
        # The key the memo actually hashes, so an unhashable binding is this
        # resolution's error rather than a TypeError on the TAB path.
        hash(InventoryResolution(view=view).memo_key)
    except Exception as e:  # noqa: BLE001 — completion never crashes the shell
        logging.getLogger(__name__).warning(
            f"[completion] the host inventory could not be resolved, so no host "
            f"completes until it is fixed: {e}"
        )
        return InventoryResolution(
            error=f"{type(e).__name__}: {e}", protected=_fallback_protection(projects)
        )
    return InventoryResolution(view=view)


def _fallback_protection(projects: "Sequence[Project]") -> "ProtectedPaths | None":
    """Return the catalog a failed resolution's renders run under; ``None`` when it cannot be read.

    The deferred view's catalog (:func:`~otto.inventory.config.deferred_inventory_view`),
    the one dispatch's lazy path computes: it reads the projects' and the
    user file's tables as written, so a declaration that fails to build
    still protects every path it names, and a user file that cannot be read
    gives a catalog under which nothing renders
    (:func:`~otto.inventory.config.unreadable_user_catalog`).
    """
    from ..inventory.config import deferred_inventory_view

    try:
        return deferred_inventory_view(projects=list(projects)).protected()
    except Exception:  # noqa: BLE001 - no catalog: nothing renders (NO_CATALOG)
        return None


def project_host_summaries(
    project: "Project", resolution: InventoryResolution, *, profiles: "ProfileContext"
) -> list["HostSummary"]:
    """Every host *project*'s configured host source knows — best-effort.

    *resolution* is the process inventory from :func:`resolve_process_inventory`
    over the WHOLE active project list, resolved by the caller once per pass and
    handed to every project: a referenced entry joins against the same inventory
    it dispatches through, whichever project declared it. A failed resolution
    answers empty here for every project, warned once where it failed.
    *profiles* is likewise the data profiles of the whole project list
    (:meth:`~otto.host.os_profile.ProfileContext.from_projects`), so a host may
    select another selected project's table.

    Goes through the project's own ``[[lab.sources]]`` backends rather than
    reading its ``lab.json`` files directly, so a project with a custom host
    source gets completion from it (previously a custom backend contributed
    nothing here — completion only ever saw ``lab.json``).

    Scoped PER PROJECT: each project contributes the hosts of its own sources, and
    the container ids synthesized below pair a project's ``[docker]`` composes
    with its own docker-capable parents. Dispatch composes the SAME per-project
    source lists into one backend (``build_lab_sources``), so the two agree on
    which sources exist; they differ only in that completion keeps each project's
    hosts separate where dispatch merges them (later sources overriding
    earlier ones). The readers that need a host's LABS read the merged answer
    instead (:func:`_process_host_summaries`).

    Never raises, and never hangs: an unregistered backend, malformed
    settings, or a backend that explodes yields an empty list, because every
    caller is a completion path that must not crash the shell — and one that
    STALLS is bounded by :data:`HOST_SUMMARY_DEADLINE_SECONDS` rather than
    left to wedge the user's TAB. Logged at WARNING, not DEBUG: a
    transiently-unreachable custom backend would otherwise write an EMPTY host
    list into a cache that is then served for the next 24 hours, silently.
    """
    if resolution.error is not None:
        return []
    return _project_enumeration(project, resolution, profiles).summaries


def project_host_drops(
    project: "Project", resolution: InventoryResolution, *, profiles: "ProfileContext"
) -> list["HostDrop"]:
    """Return what *project*'s enumeration left OUT, with reasons — the outlet's read side.

    The same memoized enumeration :func:`project_host_summaries` reads, so
    asking costs nothing extra. A failed inventory resolution is NOT a drop:
    nothing is enumerated, and — its digest being ephemeral — nothing is
    written that ``otto cache info`` could read a drop from. That case is
    reported on the ``inventory`` line instead (:func:`describe_inventory`).
    """
    if resolution.error is not None:
        return []
    return list(_project_enumeration(project, resolution, profiles).drops)


def _project_enumeration(
    project: "Project", resolution: InventoryResolution, profiles: "ProfileContext"
) -> ProjectEnumeration:
    """Return *project*'s one enumeration through *resolution*, bounded and memoized.

    A failed resolution enumerates through an empty view under the
    projects' protected-file catalog (:meth:`InventoryResolution.enumeration_view`):
    its summaries and drops are never read (:func:`project_host_summaries`),
    and its links are what a listing with no inventory gives. The project's
    names (:func:`_project_lab_names`) are read first, through the same view,
    so the two share each render. When the names were given up on at their
    deadline, that give-up is this enumeration's too: the summaries would
    repeat the status read that stalled, so a stalled backend costs one
    deadline, never a second worker and a second wait. On the deadline, the
    project's renders in the view's memo are cancelled
    (:meth:`~otto.templating.memo.RenderMemo.cancel`), so the abandoned worker
    starts no further render or discovery and publishes nothing.
    """
    key = _enumeration_key(project, resolution, profiles, kind="full")
    cached = _SUMMARY_MEMO.get(key)
    if cached is None:
        view = resolution.enumeration_view()
        # The names first, on this same view, so its renders are shared and a
        # deadline in the summaries below never costs the names (``--lab``).
        names = _names_enumeration(project, resolution, profiles, view=view)
        if names.timed_out:
            cached = names  # one stalled status read, one deadline (docstring)
        else:
            cached = _bounded(
                lambda abandoned: _enumerate_host_summaries(project, view, profiles, abandoned),
                project,
                on_abandon=lambda reason: view.render_memo.cancel(
                    scope=project.root, reason=reason
                ),
            )
        _SUMMARY_MEMO[key] = cached
    return cached


def _project_lab_names(
    project: "Project",
    resolution: InventoryResolution,
    profiles: "ProfileContext",
    *,
    view: "InventoryView | None" = None,
) -> list[str]:
    """Return the labs *project*'s sources declare now: the names-only enumeration, bounded.

    Each source's status read alone
    (:meth:`~otto.labs.CompositeLabRepository.declared_names_in_view`), so a
    legacy backend's labs are never loaded and no host is summarized: the
    names never wait on, nor time out with, the host summaries. Bounded by
    the completion deadline on its own, through *view* (``None``: the
    resolution's :meth:`~InventoryResolution.enumeration_view`), and
    memoized beside the full enumeration; on its deadline the project's
    renders in the view's memo are cancelled, as the full enumeration's are.
    """
    return _names_enumeration(project, resolution, profiles, view=view).lab_names


def _names_enumeration(
    project: "Project",
    resolution: InventoryResolution,
    profiles: "ProfileContext",
    *,
    view: "InventoryView | None",
) -> ProjectEnumeration:
    """Return :func:`_project_lab_names`'s whole enumeration, its deadline included; memoized."""
    key = _enumeration_key(project, resolution, profiles, kind="names")
    cached = _SUMMARY_MEMO.get(key)
    if cached is None:
        names_view = resolution.enumeration_view() if view is None else view
        cached = _bounded(
            lambda abandoned: _enumerate_lab_names(project, names_view, profiles, abandoned),
            project,
            on_abandon=lambda reason: names_view.render_memo.cancel(
                scope=project.root, reason=reason
            ),
        )
        _SUMMARY_MEMO[key] = cached
    return cached


def _enumeration_key(
    project: "Project",
    resolution: InventoryResolution,
    profiles: "ProfileContext",
    *,
    kind: Literal["full", "names"],
) -> "tuple[str, Hashable, ProfileContext, str, str]":
    """Return the memo key of *project*'s *kind* of enumeration through *resolution*.

    Keyed on the (hashable) profiles themselves, not their digest: the memo
    is in-process only, and a digest of a profile holding a secret would
    read, or create, the install's key on a TAB. The user settings file's
    identity is the fifth element: a referenced user lab source's options
    live there, and an edit to it (``otto init`` in the same process) clears
    the user-settings memo but not this one.
    """
    from .user_settings import user_settings_identity

    root = str(getattr(project, "root", project))
    return (root, resolution.memo_key, profiles, kind, user_settings_identity())


#: Per-process memo, keyed by project root, the inventory view's memo key, the
#: data profiles (another project selection may resolve a host differently),
#: the kind of enumeration (the full one, or the names alone) and the user
#: settings file's identity (a referenced user lab source). Three collectors
#: enumerate the same project on one cache-write pass; without this a stalled
#: backend cost three deadlines and — worse — could time out for one collector
#: and not another, writing a cache where `otto host <TAB>` is full and
#: `otto docker --parent <TAB>` is empty. Process-lifetime only, like the cache
#: itself; nothing invalidates it because nothing lives long enough to need to.
_SUMMARY_MEMO: "dict[tuple[str, Hashable, ProfileContext, str, str], ProjectEnumeration]" = {}


def _enumerate_lab_names(
    project: "Project",
    view: "InventoryView",
    profiles: "ProfileContext",
    abandoned: "threading.Event | None" = None,
) -> ProjectEnumeration:
    """Read the labs *project*'s own sources declare, through *view*, and nothing else.

    The names half of :func:`_enumerate_host_summaries`, under the same
    cancellation and drop sink, through the same composite method its host
    listing matches summaries against, so there is one status reader. A
    failure (a backend that raises, a source that fails to build) is
    recorded as the host listing's would be, and declares no name.
    """
    from ..labs.drops import collecting_drops
    from ..labs.sources import build_lab_sources
    from ..labs.views import labs_view
    from ..templating.memo import cancellation

    names: list[str] = []
    with collecting_drops() as drops, cancellation(view.render_memo.cancelled(project.root)):
        try:
            repository = build_lab_sources(projects=[project], profiles=profiles)
            names = repository.declared_names_in_view(view=labs_view(view=view))
        except Exception as e:  # noqa: BLE001 — completion never crashes the shell
            _record_enumeration_failure(project, e, listing="hosts", abandoned=abandoned)
    return ProjectEnumeration(drops=list(dict.fromkeys(drops)), lab_names=names)


def _enumerate_host_summaries(
    project: "Project",
    view: "InventoryView",
    profiles: "ProfileContext",
    abandoned: "threading.Event | None" = None,
) -> ProjectEnumeration:
    """Enumerate *project*'s own sources through *view*, the resolution's enumeration view.

    One pass over one view, so each entry renders once: the composite's
    host listing (:meth:`~otto.labs.CompositeLabRepository.host_listing_in_view`:
    the summaries and every source's declared labs) and each source's
    declared links (:func:`_link_inputs`). Each source resolves its
    references through *view* as its project sees it, so a qualified host
    resolves through its named inventory, a summary carries its
    ``inventory_ref`` and a bare reference the project refuses (D1) is one
    drop. Anything raised, a ``default`` that cannot be built included, is a
    drop too: completion never raises.

    Runs under the project's cancellation
    (:meth:`~otto.templating.memo.RenderMemo.cancelled` of the view's memo):
    once :func:`_bounded` gives up on it, no render or inventory discovery
    starts, and what a cancelled call raised is reported as the deadline
    (``otto.labs.drops.is_timeout``), never as the source's failure.
    """
    from ..labs.drops import collecting_drops
    from ..labs.sources import build_lab_sources
    from ..labs.views import labs_view
    from ..templating.memo import cancellation

    listing_view = labs_view(view=view)
    # The sink is opened HERE, on the enumerating thread (`_bounded` runs this
    # on a worker), so every skip the backends record lands in this list.
    with collecting_drops() as drops, cancellation(view.render_memo.cancelled(project.root)):
        repository: "CompositeLabRepository | None" = None
        summaries: "list[HostSummary]" = []
        link_inputs: list[LinkInputsRow] = []
        try:
            repository = build_lab_sources(projects=[project], profiles=profiles)
            summaries = repository.host_listing_in_view(view=listing_view).summaries
        except Exception as e:  # noqa: BLE001 — completion never crashes the shell
            _record_enumeration_failure(project, e, listing="hosts", abandoned=abandoned)
        try:
            link_inputs = _link_inputs(project, repository, view=listing_view, profiles=profiles)
        except Exception as e:  # noqa: BLE001 — completion never crashes the shell
            _record_enumeration_failure(project, e, listing="links", abandoned=abandoned)
    # One enumeration loads the documents more than once (labs, then
    # summaries, then links), so a malformed file is recorded once per load;
    # the outlet reports each drop once. dict.fromkeys keeps first-seen order.
    return ProjectEnumeration(
        summaries=summaries, drops=list(dict.fromkeys(drops)), link_inputs=link_inputs
    )


_FAILED_LISTING = {"hosts": "host source failed", "links": "could not list links"}
"""The drop's reason prefix when an enumeration's listing of hosts, or of links, failed."""


def _record_enumeration_failure(
    project: "Project",
    error: Exception,
    *,
    listing: Literal["hosts", "links"],
    abandoned: "threading.Event | None",
) -> None:
    """Record why *project*'s *listing* (its hosts, or its links) failed: the deadline, or a fault.

    Called inside the enumeration's drop sink. A cancelled operation
    (``otto.labs.drops.is_timeout``) is the deadline the main thread already
    reported: a ``timed_out`` drop, and no warning. Any other failure of an
    enumeration nobody gave up on is warned about, then skipped by the skip
    rule (``otto.labs.drops.skip_failure``): a refusal recorded its own drop.
    """
    from ..labs.drops import is_timeout, record_drop, skip_failure

    where = str(project.root)
    if is_timeout(error):
        record_drop(where, str(error), timed_out=True)
        return
    if abandoned is None or not abandoned.is_set():
        logging.getLogger(__name__).warning(
            f"[completion] could not enumerate {listing} for {project.root}: {error}"
        )
    skip_failure(where=where, error=error, reason=f"{_FAILED_LISTING[listing]}: {error}")


def _link_inputs(
    project: "Project",
    repository: "CompositeLabRepository | None",
    *,
    view: "InventoryView",
    profiles: "ProfileContext",
) -> list[LinkInputsRow]:
    """Return each known source's declared links, in source order, best-effort.

    The composite's own per-source listing
    (:meth:`~otto.labs.CompositeLabRepository.declared_links_in_view`), each
    row with its source's lab scope. A source whose links the composite
    cannot read (it lacks :class:`~otto.labs.SupportsDeclaredLinks`) has the
    links of the files it lists read raw, as before the capability existed;
    so has every known source when *repository* could not be built, each
    with no scope.
    """
    if repository is None:
        return [
            LinkInputsRow(source=state.pending.label, entries=_raw_link_entries(state), scope=None)
            for state in _known_sources(project, profiles=profiles)
        ]
    listed = repository.declared_links_in_view(view=view)
    raw = (
        {}
        if all(row.entries is not None for row in listed)
        else {state.pending.label: state for state in _known_sources(project, profiles=profiles)}
    )
    return [
        LinkInputsRow(
            source=row.source.label,
            entries=_raw_link_entries(raw[row.source.label])
            if row.entries is None
            else row.entries,
            scope=row.scope,
        )
        for row in listed
    ]


def _known_sources(project: "Project", *, profiles: "ProfileContext") -> "list[LabSourceState]":
    """Return *project*'s known sources as the enumeration's build prepared them; ``[]`` if none.

    :func:`~otto.labs.sources.prepared_lab_sources` hands back the states the
    build cached for these profiles, so nothing is prepared again. A project
    whose sources do not prepare contributes no links (the host listing
    reports it).
    """
    from ..labs.errors import LabRepositoryError
    from ..labs.sources import prepared_lab_sources

    try:
        states = prepared_lab_sources(project, profiles=profiles)
    except LabRepositoryError:
        return []
    return [state for state in states if state.is_known()]


def _raw_link_entries(state: "LabSourceState") -> "list[DeclaredLinkEntry]":
    """Return the ``links`` entries of every file *state* lists, read raw, best-effort."""
    from ..link.derive import DeclaredLinkEntry

    return [
        DeclaredLinkEntry(origin=lab_file, index=index, entry=entry)
        for lab_file in state.lab_files()
        for index, entry in enumerate(_read_lab_links(lab_file))
    ]


def collect_host_drops(projects: list["Project"]) -> list[dict[str, Any]]:
    """Everything host enumeration left out, per project: the ``names`` payload's ``host_drops``.

    ``[{"project", "where", "reason", "timed_out"}, ...]``, JSON-shaped for the
    cache. Read back by ``otto cache info``, which is the outlet: a TAB stays
    silent by contract, and this is where its silence gets explained.
    ``timed_out`` carries :attr:`~otto.labs.drops.HostDrop.timed_out` to the
    builder, which stores a payload holding one on the short TTL
    (:func:`host_drops_timed_out`). Enumerates nothing of its own — it reads
    the same memo the id collectors filled.
    """
    resolution = resolve_process_inventory(projects)
    profiles = _profiles(projects)
    out: list[dict[str, Any]] = []
    for project in projects:
        label = getattr(project, "name", None) or str(project.root)
        out.extend(
            {
                "project": str(label),
                "where": drop.where,
                "reason": drop.reason,
                "timed_out": drop.timed_out,
            }
            for drop in project_host_drops(project, resolution, profiles=profiles)
        )
    return out


def collect_docker_capable_host_ids(projects: list["Project"]) -> list[str]:
    """Enumerate host IDs that can host containers (``docker_capable``).

    Used as the completion source for ``otto docker --parent <TAB>`` and any
    other surface that should be limited to docker-capable parents.
    Mirrors :func:`collect_host_ids` (no :func:`otto.bootstrap.bootstrap` call
    needed; safe in the completion fast path).

    The flag is read from the resolved host identity, so a host whose
    ``os_profile`` defaults ``docker_capable`` counts here — it always did in
    :func:`collect_host_ids`, which read the constructed host, and the two
    now agree.
    """
    ids: set[str] = set()
    resolution = resolve_process_inventory(projects)
    profiles = _profiles(projects)
    for project in projects:
        for summary in project_host_summaries(project, resolution, profiles=profiles):
            if summary.docker_capable:
                ids.add(summary.id)
    return sorted(ids)


def inventory_names_by_owner(projects: "Sequence[Project]") -> "dict[str, list[str | None]]":
    """Every inventory name the settings declare, each to its declarers: ``--inventory``'s owners.

    :func:`~otto.inventory.config.inventory_names_by_owner`'s answer, the
    deferred catalog's own enumeration, so a TAB never builds or fetches an
    inventory. ``None`` stands for the user file. Never raises: any error
    yields ``{}``.
    """
    from ..inventory.config import inventory_names_by_owner as declared

    try:
        return declared(projects=projects)
    except Exception as e:  # noqa: BLE001 — completion never crashes the shell
        logging.getLogger(__name__).debug(f"[completion] could not list inventory names: {e}")
        return {}


def collect_inventory_names(projects: "Sequence[Project]") -> list[str]:
    """Every inventory name the settings declare: ``otto inventory … --inventory <TAB>``.

    ``default`` when any file binds it, and every ``[[inventories]]`` name,
    from the projects' settings and the user file alone: the keys of
    :func:`inventory_names_by_owner`, sorted. A user file that cannot be read
    contributes no names. Never raises: any error yields ``[]``.
    """
    return sorted(inventory_names_by_owner(projects))


def docker_use_cases_by_owner(projects: "Sequence[Project]") -> "dict[str, list[str]]":
    """Every declared use-case to its declaring projects: the use-case payload's owners.

    :func:`~otto.config.scope.declared_use_cases_by_owner`, the enumeration
    dispatch reads the declared use-cases from.
    """
    # Function-scope like every other import here; free, since the projects
    # passed in were built by otto.config.project, which loaded scope.
    from .scope import declared_use_cases_by_owner

    return declared_use_cases_by_owner(projects)


def collect_docker_use_case_names(projects: "Sequence[Project]") -> list[str]:
    """Enumerate every ``[[docker.use_cases]]`` name the active projects declare.

    The completion source for ``otto docker compose build|up|down <TAB>``. Read
    straight off parsed settings — no lab, no host source, no
    :func:`otto.bootstrap.bootstrap` call — so it is safe in the completion
    fast path, the same property :func:`collect_docker_capable_host_ids` has.

    Deduped across projects on purpose: one use-case name shared by three projects is
    ONE use-case (that sharing is the whole mechanism, spec §3.1), not three
    completions of the same word. The keys of :func:`docker_use_cases_by_owner`,
    sorted.
    """
    return sorted(docker_use_cases_by_owner(projects))


def docker_images_by_owner(projects: "Sequence[Project]") -> "dict[str, list[str]]":
    """Every declared image name to its declaring projects: the image payload's owners.

    :func:`~otto.config.scope.declared_images_by_owner`, the enumeration the
    build verbs check a selection against.
    """
    from .scope import declared_images_by_owner

    return declared_images_by_owner(projects)


def collect_docker_image_names(projects: "Sequence[Project]") -> list[str]:
    """Every ``[[docker.images]]`` name the active projects declare, sorted, each once.

    The completion source for ``build IMAGE…`` / ``compose build USE_CASE IMAGE…``:
    the keys of :func:`docker_images_by_owner`. Parsed settings only — no lab,
    no bootstrap — like the use-case names.
    """
    return sorted(docker_images_by_owner(projects))


def docker_services_by_owner(
    projects: "Sequence[Project]",
) -> "dict[str, dict[str, list[str]]]":
    """Each declared use-case to its services, each to its projects: the services' owners.

    :func:`~otto.config.scope.declared_services_by_owner`, nested as the
    ``docker_services_by_use_case`` payload is.
    """
    from .scope import declared_services_by_owner

    return declared_services_by_owner(projects)


def collect_docker_services_by_use_case(projects: "Sequence[Project]") -> dict[str, list[str]]:
    """Each declared use-case to the sorted union of services its composes declare.

    The completion source for ``SERVICE…`` once a ``USE_CASE`` is on the line:
    :func:`docker_services_by_owner`'s use-cases, each with its services'
    names, sorted. A use-case shared by several projects is one use-case
    (parent spec §3.1), so its services are the union across them.
    """
    return {
        use_case: sorted(services)
        for use_case, services in sorted(docker_services_by_owner(projects).items())
    }


def active_projects_by_owner(projects: "Sequence[Project]") -> "dict[str, list[str]]":
    """Every active project's name to itself: ``--project``'s owners."""
    return {project.name: [project.name] for project in projects}


def collect_active_project_names(projects: "Sequence[Project]") -> list[str]:
    """Every active project's name, sorted: the completion source for ``--project``."""
    return sorted(active_projects_by_owner(projects))


def _declared_container_ids(project: "Project", parents: list[str]) -> list[str]:
    """Return the container host ids *project*'s ``[docker]`` settings declare under *parents*.

    The one spelling of a declared container's id on the completion side:
    :func:`_container_ids_by_lab`, which every host collector reads, calls it.
    """
    docker = getattr(project, "docker_settings", None)
    if docker is None or not docker.composes:
        return []
    # Mirror `register_declared_container_hosts`' branch, id shape for id
    # shape: a project declaring `[[docker.use_cases]]` registers
    # `<parent>.<usecase>.<service>` placeholders (spec §9) and takes the
    # use-case branch INSTEAD OF the legacy composes walk, never both.
    # Synthesizing `<parent>.<project>.<service>` here regardless made
    # completion offer an id nothing registers whenever a use-case is not
    # named after its project — the exact id the user needs never completes,
    # while `otto lab show` shows it. (The sample projects name their
    # use-cases after themselves, which is why the divergence hid.)
    #
    # *parents* are every parent a run may place the lab's placeholders on
    # (:func:`_placeholder_parents_by_lab`), and
    # `register_declared_container_hosts` registers its use-case AND legacy
    # placeholders under one of them.
    middles_for: "dict[str, set[str]]" = {}  # service -> id middle segments
    # getattr, like `docker_settings` above: this is the completion fast
    # path, which must not crash on a settings object that predates the
    # field (or on a test double that never grew it).
    if getattr(docker, "use_cases", ()):
        from .scope import declared_services_by_owner

        # An unresolvable handle is settings the schema would reject;
        # completion never crashes on bad data, it just offers nothing for it.
        for use_case, services in declared_services_by_owner([project]).items():
            for service in services:
                middles_for.setdefault(service, set()).add(use_case)
    else:
        for compose in docker.composes:
            for service in compose.services:
                middles_for.setdefault(service, set()).add(project.name)

    return [
        f"{parent}.{middle}.{service}".lower()
        for parent in parents
        for service, middles in middles_for.items()
        for middle in middles
    ]


def default_parent_from_summaries(summaries: "list[HostSummary]") -> "str | None":
    """Return the parent a lab defaults to, by the one rule, from summaries alone.

    Mirrors :func:`otto.docker.observe.default_docker_parent` outcome for
    outcome: one capable host -> it; several -> the strictly highest
    ``docker_priority``; a tie at the top or no capable host -> ``None`` (the
    verb would refuse; the cache carries nothing). Change both or neither.
    """
    capable = [s for s in summaries if s.docker_capable]
    if not capable:
        return None
    if len(capable) == 1:
        return capable[0].id
    top = max(s.docker_priority for s in capable)
    ranked = [s.id for s in capable if s.docker_priority == top]
    return ranked[0] if len(ranked) == 1 else None


def _process_host_summaries(
    projects: "Sequence[Project]", resolution: InventoryResolution, profiles: "ProfileContext"
) -> "list[HostSummary]":
    """Every host summary of this process, one per id, with its labs resolved process-wide.

    The one answer to "which labs is this host in" for every by-lab reader
    (:func:`_summaries_by_lab`, :func:`collect_host_ids`,
    :func:`collect_host_ids_by_lab`). ``--lab`` composes every active project's
    sources into one lab, so the hosts of a lab are decided across projects;
    each project's own summaries are decided alone (:func:`project_host_summaries`),
    which leaves a host out of a lab that loads it:

    - an id two projects both list is one summary: the first project's fields,
      with the labs and lab patterns of every project's summary of that id
      unioned in first-seen order;
    - each summary's patterns are then resolved against the lab names EVERY
      project declares (:func:`~otto.labs.composite.names_matching_patterns`,
      the one the composite's merge calls), not only its own project's. A
      pattern never adds a name nobody declares, and a summary with no labs
      and no patterns stays as it is.

    Reads only what the collectors already read: each project's summaries and
    names, bounded and memoized (:func:`project_host_summaries`,
    :func:`_project_lab_names`). A failed inventory resolution answers
    nothing, as every collector does, and reads no names.
    """
    import dataclasses

    from ..labs.composite import names_matching_patterns

    if resolution.error is not None:
        return []
    merged: dict[str, HostSummary] = {}
    for project in projects:
        for summary in project_host_summaries(project, resolution, profiles=profiles):
            kept = merged.get(summary.id)
            if kept is None:
                merged[summary.id] = dataclasses.replace(
                    summary, labs=list(summary.labs), lab_patterns=list(summary.lab_patterns)
                )
                continue
            kept.labs.extend(n for n in summary.labs if n not in kept.labs)
            kept.lab_patterns.extend(p for p in summary.lab_patterns if p not in kept.lab_patterns)
    names = list(
        dict.fromkeys(
            name
            for project in projects
            for name in _project_lab_names(project, resolution, profiles)
        )
    )
    for summary in merged.values():
        if summary.lab_patterns:
            summary.labs.extend(
                n
                for n in names_matching_patterns(patterns=summary.lab_patterns, names=names)
                if n not in summary.labs
            )
    return list(merged.values())


def _summaries_by_lab(
    projects: "Sequence[Project]", resolution: InventoryResolution, profiles: "ProfileContext"
) -> "dict[str, list[HostSummary]]":
    """Every enumerable host summary grouped by lab, a host once however many projects list it."""
    by_lab: dict[str, list[HostSummary]] = {}
    for summary in _process_host_summaries(projects, resolution, profiles):
        for lab in summary.labs:
            by_lab.setdefault(lab, []).append(summary)
    return by_lab


def _default_parents_by_lab(
    projects: "Sequence[Project]", resolution: InventoryResolution, profiles: "ProfileContext"
) -> dict[str, str]:
    """Each lab to its default docker parent; a lab the rule refuses is absent."""
    out: dict[str, str] = {}
    for lab, summaries in sorted(_summaries_by_lab(projects, resolution, profiles).items()):
        parent = default_parent_from_summaries(summaries)
        if parent is not None:
            out[lab] = parent
    return out


def collect_docker_default_parent_by_lab(projects: list["Project"]) -> dict[str, str]:
    """Each lab to the parent the docker verbs default to; a lab the rule refuses is absent."""
    return _default_parents_by_lab(
        projects, resolve_process_inventory(projects), _profiles(projects)
    )


def _placeholder_parents_by_lab(
    projects: "Sequence[Project]", resolution: InventoryResolution, profiles: "ProfileContext"
) -> dict[str, list[str]]:
    """Each lab to every parent a run may place its declared containers on; none: absent.

    A run places a lab's placeholders under the default parent among the
    hosts its participating projects target, and under the host of each
    ``docker_compose`` product
    (``otto.docker.compose.register_declared_container_hosts``); a verb's
    ``--parent`` may name any docker-capable host. A TAB, loading no lab,
    judges none of that, so this is the superset: the lab's
    canonical default parent (:func:`_default_parents_by_lab`, the whole lab
    and every project), then every other docker-capable host of the lab, in
    the lab's host order. A host that cannot run docker is never a parent.
    """
    canonical = _default_parents_by_lab(projects, resolution, profiles)
    out: dict[str, list[str]] = {}
    for lab, summaries in sorted(_summaries_by_lab(projects, resolution, profiles).items()):
        parents = [canonical[lab]] if lab in canonical else []
        parents += [s.id for s in summaries if s.docker_capable and s.id not in parents]
        if parents:
            out[lab] = parents
    return out


def _container_ids_by_lab(
    projects: "Sequence[Project]", resolution: InventoryResolution, profiles: "ProfileContext"
) -> dict[str, dict[str, list[str]]]:
    """Each lab to the declared container ids a run may place in it, each to its projects.

    THE completion-side enumeration of declared containers: every
    placeholder parent of the lab (:func:`_placeholder_parents_by_lab`) paired
    with each project's declared services (:func:`_declared_container_ids`).
    An id two projects declare names both, once each, in *projects* order.
    The host collectors and :func:`container_ids_by_owner` all read it.
    """
    out: dict[str, dict[str, list[str]]] = {}
    for lab, parents in _placeholder_parents_by_lab(projects, resolution, profiles).items():
        ids = out.setdefault(lab, {})
        for project in projects:
            for container_id in _declared_container_ids(project, parents):
                owners = ids.setdefault(container_id, [])
                if project.name not in owners:
                    owners.append(project.name)
    return out


def container_ids_by_owner(projects: "Sequence[Project]") -> dict[str, list[str]]:
    """Every declared container id, across labs, to the projects declaring it: hosts' owners.

    Flat: an id in several labs (a parent in both) names the union of its
    owners there. A physical or built-in host is unowned, so it is absent;
    which lab holds an id is ``hosts_by_lab``'s to say
    (:func:`collect_host_ids_by_lab`), so one lookup serves one lab, a
    composed lab and no lab alike.
    """
    out: dict[str, list[str]] = {}
    by_lab = _container_ids_by_lab(
        projects, resolve_process_inventory(projects), _profiles(projects)
    )
    for ids in by_lab.values():
        for container_id, owners in ids.items():
            kept = out.setdefault(container_id, [])
            kept.extend(o for o in owners if o not in kept)
    return dict(sorted(out.items()))


def collect_host_ids(projects: list["Project"], lab_names: list[str] | None = None) -> list[str]:
    """Enumerate every host ID reachable via the configured lab search paths.

    Enumerates each project's configured host source (see
    :func:`project_host_summaries`), whose ids are resolved through the same
    validation the host factory applies, so the resulting IDs match what
    ``get_host`` will look up at runtime. Also
    synthesizes container host IDs of the form ``<parent>.<project>.<service>``
    (``<parent>.<usecase>.<service>`` for a use-case project) from each
    project's ``[docker]`` settings so declared container hosts are
    tab-completable before they're actually brought up — under every parent a
    run may place them on (:func:`_placeholder_parents_by_lab`), so a lab with
    none offers none.

    When *lab_names* is given, only hosts in one of those labs
    (:func:`_process_host_summaries`) are enumerated — the completion source for ``otto host <TAB>``
    once a lab is selected via ``-l``/``--lab``/``OTTO_LAB``. Container IDs are
    scoped the same way (only the selected labs' placeholder parents).
    The built-in hosts are always seeded regardless of the filter, mirroring
    ``load_lab`` injecting ``local`` into every lab.

    Runs without :func:`otto.bootstrap.bootstrap` having been called, so it's
    safe to call from the completion fast path as well as the cache writer
    on the slow path.

    Returns a sorted, de-duplicated list. Malformed files / entries are
    silently skipped — completion must never crash on bad user data.
    """
    from ..host.builtin_hosts import builtin_host_ids

    wanted = set(lab_names) if lab_names is not None else None

    # Seed with the built-in hosts otto injects into every lab (e.g. `local`) so
    # they are tab-completable in every project, mirroring load_lab's injection.
    ids: set[str] = set(builtin_host_ids())
    resolution = resolve_process_inventory(projects)
    profiles = _profiles(projects)
    for summary in _process_host_summaries(projects, resolution, profiles):
        # Lab filter: keep only hosts in a requested lab.
        if wanted is not None and wanted.isdisjoint(summary.labs):
            continue
        ids.add(summary.id)

    # Container ids sit under each in-scope lab's placeholder parents: the
    # lab's hosts are pooled across projects, as the lab itself is.
    for lab, containers in _container_ids_by_lab(projects, resolution, profiles).items():
        if wanted is None or lab in wanted:
            ids.update(containers)

    return sorted(ids)


def _read_lab_links(lab_file: Path) -> list[dict[str, Any]]:
    """Best-effort read of a lab.json's ``links`` array ([] on any problem).

    Completion must never crash on bad user data, so a file the loader refuses
    is silently empty here. Only for a source without the
    :class:`~otto.labs.SupportsDeclaredLinks` capability (:func:`_link_inputs`):
    a direct read through the one lab-document reader
    (:func:`otto.labs.documents.read_lab_document`), which wraps the
    passwords it parsed before anything else holds the document. A file otto
    does not decode itself (:func:`otto.labs.documents.otto_decodes`) holds
    no links here.
    """
    from ..labs import documents
    from ..labs.errors import LabRepositoryError

    if not documents.otto_decodes(lab_file):
        return []
    try:
        return documents.read_lab_document(lab_file).sections["links"]
    except LabRepositoryError:
        return []


def collect_link_ids(
    projects: list["Project"],
    *,
    loaded_ids: "Collection[str] | None" = None,
    selection: "frozenset[str] | None" = None,
) -> list[str]:
    """Enumerate DECLARED static link ids/names for ``otto link`` completion.

    Each id is the declared ``name`` if set, else the ``lo--hi`` static id,
    built by :func:`~otto.link.model.make_static_link_id` rather than by
    re-spelling its format here. The two agree today — plain string sort
    matches sorting by ``(host, interface)`` whenever the hosts differ — so
    this is drift insurance, bought at the price of one import, in a module
    whose hand-derived host ids already drifted once (6576a6b4).

    *loaded_ids*, when given, is the selected labs' host-id set and
    *selection* their names; an entry is offered only when
    :func:`~otto.link.derive.link_attaches` attaches it: an endpoint is in
    *loaded_ids*, and a scoped source's link only under a selected lab inside
    its scope. That is the SAME decision, through the same function and the
    same :func:`~otto.link.derive.raw_endpoint_host_ids` reading of an entry,
    :func:`~otto.link.derive.resolve_declared_links` makes when deciding which
    links a lab loads. Without it a project's every lab source contributes,
    and under ``-l <lab>`` completion offers links ``find_link`` will refuse.

    IMPLICIT links are deliberately NOT offered, though ``find_link`` accepts
    them: the user did not declare them, and most are guaranteed errors. A
    hop-less host's edge is to ``local``, which ``ensure_not_local_link``
    refuses outright as otto's own path to the bed, and ``otto link list``
    reports it ``impairable=False``. A hop edge between two hosts is placed
    by route like any end with no interface, and is listed and repaired, but
    is not offered here: completing it would need the lab's hosts, which this
    lab-data read does not build.

    Lab-data only — no live scan, no host construction: each source's
    declared entries come from the project's bounded enumeration
    (:func:`_link_inputs`), and a malformed entry is silently skipped:
    completion must never crash on bad data.
    """
    from ..link.derive import link_attaches

    return sorted(
        {
            link.id
            for link in _declared_links(projects)
            if link_attaches(
                endpoint_ids=link.hosts,
                selection=selection,
                loaded_ids=loaded_ids,
                scope=link.scope,
            )
        }
    )


@dataclass(frozen=True)
class _DeclaredLink:
    """One completable link id: its endpoint hosts, under one source scope."""

    id: str
    hosts: list[str]
    """The endpoint host ids of every declaration of :attr:`id` under :attr:`scope`."""
    scope: "LabScope | None"


def _declared_links(projects: list["Project"]) -> list[_DeclaredLink]:
    """Each declared static link id per source scope, first-seen order.

    One row per ``(id, scope)``: an id declared twice under one scope (two
    unscoped sources, two entries) keeps the endpoint hosts of EVERY such
    declaration, so a reader's "any endpoint in the lab" test equals the
    per-entry filter (an id passes if any declaration passes). Declarations
    of one id under different scopes stay apart, each attached under its own.
    Reads each project's bounded enumeration (:func:`_link_inputs`).
    """
    from ..link.derive import raw_endpoint_host_ids
    from ..link.model import LinkEndpoint, make_static_link_id

    resolution = resolve_process_inventory(projects)
    profiles = _profiles(projects)
    out: dict[tuple[str, Hashable], _DeclaredLink] = {}
    for project in projects:
        for row in _project_enumeration(project, resolution, profiles).link_inputs:
            for declared in row.entries:
                entry = declared.entry
                if not isinstance(entry, dict):
                    continue
                raw = raw_endpoint_host_ids(entry)
                name = entry.get("name")
                if isinstance(name, str) and name:
                    link_id = name
                elif len(raw) != 2 or not all(h for h in raw):  # noqa: PLR2004
                    continue
                else:
                    a, b = (LinkEndpoint(host=h) for h in raw)
                    link_id = make_static_link_id(a=a, b=b, name=None)
                link = out.setdefault(
                    (link_id, row.scope), _DeclaredLink(id=link_id, hosts=[], scope=row.scope)
                )
                link.hosts.extend(h for h in raw if h and h not in link.hosts)
    return list(out.values())


def _scope_payload(scope: "LabScope | None") -> "dict[str, list[str]] | None":
    """Return *scope* as a ``links`` row stores it: sorted names and prefixes, or ``None``."""
    if scope is None:
        return None
    return {"names": sorted(scope.names), "prefixes": sorted(scope.prefixes)}


def collect_links(projects: list["Project"]) -> list[dict[str, Any]]:
    """Return declared static links with their endpoint hosts and scope, for cached completion.

    ``[{"id", "hosts", "scope": {"names", "prefixes"} | None}, ...]``, sorted
    by id: the same rows :func:`collect_link_ids` filters live. Storing the
    endpoints and the scope lets a reader apply that filter
    (``otto.link.derive.link_attaches``, which the shim mirrors) without
    reading a lab file.
    """
    rows = sorted(
        _declared_links(projects),
        key=lambda link: (link.id, json.dumps(_scope_payload(link.scope))),
    )
    return [
        {"id": link.id, "hosts": link.hosts, "scope": _scope_payload(link.scope)} for link in rows
    ]


def collect_lab_names(projects: list["Project"]) -> list[str]:
    """Enumerate every lab name each project's host sources declare now.

    A lab is a *declared name* (a ``labs`` table entry, spec §2.1), not a
    directory and not a tag on hosts, so the names come from every project's
    configured backends: each source's status read
    (:func:`~otto.labs.lab_statuses`) through the completion view, in the
    project's bounded names-only enumeration (:func:`_project_lab_names`) —
    not from reading ``lab.json``, which would leave a custom host source
    with no ``--lab`` completion and, worse, empty ``hosts_by_lab`` buckets on
    the warm path while the cold path offered its hosts. A ``jsonnet``
    source's names are the labs its current render declares, never a
    recorded last-known list.

    Bounded by the completion deadline on its own, so it is safe in the
    completion fast path as well as the cache writer, and a slow host
    summary never costs it its names. It may run user code (a custom
    backend's ``list_labs`` or ``list_lab_status``, a template), but never
    loads a lab: only host completion does that, and only for a legacy
    backend with no summaries capability. A source that fails declares
    nothing, and costs no other source its names.
    """
    return sorted({lab for labs in _labs_by_project(projects).values() for lab in labs})


def _labs_by_project(projects: "Sequence[Project]") -> dict[str, list[str]]:
    """Each project's name to the labs its own sources declare now (:func:`_project_lab_names`)."""
    resolution = resolve_process_inventory(projects)
    profiles = _profiles(projects)
    return {project.name: _project_lab_names(project, resolution, profiles) for project in projects}


def collect_offered_lab_names(projects: "Sequence[Project]") -> list[str]:
    """Return the labs ``-l <TAB>`` offers: :func:`~otto.pre_lab_scope.offered_labs`, sorted.

    Over every project's scope record (:func:`collect_project_scopes`) and
    the labs each project's sources declare (:func:`_labs_by_project`, the
    names :func:`collect_lab_names` unions): every known lab while any
    project is undeclared (it takes part under any lab), else every known
    lab some project's ``lab_patterns`` fullmatch.
    Computed at write time for the ``names`` payload's ``offered_labs``, the
    answer with no ``-I`` name on the line
    (:func:`~otto.pre_lab_scope.lab_universe_offered`).
    """
    from ..pre_lab_scope import offered_labs

    return offered_labs(collect_project_scopes(projects), _labs_by_project(projects))


def collect_host_ids_by_lab(projects: list["Project"]) -> dict[str, list[str]]:
    """Map each lab name to its host IDs and declared container ids.

    Membership plus the container ids under the lab's placeholder parents
    (:func:`_container_ids_by_lab`) — exactly what the live path offers.
    Powers lab-scoped ``otto host <TAB>`` completion from the fast cache path:
    the completer unions the buckets for the selected lab(s) and adds the
    always-present built-in hosts. The buckets therefore deliberately EXCLUDE
    built-ins — the "``local`` is in every lab" policy lives in the completer,
    in one place, shared with the live fallback (:func:`collect_host_ids` with
    ``lab_names``). Keeping buckets to true membership also means a bogus lab
    name resolves to exactly the built-ins on both the warm and cold paths.

    Built by the ``labs_hosts`` builder only. Even so it enumerates ONCE and
    groups by membership rather than calling :func:`collect_host_ids` per lab:
    that shape was O(labs²) backend queries for a non-file host source, which
    the live TTL for those sources (:func:`lab_sources_unfingerprinted`) would
    have made a recurring cost rather than a once-a-day one.
    """
    from ..host.builtin_hosts import builtin_host_ids

    builtins = set(builtin_host_ids())
    # Seed every known lab so one whose hosts all fail to enumerate still gets
    # an (empty) bucket, keeping this shape identical to the per-lab form.
    by_lab: dict[str, set[str]] = {lab: set() for lab in collect_lab_names(projects)}
    resolution = resolve_process_inventory(projects)
    profiles = _profiles(projects)
    for summary in _process_host_summaries(projects, resolution, profiles):
        if summary.id in builtins:
            continue
        for lab in summary.labs:
            by_lab.setdefault(lab, set()).add(summary.id)
    # The declared container ids belong to the lab whose placeholder parents
    # they sit under, exactly as `collect_host_ids(lab_names=...)` scopes them.
    for lab, containers in _container_ids_by_lab(projects, resolution, profiles).items():
        by_lab.setdefault(lab, set()).update(containers)

    return {lab: sorted(ids) for lab, ids in by_lab.items()}


def collect_host_classes_by_id(projects: list["Project"]) -> dict[str, str]:
    """Map every enumerable host id to its registered host-class name.

    ``otto host <id> <TAB>`` scopes the verb menu to the host's class. On the
    dispatch path that class comes from building the host; completion must
    not build hosts, so the class is derived here from the summary's
    ``os_type`` through the same profile lookup the factory uses
    (``get_os_profile(os_type, data=...).base``, seeing every selected project's
    data profiles), data-only. A host whose backend does not report an
    ``os_type``, or whose profile no layer resolves in THIS process, is
    omitted rather than guessed — the completer then offers the
    union menu, exactly as it did before the map existed.
    """
    from ..host.os_profile import get_os_profile

    classes: dict[str, str] = {}
    resolution = resolve_process_inventory(projects)
    profiles = _profiles(projects)
    for project in projects:
        for summary in project_host_summaries(project, resolution, profiles=profiles):
            if summary.os_type is None:
                continue
            try:
                profile = get_os_profile(name=summary.os_type, data=profiles)
            except ValueError:  # a project table that fails its check resolves no class
                continue
            if profile is not None:
                classes[summary.id] = profile.base  # the registered class NAME
    return dict(sorted(classes.items()))


def collect_logins_by_host(projects: list["Project"]) -> dict[str, list[dict[str, Any]]]:
    """Map every enumerable host id to its login identities, data-only.

    ``otto host <id> <verb> --user <TAB>`` reads this map: each entry is
    ``{"login", "protocols", "proxy"}`` straight off the host's
    :class:`~otto.labs.protocol.HostSummary` — never a password. Hosts whose
    summary carries no logins are omitted, so the completer offers nothing for
    them exactly as it does for an unknown id. Sorted by login so the shim and
    the live completer agree without re-sorting.
    """
    by_host: dict[str, list[dict[str, Any]]] = {}
    resolution = resolve_process_inventory(projects)
    profiles = _profiles(projects)
    for project in projects:
        for summary in project_host_summaries(project, resolution, profiles=profiles):
            if not summary.logins:
                continue
            by_host[summary.id] = sorted(
                (
                    {"login": ls.login, "protocols": list(ls.protocols), "proxy": bool(ls.proxy)}
                    for ls in summary.logins
                ),
                key=lambda e: e["login"],
            )
    return dict(sorted(by_host.items()))


def collect_project_names(projects: list["Project"]) -> list[str]:
    """Return the discovered project names, in discovery order — what ``-I``/``-E`` complete.

    *projects* is every project phase 1 discovered: :func:`otto.config.project.discover`'s
    ``projects``, which a bootstrap result carries unchanged, never the init-ordered
    subset. ``otto.cli.main._project_completer`` reads the same discovered list,
    so the warm and cold answers cannot differ.
    """
    return [project.name for project in projects]


PAYLOAD_OWNERS: "dict[str, Callable[[Sequence[Project]], dict[str, Any]]]" = {
    "docker_use_cases": docker_use_cases_by_owner,
    "docker_images": docker_images_by_owner,
    "docker_services_by_use_case": docker_services_by_owner,
    "active_projects": active_projects_by_owner,
    "inventory_names": inventory_names_by_owner,
    "hosts": container_ids_by_owner,
}
"""Each owned ``names`` payload key to its attributed enumeration, in
:data:`~otto.subcache.OWNED_PAYLOAD_KEYS`' order (the owned keys themselves).

Each maps a value to its owners (raw project names; ``None`` for one no
project owns), nested one level for ``docker_services_by_use_case``
(:data:`~otto.subcache.NESTED_OWNER_KEYS`), as that payload is. ``hosts`` names the
declared container ids alone: a physical or built-in host is unowned, so
absent, and the same map serves ``hosts_by_lab``'s buckets. The ``names``
payload's ``owners`` holds every one (:func:`collect_payload_owners`); a
reader without the cache asks the one it needs.
"""


def collect_payload_owners(projects: "Sequence[Project]") -> dict[str, Any]:
    """Return every owned payload's owner map (:data:`PAYLOAD_OWNERS`): the ``owners`` key."""
    return {key: owners(projects) for key, owners in PAYLOAD_OWNERS.items()}


def collect_project_scopes(projects: "Sequence[Project]") -> list[dict[str, Any]]:
    """Return each project's :data:`~otto.pre_lab_scope.ScopeRecord`, in discovery order.

    Every project discovery found, whatever selection the writing command
    had: ``otto.config.scope.scope_record``'s answer, from memory alone. The
    ``names`` payload's ``project_scopes``, from which a TAB judges which
    projects take part before any lab loads (``otto.config.scope.scope_records``).
    """
    from .scope import scope_records

    return scope_records(projects)


# ---------------------------------------------------------------------------
# The completion sub-caches' payloads (otto.config.subcache_builders builds each
# from its own), here beside the collectors they call.
# ---------------------------------------------------------------------------


def _owner_maps(projects: "list[Project]", keys: "Sequence[str]") -> dict[str, Any]:
    """Return ``owners.<key>`` for each of *keys* that :data:`PAYLOAD_OWNERS` attributes.

    A sub-cache holds the owner map of each owned key it holds, under that
    name; a reader reads ``owners`` per owned key (``otto.subcache.NamesView``).
    """
    return {f"owners.{key}": PAYLOAD_OWNERS[key](projects) for key in keys if key in PAYLOAD_OWNERS}


def registered_names(cli: "CliCollectors") -> dict[str, Any]:
    """Return the registries' names: instructions, commands, backends and the options classes."""
    backends = collect_backend_names()
    return {
        "instructions": cli.instructions(cli.entry_scope),
        "commands": cli.commands(cli.entry_scope),
        "term_backends": backends["term_backends"],
        "transfer_backends": backends["transfer_backends"],
        "option_candidates": cli.option_candidates(),
    }


def projects_payload(projects: "list[Project]") -> dict[str, Any]:
    """Return the ``projects`` sub-cache's payload."""
    return {
        "projects": collect_project_names(projects),
        "active_projects": collect_active_project_names(projects),
        "project_scopes": collect_project_scopes(projects),
        **_owner_maps(projects, ["active_projects"]),
    }


def labs_hosts_payload(projects: "list[Project]") -> dict[str, Any]:
    """Return the ``labs_hosts`` sub-cache's payload: labs, hosts and what is known of each."""
    return {
        "labs": collect_lab_names(projects),
        "offered_labs": collect_offered_lab_names(projects),
        "hosts": collect_host_ids(projects),
        "hosts_by_lab": collect_host_ids_by_lab(projects),
        "host_drops": collect_host_drops(projects),
        "logins_by_host": collect_logins_by_host(projects),
        "links": collect_links(projects),
        "docker_hosts": collect_docker_capable_host_ids(projects),
        "docker_default_parent_by_lab": collect_docker_default_parent_by_lab(projects),
        "inventory_names": collect_inventory_names(projects),
        "host_classes_by_id": collect_host_classes_by_id(projects),
        **_owner_maps(projects, ["hosts", "inventory_names"]),
    }


def docker_decl_payload(projects: "list[Project]") -> dict[str, Any]:
    """Return the ``docker_decl`` sub-cache's payload: the declared use-cases, images, services."""
    keys = ["docker_use_cases", "docker_images", "docker_services_by_use_case"]
    return {
        "docker_use_cases": collect_docker_use_case_names(projects),
        "docker_images": collect_docker_image_names(projects),
        "docker_services_by_use_case": collect_docker_services_by_use_case(projects),
        **_owner_maps(projects, keys),
    }


# ---------------------------------------------------------------------------
# The live collect child: test names for a completer while the cache is off
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _ChildCommand:
    """How to start the live collect child."""

    argv: list[str]
    env: dict[str, str]
    cwd: Path


def _collect_child_command(
    home: Path, roots: "Sequence[str] | None" = None
) -> _ChildCommand | None:
    """Return how to start the live collect child, or ``None`` with no venv ``otto``.

    The *venv* ``otto`` binary (so ``entry`` runs, unlike ``python -m otto``)
    in the environment every child gets (``otto.subcache_refresh.spawn_environ``:
    the completion variables stripped, so the child collects instead of
    answering another completion, and the path variables in their kept
    spelling), with :data:`DUMP_TESTS_ENV_VAR` set to :data:`DUMP_TESTS_LIVE`.
    It starts in *home* (created here), a scratch directory, never the
    shell's cwd, whatever a project holds. *roots*, when given, go to the
    child in :data:`COLLECT_ROOTS_ENV_VAR`.
    """
    import sys

    from ..subcache_refresh import spawn_environ

    otto_bin = Path(sys.executable).parent / "otto"
    if not otto_bin.exists():
        return None
    env = spawn_environ(os.environ)
    env[DUMP_TESTS_ENV_VAR] = DUMP_TESTS_LIVE
    if roots is not None:
        env[COLLECT_ROOTS_ENV_VAR] = json.dumps(list(roots))
    with contextlib.suppress(OSError):  # a cwd that is not there fails the start
        home.mkdir(parents=True, exist_ok=True)
    return _ChildCommand(argv=[str(otto_bin)], env=env, cwd=home.absolute())


def _wait_for_child(command: _ChildCommand) -> "subprocess.CompletedProcess[str]":
    """Run the live collect child *command* and wait for it, killed past the cap plus a grace.

    Its stdout is read: the child prints its answer there. Raises what
    ``subprocess.run`` raises; the caller decides what a failure means.
    """
    import subprocess

    return subprocess.run(  # noqa: S603 — venv otto binary, fixed argv, no shell
        command.argv,
        env=command.env,
        cwd=command.cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=COLLECT_TIMEOUT_SECONDS + _COLLECT_KILL_GRACE_SECONDS,
        check=False,
        text=True,
    )


def run_live_collect_child(roots: "Sequence[str] | None" = None) -> "dict[str, list[str]] | None":
    """Collect test names and markers in a live-mode child; ``None`` when that failed.

    With *roots*, the child collects only the projects at those roots
    (:func:`live_collect_roots`); otherwise every project.

    For a completer with the cache off: nothing is read or written for the
    cache (no lock, no cooldown, no marker, no table). The child starts in a
    scratch directory removed afterwards (one that will not go is left, the
    answer kept), is bounded by :data:`COLLECT_TIMEOUT_SECONDS`, the cap
    a test table's collection has too, and prints ``{"names": [...], "markers": [...]}``,
    each a list of strings, a project it could not collect contributing
    none. With no cooldown, a collection that runs past the cap costs it on
    every such TAB. A spawn failure, a timeout, a non-zero exit or anything
    else on stdout is ``None``. Never raises:
    completion must never traceback into the shell.
    """
    import subprocess
    import tempfile

    try:
        # A scratch dir that will not go (EBUSY, an NFS silly-rename) is litter
        # in the temp dir, not a failed collection: keep the child's answer.
        with tempfile.TemporaryDirectory(
            prefix="otto-collect-", ignore_cleanup_errors=True
        ) as scratch:
            command = _collect_child_command(Path(scratch), roots)
            if command is None:
                return None
            proc = _wait_for_child(command)
        printed = json.loads(proc.stdout) if proc.returncode == 0 else None
    except (subprocess.SubprocessError, OSError, ValueError):
        return None
    if not isinstance(printed, dict):
        return None
    from ..subcache import valid_str_list

    names, markers = printed.get("names"), printed.get("markers")
    if not (valid_str_list(names) and valid_str_list(markers)):
        return None
    return {"names": names, "markers": markers}


def live_collect_roots() -> "list[str] | None":
    """Return the roots the live-mode child was asked to collect; ``None``: every project.

    Read from :data:`COLLECT_ROOTS_ENV_VAR`, which :func:`run_live_collect_child`
    sets. A value that is not a JSON list of strings is read as absent.
    """
    raw = os.environ.get(COLLECT_ROOTS_ENV_VAR)
    if raw is None:
        return None
    try:
        roots = json.loads(raw)
    except ValueError:
        return None
    from ..subcache import valid_str_list

    return roots if valid_str_list(roots) else None


# ---------------------------------------------------------------------------
# Dynamic tunnel-id namespace, for `otto tunnel remove <id>` completion
# ---------------------------------------------------------------------------
#
# A sub-cache of its own (``tunnels``, :data:`otto.subcache.SPECS`), whose one
# payload key holds this namespace: live tunnel state is discovered by
# process/argv inspection, not by anything an input stat tracks, so no
# refresher builds it and only `otto tunnel list` / `remove` write it. The TTL
# is intentionally short — tunnels come and go independently of otto
# invocations, so a stale id list is wrong far sooner than config-derived
# data would be.
DYNAMIC_TUNNELS_KEY = "__dynamic_tunnels__"
"""``otto.subcache.TUNNELS_KEY``, pinned equal by tests/unit/subcache."""
DYNAMIC_TUNNELS_SCHEMA_VERSION = 3
"""Bumped 1 → 2 when tunnel ids stopped keying by the whole-corpus digest
(spec §4.2), and 2 → 3 when the lab files left the key: an entry now stores
its lab key paths and their digest, which a reader re-stats instead of
preparing the lab sources. An older entry is never matched again — it
expires on its own short TTL either way."""
DYNAMIC_TUNNELS_TTL_SECONDS = 120  # tunnel state is volatile; short TTL (spec §11.2)


def _read_observed_namespace(sub_id: str, key: str) -> Any:
    """Return payload *key* of the observed-state sub-cache *sub_id*; ``None`` when there is none.

    ``None`` too when the cache is off. The one reader of ``tunnels`` and
    ``docker_observed``, which only the commands that observe them write
    (:func:`_write_observed_namespace`).
    """
    from ..subcache import read_record, record_path

    directory = subcache_dir()
    if directory is None:
        return None
    record = read_record(record_path(str(directory), sub_id))
    return None if record is None else record.payload.get(key)


def _write_observed_namespace(sub_id: str, key: str, update: "Callable[[Any], Any]") -> None:
    """Publish ``update(namespace)`` as payload *key* of the observed-state sub-cache *sub_id*.

    *update* is handed the namespace on disk (``None`` when there is none),
    read under the record's publication lock, so two commands observing at
    once each keep the other's change. Built and checked now, with no inputs
    (no refresher checks it) and its spec's TTL. Nothing is written when the
    cache is off.
    """
    from ..subcache import spec_of
    from .subcache_store import write_record

    directory = subcache_dir()
    if directory is None:
        return
    write_record(
        directory,
        sub_id,
        lambda payload: {key: update(None if payload is None else payload.get(key))},
        inputs=[],
        ttl_seconds=spec_of(sub_id).ttl_seconds,
        build_seconds=0.0,
        reason=None,
        previous=None,
        now=time.time(),
    )


def record_tunnel_ids(projects: list["Project"], ids: list[str]) -> None:
    """Cache the freshly-discovered tunnel ids for ``remove <id>`` completion.

    Keyed by :func:`_tunnel_scope_key` (settings and inventory): tunnel ids
    depend on the workspace's lab and inventory, never on test sources, so
    this must not pay for (or invalidate on) a corpus walk. The entry stores
    the lab key paths (computed here, after init, from the prepared lab
    sources) and their digest, which :func:`read_tunnel_ids` re-stats.
    Skipped, like every ephemeral-inventory-guarded writer, when the digest is
    ephemeral (:func:`_fingerprint_is_ephemeral`).
    """
    from .cache_sections import lab_key_paths

    if not projects or _fingerprint_is_ephemeral(projects):
        return
    lab = lab_key_paths(projects)
    entry = {
        "schema_version": DYNAMIC_TUNNELS_SCHEMA_VERSION,
        "generated_at": int(time.time()),
        "lab_key_paths": [str(path) for path in lab],
        "lab_digest": _lab_paths_digest(lab),
        "ids": list(ids),
    }
    scope = _tunnel_scope_key(projects)

    def update(namespace: Any) -> dict[str, Any]:
        return {**(namespace if isinstance(namespace, dict) else {}), scope: entry}

    _write_observed_namespace("tunnels", DYNAMIC_TUNNELS_KEY, update)


def read_tunnel_ids(projects: list["Project"]) -> list[str] | None:
    """Fresh cached tunnel ids, or ``None`` (cold / expired / malformed / a lab file moved).

    Keyed by :func:`_tunnel_scope_key` — see :func:`record_tunnel_ids`. The
    lab half is judged from the entry alone: its stored lab key paths are
    re-statted and must still digest to its stored ``lab_digest``, so this
    never prepares a lab source or globs. An entry without them is a miss.
    """
    from .cache_sections import stored_lab_key_paths

    if not projects:
        return None
    namespace = _read_observed_namespace("tunnels", DYNAMIC_TUNNELS_KEY)
    entry = namespace.get(_tunnel_scope_key(projects)) if isinstance(namespace, dict) else None
    if not isinstance(entry, dict) or entry.get("schema_version") != DYNAMIC_TUNNELS_SCHEMA_VERSION:
        return None
    lab = stored_lab_key_paths(entry)
    if lab is None or entry.get("lab_digest") != _lab_paths_digest(lab):
        return None
    generated_at = entry.get("generated_at")
    if not isinstance(generated_at, (int, float)):
        return None
    if time.time() - generated_at > DYNAMIC_TUNNELS_TTL_SECONDS:
        return None
    ids = entry.get("ids")
    return ids if isinstance(ids, list) else None


# ---------------------------------------------------------------------------
# What the daemon last said: `__docker_observed__`, for the docker completers
# ---------------------------------------------------------------------------
#
# Beside DYNAMIC_TUNNELS_KEY, by the same pattern: a sub-cache of its own
# (``docker_observed``), never built by the refresher, because docker state is
# the daemon's and changes with no file otto tracks. Two independently stamped sub-entries
# per host — a verb that asked about images knows nothing about containers —
# each judged against its own TTL: containers come and go, so 15 minutes; an
# image reference is a hint still worth offering a day later. A TAB reads
# this and writes nothing; an expired sub-entry is absent from the read,
# never deleted here.
DOCKER_OBSERVED_KEY = "__docker_observed__"
"""``otto.subcache.DOCKER_OBSERVED_KEY``, pinned equal by tests/unit/subcache."""
DOCKER_OBSERVED_SCHEMA_VERSION = 1
DOCKER_OBSERVED_CONTAINERS_TTL_SECONDS = 15 * 60
DOCKER_OBSERVED_IMAGES_TTL_SECONDS = 24 * 60 * 60
DOCKER_OBSERVED_CAP = 200
"""At most this many references and this many containers per host: a warm TAB
stays one file read, O(1) in what a daemon holds."""


@dataclass(frozen=True)
class ObservedDockerState:
    """What the cache still vouches for on one host; every list empty when it is cold."""

    image_refs: list[str]
    image_ids: list[str]
    container_names: list[str]
    container_ids: list[str]


_EMPTY_OBSERVED = ObservedDockerState([], [], [], [])


def _record_docker_sub_entry(
    projects: list["Project"], host_id: str, kind: str, payload: dict[str, list[str]]
) -> None:
    """Replace *host_id*'s *kind* sub-entry (``"images"`` / ``"containers"``) whole."""
    if not projects or _fingerprint_is_ephemeral(projects):
        return
    sub_entry = {
        "observed_at": int(time.time()),
        **{key: list(values)[:DOCKER_OBSERVED_CAP] for key, values in payload.items()},
    }

    def update(namespace: Any) -> dict[str, Any]:
        hosts = namespace.get("hosts") if isinstance(namespace, dict) else None
        if (
            not isinstance(namespace, dict)
            or namespace.get("schema_version") != DOCKER_OBSERVED_SCHEMA_VERSION
            or not isinstance(hosts, dict)
        ):
            hosts = {}
        host_entry = hosts.get(host_id)
        if not isinstance(host_entry, dict):
            host_entry = {}
        return {
            "schema_version": DOCKER_OBSERVED_SCHEMA_VERSION,
            "hosts": {**hosts, host_id: {**host_entry, kind: sub_entry}},
        }

    _write_observed_namespace("docker_observed", DOCKER_OBSERVED_KEY, update)


def record_docker_images(
    projects: list["Project"], host_id: str, *, refs: list[str], ids: list[str]
) -> None:
    """Record the image references and ids a verb just saw on *host_id*."""
    _record_docker_sub_entry(projects, host_id, "images", {"refs": refs, "ids": ids})


def record_docker_containers(
    projects: list["Project"], host_id: str, *, names: list[str], ids: list[str]
) -> None:
    """Record the container names and ids a verb just saw on *host_id*."""
    _record_docker_sub_entry(projects, host_id, "containers", {"names": names, "ids": ids})


def _load_docker_observed_hosts(projects: list["Project"]) -> dict[str, Any]:
    """Return the ``hosts`` map of a well-formed namespace, else ``{}``; never raises."""
    if not projects:
        return {}
    namespace = _read_observed_namespace("docker_observed", DOCKER_OBSERVED_KEY)
    if (
        not isinstance(namespace, dict)
        or namespace.get("schema_version") != DOCKER_OBSERVED_SCHEMA_VERSION
    ):
        return {}
    hosts = namespace.get("hosts")
    return hosts if isinstance(hosts, dict) else {}


def _fresh_lists(
    entry: Any, ttl: int, keys: tuple[str, str], now: float
) -> tuple[list[str], list[str]]:
    """Both lists of a sub-entry inside *ttl*, else two empty lists.

    Mirrored by ``otto._shim_complete._fresh_sub_entry``, which may not import
    this module: change both or neither (tests/unit/shim/test_differential.py).
    """
    if not isinstance(entry, dict):
        return [], []
    observed_at = entry.get("observed_at")
    if not isinstance(observed_at, (int, float)) or now - observed_at > ttl:
        return [], []
    first, second = entry.get(keys[0]), entry.get(keys[1])
    if not isinstance(first, list) or not isinstance(second, list):
        return [], []
    return [str(v) for v in first], [str(v) for v in second]


def _observed_state(host_entry: Any, now: float) -> ObservedDockerState:
    if not isinstance(host_entry, dict):
        return _EMPTY_OBSERVED
    refs, image_ids = _fresh_lists(
        host_entry.get("images"), DOCKER_OBSERVED_IMAGES_TTL_SECONDS, ("refs", "ids"), now
    )
    names, container_ids = _fresh_lists(
        host_entry.get("containers"),
        DOCKER_OBSERVED_CONTAINERS_TTL_SECONDS,
        ("names", "ids"),
        now,
    )
    return ObservedDockerState(refs, image_ids, names, container_ids)


def read_docker_observed(
    projects: list["Project"], host_id: str, *, now: float | None = None
) -> ObservedDockerState:
    """Return what the cache still vouches for on *host_id*, each sub-entry inside its own TTL.

    Empty lists for a cold host, an expired sub-entry, a malformed entry or
    another schema — a TAB path, so it never raises and never writes.
    """
    hosts = _load_docker_observed_hosts(projects)
    return _observed_state(hosts.get(host_id), time.time() if now is None else now)


def read_docker_observed_hosts(projects: list["Project"], *, now: float | None = None) -> list[str]:
    """Sorted host ids with at least one NON-EMPTY sub-entry still inside its TTL."""
    hosts = _load_docker_observed_hosts(projects)
    stamp = time.time() if now is None else now
    return sorted(
        h for h, entry in hosts.items() if _observed_state(entry, stamp) != _EMPTY_OBSERVED
    )


# --- `otto cache info`: the outlet's read side -------------------------------


@dataclass(frozen=True)
class InventoryDescription:
    """The process inventory as ``otto cache info`` reports it: one line of *text*."""

    text: str


def describe_inventory(projects: list["Project"]) -> InventoryDescription:
    """Return the process inventory for ``otto cache info``, resolved as completion resolves it.

    :func:`resolve_process_inventory` without the warning — this line IS the
    report — then classed the way the ``labs_hosts`` TTL classes it
    (:func:`otto.config.subcache_builders.labs_hosts_ttl_seconds`): a broken
    declaration completes no host, and a view that cannot report freshness
    keeps the hosts built from it for the live TTL only.

    A view holding only ``default`` is named by that inventory's label, as
    before named inventories; otherwise each name with its label,
    ``default: <label>, physical: <label>``.
    """
    from ..host.inventory_ref import DEFAULT_INVENTORY
    from ..inventory.config import build_inventory_view
    from ..inventory.view import inventory_label

    try:
        view = build_inventory_view(projects=list(projects))
        names = view.names()
        if not names:
            return InventoryDescription(text="none declared")
        labels = {name: inventory_label(inventory=view.inventories[name]) for name in names}
        label = (
            labels[DEFAULT_INVENTORY]
            if names == [DEFAULT_INVENTORY]
            else ", ".join(f"{name}: {text}" for name, text in labels.items())
        )
        fingerprint = view.fingerprint()
    except Exception as e:  # noqa: BLE001 — a broken declaration is the finding, not a crash
        return InventoryDescription(
            text=f"BROKEN — {type(e).__name__}: {e} (no host completes until it is fixed)",
        )
    if fingerprint is None:
        from ..subcache import LIVE_TTL_SECONDS

        return InventoryDescription(
            text=(
                f"{label} — cannot report freshness, so completion rebuilds its hosts "
                f"after {LIVE_TTL_SECONDS // 60}m"
            ),
        )
    return InventoryDescription(text=label)
