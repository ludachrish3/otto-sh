# TAB completion cache: lazy sub-caches, refreshed in the background

*Design. Status: for the maintainer's approval. 2026-12-16.*

## Intent

TAB completion is usually quick, but after a few minutes of use it often stutters.
Measured on 2026-12-15 (`strace`, every file syscall, a copy of
`docs/examples/quickstart-shell`):

- A warm TAB answered by the stdlib shim costs about 415–437 file operations, almost
  all of them Python's own start. The cache check itself is about 12.
- A TAB that finds the cache expired hands over to the full CLI and rebuilds the
  whole cache before it answers: about 2,950 file operations and 1.8 s on that small
  project, and more on a project whose host source is a networked inventory (up to the
  2 s host deadline). A cold test-name TAB took 9,750 operations and 5 s.
- The whole cache entry lives 5 minutes, not 24 hours, as soon as any project has a
  `[reservations]` table (even the built-in `json` backend, which caches no reservation
  data at all), a lab source that is not file-backed, an `init` module outside `libs`,
  or a host enumeration that missed its 2 s deadline. A project with only a json
  `[reservations]` table added rebuilt everything on an ordinary `otto test --<TAB>`
  exactly 5 minutes in. That is the stutter.

The cache is one monolithic `names` section (25 keys: instructions, hosts, labs, host
classes, options, reservation usernames, …) plus a `shim` section derived from it. A
change to any input, or the expiry of the most volatile item, rebuilds all of it, and
the rebuild blocks the TAB that noticed.

The maintainer wants the TAB path never to make the user wait on staleness, each kind
of cached data to go stale and refresh on its own, and the data to stay close to true.
Because refreshing no longer costs the user anything visible, freshness can be valued
more: tracked data rebuilds at least daily, and the instruction staleness of #2160 (an
edit to a module the init code imports from outside its own package went unseen for a
day) is closed by tracking what init actually loaded.

## Goals

- **A TAB never waits on a stale or expired cache.** It answers from what is cached and
  the refresh runs in parallel, in a detached process. The next TAB is served the fresh
  data.
- **Sub-caches.** The cached data is split by what it depends on. Each sub-cache has
  its own inputs, TTL, check time and rebuild; a change to one input, or the expiry of
  one live item, rebuilds that sub-cache alone.
- **Lazy and scoped to the request.** A TAB reads, checks and may refresh only the
  sub-caches its words need to be answered. That is every sub-cache its walk reads,
  not only the final value: `otto -l lab host dut run --<TAB>` reads the command tree,
  the lab names, the host ids and the host verbs. Nothing else is looked at, and
  nothing is filled up front.
- **Commands fill opportunistically.** A command that has already computed a
  sub-cache's full data in the normal course of its work (bootstrap ran the init
  modules; `otto test` collected) writes that sub-cache when it is missing or stale.
- **TTLs.** 24 hours by default for every sub-cache whose inputs the file system
  tracks. A short TTL only for data that changes outside anything otto can track
  locally (see Decided).
- **Why it went stale is recorded.** Each sub-cache records its last check, the reason
  it was last found stale or expired, and its last rebuild's time and duration.
  `otto cache info` shows them per sub-cache.
