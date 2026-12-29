# The completion cache

The completion cache holds what shell completion and the root help screen
need to know about your projects: otto's own command tree, the commands,
instructions and options the projects register, the projects and their
scope, the labs and host ids, the declared Docker names, and, for each
project, a table of the test names and markers pytest collected. It is a set
of small **sub-caches**, one file each, which a TAB reads without waiting on
any of them being current and which a background process, the
**refresher**, keeps close to true. This page is the one place that explains
what each sub-cache holds, how it goes stale, who reads it and who writes it.
The shim that answers a bash TAB from it is on {doc}`completion`, the
commands that inspect and delete it are on {doc}`../../cli/cache/index`, and
what a user sees of the test names is on {doc}`../../cli/test/selection`.

The cache can be switched off, per user, with `[cache] enabled = false`; see
[Turning the cache off](../../cli/cache/index.md#turning-the-cache-off).

## Why there is a cache

A TAB keystroke and `otto --help` both need the names your projects register.
Without a cache, getting those names means running
{func}`~otto.bootstrap.bootstrap`, which imports every project's init modules.
That is user code. It may be slow, it may print, and it may be broken. None
of that is acceptable while the user waits for a
candidate list, and anything printed into a completing shell corrupts the
list the shell is parsing.

When a TAB does run user code (the cache off, or a completer that is
`live`), what that code prints never reaches the shell. A completing `otto`
sends its stdout to `/dev/null` before it loads anything and writes its
answer through a descriptor saved beforehand
({func}`~otto.utils.answer_channel`), so a print on import or at exit (an
`atexit` handler) goes nowhere. The completers that run during the TAB (a
plugin's `autocompletion=` callback, the import of a lazily loaded command
module) run with their stdout discarded, and only the words they return are
written to that descriptor. The live collect child below answers its parent
the same way.

The other constraint is the filesystem. On a network filesystem every path
syscall costs a round trip to the server, so wall time is roughly the round
trip times the number of `open`, `stat` and directory-listing calls
({doc}`../startup-performance` has the cost model and the measurements). The
cache therefore has three jobs: answer without running user code, answer
without checking anything (a TAB opens a few records and stats none of what
they were built from), and keep the checking and rebuilding off the
keystroke.

## Where it lives

A workspace's sub-caches are under its workspace home,
`$OTTO_HOME/<workspace key>/completion/`, with `OTTO_HOME` defaulting to
`~/.otto`. The workspace key comes from the set of project roots in
`OTTOPATH` ({func}`otto.config.home.workspace_key`): a short hash plus a
readable slug. It does not depend on the directory otto was run from, so one
workspace has exactly one cache. A workspace with no projects is the
`no-projects` workspace, and its TABs answer from its own `builtin` and
`registered` records.

```text
<workspace>/completion/
  refresh.lock/            the refresher lock, one per workspace whatever the installation
  requests/                <store>-<id>: a sub-cache a TAB asked its refresher for
                           (otto.subcache_refresh.request_name spells it)
  observed-<host>.json     when this host first saw each lock's owner (below)
  v40-3f9a07c2/            <store>: one directory per otto installation
    <id>.json              a record: one sub-cache's payload and its standing
    <id>.inputs.json       its inputs: the stat triples its build read
    <id>.failed            its last failed build: the reason and when
    <id>.publishing/       held while its record is written
    refresher.json         what the last refresher of this installation did
```

**One directory per otto installation.** Several otto installations can
share one `OTTO_HOME`: two releases, two virtualenvs, or two machines
({doc}`../startup-performance`, "Shared-home safety"). Their records' inputs
are per-installation paths (otto's own files, the site-packages
directories), so one installation's records look stale to another. Each
therefore keeps its own records in its own directory, the store
`v<schema>-<hash>`: the cache schema (`SCHEMA` in `otto.home_root`) and a
short hash of the otto version and the directory the `otto` package is
installed in. `otto.home_root.store_name` is the one place that decides it,
from constants alone, so a TAB pays no file operation for it; the shim, the
full CLI, the refresher and `otto cache` all call it. It also tags the
refresher's requests and its lock's owner, so a refresher drains only its own
installation's requests and builds only its own records, and a TAB that
finds another installation's refresher holding the lock answers at once.
A record stamped with another schema is treated as absent. `otto cache
info` names this installation's directory; `otto cache prune` removes one
nothing has written for its age limit, and `otto cache clear` removes all of
them. Two machines that installed the same release at the same path share a
directory; their records track each machine's own site-packages, so they
rebuild after each other. The one-file cache
of schemas up to 39 (`completion_cache.json`, its `.ok` markers and the old
collect child's `.completion_collect.lock` and `.failed`) is read by nothing;
`clear` and `prune` remove those files whatever their age. Nothing was
carried over from it: every sub-cache fills the same lazy way from the first
TABs and commands.

A few terms recur below:

- A file's **stat triple** is `[path, mtime_ns, size]`, the answer to one
  `stat` call; `[path, null, null]` records a path that did not exist.
- A sub-cache's **inputs** are the files and directories whose stat triples
  its build recorded. An input that moved since makes the sub-cache stale.
- A record is **due** when the refresher should look at it: past its TTL, or
  past its check window ([below](#the-check-window)).
- A completion **site** is the value a TAB is completing: a test-name site
  is a TAB at `otto test`'s `NAMES` positional, and an `-m` site is a TAB
  inside the value of `-m`.
- The console-script shim **hands over** a TAB it does not model (a `live`
  completer, a parse it does not mirror) to the full CLI in the same process
  ({doc}`completion`, "The resolver").

## The sub-caches

Each sub-cache is declared once, in `otto.subcache.SPECS`: its id, the
payload keys it holds, its TTL and its check window. Every reader and writer
(the shim, the Typer path, root help, the refresher, the command fills and
`otto cache info`) reads that one declaration. A payload key is in exactly
one sub-cache. The split is by what each depends on, so an input that moves,
or a live item that expires, rebuilds one sub-cache alone.

| Id | Holds | Inputs | TTL | Check window | Written by |
| --- | --- | --- | --- | --- | --- |
| `builtin` | otto's own command tree (`tree`, no project node) and otto's markers | otto's loaded module files in an editable install, else the installed otto distribution's metadata file; the directory Typer is installed in; the otto version, compared by value | 24 h | 60 s | the refresher |
| `registered` | `instructions`, plugin `commands`, `grafts` (the project and plugin nodes of the tree), `node_candidates`, `term_backends`, `transfer_backends`, `option_candidates`, `holders_source` | every `settings.toml` and `.otto/`, the declared lists and what a `.jsonnet` list may import, every file the init modules loaded ([below](#what-the-registered-names-track)), each loaded package's directory, each `libs` directory, the site-packages directories | 24 h | 60 s | the refresher; any command's bootstrap |
| `host_views` | `host_class_views`: the verbs `otto host <id>` offers for a host of each class | as `registered` | 24 h | 60 s | the refresher |
| `projects` | `projects`, `active_projects`, `project_scopes`, `owners.active_projects` | every `settings.toml` and each project's `.otto/` | 24 h | 60 s | the refresher; any command's bootstrap |
| `labs_hosts` | `labs`, `offered_labs`, `hosts`, `hosts_by_lab`, `host_drops`, `logins_by_host`, `links`, `docker_hosts`, `docker_default_parent_by_lab`, `inventory_names`, `host_classes_by_id`, and the owners of `hosts` and `inventory_names` | the lab key paths ([below](#the-lab-key-paths)), every `settings.toml`, the declared lists, the user settings file, the inventory's stat files, and the `registered` inputs (OS profiles, host classes and lab backends are init modules' registrations) | 24 h; 5 min when its data can move with no input moving | 60 s | the refresher |
| `docker_decl` | `docker_use_cases`, `docker_images`, `docker_services_by_use_case` and their owners | every `settings.toml`, the declared lists and what a `.jsonnet` list may import | 24 h | 60 s | the refresher |
| `holders` | `usernames`, for `--holder` | none: live data | 5 min | 60 s | the refresher, only when `registered.holders_source` is true |
| `tunnels` | the tunnel ids `otto tunnel` last discovered | its own lab key paths, which its reader stats again | 120 s | none | `otto tunnel list` and `remove` only |
| `docker_observed` | what each Docker daemon last said | none | 15 min for containers, 24 h for images, per entry | none | the docker verbs that ask a daemon |
| `tests-<key>` | one project's test table | the project's pytest config files; the table checks its test files itself ([below](#the-test-names-cache)) | 24 h | 10 min | the refresher; `otto test` |

- **Host verbs are not stored per host.** A host's verbs are its class's
  view (`host_views`) for the class its id maps to (`labs_hosts`'
  `host_classes_by_id`); the readers compose them when they answer.
- **The command tree is composed at answer time.** `builtin` is otto's own
  tree, serialised before any init module runs, so it depends on the otto
  version only. `registered` keeps what a bootstrap adds to it: `grafts`
  (project and plugin nodes, by mount path) and `node_candidates` (the
  options a built-in node gains). `otto.subcache.compose_tree` rebuilds the
  full tree in memory.
- **The json reservation backend triggers nothing.** Holder names exist only
  for a backend that completes usernames. `registered.holders_source` says
  whether any project has one; when none has, a `--holder` TAB answers
  nothing and no `holders` record is ever written.
- **Only `labs_hosts` goes live.** Its TTL drops to `LIVE_TTL_SECONDS` (five
  minutes) when its data may move with no input moving: a lab source whose
  backend is not registered, does not prepare, or is not file-backed; an
  inventory whose freshness is opaque or that cannot report it; or a host
  enumeration that missed its deadline ([below](#a-host-source-that-misses-its-deadline)).
  No other sub-cache shortens with it, apart from a build made under
  contained bootstrap errors ([below](#the-tab-path)), and the json
  reservation backend shortens nothing.
- **Every 24-hour sub-cache is rebuilt at least daily**, whatever its inputs
  say: the backstop for a change no tracked file shows.
- **`owners` is split** by the sub-cache that holds each owned key
  (`owners.<key>`), so reading the owners of `hosts` opens `labs_hosts` only.

### What each payload key holds

`option_candidates` is every options class a command may offer, described at
the build so that a TAB imports none of them: `rows`, each class's flags as
completion rows under its registry key, and `uses`, one per registration and
per project-instruction body, each with its key, its project and its
entries. A class that cannot be imported or described is left out, alone.
Each leaf of the tree, and of each host-class view, that a use covers
carries `candidates`, the indexes of those uses, and `candidates_at`, the
index in its `params` where their rows go: after the parameters the
command's function declares and before what Typer appends (its completion
options and the help option), the place `otto.config._typer.attached_position`
decides for the live command too. The build computes `candidates` with
`otto.cli.invoke.covering_uses`: the live offer's own gate (`offer_gate`,
which asks `leaf_accepts_options`) and then `otto.params.covering`, so the
cache and a dispatch agree on which classes cover a command. Two readers
union the candidates with the node's own parameters, a name or spelling
already taken skipped, and insert the rows at that place: the shim
(`otto._shim_complete`), at `candidates_at`, and the Typer path in `entry()`
(`otto.cli.invoke.completion_candidates`, which rebuilds each row with
`stub_param_from_row`), through the command's attached parameters. They
union and never merge, so a collision that stops the live command cannot
fail a TAB. The Typer path rebuilds no value completer for a row; the shim
answers a row's declared source as it answers any other site.

The Typer path reads the host-class views too. For a host whose class this
process has not registered (a project's, whose init module a TAB never runs)
`otto host <id>` offers that class's view as its menu, and each verb the view
holds resolves one of two ways. A verb the class inherits unchanged from a
built-in class carries `inherits`, that class's name, which the writer
decides by identity on the live classes
(`otto.cli.expose.builtin_verb_provider`): it resolves through the built-in
class, which every process registers, so it is that class's real command and
completes its values as the command does. Every other verb, an override or
one only the class has, is rebuilt from its rows
(`otto.cli.expose.view_verb_command`, through `stub_param_from_row`): it
parses as the class's own command and offers its covering flags, but, like
every row the Typer path rebuilds, it suggests no value (the shim does, from
the row's source). Nothing is imported either way. Like the entries and
values below, the candidates follow the selection at TAB: the readers keep a
use only when its `project` is one the run keeps: the in-process reader
through `otto.params.covering`, the shim through `otto.pre_lab_scope.admitted`
with `ADMIT_WALK`, the same rule.

The scope metadata lets a TAB, which loads no lab, offer only what the run's
projects contribute ({ref}`project-scope-help`). `project_scopes` holds one
record per discovered project: its raw `name`, its `root`, its declared
`lab_patterns` (`null` when it has no `[project]` table) and the raw names of
its satisfied required dependencies (`requires`). `owners.<key>` maps each
owned payload (`docker_use_cases`, `docker_images`,
`docker_services_by_use_case`, one level deeper by use-case,
`active_projects`, `inventory_names`, and `hosts` for the declared container
ids) to each value's owning projects, `null` for a value no project owns.
`otto.subcache.OWNED_PAYLOAD_KEYS` is that list, and
`otto.config.completion_cache.PAYLOAD_OWNERS` holds each key's enumeration. `offered_labs` is what `-l <TAB>` offers,
computed at the build, while `labs` stays every lab, which `-l <TAB>` offers
instead once `-I` names a project ({ref}`project-scope-help`).
`builtin_markers` is otto's own markers, offered whichever projects take
part. Each `instructions` and `commands` row, and each node of the tree,
records who owns it: `admission` (`walk` for a project instruction, `owner`
for a standalone instruction or a root command), `owners`, and
`"scoped": false` on an unscoped command, omitted when it is scoped. An entry
with no `admission` (a static child, a command of otto's) is always offered,
and so is one whose `owners` hold `null`: otto's seven project instructions
are `walk` rows with `owners: [null]`, and a standalone instruction
registered outside any project is an `owner` row with `[null]`.

A build records every project and every entry, whatever `-l`, `-I` and `-E`
the TAB that asked for it had, so one cache serves every selection; the
readers filter.

**Every reader refuses a value no reader can use, the same way.** The check
of each payload key (`otto.subcache.PAYLOAD_CHECKS`, read through
`key_readable`) is one table in the standard-library leaf, which the shim,
the Typer path, root help and the refresher all call. A reader that finds a
key its check refuses offers nothing from it and marks the record unreadable,
so the refresher rebuilds it; the refresher refuses to publish a build that
check would refuse, and records the failure instead.

## A record

A record (`<id>.json`, `otto.subcache.Record`) holds what a reader needs and
nothing more:

- its `payload`, exactly its sub-cache's keys;
- `built_at`, `build_seconds` and `ttl_seconds`: when its build ran, how long
  it took, and how long the payload is trusted;
- `checked_at`: when the refresher last found its inputs unchanged;
- `generation`, a token minted by the build that wrote the payload;
- `reason` and `reason_at`: why it was last found stale or failed, and when,
  and `history`, the last 20 of those (`REASON_HISTORY_LENGTH`), newest last;
- `retry`, set on a build made under contained bootstrap errors
  ([below](#the-tab-path)), and the `otto_version` and `schema` that wrote it.

**The inputs live beside it, in a sidecar** (`<id>.inputs.json`): the stat
triples the build observed, tagged with the record's `generation`. Only the
refresher's check and `otto cache info` read a sidecar. A TAB never stats a
record's inputs, so it never reads them either, and a record stays small
however many files it tracks: `registered` tracks a few hundred. A record
whose sidecar is missing, unreadable or another build's is checked as
"inputs unknown" and rebuilt.

**Writes are atomic and serialized per record.** A build writes its sidecar,
then its record (`otto.config.subcache_store`, the one writer of the pair),
each to a temporary file moved into place with `os.replace`
(`otto.config.completion_cache._atomic_write_json`, through
`otto.utils.atomic_write_bytes`), so a reader on any machine sees the
old record or the new one, never a mix, and a record never points at
inputs that are not written yet. Every write of one record (a build, a
check's `mark_checked`, a `record_failure`, a command's fill) takes that
record's publication lock (`<id>.publishing/`, the same directory lock as
the refresher's, [below](#the-refresher-lock-and-what-happens-when-a-refresher-dies)),
waits at most `PUBLISH_LOCK_WAIT_SECONDS` (1 s) for it, and re-reads the
record inside it. A metadata update applies only when the record on disk is
still the generation it read, so a check that lost a race to a new build
never restores an old payload; an older build never replaces a newer one;
and a writer that cannot get the lock in time drops its write, which the
next check or fill redoes. No reader takes a lock.

**Why stat-based rather than content-based.** Hashing contents costs an open
and a full read of every input, on every check. On a network filesystem
that is a round trip per file before the first byte arrives. A stat triple
is one call. The price is that an edit which keeps both the size and the
mtime cannot be detected, which is rare for source files edited by people.
The test tables make the same trade.

## The TAB path

A TAB is answered from the records its words need, whatever their age, and
never waits on a refresh. The shim (bash) and the Typer path (zsh, fish, and
a bash TAB the shim handed over) read them through one view,
`otto.subcache.NamesView`, which opens a record the first time a key it holds
is read, and once:

1. **Resolve the words** against the composed tree: `builtin` and
   `registered` for the walk, `labs_hosts` for a host id or a lab name,
   `host_views` once a host id is typed, `projects` only when something can
   be filtered or a test-name site needs the roots, `docker_decl`,
   `holders` or `docker_observed` at their own sites, and a project's
   `tests-<key>` table for its test names. Nothing else is opened, so a
   TAB's cost does not grow with sub-caches it does not read.
2. **A record that is present is served**, stale, expired or not. If it is
   due, the view notes it.
3. **A record that is absent or unreadable is built while the TAB waits,
   bounded.** See below.
4. **After the answer is written**, every record the view found due is
   queued for the refresher (`otto.subcache_refresh.queue`): the TAB claims
   the workspace's refresher lock and starts the refresher, or, when the lock
   is held, files the ids as requests for the refresher that holds it. It
   never waits for either. A record in its cooldown
   ([below](#failures-and-the-cooldown)) is not queued.

**The bounded first build.** A TAB that finds a record it needs missing
has the refresher build it, and waits:
`FIRST_BUILD_DEADLINE_SECONDS` (2 s, the host enumeration's own deadline)
for every fixed sub-cache, and `TABLE_FIRST_BUILD_DEADLINE_SECONDS` (17 s,
the old collect child's 15 s cap plus its 2 s grace; the refresher's
collection itself may run up to `BUILD_TIMEOUT_SECONDS`, 60 s) once its words reach a
test-name or `-m` site, the records that name the projects' roots included.
`OTTO_COMPLETION_BUILD_TIMEOUT` replaces both when it is set to a positive
number of seconds. The answer is computed in passes
(`otto.subcache.answer_with_builds`): a pass answers from what is present
and notes what is missing; when something was, the refresher builds it, and
the answer is computed again once a pass would accept the new records or
the deadline passes. The passes stop when nothing new is missing, and past
the deadline the TAB answers with what is there, possibly nothing; the build
goes on behind it and the next TAB is answered from it. This happens once
per sub-cache per workspace: commands fill `registered` and `projects`
first, but no command fills `builtin`, so the first TAB in a workspace
always waits for it.

**One TAB starts one refresher at most.** A cold TAB's single refresher is
handed every fixed sub-cache whose record is absent, not only what the
first pass found missing, so a later pass never needs a second process, and
a cold workspace costs one bootstrap. The TAB that claimed the lock starts
the refresher with one readiness pipe, the one descriptor it inherits: the
refresher writes each id it finishes there, and the TAB waits on the pipe
(`select`) until what it needs is reported, the refresher exits, or the
deadline passes. A TAB that finds a refresher of its installation already
running files its ids as requests and polls the records every 0.1 s
(`POLL_INTERVAL_SECONDS`) until it would accept them or its deadline passes.
If the lock comes free before that, the TAB takes it and starts the refresher
itself, unless the last holder has taken it back for the request first;
one that finds the lock held by another installation's refresher answers at
once with what is present, since that refresher never builds this
installation's records. The TAB no longer bootstraps in its own process, so a missing
record never costs it an unbounded bootstrap.

**A build made under contained bootstrap errors is served.** A broken init
module, or a `settings.toml` that does not parse, is contained by
{func}`~otto.bootstrap.bootstrap`; a build made then is written with `retry`
set, the errors as its reason, a TTL of five minutes as a backstop, and
inputs that also cover what failed (each failing init module's file when it
can be found, else its project's `libs` directories, and each `settings.toml`
that could not load). Fixing the file moves an input, and the next check
rebuilds. The record offers exactly what loaded, by the superset rule: the
broken module's names would not work if offered. The command run is where
the error is shown.

**A table from another interpreter or venv vouches for nothing.** A test
table records the interpreter, venv, installation and settings that wrote
it. A TAB compares those with its own (a stat of the settings file and the
site-packages directories, and no stat of a test file or pytest config); a
table another venv wrote counts as missing, and is built within the table
deadline rather than served.

**Root help is cache or load, never a degraded screen.** Help is not a TAB,
and a help screen missing the project's commands would mislead. Root help
(`otto`, `otto --help`, `otto -h`; `ROOT_HELP_ARGV` in `otto.cli.main`) reads
`registered` and `projects` (`HELP_SUBCACHES`) and checks the keys it lists
before it prints. With either missing or refused it runs the full bootstrap
and renders the screen live, then, once the screen is printed, hands the
records it could not answer from to the refresher (`_queue_help_fills`, through
`otto.subcache_refresh.queue`, the path a TAB's answer queues through) when
they are missing or a day old, behind the gate every command's fill uses
(`_due_fills`: one `stat` per record). It never builds or writes them
itself: that would cost the screen every command's import. The next help or
TAB finds them built. A warm root help bootstraps nothing; it queues the
due records it served. A command's own help screen (`otto run --help`)
fills and queues nothing.

### The check window

Each sub-cache has a check window: 60 seconds (`CHECK_WINDOW_SECONDS`), and 10
minutes for a test table (`TABLE_CHECK_WINDOW_SECONDS`), whose check stats
every tracked test file (maintainer ruling, 2026-09-28). Inside its window,
a TAB answers without queuing anything. Once it lapses, the next TAB that
reads the record queues it. The refresher's check stats the record's inputs
(`otto.subcache.moved_input`) and rebuilds the record only if one moved or
its TTL has passed; otherwise it marks the record checked, which opens a new
window.

So a change to a tracked file reaches TAB like this: the first TAB after
the window lapses answers from the old record and queues the check; the
check sees the change and rebuilds in the background; the TAB after the
rebuild is answered from the new record. That is at most about a minute,
plus one TAB, plus the rebuild's time, after the edit. A test table's is
ten minutes, plus one TAB, plus the collection.

`otto.subcache.due` decides due, from the record alone: past its TTL
(`expired`), past its window since its last check (`check window lapsed`),
or stamped in the future. A stamp ahead of the reader's clock by at most the
TTL counts as age 0, so a host whose clock runs behind serves another host's
fresh record for at most the skew, and only the host whose clock runs ahead
re-checks; neither starts a refresher on every TAB. A stamp ahead by more
than the TTL is due (`stamped in the future`).

## The refresher

The refresher is the one background process that checks and builds
sub-caches (`otto.config.refresher.refresher_main`). It is the venv's `otto`,
started by a TAB in a session of its own, in the workspace home, with
`/dev/null` for every stream and no inherited descriptor but the readiness
pipe; `_OTTO_REFRESH` in its environment makes `entry()` run it. It lowers
its own priority (`nice 10`), so it does not compete with the user's
foreground work.

- **It drains, then exits.** It checks and builds the ids it was started
  for, then every request of its own schema, records with none on disk
  first, and reads the requests again before it stops. It releases the lock
  only when none is left; one filed after that is picked up by the next TAB
  that finds the record still due.
- **It bootstraps at most once**, and only when a sub-cache that needs the
  projects is built: every fixed one but `builtin`, and every test table
  (`bootstrap_built`). Its observation begins when the refresher starts,
  before any check or build can run discovery (which is read once per run):
  the inputs it knows before the bootstrap (the stored inputs, the settings
  files, the lab key paths) get their stat before the bootstrap begins, the
  files init loaded get theirs after it, and any of them whose mtime is not
  before the refresher's start is stored as unknown, so the next check
  rebuilds. A request for a sub-cache whose inputs moved after
  this refresher's bootstrap began is deferred: when only deferred ids are
  left, it releases the lock and starts a successor, which bootstraps after
  the move.
- **One build is bounded.** Each id's check and build runs under
  `BUILD_TIMEOUT_SECONDS` (60 s). A timeout during the bootstrap ends every
  bootstrap-built id of that refresher, each recorded failed; `builtin` goes
  on.
- **What it did** goes in `refresher.json` in the installation's directory: its pid,
  host, start and finish, each id's outcome (`fresh`, `rebuilt`, `skipped`,
  `deferred`, or `failed:` and why) and any error that ended it. That is the
  only place a background process can report: it has no terminal.

### Failures and the cooldown

A build that fails (an exception, a timeout, a build a reader would refuse,
a test collection whose every file failed to import) keeps the old record,
which goes on answering, records the failure in it as its reason, and
writes `<id>.failed` with the reason and the time. For `COOLDOWN_SECONDS`
(60 s) after that, no TAB queues the sub-cache again and no command fills
it, so a broken input does not start a refresher on every TAB. After the
cooldown the next TAB that reads the record queues it again. `otto cache
info` shows the failure on the sub-cache's line.

(completion-refresher-lock)=
### The refresher lock, and what happens when a refresher dies

At most one refresher runs per workspace, whatever the schema: a user who
presses TAB many times while waiting must not start a process per key press
(maintainer ruling, 2026-12-16). Bash runs each TAB to completion before the
next, so a burst is a fast sequence of processes, and each must see the
first one's claim.

**The lock** is a directory, `completion/refresh.lock/`, made by `mkdir`,
which is atomic on every NFS version. It holds an `owner` file: the host,
the pid, a fresh random `generation` per holder, a `beat` counter the holder
bumps before each build, and the holder's schema. Only the TAB whose `mkdir`
made it starts a child: it names the child as the holder (`hand_to`) before
it exits, and the child confirms the generation as its first act. A TAB
that finds the lock held starts nothing and files requests. No lock daemon
is involved, and nothing for one to wedge.

**A lock a refresher left behind is recovered without anyone's help.** A
refresher killed mid-build (`SIGKILL`, the out-of-memory killer, a laptop
lid) leaves its lock, and possibly a temporary file; the old record stays
readable, and no temporary file is ever read as a record. The next TAB that
has something due judges the lock:

- **Its owner is on this host and its pid is gone:** stale at once, taken
  over by that TAB, and the work is redone.
- **Its owner is on another host, or is alive but hung:** stale once its
  `(generation, beat)` has stayed unchanged for `LOCK_STALE_SECONDS`
  (120 s), twice the longest one build may take. The time is the observer's
  own: each host records when it first saw each owner in its
  `observed-<host>.json`, and no time another host wrote is compared with
  the local clock, so a host whose clock is skewed neither steals a live
  lock nor keeps a dead one. A pid on another host is never judged locally.
- **A takeover is serialized by generation:** a contender must first make
  `refresh.lock.takeover-<generation>`, so of two hosts that both judged the
  same lock stale exactly one replaces it. A holder checks its generation
  before every publish and before it releases, so one wrongly taken over
  publishes nothing more and costs at most one build's overlap.

**A held lock never holds a TAB past its deadline.** A TAB whose records are present answers
whatever the lock's state; it only files requests. A TAB with a record
missing waits on a held lock no longer than its first-build deadline (2 s,
or 17 s for a test table), then answers with what is there. So a lock left
by a dead refresher costs, at worst, completion answering from the records
it has for up to two minutes, and `otto cache info`'s `refresher:` line
shows who holds it and when it last beat. `otto cache clear` takes the lock
while it removes (taking over one judged stale) and leaves one it cannot take,
the running refresher's, with its requests; the refresher tolerates its
records going under it, publishing into a directory it recreates.

Each record's publication lock (`<id>.publishing/`) is the same primitive,
judged stale after `PUBLISH_LOCK_STALE_SECONDS` (10 s) observed unchanged.

## Commands fill what they already computed

A command writes a sub-cache only when it already holds that sub-cache's
complete data as a by-product of its work, and only when the record is
missing or a day old. Every command but a help screen and a TAB bootstraps,
which runs every init module and discovers every project, so it holds
`registered` and `projects` (`BOOTSTRAP_FILLS` in `otto.cli.main`). Right
after the bootstrap it stats each of the two records, one `stat` each and
nothing read (`otto.config.completion_cache.fill_due`), and writes one that is
absent or whose file is at least 24 hours old, through the refresher's own
builder and publish. A record the refresher checked within the day is left
alone. A command that loaded one lab does not hold every lab's hosts, so it
writes no `labs_hosts`. `otto test` runs and listings write the test tables
they collected ([below](#the-test-names-cache)), `otto tunnel list` and
`remove` write `tunnels`, and the docker verbs that ask a daemon write
`docker_observed`. A failed fill is recorded as a failure and starts the
cooldown, so the next command does not repeat it.

## What the registered names track

`registered` holds what the init modules registered, so its inputs are
every file they actually loaded, not a guess per `init` name. After the
bootstrap the builder records every module in `sys.modules` whose file lies
outside the interpreter's standard library and outside its site-packages
directories (`otto.config.collected_tests.loaded_module_files`): a project
root, its `libs`, `PYTHONPATH` directories, and editable installs of
plugins. An edit to a module an init module imports from outside its own
package reaches TAB after one check (#2160). Beside those files it records:

- the directory of every loaded package and each project's `libs`
  directories, whose mtime moves when a file in them is added, removed or
  renamed, so a module that appears there is seen at the next check;
- the site-packages directories, whose mtime moves on any install, upgrade
  or removal, for plugins installed there;
- every `settings.toml` and `.otto/`, each declared list's file and what a
  `.jsonnet` list's render may read.

A new module matters only once a loaded file imports it, and editing that
file moves an input. The refresher stats this list at each check; a TAB
never does, so a longer list costs no keystroke.
`test_a_warm_tab_does_not_scale_with_the_init_file_count` pins that.

`builtin`'s inputs follow the same rule for otto itself: in an editable
install, otto's own loaded module files, so a change to otto in a
development checkout reaches TAB after one check; otherwise the installed
distribution's metadata file, which every install rewrites. The check also
compares the otto version that wrote the record with its own.

## The lab key paths

The lab key paths are the files each lab source reads, then every directory
their enumeration entered. Only the builder computes them: it runs after
init, prepares each project's sources and asks each for the files it reads
({doc}`../../extend/lab-source-backends`, "Files and the completion cache"),
and records their stat triples as `labs_hosts`' inputs. The check re-stats
the stored paths and never prepares a source or expands a glob, so a new
file matching a glob is seen through its directory's mtime. A source whose
backend is not registered, or that is not file-backed, contributes no path,
and puts `labs_hosts` on the live TTL.

The inputs also hold every file a `.jsonnet` declared list's render may
read: the project's `.otto/lib` and each `[declared]` import path, with every
directory and file under them, and otto's packaged `otto.libsonnet`. The
list's own directory is not walked, so what otto writes under `.otto/` (the
coverage store, for one) never makes the record stale.

Within one process, each project's host enumeration is memoized
(`_SUMMARY_MEMO`), so the builders of one refresher share it. Its key
includes the user settings file's identity: a referenced user lab source
takes its paths from that file, so after an edit there (as `otto init`
makes) the next enumeration reads the new paths.

### A host source that misses its deadline

Each project's host enumeration is bounded by `OTTO_COMPLETION_HOST_TIMEOUT`
({doc}`../../extend/lab-source-backends` gives its default and when to raise
it). A source past it contributes no hosts, and its `host_drops` entry
carries `"timed_out": true`. Such a source may only be slow, as on a cold
start, so `hosts` is an incomplete answer. Stored for a day, it would miss
the slow source's hosts for that day, so `labs_hosts` is written with the
live TTL instead:

- every TAB is still answered from the record;
- the host list may be incomplete for at most five minutes;
- the refresher asks the source again behind the first TAB after that, so a
  source that stays slow costs no TAB anything.

(completion-lab-hosts)=
## Which hosts a lab offers

`--lab X` composes the sources of every active project into one lab, so a lab's
hosts are decided across projects. Completion decides them from host summaries,
and the rule it keeps is:

> Completion may offer a lab or a host that `--lab` then refuses. It must not
> leave a host out of a lab that `--lab` loads it in.

Dispatch is the only judge; completion is a hint that errs towards offering.
So an unavailable lab, a lab whose scoped source failed, a lab pair whose merge
dispatch refuses and a lab a backend's own summaries mis-state are still
offered, and `--lab` answers with its reason.

One process-wide view of the summaries (`_process_host_summaries`) holds the
rule for the three by-lab readers: the `hosts_by_lab` buckets, the live
`collect_host_ids` lab filter and the docker default parent per lab. It makes
one summary per host id. Its labs and lab patterns are the union of every
project's summary of that id, and every pattern is then resolved against the
lab names every project declares (the same function the composite's summary
merge calls), so a pattern reaches a lab only another project declares. A host
with no lab stays in the unscoped answer only.

Inside one JSON source, two records that compose one id but are different
machines (two addresses, or two inventories) are still recorded as a drop
naming both. Both records' labs now reach the one summary, so the id is offered
under each.

Three things are not part of that promise about host ids:

- **A summary's other fields for an id that names two machines** (`ip`,
  `docker_capable`, `docker_priority`, `os_type`, `logins`) are one record's,
  whichever each reader already took. They feed suggestions only: the `/24`
  neighbour narrowing of `otto tunnel`, the default docker parent and its
  container ids, and `--user`. For such an id a suggestion can be narrower or
  wider than what dispatch uses.
- **A lab's container ids follow the parents a run may place them on.** A
  declared container id sits under the lab's default docker parent and under
  each other docker-capable host of the lab that some project's `[project]`
  scope targets (`_placeholder_parents_by_lab`), since a TAB loads no lab and
  cannot tell which of them a scoped run picks. Each id is owned by the
  projects declaring it (`owners.hosts`), so a TAB offers it only while one of
  them takes part. A host that now joins a lab can tie with the parent that
  lab had, and a lab with no default parent and no host a project targets
  offers no container ids.
- **A names read that times out** leaves that project's labs, and other
  projects' hosts under them, out until the next rebuild. That is the
  deadline's own limit ([above](#a-host-source-that-misses-its-deadline)).

## Observed data: tunnels and Docker

Two sub-caches hold what otto observed rather than what a file declares. No
refresher builds them, no TAB queues them, and an absent one answers nothing.
Each has writers of its own:

- **`tunnels`** holds the tunnel ids `otto tunnel` last discovered, for
  `otto tunnel remove <TAB>`. It is written by `otto tunnel list` and
  `otto tunnel remove` and expires after two minutes, because tunnels come
  and go without any file changing. Its payload stores its own lab key
  paths and their digest, which its reader re-stats, keyed by a narrow
  *tunnel-scope key* (`_tunnel_scope_key`): the settings, one
  `unknown:<label>` line per lab source whose backend is not registered (a
  reference to a user lab source is judged by the user entry it names), the
  user settings file's identity when any project references a user lab
  source (that source's options live there), and the inventory term, but no
  init modules, no pytest config and no test file. Tunnel ids are discovered
  from the workspace's lab and the live process and argument state, never
  from a test, so a wider key would cost a command that never reads a test
  file a stat per test file.
- **`docker_observed`** holds what each docker host's daemon last said, for
  the docker completers (container names and ids, image references). Its
  own `schema_version` (1) sits beside a `hosts` map; each host has up to
  two independently stamped sub-entries, `containers` (`names`, `ids`) and
  `images` (`refs`, `ids`), each with an `observed_at`. Containers expire
  after 15 minutes and images after 24 hours, because containers come and go
  and an image reference is still worth offering a day later; each list is
  capped at 200 entries so a TAB stays one small read. The writers are the
  verbs that ask a daemon, and each records one kind: `ps`, `compose ps`,
  `compose up` and `compose down` record containers (15 min); `image ls`
  (`images`), `image rm`, `image prune`, `build` and `compose build` record
  images (a day). Each replaces its host's sub-entry whole, and an answered
  but empty probe is recorded as empty, so the hint vanishes after a
  `compose down`; a probe that failed, was declined, or answered with no row
  otto could read records nothing. A TAB never writes or deletes: an expired
  sub-entry is simply absent from what it reads.

A docker TAB at `CONTAINER` or `--tag` reads one host's entry here: the host
`--parent` names, or without it the parent the verb itself would use — the
selected lab's entry in `docker_default_parent_by_lab` (the rule is under
{ref}`Which host <docker-which-host>`). Where the map has no entry the rule
refuses, and TAB offers nothing, as the verb would refuse. With several labs
selected (`-l east,west`), TAB offers names only when every selected lab
resolves to the same parent; one refusing lab, or two different parents, offers
nothing, so TAB never offers what the verb would reject. With no lab
selected, TAB answers the map's only distinct value: two labs that map to the
same host still answer it, two different hosts answer nothing.

That map is judged over the whole lab and every project, but a scoped run's
verb picks its default among the docker-capable hosts its projects target. When
the two differ, a TAB at `CONTAINER` or `--tag` reads the observed names of
a different host from the one the verb then uses, or none at all. This is a
known gap ([#1457](https://github.com/ludachrish3/otto-sh/issues/1457));
naming the host with `--parent` avoids it.

`image rm IMAGE` is the exception, because the verb runs on every
docker-capable host when `--parent` is not given. Its TAB offers the declared
images (`docker_images`), then the observed references. With `--parent`
those are that host's alone. Without it they are the union over the selected
labs' docker-capable hosts (the lab-scoped `docker_hosts`, in its order),
each daemon's references in its own order, each reference once. That costs one
`docker_observed` entry per docker host, read from the same record, and it
never consults `docker_default_parent_by_lab`, so a lab whose rule refuses
still gets references. The shim reads this from the `declared` and `fleet`
keys of the site's `observed` source.

That guarantee rests on one premise: a host id carries one `docker_priority`
across the labs a selection merges. A host that two lab sources rank
differently is ranked per lab in the cache but by the later source in the
session (`_summaries_by_lab` keeps the first summary; the merged lab keeps the
later component's object), so "every selected lab agrees" holds only when the
inventories agree on the host.

## The test-names cache

Each project's table (`otto.config.collected_tests`, with its own
`schema_version`, 6) is the payload of its `tests-<key>` record. It holds,
for each test file and conftest, what pytest collected there the last time
it read the file: its tests as `(classes, base name)` pairs,
parametrizations collapsed; the markers applied in it; the error that
stopped it collecting, if one did; and the file's stat from just before
pytest read it. Beside the file records it holds the stat of every directory
pytest entered under the test directories, every file a record's tests
depend on (below), the markers pytest registered, `generated_at`, and `env`.
`env` is what decides collection for the whole project: the pytest config
files at the project's root (`pyproject.toml`, `pytest.ini` and the others
pytest reads, each watched whether or not it exists), the project's
`.otto/settings.toml`, the stat of the site-packages directories pytest and
otto are installed in (its mtime moves when any package is installed or
removed), and the Python version, `sys.prefix` and the pytest and otto
versions. The pytest config files are also the inputs of the table's record
(its sidecar), so the refresher's check finds an edited, added or removed
one at the table's check window; a TAB compares only the rest, which says
whether the table is this venv's. The stored layout is in the
`otto.config.collected_tests` module docstring.

**Only pytest writes a table.** Every record in a table comes from one
collection path, `otto.suite.run._run_pytest_session`: it runs the pytest
session, merges what the session read into the stored table
(`updated_table`) and writes the table when that changed it
(`collected_tests.write_tables`, the one writer). The one write without a
session is a refresh that found only deleted files, which drops their
records. otto never reads a test file itself. A table whose every test file
failed to import (a library not on the path, a syntax error) is not written:
the previous table goes on answering, and the refresher's build records the
first error as its failure (`unpublishable`). A project with no tests and no
error is written: that empty answer is true.

**The table validates itself.** A table needs no digest. `classify`
(`otto.config.collected_tests`) checks it with one `stat` per file,
directory and dependency it stores, plus the few `env` paths, and never
lists a directory:

- a file whose stat matches its record is fresh, one whose stat moved is
  changed, and one that is gone is deleted;
- a directory whose stat moved has gained or lost an entry, so the next
  collection enters it whole, and pytest, not otto, decides which of its
  files are tests (`python_files`, `collect_ignore`, `norecursedirs` and
  every plugin hook apply as in any run);
- a conftest that changed, appeared or went away makes every file under
  its directory changed;
- a record whose dependency moved is changed;
- a table that is missing, whose `env` differs, or whose whole tree was
  last collected more than a day ago (`CACHE_TTL_SECONDS`, against
  `generated_at`) is **cold**. It vouches for nothing, and only a
  collection of the whole tree brings it back.

A collection of only some files keeps `generated_at` as it was. So a
collection of the whole tree happens at least once a day whatever else
happens, and it is the safety net for what no stat can see.

**Dependencies.** A test file can gain or lose tests when another file
changes: a base class in another test module or a library, an imported
test function, what a star-import brings in, a module imported whole whose
flag decides whether a test exists. Each record names those files, as its
pytest session imported them ({doc}`execution`, "Handing off to pytest",
has how the session finds them), and the table stores each one's stat
once. Tracked: the project's own files, its libs, an editable install's
source, any directory on `PYTHONPATH`, and a sourceless library through its
`.pyc`. Not tracked file by file: installed packages under `site-packages`
or `dist-packages`, and the standard library, since `env` already covers
both. A dependency that a collection
sees for the first time is stored with no stat, because its stat from
before that read is not known. The test files that use it stay changed
until the next collection reads them and stamps it: one extra collection
of those files, at the next run or check, while their names stay right.
What the tables still can't see, and what a user does about it, has one
home: {doc}`../../cli/test/selection`, "What the cache can't follow".

**The refresher refreshes the tables.** A table is a sub-cache like any
other: its check (`collected_tests.classify` over the current `env`, after a
stat of its pytest configs) runs in the refresher when its 10-minute window
lapses, and a cold or changed table is brought up to date with
`otto.suite.run._refresh_tables`: a cold table is seeded by one whole-tree
`--collect-only` session, and a warm one collects only what is not fresh.
The refresher bootstraps first, so the collection imports the project's
`libs` as a run's would. A run, a listing and a dry run need no separate
seed: on a cold table their own session covers the whole tree, and the
table is written from what it collected; every write of a table also counts
as its check, since its writer classified the whole table first.
`--list-markers` seeds a cold table only.

A run never depends on the refresher. It classifies every table before it
decides anything, and collects what moved in its own session, whatever the
refresher has or hasn't done yet.

### The live collect child, with the cache off

There are no tables to read with the cache off, so every test-name or `-m`
TAB on the full path starts a collect child with
`_OTTO_DUMP_TEST_NAMES=live` (`DUMP_TESTS_LIVE`) and waits for it, under a
15-second cap (`COLLECT_TIMEOUT_SECONDS`) and a 2-second grace before it is
killed. That child (`live_collect_main`) collects the whole tree of each
project the run keeps (the roots arrive in `COLLECT_ROOTS_ENV_VAR`; with none
kept, no child starts), stores nothing and takes no lock, and prints one JSON
object, `{"names": [...], "markers": [...]}`, which is the answer, through
{func}`~otto.utils.answer_channel`. It starts in a scratch directory removed
afterwards. A project it could not collect offers nothing and the others
offer theirs. A child that dies (its deadline, an exception, a spawn
failure, output that is not that object) offers nothing at all, and since
nothing is written there is no cooldown either. The shim never answers such
a TAB: with the cache off it hands over.

### Bytecode stays out of the test directories

Every pytest session otto starts, the refresher's included, writes the
bytecode of what it imports under the workspace home's `pycache/`
directory, not into a `__pycache__` beside the source; a user's
`PYTHONPYCACHEPREFIX` is used instead when it is set. A collection turns
pytest's cache plugin off (`-p no:cacheprovider`), and a run keeps pytest's
cache in the home's `pytest-cache/`. So a session adds no entry to a test
directory, and a directory's stat moves only when a file in it is added,
removed or renamed. Otherwise a `__pycache__` or a `.pytest_cache`
appearing in a test directory would move a stored stat and cost one more
collection (issue #456). This covers otto's pytest sessions only. The projects'
init modules, which otto imports at startup outside any session, still
compile beside themselves unless `PYTHONPYCACHEPREFIX` is set
({doc}`../startup-performance`).

## Who reads, who writes

Only completion, root help and `otto cache info` read the sub-caches. Only
the refresher checks them. The refresher builds them, and ordinary commands
fill the two their bootstrap computed. Checking validity costs a stat per
tracked path, and it is paid in the background, never on a keystroke.

```{graphviz}
digraph cache_paths {
    rankdir=LR;
    node [shape=box];

    tab [label="TAB\n(shim, or Typer path)"];
    help [label="otto --help (root)"];
    records [label="records\n<id>.json"];
    queue [label="after the answer:\nqueue what is due"];
    wait [label="record missing:\nwait, bounded\n(2 s; 17 s for tables)"];
    refresher [label="refresher\n(one per workspace,\ndetached, nice 10)"];
    inputs [label="inputs sidecars\n<id>.inputs.json"];
    command [label="any other command"];
    fill [label="fill registered,\nprojects when missing\nor a day old"];
    run [label="otto test run,\nlisting, dry run"];

    tab -> records [label=" read, any age"];
    help -> records [label=" read, or load live"];
    tab -> queue;
    tab -> wait;
    queue -> refresher [label=" claim lock\n or file request"];
    wait -> refresher;
    refresher -> inputs [label=" stat at\n each window"];
    refresher -> records [label=" check, build,\n publish"];
    command -> fill -> records;
    run -> records [label=" write\n tables"];
}
```

| Invocation | Reads | Writes or starts |
| --- | --- | --- |
| `otto --version` | nothing | nothing |
| bash TAB the shim answers | the records its words need; at a test-name or `-m` site the table of each project the run keeps (every project when nothing can drop one), its `env` compared, no stat of anything it tracks | nothing; queues what it found due after the answer, and has the refresher build what it found missing, waiting at most its deadline |
| bash TAB the shim hands over, or a zsh or fish TAB | the same records, through the same view (a handed-over TAB is given the view the shim read, so no record is read twice) | as the shim's; the completer behind a `live` site may do its own live work |
| any TAB with the cache off | nothing | nothing; the full CLI bootstraps and answers live, and a test-name or `-m` site waits for the live collect child |
| root `otto --help` | `registered` and `projects` | queues what it found due; with either missing it bootstraps, renders the screen live and queues the refresher for what is missing or a day old |
| any other command | a `stat` of `registered.json` and `projects.json` after its bootstrap | writes either when it is missing or a day old |
| an `otto test` run | each project's table | classifies every table before any session, and writes each table from its own sessions |
| `otto test --list-tests`, `otto -n test` | each project's table | collect as a run would, with `--collect-only`, and write each table from those sessions |
| `otto test --list-markers` | each project's table | seeds a cold table with one whole-tree collection (`_refresh_tables`) and reads a warm one as it is |
| `otto tunnel list`/`remove` | `tunnels` | writes `tunnels` |
| a docker verb that asks a daemon (`ps`, `images`, `image ls`/`rm`/`prune`, `build`, `compose ps`/`build`/`up`/`down`) | nothing | writes the host's `docker_observed` sub-entries |
| a docker TAB (`CONTAINER`, `--tag`, `image rm IMAGE`) | `labs_hosts` for the default parent or the lab's docker hosts, `docker_decl` for the declared images, `docker_observed` | reads only; never contacts a host |
| the refresher | the records it was asked for and their sidecars | checks each, rebuilds what is due, writes `refresher.json` |
| `otto cache info` | every record, sidecar and failure file; the lock's owner | nothing; it runs no check of its own |
| `otto cache clear` / `prune` | the installations' directories | removes them, leaving a running refresher's lock and requests |

(completion-cache-limits)=
## What it can miss, and for how long

A TAB answers from what was last built and is never held up by a check, so
some changes reach it late. These are the known delays, each bounded:

- **An edit to a tracked file** reaches TAB once a minute has passed since
  the record's last check (not since the edit), plus one TAB, plus the
  rebuild's time ([The check window](#the-check-window)); for a test added,
  edited or deleted, ten minutes, plus one TAB, plus the collection. An `otto test` run or listing brings the tables up to
  date at once.
- **An edit to `pytest.ini`, `pyproject.toml` or another pytest config file**
  that changes what pytest collects reaches TAB within about ten minutes:
  those files are a table's inputs, checked on the table's window, not by
  the TAB.
- **A module that becomes importable from a `PYTHONPATH` directory** that is
  neither a project's `libs` nor holds a package init already loaded is not
  tracked: such directories (the working directory, a project root) change
  on unrelated writes and would rebuild `registered` constantly. Init code
  that imports it optionally (`try: import x`) shows its effect after the
  24-hour TTL, or at once after `otto cache clear`.
- **On a shared NFS home whose server clock is behind** the client's, an
  edit made to an init file while the refresher bootstraps can carry an
  mtime from before the bootstrap began. The build then records the edited
  file's stat with what the bootstrap loaded before the edit, and the change
  is missed until the 24-hour TTL, or `otto cache clear`.
- **A cold TAB on a fresh workspace can answer empty.** A TAB that does not
  read test tables waits at most about 2 seconds for its first build; a
  cold `otto host <TAB>` took 1.81 s unloaded on the development VM. Under
  load, or with init modules that take longer than that to import, the
  first TAB can answer nothing; the build finishes behind it, and the next
  TAB answers. A TAB that reads test names waits up to 17 seconds.
- **A project whose every test file fails to import, and that has no earlier
  table**, makes a cold `otto test <TAB>` wait the whole 17 seconds and
  answer nothing, once per 60-second cooldown; `otto cache info` shows the
  failure on the table's line. Fixing the import, or an `otto test` run that
  collects, ends it.
- **A host source that misses its deadline** leaves its hosts out for at
  most five minutes ([above](#a-host-source-that-misses-its-deadline)).
- **A refresher that died holding the lock** delays rebuilds until the next
  TAB on its own host, which sees its pid gone. From another host it delays
  them for two minutes counted from when that host first sees the lock
  unchanged: each host starts counting at its own first look, never from the
  death. A contender that died while taking the lock over leaves its
  takeover marker, which is judged the same way, so that case can add one
  more two minutes. A TAB with its records present still answers at once; one that
  needs a record not built yet waits its first-build deadline (2 s, or 17 s
  for test names) and answers without it
  ([The refresher lock](#the-refresher-lock-and-what-happens-when-a-refresher-dies)).
- **Two machines with the same otto at the same path** (an identical
  `/opt/otto-venv` on each, one `$OTTO_HOME`) share one records directory:
  `otto.home_root.store_name` holds no host name (maintainer, 2026-12-18).
  Their records track the site-packages directories at that path, whose
  stats differ from one machine to the other, so each machine rebuilds
  `registered`, `host_views`, `labs_hosts` and the test tables after the
  other has, at each check, and a test-name TAB after the other's build
  waits up to 17 seconds while the tree is collected again. Install otto at
  a different path on each, or give each its own `$OTTO_HOME`.
- **Two PID namespaces with one host name** (a container that shares the
  host's name and `$OTTO_HOME`) each judge the other's refresher by a pid
  they cannot see, so each takes the other's lock at once and both build.
  Records stay whole, since each write is atomic and serialized per record;
  the cost is the duplicated work. Give the container its own host name or
  its own `$OTTO_HOME`.
- **An edit that keeps a file's size and mtime** is not seen until the TTL;
  [Why stat-based](#a-record) says why that trade is made.

How stat-based checking behaves when several machines share one
`$OTTO_HOME` is covered in {doc}`../startup-performance` ("Shared-home
safety").

## What it costs, and the guards that hold it

Measured on the import budget's generated project with CPython 3.10 when
the sub-caches landed (#2171):

- **A TAB inside its window** costs about 370 file operations, almost all of
  them Python's own start; 5 of them are under the workspace, and it reads
  about 54 KB of records. A host-verb TAB reads about 103 KB, the
  `host_views` record included. It stats nothing a record tracks.
- **A TAB that finds a record due** costs about 38 file operations more: the
  claim of the lock and the start of the refresher, after the answer. The
  refresher's check runs behind it (about 2,000 operations, in its own
  process).
- **A TAB that finds a record missing** costs about 425 to 450 file
  operations and the wait; the refresher's build behind it costs about 3,800
  operations for the fixed sub-caches and about 6,400 when it collects a test
  table.
- **Root help** costs a read of `registered` and `projects`.
- **Any other command** costs one `stat` of each of the two records it may
  fill, and nothing more while they are less than a day old.
- **Checking a project's table** costs one stat per file, directory and
  dependency it tracks. `otto test`'s runs, listings and dry run pay it,
  and so does the refresher; a TAB never does.
- **A collection** costs pytest's own start plus roughly a hundred file
  operations per test file it imports. A run's session imports every test
  file of its project: the tables are a hint, so they cannot narrow it
  ({doc}`execution`, #592). Only the refresher's refresh is narrowed, to
  the files that changed.

The import-budget guard (`scripts/import_budget.py`, run by `make profile`)
measures each TAB kind in each state its records can be in (window, due,
missing; {doc}`completion`, "What a TAB costs, and how it is measured"), and
gates the TAB's own count, its `cache_read_bytes` and its `cache_io_calls`;
the refresher is counted apart and printed beside it. These pins hold the
shape, whatever the ceilings are:

- The scaling pins measure the same command at 50 test files in 5
  directories and at 200 in 20, and allow at most five more `workspace`
  file operations and at most fifteen more in the whole-process `file_ops`,
  which also carries the import system's run-to-run wobble:
  `test_help_io_does_not_scale_with_corpus_size`,
  `test_completion_io_does_not_scale_with_corpus_size`,
  `test_completion_handover_io_does_not_scale_with_corpus_size`,
  `test_dispatch_io_does_not_scale_with_corpus_size`,
  `test_a_test_name_tab_does_not_scale_with_corpus_size`,
  `test_host_tab_does_not_scale_with_corpus_size`,
  `test_remote_hit_does_not_scale_with_corpus_size`,
  `test_remote_reserved_hit_does_not_scale_with_corpus_size`, and
  `test_cold_rebuild_does_not_scale_with_corpus_size` (a cold TAB and the
  refresher behind it, their `workspace` counts together).
- `test_a_warm_tab_does_not_scale_with_the_init_file_count` holds a window
  TAB's count when init loads 5 files and when it loads 50.
- `test_a_tab_reads_only_the_sub_caches_its_words_need` holds
  `otto run <TAB>`'s bytes read when an unrelated record grows by a
  megabyte.
- The `test_project` surface gates a repeated `otto test TestTop0`: its seed
  is the same command, so the measured run finds a current table, and its
  session imports the whole generated tree, as every run does.

The counters are described in {doc}`../startup-performance` ("What holds
these numbers in place").

## Deliberate non-goals

- **A TAB that waits for a fresh answer.** The TAB that triggers a check is
  answered from the record as it was; the next one gets the result. A TAB
  waits only for a record that does not exist yet, and then only up to its
  deadline.
- **Content hashing, file watchers or a lock daemon.** Stats are one call
  each and agree across machines on NFS; `mkdir` is the one atomic step the
  lock needs. SQLite was considered and dropped: its locking is unreliable
  on NFS, and importing it adds to every TAB's start.
- **Carrying data over from an older schema.** A schema change starts with
  no records; every sub-cache fills the same lazy way. The one-time cost is
  a cold build per sub-cache and a cold collection per project.
- **Root help and the test-names cache.** `otto --help` never reads or
  writes a test table: a help screen has no test names on it. The next
  test-name TAB, run or listing seeds a cold table.

## Where the code lives

- `otto.home_root` — where the records live (`SCHEMA`, `schema_dir`,
  `record_path`), the daily TTL, and the switch-off sentinel the TAB reads.
- `otto.subcache` — the sub-caches' registry (`SPECS`), the record format,
  `due`, `moved_input`, the payload checks (`PAYLOAD_CHECKS`), the reader
  (`NamesView`, `open_view`) and the bounded passes (`answer_with_builds`).
  Standard library only: the shim reads it on every TAB.
- `otto.subcache_refresh` — the lock (`DirLock`), requests, the cooldown,
  the spawn, `queue` and `await_build`. Standard library only.
- `otto.atomic_file` — the write-then-rename the leaves use, a mirror of
  `otto.utils.atomic_write_bytes` pinned by a test.
- `otto.config.refresher` — `refresher_main`, the drain, `check_and_build`,
  `BuildContext` and the bootstrap rules (`bootstrap_built`).
- `otto.config.subcache_builders` — one builder per sub-cache and its
  inputs (`BUILDERS`, `registered_input_paths`, `build_table_by_id`).
- `otto.config.subcache_store` — the writers: `write_record`, `publish_built`,
  `mark_checked`, `record_failure`, `fill_if_due`.
- `otto.config.completion_cache` — the payload collectors, `subcache_dir`,
  `fill_due`, the inventory decision and the live collect child.
- `otto.config.cache_sections` — the lab key paths, the declared lists'
  paths, and `CliCollectors`, the CLI's walks handed to the builders.
- `otto.cli.registry` — the collectors that walk the CLI's own command tree
  (`collect_current_commands`, `collect_cli_commands`,
  `collect_option_candidates`), which `otto.cli.main._completion_collectors`
  hands to the refresher as a `CliCollectors`.
- `otto.config.collected_tests` — the test tables: `classify`,
  `updated_table`, `write_tables`, `completion_view` and `live_collect_main`.
- `otto.suite.run` — `_run_pytest_session`, the one collection path that
  writes a table, the run's decision of which files to collect, and
  `_refresh_tables`, the refresh the refresher and `--list-markers` share.
- `otto.config.completion_tree` — the tree serializer (`serialize_tree`,
  `split_tree`).
- `otto.config.cache_maintenance` — the walk behind `otto cache clear` and
  `prune`.
- {mod}`otto.config.home` — the workspace key and home.
- {func}`otto.cli.main.entry` — the Typer path's reader, root help, the
  fills (`_fill_subcaches`) and the refresher's entry.
- `otto._shim` / `otto._shim_complete` — the bash TAB reader and the queue
  after its answer.
- {mod}`otto.cli.test` — the test-name and `-m` completers.
