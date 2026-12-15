"""Shell-completion cache (Phase B).

Tab completion invokes ``otto`` just far enough to walk the Typer command
tree. The expensive step during that walk is not parsing CLI args — it's the
user code that populates dynamic subcommands:

- bootstrap imports every project's ``init`` modules so ``@instruction()``
  decorators can register into ``INSTRUCTIONS``, and options classes register
  for the ``run`` and ``test`` verbs.

That executes arbitrary user code. Test files are never imported for
completion's cache: test names come only from pytest's collections, which
write each project's per-file table (:mod:`otto.config.collected_tests`) apart
from any rebuild.

For completion all we actually need is the *names* those decorators would
register and the *option schemas* the user can tab-complete against. This
module captures both in a small JSON file and, when the cache is valid, lets
the caller skip the user code entirely.

Only completion and the root help screen read this cache, and only they
validate and rebuild it (:func:`otto.cli.main.entry`); an ordinary command
never touches it. So "slow path" in this module means a cache REBUILD — a TAB
or root help that missed — not every real invocation, as it once did.
:doc:`/architecture/subsystems/completion-cache` is the design page:
sections, freshness, taint, who reads and who rebuilds.

Cache location
--------------

``<workspace home>/install-<hash8>/completion_cache.json`` -- see
:mod:`otto.config.home` and :func:`otto.home_root.install_dirname`. The workspace home is keyed
by the normalized ``OTTOPATH`` set under ``~/.otto`` (relocatable with
``OTTO_HOME``), so caching needs no ``OTTO_XDIR`` and one workspace has exactly
one cache per install of otto however many directories otto is invoked from.
Installs that share the home (worktree venvs, a pipx copy, another version)
each keep their own entry in their own directory.

Cache schema
------------

One top-level ``"schema"`` stamp, the ``"install"`` that wrote the file
(:func:`otto.home_root.install_identity`), the ``"code"`` its entries were
built from (:func:`otto.home_root.code_to_store`: the module files of otto and
Typer the writers ran, and their digest by content) and one ``"sections"`` map — see
:mod:`otto.config.cache_sections` for the registry defining the sections and
their key sets. Each section carries its OWN stat-digest, the wall-clock time
it was generated, and a taint flag::

    {
        "schema": 31,
        "install": {"package": "/venv/lib/python3.10/site-packages/otto",
                    "prefix": "/venv", "python": "3.10.12"},
        "code": {"files": ["/venv/lib/python3.10/site-packages/otto/cli/main.py", ...],
                 "digest": "<sha256 hex>"},
        "sections": {
            "names": {
                "fingerprint": "<sha256 hex>",
                "generated_at": 1745000000,
                "tainted": false,
                "payload": {
                    "instructions": [{"name": "install", "options": [...],
                                      "accepts_options": true}, ...],
                    "hosts": ["test1", "test2", ...],
                    "hosts_by_lab": {"unix": ["test1", "test2"], ...},
                    "host_drops": [{"project": "sut", "where": "...", "reason": "...",
                                    "timed_out": false}],
                    "docker_hosts": ["test1", ...],
                    "docker_use_cases": ["integration", ...],
                    "docker_images": ["api", ...],
                    "docker_services_by_use_case": {"integration": ["api", "db"], ...},
                    "active_projects": ["sut", ...],
                    "term_backends": ["ssh", "telnet", ...],
                    "transfer_backends": [
                        {"name": "scp", "host_families": ["unix"]}, ...
                    ],
                    "usernames": ["alice", ...],
                    "commands": [
                        {"name": "flash", "help": "...", "lab_free": false},
                        ...
                    ],
                    "labs": ["tech1", "tech2", ...],
                    "inventory_names": ["default", "physical", ...]
                }
            },
            "shim": {...}
        }
    }

Each ``options`` entry is a ``{"name", "flags", "kind", "default", "help"}``
dict built by ``serialize_options``; a third-party GROUP entry under
``commands`` also carries recursive ``"commands"`` child metadata, and a
flattening single-command app carries ``"options"`` instead (both keys
omitted when empty). A tainted section — written while bootstrap reported
errors — is stored but never served, so a broken project forces the full load
instead of silently serving partial names forever (the broken file's stats
are stable until edited, so no digest would ever move). A file from an older
schema keeps only its reserved ``__*__`` namespaces on the first new write:
its entries can never be served again and are dropped rather than being
parsed by every TAB forever.

Collected test-name namespace
-----------------------------

Alongside the sections, the reserved key ``"__collected_tests__"`` holds each
project's per-file test table, keyed by its ``root``
(:mod:`otto.config.collected_tests` documents the shape). Only a pytest
collection writes it — a run, a listing, or the collect child a test-name
TAB starts — never the rebuild, which runs no collection. Keeping it in its
own key means the two writers touch disjoint data and can't clobber. A table
validates itself (one ``stat`` per path it tracks), so no section digest
keys it.

Digests
-------

Each section's digest (:mod:`otto.config.cache_sections`) is a sha256 over
``(path, mtime_ns, size)`` triples for every file in its key set
(:func:`hash_file`): each project's ``settings.toml``, every ``.py`` file under
any ``init`` module, and the lab key paths: the files each prepared lab
source says it reads, plus the directories their enumeration entered. The
writer computes the lab key paths and stores them with the entry; a reader
re-stats the stored ones and never prepares a source. File contents are
never read, so a digest is cheap to compute. No test file keys a section: a
test file cannot register anything.

No section's key set holds a file of otto or Typer: what builds every
entry's command tree is the code, and the file's ``"code"`` is checked by
content for all of them at once (:func:`otto.home_root.code_is_current`), at
most once per :data:`otto.home_root.CODE_CHECK_SECONDS`, so an upgrade,
downgrade or patch made in place, in the same venv, stales every entry with
no ``stat`` of the code on the TAB between checks.

A stale digest is always safe: the fast path is skipped, the slow path
runs as normal and rewrites the cache afterward.

A *constant* digest is the failure mode worth knowing about. A lab source
that is not file-backed (or whose backend is not registered, or whose
options do not prepare), or a configured ``[reservations]`` backend, keeps
its data somewhere no stat can see — so edits to it never move the digest.
When any project has one, the writer stores the short TTL
(``UNFINGERPRINTED_CACHE_TTL_SECONDS``) with the entry rather than the usual
day; it is the only staleness bound available without querying the backend
on the completion fast path.
"""

import contextlib
import hashlib
import inspect
import json
import logging
import os
import stat as stat_module
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, get_args, get_origin

from . import corpus_snapshot

if TYPE_CHECKING:
    import subprocess
    import threading
    from collections.abc import Callable, Collection, Hashable, Mapping, Sequence
    from typing import TypeGuard

    from ..host.os_profile import ProfileContext
    from ..inventory.config import ProtectedPaths
    from ..inventory.view import InventoryView
    from ..labs.composite import CompositeLabRepository
    from ..labs.drops import HostDrop
    from ..labs.protocol import HostSummary, LabScope
    from ..labs.sources import DeclaredLabSource, LabSourceState, PendingLabSource
    from ..link.derive import DeclaredLinkEntry
    from .cache_sections import Section
    from .project import Project


COMPLETION_ENV_VAR = "_OTTO_COMPLETE"
CACHE_FILENAME = "completion_cache.json"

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
#      The bump is REQUIRED, not cosmetic: `read_cache` defaults the key with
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
#
# From v39 on, a change to the command tree's CONTENT needs no bump: the file
# records the code every entry in it was built from (top-level "code",
# otto.home_root.code_to_store), and an entry built by other code is dropped
# within otto.home_root.CODE_CHECK_SECONDS. The schema moves only when the
# file's LAYOUT does, for a reader that would misread the new one. The file's
# "code" key arrived without a bump: an entry written without it is never
# current (otto.home_root.code_is_current), so it is rewritten, and an older
# otto reading a file that has it ignores the key.
SCHEMA_VERSION = 39

# A conftest holds no test of its own, but pytest loads it before collecting
# anything under its directory, so the per-file tables watch every one.
CONFTEST_FILENAME = "conftest.py"

# Cache entries older than this (seconds) are treated as a miss. Forces the
# slow path to run periodically so annotation / option changes that don't
# move any tracked file's mtime still eventually refresh.
CACHE_TTL_SECONDS = 24 * 60 * 60

# The TTL that applies when a project's completion data comes from somewhere the
# fingerprint cannot stat: a [lab] host source that is not file-backed (or
# whose backend is not registered), or any [reservations]
# backend (the built-in json one supplies no usernames, so that field is
# always custom-backend data). Such a source contributes real completion data
# but NO invalidation signal — the digest never moves however much the
# inventory changes — so the TTL is the only staleness floor, and a day is far
# too long for live inventory.
#
# Deliberately NOT a backend-supplied revision token: the section digests
# run on the completion fast path, and querying a possibly-networked backend
# there is exactly the cost this cache exists to avoid — it would make every
# TAB keystroke depend on the inventory service being reachable.
#
# `write_sections` also caps an entry's TTL at this tier when its payload holds
# a host source that missed its deadline (`_payload_hit_a_deadline`).
UNFINGERPRINTED_CACHE_TTL_SECONDS = 5 * 60


# --- Collected (pytest-accurate) test names, for NAMES completion -----------
#
# The reserved ``__collected_tests__`` namespace holds each project's per-file
# table (``otto.config.collected_tests``), keyed by the project's ``root``:
# what pytest collected from every test file, validated by one stat per path.
# Only a pytest collection writes it (a run, a listing, the collect child a
# completer spawns); the cache rebuild never does, and never runs a collection.
# Completion reads it directly: the console-script shim for a bash TAB, the
# completers on the full path.
COLLECTED_TESTS_KEY = "__collected_tests__"

