# Startup performance on network filesystems

otto's own engineering already removes most of what used to make startup
slow: the console script's front door, `otto._shim:main`, answers a bare
`otto --version` without ever importing the CLI (see
{doc}`lifecycle`), warm `otto --help` is served from a
cache that validates cheaply instead of walking your test corpus, and an
ordinary command neither checks that cache nor imports your test files (see
[the cache's economics](#the-caches-economics-on-a-network-filesystem)
below). What's left after those fixes is genuinely yours to
control — which disk your interpreter and otto's own venv sit on, how many
places Python has to look before it finds a module, and how your network
filesystem is mounted. This page covers all three, in the order they pay
off, plus the two commands that tell you which cost you're actually paying.

## The cost model

On a network filesystem, wall time is dominated by round trips, not bytes:

```
wall ≈ fs_RTT × path_syscalls
```

Every `open`, `stat`, or directory scan is one round trip to the
filesystem's server unless the client's own attribute cache can answer it
locally — the same cache `actimeo`/`nocto` tune, below. This model
reproduced the observed cold-start time on a real air-gapped deployment:
RTT ≈ 1.2 ms, and 2,427 path syscalls × 1.2 ms ≈ 2.9 s against an observed
~3 s cold `otto --version` — agreement at the one significant figure the
field observation itself carries, not a claim of three-digit precision.
Warm was closer to 1 s — about 830 effective round trips, since the client
absorbs most attribute lookups but not file reads or writes.

That 2,427 was the *pre-fix* framework-import cost, measured on a local-disk
dev VM (otto 0.9.0, CPython 3.10.20) with no projects discovered at all:

| Measurement | Before | After |
|---|---|---|
| `otto --version` syscalls, no projects | 2,427 | 592 |
| `otto --version` syscalls, 500-file project | 3,862 | 592 — project-independent |
| `otto --version` opens under the project tree | 553 | 0 |
| cache writes per `otto --version` | 1 | 0 |

Applying the cost model above, that syscall drop predicts the deployment's
warm `otto --version` moving from ~1 s toward ~0.3 s, and cold from ~3 s
toward ~1 s. The levers below are what get the rest of the way there, and
they stay worth tuning even after otto's own fixes: 592 path syscalls — the
`newfstatat` + `openat` rows in the Diagnose section's `strace -c` output,
below — is a floor against a 200-syscall bare-interpreter baseline (`%file`
there adds a handful of `readlinkat`/`faccessat`/`execve` on top), and every
one of them still pays `fs_RTT` if it lands on a network mount.

## Put otto's venv on local disk

**This is the highest-payoff lever, even when your project tree has to live
on NFS.** The bare-interpreter floor splits across two different things:
only 38 of its 200 syscalls touch `site-packages` at all — the rest are
interpreter startup, shared libraries, and the standard library, resolving
against the *base* interpreter, not the venv. Framework imports above that
floor — otto itself and its third-party dependencies — are the part that
lives in `site-packages`, so it's otto's own venv, specifically, that's
worth moving: if it sits on the same network mount as your data, each of
those imports becomes a network round trip; on local disk, each one is a
local stat costing microseconds instead of milliseconds. (A base
interpreter that is itself on a network mount — some netboot or
minimal-container setups do this — needs the same treatment, but that's a
separate disk to check, not the venv.) The project tree your commands
actually operate on can stay on NFS — that's a cost paid once per command
body, not a cost paid on every invocation before argv is even parsed.

## Verify `__pycache__` is writable, and use `PYTHONPYCACHEPREFIX` when it isn't

Python only skips recompiling a module from source if it can *read* a
matching `.pyc` — normally right next to the source, in `__pycache__`. A
pip- or uv-installed venv is already byte-compiled at install time, so its
own bytecode is usually there before otto ever runs; it's your **project's**
source tree, if any of it lives on the network share, that's exposed here.
If that tree is a read-only NFS export, or otto's process lacks write
permission there, nothing can ever write the missing or stale `.pyc`, so
every run recompiles from source: an extra parse stacked on the extra read,
paid every single time instead of once. Check writability once for your
deployment; if it's read-only, don't disable caching for it — redirect it
instead:

```console
$ export PYTHONPYCACHEPREFIX=/var/cache/otto-pycache  # local disk, persistent
```

Setting this stops Python from reading the adjacent `__pycache__` at all —
it looks *only* under the prefix from then on, so the very first run
recompiles everything into it even where valid `.pyc`s already sit beside
the source. The prefix therefore has to be a genuinely persistent location:
point it at tmpfs, or at a fresh container layer rebuilt on every start, and
you've bought a full recompile on every single run instead of avoiding one.

Every pytest session otto starts already does this: an `otto test` run, a
listing, a dry run, and the background collection behind a test-name TAB.
While a session runs, otto points `sys.pycache_prefix` at the workspace
home's `pycache/` directory, `$OTTO_HOME/<workspace key>/pycache/`
(`~/.otto/<hash8>-<slug>/pycache/` by default; see
[The workspace home](../cli/workspace-home.md)), so your test
files, and anything else first imported during the session, are compiled
there rather than into a `__pycache__` beside them. The prefix is set for
the session only and removed when it ends. If you export
`PYTHONPYCACHEPREFIX` yourself, otto uses your prefix instead. The reason is
correctness, not speed: a `__pycache__` appearing in a test directory moves
the directory's stat, and the test-name cache reads that stat as "a file
here was added or removed". The first run after upgrading compiles into the
new location once, and so does the first run after
[`otto cache clear`](../cli/cache/index.md#clear), which removes the
directory. Only the sessions are covered: your projects' init modules, which
otto imports when it starts, before any session, compile into a
`__pycache__` beside themselves unless you export `PYTHONPYCACHEPREFIX`.

## Keep `sys.path` short

Only **top-level** imports consult `sys.path` at all — a submodule resolves
through its parent's already-known `__path__`, never back through the whole
path again. For each top-level import, CPython's `PathFinder` walks the
`sys.path` entries in order, obtaining a per-directory `FileFinder` for each
one until it finds (and caches) the directory that has the module, and that
per-entry cost is bigger than a simple failed-lookup count suggests:
adding 10 existing-but-irrelevant directories to `sys.path` moved
`import otto.cli.main` from 1,489 to 2,629 path syscalls — **+1,140, about
114 per added entry** — while the ENOENT count stayed flat. Most of that
cost is `FileFinder` *successfully* revalidating an already-cached
directory listing with one `newfstatat` per top-level import, not a failed
lookup; a nonexistent directory, by contrast, is negative-cached by
`PathFinder` and costs nothing extra on a miss. Custom `pylib` directories
and stray `PYTHONPATH` entries are still worth trimming for exactly this
reason — each surviving entry is walked, and on success revalidated, by
every top-level import that isn't satisfied by an entry ahead of it.

## NFS mount options: `actimeo` and `nocto`

Both options tell the NFS client to trust its cached attributes longer
instead of re-validating them with the server on every access, and both cut
round trips substantially in exchange for the same thing: **staleness**.
`actimeo=N` caches file and directory attributes for `N` seconds; `nocto`
(no close-to-open) skips the revalidation NFS normally forces at `open()`.
State the tradeoff plainly to whoever administers the mount: if a peer edits
a file otto reads — a shared `lab.json`, a settings file, a test file someone
just pushed — otto may not see that edit until the attribute cache expires.
That's usually a fair trade for otto's own read-mostly startup path; it is
not something to reach for on a mount several people are actively editing at
once.

## `PYTHONDONTWRITEBYTECODE` is the wrong lever

It only suppresses the **write** described above — it never disables
*reading* a `.pyc` that already exists, and it does nothing for a venv
whose bytecode was already compiled at install time. What the write buys is
a **one-time** cost: paid once, the first time a module runs with no
matching bytecode cache, never again after. Setting
`PYTHONDONTWRITEBYTECODE` doesn't remove that cost — it turns it from
*pay-once* into *pay-on-every-run*, and only for the modules that would
otherwise have cached cleanly. On a network filesystem that is the wrong
trade in exactly the case it looks like it's helping. Leave bytecode
caching on; point it at local disk with `PYTHONPYCACHEPREFIX` (above) if
the source tree itself can't take the write.

## Diagnose which cost you're paying

Two commands, run against your own deployment, tell you which of the above
actually matters for you:

```console
$ python -X importtime -c "import otto.cli.main"
$ strace -c -e trace=%file $(which otto) --version
```

(`-e trace=%file` — a portable syscall class covering `open`/`openat`,
`stat`/`newfstatat`/`statx`, `access`/`faccessat`, and friends. Three of the
five call names spelled out individually — `stat`, `lstat`, `access` —
silently trace nothing on aarch64, where glibc emits
`newfstatat`/`faccessat` instead.)

`-X importtime` reports where import *time* goes, module by module — but it
charges a shared subtree entirely to whichever module happens to import it
*first*, and it cannot separate path-search cost from read-and-parse cost.
Use it to see **which modules load**, never to attribute their cost to a
particular importer — trimming what it blames for a shared subtree removes
nothing, because the next module down the list now imports it instead.
`strace -c` answers the question importtime can't: it gives a per-syscall
count for one invocation, and on a network filesystem each call is a round
trip, so the total is a direct proxy for `wall ≈ fs_RTT × path_syscalls`
above. Use it to see **where the syscalls actually go** — run it once
before a change and once after to confirm the change moved the number that
matters, rather than assuming it did.

(startup-cache-comparison)=

### Comparing with and without the cache

Count file operations, never wall clock:

```console
$ otto cache disable
$ strace -c -f -e trace=%file,getdents64 otto -h > /dev/null
$ otto cache enable
$ otto -h > /dev/null          # rebuilds the cache: the settings change made it stale
$ strace -c -f -e trace=%file,getdents64 otto -h > /dev/null
```

Compare the `calls` figure on the `total` row (`strace -c` prints to stderr,
so `> /dev/null` keeps the table visible). The import budget's reference
project gives the scale: the harness's measured baselines in
[`3.12.json`](https://github.com/ludachrish3/otto-sh/blob/main/tests/unit/import_budget/ceilings/3.12.json)
are about 3.3k file operations for `help_project`, a cold first run (no cache
yet, a full bootstrap that also writes one), against about 2.8k for
`help_project_warm`, a warm run. A cache-off run never writes the cache, so its
cost is at or below the cold figure. The gap grows with what your projects'
init modules import, since a cache-off run imports them every time.

## Startup follows the verb

Each command should pay only for its own verb: `otto host local exec`
imports the host code it runs, but not the SSH stack (`asyncssh`,
`cryptography`), `otto.coverage`, `otto.tunnel` or pytest, which other verbs
need. Three structural choices keep it that way.

- **Lazy packages.** `otto` and every one of its packages export their
  names through PEP 562; an `__init__` with nothing to export holds only its
  docstring. A `_LAZY_*` table maps each exported name to the module that
  defines it, a generic module-level `__getattr__` resolves a name from that
  table, `__dir__` answers from the table, a literal `__all__` serves star
  imports, and a `TYPE_CHECKING` block of the real imports is what `ty`, IDEs
  and Sphinx read. An `__init__` imports nothing else at module scope and
  defines no code of its own, which sits instead in a named submodule the
  table points at (`otto.env.manage`, `otto.kmodcov.library`). The exceptions
  are few: `otto`, `otto.logger`, `otto.config` and `otto.host.transfer`
  keep the eager imports they cannot work without (and `otto` the library
  `NullHandler` its `logging` import attaches), each an entry, with its
  reason, in [the lazy-init rule's allow-list](https://github.com/ludachrish3/otto-sh/blob/main/.ast-grep/rules/lazy-package-init-stays-lazy.yml).
  `from otto.host import LocalHost` imports `otto.host.local_host` and
  nothing else, and importing a submodule runs its package's table plus
  those allowed pieces. `tests/unit/test_lazy_packages.py` holds every
  package init to that shape and keeps each table and its `TYPE_CHECKING`
  block in step.

  The house shape, trimmed from `src/otto/monitor/__init__.py` (the smallest
  full example, and the one to copy):

  ```python
  from typing import TYPE_CHECKING

  if TYPE_CHECKING:
      from .collector import MetricCollector as MetricCollector

  # name -> the module that defines it, imported on first access.
  _LAZY_ATTRS: dict[str, str] = {
      "MetricCollector": "otto.monitor.collector",
  }


  def __getattr__(name: str) -> object:
      import importlib

      if name in _LAZY_ATTRS:
          return getattr(importlib.import_module(_LAZY_ATTRS[name]), name)
      raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


  def __dir__() -> list[str]:
      return sorted(set(globals()) | set(_LAZY_ATTRS))


  __all__ = ["MetricCollector"]
  ```

  The table's values take three shapes. Most packages map a name to a
  module-path string (`_LAZY_ATTRS`, as above), and the attribute of the
  same name is read from it. `otto` and `otto.config` map a name to a
  `(module, attr)` tuple (`_LAZY_EXPORTS: dict[str, tuple[str, str]]`),
  because an exported name may differ from, or live outside, the module
  that defines it (`otto.options` is `pydantic.dataclasses.dataclass`).
  `otto.logger` also keeps a module-valued `_LAZY_EXPORTS`, whose entries
  resolve to the submodule itself (`otto.logger.management`), beside its
  `_LAZY_ATTRS`.
- **Built-ins registered by reference.** A registry lists its built-in
  entries without importing any of them, and a lookup imports only the
  entry it names; see {doc}`subsystems/registries`.
- **The code-shape rule.** Every saving is structural, never conditional;
  the rule, and the import bans that keep a cut edge cut, are in
  [Contributing](../contributing.md#never-branch-on-import-state).

The `otto` command also switches off pydantic's plugin lookup, which would
otherwise open a file in every installed package; `PYDANTIC_DISABLE_PLUGINS`
under [Environment variables](../cli/environment-variables.md) says how
to turn it back on.

## What holds these numbers in place

The import budget, `scripts/import_budget.py`, measures **file operations,
never wall-clock**, for a table of CLI surfaces (`SURFACES` in the script).
`make profile` runs it with `--check`, and `tests/unit/import_budget/` runs the
same check under pytest, so it gates in CI too. Most surfaces run a real
command through the real console entry. The rest run a harness child
instead: the bare-import surface only imports `otto`, and the `--help`
surfaces measured without a project and the two bootstrap surfaces import otto
(the bootstrap ones also run the composition root) and resolve the command
without rendering help, so they measure only the import-and-dispatch path. Every surface runs in a
fresh subprocess with every `OTTO_*` variable and `OTTOPATH` stripped, a private, empty
`OTTO_HOME`, and, where the surface needs one, a generated project shaped like a
real one, so the count depends on otto and not on the machine's labs.

**The metric.** A file operation is any path syscall: the stat family, opens,
directory listings, link reads, access checks and execs (strace's `%file`
class plus `getdents64`). The harness runs the command under `strace -f` and
counts them across the **whole process tree**, child processes included,
because a program the command starts costs the same round trips: asyncssh's
import, for example, starts `ldconfig` to look for a library. Only
the kernel's virtual filesystems (`/proc`, `/sys`, `/dev`) are left out. Every
other path counts, since the harness cannot know which of your mounts are
remote. Each surface has two counters, and a TAB surface two more:

- **`file_ops`** is the whole count.
- **`workspace`** is the subset under the generated project and the surface's
  `OTTO_HOME`: what otto itself reads and writes there, plus the import
  system's probes of the project's lib directories.
- **`cache_read_bytes`** (TAB surfaces) is the bytes read through descriptors
  on files under `OTTO_HOME`, and **`cache_io_calls`** the read and write calls
  on them. An open is one file operation whatever the file's size, so a TAB
  that opened a record it does not need, or a record that grew, showed in no
  count: the harness also traces `read`, `write`, `pread64` and `pwrite64`
  with `strace -y`, which names each call's file, and counts those apart.

A TAB may start the completion refresher (a missing or due sub-cache). The
refresher, and everything it starts, is counted apart from the TAB: it is
named by the pid in its `refresher.json`, and the trace's `clone` calls say
what descends from it. The TAB's own count is gated; the refresher's is
printed beside it (`tracked_refresher_due` for the due TAB).

**Ceilings.** Each counter is gated by a ceiling: a recorded baseline plus
headroom. The baselines are stored per surface and per Python minor, in
`tests/unit/import_budget/ceilings/<major>.<minor>.json`, because each
interpreter's stdlib and import machinery are part of every count. The
counts that gate are taken in a venv holding only otto's runtime
dependencies, as a user installs it, never the dev venv (which venv, and
how it is built, is in
[Contributing](../contributing.md#the-import-budget)). A check reads only
the measured interpreter's file, and a gated surface with no baseline
there fails by name rather than skipping. The ceiling is
`max(int(baseline × 1.1), baseline + 5)`: 10% headroom, with a floor of five
operations so that the import system's one- or two-operation wobble (a
`FileFinder` re-listing a directory another process touched) cannot trip a
small counter. A surface may widen its own headroom, with a comment saying
why. The files store baselines, not ceilings, so changing the headroom needs
no regeneration.

- **Growing past a ceiling fails,** and the failure says what grew: the
  command's file operations grouped by where they landed (the workspace,
  each otto module, each site-packages package, the stdlib) and by child
  program, against the baseline's own breakdown. `+598 site:asyncssh (0 → 598)`
  names a dependency a verb should not load; `+12 process gcc (0 → 12)` a
  program it should not start.
- **Shrinking never fails.** When a counter measures under 0.8× its ceiling
  and more than five below its baseline, `--check` prints an advisory `NOTE`:
  the baseline is stale-high, and every later regression up to it would pass
  unseen until someone regenerates it.

**The release's delta.** A ceiling pins today's cost with 10 % of room, so
a surface can grow by a few operations a release and never trip it; the
release therefore also compares every surface, tracked ones included, with
the previous tag and stops on growth the committed approvals file does not
approve: per pull request in CI (the `import-budget` job) and in the release
(`make budget-delta`). The release judges every interpreter before its one
stop, which names the paths that moved and prints the complete approvals file
to commit (the file is described in
[the release process](../release_process.md#the-import-budget-delta); running
the delta, in [Contributing](../contributing.md#the-import-budget)).

**Gated and tracked surfaces.** A gated surface has baselines and is
enforced. A tracked surface (its key starts with `tracked_`) is measured and
printed in `make profile`'s table, and the test suite still checks that its
command exits as expected, but it has no baseline and no ceiling. A verb nobody has optimized
yet is tracked; it becomes gated when someone optimizes it and wants the win
pinned.

**TAB surfaces.** A TAB costs what the path that answers it costs, so the
budget gates one warm TAB surface per cost profile: each way the shim
validates its cache, and each kind of hand-over to the full CLI. A test fails
when a completion site maps to none of them. The surfaces, what each proves
about its path, and what stays unmeasured on purpose are on
{doc}`subsystems/completion` ("What a TAB costs, and how it is measured").

**Target ratios.** A ceiling pins today's cost; it does not say how low a
verb should go. A gated surface may also carry a `target_ratio`: its
`file_ops` may be at most that multiple of `otto --version`'s (the
`version_project` surface, an interpreter start plus the shim: the least any
command can cost), with both measured in the same run. A ratio survives a
dependency update that makes every import cheaper or dearer, because both
sides move together, so one target serves every interpreter. Each target is
derived from the largest ratio measured across the CPython minors otto
supported when it was set, rounded up to one decimal, plus 10%. A breach lists the surface's
largest groups and every child process. The current targets sit beside each
surface in `SURFACES`.

**The bytecode cache.** A module with no cached `.pyc` costs more file
operations than one with, so a count would otherwise follow whatever bytecode
the machine happens to hold. Deleting the in-tree bytecode, as a fresh CI
checkout lacks it (`uv` compiles none at install), once moved one surface
from 2,738 to 3,030 on unchanged code, over a 10% ceiling. The
harness therefore keeps its own cache at
`$XDG_CACHE_HOME/otto/import-budget-pycache` (`~/.cache/otto/import-budget-pycache`
by default, or the system temp directory when there is no home). Once per
process, before the first measurement, it compiles every module the measured
interpreter can import into that directory with
`compileall --invalidation-mode timestamp` (skipping what is already
current), and every measured command reads its bytecode from there through
`PYTHONPYCACHEPREFIX`, with bytecode writing off. Every measurement sees the
same warm cache, the steady state of any installation after its first run.
The cache mirrors each measured venv's paths (each checkout's
`.venv-budget/<minor>/`, and each side of the release's delta), about 60 MB
per interpreter per venv, and nothing prunes it; `make clean` does not
touch it. Deleting the directory is safe: the next measurement compiles it
again, which makes that first run slower. If the directory cannot be
written, the harness fails and names it rather than record cold counts.

strace is required. Without it the budget fails with an install hint instead
of skipping, because a guard that quietly measured less would pass the very
regressions it exists to catch.

The numbers before the per-verb work, in the old metrics and the new, are
recorded in
[`tests/unit/import_budget/measurements/before.md`](https://github.com/ludachrish3/otto-sh/blob/main/tests/unit/import_budget/measurements/before.md),
and the numbers after it, with the change per surface, in
[`tests/unit/import_budget/measurements/after.md`](https://github.com/ludachrish3/otto-sh/blob/main/tests/unit/import_budget/measurements/after.md).
How to run the budget and regenerate its ceilings is in
[Contributing](../contributing.md#the-import-budget).

## The cache's economics on a network filesystem

To measure what the cache saves on your own project, or to run without it,
see [Turning the cache off](../cli/cache/index.md#turning-the-cache-off).

A cache only pays for itself on a network filesystem if *reading* it
touches asymptotically fewer files than *rebuilding* it — otherwise you've
traded one round-trip cost for another with bookkeeping on top. otto's
completion cache is built around that constraint: it is a set of small
records, one per sub-cache, and a TAB opens only the few its words need
and stats nothing they were built from. Checking whether a record still
holds (a stat per file it was built from) happens in a background
refresher, at most once a minute per record, never on the keystroke.

That floor only holds if the records are reachable locally in the first place.
They live under `$OTTO_HOME` (default `~/.otto`), and on plenty of NFS
deployments `$HOME` sits on the very mount you're trying to get off of — at
which point each open is a network round trip like any other. See
[When `$HOME` is on NFS](#when-home-is-on-nfs) below for the measured cost
of that and the relocation experiment it motivates.
[`otto cache`](../cli/cache/index.md) (`info` / `clear` / `prune`) is the
management story for what accumulates under the home — worth knowing
precisely because `actimeo`/`nocto` (above) raise the odds of a stale
stat going unnoticed for longer.

So a warm `otto --help` costs the same however many files your projects
have: it opens the two records it lists (`registered` and `projects`). A
TAB opens the records its words need, and never more than a handful. A
test-name TAB in bash costs the same whatever the corpus size: it answers
from the names pytest last collected and stats only a handful of paths that
say the table is this venv's (its settings file, the installed packages'
directory). The pytest config files are inputs of the table's record,
checked with the test files. Checking every test file costs a stat per
file, so otto does it where that cost is paid anyway or off the keystroke:
in `otto test`'s own runs, which import test files regardless, and in the
background refresher, at most every ten minutes. The price is that a TAB can
offer names up to one check out of date; a run never does. The sub-caches,
their inputs and when each is rebuilt are described on
{doc}`subsystems/completion-cache`.

A record that can't be trusted for long is not trusted for long rather than
not written: the labs and hosts of a workspace whose host inventory can't
report a stable freshness fingerprint, or whose lab source is not
file-backed, are written with a five-minute TTL and rebuilt in the
background after it. `otto --version` touches neither the cache nor the
corpus, because there's nothing in either one worth opening a file for. The
cache is a lever that pays automatically when it can; it is never a tax
charged on invocations that can't use it.

That includes every ordinary command. Previously, every command checked the
cache after bootstrap, whether it read the cache or not, and imported every
project's test files to register suites. On otto's two fixture projects the check
was 431 of `otto host test1 exec whoami`'s path syscalls, and it grew by about
four syscalls per test file: 239, 2,239 and 8,239 at 0, 500 and 2,000 nested
test files, which is about 8 s per command at a 1 ms round trip. The test
files brought in pytest, about 125 of that command's 851 modules. Now an
ordinary command's completion-cache I/O is one `stat` of each of the two
records its bootstrap could fill (it writes one only when it is missing or
a day old), whatever the corpus size, and it loads no test file: only `otto test`'s pytest session imports them. On the import budget's generated
project (50 test files, CPython 3.10) the ordinary-dispatch surface went from 584
to 466 non-stdlib modules, from 118 to 20 stat calls inside the workspace, and
from 3,256 to 2,641 stat calls in total.

The rebuild itself got cheaper at the same time. It no longer costs a TAB
(the refresher pays it in the background), but it decides how soon a TAB
catches up. A rebuild used to stat each nested
test file about four times and list each directory five times. It then
walked the corpus once, for a static scan of the test names. Now it does not
read the corpus at all: test names come only from pytest's collections, so
between the budget's 50-file and 200-file projects a cold rebuild's workspace
file operations hold within five.

## When `$HOME` is on NFS

Everything above is about otto's own venv, your project tree, and
`sys.path` — filesystems you choose where to put. This section is about the
one otto puts things on for you: its own derived-state home, `$OTTO_HOME`
(default `~/.otto`), which is `$HOME` itself on plenty of real deployments —
the one directory you didn't get to relocate just by moving your checkout.

### The measured footprint

A warm `otto --help` touches the home exactly **three** times for an *empty*
home — no user `settings.toml`, no cached inventory backend, the same
configuration the import budget measures (see [What holds these
numbers in place](#what-holds-these-numbers-in-place)): a fresh
`OTTO_HOME` per surface. Those three: one `stat` of the cache's switch-off
sentinel (`completion.disabled`, absent while the cache is on), then one
`open` each of the two records the screen lists, `registered` and
`projects`. `otto --version` touches the home zero times, because it
[never opens the cache at all](#the-caches-economics-on-a-network-filesystem).
These touches are gated, not just measured: they fall in the import
budget's `workspace` counter, which covers every path under the surface's
`$OTTO_HOME` as well as inside the project (see [What holds these numbers in
place](#what-holds-these-numbers-in-place)). That counter is a ceiling, so it
bounds the home's touches rather than pinning each one. A warm TAB is the
same shape: the sentinel's `stat` and one `open` per record its words need,
five workspace operations in all for `otto <TAB>`. A cold invocation, with
no record to read, waits a bounded time for the refresher to build one, or,
for help, loads live.

That figure is a floor, not a ceiling for the home as a whole: the
refresher reads the user settings file and, with a configured, cached
`[inventory]` backend, content-hashes the stored snapshot against
`<home>/inventory-cache/<slug>.meta.json` ([snapshot
cache](../extend/inventory-backends.md#opting-into-the-snapshot-cache)),
the largest home-side read there is, and so does every command that
resolves the inventory. That is the adder an NFS-home operator most needs
to plan around; a TAB, which reads neither, does not pay it.

### Shared-home safety

Nothing here assumes the home has one machine to itself. otto is safe to
point several machines at the same NFS-mounted `$OTTO_HOME` because of how
the cache is written, checked and locked, not because of care taken at any
one site. How each piece works is on {doc}`subsystems/completion-cache`;
what matters for a shared home:

- **Each otto installation keeps its own records.** The sub-caches live in
  a directory named for the cache schema, the otto version and where otto
  is installed (`completion/v<schema>-<hash>/`), so two installations
  sharing a home (two releases, or two virtualenvs) never rebuild and
  overwrite each other's records. `otto cache info` shows which directory
  this otto reads; `otto cache prune` removes one once no otto has written
  to it for its age limit.
- **Inputs are compared by stat, not by content.** A record's inputs are
  each file's path, mtime and size — never its bytes. NFS mtime and size are
  server state: every client sees the same values for the same file (modulo
  the attribute-cache staleness `actimeo`/`nocto` already cover, above), so
  a check on one machine agrees with the build another machine made without
  either one re-reading the source files. (The one content-based link in
  the chain is a cached inventory backend's snapshot hash — a raw-byte
  sha256, not a stat — and it agrees cross-machine at least as well: see
  [Opting into the snapshot
  cache](../extend/inventory-backends.md#opting-into-the-snapshot-cache).)
- **Writes are atomic.** Every record and its inputs are written to a
  temporary file beside the target and `os.replace`d into place; a reader on
  any machine sees either the complete old record or the complete new one,
  never a partial write straddling the two. No reader takes a lock.
- **One refresher per workspace, across hosts.** The refresher's lock is a
  directory made by `mkdir`, atomic on every NFS version, so there is no
  lock daemon to wedge; a lock left by a refresher that died on another host
  is recovered after two minutes without a heartbeat
  ([The refresher lock, and what happens when a refresher
  dies](subsystems/completion-cache.md#the-refresher-lock-and-what-happens-when-a-refresher-dies)).
- **Clock skew between hosts is bounded**, never a rebuild on every TAB; the
  one edit it can hide (an NFS server clock behind the client's) waits for
  the 24-hour TTL
  ([What it can miss](subsystems/completion-cache.md#what-it-can-miss-and-for-how-long)).
- **Two machines with the same otto at the same path share records.** The
  directory name cannot tell apart two machines that each installed the
  same otto release at the same path (an identical `/opt/otto-venv` on each),
  so they share one directory. Their records track the site-packages
  directories at that path, whose contents (and so whose stats) differ from
  one machine to the other, so each rebuilds `registered` and
  the test tables after the other has, and a test-name TAB after the other's
  build collects the whole test tree again. Install otto at a different path
  on each, or give each its own `OTTO_HOME`, to avoid it.
- **Stale attributes on a source file delay a change, never corrupt the
  cache.** Under `nocto` or a high `actimeo`, a client can hold a source
  file's attributes past another machine's edit, so the check sees no move
  until the attribute cache expires; see [NFS mount
  options](#nfs-mount-options-actimeo-and-nocto) above. The cache's own
  24-hour TTL bounds it on the outside.

### Accumulation

None of the above shrinks the one cost that genuinely is NFS's fault:
nothing removes a workspace's cache directory on its own, and every distinct
`OTTOPATH` set a machine has ever run against leaves one behind
forever. Inspecting, clearing, and bounding that by age is
[`otto cache`](../cli/cache/index.md)'s job — see that page for `info`,
`clear`, `prune`, and the safety argument for why pruning can never touch
anything but the caches it names.

### The `OTTO_HOME` relocation experiment

If `$HOME` itself is the NFS mount, the three-touch *empty-home* floor above
is three network round trips no local lever removes — more once a settings
file or a cached inventory backend is in the mix, per the adders described
above. Pointing `OTTO_HOME` at local disk instead removes them outright:

```console
$ export OTTO_HOME=/local/disk/otto
```

Two things do not follow automatically from setting it:

- **User settings move with it, but the file itself doesn't.**
  `~/.otto/settings.toml` is read from wherever `OTTO_HOME` currently points,
  so the moment you relocate it otto looks in the new place — copy the file
  there yourself if you had one, or it reads as absent.
- **`env/` activation state moves too.** The orchestration virtualenv
  `otto env create` builds lives under the same per-workspace directory as
  the caches, so relocating `OTTO_HOME` means every workspace's `env/` has
  to be rebuilt at the new location; nothing carries an existing one over.

Both come down to the same thing: each machine pays one cold start per
workspace the first time it runs against the relocated home — a rebuilt
cache, exactly like any other cache miss, and, for a workspace that had one,
an `env/` that now reads as *absent* rather than rebuilt: nothing recreates
it automatically, so it stays gone until someone runs `otto env create` or
`otto env sync` again. That one-time cost, weighed against every round trip it
removes from every invocation after, is the evidence a dedicated cache-dir
option — splitting derived state out from under `$HOME` without relocating
`$HOME` wholesale — would need before it's worth building.
