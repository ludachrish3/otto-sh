# Selecting a lab

*Reference.*

Name the lab a command runs against, combine several labs into one, and see
what a lab holds before you run anything. For every root option, see
{doc}`global-options`.

## Naming the lab

Almost every command needs a lab. Name it with `--lab` (`-l`) before the
subcommand:

```console
$ otto --lab example_lab host local exec "echo hi"
```

To stop typing it, set `OTTO_LAB` once in your shell. The flag still wins
when you give both:

```console
$ export OTTO_LAB=example_lab
$ otto --list-hosts

• example-device
• local

$ otto --lab other_lab --list-hosts
```

A command that needs a lab and gets none stops with a usage error (exit code
2):

```console
$ otto host local exec uptime
Error: Missing option '--lab' / '-l' (env var: 'OTTO_LAB'). See otto --list-labs.
```

A lab that no source declares stops with exit code 1 and names the sources
that were asked:

```console
$ otto --lab nosuch --list-hosts
error: Lab 'nosuch' is not declared by any configured source (acme/json#1). A
lab exists only once a 'labs' table entry (or a backend's list_labs) declares
it.
  acme/json#1: Lab 'nosuch' is neither declared in a 'labs' table nor matched by
any element's 'labs' patterns in:
  /work/acme/lab_data
```

(combining-labs)=

## Combining labs with `+`

Combine lab names with `+` to merge them into one lab for the run:

```console
$ otto --lab lab_a+lab_b test TestDevice
```