# Env var that flips ``otto`` into the collect child: the process a completer
# spawns to seed or refresh the per-file test tables
# (:func:`otto.config.collected_tests.collect_child_main`). Handled as an early
# exit in :func:`otto.cli.main.entry`, before the normal CLI runs. The child
# prints nothing: its parent, if it waits at all, reads the tables it wrote.
DUMP_TESTS_ENV_VAR = "_OTTO_DUMP_TEST_NAMES"

# The value of DUMP_TESTS_ENV_VAR that starts the child in its live mode, for a
# completer with the cache off: it collects, stores nothing and prints one JSON
# object, ``{"names": [...], "markers": [...]}``, which the waiting parent reads
# (:func:`otto.config.collected_tests.live_collect_main`). Any other value is
# the stored-tables mode.
DUMP_TESTS_LIVE = "live"

# The value of DUMP_TESTS_ENV_VAR for the stored-tables mode, which seeds or
# refreshes the tables. Mirrored by otto._shim_complete.DUMP_TESTS_STORED.
DUMP_TESTS_STORED = "1"

# Env var carrying the live-mode child the roots of the projects to collect, a
# JSON list of strings (the projects a scoped TAB offers tests of): set only
# by run_live_collect_child when it is given roots, read by live_collect_roots.
# Absent, the child collects every project.
COLLECT_ROOTS_ENV_VAR = "_OTTO_COLLECT_ROOTS"

# Hard cap on the collect child: a cold ``otto test`` TAB blocks at most this
# long (the child stops itself; the waiting parent allows a little more before
# it kills it). "Slow on the first attempt is better than no completion" — but
# bounded, never a wedged shell.
COLLECT_TIMEOUT_SECONDS = 15
_COLLECT_KILL_GRACE_SECONDS = 2

# After a failed / timed-out collect child, no TAB waits on or spawns another
# for this long. Keeps a project that can't collect within the timeout from
# costing a slow TAB on *every* keystroke — at most one per cooldown window.
COLLECT_COOLDOWN_SECONDS = 60
COLLECT_COOLDOWN_FILENAME = ".completion_collect.failed"
"""Stamped (mtime = when, content = why) by a collect child that failed or timed out."""

COLLECT_LOCK_FILENAME = ".completion_collect.lock"
# Who holds the lock: the token a waiting TAB hands its child, written into
# the lock, so the TAB frees the lock after killing its child only when that
# child took it (never another process's).
COLLECT_OWNER_ENV_VAR = "_OTTO_COLLECT_OWNER"
# A lock older than this is treated as orphaned (its holder died) and stolen,
# so a crashed collector can't block warming forever.
COLLECT_LOCK_STALE_SECONDS = COLLECT_TIMEOUT_SECONDS + 30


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


def _cache_path(home: Path | None = None) -> Path | None:
    """Return the cache file path, or ``None`` when the cache is off.

    This is the one switch for every cache file: ``None`` means
    :func:`otto.config.user_settings.cache_enabled` says off, and every caller
    already branches on it (the remote sidecar derives from this path, and
    ``otto test``'s tables go through it too). It is the only place that
    decision is made at a cache site.

    The workspace home (:mod:`otto.config.home`) is a stable per-user location
    derived from the project-root set alone, so this does not depend on
    ``OTTO_XDIR``. *home* is that workspace home when the caller already has
    it: looking it up resolves every project root.

    It also DEDUPLICATES. The cache's content was always a pure function of the
    workspace -- the section digests hash each project's settings, init modules
    and lab files and nothing else -- so the xdir was a storage location, never
    a semantic key, and invoking otto from N directories against the same projects
    used to maintain N byte-identical caches.

    The directory is NOT created here -- writers create it, so a read that
    misses leaves nothing behind.
    """
    # Function-local imports: this module is loaded early during config
    # bootstrap, so defer them to call time (home reads a fresh
    # OttoEnvSettings, which tests monkeypatch).
    from ..home_root import install_dirname
    from .home import workspace_home
    from .user_settings import cache_enabled

    if not cache_enabled().on:
        return None
    return (home if home is not None else workspace_home()) / install_dirname() / CACHE_FILENAME


def _written_by_this_install(data: object) -> "TypeGuard[dict[str, Any]]":
    """Whether a parsed cache file has this otto's layout and was written by this install.

    :data:`SCHEMA_VERSION` and :func:`~otto.home_root.install_identity`: the
    half of :func:`_is_current` the writer asks too, before it compares the
    code with the digest it is about to store.
    """
    # Imported here, not at module level: the identity is read only where a
    # cache file is, and every tracked command imports this module without one.
    from ..home_root import install_identity

    return (
        isinstance(data, dict)
        and data.get("schema") == SCHEMA_VERSION
        and data.get("install") == install_identity()
    )


CODE_PACKAGES = ("otto", "typer")
"""Each completion entry records the packages that build its command tree.

The cached command tree, every command, flag, default and completion row, is
built by otto's own modules and by Typer from them. Typer vendors click
(``typer._click``), so its modules are the click the tree is built with; otto
never imports the ``click`` distribution
(``tests/unit/shim/test_code_identity.py`` pins that), so a change to it
cannot change an entry."""


def loaded_code_files() -> list[str]:
    """Collect the module files reachable from the command tree's packages.

    Python binds imported submodules on their parent package. Walk those
    bindings without invoking lazy attributes or importing unused children.
    Re-exports can lead back to a package already visited.
    """
    from importlib import import_module
    from types import ModuleType

    pending = [import_module(name) for name in CODE_PACKAGES]
    seen: set[ModuleType] = set()
    files: set[str] = set()
    while pending:
        module = pending.pop()
        if module in seen:
            continue
        seen.add(module)
        namespace = vars(module)
        path = namespace.get("__file__")
        if isinstance(path, str):
            files.add(path)
        pending.extend(
            child
            for child in tuple(namespace.values())
            if isinstance(child, ModuleType) and child.__name__.partition(".")[0] in CODE_PACKAGES
        )
    return sorted(files)


def _code_marker(cache_path: Path) -> str:
    """Return the ``code`` marker beside *cache_path*, as :mod:`otto.home_root` takes it."""
    from ..home_root import marker_path

    return marker_path(str(cache_path.parent), "code")


def _is_current(data: object, cache_path: Path) -> bool:
    """Whether a parsed cache file is this otto's to read: its schema, its install, its code.

    The one check every reader of the sections applies before trusting a
    byte of the file (:func:`_written_by_this_install`), and the code its
    entries were built from (:func:`~otto.home_root.code_is_current`, the
    function the shim asks too). *cache_path* is where *data* was read from:
    the ``code`` marker beside it says when that code was last checked.
    """
    from ..home_root import code_is_current

    return _written_by_this_install(data) and code_is_current(
        data.get("code"), _code_marker(cache_path), time.time()
    )


def keeps_entries(projects: "Sequence[Project]") -> bool:
    """Whether this run's cache file holds section entries for *projects*.

    True when a project loaded, and for the PROJECT-FREE run: ``OTTOPATH``
    names no root (:func:`otto.config.home.workspace_roots`), so the workspace
    home is the empty set's own and its entry (otto's built-in commands, built
    from the code the file records, :func:`otto.home_root.code_to_store`)
    overrides no other workspace's. False when roots are named but none loaded
    (each failed to parse, or was refused as a duplicate): that home is those
    roots', and an entry collected without their projects would describe
    something else. False too for a project-free run whose otto has no module
    file on disk (imported from a zip archive,
    :func:`otto.home_root.code_on_disk`): its code digest could not see an
    upgrade, and nothing else keys that entry, so it would outlive one.

    The one gate of every section reader and writer (:func:`read_sections`,
    :func:`write_sections`, :func:`cache_is_writable`, :func:`inspect_section`).
    The shim keeps the same rule: it reads the empty set's file exactly when
    ``OTTOPATH`` names no root (``otto._shim_complete.locate_cache``), and
    with no entry written there it finds none and hands over.
    """
    if projects:
        return True
    from .home import workspace_roots

    if workspace_roots():
        return False
    from ..home_root import code_on_disk

    return code_on_disk()


def resolved_init_paths(project: "Project") -> list[Path]:
    """Every ``.py`` file one of *project*'s ``init`` names resolves to under ``libs``.

    THE enumeration of the init trees: the ``names`` section's key set
    (:mod:`otto.config.cache_sections`) hashes exactly this list, and
    :func:`unresolved_init_modules` shares its rule, so the digest can never
    disagree with itself about which files make up a registered
    instruction's source. Resolution rule: a
    package directory contributes its whole ``*.py`` tree, a plain
    ``<mod>.py`` contributes itself; a name may resolve under several
    ``libs`` entries and every match counts.

    Direct attribute access on ``init``/``libs``, deliberately: this is the
    DIGEST path, and a malformed project double missing a pinned attribute must
    fail by name, not silently hash "nothing declared". The TTL path keeps
    its own ``getattr`` tolerance — see :func:`_has_unresolved_init_module`.
    """
    found: list[Path] = []
    for init_mod in project.init:
        mod_base = init_mod.split(".")[0]
        for lib in project.libs:
            mod_dir = lib / mod_base
            mod_file = lib / f"{mod_base}.py"
            if mod_dir.is_dir():
                found.extend(sorted(mod_dir.rglob("*.py")))
            elif mod_file.is_file():
                found.append(mod_file)
    return found


