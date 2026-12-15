# The completion cache

The completion cache is one JSON file per workspace. It holds what shell
completion and the root help screen need to know about your projects: command
and instruction names, `otto test`'s registered flags, host ids, the
serialised command tree the console-script shim answers a bash TAB from,
and, for each project, a table of the test names and markers pytest collected.
This page is the one place that explains what the file holds, how otto
decides whether it can trust it, who reads it, and who writes it. The shim
that answers from it is on {doc}`completion`, the user-facing commands that
inspect and delete it are on {doc}`../../cli/cache/index`, and what a user
sees of the test names is on {doc}`../../cli/test/selection`.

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

When a TAB does run user code (a cold cache, or the cache off), what that
code prints never reaches the shell. A completing `otto` sends its stdout to
`/dev/null` before it loads anything and writes its answer through a
descriptor saved beforehand ({func}`~otto.utils.answer_channel`), so a print
on import or at exit (an `atexit` handler) goes nowhere. The completers that
run during the TAB (a plugin's `autocompletion=` callback, the import of a
lazily loaded command module) run with their stdout discarded, and only the
words they return are written to that descriptor. The live collect child
below answers its parent the same way.

The other constraint is the filesystem. On a network filesystem every path
syscall costs a round trip to the server, so wall time is roughly the round
trip times the number of `open`, `stat` and directory-listing calls
({doc}`../startup-performance` has the cost model and the measurements). The
cache therefore has two jobs: answer without running user code, and decide
whether it is still valid by touching as few paths as possible.

## Where it lives and what it's keyed on

The file is `$OTTO_HOME/<workspace key>/install-<hash8>/completion_cache.json`,
with `OTTO_HOME` defaulting to `~/.otto`. The workspace key comes from the set of
project roots in `OTTOPATH` ({func}`otto.config.home.workspace_key`):
a short hash plus a readable slug. It does not depend on the directory otto
was run from, so one workspace has exactly one cache per install of otto.

The **install** is what tells one otto from another sharing the same home:
the directory the `otto` package is imported from, `sys.prefix` and the Python
version (`otto.home_root.install_identity`, which touches no
file). Its hash names the `install-<hash8>` directory
(`otto.home_root.install_dirname`; the writers and the shim call the same
function, so they always agree on the directory), so a virtual
environment per worktree, a copy installed with its own tool and another otto
version keep separate entries and never rewrite each
other's. The identity is also stored in the file (`"install"`) and compared
before anything in it is used, by every section reader
(`otto.config.completion_cache._is_current`) and by the shim
(`otto._shim_complete.servable_shim`, `another install's cache`): a file that
reached the directory from another install is a miss, never an answer. The
markers, the collect child's lock and cooldown and the remote-path sidecar sit
beside the file, so they are the install's own too. The test tables' `env`
takes its Python version and `sys.prefix` from the same identity.

The identity does not change when otto or Typer is upgraded, downgraded or
patched in place: the same directory, the same venv, the same Python. What
does is the **code** the command tree is built from, so the file records it
too (`"code"`, `otto.home_root.code_to_store`): the files of every module of
`otto` and `typer` (`otto.config.completion_cache.CODE_PACKAGES`) the writers ran, read
from package bindings after the tree was built (`loaded_code_files`), and a
sha256 over their paths and contents (`files_digest`). Typer vendors click
(`typer._click`), so its modules are the click the tree is built with; otto
never imports the `click` distribution. A module nothing imported built
nothing, so it is not recorded, and a later version that imports a new one
does so from a recorded module whose content changes. Content, never a stat
or a version: a reinstall of the same files keeps the digest, and a patch
that keeps every size and mtime moves it. A writer that keeps sections the
file holds records the union of their code and its own.

Reading that code on every TAB is what the cache exists to avoid, so a check
is remembered by the `code` marker beside the file (`completion_cache.code.ok`)
for `otto.home_root.CODE_CHECK_SECONDS` (ten minutes). Every reader asks one
function, `otto.home_root.code_is_current`: the section readers before
trusting a byte of the file (`_is_current`), the writer before keeping what
the file holds, and the shim in its `names` stat leg (`stale: the code it was
built from changed`). While the marker is younger than the window the record
is trusted and no file of the code is read; once it is older, the recorded
files are digested again, and the marker is stamped only when the digest
matches. A writer stamps it only when it read the code to make the record it
stores; a record it keeps as it was keeps the marker's window, so rebuilds
coming faster than the window never put the next check off. An upgrade in
place therefore stales every entry, project-free or not, at most ten minutes
after the last check, and costs no `stat` of the code on the TABs between.

An `OTTOPATH` that names no root is the **project-free workspace**: its key is
the empty set's (`<hash>-no-projects`), and it keeps an entry of its own,
otto's built-in commands, so a TAB with no project is answered by the shim too.
Roots that load no project (each failed to parse, or was refused as a
duplicate) keep none: their workspace's entry must describe their projects,
and an entry collected without them would not.
`otto.config.completion_cache.keeps_entries` is that one rule, for
every section reader and writer; the shim follows it by reading the empty
set's file only when `OTTOPATH` names no root.

A few terms recur below:

- A file's **stat triple** is `path|mtime_ns|size`, the answer to one `stat`
  call.
- A section's **key set** (its **key paths**) is the list of files and
  directories whose stat triples are hashed into that section's digest. An
  edit to any of them moves the digest, which makes the section stale.
- The **fast path** answers from the cache without running
  {func}`~otto.bootstrap.bootstrap`. The **full path** bootstraps and lets
  Typer answer, which is always right, only slower.
