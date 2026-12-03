# CLI Reference

*Reference.*

What is true of every `otto` command: how an invocation is shaped, the global
options and environment variables, and where a run writes its output. To start
from the task you have in mind, see {doc}`../tasks`.

`otto` is one command with fifteen subcommand groups. Each group has its own
page, and every subcommand of that group has a page under it.

```{raw} html
:file: ../_static/generated/termynal/help-otto.html
```

## Invocation

```text
otto [GLOBAL OPTIONS] COMMAND [SUBCOMMAND] [ARGS...]
```

## Global options

These options are available on every `otto` command:

| Option | Env var | Default | Description |
| ------ | ------- | ------- | ----------- |
| `--lab, -l` | `OTTO_LAB` | *(required)* | Lab name(s); combine several with `+` (e.g. `tech1+overlay`) |
| `--xdir, -x` | `OTTO_XDIR` | `$OTTO_HOME/otto-xdir` | Output directory for logs and artifacts (created if missing) — see [Output directories](#output-directories) |
| `--include-projects, -I` | | | Force these projects active for this invocation, overriding lab inference — see {doc}`projects` |
| `--exclude-projects, -E` | | | Switch these projects off for this invocation, overriding lab inference — see {doc}`projects` |
| `--field / --debug` | `OTTO_FIELD_PRODUCTS` | `--debug` | Install each product's field or debug variant — a `[[products]]` entry's `variant`; see {ref}`product-variants` |
| `--log-days` | `OTTO_LOG_DAYS` | `30` | Number of days to retain logs |
| `--log-level` | `OTTO_LOG_LEVEL` | `INFO` | Logging level: `DEBUG`, `INFO`, `WARNING` (or `WARN`), `ERROR`, `CRITICAL` (or `CRIT`), in any case; any other value is a usage error (exit 2) |
| `--rich-log-file / --no-rich-log-file` | `OTTO_LOG_RICH` | `--no-rich-log-file` | Rich formatting in log files |
| `--show-time, -t` | | `False` | Show per-line timestamps on the live console (log files are always timestamped) |
| `--dry-run, -n` | | `False` | Validate, print what would run, and exit 0 **before the command body runs**. Never runs a command on any device — see {doc}`dry-run` |
| `--probe` | | `False` | With `--dry-run`: open a connection to each host the command names and report reachability. A connection only — never a command |
| `--holder USERNAME` | | current user | Check reservations as USERNAME instead of the current user |
| `--skip-reservation-check, -R` | | `False` | Bypass the reservation check entirely (emergency use only) |
| `--list-labs` | | | List the labs each project applies to and exit |
| `--list-hosts` | | | List the host IDs this run may target in the loaded lab and exit — see {ref}`project-scope` |
| `--list-products` | | | List the products the projects declare; with `--lab`, which hosts each lands on — see {ref}`list-products-flag` |
| `--list-tools` | | | List the dev tools the projects declare; with `--lab`, which hosts each lands on — see {ref}`list-products-flag` |
| `--show-lab` | | | Print the lab as a tree (each targetable host's id, kind, address, transports and products, then the links among them) and exit |
| `--lab-depth` | | `0` | How many levels of the `--show-lab` tree open: `1` = host ids and kinds, `2` = also their details and the links (`0` = all) |
| `--version` | | | Show version and exit |
| `--install-completion` | | | Install shell completion and exit |
| `--show-completion` | | | Print shell completion script and exit |
| `-h, --help` | | | Show help and exit |

```{important}
**Option placement matters.**  Global options (including `--lab`/`-l`) must
appear **before** the subcommand — they are parsed by the top-level `otto`
command, not the subcommand.  For example:

- ✅ `otto --lab my_lab run deploy --debug`
- ❌ `otto run deploy --debug --lab my_lab`

The same rule applies to `--dry-run`, `--xdir`, `--log-level`, and every
other option listed above.  Subcommand-specific options (like `--firmware`
for `otto test`, or `--interval` for `monitor`) go **after** the subcommand.
Placed after the subcommand, a global option is rejected with a message that
says so: `otto test -x dir` fails with "`-x` is a global option; global
options go before the subcommand: `otto -x ... test`".
```

## Selecting a lab

Almost every command needs a lab. Name it with `--lab`/`-l`, or set `OTTO_LAB`
once and leave it out of the command line.

(combining-labs)=

### Combining labs with `+`

Combine lab names with `+` to merge them:

```bash
otto --lab lab_a+lab_b test TestDevice
```

Hosts from all labs are merged into a single lab named `lab_a+lab_b`.  [If two
labs define the same host ID, the later lab's definition
wins](../configuration/lab/inventory-references.md#when-two-declarations-are-one-machine).
`+` is the same operator the `Lab` objects themselves use to merge.

### Inspecting what a lab holds

```bash
otto --lab my_lab --list-labs      # list the labs each project applies to
otto --lab my_lab --list-hosts     # list host IDs in the loaded lab
otto --lab my_lab --show-lab       # the lab as a tree; --lab-depth 1 shows host ids only
```

`--list-hosts` needs `--lab`. Both listings show only the hosts this run may
target: a lab host no declared project targets is left out of `--list-hosts` and
of the `--show-lab` tree, along with every link that touches it
({ref}`project-scope` says what is targetable). `--show-lab` draws the lab as a
tree, contacting no host:

```text
╭─────────────────────────────────────────╮
│ lab my_lab                              │
│ ├── router1  UnixHost                   │
│ │   ├── address: 10.0.0.1               │
│ │   ├── transports: ssh, sftp           │
│ │   └── products: agent.tar.gz, kcov.ko │
│ ├── dut1  UnixHost                      │
│ │   ├── address: 10.0.0.2 (via router1) │
│ │   └── transports: telnet, nc          │
│ ├── local  LocalHost                    │
│ │   └── address: this machine           │
│ └── links                               │
│     └── ab  router1:eth1 <-> dut1  udp  │
╰─────────────────────────────────────────╯
```

Every lab also holds `local`, the built-in host for the machine otto runs on;
commands address it by its ID, `local`. A hop host is reached first, on the way to the
host behind it.

(listing-labs)=

### What `--list-labs` shows

`--list-labs` prints one panel per project, listing the labs that project's
sources declare **and that its `[project]` `lab_patterns` admit**
({ref}`project-scope`).  A lab the patterns do not match is not shown, with no
marker or count; a project that declares no `[project]` table lists every lab its
sources declare.  otto asks every source, once, whether each lab can be
loaded now: the same question `--lab` asks before it loads, so the listing and
a load agree on which labs are unavailable.  A panel's rows are:

- `• bench`: the lab is declared and available.
- `• bench — unavailable: rack B is being recabled`: the lab cannot be loaded
  now.  Its last declaration marks it unavailable
  ({doc}`../configuration/lab/files-and-membership`), or a source whose scope
  holds it failed.  `--lab bench` fails with the same reason
  ({ref}`source-failure-scope`).
- `⚠ source my_project/cmdb unavailable: connection refused`: one of this
  project's scoped sources failed when asked.  The labs in its scope show as
  unavailable.
- `⚠ no lab listed: lab_patterns (bench) in this project's .otto/settings.toml
  match no lab any source declares`, in yellow: the project's `lab_patterns`
  match no lab that any project's sources declare, which is not an expected
  configuration.  It is judged over the whole listing, so a project whose labs
  another project's sources declare does not get it, and it is withheld while a
  source is unavailable or the sources are listed one project at a time, when
  the missing lab could be one that failed to load.
- `its labs come from another project's lab sources`, dim: the project's own
  sources declare no lab it applies to, but its `lab_patterns` match a lab
  another project's sources declare.

A lab declared by two projects shows in both panels, with the status of its
last declaration.

When the listing cannot ask every source together (a source cannot be built,
or a source without a scope fails), each project is listed on its own
instead.  A project whose own sources fail shows `⚠ host source unavailable:`
and the error in place of its labs, and the other panels still list theirs.

Listing builds an inventory only when a source needs one to answer.  The
built-in `json` source never does, so a broken inventory declaration does not
change its rows; `--lab` reports it.

A listing promises a lab's status, not a successful load.  A lab listed as
available can still fail to load: a referenced inventory may be down, or its
data may not validate.

Each project's sources are listed with that project's own OS profiles, as if
it were the only project.  `--lab` builds every source with the profiles of
every selected project.  A custom backend whose labs depend on the profiles
can therefore load a lab with `--lab` that its project's panel does not list.

(list-products-flag)=

### Inspecting products and dev tools

`--list-products` and `--list-tools` print a table of the products or dev tools
your projects declare in {doc}`../configuration/declared-products-tools`. Neither
contacts a host, and neither is lab-gated: they work with or without `--lab`.
Only the projects that take part are listed, and with `--lab` only on the hosts
this run may target; {ref}`project-scope` says who and what that is, and what the
dim `no lab selected` line means.
A narrow terminal folds long cells onto more lines rather than cutting them
(see `COLUMNS` under [Environment variables](#environment-variables)).

Without `--lab` the table is what the projects **declare** — one row per
`[[products]]` (or `[[dev_tools]]`) entry, in project then declaration order, with
the entry's host selector under `match` (`any host` when it has none):

```bash
otto --list-products
```

A project that also registers a code provider
({func}`~otto.host.product.register_product_provider`) gets one line after the
table, because what a provider supplies depends on the host and is only known
once a lab is loaded.

With `--lab` the table is what each host **gets**: one row per distinct
product, the hosts that carry it, and where its artifact is staged. The
`stage dir` is the entry's declared `stage_dir`, else the host's
`default_dest_dir`, else `login home` (the directory the login user lands in,
which otto does not look up for a listing). A product a provider built shows
`code (<ClassName>)` as its kind. Whatever was left out is listed after the
table with its reason:

```bash
otto --lab my_lab --list-products
```

```text
                                               products in lab my_lab
╭───────┬─────────────────────┬─────────┬──────────────┬──────────┬──────────────┬────────────────────┬────────────╮
│ name  │ kind                │ variant │ instrumented │ project  │ hosts        │ artifact           │ stage dir  │
├───────┼─────────────────────┼─────────┼──────────────┼──────────┼──────────────┼────────────────────┼────────────┤
│ agent │ shell               │ any     │ unknown      │ project1 │ test1, test2 │ build/agent.tar.gz │ /opt/stage │
│ kcov  │ kmod                │ any     │ yes          │ project1 │ test1        │ build/kcov.ko      │ login home │
│ probe │ code (ProbeProduct) │ any     │ unknown      │ project2 │ test3        │                    │            │
╰───────┴─────────────────────┴─────────┴──────────────┴──────────┴──────────────┴────────────────────┴────────────╯
not used in this lab:
  fw (embedded, project2): no host matches
```

The reasons an entry is not used are `no host matches`, `outside <project>'s
[project] scope` (the project takes part only because `-I` names it, and its
`[project]` table does not target any host of the lab; see
{ref}`project-scope-required`), `variant 'field' (run is debug)` (see
below), and `shadowed by an earlier entry named '<name>'` — the first entry
with a name wins on a host. A provider product whose name a declared entry
holds is not listed at all: the lab refuses to load, naming both
({ref}`one-definition`).

Two more columns answer, from the otto machine alone, what a debug build is
for: `variant` is the entry's `variant` (`any` when it has none, and for
every provider product — a provider decides per run), and `instrumented` is
whether the artifact on disk carries coverage instrumentation — `yes`, `no`,
`unknown` (an archive the scan cannot see inside, or a code product that does
not say) or `missing` (the artifact is not built). An entry passed over for
its variant reads `variant 'field' (run is debug)` under *not used*.

Both listings answer from local configuration and files present on this
machine: the projects' settings, the lab's data, the artifacts' bytes. Neither
opens a connection, runs a command, or needs the bed to be up. What is
installed *right now* is `otto run status`'s question
({doc}`run/defaults`), and the counters are `otto cov`'s.

## Environment variables

Most environment variables below back a global option; where one does, the
flag always wins when both are present.  `OTTOPATH`, `OTTO_HOME`,
`OTTO_TEARDOWN_DEADLINE`, `OTTO_INIT_TIMEOUT`, `OTTO_SSH_DEBUG`,
`PYDANTIC_DISABLE_PLUGINS` and `COLUMNS` have no flag.

| Variable | Backs | Notes |
| --- | --- | --- |
| `OTTO_LAB` | `--lab` / `-l` | Combine several with `+` |
| `OTTO_XDIR` | `--xdir` / `-x` | Defaults to `$OTTO_HOME/otto-xdir` |
| `OTTO_FIELD_PRODUCTS` | `--field` / `--debug` | |
| `OTTO_LOG_DAYS` | `--log-days` | |
| `OTTO_LOG_LEVEL` | `--log-level` | |
| `OTTO_LOG_RICH` | `--rich-log-file` | |
| `OTTOPATH` | *(no flag)* | The project roots under test. Required when a development project is under test. See [Projects, project roots and OTTOPATH](../overview.md#projects-project-roots-and-ottopath) |
| `OTTO_HOME` | *(no flag)* | otto's user-level home; defaults to `~/.otto`.  Holds one workspace home per `OTTOPATH` set, and `otto-xdir/`, the default run tree — see [The workspace home](#the-workspace-home) |
| `OTTO_TEARDOWN_DEADLINE` | *(no flag)* | Seconds an interrupted command's graceful cleanup may run before it is abandoned; defaults to `10`; read when a run is prepared (the CLI, `open_context`, library `run_tests`). Outside them, the readers of this deadline (`run_command`, `sync_phase`, `compensate`) use 10 s, while a hand-built context's `ctx.sweep_loop(...)` without `deadline=` waits for every close — see {doc}`../architecture/lifecycle` |
| `OTTO_INIT_TIMEOUT` | *(no flag)* | Seconds a newly opened shell has to answer otto's readiness probe, for every host without its own `init_timeout`; replaces the default of `10` (`15` on an embedded host). What it accepts and what beats it: [Shell readiness timeout](../configuration/host-options.md#shell-readiness-timeout) |
| `OTTO_SSH_DEBUG` | *(no flag)* | asyncssh's own debug level, `1`..`3`; `2` prints the offered and chosen key-exchange, host-key, cipher and MAC lists under `--log-level DEBUG` (a valid value also lifts otto's own `asyncssh` logger floor to `DEBUG`); `3` logs raw packets, passwords included — see [Legacy SSH servers](../configuration/settings.md#legacy-ssh-servers) |
| `COLUMNS` | *(no flag)* | The width otto's help, tables and on-screen log lines render at (log files render at a fixed width, whatever `COLUMNS` is). Unless you set a usable value (a positive whole number), the CLI sets `COLUMNS` for its run: to your terminal's launch-time width when stdout is redirected but stdin or stderr is still a terminal, else to 200 when no terminal is attached. An unusable value is dropped. Every process the CLI starts inherits it, including the tests `otto test` runs in-process. A usable value you set is always kept; to keep 80 columns in your own tests, set `COLUMNS=80`. Importing otto as a library leaves it alone. A login's remote terminal still follows your real terminal's size. A narrow width folds table cells instead of ending them in "…" (a space on a fold, or a double-width character in a narrow cell, can still be dropped), and a path otto prints on its own line is never wrapped. One exception, with forced color and `TERM=dumb`, is described under the table |
| `PYDANTIC_DISABLE_PLUGINS` | *(no flag)* | pydantic's own switch, which the `otto` command sets to `__all__` when you have not set it. Looking for pydantic plugins opens a file in every installed package on the first model build, a network round trip each when the venv is on NFS, and otto uses no pydantic plugins. It covers everything in the process, including the tests `otto test` runs in-process, and every process otto starts inherits it (a host command on `local`, a subprocess of a test). To use pydantic plugins, set it to the empty string (`PYDANTIC_DISABLE_PLUGINS=`); any value you set is kept. Importing otto as a library leaves it alone |

The `COLUMNS` exception: when output is forced to a terminal and `TERM` is
`dumb` or `unknown`, Rich renders 80 columns unless `LINES` is also set to a
number. The forcing variables are `FORCE_COLOR` or `TTY_COMPATIBLE=1`, and, for
otto's help and error output, `PY_COLORS` or `GITHUB_ACTIONS`.

## Shell completion

Setting it up is in {ref}`enabling-tab-completion`.

After `otto --install-completion`, tab completion covers the dynamic,
otto-specific values a static shell script couldn't know: test and
instruction names, host ids and their per-class verbs, transfer/term
backends, reservation usernames, and `--lab` names, `+`-combined lists
included.  It is served
from a cache in [the workspace home](#the-workspace-home), so a keystroke
answered from the cache never runs your init modules or test code. A TAB that
finds the cache missing or out of date runs them once, to rebuild it, and the
TABs after it are fast again; ordinary commands never read or rebuild the
cache ({doc}`../architecture/subsystems/completion-cache`).

Completion, like help, offers only what the projects taking part contribute,
as `-l` (or `OTTO_LAB`), `-I` or `-E` decides them; what is left out, and how
to bring it back, is in {ref}`project-scope-help`.

When every file and directory the entry depends on still stats the same as
when it was written, the `otto` console script answers straight from that
cache, without loading otto's CLI.  Any TAB that check can't answer runs the
full path instead.
The candidates are the same either way: the fast path is only faster, never
a different or a shorter list.

`otto test`'s test names complete one per word, by base name, from what
pytest collected, dynamically generated tests included. The first test-name
TAB in a workspace waits once for a bounded collection; after that a TAB
answers at once from what pytest last collected, and changes to your test
files are picked up by a background check at most every ten minutes, or at
once by any `otto test` run or listing (see
[Tab-completing names](test/selection.md#tab-completing-names)).
[`otto cache clear`](cache/index.md) drops the cache if it ever goes stale.

For every other value, after a successful check the script leaves a marker
beside the cache and trusts it for sixty seconds, so a burst of TABs costs
one check; an edit inside that minute can be missed by at most that minute.
On NFS the client's attribute cache can delay a change by a few seconds more.  A couple of other
small, known gaps between the shim's answer and the framework's are listed
next to the window on
{doc}`the architecture page <../architecture/subsystems/completion>`.

What hands over: any shell but bash, tunnel ids, remote paths, a `tunnel add
--hosts` list past its first comma, a value written onto a flag that takes
none (`otto --debug=x <TAB>`), an inventory backend that cannot report
which files it read, a test name or marker for a project whose test-names cache must
first be collected whole (the first time, for instance), and any entry
[`otto cache info`](cache/index.md#info) reports as `handing over`.

`-m`/`--markers` completes marker names inside an expression (`smoke and not
(sl<TAB>`), from the same collection test names use: every marker pytest
registered (declared in a config file, by a conftest or a plugin) or saw
applied to a test, plus otto's own.

Host verbs complete per host: `otto host <id> <TAB>` offers the verbs of that
host's class (from its `os_type`), warm or cold.

### Remote path completion

`otto host <HOST_ID> get` completes its source paths **on the remote host**,
and `otto host <HOST_ID> put` completes its destination the same way —
directories only, because that is the only thing a destination can be.  Every
other path on those commands is local, and your shell completes it as usual.

```console
$ otto --lab my_lab host dut1 get /var/log/<TAB>
/var/log/dmesg  /var/log/journal/  /var/log/syslog
```

Directories come back with a trailing `/`, so the next TAB descends into them.
Dotfiles appear only once the fragment you typed itself starts with `.` (the
usual shell convention), and a TAB with nothing typed lists the remote home
directory.  Completion resolves the same host the command would, honouring
`--hop` and `--term`, so it needs a lab selected (`--lab` or `OTTO_LAB`) just
like the command does.

Remote completion is narrow, and where it can't answer it stays
**silent** — a TAB never prints an error onto your prompt.  It offers nothing
when:

- **the host isn't reached over SSH.**  Serial and telnet hosts complete no
  remote paths in this release.
- **you don't hold the lab's reservations.**  The same required-resource set
  the command itself checks is verified *before* any host is contacted, and
  `-R` / `--skip-reservation-check` does **not** bypass it.  See
  {doc}`reservation/index`.
- **the listing didn't come back in time.**  The remote `ls` runs under a hard
  two-second budget; a slow or wedged host costs you the suggestions, not your
  prompt.
- **the directory can't be listed** — it doesn't exist, or you can't read it.
  A failed listing is never remembered, so fixing the cause and pressing TAB
  again asks the host afresh.

Two short-lived caches keep repeated TABs quick: a directory listing is reused
for 45 seconds per host and directory, and the reservation answer for up to
two minutes — less when a booking of yours starts or ends sooner, since
crossing a booking edge invalidates it immediately (see
[Reservation times](reservation/windows.md)).
Both live in `remote_completion_cache.json` in [the workspace
home](#the-workspace-home), beside the main completion cache, and
[`otto cache clear`](cache/index.md) deletes both files.

The cached reservation answer is read by tab completion and by nothing else —
see {doc}`reservation/windows` for what the booking times every backend
reports are used for.

(invocation-output-directory)=
## Output directories

Most commands create a per-invocation output directory under the xdir
before the command body runs; the run's log files and artifacts are
written there, and the path is printed at the end of the run
(`Output directory: ...`). Every run's directory sits under its command's
directory in the xdir:

```text
<xdir>/<command>/<timestamp>[_<subcommand>]/
```

The xdir is `--xdir` (or `OTTO_XDIR`), created if it is missing. Without
either it is `$OTTO_HOME/otto-xdir` (`~/.otto/otto-xdir` by default), one tree
for every project you run, outside them all. Library calls with no output
directory of their own write into the same tree — see
[Where a library call writes its output](../extend/python-library.md#where-a-library-call-writes-its-output).
To keep a run's output in the project instead, pass `--xdir .`: the runs then
land in `./test/`, `./host/` and so on, beside the project's own files, so add
a line to the project's `.gitignore` (and to its `.dockerignore` if it builds
images with the project root as the context) for each command directory you
run, such as `/test/` or `/run/`.

- `<command>` is the top-level subcommand (`run`, `test`, `host`, ...)
  and `<subcommand>` is the leaf — the instruction name or {doc}`host verb <host/index>`.
  Commands with no distinct leaf (`test`, `monitor`) omit the suffix:
  `test/<timestamp>/`.
- `<timestamp>` is UTC with millisecond precision
  (`YYYYMMDD_HHMMSS_mmm`), so directories sort chronologically.
- Hyphens in command names become underscores (`write-file` →
  `write_file`).
- Every run directory otto creates holds an empty marker file, `.otto-run`.
  Log retention (`--log-days`) deletes a directory only when it has a run's
  name AND that marker and is older than the limit, so a project's own
  `test/20200101_000000_000/` under `--xdir .` is never touched. It never
  follows a symbolic link, and an entry it cannot read is skipped. Run
  directories made before otto wrote the marker (including any old
  `otto-output/` tree) carry none and are never pruned: delete them by hand.

Read-only commands create no directory: `otto reservation`, `otto inventory`,
`otto schema`, and `otto init` opt out entirely, as do `otto cov clean` and
read-only {doc}`host verbs <host/index>` such as `ls`, `exists`, `read-file`,
`is-installed`, and `is-uninstalled`.  `otto cov get` and `otto cov report` both write into it —
`get` retrieves counters and stages them there, and `report` (absent an
explicit `--dir`) renders its HTML report to `cov_report/` underneath it, the
same as `otto test --cov-report`.  Third-party commands control this with the
`output_dir=` flag at registration — see
[Metadata](../extend/extending-cli-reference.md#metadata).

(run-tree)=
### Inside a run directory

Everything a run writes that belongs to a *host* or to a *product* lands at
one documented path.  The `logs/` and `cov/` subtrees below are the contract,
and they share one shape below `<kind>/<host_id>/`:

```text
<run>/
  .otto-run                            the marker: otto made this run directory
  logs/<host_id>/<product>/product/    each product's own get_logs output
  logs/<host_id>/<product>/debug/      that product's debug_log_globs haul
  logs/<host_id>/debug/                the host's own debug_log_globs haul
  cov/<host_id>/<product>/             .gcda at their paths under cov_dir,
                                       board.info, board.resolved.info,
                                       capture.json or capture.failed
  cov/.otto_cov_meta.json              what the collection recorded: tier,
                                       commit, source roots, toolchains
  cov_report/                          the rendered HTML report
  <module>/[<Class>/]<test>/           one directory per test (otto test)
```

- `<host_id>` is the host's otto id; `<product>` is the product's `name`.
- A product's name must be a single path segment: no `/`, `\` or NUL inside
  it, and not `.` or `..` — a dot *within* a name (`agent.v2`) is fine.
  `debug` is **reserved**, because it names a sibling directory of the
  product directories under `logs/<host_id>/`.  A bad name is refused when
  settings or lab data load, never at first write.
- **The two subtrees differ in when they appear.**  Log retrieval lays out
  the host's `debug/` shell and each product's `product/` and `debug/`
  shells before it calls any hook, so an empty `debug/` means "nothing
  matched", not "nothing ran".  The coverage side is the opposite: a product's directory is
  created only once counters are known to exist, and a failed transfer takes
  the half-filled directory back out — so a missing `cov/<host_id>/<product>/`
  means nothing was retrieved.  {ref}`coverage-run-tree-product` says what
  each file in it is.

`cov_report/` and the per-test directories are the run dir's other tenants:
the report renderer writes the first, and the second mirror each test's
pytest ID — see [Where a run's files go](test/index.md#where-a-runs-files-go).

`<run>` is the per-invocation output directory above, unless a caller passes
an explicit destination: `dest=` on the log verbs, or `--cov-dir`, which
names a run directory and stages coverage into its `cov/`.

## The workspace home

Three directories carry the `.otto` name, and each holds exactly one kind of
thing:

- a project's `.otto/` holds **source config** — `settings.toml`, coverage
  overrides, the schemas `otto init` scaffolds.  Committed, shared by the team.
- the xdir holds **run outputs** — the per-invocation directories above; by
  default `$OTTO_HOME/otto-xdir/`.
- the **workspace home** holds everything otto derived and can rebuild.

The third is otto's user-level home (`~/.otto`, relocatable wholesale with
`OTTO_HOME`), sharded by *workspace* — the normalized `OTTOPATH` set — so
one directory serves every invocation against the same projects, from wherever
you run them:

```text
~/.otto/
  <hash8>-<slug>/                   # the workspace home
    completion_cache.json
    remote_completion_cache.json
    pycache/                        # bytecode of what otto's pytest sessions import
    pytest-cache/                   # pytest's cache for otto test runs
  otto-xdir/                        # the default xdir: run outputs, not derived state
  tls/                              # a convention, not derived state — see below
```

`<hash8>` is the first eight hex digits of a SHA-256 over the workspace's
resolved paths, so two different workspaces never share a directory, even
when their directories share basenames. `<slug>` is those basenames joined
with `-` and normalized, cut to 40 characters.

`pycache/` and `pytest-cache/` exist so that otto's pytest sessions write
nothing into your project: every pytest session otto starts (a run, a listing, a
dry run, or the background collection behind a TAB) writes the bytecode of
what it imports under `pycache/` (unless you set `PYTHONPYCACHEPREFIX`, which
otto uses instead), and a run keeps pytest's cache in `pytest-cache/` rather
than a `.pytest_cache/` in pytest's rootdir. That covers the sessions, not
all of `otto test`: your project's init modules, which otto imports when it
starts, compile into a `__pycache__` beside themselves as any Python module
does, unless you set `PYTHONPYCACHEPREFIX`; and a run's output directory is
in the xdir, `$OTTO_HOME/otto-xdir` unless you choose another
([Output directories](#output-directories)).

Everything under a workspace home is derived, so the whole directory is
disposable — delete it and otto rebuilds what it needs on the next run.
`OTTO_HOME` moves all of it at once.

Two things under the home are not derived state: `otto-xdir/` and `tls/`
(below). `otto-xdir/` holds your runs' logs and artifacts. No `otto cache`
command and no environment rebuild touches it (a workspace key starts with eight hex digits, so it can
never be `otto-xdir`); only `--log-days` retention prunes it, inside itself.

Nothing here shrinks on its own: every distinct `OTTOPATH` set gets its
own workspace directory, and none is ever removed automatically.
[`otto cache`](cache/index.md) is how you inspect, clear, and bound that
growth — see {doc}`../architecture/startup-performance` for what it costs to keep this
home on a network filesystem instead of local disk.

`tls/` is the other exception, and on both counts.  otto never creates it and never
rebuilds it: it is the conventional per-user location a committed
`[monitor]` table points its `tls_cert` / `tls_key` at (see
{doc}`monitor/serving`).  Those settings spell the path `~/.otto/tls/`
literally, so they follow `$HOME` — setting `OTTO_HOME` relocates otto's
derived state and leaves them where they were.

```{note}
The completion caches used to live under `$OTTO_XDIR/.otto/`, one copy per
directory you invoked otto from.  There is no migration, because a cache is
rebuilt on demand: stale `$OTTO_XDIR/.otto/completion_cache.json` and
`remote_completion_cache.json` files have no remaining reader and may be
deleted by hand.
```

## Exit codes

Every command derives its exit code from the {class}`~otto.result.Result` it
returns:

| Outcome | Exit code |
| --- | --- |
| Success (including `Status.Skipped`) | 0 |
| `Status.Failed` | 1 |
| `Status.Error` | 2 (Click also uses 2 for usage errors) |
| `Status.Unstable` | 3 |

`otto test` is the one command that reaches `Status.Unstable` without a
`Result`: a repeated run whose pass rate is below its `--threshold` exits 3,
and nothing else in `otto test` does (pytest's own code 3, an internal error in
pytest or a plugin, is reported as 2). The rule is under
[Repeating a test](test/index.md#repeating-a-test).

Commands that run something on a host are ssh-like instead: they exit with the
remote command's own return code, or 255 when the command never ran because the
connection failed. Whether that exit code, and the command's output, mean the
same on every kind of host is answered on {ref}`Command contracts <command-contracts>`.

The setup checks, `otto link check` and `otto tunnel check`, exit by their
verdicts instead: see {doc}`check-verdicts`.

## Commands

| Command | What it does |
| --- | --- |
| [`otto init`](init.md) | Scaffold a new otto project, or validate an existing one |
| [`otto env`](env/index.md) | Build and maintain this workspace's orchestration environment |
| [`otto host`](host/index.md) | Run commands and transfer files on the lab hosts in this run's scope |
| [`otto cache`](cache/index.md) | Inspect, clear, and prune otto's per-workspace caches |
| [`otto run`](run/index.md) | Run a registered instruction on the lab |
| [`otto test`](test/index.md) | Run your projects' pytest tests by name or marker |
| [`otto docker`](docker/index.md) | Build images and deploy use-case stacks on docker-capable lab hosts |
| [`otto link`](link/index.md) | Inspect and impair the lab's **static** links — the edges that already exist |
| [`otto tunnel`](tunnel/index.md) | Create, list and remove host-resident tunnels — paths that do not exist until you build them |
| [`otto monitor`](monitor/index.md) | Launch an interactive performance dashboard |
| [`otto cov`](cov/index.md) | Collect coverage from the lab and render reports |
| [`otto reservation`](reservation/index.md) | Inspect and verify lab reservations |
| [`otto inventory`](inventory/index.md) | Inspect, export and diff the configured host inventory |
| [`otto lab`](lab/index.md) | Inspect what the lab sources make of their files: print a Jsonnet entry's rendered document |
| [`otto schema`](schema/index.md) | Export JSON Schema for `lab.json`, `settings.toml`, reservations and the inventory file |

Reach for `otto link` to shape a path that already exists, and `otto tunnel`
when you need one that does not.

```{toctree}
:caption: Topics
:hidden:

dry-run
projects
check-verdicts
known-good
```

```{toctree}
:caption: Commands
:hidden:

init
env/index
host/index
cache/index
run/index
test/index
docker/index
link/index
tunnel/index
monitor/index
cov/index
reservation/index
inventory/index
lab/index
schema/index
```