def unresolved_init_modules(project: "Project") -> list[str]:
    """*project*'s ``init`` names that resolve under none of ``libs``, in declaration order.

    The complement of :func:`resolved_init_paths`, sharing its resolution
    rule and its direct-access rationale. Each name contributes the literal
    ``unresolved:<name>`` to the digests instead of file stats — a
    pip-installed plugin whose init module lives outside ``libs`` hashes as
    that constant string, which an upgrade never moves, so any entry here
    also shortens the TTL (:func:`_has_unresolved_init_module`).
    """
    unresolved: list[str] = []
    for init_mod in project.init:
        mod_base = init_mod.split(".")[0]
        resolved = any(
            (lib / mod_base).is_dir() or (lib / f"{mod_base}.py").is_file() for lib in project.libs
        )
        if not resolved:
            unresolved.append(init_mod)
    return unresolved


def _has_unresolved_init_module(project: "Project") -> bool:
    """Whether any of *project*'s ``init`` names fails to resolve under its ``libs``.

    The yes/no view of :func:`unresolved_init_modules`' resolution rule, for
    the TTL decision: an unresolvable init module's digest contribution is a
    constant, so the short TTL is the only staleness bound such a project has.

    NOT a delegation, although the rule is the same: this is the TTL path,
    where ``getattr(..., [])`` tolerance is load-bearing — a test double
    built with ``MagicMock(spec=[...])`` that omits ``init``/``libs`` must
    read as "nothing declared", not raise — while the digest enumerators
    above deliberately fail by name on such a double.

    Its stats go through :func:`~otto.config.corpus_snapshot.stat`, so inside
    the rebuild's scope a repeated ask is free.
    """
    libs = getattr(project, "libs", [])
    for init_mod in getattr(project, "init", []):
        mod_base = init_mod.split(".")[0]
        resolved = any(_is_dir(lib / mod_base) or _is_file(lib / f"{mod_base}.py") for lib in libs)
        if not resolved:
            return True
    return False


def _is_dir(path: Path) -> bool:
    st = corpus_snapshot.stat(path)
    return st is not None and stat_module.S_ISDIR(st.st_mode)


def _is_file(path: Path) -> bool:
    st = corpus_snapshot.stat(path)
    return st is not None and stat_module.S_ISREG(st.st_mode)


def _profiles(projects: "Sequence[Project]") -> "ProfileContext":
    """Return the data profiles of *projects*, which every host read of one pass resolves through.

    Computed once per collector over the WHOLE project list, so a host of one
    project may select a table another selected project declares.
    """
    from ..host.os_profile import ProfileContext

    return ProfileContext.from_projects(projects=projects)


def _has_unfingerprinted_source(projects: list["Project"]) -> bool:
    """Report whether any project's completion data comes from outside the digest.

    For the cache WRITER only, after init: it prepares the lab sources, and
    the writer stores the answer with the entry as its TTL class
    (``ttl_seconds``), so a warm reader never asks again. Three such sources:

    - any ``[[lab.sources]]`` entry whose backend is not registered, whose
      options do not prepare, or that is not file-backed (hosts, lab names) —
      decided by the prepared source, never by the backend's name, so a
      replacement registered over ``json`` is judged by what it reads.
    - any ``[reservations]`` backend (``--holder`` names). The built-in json
      reservation backend does not implement username completion at all, so
      that field is populated *exclusively* by custom, typically networked
      backends — the same constant-digest problem, one field over.
    - any ``init`` name that does not resolve under ``libs``
      (:func:`_has_unresolved_init_module`). Every section digest hashes
      that as the literal string ``"unresolved:<name>"``, which a plugin
      upgrade never moves — the same constant-digest problem the two bullets
      above have, from a source that is not a backend choice at all.

    Switching either backend rewrites ``settings.toml``, whose mtime IS in the
    digest, so a project can never inherit a cache entry written under a
    different backend choice. That invariant is what makes an entry-wide (not
    per-project) TTL correct.
    """
    from ..labs.errors import LabRepositoryError
    from ..labs.sources import prepared_lab_sources

    profiles = _profiles(projects)
    for project in projects:
        try:
            # A project double with no `lab_sources` declares no source.
            states = (
                prepared_lab_sources(project, profiles=profiles)
                if getattr(project, "lab_sources", None)
                else []
            )
        except LabRepositoryError:
            return True
        if any(not state.is_known() or not state.is_file_backed() for state in states):
            return True
        # `isinstance(..., dict)`: a test double's auto-attribute is truthy but
        # is not settings.
        reservations = getattr(project, "reservation_settings", None)
        if isinstance(reservations, dict) and reservations:
            return True
        if _has_unresolved_init_module(project):
            return True
    return False


def _cache_ttl_seconds(projects: list["Project"]) -> int:
    """Effective completion-cache TTL for *projects*: the TTL class the writer stores.

    Shortened when any project's completion data comes from a source the
    fingerprint cannot see — see :data:`UNFINGERPRINTED_CACHE_TTL_SECONDS`.
    Writer-only: a reader uses the class stored with the entry.
    :func:`write_sections` can cap the result further for a payload that hit a
    deadline (:func:`_payload_hit_a_deadline`).

    Applies to the sections only. The per-file test tables keep the long
    TTL (:data:`CACHE_TTL_SECONDS`): each validates itself by one ``stat`` per
    path it tracks (:mod:`otto.config.collected_tests`).
    """
    if _has_unfingerprinted_source(projects):
        return UNFINGERPRINTED_CACHE_TTL_SECONDS
    return CACHE_TTL_SECONDS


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
    rule the shim's stat pass mirrors). Contents are never read. The shared
    primitive under :func:`otto.config.cache_sections.section_digest` and the
    tunnel ids' lab digest (:func:`_lab_paths_digest`).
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
    h.update(f"inventory:{_inventory_fingerprint(projects).text}\n".encode())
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


@dataclass(frozen=True)
class _InventoryDigest:
    """The inventory's contribution to the fingerprint, and whether it may be STORED."""

    text: str
    """What every digest mixes in."""

    cacheable: bool
    """``False`` when *text* is a one-shot value no later read can ever match."""


def _inventory_fingerprint(projects: list["Project"]) -> "_InventoryDigest":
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
    still raise anything at all (an unreadable file, a plain bug), and
    this runs inside ``write_sections``, past ``otto.cli.main``'s
    ``suppress(OSError)``, which would traceback an otherwise-successful
    command AFTER its real work was done.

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
    inventory, and this runs on every command that reads a section, root
    help included. :func:`~otto.inventory.declarations.nothing_declared`
    reads the settings through the readers the builder itself uses and
    imports none of what building needs, so that case costs no import of
    :mod:`otto.inventory.config` (records, host specifications, the backend
    models). It is INSIDE the guard as well: it raises what the builder
    would have raised first, for a settings file that cannot be read.
    """
    from ..inventory.declarations import nothing_declared

    try:
        if nothing_declared(projects=projects):
            return _InventoryDigest(text="none", cacheable=True)
        from ..inventory.config import build_inventory_view

        view = build_inventory_view(projects=projects)
        if not view.names():
            return _InventoryDigest(text="none", cacheable=True)
        fp = view.fingerprint()
    except Exception as e:  # noqa: BLE001 — completion never crashes the shell
        return _InventoryDigest(text=f"error:{type(e).__name__}:{e}", cacheable=False)
    if fp is None:
        return _InventoryDigest(text=f"uncacheable:{time.time_ns()}", cacheable=False)
    return _InventoryDigest(text=fp, cacheable=True)


def _fingerprint_is_ephemeral(projects: list["Project"]) -> bool:
    """Whether an entry written NOW could never be RELIABLY read back (spec §11).

    Two cases, both from :func:`_inventory_fingerprint`: an inventory that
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
    return not _inventory_fingerprint(projects).cacheable


def inventory_digest_text(projects: list["Project"]) -> str:
    """Return the inventory's digest line — the public seam for the section registry.

    Every section digest ends with this text
    (:mod:`otto.config.cache_sections`): the process has exactly ONE
    inventory, resolved across every active project plus the user file, and a
    change in that resolution must invalidate what was cached under it.
    """
    return _inventory_fingerprint(projects).text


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


def _section_payload_if_fresh(
    entry: Any, digest: str, *, ttl: int, now: float
) -> dict[str, Any] | None:
    """Return one section's payload iff its stored entry is servable, else ``None``.

    Servable: a dict, NOT tainted, carrying a numeric ``generated_at``
    inside *ttl* of *now*, a ``fingerprint`` equal to the freshly computed
    *digest*, and a dict ``payload``.
    """
    if not isinstance(entry, dict) or entry.get("tainted"):
        return None
    generated_at = entry.get("generated_at")
    if not isinstance(generated_at, (int, float)) or now - generated_at > ttl:
        return None
    if entry.get("fingerprint") != digest:
        return None
    payload = entry.get("payload")
    return payload if isinstance(payload, dict) else None