- **The instructions sub-cache tracks every file the init modules loaded** (#2160), not
  only each `init` name's own package tree.
- **Metrics.** The import budget measures the TAB states it does not measure today, so
  a regression in any of them is caught (see Decided).

## Non-goals

- Changing what completion offers: the scope rules, the superset rule ("completion may
  offer what dispatch refuses, never hide what works") and the offered values stay as
  they are.
- Fuzzy TAB (#597), the remote path completion protocol, and the test-name tables'
  internal format (they are already a separate, background-checked cache; they move
  under the same refresher but keep their records).
- Making otto commands other than TAB faster, except where they write a sub-cache they
  already computed.

## Anti-goals

- A TAB that blocks on a stale or expired sub-cache.
- Rebuilding everything because one input moved or one live item expired.
- A second refresh mechanism beside the test tables' detached child. There is one
  refresher, and the test tables use it.
- Threads. The TAB process exits as soon as it prints, which would kill a thread, and
  AGENTS.md rules out threads mixed with asyncio.
- A TAB whose cost grows with the size of the corpus or with the number of sub-caches
  that exist (maintainer ruling, 2026-09-28: a warm TAB must be O(1) on NFS).

## Approaches considered

1. **One cache file, split into sections.** Keep `completion_cache.json` and cut the
   `names` section into sub-cache sections, each with its own key set, fingerprint,
   TTL and reasons. It reuses the sections code, and a TAB reads one file. But every
   TAB parses the whole file, so its cost grows with everything ever cached, and every
   refresh rewrites the whole file under one lock, so refreshers for different
   sub-caches queue behind each other.
2. **One file per sub-cache (chosen).** The workspace's cache directory holds one small
   file per sub-cache, each self-describing. A TAB opens only the files its words need,
   refreshers for different sub-caches never touch each other's files, and each file
   is written with an atomic rename. Cost: a deep TAB opens three or four small files
   instead of one, the format is migrated, and `otto cache info` / `prune` / `clear`
   learn the layout.
3. **SQLite.** Good with concurrent writers, but its locking is unreliable on NFS, where
   the maintainer's projects (and possibly `OTTO_HOME`) live, and importing it adds to
   every TAB's start. Dropped.

The maintainer chose approach 2 (2026-12-16).

## Decided

### The sub-caches

Each sub-cache is a file under the workspace home's cache directory. The split below is
by what each depends on; the builder may merge or split further where a dependency
analysis shows two sets always move together, but never merge live data with tracked
data.

| Sub-cache | Holds (today's `names` keys) | Inputs | TTL |
|---|---|---|---|
| Built-in commands | otto's own command tree and options, `builtin_markers` | the otto version | 24 h |
| Registered names | `instructions`, `commands` (plugin commands), `host_classes_by_id` and the host-class views, `term_backends`, `transfer_backends`, `option_candidates` | every `settings.toml`, every module file the init modules loaded | 24 h |
| Projects | `projects`, `active_projects`, `project_scopes`, `owners` | every `settings.toml` | 24 h |
| Labs and hosts | `labs`, `offered_labs`, `hosts`, `hosts_by_lab`, `host_drops`, `logins_by_host`, `links`, `docker_hosts`, `docker_default_parent_by_lab`, `inventory_names` | the lab key paths; plus the registered-names inputs when a lab backend is registered by an init module | 24 h, or the live TTL when a source is not file-backed |
| Docker declarations | `docker_use_cases`, `docker_images`, `docker_services_by_use_case` | the files those declarations are read from | 24 h |
| Reservation holders | `usernames` | none trackable | live |
| Dynamic tunnels | today's `__dynamic_tunnels__` key | none trackable | 120 s, as today |
| Docker observed | today's `__docker_observed__` key (containers, images) | none trackable | 15 min / 24 h, as today |
| Test-name tables | today's `__collected_tests__` key, one file per project's table | their own per-file stats and `env` | as today (24 h); check window 10 min, as today |
| Remote path listings and the reservation sidecar | `remote_completion_cache.json`, already its own file | none trackable | 45 s / 120 s, as today; unchanged by this design |

Today the tunnels, Docker observed and test-name data are reserved keys inside
`completion_cache.json` (`__dynamic_tunnels__`, `__docker_observed__`,
`__collected_tests__`), not separate files; each becomes its own sub-cache file
(*builder check, 2026-12-16*). The remote sidecar is already a file and stays as it is.

- **Host verbs are not stored.** A host's verbs are its class's verbs (registered
  names) for a host id (labs and hosts); the shim composes them when it answers.
- **The json reservation backend triggers nothing.** Holder names exist only for a
  backend that implements username completion; a project with no such backend has no
  holders sub-cache at all.
- **A non-file host source (a networked inventory) puts only the labs-and-hosts
  sub-cache on a short TTL**, never the others. The short TTL for live data stays 5
  minutes unless the builder finds a reason otherwise (the builder's call, to be
  stated). With background refresh, a short TTL costs the user nothing visible.
- **Every 24-hour sub-cache rebuilds at least daily** whatever its inputs say, as a
  backstop for changes no tracked file shows.

### Each sub-cache file

A sub-cache file records:

- its payload;
- its inputs, as stat triples (path, mtime, size), written by the builder;
- when it was built, its TTL, and the otto version and schema that wrote it;
- when it was last checked;
- the reason it was last found stale or expired, and when; a short history of recent
  reasons (the builder picks the length, at most a few dozen entries);
- its last rebuild's start time and duration.

Writes are atomic: a temporary file, then a rename. A file another schema wrote is
treated as absent.

**The sub-cache files live in a directory named for the cache schema** (for example
`<workspace>/completion/v40/`), so machines on different otto versions sharing one
`OTTO_HOME` (the shared-home promise in `docs/architecture/startup-performance.md`)
each keep their own sub-caches instead of rebuilding and overwriting each other's on
every TAB. `otto cache prune` removes a schema directory nothing has used within its
age limit. *(My call: the alternative, one directory with a version check, makes two
versions on one home rebuild back and forth in the foreground.)*

### The TAB path

1. Resolve the words against the cached command tree, opening only the sub-cache files
   the walk and the final value need.
2. For each of them:
   - **present and readable:** answer from it, stale or expired or not. If its TTL has
     passed, or its check window has lapsed, it is queued for the background refresher.
     The TAB does not stat its inputs.
   - **absent, or unreadable by this otto:** build it in the foreground, bounded by a
     deadline (about 2 s; the builder states the value), then answer from what is
     ready. A build that misses the deadline goes on in the background, and the TAB
     answers with what it has (possibly nothing). This happens once per sub-cache per
     workspace in the ordinary case, since commands fill most sub-caches first. A
     test-name site keeps its current first-collect behaviour (a bounded wait on the
     collect child).
3. After the answer is written, if any sub-cache was queued in step 2, claim the
   workspace's refresher lock and start the refresher, or record the queued sub-caches
   as requests when the lock is already held (see The refresher).

**How the bounded build runs.** It needs otto beyond the stdlib shim, and there are
no threads, so the build runs in the refresher child from the start and the TAB waits
on it up to the deadline, as a cold test-name TAB waits on the collect child today. The
child builds only the sub-caches that TAB needs. When the deadline passes, the TAB
answers with what is ready (possibly nothing) and exits; the child finishes and writes.
The TAB no longer bootstraps in its own process, so a missing sub-cache never costs an
unbounded live bootstrap. *(My call, from the approved bounded wait: "answer what's
ready" after the deadline.)*

**A build during contained bootstrap errors** (a broken init module, a `settings.toml`
that does not parse) is written and served, with the errors recorded as its stale
reason, and is checked again at its next window instead of after its TTL. Today such a
build is stored "tainted" and never served, so every TAB re-runs the full path and
prints the warning again. Serving it follows the superset rule: it offers exactly what
loads, and the broken module's names would not work if offered. The command run is
where the error is shown. *(My call.)*

**A table from another interpreter, venv or pytest config** (its `env` moved) vouches
for nothing, as today: it is treated as absent and built within the deadline, not
served stale. *(As today.)*

**`otto --help` keeps its rule: cache or load, never a degraded screen.** Help is not
TAB, and a help screen missing the project's commands would mislead. With registered
names missing it loads live as today, and it writes the sub-cache it computed.
*(My call: unchanged behaviour.)*

### The check window

Each sub-cache has its own check window: 60 seconds, as the shim's marker window is
today, except the test-name tables, which keep their 10-minute window (maintainer
ruling, 2026-09-28: their check stats every tracked test file, on NFS). Inside its
window, a TAB answers without queuing a check. Once it lapses, the next TAB
that reads the sub-cache queues one. The background check stats the sub-cache's inputs
and rebuilds it only if one moved, or if its TTL has passed. A change to a tracked file
therefore reaches TAB one TAB after the check that saw it, at most about a minute plus
the rebuild's time after the edit.

### The refresher

- One mechanism: a detached child process in its own session, with no inherited
  descriptors and `/dev/null` for every stream, as `spawn_refresh` starts the collect
  child today. The test-name tables' refresh moves onto it, and the collect child's own
  lock and spawn path go away.
- **At most one refresher per workspace, ever** (maintainer, 2026-12-16: a user who
  presses TAB many times while waiting must not start a process per keypress). Bash
  runs each TAB to completion before the next, so a burst is a fast sequence of
  processes; each must see the first one's claim.
  - **The claim is atomic and taken by the TAB before it spawns:** it creates the
    workspace's refresher lock exclusively (an atomic create that works on NFS, such as
    `mkdir` or `O_CREAT | O_EXCL`), writing its host name, process id and time. Only
    the TAB that created it spawns a child, which takes the lock over. A TAB that finds
    the lock held spawns nothing. Today's collect child checks its lock with a `stat`
    before creating it, which lets two close TABs both start a child; this closes that.
  - **A request is recorded, not lost:** a TAB that finds the lock held, and has
    sub-caches due, records them as requests (one small file per sub-cache, or one
    touched marker each; the builder's call). The refresher works through its own list
    and every request, re-reading the requests before it exits, and releases the lock
    only when none is left. A request that lands after its last read is picked up by
    the next TAB that finds the sub-cache still due.
  - **A dead refresher's lock is recovered:** a lock older than the longest rebuild
    allowed (the builder states the bound), or whose process is gone on the same host,
    is taken over. A lock from another host is judged by its age alone.
  - **The bounded first build waits on the running refresher** when one holds the lock,
    instead of starting another: it adds its sub-cache as a request and waits on that
    sub-cache's file up to the deadline.
- A cooldown after a failed rebuild of a sub-cache, as the collect child has today, so a
  broken input does not start a refresher on every TAB.
- A rebuild that fails leaves the old file in place, records the failure as its reason,
  and is retried after the cooldown.
- Low priority: the child lowers its own scheduling priority, so it does not compete
  with the user's foreground work.

### Opportunistic fills from commands

A command writes a sub-cache only when it already holds that sub-cache's complete data
as a by-product of its work, and only when the sub-cache is missing or stale. A command
that loaded one lab does not hold the whole labs-and-hosts data, so it writes nothing
for it. Bootstrap, which runs every init module, holds the registered names; `otto test`
and `otto test --list-tests` already write the test tables. The write must not add more
than a few file operations to the command when the sub-cache is fresh (it is skipped
after one stat).

### The registered-names inputs (#2160)

After the init modules run, the builder records every module in `sys.modules` whose
file lies outside the interpreter's standard library and outside its site-packages
directories, and those files are the sub-cache's inputs, with every `settings.toml`.
That covers a project root, its `libs`, `PYTHONPATH` directories and editable
installs of plugins. Plugins installed into site-packages are covered by stats of the
site-packages directories themselves, whose mtime moves on any install, upgrade or
removal (the test tables' `env` check already relies on this). *(My call: an
editable-installed plugin is the same kind of miss as #2160, and the inputs are statted
only in the background, so a longer list costs no TAB.)* This replaces `resolved_init_paths`'s per-`init`-name
guess with what init actually read. A new module only matters once an already-loaded
file imports it, and editing that file moves an input. The background check stats this
list; the TAB never does.

### The other readers

The warm `otto --help` and the warm Typer completion path (zsh, fish, and the bash
hand-over; `CachedNames` in `otto.cli.main`) read the same sub-caches, scoped the same
way: help reads what the help it prints needs, and the Typer path what its walk needs.
They follow the same rules: answer from what is present, queue the stale for the
background refresher, and build a missing sub-cache within the deadline.

### `otto cache info`

For each sub-cache of the workspace: present or not, age, TTL, last check, the last
stale reason and when, the last rebuild's duration, and whether a rebuild is running.
It reads the sub-cache files and runs no check of its own. `otto cache prune` and
`otto cache clear` remove the sub-cache files, and `otto cache disable` keeps its
meaning: no cache is read or written, and completion runs live.

### Migration

The cache schema version is bumped. Nothing from the old `completion_cache.json` is
read or carried over, test tables and Docker observed data included: every sub-cache,
whatever it holds, fills the same lazy way from the first TABs and commands. The old
file is ignored, and `otto cache prune` / `clear` remove it. The one-time cost (a cold
build per sub-cache, a cold test collection per project) is paid once per user; there
is no migration code (maintainer ruling, 2026-12-16: a clean, consistent design over
preserving old cache data). This is not a breaking change for users: completion offers
the same values.

### Metrics

The import budget (`scripts/import_budget.py`) gains surfaces for the TAB states it does
not measure today, and their ceilings gate:

- a TAB inside the check window, per TAB kind (verbs, lab names, host ids, host verbs,
  instruction names, options, instruction options, test names);
- a TAB that finds its sub-cache stale or expired and queues a refresh: it must cost
  the same as a fresh one, plus the cost of starting the detached child, and the
  child's own operations are reported separately;
- a TAB that must build a missing sub-cache, per kind;
- the corpus-size delta that already pins the test-name path, extended to the
  registered-names inputs (more init files must not cost a warm TAB more).

The existing `completion_*` surfaces are kept or replaced by their equivalents.

## Constraints

- **ONE DECISION, ONE PLACE (AGENTS.md).** Each sub-cache's inputs, TTL and check are
  declared once, in one registration that the shim, the Typer path, help, the
  refresher, the command fills and `otto cache info` all read. There is one refresher
  and one atomic-write helper.
- **The shim stays stdlib-only**, and it reads a sub-cache file without importing otto.
- **A warm TAB is O(1)**: it opens only the files its words need and stats no inputs.
- **No threads.** Background work is a detached process.
- **Python 3.10 floor.**
- **The import budget does not grow** on any existing surface. Its ceilings are not
  raised to accept growth.
- **Tests** drive the shim and the Typer path through the same sub-cache function with
  the same input where both answer the same site, and pin: a burst of TABs against a
  stale sub-cache starts exactly one refresher, and a request made while it runs is
  rebuilt before it exits; a dead refresher's lock is recovered; a stale sub-cache is
  served and queued; an expired one likewise; one sub-cache's input change rebuilds only that
  sub-cache; a missing sub-cache is built within the deadline; a failed rebuild keeps
  the old file and records why; the json reservation backend creates no holders
  sub-cache; an edit to a module init imported from outside its package reaches TAB
  after one check (#2160).

## As built

Where the build departs from the decisions above, and why. The architecture
pages (`docs/architecture/subsystems/completion-cache.md`) describe the result.

- **The records directory is one per installation, not per schema:**
  `<workspace>/completion/v40-<hash>/`, the store name
  (`otto.home_root.store_name`): the schema, then a short hash of the otto version
  and the directory the `otto` package is installed in. Two installations of one
  release sharing an `OTTO_HOME` (two virtualenvs) would otherwise share records
  whose inputs (otto's own files, site-packages) are per-installation paths, and
  rebuild each other's at every check. The name is computed from constants, so a
  TAB pays no file operation for it. The refresher lock stays one per workspace;
  requests and the lock's owner carry the store name, so a refresher drains only its
  own installation's requests. The name holds no host name (maintainer, 2026-12-18):
  two machines with the same release at the same install path share one directory
  and rebuild each other's records at each check, a documented known limit, rather
  than every machine on a shared venv paying its own cold build.
- **The pytest config files are not the TAB's to stat (T9-a).** A test table's
  configs (`pytest.ini`, `pyproject.toml`, `tox.ini`, `setup.cfg`, ...) are the
  table record's inputs, checked by the refresher at the table's check window as the
  test files are. The TAB compares only the interpreter half of a table's `env`
  (the Python version, `sys.prefix`, the site-packages directories' stats and the
  project's settings), so a venv switch is still never served another venv's table,
  and a config edit reaches TAB within the table's window rather than at once.
- **`host_classes_by_id` lives in `labs_hosts`**, not in the registered names: it
  maps each declared host to its class, which comes from the lab data as much as
  from the registered classes, and only a TAB that typed a host id reads it beside
  that host's view (`host_views`).
- **Root help queues, it does not write (line 209).** A root help that had to load
  live hands `registered` and `projects` to the refresher once its screen is
  printed, when they are missing or a day old (the same one-`stat` gate as a
  command's fill), through the request and spawn path a TAB uses; it builds and
  writes nothing itself. Writing them would have cost a cold `otto --help` about
  770 more file operations, over its import-budget ceiling (maintainer,
  2026-12-18). The next help or TAB finds the records built.
- **One descriptor is inherited.** The refresher is started with no inherited
  descriptor but one: when a TAB waits for a build, the write end of a readiness
  pipe (`_OTTO_REFRESH_READY_FD`, passed by `pass_fds`), on which the refresher
  names each id as it is published, so the bounded wait never polls. A refresher
  started after the answer is queued with none.

## Left to the builder

- The exact split of the sub-caches, within the rule above, and their file names.
- The foreground deadline for a missing sub-cache (about 2 s) and the live TTL (5
  minutes unless there is a reason otherwise), each stated with its reason.
- The length of the stale-reason history.
- Whether the built-in command tree is shipped precomputed with otto or built on first
  use (it depends only on the otto version).
- How the shim's command tree is composed from the sub-caches at answer time.