- The console-script shim **hands over** a TAB when it cannot answer it from
  the cache: it passes the TAB to the full path in the same process.
- A completion **site** is the value a TAB is completing: a test-name site
  is a TAB at `otto test`'s `NAMES` positional, and an `-m` site is a TAB
  inside the value of `-m`.
- A project's table in the **test-names cache** is what pytest last collected
  from each of its test files ([below](#the-test-names-cache)).

- **One file.** Every reader validates what it needs from a single `open`.
  That is the cheapest a cache on a network filesystem can be.
- **One schema stamp.** The top-level `"schema"` must equal
  `SCHEMA_VERSION` in `otto.config.completion_cache` (the shim keeps its own
  copy, pinned equal by a test). A file from any other schema is a miss, and
  the next write keeps only its reserved namespaces (below).
- **Atomic writes.** Every write goes to a temporary file beside the cache
  and is moved into place with `os.replace`. A reader on any machine sees the
  old file or the new one, never a mix. No reader takes a lock.

## The sections

The file stores a `"sections"` map. Each section has its own digest, its own
write time and its own taint flag, so a reader validates only the section it
needs:

```text
{"schema": N,
 "sections": {"names": {"fingerprint", "generated_at", "tainted", "payload",
                        "ttl_seconds", "lab_key_paths"},
              "shim":  {...}},
 "__collected_tests__": {...},
 "__dynamic_tunnels__": {...},
 "__docker_observed__": {...}}
```

The sections are registered in `otto.config.cache_sections.SECTIONS`. A
section is rebuilt from what bootstrap registered, so nothing in one comes
from a test file.

**`names`** holds everything whose source is bounded by the files that can
register something. Its payload keys are `instructions`, `option_candidates`,
`hosts`, `hosts_by_lab`, `host_drops`, `docker_hosts`, `docker_use_cases`,
`docker_images`, `docker_services_by_use_case`, `active_projects`, `term_backends`, `transfer_backends`, `usernames`, `commands`, `labs`,
`host_classes_by_id`, `projects`, `links`, `logins_by_host`,
`docker_default_parent_by_lab` (each lab to the parent the docker verbs default
to by the one rule, judged over the whole lab and every project; a lab the rule
refuses is absent), `inventory_names`, and the scope metadata: `project_scopes`,
`owners`, `offered_labs` and `builtin_markers` (below). The `NAMES_KEYS` table
in `otto.config.completion_cache` is the one list of them.

- `option_candidates` is every options class a command may offer, described
  at the rebuild so that a TAB imports none of them: `rows`, each class's
  flags as completion rows under its registry key, and `uses`, one per
  registration and per project-instruction body, each with its key, its
  project and its entries. A class that cannot be imported or described is
  left out, alone. Each leaf of the `shim` tree and of each host-class view
  (`host_classes`, the verbs `otto host <id>` offers for a host of that
  class) that a use covers carries `candidates`, the indexes of those uses, and `candidates_at`, the index in
  its `params` where their rows go: after the parameters the command's
  function declares and before what Typer appends (its completion options
  and the help option), the place `otto.config._typer.attached_position`
  decides for the live command too. The rebuild computes `candidates` with
  `otto.cli.invoke.covering_uses`: the live offer's own gate
  (`offer_gate`, which asks `leaf_accepts_options`) and then
  `otto.params.covering`, so the cache and a dispatch agree on which
  classes cover a command. Two readers union the candidates with the node's
  own parameters, a name or spelling already taken skipped, and insert the
  rows at that place: the shim (`otto._shim_complete`), at
  `candidates_at`, and the Typer fast path in `entry()`
  (`otto.cli.invoke.completion_candidates`, which rebuilds each row with
  `stub_param_from_row`), through the command's attached parameters. They union and never merge, so a collision that
  stops the live command cannot fail a TAB. The fast path rebuilds no value
  completer for a row; the shim answers a row's declared source as it
  answers any other site. The fast path reads the host-class views too:
  `entry()` reads the `shim` section in the same open as `names`, as an
  optional section (one that is not servable leaves the views out, and
  `names` is served alone), and for a host whose class this process has not
  registered (a project's, whose init module a warm TAB never runs)
  `otto host <id>` offers that class's view as its menu, and each verb the
  view holds resolves one of two ways. A verb the class inherits unchanged
  from a built-in class carries `inherits`, that class's name, which the
  writer decides by identity on the live classes
  (`otto.cli.expose.builtin_verb_provider`): it resolves through the
  built-in class, which every process registers, so it is that class's real
  command and completes its values as the command does. Every other verb, an
  override or one only the class has, is rebuilt from its rows
  (`otto.cli.expose.view_verb_command`, through `stub_param_from_row`): it
  parses as the class's own command and offers its covering flags, but,
  like every row the fast path rebuilds, it suggests no value (the shim
  does, from the row's source; #1504). A view verb without `inherits` is
  rebuilt from its rows. Nothing is imported either way. Like the entries
  and values below, the
  candidates follow the selection at TAB: the readers keep a use only when
  its `project` is one the run keeps: the in-process reader through
  `otto.params.covering`, the shim through `otto.pre_lab_scope.admitted` with
  `ADMIT_WALK`, the same rule.
- The scope metadata lets a TAB, which loads no lab, offer only what the
  run's projects contribute ({ref}`project-scope-help`). `project_scopes`
  holds one record per discovered project: its raw `name`, its `root`, its
  declared `lab_patterns` (`null` when it has no `[project]` table) and the
  raw names of its satisfied required dependencies (`requires`). `owners`
  maps each owned payload (`docker_use_cases`, `docker_images`,
  `docker_services_by_use_case`, one level deeper by use-case,
  `active_projects`, `inventory_names`, and `hosts` for the declared
  container ids) to each value's owning projects, `null` for a value no
  project owns. `otto.pre_lab_scope.OWNED_PAYLOAD_KEYS` is that list, and
  `PAYLOAD_OWNERS` holds each key's enumeration. Every key must be present: a
  cache whose `owners` lacks one is not installed, and the shim hands it
  over. `offered_labs` is what
  `-l <TAB>` offers, computed at the rebuild, while `labs` stays every lab,
  which `-l <TAB>` offers instead once `-I` names a project
  ({ref}`project-scope-help`). `builtin_markers` is otto's own markers, offered
  whichever projects take part. Each `instructions` and `commands` row, and
  each node of the `shim` tree, records who owns it: `admission` (`walk`
  for a project instruction, `owner` for a standalone instruction or a root
  command), `owners`, and `"scoped": false` on an unscoped command, omitted
  when it is scoped. An entry with no `admission` (a static child, a command
  of otto's) is always offered, and so is one whose `owners` hold `null`:
  otto's seven project instructions are `walk` rows with `owners: [null]`,
  and a standalone instruction registered outside any project is an `owner`
  row with `[null]`.
- The rebuild records every project and every entry, whatever `-l`, `-I` and
  `-E` the refreshing command had, so one cache serves every selection; the
  readers filter. The validators are `otto.pre_lab_scope`'s, which the shim
  reads through too. Malformed scope metadata is a miss: Python does not
  install the payload, and the shim hands over as stale.
- Its readers are {func}`otto.cli.main.entry`, which installs it for the
  completers and for the root help screen, the shim, which reads its values
  when a TAB completes one of them, and `otto cache info`, which reads
  `host_drops` (each entry names its `project`, the `where`, the `reason` and
  whether it is the enumeration's own deadline, `timed_out`)
  and the host lists.
- Its key set is small: each project's `.otto/settings.toml`, the files of its
  init modules and its lab key paths (below), plus every directory those were
  found in. Test files and pytest configs are not in it: a test file cannot
  register anything, and nothing in this payload reads one.
- The declared products and dev-tool lists key it too, because a
  `docker_compose` product's hosts are in the payload. Every read stats the
  file each list is read from (a `[declared]` path when one is set), so
  editing or deleting it makes the entry stale. A reader has just discovered
  its projects, and discovery lists each project's `.otto/` once to find the
  default list files: a new default file becomes a list's source, which joins
  the key set, and a competing one refuses the project, which leaves it. So
  the digest needs no stat of `.otto/` to see a list file appear. The shim
  never discovers, so it stats `.otto/` instead (below). What a `.jsonnet`
  list's render may import is in the stored key paths (below).
- No file of otto or Typer is in it, in any workspace: the code that builds
  the command tree is recorded by content for every entry of the file at once
  (the code, above). In the project-free workspace the key set is therefore
  empty: the payload holds otto's own commands and nothing else, and only a
  change to the code, the user settings or the inventory stales it. An otto
  with no module file on disk (imported from a zip archive,
  `otto.home_root.code_on_disk`) has no code to digest, so it keeps no
  project-free entry (`keeps_entries`) and every such TAB takes the full path.

**`shim`** holds what the console-script shim needs to answer a TAB without
importing otto's CLI: the serialised command `tree`, the stat triples of the
`names` key set plus two keys only the shim needs (`keys`), an `inventory`
block, and `tables`, the project roots whose tables a test-name or `-m` TAB
reads. The two shim-only keys are each project's `.otto/`, whose mtime moves
when a list file appears or goes (the shim never discovers), and the user
settings file, which the shim cannot read. Its only reader is
`otto._shim_complete`. {doc}`completion` describes each field from the shim's
side. Its digest has no key set of its own: it describes the same
registrations as `names`, so it is stale exactly when `names` is, and its
digest is composed from `names`'s (below).

**Test names have no section.** A section is rebuilt by a process that has
just bootstrapped, which imports no test file, and its digest covers a
fixed key set. Test names come only from pytest, and a key set that covered
them would be the whole test tree, which every `names` reader would then
pay for. They live in each project's table instead
([The test-names cache](#the-test-names-cache)), which validates itself.

## Freshness

This is how a section is validated; a project's table has rules of its own
([below](#the-test-names-cache)). A section is served only when all of these
hold:

- it is not tainted;
- its `generated_at` is within its stored `ttl_seconds`;
- its stored `fingerprint` equals a digest computed now over its static key
  paths and its stored `lab_key_paths`.

An entry without a usable `ttl_seconds` or `lab_key_paths` is a miss.

**The lab key paths** are the files each lab source reads, then every
directory their enumeration entered. Only the writer computes them: it runs
after init, prepares each project's sources and asks each for the files it
reads ({doc}`../../extend/lab-source-backends`, "Files and the
completion cache"), then stores the list with the entry. A reader re-stats
the stored paths and never prepares a source or expands a glob, so a new
file matching a glob is seen through its directory's mtime. A source whose
backend is not registered, or that is not file-backed, contributes no path;
its TTL class covers it.

The stored list also holds every file a `.jsonnet` declared list's render may
read: the project's `.otto/lib` and each `[declared]` import path, with every
directory and file under them, and otto's packaged `otto.libsonnet`. The
list's own directory is not walked, so what otto writes under `.otto/` (the
coverage store, for one) never makes the entry stale. Walking those
directories is the writer's job alone. A reader re-stats the stored paths, so
editing an imported file, or adding a file under an import directory, makes
the entry stale without a walk.

**The per-section digest** is a sha256 over the section's key paths, sorted
and deduplicated. Each path contributes its stat triple, `path|mtime_ns|size`,
or `missing:<path>` when it does not exist, so creating the file moves the
digest. File contents are never read (`hash_file` in
`otto.config.completion_cache`). Every key set also includes the directories
the enumeration entered. A directory's mtime moves when a file in it is
created, removed or renamed, so a new init module or lab file is detected
without listing the directory again.

**The shared tail** is appended to every section's digest after its key
paths. It carries the two inputs no path list can:

- one `unresolved:<name>` line per init module that resolves under no `libs`
  entry;
- the freshness text of the process inventory, the one host inventory otto
  resolves for the whole workspace: a stat of the inventory file for a `json`
  inventory, the snapshot hash for a cached remote one.

**The shim's digest is composed:** it is `sha256("names:<digest>\n")`
(`Section.derived_from`), so it moves if and only if the `names` digest
moves. Both are computed through one memo, so checking both sections hashes
the `names` key set once.

**The TTL** bounds staleness that no stat can see. The writer decides it
and stores it with each entry as `ttl_seconds`; a reader enforces the stored
value against the entry's own `generated_at` and never decides it again. It
is `CACHE_TTL_SECONDS` (a day) normally. It drops to
`UNFINGERPRINTED_CACHE_TTL_SECONDS` (five minutes) for the whole workspace
when any project has one of these:

- a `[[lab.sources]]` entry whose backend is not registered, whose options
  do not prepare, or that is not file-backed (decided by the prepared
  source, never by the backend's name);
- any `[reservations]` table, since `--holder` names come only from custom
  backends;
- an init module that resolves under no `libs` entry.

Each of these feeds completion data that the digest cannot track, so the TTL
is the only thing that bounds it.

Within one process, each project's host enumeration is memoized
(`_SUMMARY_MEMO`), so the collectors of one rebuild share it. Its key includes
the user settings file's identity: a referenced user lab source takes its
paths from that file, so after an edit there (as `otto init` makes) the next
enumeration reads the new paths.

**A host source that missed its deadline** shortens the TTL too. Each
project's host enumeration is bounded by `OTTO_COMPLETION_HOST_TIMEOUT`
({doc}`../../extend/lab-source-backends` gives its default and when to raise
it). A source past it contributes no hosts, and its `host_drops` entry
carries `"timed_out": true`. Such a source may only be slow, as on a cold
start, so `hosts` is an incomplete answer: the slow source's hosts are
missing. Stored for a day, it would miss them for that day. The one writer,
`write_sections`,
reads the marker and caps the TTL of every section it writes at
`UNFINGERPRINTED_CACHE_TTL_SECONDS`. The entry is still served, so:

- every TAB is still answered from the cache;
- the host list may be incomplete for at most five minutes;
- a source that stays slow costs at most one slow TAB per five minutes,
  the rebuild after the entry expires.

Nothing is written at all when the inventory cannot report its freshness, or
when asking it raised. A digest built from such an answer is not stable, so
every write would add an entry that is never served.

**Taint.** A section written while {func}`~otto.bootstrap.bootstrap` reported
errors is stored with `"tainted": true` and never served. The reason is that
the failure is stable. The broken file keeps the same stat triple until
someone edits it, so its digest never moves, and serving the partial names
would hide the missing commands until the TTL expired. Storing the entry
anyway records the digests it was built from. A rewrite that would only
repeat an identical tainted entry is skipped, so an unchanged broken
workspace does not rewrite the file on every TAB.

**The shim's stored triples.** The shim does not recompute digests; hashing
needs `hashlib` over every path, and it runs with the standard library alone.
It compares the stored `keys` triples with `os.stat` directly, checks the
`inventory` block (`none`, `stat` with its own triples, or `opaque`, which
always hands over), and checks the entry's stored `ttl_seconds`. A
successful stat pass is remembered for up to a minute by the `names` marker
file beside the cache; the rules are in {doc}`completion`, section "The
window".

**Why stat-based rather than content-based.** Hashing contents costs an open
and a full read of every key file, on every check. That is the cost the cache
exists to avoid, and on a network filesystem it is a round trip per file
before the first byte arrives. A stat triple is one call. The price is that
an edit which keeps both the size and the mtime cannot be detected, which is
rare for source files edited by people. The test-names cache makes the same
trade. The code the tree is built from is the exception (the code, above): an
installer may well leave a file's size and mtime as they were, so it is read
in full, and only once per check window rather than on every check. How stat-based validation behaves when several machines share one
`$OTTO_HOME` is covered in {doc}`../startup-performance`
("Shared-home safety").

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
with no lab stays in the unscoped answer only. The cache bump to schema 33
exists because the payload's shape did not change but its buckets are now
wider: a file from schema 32 is a miss.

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
  deadline's own limit
  ([Freshness](#freshness)).

## Reserved namespaces

Three top-level keys sit beside `"sections"`. A rebuild writes none of them,
and each has writers of its own:

- **`__collected_tests__`** holds each project's table in the test-names
  cache, keyed by its project root. Only a pytest collection writes it: an
  `otto test` run, `--list-tests`, `otto -n test`, `--list-markers` on a
  cold table, and the collect child a test-name or `-m` TAB starts. What a
  table holds and how it stays right is the next section.
- **`__dynamic_tunnels__`** holds the tunnel ids `otto tunnel` last
  discovered, for `otto tunnel remove <TAB>`. It is written by
  `otto tunnel list` and `otto tunnel remove` and expires after two minutes,
  because tunnels come and go without any file changing. It is keyed by a
  narrow *tunnel-scope key* (`_tunnel_scope_key`): the settings, one
  `unknown:<label>` line per lab source whose backend is not registered (a
  reference to a user lab source is judged by the user entry it names), the
  user settings file's identity when any project references a user lab
  source (that source's options live there), and
  the inventory term, but no init modules, no pytest config and no test
  file. The lab files are the entry's own: like a section, it stores its
  `lab_key_paths` and their digest, which a reader re-stats. Tunnel ids are
  discovered from the workspace's lab and the live process/argv state, never
  from a test, so a wider key would cost a command that never reads a test
  file a stat per test file. The short TTL does the rest of the freshness
  work.
- **`__docker_observed__`** holds what each docker host's daemon last said,
  for the docker completers (container names and ids, image references).
  Its own `schema_version` (1) sits beside a `hosts` map; each host has up to
  two independently stamped sub-entries, `containers` (`names`, `ids`) and
  `images` (`refs`, `ids`), each with an `observed_at`. Containers expire
  after 15 minutes and images after 24 hours, because containers come and go
  and an image reference is still worth offering a day later; each list is
  capped at 200 entries so a warm TAB stays one file read. The writers are
  the verbs that ask a daemon, and each records one kind: `ps`, `compose ps`,
  `compose up` and `compose down` record containers (15 min); `image ls`
  (`images`), `image rm`, `image prune`, `build` and `compose build` record
  images (a day). Each replaces
  its host's sub-entry whole, and an answered but empty probe is recorded as
  empty, so the hint vanishes after a `compose down`; a probe that failed, was
  declined, or answered with no row otto could read records nothing. A TAB never writes or deletes: an expired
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
images (`names.docker_images`), then the observed references. With `--parent`
those are that host's alone. Without it they are the union over the selected
labs' docker-capable hosts (the lab-scoped `names.docker_hosts`, in its order),
each daemon's references in its own order, each reference once. That costs one
`__docker_observed__` entry per docker host, read from the same file, and it
never consults `docker_default_parent_by_lab`, so a lab whose rule refuses
still gets references. The shim reads this from the `declared` and `fleet`
keys of the site's `observed` source.

That guarantee rests on one premise: a host id carries one `docker_priority`
across the labs a selection merges. A host that two lab sources rank
differently is ranked per lab in the cache but by the later source in the
session (`_summaries_by_lab` keeps the first summary; the merged lab keeps the
later component's object), so "every selected lab agrees" holds only when the
inventories agree on the host.

`write_sections` carries all three namespaces across every rewrite, including a
rewrite that drops sections from an older schema. They come from work a
rebuild must never do (a pytest collection, a scan of the lab for tunnels, a daemon's answer),
so dropping them would make the next test-name TAB pay for a collection
again.

## The test-names cache

Each project's table (`otto.config.collected_tests`, with its own
`schema_version`, 5) holds, for each test file and conftest, what pytest
collected there the last time it read the file: its tests as
`(classes, base name)` pairs, parametrizations collapsed; the markers
applied in it; the error that stopped it collecting, if one did; and the
file's stat from just before pytest read it. Beside the file records it
holds the stat of every directory pytest entered under the test
directories, every file a record's tests depend on (below), the markers
pytest registered, `generated_at`, and `env`. `env` is what decides
collection for the whole project: the pytest config files at the project's root
(`pyproject.toml`, `pytest.ini` and the others pytest reads, each watched
whether or not it exists), the project's `.otto/settings.toml`, the stat of
the site-packages directories pytest and otto are installed in (its mtime
moves when any package is installed or removed), and the Python version,
`sys.prefix` and the pytest and otto versions. The stored layout is in the
`otto.config.collected_tests` module docstring.

**Only pytest writes a table.** Every record in a table comes from one
collection path, `otto.suite.run._run_pytest_session`: it runs the pytest
session, merges what the session read into the stored table
(`updated_table`) and writes the table when that changed it. The one write
without a session is a refresh that found only deleted files, which drops
their records. otto never reads a test file itself, and a cache rebuild
never touches a table.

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

**One refresh.** A reader of test names that is not a run (the collect
child, `--list-markers`) brings the tables up to date with
`otto.suite.run._refresh_tables`. A cold table is seeded by one whole-tree
`--collect-only` session, and a warm one collects only what is not fresh.
A table whose only news is a deleted file drops that record with no session.
`--list-markers` has it seed a cold table only. A run, a listing and a dry
run need no separate seed: on a cold table their own session covers the
whole tree, and the table is written from what it collected.

**The check marker.** Every write of a table touches the `tests` marker
beside the cache file (`completion_cache.tests.ok`), because its writer
classified the whole table before it wrote. The collect child touches it
too when it found everything current and wrote nothing. The marker's mtime
is when the tables were last checked.

### The collect child

A completer never runs pytest itself: its standard output belongs to the
shell. It starts the venv's `otto` again with `_OTTO_DUMP_TEST_NAMES=1`,
and that child brings every project's table up to date and prints nothing
(`collect_child_main`, through `_refresh_tables`). The child first takes
`.completion_collect.lock` beside the cache file. A second child finds it
held and leaves at once, and a lock older than 45 seconds was left by a
child that died, and is taken over.
Only then does the child arm its 15-second deadline and bootstrap, so the
projects' init modules and the collection both run under the deadline. Any
failure (a timeout, a broken init module, a directory whose listing a
refresh could not finish) writes `.completion_collect.failed`, and for a
minute after that no TAB starts another child or waits for one. The child
runs in the workspace home, never in the shell's directory.

It is used in three ways:

- **The seed blocks once.** A TAB that finds a project's table cold waits for
  the child, then answers from what the child wrote. It waits at most two
  seconds past the child's deadline, and then kills it. A project the child
  could not seed offers no names until a run, a listing or a later TAB
  seeds it. The wait happens once per cold table, not once per TAB.
- **The refresh is detached.** Once a TAB has printed its answer, it may
  start the child in a session of its own, with `/dev/null` for every
  stream, and never wait for it. The child re-reads only what moved, and
  the TABs after it offer what it found.
- **The live view, with the cache off.** There are no tables to read, so
  every test-name or `-m` TAB on the full path starts the child with
  `_OTTO_DUMP_TEST_NAMES=live` (`DUMP_TESTS_LIVE`) and waits for it, under
  the same deadline and kill. That child (`live_collect_main`) collects the
  whole tree of each project the run keeps (the roots arrive in
  `COLLECT_ROOTS_ENV_VAR`; with none kept, no child starts), stores nothing
  and takes no lock, and prints one JSON object,
  `{"names": [...], "markers": [...]}`, which is the answer, through
  {func}`~otto.utils.answer_channel`. It starts in a
  scratch directory removed afterwards. A project it could not collect
  offers nothing and the others offer theirs, as the stored tables answer
  with the cache on. A child that dies (its deadline, an exception, a spawn
  failure, output that is not that object) offers nothing at all, and since
  nothing is written there is no cooldown either. The
  shim never answers such a TAB: with no cache it hands over.

Every test-name or `-m` TAB answers the same way, whichever path answers
it: the shim in bash, or the completers' `completion_view` on the full path
(zsh, fish, or a bash TAB the shim handed over). It reads the tables and
answers with the names every record held when pytest last read it. It stats
nothing a table tracks: only each table's `env` paths, a handful whatever
the corpus size. A cold table sends the shim's TAB over (stale) to the full
path, which seeds it. When the `tests` marker is missing or older than the
**check window** (`CHECK_WINDOW_SECONDS`, ten minutes), the TAB touches the
marker and starts the child once its answer is written, unless the lock is
held or the cooldown applies. So a test that was added, edited or deleted
reaches a TAB one check late: at most the window plus one TAB after the
change. A finished run, `--list-tests` or dry run, or a child, that updated
a table has touched the marker, so a TAB right after one of them starts
nothing. `--list-markers` does so only when it seeded a cold table, and an
interrupted run may leave some projects unread.

A run never depends on the child. It classifies every table before it
decides anything, and collects what moved in its own session, whatever the
child has or hasn't done yet.

### Bytecode stays out of the test directories

Every pytest session otto starts, the collect child's included, writes the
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

## Who reads, who refreshes

Only completion and the root help screen (`otto`, `otto --help`, `otto -h`;
`ROOT_HELP_ARGV` in `otto.cli.main`) read the sections, and only they check
and rebuild them. (`otto cache info` also reads them, to report on them.)
The test-names cache is read by test-name and `-m` completion and by
`otto test`'s runs, listings and dry run, which also write them. Every other
command, `otto host … exec` included, bootstraps and dispatches without
reading, validating or writing either. Checking validity costs a stat per
tracked path, and a command that never reads the cache has no reason to pay
that.

```{graphviz}
digraph cache_paths {
    rankdir=LR;
    node [shape=box];

    tab [label="bash TAB"];
    shim [label="otto._shim\nnames: stored triples\ntest names: env stats only"];
    answer [label="answered from shim\n(no otto CLI import)", style=dashed];
    names [label="entry(): names section\nvalid → set_completion_names"];
    help [label="otto --help (root)"];
    rebuild [label="bootstrap +\none stat per path:\nvalidate names and shim,\nrebuild on a miss"];
    tables [label="test-names cache\n(__collected_tests__)"];
    child [label="collect child\n(seed: waited for;\nrefresh: detached)"];
    run [label="otto test run,\nlisting, dry run"];
    ordinary [label="any other command"];
    dispatch [label="bootstrap + dispatch\n(cache never touched)"];

    tab -> shim;
    shim -> answer [label=" valid"];
    shim -> names [label=" hand over,\n cache fine"];
    shim -> rebuild [label=" hand over,\n cache stale"];
    help -> names;
    names -> rebuild [label=" names miss"];
    answer -> child [label=" check due", style=dashed];
    child -> tables [label=" classify,\n collect, write"];
    run -> tables [label=" classify,\n collect, write"];
    ordinary -> dispatch;
}
```

| Invocation | Answered from | Validates and rebuilds |
| --- | --- | --- |
| `otto --version` | nothing | nothing |
| bash TAB answered by the shim | `shim` and `names`; at a test-name or `-m` site also the table of each project the run keeps (every project when nothing can drop one) | compares the stored `names` triples (unless the marker vouches for them) and, at a test-name or `-m` site, each table's `env`; never rebuilds; starts the detached collect child once the check window has lapsed |
| bash TAB handed over because the cache is stale (`Handover.stale`), a cold table included | no section: it skips the `names` fast path and bootstraps | validates both sections and rebuilds on a miss; skipped when the roots load no project, with no home or with an uncacheable inventory |
| bash TAB handed over for any other reason, or a zsh/fish TAB | `names` | on a `names` miss, bootstraps, validates both sections and rebuilds on a miss |
| test-name or `-m` TAB that reached the full path | `names`, then the table of each project the run keeps | like any handed-over TAB for the sections; checks each of those tables' `env` as the shim does; a cold one waits once for the collect child (a dropped project's cold table never waits), and once the check window has lapsed the child starts detached after the answer |
| root `otto --help` | `names` | on a `names` miss, bootstraps, validates both sections and rebuilds on a miss |
| an `otto test` run | each project's table | never a section; classifies every table before any session, and writes each table from its own sessions |
| `otto test --list-tests`, `otto -n test` | each project's table | never a section; collect as a run would, with `--collect-only`, and write each table from those sessions |
| `otto test --list-markers` | each project's table | never a section; seeds a cold table with one whole-tree collection (`_refresh_tables`) and reads a warm one as it is |
| the collect child | each project's table | never a section; seeds a cold table, collects what moved in a warm one, writes the tables and touches the `tests` marker |
| any other command | nothing | nothing |
| `otto tunnel list`/`remove` | nothing | never; writes `__dynamic_tunnels__` only (keyed by the narrow tunnel-scope digest, which reads no test file) |
| a docker verb that asks a daemon (`ps`, `images`, `image ls`/`rm`/`prune`, `build`, `compose ps`/`build`/`up`/`down`) | nothing | never a section; writes the host's `__docker_observed__` sub-entries only |
| a docker TAB (`CONTAINER`, `--tag`, `image rm IMAGE`) | `names` for the default parent (`CONTAINER`, `--tag`), or `names.docker_images` and the lab-scoped `names.docker_hosts` (`image rm IMAGE`); `__docker_observed__` for names and references | reads only; never contacts a host, never writes or deletes |

**A stale TAB repairs the cache.** When the shim hands a TAB over, it says
why. `Handover.stale` is true when the cache itself is at fault: no cache
file, a schema mismatch, a missing section, an expired TTL, a stored `names`
path that is gone, has appeared or has changed, or, at a test-name or `-m`
site, a project whose table is missing, expired or has another `env`.
`otto._shim.main` passes the flag on as `entry(cache_stale=True)`.
{func}`~otto.cli.main.entry` then skips the `names` fast path, bootstraps,
checks and rebuilds the sections, and lets Typer answer the TAB; at a
test-name or `-m` site the completer then seeds a cold table through the
collect child. That TAB is slow once; the next one is answered by the shim.
Every other hand-over reason leaves the flag false, so those TABs keep their
normal cost and do not bootstrap for the cache's sake; the parsing reasons
are listed in {doc}`completion`, section "The resolver". Two of the false
ones are about the cache and are false on purpose. A tainted entry must not
count as stale, because rebuilding cannot help until the broken file is
fixed. An opaque inventory cannot be checked by stat at all, so a rebuild
would not make the next TAB answerable either.

**A missing or stale `names` section also rebuilds.** Completion and root help
read `names` first. On a miss they bootstrap. After bootstrap, `entry()`
first asks `cache_is_writable`, which stats no key path. When the roots
load no project, with no home or with an uncacheable inventory, no entry
could be stored, and nothing below runs. Otherwise `cache_is_stale` validates both sections in one
read, and `entry()` rewrites both on any miss, in one atomic update. The
digests it computed are handed to the writer, so no key set is hashed twice.

**A rebuild stats each path once.** The validity check and the rebuild ask
about the same `names` key paths twice: once for the digests and once for
the shim's stored triples. `entry()` wraps the check and the rebuild in
`otto.config.corpus_snapshot`, a scope held in a context variable. Inside
it, `stat` answers each path the first time and replays the answer after
that; outside a scope it is the plain call, and nothing the scope stores
outlives the `with` block.

**The rebuild imports no test file.** `otto test` is a single command with
no subcommand per class, so the tree the rebuild serialises never reads a
suite registry, and no section holds a test name. Nothing in a rebuild reads
a test file, imports pytest or touches the test-names cache; the `otto test`
flags it stores come from the options registry, which bootstrap has already
filled from init modules. That is also why an edit to a test file can never
change a cached flag. The schema history is in the comments above
`SCHEMA_VERSION` in `otto.config.completion_cache`: 21 dropped the `suites`
payload when `otto test` became a single command, 22 added `test_options`,
and 23 removed the `tests` section, whose static scan of the test files was
the last thing in a rebuild that read one. 26 added
`docker_default_parent_by_lab`, 34 added `option_candidates`, whose rows replace `test_options`, and 35 added the scope metadata (`project_scopes`, `owners`, `offered_labs`, `builtin_markers`, and each row's and node's `admission`, `owners` and `scoped`), and 36 gave the host-class views their candidates.
38 was the last bump for a change to the tree's content alone (the root's lab
listing flags became `otto lab`): since the file records the code its entries
were built from, such a change stales them by itself, and the schema moves
only with the file's layout.

## What it costs, and the guards that hold it

- **A warm TAB or root help** costs the `names` key-set stats (none while
  the marker vouches for them) plus one open of the cache file. A bash
  test-name or `-m` TAB adds only a stat of each table's `env` paths,
  whatever the size of the test tree.
- **A rebuild** costs the `names` key-set stats and the bootstrap. It reads
  no test file and imports no pytest. It happens once per change to the
  workspace.
- **Checking a project's table** costs one stat per file, directory and
  dependency it tracks. `otto test`'s runs, listings and dry run pay it, and
  so do the collect child and every full-path test-name TAB; a bash TAB
  never does.
- **A collection** costs pytest's own start plus roughly a hundred file
  operations per test file it imports. A run's session imports every test
  file of its project: the tables are a hint, so they cannot narrow it
  ({doc}`execution`, #592). Only the collect child's refresh is narrowed,
  to the files that changed.
- **Everything else** costs nothing: `otto --version` and ordinary commands
  do no completion-cache I/O.

The import-budget guard (`scripts/import_budget.py`, run by `make profile`)
pins these on a generated project shaped like a real one:

- The scaling pins measure the same command at 50 test files in 5
  directories and at 200 in 20, and allow at most five more `workspace`
  file operations and at most fifteen more in the whole-process `file_ops`,
  which also carries the import system's run-to-run wobble:
  `test_help_io_does_not_scale_with_corpus_size`,
  `test_completion_io_does_not_scale_with_corpus_size`,
  `test_completion_handover_io_does_not_scale_with_corpus_size`,
  `test_dispatch_io_does_not_scale_with_corpus_size`,
  `test_a_test_name_tab_does_not_scale_with_corpus_size` (a bash test-name
  TAB the shim answers), `test_host_tab_does_not_scale_with_corpus_size` (a
  host TAB the shim answers in a templated project),
  `test_remote_hit_does_not_scale_with_corpus_size` and
  `test_remote_reserved_hit_does_not_scale_with_corpus_size` (a remote-path
  TAB on a cached listing, without and with cached reservations), and
  `test_cold_rebuild_does_not_scale_with_corpus_size` (a cold rebuild; its
  `workspace` count only). The TAB pins measure a gated TAB surface at both
  sizes; the test-name, host and remote-path pins also require each
  measurement to pass that surface's validity verdict, so they cannot hold
  on a TAB that took a cheaper path. The TAB surfaces themselves are on
  {doc}`completion` ("What a TAB costs, and how it is measured").
- The `test_project` surface gates a repeated `otto test TestTop0`: its seed is
  the same command, so the measured run finds a current table, and its
  session imports the whole generated tree, as every run does.

The scaling pins assert a shape, not a count, so they hold whatever the
ceilings are. The counters are described in {doc}`../startup-performance`
("What holds these numbers in place").

## Deliberate non-goals

- **Rebuilding only the stale sections** (issue #446). A rebuild rewrites
  both sections. `shim` is derived from `names`, so neither is ever stale
  without the other.
- **Seeding in a detached process** (issue #447). A stale section is
  rebuilt, and a cold table is seeded, while the TAB that found it
  waits: both are what that TAB's answer is made of, and a detached seed
  would answer it with nothing. The refresh of a warm table is detached
  ([The collect child](#the-collect-child)), because a warm table already
  has an answer, one check late at worst. The process lifecycle #447 said a
  detached rebuild would need (spawning, a lock with stale-lock recovery, a
  cooldown after a failure, a deadline) exists now for that refresh; moving
  the section rebuild onto it would remove no work.
- **zsh and fish.** Only bash TABs reach the shim. Other shells use the
  `names` fast path in `entry()` and rebuild only when `names` misses; at a
  test-name or `-m` site they answer from the test-names cache as the shim does.
- **Root help and the test-names cache.** `otto --help` validates `names`
  alone and never reads or writes the test-names cache: a help screen has no
  test names on it. The next test-name TAB, run or listing seeds a cold table.

## Where the code lives

- `otto.config.completion_cache` — the file: location, schema, TTLs,
  `hash_file`, `read_sections` / `write_sections`,
  `cache_is_writable` / `cache_is_stale`, the collectors that read the
  projects and the registries, the reserved namespaces, and the collect
  child's lock, cooldown and spawn.
- `otto.cli.registry` — the collectors that walk the CLI's own command
  tree (`collect_current_commands`,
  `collect_cli_commands`, `collect_option_candidates`). `otto.config` sits below the CLI and never
  imports it: `otto.cli.main._completion_collectors` hands these walkers,
  the root app and the dispatch key as a `CliCollectors` to `entry()`'s
  writer, `otto.cli.main.write_completion_cache`. It collects every
  section through that section's own collector and writes them all in one
  `write_sections` update; `tests/unit/cli/test_cache_writer_parity.py`
  holds the stored cache to what the sections collect.
- `otto.config.cache_sections` — the `Section` registry (`names`, `shim`),
  `CliCollectors`, the key-set functions, the shared tail and the composed
  digest.
- `otto.config.collected_tests` — the test-names cache: `classify`,
  `updated_table`, `completion_view` and `collect_child_main`.
- `otto.suite.run` — `_run_pytest_session`, the one collection path that
  writes a table, the run's decision of which files to collect, and
  `_refresh_tables`, the refresh the collect child and `--list-markers` share.
- `otto.config.corpus_snapshot` — the one-stat-per-path scope used during a
  rebuild.
- `otto.config.completion_tree` — `build_shim_payload`: the serialised tree,
  stored triples, inventory block and table list.
- `otto.config.cache_maintenance` — the marker files, and the walk behind
  `otto cache clear` and `prune`.
- `otto.config.completion_cache` gathers the writer’s inputs with `loaded_code_files` and `CODE_PACKAGES`.
- `otto.home_root` — the install identity and its directory, the code record
  (`code_to_store`, `files_digest`),
  the one code check every reader asks (`code_is_current`) and the marker
  stamp (`touch`).
- {mod}`otto.config.home` — the workspace key and home.
- {func}`otto.cli.main.entry` — who reads and who rebuilds.
- `otto._shim` / `otto._shim_complete` — the bash TAB reader, the
  `Handover.stale` flag, the check window and the detached spawn.
- {mod}`otto.cli.test` — the test-name and `-m` completers.