def read_sections(
    projects: list["Project"],
    names: "Collection[str]",
    *,
    digests: dict[str, str] | None = None,
    optional: "Collection[str]" = (),
) -> dict[str, dict[str, Any]] | None:
    """Return the validated payload per requested section, or ``None``.

    *names* is REQUIRED, and deliberately has no "all registered sections"
    default: reading every section is what makes a reader pay for corpora it
    does not consume, and an implicit default would silently re-enlist every
    existing caller into each new :class:`~otto.config.cache_sections.Section`.
    An unknown name raises ``KeyError``
    rather than reading as a miss. ``None`` means at least one requested
    section cannot be served — file missing or corrupt, top-level schema
    mismatch, section absent, TAINTED, digest mismatch, or TTL expired — and
    the caller should fall back to loading. All-or-nothing across the
    REQUESTED sections only.

    One file, ONE open per read — the network-filesystem optimum, preserved
    deliberately across the section split.

    *digests*, when given, is both a memo and a return channel: section
    digests already present in it are trusted (not recomputed), and every
    digest computed here is recorded back. Threading that dict from
    :func:`cache_rebuild_is_worthwhile` into :func:`write_sections` is what
    keeps each section's key set stat-hashed AT MOST ONCE per invocation.

    Each section is judged against what its writer stored: its lab key
    paths (statted, never recomputed) and its TTL class (``ttl_seconds``,
    enforced against its own ``generated_at``), so a read never prepares a
    lab source or globs. An entry without them is a miss.

    *optional* names further sections served from the SAME open when they
    are servable and simply left out of the result when they are not: they
    never turn the read into a miss. A derived section's digest is composed
    from its children's, so an optional section derived from a requested one
    costs no file operation.
    """
    from .cache_sections import (
        _StoredKeysMissingError,
        section_by_name,
        section_digests,
        stored_ttl_seconds,
    )

    # Resolve names FIRST: an unknown section is a caller bug and must raise
    # even when the cache file is absent, not read as a miss.
    chosen = [section_by_name(name) for name in names]
    extra = [section_by_name(name) for name in optional if name not in names]
    if not keeps_entries(projects):
        return None
    cache_path = _cache_path()
    if cache_path is None or not cache_path.is_file():
        return None
    try:
        data = json.loads(cache_path.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    if not _is_current(data, cache_path):
        return None
    stored = data.get("sections")
    if not isinstance(stored, dict):
        return None

    try:
        fresh = section_digests(projects, [*chosen, *extra], known=digests, stored=stored)
    except _StoredKeysMissingError:
        return None
    if digests is not None:
        digests.update(fresh)

    now = time.time()

    def servable(name: str) -> "dict[str, Any] | None":
        entry = stored.get(name)
        ttl = stored_ttl_seconds(entry)
        if ttl is None:
            return None
        return _section_payload_if_fresh(entry, fresh[name], ttl=ttl, now=now)

    payloads: dict[str, dict[str, Any]] = {}
    for section in chosen:
        payload = servable(section.name)
        if payload is None:
            return None
        payloads[section.name] = payload
    for section in extra:
        payload = servable(section.name)
        if payload is not None:
            payloads[section.name] = payload
    return payloads


class NamesKey(NamedTuple):
    """One ``names`` payload key: what an absent value reads as, and what a usable one is."""

    default: "Callable[[], Any] | None"
    """A fresh default for an absent value; ``None`` when the key is required."""

    valid: "Callable[[object], bool]"
    """Whether a stored value is usable. A cache holding an unusable one is not installed."""


def _is_list(obj: object) -> bool:
    return isinstance(obj, list)


def _is_dict(obj: object) -> bool:
    return isinstance(obj, dict)


def valid_entry_rows(obj: object) -> bool:
    """Report whether *obj* is a list of cached rows, children included, with usable scope fields.

    Each row is a mapping whose scope fields pass
    :func:`~otto.pre_lab_scope.valid_entry_scope`; a row's ``commands``, when
    present, is a list of rows by the same rule. Instruction rows and command
    rows both.
    """
    from ..pre_lab_scope import valid_entry_scope

    if not isinstance(obj, list):
        return False
    for row in obj:
        if not isinstance(row, dict) or not valid_entry_scope(row):
            return False
        if "commands" in row and not valid_entry_rows(row["commands"]):
            return False
    return True


def valid_tree_node(obj: object) -> bool:
    """Report whether *obj* is a shim tree node whose scope fields, children's too, are usable.

    The tree's own shape is the shim's to judge (it hands over on a missing
    key); this reads only the scope fields, through
    :func:`~otto.pre_lab_scope.valid_entry_scope`, recursively through
    ``commands`` and the root's ``host_classes`` views.
    """
    from ..pre_lab_scope import valid_entry_scope

    if not isinstance(obj, dict) or not valid_entry_scope(obj):
        return False
    children = obj.get("commands", {})
    views = obj.get("host_classes", {})
    if not isinstance(children, dict) or not isinstance(views, dict):
        return False
    if not all(isinstance(view, dict) for view in views.values()):
        return False
    verbs = [verb for view in views.values() for verb in view.values()]
    return all(valid_tree_node(child) for child in [*children.values(), *verbs])


def _valid_records(obj: object) -> bool:
    from ..pre_lab_scope import valid_records

    return valid_records(obj)


def _valid_str_list(obj: object) -> "TypeGuard[list[str]]":
    """Report whether *obj* is a list of str: :func:`~otto.pre_lab_scope.valid_str_list`."""
    from ..pre_lab_scope import valid_str_list

    return valid_str_list(obj)


def valid_payload_owners(obj: object) -> bool:
    """Report whether *obj* is a usable ``owners`` value: :func:`~otto.pre_lab_scope.valid_owners`.

    Every owned payload key's owner map, none missing: a cache whose
    ``owners`` lacks one is not installed, and the shim hands it over.
    """
    from ..pre_lab_scope import valid_owners

    return valid_owners(obj)


NAMES_KEYS: "dict[str, NamesKey]" = {
    "instructions": NamesKey(None, valid_entry_rows),
    "hosts": NamesKey(None, _is_list),
    "hosts_by_lab": NamesKey(dict, _is_dict),
    "host_drops": NamesKey(list, _is_list),
    "docker_hosts": NamesKey(list, _is_list),
    "docker_use_cases": NamesKey(list, _is_list),
    "docker_images": NamesKey(list, _is_list),
    "docker_services_by_use_case": NamesKey(dict, _is_dict),
    "active_projects": NamesKey(list, _is_list),
    "term_backends": NamesKey(list, _is_list),
    "transfer_backends": NamesKey(list, _is_list),
    "usernames": NamesKey(list, _is_list),
    "commands": NamesKey(list, valid_entry_rows),
    "labs": NamesKey(list, _valid_str_list),
    "host_classes_by_id": NamesKey(dict, _is_dict),
    "projects": NamesKey(list, _is_list),
    "links": NamesKey(list, _is_list),
    "logins_by_host": NamesKey(dict, _is_dict),
    "docker_default_parent_by_lab": NamesKey(dict, _is_dict),
    "inventory_names": NamesKey(list, _is_list),
    "option_candidates": NamesKey(lambda: {"rows": {}, "uses": []}, _is_dict),
    "project_scopes": NamesKey(None, _valid_records),
    "owners": NamesKey(None, valid_payload_owners),
    "offered_labs": NamesKey(list, _valid_str_list),
    "builtin_markers": NamesKey(list, _valid_str_list),
}
"""Every ``names`` payload key, in the order the collector writes them: THE key list.

``otto.config.cache_sections._collect_names`` writes exactly these keys,
:func:`write_cache` takes one keyword per key and stores a key's default for
one it is not given, :func:`read_cache` serves exactly these (an absent
optional key as its default, an absent required one as a miss, an unusable
value as a miss), and ``otto.cli.main``'s ``RAW_ITERATED_NAMES_KEYS`` and
``DELEGATED_NAMES_KEYS`` split them. A new key is one entry here and its line
in each of those; ``tests/unit/config/test_cache_sections.py`` names the
site that lacks it. The scope metadata's validators are
:mod:`otto.pre_lab_scope`'s, the ones the shim reads through.
"""


def names_value(payload: "Mapping[str, Any]", key: str) -> Any:
    """Return *payload*'s value for ``names`` key *key*: its default when absent, else as stored.

    ``None`` for an absent required key, which no validator accepts.
    """
    spec = NAMES_KEYS[key]
    if key in payload:
        return payload[key]
    return None if spec.default is None else spec.default()


def names_key_valid(payload: "Mapping[str, Any]", key: str) -> bool:
    """Report whether *payload*'s ``names`` key *key* is usable (:data:`NAMES_KEYS`' validator)."""
    return NAMES_KEYS[key].valid(names_value(payload, key))


def read_cache(
    loaded_projects: list["Project"],
    *,
    digests: dict[str, str] | None = None,
    require: "Collection[str]" = (),
) -> dict[str, Any] | None:
    """Return the ``names`` section's payload, checked key by key, or ``None``.

    Valid iff the ``names`` section validates — present, untainted, its digest
    matching, inside the TTL (:func:`read_sections`). ``None`` also covers:
    empty projects (would produce the empty-tree digests any shell without
    ``OTTOPATH`` computes, poisoning the cache for other shells), cache
    file missing or corrupt, and schema mismatch. In every case the caller
    should fall back to the slow path.

    *require* names further sections that must ALSO validate — read in the
    SAME :func:`read_sections` call (the single open stays single) but never
    merged into the returned view: they widen validation only, never the
    payload. :func:`cache_rebuild_is_worthwhile` passes ``require=("shim",)``
    so a lost or stale ``shim`` section makes a rebuild worthwhile even while
    ``names`` still validates on its own.

    On success returns one flat dict holding exactly the :data:`NAMES_KEYS`
    keys, each checked by its validator. ``instructions``, ``hosts``,
    ``project_scopes`` and ``owners`` are required; the rest read as their
    defaults when a payload omits them. When the ``shim`` section is required too, its tree's
    nodes must carry usable scope fields (:func:`valid_tree_node`).

    *digests*, when given, collects the per-section digests computed here
    for reuse by a subsequent :func:`write_sections` — see
    :func:`read_sections`.
    """
    from .cache_sections import SHIM_SECTION

    payloads = read_sections(loaded_projects, ["names", *require], digests=digests)
    if payloads is None:
        return None
    merged = payloads["names"]
    if not all(names_key_valid(merged, key) for key in NAMES_KEYS):
        return None
    # The tree's own shape is the shim's to judge; the wall reads its scope fields.
    tree = payloads.get(SHIM_SECTION, {}).get("tree")
    if tree is not None and not valid_tree_node(tree):
        return None
    return {key: names_value(merged, key) for key in NAMES_KEYS}


def cache_rebuild_is_worthwhile(
    projects: list["Project"], *, digests: dict[str, str] | None = None
) -> bool:
    """Whether collecting and writing a fresh entry would do any good.

    False when write_sections would drop the result (roots that loaded no
    project, :func:`keeps_entries`; no cache path; ephemeral fingerprint) or
    when every on-disk section is already valid — in every False case the
    caller should skip the collect, which runs the projects' init modules and
    enumerates their hosts. :func:`keeps_entries` is checked FIRST: the
    ephemeral probe resolves the process inventory, which may be a networked
    backend, and a caller whose entry is never kept must not pay that for an
    answer that is always False.

    *digests* is filled with the per-section digests the validity check
    computes, for the caller to hand straight to :func:`write_sections` on a
    miss — never compute a digest twice (:func:`read_sections`).

    Also requires the ``shim`` section to validate (:func:`read_cache`'s
    *require*): a lost or stale ``shim`` entry is a miss for the WRITER, so a
    deleted or hand-edited entry is rebuilt by the next TAB or root help that
    checks, instead of handing over forever — without a second open of the cache
    file, since the digest it needs is computed in the same
    :func:`read_sections` call as the ``names`` check above.
    """
    return cache_is_writable(projects) and cache_is_stale(projects, digests=digests)


def cache_is_writable(projects: list["Project"]) -> bool:
    """Whether :func:`write_sections` would keep an entry for *projects* at all.

    The cheap half of :func:`cache_rebuild_is_worthwhile`: no key-set stats,
    so a caller can ask it before paying for anything a rebuild needs. False
    when no entry is kept for *projects* (:func:`keeps_entries`), with no cache
    path (the cache is off), or with an inventory whose fingerprint is
    ephemeral; :func:`keeps_entries` first, for the reason
    :func:`cache_rebuild_is_worthwhile` gives.
    """
    return (
        keeps_entries(projects)
        and _cache_path() is not None
        and not _fingerprint_is_ephemeral(projects)
    )


def cache_is_stale(projects: list["Project"], *, digests: dict[str, str] | None = None) -> bool:
    """Whether any on-disk section, ``shim`` included, fails to validate for *projects*.

    The key-set half of :func:`cache_rebuild_is_worthwhile`, for a caller that
    has already established :func:`cache_is_writable`. *digests* is filled as
    :func:`cache_rebuild_is_worthwhile` documents.
    """
    from .cache_sections import SHIM_SECTION

    return read_cache(projects, digests=digests, require=(SHIM_SECTION,)) is None


def write_cache(  # noqa: PLR0913 — one keyword arg per cached name-set, by design
    loaded_projects: list["Project"],
    instructions: list[dict[str, Any]],
    hosts: list[str],
    *,
    docker_hosts: list[str] | None = None,
    docker_use_cases: list[str] | None = None,
    docker_images: list[str] | None = None,
    docker_services_by_use_case: dict[str, list[str]] | None = None,
    active_projects: list[str] | None = None,
    term_backends: list[str] | None = None,
    transfer_backends: list[dict[str, Any]] | None = None,
    usernames: list[str] | None = None,
    commands: list[dict[str, Any]] | None = None,
    labs: list[str] | None = None,
    hosts_by_lab: dict[str, list[str]] | None = None,
    host_drops: list[dict[str, Any]] | None = None,
    host_classes_by_id: dict[str, str] | None = None,
    projects: list[str] | None = None,
    links: list[dict[str, Any]] | None = None,
    logins_by_host: dict[str, list[dict[str, Any]]] | None = None,
    docker_default_parent_by_lab: dict[str, str] | None = None,
    inventory_names: list[str] | None = None,
    option_candidates: dict[str, Any] | None = None,
    project_scopes: list[dict[str, Any]] | None = None,
    owners: dict[str, Any] | None = None,
    offered_labs: list[str] | None = None,
    builtin_markers: list[str] | None = None,
    shim: dict[str, Any] | None = None,
    digests: dict[str, str] | None = None,
    tainted: bool = False,
) -> None:
    """Write every section from the slow path's collected name sets.

    The compatibility writer over :func:`write_sections`: one keyword per
    :data:`NAMES_KEYS` key, every one of them ``names`` payload, and a key
    not given is stored as the table's default. ``project_scopes`` not given
    is *loaded_projects*' records (:func:`collect_project_scopes`), and
    ``owners`` not given is an empty owner map for every owned key: nothing
    given, nothing owned. A NEW cached item
    should be a ``Section`` registration written through
    :func:`otto.config.cache_sections.write_section`, not another keyword.

    ``entry()`` does not call it: its writer
    (``otto.cli.main.write_completion_cache``) collects every registered
    section with that section's own collector and writes them through
    :func:`write_sections`. *shim* is the other registered section, written
    here in the same atomic update as ``names`` when given; a caller that
    omits it leaves the stored entry with a stale digest, so every later
    invocation reads as a miss and re-collects — pass ``shim=`` or write it
    through :func:`otto.config.cache_sections.write_section`.

    Skipped silently when no entry is kept for *loaded_projects*
    (:func:`keeps_entries`: roots that loaded no project, whose workspace
    entry an empty collect would misdescribe). Also skipped when the process
    inventory cannot report freshness — see
    :func:`_fingerprint_is_ephemeral`; this is the write with the largest
    payload, so it is where the unbounded growth would have hurt most.

    Atomic via ``tempfile`` + ``os.replace`` so a concurrent otto
    invocation can't observe a half-written file.

    *digests*: hand it the dict a preceding
    :func:`cache_rebuild_is_worthwhile` filled, so the digests its validity
    check computed are stored rather than recomputed
    (:func:`write_sections`).

    *tainted* marks every written section unservable — pass
    ``bool(result.errors)`` from the composition root, so a partial workspace
    is stored (it still records what the digests were) but never served. A
    *host_drops* entry marked ``timed_out`` shortens the write's TTL to
    :data:`UNFINGERPRINTED_CACHE_TTL_SECONDS`. See :func:`write_sections`.
    """
    # First, so it holds exactly the parameters (one per NAMES_KEYS key, and the
    # rest); a copy, as a tracer reading the frame's locals may refresh the original.
    given = dict(locals())
    if project_scopes is None:
        given["project_scopes"] = collect_project_scopes(loaded_projects)
    if owners is None:
        given["owners"] = {key: {} for key in PAYLOAD_OWNERS}
    names = {key: names_value({}, key) if given[key] is None else given[key] for key in NAMES_KEYS}
    payloads: dict[str, dict[str, Any]] = {"names": names}
    if shim is not None:
        payloads["shim"] = shim
    write_sections(
        loaded_projects,
        payloads,
        tainted=tainted,
        digests=digests,
    )


def _payload_hit_a_deadline(payloads: dict[str, dict[str, Any]]) -> bool:
    """Whether the ``names`` payload's host enumeration missed its deadline (#744).

    A deadline is no full answer: the source may be fine and merely slow (a
    cold start under a slow tracer was enough). Stored for the normal TTL, its
    ``hosts: ["local"]`` left ``otto host <TAB>`` offering only ``local`` for a
    day; :func:`write_sections` therefore caps such a write's TTL at
    :data:`UNFINGERPRINTED_CACHE_TTL_SECONDS`. Read off the payload's
    ``host_drops`` (their ``timed_out`` marker, never the reason text), so
    every writer reaches the same decision.
    """
    drops = payloads.get("names", {}).get("host_drops") or []
    return any(isinstance(drop, dict) and drop.get("timed_out") is True for drop in drops)


def _tainted_entry_is_already_current(
    stored: dict[str, Any], sections: "list[Section]", fresh: dict[str, str]
) -> bool:
    """Whether re-writing these sections as tainted would change nothing.

    True iff EVERY section about to be written already sits on disk marked
    tainted with the identical digest. A tainted section is never served, so
    such a write is pure cost — and it is not a one-off: the entry it would
    replace is byte-for-byte the entry it just refused to serve, so a broken
    workspace would rewrite the cache on every single invocation, forever.
    That defeats the already-valid-entry write skip, on that skip's own
    rationale (a write on a network filesystem needs a commit and invalidates
    client cache), at exactly the moment a user is TABbing repeatedly to work
    out what broke.

    Both halves are load-bearing. An UNTAINTED stored entry with a matching
    digest must still be overwritten — it would otherwise keep being SERVED
    for a workspace that no longer loads. A MOVED digest must still be
    written: that is the user editing the broken file, and the fix has to be
    able to land.
    """
    for section in sections:
        entry = stored.get(section.name)
        if not isinstance(entry, dict) or not entry.get("tainted"):
            return False
        if entry.get("fingerprint") != fresh[section.name]:
            return False
    return True


def write_sections(
    projects: list["Project"],
    payloads: dict[str, dict[str, Any]],
    *,
    tainted: bool = False,
    digests: dict[str, str] | None = None,
) -> None:
    """Write (or update) the named sections' payloads in ONE atomic file update.

    ``KeyError`` for a payload keyed on an unregistered section name, raised
    before any I/O. Skipped silently when no entry is kept for *projects*
    (:func:`keeps_entries`) and for an ephemeral inventory digest, for the
    reasons :func:`write_cache` documents — this
    is the single writer under ``entry()``'s
    (``otto.cli.main.write_completion_cache``), the keyword writer
    :func:`write_cache` and :func:`otto.config.cache_sections.write_section`.

    Sections not named in *payloads* are left as they are. Reserved
    ``__*__`` namespaces (collected tests, tunnel ids) are carried forward
    untouched. A file from an OLDER schema contributes only those
    namespaces: its entries can never be served again, so they are dropped
    here rather than being parsed by every TAB forever.

    *tainted* marks every section this call writes; a tainted section is
    stored but never served (see :func:`read_sections`). A wholly tainted
    write whose entries are ALREADY on disk, tainted, with matching digests
    is skipped — see :func:`_tainted_entry_is_already_current`.

    *digests*: per-section digests to trust instead of recomputing —
    :func:`cache_rebuild_is_worthwhile` fills it on the miss that triggered
    this write, so no key set is hashed twice. The stored digest then
    describes the tree AS THE VALIDITY CHECK SAW IT; anything user code
    moved in between simply makes the next read a miss, which is the safe
    direction. A lab-keyed digest is trusted only while the entry on disk
    stored the same lab key paths this write computes: the check digested
    the stored ones.

    Each written entry stores its TTL class (``ttl_seconds``) and, for a
    lab-keyed section, its lab key paths (``lab_key_paths``), computed here
    from the prepared lab sources and the declared lists' import roots
    (:func:`~otto.config.cache_sections.entry_key_paths`), so a warm reader
    recomputes neither and never walks. This
    is the one place the TTL is decided: :func:`_cache_ttl_seconds`, capped at
    :data:`UNFINGERPRINTED_CACHE_TTL_SECONDS` for every section of a write
    whose ``names`` payload holds a host enumeration that missed its deadline
    (:func:`_payload_hit_a_deadline`). The shim enforces the same stored
    value, so the two cannot disagree.
    """
    from ..home_root import code_is_current, code_to_store, install_identity, touch
    from .cache_sections import (
        SECTIONS,
        entry_key_paths,
        needs_lab_keys,
        section_by_name,
        section_digests,
    )

    chosen = [section_by_name(name) for name in payloads]
    if not keeps_entries(projects) or _fingerprint_is_ephemeral(projects):
        return

    cache_path = _cache_path()
    if cache_path is None:
        return

    cache_path.parent.mkdir(parents=True, exist_ok=True)

    existing: dict[str, Any] = {}
    if cache_path.is_file():
        try:
            loaded = json.loads(cache_path.read_text())
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, json.JSONDecodeError):
            pass

    top: dict[str, Any] = {
        key: value
        for key, value in existing.items()
        if isinstance(key, str) and key.startswith("__") and key.endswith("__")
    }
    stored = existing.get("sections")
    marker = _code_marker(cache_path)
    kept = (
        _written_by_this_install(existing)
        and isinstance(stored, dict)
        and code_is_current(existing.get("code"), marker, time.time())
    )
    sections_map: dict[str, Any] = dict(stored) if kept and isinstance(stored, dict) else {}
    lab_keyed = [section for section in SECTIONS if section.lab_keyed]
    lab = (
        [str(path) for path in entry_key_paths(projects)]
        if any(needs_lab_keys(section) for section in chosen)
        else []
    )
    trusted = dict(digests or {})
    stale = [
        section.name
        for section in lab_keyed
        if section.name in trusted
        and (sections_map.get(section.name) or {}).get("lab_key_paths") != lab
    ]
    if stale:
        for name in stale:
            del trusted[name]
        for section in SECTIONS:
            if section.derived_from:
                trusted.pop(section.name, None)
    keys = {section.name: {"lab_key_paths": lab} for section in lab_keyed}
    fresh = section_digests(projects, chosen, known=trusted, stored=keys)
    if tainted and _tainted_entry_is_already_current(sections_map, chosen, fresh):
        return
    now = int(time.time())
    ttl = _cache_ttl_seconds(projects)
    if _payload_hit_a_deadline(payloads):
        ttl = min(ttl, UNFINGERPRINTED_CACHE_TTL_SECONDS)
    for section in chosen:
        entry: dict[str, Any] = {
            "fingerprint": fresh[section.name],
            "generated_at": now,
            "tainted": bool(tainted),
            "ttl_seconds": ttl,
            "payload": payloads[section.name],
        }
        if section.lab_keyed:
            entry["lab_key_paths"] = lab
        sections_map[section.name] = entry
    top["schema"] = SCHEMA_VERSION
    top["install"] = install_identity()
    # Asked after the payloads were collected: the code that built them has run.
    code = code_to_store(existing.get("code") if kept else None, loaded_code_files())
    top["code"] = code.record
    top["sections"] = sections_map
    _atomic_write_json(cache_path, top)
    if code.read:
        # The code was read just now: the check window starts with this write. A
        # record kept as it was keeps its marker's window, so a run of rebuilds
        # never puts the next check off.
        touch(marker)