The hosts of every named lab are merged into a single lab named
`lab_a+lab_b`. [If two labs define the same host ID, the later lab's
definition wins](../configuration/lab/inventory-references.md#when-two-declarations-are-one-machine).
`+` is the same operator `Lab` objects use to merge in Python.

Repeating `--lab` adds more labs, so `--lab a+b --lab c` selects `a`, `b` and
`c`. `OTTO_LAB` takes the same `+` syntax. An empty name is a usage error:

```console
$ otto --lab a++b --list-hosts
Usage: otto [OPTIONS] COMMAND [ARGS]...
Try 'otto -h' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────╮
│ Invalid value for '--lab' / '-l' (env var: 'OTTO_LAB'): Invalid lab          │
│ selection 'a++b': empty lab name (names are combined with '+'). Expected     │
│ LAB[+LAB...]                                                                 │
╰──────────────────────────────────────────────────────────────────────────────╯
```

## Inspecting what a lab holds

Three root options answer "what is in this lab?" without contacting any host:

| Option | Needs `--lab` | Prints |
| --- | --- | --- |
| `--list-labs` | no | The labs each project applies to |
| `--list-hosts` | yes | The host IDs this run may target |
| `--show-lab` | yes | The lab as a tree; `--lab-depth` limits how deep it opens |

```console
$ otto --list-labs
 ╭──────────────────────────────── acme 0.1.0 ────────────────────────────────╮
 │                                                                            │
 │ • example_lab                                                              │
 │                                                                            │
 ╰────────────────────────────────────────────────────────────────────────────╯

$ otto --lab example_lab --list-hosts

• example-device
• local

```

Both host listings show only the hosts this run may target: a lab host that no
declared project targets is left out of `--list-hosts` and of the `--show-lab`
tree, along with every link that touches it ({ref}`project-scope` says what is
targetable).

`--show-lab` draws each host with its kind, its address, the transports otto
uses to reach it and the products it carries, then the links among hosts:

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

`--lab-depth 1` shows only host IDs and kinds, `--lab-depth 2` adds each
host's details and the links, and `0` (the default) opens everything:

```console
$ otto --lab example_lab --show-lab --lab-depth 1
╭──────────────────────────────╮
│ lab example_lab              │
│ ├── example-device  UnixHost │
│ └── local  LocalHost         │
╰──────────────────────────────╯
```

Every lab also holds `local`, the built-in host for the machine otto runs on;
commands address it by its ID, `local`. A host shown `(via <hop>)` is reached
through that hop host first.

(listing-labs)=

## What `--list-labs` shows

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

## Inspecting products and dev tools

`--list-products` and `--list-tools` print a table of the products or dev tools
your projects declare in {doc}`../configuration/declared-products-tools`. Neither
contacts a host, and neither is lab-gated: they work with or without `--lab`.
Only the projects that take part are listed, and with `--lab` only on the hosts
this run may target; {ref}`project-scope` says who and what that is, and what the
dim `no lab selected` line means.
A narrow terminal folds long cells onto more lines rather than cutting them
(see `COLUMNS` under [Environment variables](environment-variables.md)).

Without `--lab` the table is what the projects **declare** — one row per
`[[products]]` (or `[[dev_tools]]`) entry, in project then declaration order, with
the entry's host selector under `match` (`any host` when it has none) and its
`install_dir` last when some entry sets one:

```console
$ otto --list-products
no lab selected, showing every project; -l <lab> narrows
                                  products
╭──────┬──────┬──────┬─────────┬──────────────┬─────────┬───────┬──────────╮
│ name │ kind │ wave │ variant │ instrumented │ project │ match │ artifact │
├──────┼──────┼──────┼─────────┼──────────────┼─────────┼───────┼──────────┤
╰──────┴──────┴──────┴─────────┴──────────────┴─────────┴───────┴──────────╯
```

That project declares no products yet, so the table is empty.

A project that also registers a code provider
({func}`~otto.host.product.register_product_provider`) gets one line after the
table, because what a provider supplies depends on the host and is only known
once a lab is loaded.

With `--lab` the table is what each host **gets**: one row per distinct
product, the hosts that carry it, and where its artifact is staged. The
`stage dir` is the entry's declared `stage_dir`, else the host's
`default_dest_dir`, else `login home` (the directory the login user lands in,
which otto does not look up for a listing). The `install dir` is the entry's
`install_dir`, empty when it sets none ({ref}`install-dir-key`); the column
appears only when some entry in the table sets one. A product a provider built shows
`code (<ClassName>)` as its kind. Whatever was left out is listed after the
table with its reason:

```console
$ otto --lab my_lab --list-products
```

```text
                                                          products in lab my_lab
╭──────────┬─────────────────────┬──────┬─────────┬──────────────┬──────────┬──────────────┬────────────────┬────────────┬────────────────╮
│ name     │ kind                │ wave │ variant │ instrumented │ project  │ hosts        │ artifact       │ stage dir  │ install dir    │
├──────────┼─────────────────────┼──────┼─────────┼──────────────┼──────────┼──────────────┼────────────────┼────────────┼────────────────┤
│ agentctl │ shell               │    1 │ any     │ missing      │ project1 │ test1, test2 │ build/agentctl │ /opt/stage │ /usr/local/bin │
│ kcov     │ kmod                │    0 │ any     │ no           │ project1 │ test1        │ build/kcov.ko  │ login home │                │
│ probe    │ code (ProbeProduct) │    0 │ any     │ unknown      │ project2 │ test3        │                │            │                │
╰──────────┴─────────────────────┴──────┴─────────┴──────────────┴──────────┴──────────────┴────────────────┴────────────┴────────────────╯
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

`wave` (products only, in both tables) is the install wave each product takes:
the `wave <n>` that `otto -n run install` prints for it. Without `--lab` it is
what the entry declares: its `install_order`, else its class's default, else 0
({ref}`install-order-key`), and `unknown` when its kind or class does not load
(loading the lab says why). With `--lab` it is the built product's own value,
which differs only when a kind's code sets the order itself. `--list-tools` has
no `wave` column: dev tools install one after another.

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

## See also

- {doc}`global-options`: every root option, including the listings.
- {doc}`projects`: how the loaded labs decide which projects take part.
- {doc}`../configuration/lab/project-scope`: declaring the labs and hosts a
  project targets.
- {doc}`dry-run`: the install plan, wave by wave.
