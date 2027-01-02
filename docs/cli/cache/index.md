# otto cache

*Reference.*

Inspect, clear and prune the caches otto keeps in the workspace home, or switch
the cache off. To rebuild the orchestration environment instead, see
{doc}`../env/index`.

The caches live under
[the workspace home](../workspace-home.md): the completion cache (its
`completion/` directory of sub-caches) and its remote-path sidecar, and the
two directories otto's pytest sessions write: `pycache/` (their bytecode) and
`pytest-cache/` (pytest's cache). Otto also reaches three directories under its home.
Each scoped `jsonnet` lab source uses `lab-names/` to keep the names of the
labs it last declared, so that a source that is down can still show them as
unavailable. `inventory-cache/` holds inventory snapshots and their metadata.
`declared-lists/` holds rendered lists of products and dev tools. `otto cache` removes nothing else.
Everything it removes is rebuildable: deleting it changes nothing about what
otto does next, only how much it has to redo. What the completion cache holds,
when otto trusts it, and which invocations rebuild it is explained on
{doc}`the completion-cache architecture page <../../architecture/subsystems/completion-cache>`.

```{raw} html
:file: ../../_static/generated/termynal/help-cache.html
```

## Synopsis

```text
otto cache info
otto cache enable
otto cache disable
otto cache clear [--all]
otto cache prune [--age DAYS] [--dry-run]
```

| Subcommand | Description |
| ---------- | ----------- |
| `info` | List every workspace under the home, oldest cache first: key, cache size (the two session directories included), cache age, whether an `env/` virtualenv lives there, and any other entries; then, for this workspace, each completion sub-cache's standing and whether its refresher runs |
| `enable` | Turn the cache on: set `[cache] enabled = true` in the user settings file where a `[cache]` table exists, even an empty one; never creates the file |
| `disable` | Turn the cache off: write `[cache] enabled = false`. See [Turning the cache off](#turning-the-cache-off) |
| `clear` | Remove **this** workspace's caches and session directories (the workspace `OTTOPATH` resolves to), leaving a running refresher's lock and requests; never removes the workspace directory itself; it also removes the `declared-lists/` records of this workspace's projects. `--all` clears every workspace regardless of age, and every record in `lab-names/`, `inventory-cache/` and `declared-lists/` |
| `prune` | Remove caches older than `--age` days (default 60) across every workspace (a remote-path file by its own age, an otto installation's directory of sub-caches by when it was last written), the session directories of each workspace left with no younger cache, each `lab-names/` or `inventory-cache/` record older than `--age` days, and each `declared-lists/` record older than one day (or `--age`, if shorter); `--dry-run` reports what would be removed without touching anything |

`otto cache` is **lab-free** — it needs no `--lab` — and every verb acts
purely on the filesystem under `OTTO_HOME`.

## Safety model

Every verb reaches a workspace only through one narrow matcher: a candidate
must be a directory directly under the home whose name looks like a real
`workspace_key` (8 hex characters, a dash, then a slug) — `settings.toml` and
the `inventory-cache/` directory can never match that shape, so they are never
treated as workspaces. A symlinked entry is skipped rather than followed, so a candidate
can never be used to reach files elsewhere on disk. The same holds for the
current workspace that bare `clear` and every root help act on: if it is a
symlink, nothing in it is touched. Outside workspaces, `prune` and `clear --all` also remove the files directly
in `lab-names/`, `inventory-cache/` and `declared-lists/` (never a directory inside them, and
never through a symlinked one). Bare `clear` removes only the `declared-lists/`
records whose project is one of this workspace's roots, and leaves `lab-names/` and `inventory-cache/` alone.
The next inventory fetch rebuilds a removed snapshot.
A removed `lab-names/` record costs nothing but a diagnostic: the source writes
it again on its next complete read. A removed `declared-lists/` record is
rendered again by the next command that needs the list. Inside a matched
workspace, the only entries ever removed are the ones named above — nothing
else there is touched, named or not. The two session directories, and the
entries of `completion/`, are emptied from the bottom up: each file is
unlinked, each directory removed with `rmdir` once it is empty, and a
symlink is unlinked, never followed (a session directory that is itself a
symlink is left alone). A workspace
*directory* is only ever removed with `rmdir`, which refuses to touch a
non-empty directory; there is no recursive delete of anything else. So an
`env/` virtualenv (from `otto env create`) survives every `clear` and
`prune`: emptying a workspace of its caches still leaves `env/` behind, so
`rmdir` fails and the directory — venv included — stays exactly where it
was.

## info

```console
$ otto cache info
cache: on (default)
home: /home/me/.otto (default)
╭────────────────────────────┬────────────┬───────────┬──────┬───────────────╮
│ key                        │ cache size │ cache age │ env? │ extra entries │
├────────────────────────────┼────────────┼───────────┼──────┼───────────────┤
│ a1b2c3d4-project1-project2 │    190.4KB │       74d │      │             0 │
│ 9c0d1e2f-project4          │    201.7KB │       12d │      │             0 │
│ e5f6a7b8-project3          │    214.9KB │        3h │ yes  │             0 │
╰────────────────────────────┴────────────┴───────────┴──────┴───────────────╯
3 workspace(s), 607.0KB total, 1 older than 60d
this workspace: e5f6a7b8-project3
  records: completion/v40-3f9a07c2 (otto %OTTO_VERSION% at /home/me/.venv/lib/python3.12/site-packages/otto)
  builtin: present, 3h old, ttl 1d, checked 40s ago, last stale: missing 3h ago, built in 0.4s, 144 inputs tracked
  registered: present, 2m old, ttl 1d, checked 40s ago, last stale: /home/me/project3/pylib/acme/steps.py changed 2m ago, built in 0.3s, 218 inputs tracked
  host_views: present, 2m old, ttl 1d, checked 40s ago, last stale: /home/me/project3/pylib/acme/steps.py changed 2m ago, built in 0.3s, 229 inputs tracked
  projects: present, 3h old, ttl 1d, checked 40s ago, last stale: missing 3h ago, built in 0.0s, 2 inputs tracked
  labs_hosts: present, 3h old, ttl 1d, checked 3m ago, last stale: missing 3h ago, built in 0.1s, 231 inputs tracked; due (check window lapsed): the next TAB that reads it has it checked
  docker_decl: present, 3h old, ttl 1d, checked 3h ago, last stale: missing 3h ago, built in 0.0s, 4 inputs tracked; due (check window lapsed): the next TAB that reads it has it checked
  holders: missing; not built while nothing supplies it (holders_source)
  docker_observed: present, 2h old, ttl 1d, checked 2h ago, built in 0.0s
  tunnels: present, 3h old, ttl 2m, checked 3h ago, built in 0.0s; due (expired): only the commands that observe it rewrite it
  tests-5f0c2b9e41d7a6c3: present, 3h old, ttl 1d, checked 4m ago, last stale: missing 3h ago, built in 2.1s, 7 inputs tracked
  refresher: not running
  docker observed: images on test3; containers on test3
  inventory: json:/home/me/.otto/inventory.json
  lab files (project3/local): /home/me/project3/lab/lab.json, /home/me/project3/hosts.json
  hosts offered: 3 — dut1 dut2 local
  dropped: 1 — not offered, and why:
    [project3] /home/me/project3/hosts.json: element 'dut3' hosts[0]: inventory key 'dut-3' ...
```

The first line is the cache switch: `cache: on` or `cache: off`, then in
parentheses where that was decided: `default` (nothing set it),
`settings.toml: <path>` (the user settings file has a `[cache]` table, even one without `enabled`), or, when that file
does not parse or validate, or cannot be read at all (a directory where the
file should be, a permission error), the one-line error itself, since a broken
file means the cache is off.

The home line names the resolved path and says whether `$OTTO_HOME` decided it
— `(default)` above, or `(from $OTTO_HOME)` when that variable is set (and
non-empty; an empty `OTTO_HOME` counts as unset, the same as everywhere else
otto reads it). Rows are sorted oldest-cache-first, and the age column is the
sort key: it is the OLDEST cache in that workspace (a file, or an
installation's directory of sub-caches by when it was last written), not the newest, because
`prune` decides per cache and still acts on a workspace with one fresh cache
and one stale one. The caption totals the workspace count
and cache bytes, then counts how many workspaces have a cache older than the
default 60-day threshold — the same number `prune` (with no `--age`) would
remove from. A workspace `otto cache` cannot read (permission trouble, most
often) is omitted from the table rather than aborting the rest of the listing,
and an empty or missing home prints `no cached workspaces` and exits 0.

The block after the caption is about the workspace `otto` is running *in* —
the projects on `OTTOPATH`. It is the answer to "why does TAB not offer what I
just added", "why did the cache rebuild", and "why does my host not complete".
It reads the cache's records and checks nothing itself.

**The records line** names the directory this otto reads its sub-caches from,
and the otto version and install location that name it. Each otto
installation sharing the home (another release, or another virtual
environment) keeps its own directory, so two of them never rebuild each
other's records; [`prune`](#prune) removes the directory of one nobody has
used for `--age` days.

**One line per sub-cache.** Completion's data is split into sub-caches by
what each depends on (`registered` holds the commands, instructions and
options your init modules register; `labs_hosts` the labs and host ids; each
`tests-<key>` one project's test names; the full list is on
[the completion-cache page](../../architecture/subsystems/completion-cache.md#the-sub-caches)).
Each line says:

- `present`, its age, its TTL (how long it is trusted before it is rebuilt
  whatever else happens), and when it was last checked;
- `last stale:` why it was last rebuilt, and when. The reasons:
  - `missing`: built for the first time;
  - `expired`: it outlived its TTL;
  - `stamped in the future`: its build time is ahead of this machine's clock
    (two machines sharing the home disagree on the time), so it is not trusted;
  - an input that moved: `<path> changed`, `<path> appeared`, `<path> is gone`;
  - `inputs unknown`: its list of tracked files was missing or unreadable, so
    it was rebuilt to be safe;
  - `unreadable: <key>`: this otto could not use a value the record held;
  - `otto <x> is not otto <y>` (`builtin` only): another otto version built it;
  - for a test table, the test file, configuration file or environment that
    changed;
  - the errors of a startup that reported some: a broken init module is
    served what loaded, and checked again once you fix the file;
- `built in`: how long that build took, and how many files and directories it
  tracks;
- `due (<why>)`: it will be checked or rebuilt. `<why>` is `check window
  lapsed` (one minute since the last check; ten for a test table),
  `expired` or `stamped in the future`. What follows says who does it: the
  next TAB that reads it, or, for `tunnels` and `docker_observed`, only the
  commands that observe them;
- `last build failed <when> ago: <why>`: a background build failed. The old
  record goes on answering, and no TAB asks for it again for a minute. A
  build in the background has no terminal to print to, so this line is
  where its failure shows.

A record that cannot be read at all says `unreadable;` and who rewrites it,
the same as a missing one. A `missing` line says what fills the gap:

- `the next TAB that reads it builds it`: a TAB that needs it has it built,
  waiting at most a couple of seconds (longer for test names);
- `only the commands that observe it write it`: `tunnels` and
  `docker_observed`, which `otto tunnel list` and the docker verbs that ask a
  daemon write, and which no TAB builds;
- `not built while nothing supplies it (holders_source)`: `holders`, built
  only when a project's reservation backend can name holders.

A TAB answers from a record whatever its age, so a sub-cache that is `due` is
still answering; the refresh happens after the answer. How soon a change you
make reaches TAB is in
[Shell completion](../shell-completion.md#how-soon-a-change-shows-up).

**The refresher line** says whether the one background process that checks
and rebuilds this workspace's sub-caches is running:
`refresher: running (pid N on <host>, K build(s) started, last beat Xs ago)`,
or `not running`. Only one runs per workspace. If one was killed while it
held its lock, the lock is recovered on its own: at once when its process
is gone on this machine, after two minutes without a beat otherwise. Until
then a TAB answers at once from the records it has; a TAB that needs a
record not built yet waits a couple of seconds at most (up to 17 for test
names) and answers without it ([what happens when a refresher dies](../../architecture/subsystems/completion-cache.md#the-refresher-lock-and-what-happens-when-a-refresher-dies)).

`docker observed` lists the docker hosts whose last-seen images or containers
the cache still vouches for, or `nothing observed`; what records them and
for how long is on [docker's completion section](../docker/index.md#completion).

`inventory` is the host inventory as completion resolved it — once per process,
the way commands do, so a broken `[inventory]` table shows as `BROKEN` and
empties every project — followed by the lab files each declared source actually
read (a source on a custom backend is marked `not file-backed`).
`hosts offered` lists the ids the `labs_hosts` record holds, and `dropped`
every entry the enumeration left out, with where it was and why: a reference
to an inventory key that does not exist, a lab file that did not parse, a
source that failed or did not answer in time. A source that missed its
deadline is followed by `a deadline: this answer is rebuilt after 5m, behind
the next TAB that reads it`: the record is trusted for five minutes, and the
source is asked again in the background after that
([why](../../architecture/subsystems/completion-cache.md#a-host-source-that-misses-its-deadline)).
The block reads the record whatever its standing — a stale record still
records the last enumeration, which is what the question is about — and says
`hosts offered: unknown` when no record has been written yet.
Without a workspace (no `OTTOPATH`) the listing above is all there is.

## enable and disable

```console
$ otto cache disable
cache: off (settings.toml: /home/me/.otto/settings.toml)
/home/me/.otto/settings.toml
$ otto cache enable
cache: on (settings.toml: /home/me/.otto/settings.toml)
/home/me/.otto/settings.toml
```

`disable` writes `[cache] enabled = false` into the user settings file
({doc}`../../configuration/settings`), creating the file and the table when
they are missing, and edits in place, so comments and other tables are kept.
It prints the new state and the settings file path, and writes
`completion.disabled` in the home: the one file a TAB checks (one `stat`) to
know the cache is off, since a TAB never reads the settings file. It deletes
nothing: the caches already in each workspace stay where they are, unread,
until `otto cache clear` or `otto cache prune` removes them.

`enable` sets `enabled = true` only where a `[cache]` table already exists
(an empty `[cache]` table gets the key written) and never creates a file,
since no table already means on; it removes `completion.disabled`. Both verbs are idempotent, and both refuse
a settings file that does not parse or validate, or cannot be read: they
print its one-line error, exit 1 and leave the file as it was.
`clear` and `prune` work whether the cache is on or off.

## Turning the cache off

`[cache] enabled = false` in the user settings file (`$OTTO_HOME/settings.toml`,
else `~/.otto/settings.toml`) turns otto's cache off; the default is on.
`otto cache disable` and `otto cache enable` are the verbs for it, and
`otto cache info` shows the state on its first line.

**What off covers.** Off bypasses the cache: nothing reads, writes or deletes
a completion file in any workspace, and no background refresher starts. That
is the `completion/` directory (the sub-caches TAB answers from, the
refresher's lock and requests) and `remote_completion_cache.json` (remote
paths TAB has seen). It also covers `otto test`'s record of which test files changed:
every `otto test` run collects the whole test tree. Files written while the
cache was on stay where they are, unread, until `otto cache clear` or
`otto cache prune` removes them.

**What it does not.** `pycache/` and `pytest-cache/` stay: they keep bytecode
out of test directories, which is not a cache you can do without. So a
workspace's directory still appears under the home once its tests are run or
collected, holding only those two. The
inventory snapshot has its own switch, `cache_ttl = "0"`
(see {doc}`../../configuration/inventory`).

**Consequences.**

- `otto -h` and every TAB take the full path, and `otto cache info` says
  `sub-caches: off; completion runs live` for this workspace.
- Test names and markers are collected live on every test-name or `-m` TAB:
  a background collection runs, the TAB waits for it, and nothing is stored.
  The collection is stopped after 15 seconds (17 at most, with the time it is
  given to exit). With the cache on, a TAB with no test names yet waits up to
  17 seconds and the collection goes on in the background afterwards. Off,
  there is no cooldown either, since there is nowhere to record one: a
  project that cannot collect offers no names while the others offer theirs,
  and a collection that runs past the limit costs those 15 seconds on every
  such TAB and offers nothing.
- Docker container and image names come only from the cache's observed state
  and a TAB never asks a host, so none are offered.
- `otto test` collects everything on every run.

**When it takes effect.** `otto cache disable` and `enable` take effect at
once, for every command and every TAB. An edit of the settings file by hand
reaches every full command on its next run. Root help (`otto -h`) and a TAB
read the cache the same way and see the edit the same way. A TAB sees a
hand edit to *off* once an otto command that loads your projects (or the
background refresher) has run since the edit and written
`completion.disabled`; until then it goes on answering from the cache. It
sees a hand edit to *on* at once: the edit leaves `completion.disabled`
out of date, and the next TAB removes it, reads the setting on the full path
and answers from there once. Any other edit of the file while the cache is
off leaves the sentinel out of date the same way: that TAB reads the setting,
finds it still off and writes `completion.disabled` again.
A settings file that does not parse or validate, or cannot be read, means
the cache is off, and `otto cache info` shows why.

Measuring a run with and without the cache is in
{ref}`startup-cache-comparison`.

## clear

```console
$ otto cache clear
removed /home/me/.otto/13739bf0-project1/remote_completion_cache.json
removed /home/me/.otto/13739bf0-project1/completion/v40-3f9a07c2
removed /home/me/.otto/13739bf0-project1/pycache
removed /home/me/.otto/13739bf0-project1/pytest-cache
```

Bare, `clear` acts on exactly one workspace — the one the current
`OTTOPATH` resolves to. It unlinks the remote-path sidecar
`remote_completion_cache.json` and the files of the one-file completion
cache older versions of otto wrote (`completion_cache.json` and its
markers), if present; empties the `completion/` directory, every otto
installation's sub-caches included; then removes the `pycache/` and `pytest-cache/`
directories. It never removes the workspace directory itself. The next TAB
has each sub-cache it needs built again, and the next `otto test` compiles
its test files again. It names each file it could not remove on stderr
(`could not remove <path>`) and exits 1.

`clear` means clear even while a background refresher is running. It takes
the refresher's lock while it removes, so none starts in the middle, and a
refresher it cannot stop (one running now, or one on another machine
sharing the home) keeps its lock and its pending requests; that refresher
writes what it was building into a fresh directory, so clearing never leaves
a half-deleted cache behind.

```console
$ otto cache clear --all
removed /home/me/.otto/9c0d1e2f-project4/remote_completion_cache.json
removed /home/me/.otto/9c0d1e2f-project4/completion/v40-3f9a07c2
removed /home/me/.otto/a1b2c3d4-project1-project2/remote_completion_cache.json
removed /home/me/.otto/a1b2c3d4-project1-project2/completion/v40-3f9a07c2
removed /home/me/.otto/e5f6a7b8-project3/completion/v40-3f9a07c2
5 file(s), 607.0KB freed, 2 dir(s) removed, 1 workspace(s) kept: 1 non-empty
```

`--all` is age-blind — every workspace's caches go regardless of how
recently they were written — and reports both halves of what it did: caches
removed and, wherever removing them left a workspace directory empty, the
directory removed with it. The one workspace kept above is the one with an
`env/`: its cache is gone, but the directory survives.

## prune

```console
$ otto cache prune
removed /home/me/.otto/a1b2c3d4-project1-project2/remote_completion_cache.json
removed /home/me/.otto/a1b2c3d4-project1-project2/completion/v40-5e1f09c2
2 file(s), 190.4KB freed, 1 dir(s) removed, 2 workspace(s) kept: 2 young
```

`prune` is the age-aware GC: it removes caches older than `--age` days
(default **60**, `DEFAULT_MAX_AGE_DAYS`) across every workspace under the
home, then `rmdir`s any workspace directory that removal left empty. Age is
decided per cache, not per workspace: the remote-path file by its own age,
and each otto installation's directory of sub-caches
(`completion/v<schema>-<hash>`, named by the cache format, the otto version
and where otto is installed; `otto cache info` shows this one's) by when
anything in it was last written. A directory in use is rewritten at least
every check window, so only one that no otto has used for `--age` days goes:
a home shared by two otto installations keeps both sets of sub-caches while
both are in use, and an upgrade's old directory goes once it has aged.
Two machines that installed the same otto release at the same path (an
identical `/opt/otto-venv` on each) share one directory, since its name holds
no host name: each machine's site-packages there has its own file times, so
each rebuilds the names and test tables after the other has, and a test-name
TAB after the other's build can wait while the whole test tree is collected
again. That is a known limit; install otto at a different path on each, or
give each machine its own `OTTO_HOME`, to avoid it.
The files of the older one-file cache go whatever their age, since nothing
reads them. The session directories (`pycache/`, `pytest-cache/`) have no
age of their own: they go with the workspace's cache, removed wherever no
cache younger than `--age` is left. The kept count above splits its reason
— **young** (under the age cutoff) versus **non-empty** (an `env/`
virtualenv, or a file `prune` could not remove) — the same two causes
`clear --all` reports. `--dry-run` runs the same walk and reports the same
totals, but every clause describing an action is tensed as hypothetical —
"would remove", "would free", "would be removed" — and nothing on disk
changes; run it before a real `otto cache prune` to see what a given `--age`
would touch.

Concurrency needs little handling. A reader that has a record open keeps
reading it after a prune unlinks it, and one that finds it gone treats it as
missing and has it built again. A running refresher's lock and requests are
never removed, as for `clear`.