def _atomic_write_json(cache_path: Path, obj: dict[str, Any]) -> None:
    """Write *obj* as JSON to *cache_path* through :func:`otto.utils.atomic_write_bytes`.

    A concurrent reader always sees either the old file or the complete new
    one, never a half-written mix. The temporary's name sits in
    ``_own_temporary_files`` while it exists, so a collect child that leaves
    by ``os._exit`` mid-write can remove it first.

    The parent is created by the CALLERS (four sites in this module already do
    it, and did before the cache moved to the workspace home), so this function
    does not repeat it -- the temporary is created in that parent and would
    fail loudly if it were missing.
    """
    from ..utils import atomic_write_bytes  # function-local, like this module's other utils use

    atomic_write_bytes(cache_path, json.dumps(obj).encode(), pending=_own_temporary_files)


_own_temporary_files: set[str] = set()
"""The temporary files this process's cache writes have open, until each is moved into place."""


def discard_own_temporary_files() -> None:
    """Remove this process's unfinished cache writes, before it exits without unwinding."""
    for name in list(_own_temporary_files):
        with contextlib.suppress(OSError):
            Path(name).unlink()
    _own_temporary_files.clear()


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


def collect_reservation_usernames(projects: list["Project"]) -> list[str]:
    """Best-effort usernames for ``--holder`` completion (cached).

    Builds the selected reservation backend (first project with a
    ``[reservations]`` section) and, when it implements
    :class:`~otto.reservations.protocol.SupportsUsernameCompletion`, returns
    ``list_usernames()`` sorted. Runs on the slow path; any failure (no backend
    configured, build error, enumeration error, missing capability) yields
    ``[]`` so completion degrades gracefully and never blocks real work.
    """
    from ..reservations.factory import build_backend
    from ..reservations.protocol import SupportsUsernameCompletion

    for project in projects:
        settings = getattr(project, "reservation_settings", None)
        if not settings:
            continue
        try:
            backend = build_backend(settings=settings, project_root=project.root)
            if isinstance(backend, SupportsUsernameCompletion):
                return sorted(backend.list_usernames())
        except Exception:  # noqa: BLE001 — completion fallback, best-effort username list; return empty on any error
            return []
        return []
    return []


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
    writer, which stores a payload holding one on the short TTL
    (:func:`_payload_hit_a_deadline`). Enumerates nothing of its own — it reads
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

    Written by the slow-path cache writer only. Even so it enumerates ONCE and
    groups by membership rather than calling :func:`collect_host_ids` per lab:
    that shape was O(labs²) backend queries for a non-file host source, which
    the short TTL for those sources (see :func:`_cache_ttl_seconds`) would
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
:data:`~otto.pre_lab_scope.OWNED_PAYLOAD_KEYS`' order (the owned keys themselves).

Each maps a value to its owners (raw project names; ``None`` for one no
project owns), nested one level for ``docker_services_by_use_case``
(:data:`~otto.pre_lab_scope.NESTED_OWNER_KEYS`), as that payload is. ``hosts`` names the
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
# The collect child: the process that seeds and refreshes the test tables
# ---------------------------------------------------------------------------


def _acquire_collect_lock(lock: Path, *, owner: str = "") -> bool:
    """Try to take the collect child's lock (atomic ``O_EXCL`` create), writing *owner* in it.

    Returns ``False`` when another process holds a fresh lock; steals and takes
    a lock older than :data:`COLLECT_LOCK_STALE_SECONDS` (its holder died).
    With no *owner*, the lock holds this process's id.
    """
    now = time.time()
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        try:
            age = now - lock.stat().st_mtime
        except OSError:
            return False
        if age <= COLLECT_LOCK_STALE_SECONDS:
            return False
        with contextlib.suppress(OSError):
            lock.unlink()
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except OSError:
            return False
    except OSError:
        return False
    with contextlib.suppress(OSError):
        os.write(fd, (owner or str(os.getpid())).encode())
    os.close(fd)
    return True


def _release_collect_lock_if_owned(lock: Path, owner: str) -> None:
    """Free *lock* when *owner* holds it: a killed child could not free it itself."""
    with contextlib.suppress(OSError):
        if lock.read_text() == owner:
            lock.unlink()


def _collect_file(name: str) -> Path | None:
    """*name* beside the cache file (the lock, the cooldown stamp); ``None`` with no cache."""
    cache_path = _cache_path()
    return None if cache_path is None else cache_path.parent / name


def _younger_than(path: Path | None, seconds: float) -> bool:
    """Whether *path* exists and was stamped less than *seconds* ago (one ``stat``)."""
    if path is None:
        return False
    try:
        return time.time() - path.stat().st_mtime <= seconds
    except OSError:
        return False


def collect_cooldown_active() -> bool:
    """Whether a collect child failed less than :data:`COLLECT_COOLDOWN_SECONDS` ago."""
    return _younger_than(_collect_file(COLLECT_COOLDOWN_FILENAME), COLLECT_COOLDOWN_SECONDS)


def stamp_collect_cooldown(reason: str) -> None:
    """Record that a collect child failed now, and why; never raises."""
    stamp = _collect_file(COLLECT_COOLDOWN_FILENAME)
    if stamp is None:
        return
    with contextlib.suppress(OSError):
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(reason + "\n")


@dataclass(frozen=True)
class CollectChildState:
    """The collect child's lock and cooldown, as ``otto cache info`` reports them.

    A detached child's failures are silent by design (no terminal to print
    to), so these two files are the only trace it leaves.
    """

    lock_age: float | None
    """Seconds since the lock was taken; ``None`` when no child holds it."""
    cooldown_age: float | None
    """Seconds since a child last failed; ``None`` when none has."""
    cooldown_reason: str = ""
    """Why it failed, as the child stamped it."""

    @property
    def lock_is_stale(self) -> bool:
        """Whether the lock outlived any child (the next one takes it over)."""
        return self.lock_age is not None and self.lock_age > COLLECT_LOCK_STALE_SECONDS

    @property
    def cooling_down(self) -> bool:
        """Whether no child starts yet, after a failure."""
        return self.cooldown_age is not None and self.cooldown_age <= COLLECT_COOLDOWN_SECONDS


def collect_child_state() -> CollectChildState:
    """Read the collect child's lock and cooldown stamp (two ``stat`` calls, one read)."""
    now = time.time()

    def age(name: str) -> float | None:
        path = _collect_file(name)
        try:
            return None if path is None else now - path.stat().st_mtime
        except OSError:
            return None

    cooldown_age = age(COLLECT_COOLDOWN_FILENAME)
    reason = ""
    stamp = _collect_file(COLLECT_COOLDOWN_FILENAME)
    if cooldown_age is not None and stamp is not None:
        with contextlib.suppress(OSError):
            reason = stamp.read_text().strip()
    return CollectChildState(
        lock_age=age(COLLECT_LOCK_FILENAME), cooldown_age=cooldown_age, cooldown_reason=reason
    )


@dataclass(frozen=True)
class _ChildCommand:
    """How to start the collect child."""

    argv: list[str]
    env: dict[str, str]
    cwd: Path
    owner: str
    """The token the child writes into the lock it takes."""


def _collect_child_command(
    home: Path, *, mode: str = DUMP_TESTS_STORED, roots: "Sequence[str] | None" = None
) -> _ChildCommand | None:
    """Return how to start the collect child, or ``None`` with no venv ``otto``.

    The *venv* ``otto`` binary (so ``entry`` runs, unlike ``python -m otto``)
    with the completion variables stripped, so the child collects instead of
    answering another completion. It starts in *home* (created here): the
    workspace home, or a scratch directory for the live mode, never the
    shell's cwd, whatever a project holds. Its path variables are given the
    kept spelling (``~`` expanded, a relative entry joined to this process's
    cwd) and ``OTTOPATH``'s repeats collapsed first. *mode* is the value of
    :data:`DUMP_TESTS_ENV_VAR`: :data:`DUMP_TESTS_STORED` (the value the
    console-script shim also sets) or :data:`DUMP_TESTS_LIVE`. *roots*, when
    given (the live mode's, :func:`run_live_collect_child`), go to the child
    in :data:`COLLECT_ROOTS_ENV_VAR`.
    """
    import sys

    from ..home_root import HOME_ENV_VAR
    from ..utils import _PATH_LIST_SEP, collapse_path_list, kept_path_spelling
    from .env import OTTOPATH_ENV_VAR, XDIR_ENV_VAR

    otto_bin = Path(sys.executable).parent / "otto"
    if not otto_bin.exists():
        return None
    env = dict(os.environ)
    for var in (COMPLETION_ENV_VAR, "COMP_WORDS", "COMP_CWORD"):
        env.pop(var, None)
    for var in (OTTOPATH_ENV_VAR, XDIR_ENV_VAR, HOME_ENV_VAR):
        if env.get(var):
            # os.path, not pathlib: the console-script shim (stdlib only, no
            # pathlib) builds the same environment and must agree byte for byte.
            paths = [kept_path_spelling(p) for p in _PATH_LIST_SEP.split(env[var]) if p]
            if var == OTTOPATH_ENV_VAR:
                paths = collapse_path_list(paths)
            env[var] = os.pathsep.join(paths)
    env[DUMP_TESTS_ENV_VAR] = mode
    if roots is not None:
        env[COLLECT_ROOTS_ENV_VAR] = json.dumps(list(roots))
    owner = f"{os.getpid()}-{time.monotonic_ns()}"
    env[COLLECT_OWNER_ENV_VAR] = owner
    with contextlib.suppress(OSError):  # a cwd that is not there fails the start
        home.mkdir(parents=True, exist_ok=True)
    return _ChildCommand(argv=[str(otto_bin)], env=env, cwd=home.absolute(), owner=owner)


def run_collect_child() -> bool:
    """Run the collect child and wait for it, at most the cap; ``True`` when it succeeded.

    For a cold table: the one TAB that blocks. Skipped (``False``) during the
    cooldown after a failure, while another collect child holds the lock, or
    with no cache. A timeout, a spawn failure or a non-zero exit stamps the
    cooldown. The child writes the tables and prints nothing; the caller
    reads them afterwards. Never raises: completion must never traceback into
    the shell.
    """
    import subprocess

    lock = _collect_file(COLLECT_LOCK_FILENAME)
    if lock is None or collect_cooldown_active():
        return False
    if _younger_than(lock, COLLECT_LOCK_STALE_SECONDS):
        return False
    command = _collect_child_command(lock.parent)
    if command is None:
        return False
    try:
        proc = _wait_for_child(command, stdout=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        # The child was killed before it could stamp or unlock for itself.
        stamp_collect_cooldown("timed out")
        _release_collect_lock_if_owned(lock, command.owner)
        return False
    except (subprocess.SubprocessError, OSError) as exc:
        stamp_collect_cooldown(f"{type(exc).__name__}: {exc}")
        return False
    if proc.returncode != 0:
        stamp_collect_cooldown(f"exit {proc.returncode}")
        return False
    return True


def _wait_for_child(command: _ChildCommand, *, stdout: int) -> "subprocess.CompletedProcess[str]":
    """Run the collect child *command* and wait for it, killed past the cap plus a grace.

    The one waited-for start of both modes; *stdout* is ``DEVNULL`` for the
    stored-tables mode, ``PIPE`` for the live one. Raises what
    ``subprocess.run`` raises; each caller decides what a failure means.
    """
    import subprocess

    return subprocess.run(  # noqa: S603 — venv otto binary, fixed argv, no shell
        command.argv,
        env=command.env,
        cwd=command.cwd,
        stdin=subprocess.DEVNULL,
        stdout=stdout,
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
    answer kept), is bounded by the same cap as the
    stored-tables mode, and prints ``{"names": [...], "markers": [...]}``,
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
            command = _collect_child_command(Path(scratch), mode=DUMP_TESTS_LIVE, roots=roots)
            if command is None:
                return None
            proc = _wait_for_child(command, stdout=subprocess.PIPE)
        printed = json.loads(proc.stdout) if proc.returncode == 0 else None
    except (subprocess.SubprocessError, OSError, ValueError):
        return None
    if not isinstance(printed, dict):
        return None
    names, markers = printed.get("names"), printed.get("markers")
    if not (_valid_str_list(names) and _valid_str_list(markers)):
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
    return roots if _valid_str_list(roots) else None


def spawn_collect_child() -> bool:
    """Start the collect child detached, and do not wait for it; ``True`` when one started.

    Mirrored by ``otto._shim_complete.spawn_refresh``, which may not import
    this module: change both or neither (tests/unit/shim/test_differential.py).

    The check behind a TAB whose tables are due one: the child re-reads what
    moved while the shell has its answer. It gets its own session
    (``start_new_session``), ``/dev/null`` for every stream and no inherited
    descriptors, so nothing it does reaches the shell. Skipped when a collect
    child holds a fresh lock (one ``stat``: a burst of TABs starts one child)
    and during the cooldown after a failure. Starting it touches the
    ``tests`` marker, as the console-script shim's start does, so the TABs
    of a burst ask for no other; a marker that cannot be touched starts no
    child at all. Never raises.
    """
    from .collected_tests import mark_tables_checked

    lock = _collect_file(COLLECT_LOCK_FILENAME)
    if lock is None or _younger_than(lock, COLLECT_LOCK_STALE_SECONDS):
        return False
    if collect_cooldown_active():
        return False
    command = _collect_child_command(lock.parent)
    if command is None:
        return False
    if not mark_tables_checked(lock.parent):
        # With no record of this check, every TAB past the window would start one.
        return False
    import subprocess

    try:
        child = subprocess.Popen(  # noqa: S603 — venv otto binary, fixed argv, no shell
            command.argv,
            env=command.env,
            cwd=command.cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
    except (subprocess.SubprocessError, OSError):
        return False
    _detached_children[:] = [c for c in _detached_children if c.poll() is None]
    _detached_children.append(child)
    return True


_detached_children: list[Any] = []
"""Every detached collect child this process started, never waited on.

Held so that dropping the handle while the child still runs, which is the
point, is not reported as a leak: the child outlives this process.
"""


_collect_refresh_requested = False
"""Set by a completer that answered from a table with moved files; see below."""


def request_collect_refresh() -> None:
    """Ask for a detached collect child once this completion's answer is written.

    A completer returns its candidates to click, which prints them; the spawn
    waits for that (:func:`spawn_requested_refresh`, called by
    :func:`otto.cli.main.entry` after the command), so the child never delays
    the answer.
    """
    global _collect_refresh_requested  # noqa: PLW0603 — one request per process, read once at exit
    _collect_refresh_requested = True


def discard_collect_refresh_request() -> None:
    """Forget a request made before this completion began; only its own completers count."""
    global _collect_refresh_requested  # noqa: PLW0603 — see request_collect_refresh
    _collect_refresh_requested = False


def spawn_requested_refresh() -> None:
    """Start the detached collect child if a completer asked for one; clear the request."""
    global _collect_refresh_requested  # noqa: PLW0603 — see request_collect_refresh
    if not _collect_refresh_requested:
        return
    _collect_refresh_requested = False
    with contextlib.suppress(Exception):
        spawn_collect_child()


# ---------------------------------------------------------------------------
# Dynamic tunnel-id namespace, for `otto tunnel remove <id>` completion
# ---------------------------------------------------------------------------
#
# Like COLLECTED_TESTS_KEY above, this lives under its own reserved top-level
# key rather than inside a fingerprint entry: live tunnel state is discovered
# by process/argv inspection, not by anything the fingerprint's file-mtime
# hashing tracks, and it must never clobber (or be clobbered by) the main
# fingerprint entries. The TTL is intentionally short — tunnels come and go
# independently of otto invocations, so a stale id list is wrong far sooner
# than the main cache's config-derived data would be.
DYNAMIC_TUNNELS_KEY = "__dynamic_tunnels__"
DYNAMIC_TUNNELS_SCHEMA_VERSION = 3
"""Bumped 1 → 2 when tunnel ids stopped keying by the whole-corpus digest
(spec §4.2), and 2 → 3 when the lab files left the key: an entry now stores
its lab key paths and their digest, which a reader re-stats instead of
preparing the lab sources. An older entry is never matched again — it
expires on its own short TTL either way."""
DYNAMIC_TUNNELS_TTL_SECONDS = 120  # tunnel state is volatile; short TTL (spec §11.2)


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
    cache_path = _cache_path()
    if cache_path is None:
        return
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    existing: dict[str, Any] = {}
    if cache_path.is_file():
        try:
            loaded = json.loads(cache_path.read_text())
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, json.JSONDecodeError):
            pass
    namespace = existing.get(DYNAMIC_TUNNELS_KEY)
    if not isinstance(namespace, dict):
        namespace = {}
    lab = lab_key_paths(projects)
    namespace[_tunnel_scope_key(projects)] = {
        "schema_version": DYNAMIC_TUNNELS_SCHEMA_VERSION,
        "generated_at": int(time.time()),
        "lab_key_paths": [str(path) for path in lab],
        "lab_digest": _lab_paths_digest(lab),
        "ids": list(ids),
    }
    existing[DYNAMIC_TUNNELS_KEY] = namespace
    _atomic_write_json(cache_path, existing)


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
    cache_path = _cache_path()
    if cache_path is None or not cache_path.is_file():
        return None
    try:
        data = json.loads(cache_path.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    namespace = data.get(DYNAMIC_TUNNELS_KEY) if isinstance(data, dict) else None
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
# Beside DYNAMIC_TUNNELS_KEY, by the same pattern: a reserved top-level key,
# never inside a fingerprint entry, because docker state is the daemon's and
# changes with no file otto tracks. Two independently stamped sub-entries
# per host — a verb that asked about images knows nothing about containers —
# each judged against its own TTL: containers come and go, so 15 minutes; an
# image reference is a hint still worth offering a day later. A TAB reads
# this and writes nothing; an expired sub-entry is absent from the read,
# never deleted here.
DOCKER_OBSERVED_KEY = "__docker_observed__"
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
    cache_path = _cache_path()
    if cache_path is None:
        return
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    existing: dict[str, Any] = {}
    if cache_path.is_file():
        try:
            loaded = json.loads(cache_path.read_text())
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, json.JSONDecodeError):
            pass
    namespace = existing.get(DOCKER_OBSERVED_KEY)
    hosts = namespace.get("hosts") if isinstance(namespace, dict) else None
    if (
        not isinstance(namespace, dict)
        or namespace.get("schema_version") != DOCKER_OBSERVED_SCHEMA_VERSION
        or not isinstance(hosts, dict)
    ):
        hosts = {}
        namespace = {"schema_version": DOCKER_OBSERVED_SCHEMA_VERSION, "hosts": hosts}
    host_entry = hosts.get(host_id)
    if not isinstance(host_entry, dict):
        host_entry = {}
    host_entry[kind] = {
        "observed_at": int(time.time()),
        **{key: list(values)[:DOCKER_OBSERVED_CAP] for key, values in payload.items()},
    }
    hosts[host_id] = host_entry
    existing[DOCKER_OBSERVED_KEY] = namespace
    _atomic_write_json(cache_path, existing)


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
    cache_path = _cache_path()
    if cache_path is None or not cache_path.is_file():
        return {}
    try:
        data = json.loads(cache_path.read_text())
    except (OSError, json.JSONDecodeError):
        return {}
    namespace = data.get(DOCKER_OBSERVED_KEY) if isinstance(data, dict) else None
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
class SectionStatus:
    """How one cache section stands for THIS workspace — what ``otto cache info`` reports.

    ``state`` is one of ``fresh`` (the fast path serves it), ``stale`` (a key
    file changed since it was written), ``expired`` (older than the TTL),
    ``tainted`` (written while bootstrap reported errors — never served),
    ``outdated`` (an older schema), ``unreadable`` (a corrupt file or entry)
    or ``missing``. ``payload`` is the stored payload whenever the entry has
    one, servable or not: a stale entry still says what the LAST enumeration
    offered and dropped, which is usually the answer being looked for.
    """

    state: str
    generated_at: float | None = None
    ttl: int = CACHE_TTL_SECONDS
    payload: dict[str, Any] | None = None


def inspect_section(projects: list["Project"], name: str) -> SectionStatus:
    """Return section *name*'s standing for *projects*, judged as :func:`read_sections` judges it.

    Same file, same schema check, same order of tests — taint, then TTL, then
    digest — against the same stored lab key paths and TTL class, but a
    verdict with a reason instead of ``None``, and the payload regardless of
    the verdict. An entry without a usable TTL class or lab key paths is
    ``unreadable``. ``KeyError`` for an unregistered *name*.
    """
    from .cache_sections import (
        _StoredKeysMissingError,
        section_by_name,
        section_digests,
        stored_ttl_seconds,
    )

    section = section_by_name(name)
    cache_path = _cache_path()
    if not keeps_entries(projects) or cache_path is None or not cache_path.is_file():
        return SectionStatus(state="missing")
    try:
        data = json.loads(cache_path.read_text())
    except (OSError, json.JSONDecodeError):
        return SectionStatus(state="unreadable")
    if not _is_current(data, cache_path):
        return SectionStatus(state="outdated")
    stored = data.get("sections")
    entry = stored.get(name) if isinstance(stored, dict) else None
    if not isinstance(entry, dict):
        return SectionStatus(state="missing")
    raw_payload = entry.get("payload")
    payload = raw_payload if isinstance(raw_payload, dict) else None
    raw_generated = entry.get("generated_at")
    generated_at = float(raw_generated) if isinstance(raw_generated, (int, float)) else None
    ttl = stored_ttl_seconds(entry)
    if ttl is None:
        return SectionStatus(state="unreadable", generated_at=generated_at, payload=payload)
    try:
        digest = section_digests(projects, [section], stored=stored)[name]
    except _StoredKeysMissingError:
        return SectionStatus(state="unreadable", generated_at=generated_at, payload=payload)
    if entry.get("tainted"):
        state = "tainted"
    elif generated_at is None or time.time() - generated_at > ttl:
        state = "expired"
    elif entry.get("fingerprint") != digest:
        state = "stale"
    elif payload is None:
        state = "unreadable"
    else:
        state = "fresh"
    return SectionStatus(state=state, generated_at=generated_at, ttl=ttl, payload=payload)


@dataclass(frozen=True)
class InventoryDescription:
    """The process inventory as ``otto cache info`` reports it.

    ``blocker`` is ``None`` when an entry can be keyed on this inventory;
    otherwise the clause saying why nothing is written for the workspace —
    ``"is broken"`` for a declaration that failed to build, ``"cannot report
    freshness"`` for a backend whose ``fingerprint()`` is ``None`` (both make
    the digest ephemeral, R18) — so the section's standing can be worded
    truthfully beside it instead of promising a rebuild that cannot happen.
    """

    text: str
    blocker: str | None = None


def describe_inventory(projects: list["Project"]) -> InventoryDescription:
    """Return the process inventory for ``otto cache info``, resolved as completion resolves it.

    :func:`resolve_process_inventory` without the warning — this line IS the
    report — then classed the way the digest classes it: a broken declaration
    and a view that cannot report freshness are both named, because each
    is why nothing is ever written for the workspace and every TAB reloads.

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
            blocker="is broken",
        )
    if fingerprint is None:
        return InventoryDescription(
            text=f"{label} — cannot report freshness, so completion never caches",
            blocker="cannot report freshness",
        )
    return InventoryDescription(text=label)
