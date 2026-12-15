# Declared products and dev tools

*Reference.*

The products and dev tools a project attaches to hosts without code: the two
list files that declare them, and every key of an entry. To compute products
in Python instead, see {doc}`../extend/product-providers`.

To see which hosts a product lands on, run `otto --lab X --list-products`
(`--list-tools` for dev tools); see {ref}`list-products-flag`.

To see what an install would do on those hosts before touching one, run
`otto -n run install`: for every kind below it prints each transfer and command
the product would make, and `otto -n run install-tools` does the same for dev
tools ({ref}`dry-run-lab-verbs`).

(declared-list-files)=

## The list files

A project lists its products in `.otto/products.jsonnet` and its dev tools in
`.otto/dev_tools.jsonnet`. Each file evaluates to an array of entries, in
order:

```jsonnet
// .otto/products.jsonnet
[
  {
    name: 'firmware',
    kind: 'shell',
    artifact: 'build/fw-rev2.bin',
    match: { hw_version: 'rev2' },
  },
  // the fallback: listed last, so it wins only where rev2 did not
  { name: 'firmware', kind: 'shell', artifact: 'build/fw.bin' },
]
```

```jsonnet
// .otto/dev_tools.jsonnet
[
  {
    name: 'trace-probe',
    kind: 'shell',
    artifact: 'tools/probe.sh',
    match: { id: 'bb.*', os_version: '>=3.7' },
  },
]
```

The two lists share one schema and one behavior. A name is defined in data **or** in code ({ref}`one-definition`). Order counts:
among entries that share a name the first one that matches a host wins
({ref}`declared-matching`), and on one host the products of one install wave
install in list order ({ref}`install-order-key`).

- **Jsonnet or JSON.** A `.jsonnet` list is Jsonnet: JSON with comments,
  variables, functions, loops and imports, so a pattern is written once and
  its special cases beside it ({ref}`declared-worked-example`). The lab
  templates use the same language ({doc}`lab/templating`). Where no Jsonnet
  binding is installed ({ref}`jsonnet-known-gaps`), write the same array as
  plain JSON in `.otto/products.json` / `.otto/dev_tools.json`, which otto
  reads with no binding.
- **One source per list.** Each list comes from exactly one of: its
  `.jsonnet` file, its `.json` file, a file the `[declared]` table names, or
  the deprecated `settings.toml` array ({ref}`declared-toml-arrays`), whose
  key counts even when the array is empty. A list declared in two of them
  refuses to load, naming both. The two lists are separate, so products may
  come from one source and dev tools from another.
- **Imports.** A `.jsonnet` list imports from the project's `.otto/lib/`
  directory, then from each `[declared] import_paths` directory, in order.
  `.otto/` itself is not searched, and an import directory may not be or
  contain it: a `.libsonnet` file beside the list is not importable, so keep
  shared files in `.otto/lib/`. `import 'otto.libsonnet'`
  serves otto's own library, and no import may read a settings, inventory or
  credentials file ({ref}`the import rules <lab-templating-imports>`, which
  lab templates share).
- **The `[declared]` table** in `.otto/settings.toml` names other files, or
  adds import directories ({ref}`settings-declared`):

  ```toml
  [declared]
  products = "config/products.jsonnet"   # in place of .otto/products.jsonnet
  dev_tools = "config/dev_tools.json"    # in place of .otto/dev_tools.jsonnet
  import_paths = ["lab_data/lib"]        # searched after .otto/lib
  ```

  With `import_paths` naming the lab templates' library, a list imports the
  same board or version table the lab is built from.

(declared-list-loading)=

### When otto reads them

otto reads a project's lists when it loads the project, once per command.
A TAB reads them only when it rebuilds its cache.

A list that cannot load stops only its own project, as a broken
`settings.toml` does: the project is skipped with an error, and every other
project keeps working. The error names the file and what is wrong:

- a Jsonnet error, with its file and line;
- an output that is not an array of objects;
- an entry otto refuses, named `<file>[<index>]` (`.otto/products.jsonnet[3]`
  is the fourth entry), with the reason.

The doctor that `otto init` runs on an existing project reads the lists the
same way, so a project it passes is a project that loads ({doc}`../cli/init`).

A rendered `.jsonnet` list is cached under otto's home
({doc}`../cli/workspace-home`) for 24 hours. A change to the list, to a file
under its import directories, to the set of files no import may read, to the
order of the import directories, to otto's version, or to the Jsonnet library
otto ships renders it again. Every read still checks each entry, so a cached
list is refused exactly as a fresh one would be. `otto cache clear` and `otto
cache prune` remove the records, and with the cache turned off (`[cache]
enabled = false`) otto neither reads nor writes them
({doc}`../cli/cache/index`). A `.json` list is
never cached: reading it costs less than checking a cache. Nor is a list
holding a `password` or `passphrase` value: otto never writes a secret to the
cache, so such a list renders on every command.

### A project that declares entries needs a fleet

A project with any product or dev tool must also declare its fleet in a
`[project]` table; otherwise otto exits 1 at startup with an error naming the
project. This table reaches every lab;
[narrow it](lab/project-scope.md#required-once-a-project-provides-products-or-dev-tools) to the labs the
project targets. The same scope bounds fleet walks, `otto monitor` and coverage
collection ({ref}`project-scope-effects`).

```toml
[project]
lab_patterns = [".*"]        # a list of regexes; ".*" is every lab
```

### The keys of an entry

Reserved keys: `name` (the product/tool identity), `match` (which hosts get
it), `variant` (which run selects it — {ref}`product-variants`), and exactly
one of `kind` (which registered kind builds it) or `class` (your subclass of
a kind's class — {ref}`class-entries`). Every other key is a
parameter of the kind or a field of the class. A built-in kind (and any
`class` entry) **refuses** a key it does not know — the entry fails to load,
naming the unknown key and listing the valid ones.

(declared-worked-example)=

### Example: every board, in three builds

A product line runs one firmware on two board types: a controller (`ctl`) and
a line card (`lc`). Each board type is built at its own software version. The
line card in slot 1 runs a primary image instead of the line-card image. And
every image comes in three builds: a debug build for the default run, a
virtual build for a `--field` run on virtual boards, and a sealed build for a
`--field` run on real hardware.

Written out, that is nine entries. In Jsonnet the board table is one file, in
`.otto/lib/`:

```{literalinclude} ../examples/templating/boards/.otto/lib/boards.libsonnet
:language: jsonnet
:caption: .otto/lib/boards.libsonnet
```

and the list states each pattern once, with the special slot as one line:

```{literalinclude} ../examples/templating/boards/.otto/products.jsonnet
:language: jsonnet
:caption: .otto/products.jsonnet
```

The slot-1 image comes before the line-card image because the first entry that
matches a host wins: on slot 1 both match. A board's version changes in one
place, and a fourth build is one more line of `builds`.

The example's lab has a shelf of real boards and the same shelf as virtual
machines. A `--field` run picks the sealed builds on the shelf, the primary
image in slot 1:

```{literalinclude} ../examples/templating/output/boards/shelf-field.txt
:language: text
```

and the virtual builds in the virtual lab:

```{literalinclude} ../examples/templating/output/boards/sim-field.txt
:language: text
```

Each entry the run passes over is listed under *not used*: the debug builds
for their variant, and the builds for the other kind of board, virtual or real,
because no host in the lab matches them. A default run (`--debug`) picks the
debug build on every board, real or virtual:

```{literalinclude} ../examples/templating/output/boards/shelf-debug.txt
:language: text
```

The `instrumented` column reads `missing` because the example ships no
firmware files. The whole example is in `docs/examples/templating/boards/`.

## Kinds

A kind supplies **what drives its verbs** — install, check, uninstall, and how
its coverage counters are collected. Use one of otto's built-ins below, or a
project-registered kind ([Custom kinds](#custom-kinds)), when something brings
runtime knowledge to those verbs; anything else is a `shell` entry, whose verbs
are the shell commands you write and whose artifact can be anything a shell
command can install.

| Kind | What drives its verbs | Coverage |
|---|---|---|
| `shell` | the `install` / `check` / `uninstall` commands you write | `.gcda` under `cov_dir`, fetched with `find` |
| `embedded` | the host's binary loader (a Zephyr LLEXT extension) | dumped over the console by the embedded collector |
| `kmod` | the kernel's module loader (`insmod`/`rmmod`) | optional: `none` (the default), or `kernel` (`CONFIG_GCOV_KERNEL`'s debugfs tree copied to `cov_dir`), or `module` (the `otto_kmodcov` runtime dumps to `cov_dir`, for a kernel with no gcov of its own) |
| `docker_image` | a docker daemon (`docker load`/`pull`, `run -d`, `rm -f`) | `.gcda` under `cov_dir`, bind-mounted into the container |
| `docker_compose` | a compose use-case's deploy (`docker build`, `docker compose up`, `down`) | none of its own: products in its containers are collected as on any host |

Each kind is a class in `otto.host` (`docker_compose`'s is in `otto.docker`), and a project changes what a kind does
by subclassing it ({ref}`class-entries`); every kind's section below ends with
a worked example.

(declared-matching)=

## Matching

`match` is an object ANDed across keys. A key names a fixed fact of a lab host:

| Key | Type | Lab hosts | When nothing sets it |
|---|---|---|---|
| `id` | string | all | always set: otto computes it |
| `name` | string | all | always set: a label made from the element, board and slot |
| `element.name` | string | all | always set |
| `element.id` | integer | all | never matches |
| `os_type` | string | all | `unix` |
| `os_name` | string | all | `Linux` on a unix host, `Zephyr` on a zephyr host; never matches on a bare `embedded` host |
| `os_version` | string | all | never matches |
| `hw_version` | string | all | never matches |
| `sw_version` | string | all | never matches |
| `ip` | string | all | always set: a host entry requires it |
| `board` | string | all | never matches |
| `slot` | integer | all | never matches |
| `site` | string or integer | all | never matches |
| `rack` | string or integer | all | never matches |
| `shelf` | integer | all | never matches |
| `is_virtual` | boolean | all | `false` |
| `docker_capable` | boolean | unix | `false` |
| `filesystem` | string | embedded | `none` |
| `loader` | string | embedded | never matches |
| `source_lab` | string | all | always set: the lab the host was loaded from |

Each key reads the host field of the same name ({doc}`lab/host-fields`), and
`element.name` / `element.id` read the host's element. A value counts as set
whether the lab entry, the host's OS profile or its inventory record supplies
it.

- `filesystem` and `loader` take the registered name a lab file writes, such
  as `filesystem: 'littlefs'`.
- A `site` or `rack` written as digits is an integer on the host.
- A key the host's family does not have never matches: `docker_capable` on an
  embedded host, `filesystem` on a unix host.

A container host that otto starts is matched too, and it has only four of
these keys: `id` (`<parent id>.<use_case>.<service>` for a use-case's
container; {ref}`docker-container-hosts`), `name` (`<parent id>:<service>`), `is_virtual` (always
`true`) and `source_lab` (its parent's). Every other key never matches a
container. An entry that matches on `is_virtual: true` alone therefore also
applies to containers.

Anything else a lab carries is reached as a dotted `metadata.<key>` /
`element.metadata.<key>` path. Any other key is a settings error at bootstrap;
a retired spelling (`element`, `element_id`, `element_metadata.<key>`) is
refused with the key that replaced it. Values are typed:

| Value | Meaning |
|---|---|
| `"bb.*-qemu"` | regex, full match |
| `">=3.7"` (any `>= <= == ~= != > <` prefix) | version comparison |
| `true`, `3` | equality |
| `["rev2", "rev3"]` | any-of |

A version comparison needs a **string** — `os_version: '>=3.7'`, not
`os_version: 3.7`. The bare number is a number, which `match` compares by
equality against the host's `os_version`, never as a version; it will not do
what a specifier-prefixed string does.

A boolean key takes a bare `true` or `false`. A quoted `'true'` is a regex,
and it never matches a boolean.

An entry with no `match` at all — and an entry whose `match` is an empty
object — applies to every host: there is no clause to fail, so the entry is the
project's blanket declaration, bounded only by its `[project]` targeting below.

A key with no value on the host never matches, and neither does a metadata
key the lab does not carry. Declare a fallback entry last if one should apply.
When several entries share a `name`, the first matching one wins, in list order.
Across projects this means DISCOVERY order decides which entry is "first": when
two projects each declare the same name, the one from the project earlier in
`OTTOPATH` wins — not init-module registration order, which the dependency
pass can reorder topologically. Entries are also bounded by the project's
`[project]` targeting, exactly like providers. A project skipped by the
dependency pass (a required dependency missing) contributes **no** entries:
its init modules never ran, so neither half of it — declared or code — is
present.

## The `shell` kind

Built in, and often all a simple case needs. `artifact` is the only required
param; everything else is optional:

| Param | Meaning |
|---|---|
| `artifact` | **Required.** Local file, forward slashes, anchored to the project root |
| `stage_dir` | Staging directory on the *host*, accepted by **every kind that places a file**. Must be an **absolute** path — a relative one (or a `~`, which no transfer backend expands) would mean a different directory to the transfer that puts the artifact and to the command that names it afterwards, so it is refused at lab load. Leave it empty and otto resolves it: the host's `default_dest_dir` when the host record declares one, otherwise the login user's home, read from the host once per host object. A missing directory is created (`mkdir -p`) before the artifact is transferred; only a creation that fails (no permission, a file in the way) fails staging, with the host's reason. The artifact lands at `<stage_dir>/<artifact basename>`; a `shell` product's stays there after `install` (it is the product), while a `docker_image` tarball is deleted once `docker load` has run, and a `kmod` or kernel-module dev tool's `.ko` stays. otto's own `uninstall` step never deletes the staged file of any kind (a `shell` product's `uninstall` is your command and may); `cleanup` removes whatever is left, and then a declared `stage_dir` that is empty ({ref}`the staged-file lifecycle <staged-file-lifecycle>` has each kind). Two entries on ONE host — products and dev tools together — that would stage the same basename into the same directory are refused at lab load, naming both. Where an entry falls back to the login home, which is only known once otto has read it from the host, the check runs again once it is known: before an entry that could collide through that home (the same basename, one entry falling back and one declaring the home's path) is staged or cleaned up. Only then is the home read, so an ordinary install costs no extra host command. An `embedded` entry has no `stage_dir`: the load is the transfer, so there is no directory to name |
| `install_dir` | Optional absolute directory the staged file is moved to; the file ends at `<install_dir>/<artifact basename>`. Unset leaves it in `stage_dir` ({ref}`install-dir-key`) |
| `install` / `uninstall` / `check` | optional command strings run on the host |
| `cov_dir` | host directory the product writes its coverage counters under (its `GCOV_PREFIX`); default `/tmp/<name>`. It must be an absolute, normalized path of at least two components (`/tmp/x`, never `/`, `/tmp`, a `..`, a `//` or a trailing slash), and unique and un-nested per host: two products on one host whose `cov_dir`s are equal or one inside the other are refused at lab load, naming both. The empty string is refused too |
| `debug_log_globs` | host paths or globs of the product's own debug logs, hauled into `logs/<host_id>/<product>/debug/` ({ref}`the run tree <run-tree>`) |
| `instrumented` | `true`/`false`, overriding the artifact scan — the answer for an archive (`.tar`, `.tar.gz`, `.zip`, …), which always scans `unknown` because the scan cannot see inside it |
| `build_root` | the directory the artifact's build ran in, on the machine that compiled it; otto counts `{gcov_prefix_strip}` from it ({ref}`below <declared-build-root>`). Default: the project root |

The last four are **products only**: a dev-tool entry naming any of
them is refused by name, because a dev tool is never under test and so has no
coverage. What otto does with them is {doc}`../cli/cov/index`'s subject, and
{doc}`../setup/coverage` is the walkthrough.

(cov-dir-lifecycle)=

**Uninstall unloads; cleanup removes what otto placed, coverage counters
included.** So `uninstall` may not name `{cov_dir}` (refused at lab load), and
otto clears, collects and removes the counters of the instrumented products
on the `[coverage] hosts` at these points, and at no other:

| When | What otto does |
|---|---|
| `otto test` with coverage on, auto or `--cov`, before the first test | clears every product's counters (`--cov-clean`, on by default) |
| `otto test`, after the last test | fetches every product's counters, then clears those of each product that captured ({doc}`../cli/cov/during-tests`) |
| `otto cov get` | fetches; clears only with `--clean` ({doc}`../cli/cov/get`) |
| `otto cov clean` | clears ({doc}`../cli/cov/clean`) |
| `otto run uninstall`, `--recover-partial`, `ensure("uninstalled")`, `Host.uninstall()` | neither: they run each product's own `uninstall`, which leaves `cov_dir` alone |
| `otto run cleanup`, `ensure("clean")`, `Host.cleanup()` | remove its counters and the directories they leave empty |

Counters add up between the two `otto test` rows, across every install and
uninstall the tests do. A `cov_dir` that survived the first row's clear (which
removes a `cov_dir` it leaves empty) and is gone at collection loses that
product's coverage, and otto logs a WARNING naming
the directory, the host and the product. A `cov_dir` that did not exist after
that clear stays quiet: gcov creates it the first time the product exits, so a
product the tests never ran has none. With `--no-cov-clean`, and for a
standalone `otto cov get`, otto has no record of what existed, and a missing
directory is only a DEBUG line.

Cleanup's removal is narrow: under each instrumented product's `cov_dir` it
deletes regular files named `*.gcda`, then each directory that is left empty,
and nothing else. `cov_dir` itself goes too when the session can remove it; one
it cannot (its parent is root's, as `/var/cov` is) stays, empty. A `cov_dir`
that also holds other files keeps them (and itself, and the directories that
lead to them). Either way cleanup says the `cov_dir` was kept, at INFO, and
counts the product clean. `is-clean` asks the same question: any
counter, or any empty directory under a `cov_dir`, left means not clean. A `docker_image` or
`kmod` product's `cov_dir` is root-owned, so its removal runs through sudo; the
check runs without sudo first and re-runs elevated only when it cannot read the
directory. A product otto cannot tell is instrumented (`instrumented` unset on
a build the scan reads as unknown) is never swept.

A cleanup that removes counters while `otto test --cov` is running discards
what was collected so far, and logs a WARNING once per run, whichever way it
was reached (`ensure("clean")`, a project's cleanup, or a test's own
`await host.cleanup()`): a coverage suite
marks itself `ensure("uninstalled")` rather than `ensure("clean")`
({doc}`../setup/test-reference`). A cleanup from another invocation while a run
on the same lab is still collecting is a user error that the bed lease and
reservations exist to prevent; otto does not detect it.

Clearing deletes the `.gcda` files under `cov_dir`, the only place a
file-backed product's counters persist. A kernel module's counters are also in
its memory while it is loaded, and an embedded product's live only there:
clearing zeroes them in place through each product's reset hook, and an
embedded product loses its counts when it is unloaded
({ref}`coverage-embedded-reset`).
A process that is still running keeps its counts through a clear
({ref}`zeroing a running process <coverage-clean-running-process>`).

(staged-file-lifecycle)=

**Uninstall leaves the staged file; cleanup removes it.** otto's own
`uninstall` step only stops, exits or unloads, so it never removes the file otto
staged. A `shell` product's `uninstall` is your command and may remove it, as the
examples' `rm -f` does. `cleanup` removes it either way, after the dev tools are
uninstalled, by its declared path
(`<stage_dir>/<artifact basename>`, or `<install_dir>/<artifact basename>` when
the entry sets an `install_dir`: {ref}`install-dir-key`), then tries one `rmdir` on each `stage_dir`
an entry declared:

| Kind | Staged file after `install` | `uninstall` | `cleanup` |
|---|---|---|---|
| `shell` product or dev tool, and a provider's product built on the `shell` class | stays: it is the product | runs your `uninstall` command | removes the file |
| `kmod` product, `kmod` and `kmodcov` dev tools | stays, in `stage_dir` or its `install_dir`: `insmod` runs on it there | `rmmod` | removes the `.ko` |
| `docker_image`, tarball form | deleted once `docker load` has run | `docker rm -f -v` of the container, nothing else | removes a tarball a failed `docker load` left |
| `docker_image`, reference form; `embedded` | nothing is staged | | nothing |

A `class` entry whose class replaces `stage` is not covered: its own code
decides where the file goes. A path that is absent is success, and a file that
exists and cannot be removed fails the cleanup, naming it. `is-clean` is false
while such a file remains, so `ensure("clean")` runs cleanup for it. It asks
about files only: an empty `stage_dir` does not make a host unclean. What the
removal leaves, and the one cost of naming a file by its declaration, is in
{ref}`what cleanup leaves behind <cleanup-leaves>`.

Without `install`/`uninstall` those steps are no-op successes (staging
placed the artifact). Without `check`, `is_installed` answers False — otto
assumes not installed, so every install stages and installs the product
again, which is safe for what this kind serves.

With `check`, every product install runs it first, for each product, before
anything is staged (a dev tool's `check` does not gate `install-tools`; see
{ref}`customize-shell-tool`):

- a passing `check` skips the product: it is neither staged nor installed,
  and the run prints `<name>: skipped — already installed`;
- a failing `check` lets the install run;
- an error raised while checking (the host cannot be reached) stops the
  install before any product is staged.

`check` therefore runs before the artifact is in place. Write it so that is
safe: it must only read the host, never change it, and it must not depend on
the staged artifact. To install a product again, uninstall it first.

`install`, `uninstall` and `check` run under the host's default command timeout
(30 seconds) — the `shell` kind passes no `timeout` to `host.run`. An install
that needs longer is a subclass whose `install` passes its own `timeout`
({ref}`customize-shell-product`).

(declared-long-running)=

**A product that keeps running** (a daemon, a server under test) has to leave
the command once it starts, or `install` waits on it until the timeout. End the
command with `&`, and detach the process from otto's session as well:
`setsid` gives it a session of its own, so it outlives otto's shell, and
`</dev/null >log 2>&1` lets go of the terminal, as in the example below. A bare
`/opt/app/app &` returns, but the process can be hung up when otto closes the
session. On a container host, a long-running process belongs in the image's
`CMD` instead (or a {ref}`docker_image <docker-image-kind>` product): otto runs
`install` through `docker exec`, and the container's main process is what
`docker` keeps alive.

(declared-placeholders)=

### Placeholders

`install`, `uninstall` and `check` are expanded before they run, for
**products only** — a dev tool's command strings are passed through
untouched:

| Placeholder | Expands to | Valid in |
|---|---|---|
| `{cov_dir}` | the entry's `cov_dir`, or the `/tmp/<name>` default | `install`, `check`; refused in `uninstall` ({ref}`why <cov-dir-lifecycle>`) |
| `{name}` | the entry's `name` | all three |
| `{gcov_prefix_strip}` | the number of components in the entry's `build_root` | all three |

```jsonnet
{
  name: 'app',
  kind: 'shell',
  artifact: 'build/app',
  stage_dir: '/opt/app',  // where staging puts the artifact
  install: 'GCOV_PREFIX={cov_dir} GCOV_PREFIX_STRIP={gcov_prefix_strip} setsid /opt/app/{name} </dev/null >/tmp/{name}.log 2>&1 &',
}
```

(declared-build-root)=
`GCOV_PREFIX_STRIP` drops that many leading components from the path the
build baked in; {ref}`gcc's page <coverage-gcov-prefix>` says what the two
variables do together. Otto counts it from `build_root`, never from the
artifact, so the build need not have run yet. `build_root` defaults to the
project root: the convention is that the artifact was built inside the
project, at the path otto sees. A build that ran somewhere else (a CI
checkout, or inside an image) sets `build_root` to that directory. A relative
value is anchored at the project root, as `artifact` is, and a leading `~`
expands to the home directory of the machine running otto, not the build
machine's. An absolute value is taken as written: otto never resolves
symlinks or reads the directory. A `build_root` that is empty or contains `..`
is refused at lab load, naming the entry. Python code reads the same number as
{attr}`Product.gcov_prefix_strip <otto.host.product.Product.gcov_prefix_strip>`.

The command runs through `host.run` with **no working directory of its own**,
so a relative `./app` would resolve against the login shell's directory, not
against `stage_dir`. Spell the path out, as above.

Expansion is **strict**: any other field name, and any conversion
(`{cov_dir!r}`), format spec (`{cov_dir:>12}`), attribute or index access, or
positional field, is refused when the lab loads, naming the entry and the two
valid placeholders — never quietly rewritten into the command that runs on the
host. A literal brace is doubled, `{{` and `}}`, which is what an `awk
'{{print $1}}'` program or a shell `${{VAR}}` needs.

(customize-shell-product)=

### Customizing a `shell` product

`SelfTestedAgent` keeps the entry's `install` command (`super().install`)
and then runs the installed binary's self-test, so an install that leaves a
binary that cannot start fails. Its `plan` adds that line after the kind's:
`install_refused` is true when the kind found the install will not run, and
`planned_final_path(self, host)` is where the kind's plan puts the file
({ref}`the ground rules <class-entries>` explain both). The class goes in the
project's `libs` (here `libs/gs_example/custom_shell_product.py`) and the
entry in `.otto/products.jsonnet`.

```{literalinclude} ../examples/getting-started/libs/gs_example/custom_shell_product.jsonnet
:language: jsonnet
```

```{literalinclude} ../examples/getting-started/libs/gs_example/custom_shell_product.py
:language: python
:start-after: "# doc: begin example"
```

`otto -n run install` and `otto -n run uninstall` print, for this entry on a host
`dut`:

```{literalinclude} ../examples/getting-started/libs/gs_example/custom_shell_product.dry-run.out
:language: text
```

(customize-shell-tool)=

### Customizing a `shell` dev tool

A dev-tool entry subclasses {class}`~otto.host.dev_tool.ShellTool`,
not `ShellProduct`. `CheckedProbe` keeps the entry's `install` command and
then runs the script once, so a probe that cannot run fails `install-tools`
rather than the first test that uses it. The ground rules for any subclass are in {ref}`class-entries`.

`install-tools` stages and installs every dev tool each time it runs: unlike
a product install, it does not ask `is_installed` first, so an added step
runs on every `install-tools` and must be safe to repeat. A dev tool's
`check` (and an `is_installed` override) answers only whether the host is
clean (`is-clean`); with no `check`, a `shell`
tool never reports installed.

```{literalinclude} ../examples/getting-started/libs/gs_example/custom_shell_tool.jsonnet
:language: jsonnet
```

```{literalinclude} ../examples/getting-started/libs/gs_example/custom_shell_tool.py
:language: python
:start-after: "# doc: begin example"
```

`otto -n run install-tools` and `otto -n run uninstall-tools` print, for this entry on a host
`dut`:

```{literalinclude} ../examples/getting-started/libs/gs_example/custom_shell_tool.dry-run.out
:language: text
```

(class-entries)=

## `class` — customizing a kind

Each built-in kind is a class in `otto.host`, or `otto.docker` for
`docker_compose`. To change what one entry does,
subclass the class of the kind you want, override the hook that differs, and
name your class with `class: 'package.module:ClassName'` in place of `kind`.
The class must be importable from the project's `libs` ({doc}`settings`).

**The base class picks the kind.** A `class` entry is parsed exactly as an
entry of its base class's kind: the same keys, the same defaults, the same
refusals. A subclass of {class}`~otto.host.kmod_kind.KmodProduct` is a `kmod`
product, so its plan shows the kind's `insmod` and `rmmod` lines and a
`coverage: 'module'` entry still loads `otto_kmodcov` first.

| Kind | Product class | Dev-tool class | Worked example |
|---|---|---|---|
| `shell` | `otto.host.ShellProduct` | `otto.host.ShellTool` | {ref}`product <customize-shell-product>`, {ref}`dev tool <customize-shell-tool>` |
| `kmod` | `otto.host.KmodProduct` | `otto.host.KmodTool` | {ref}`product <customize-kmod-product>`, {ref}`dev tool <customize-kmod-tool>` |
| `kmodcov` | | `otto.host.KmodcovTool` | {ref}`dev tool <customize-kmodcov-tool>` |
| `docker_image` | `otto.host.DockerImageProduct` | | {ref}`product <customize-docker-image-product>` |
| `embedded` | `otto.host.EmbeddedProduct` | | {ref}`product <customize-embedded-product>` |
| `docker_compose` | `otto.docker.DockerComposeProduct` | | {ref}`product <customize-docker-compose-product>` |

A product class in the dev-tools list, a dev-tool class in the products list,
or a class that subclasses none of these refuses the entry, naming the class to
subclass. So do an unknown key, a missing required field, and an import that
fails.

### The ground rules

1. **Call `super()` to keep the kind's step.** `await super().install(host)`
   runs what the kind does (the `install` command, the `insmod`, the `docker
   run`); your code runs before or after it. A hook that does not call
   `super()` replaces the kind's step, and the kind's key for it (`install =`
   on a `shell` entry, say) is then unused. A step you add runs even when the
   kind skipped its own (a `kmod` dev tool already resident skips the
   `insmod`), so make it safe to repeat.

   The hooks are `async def stage/install/uninstall(self, host) -> Result`,
   `async def is_installed(self, host) -> bool` and `def plan(self, host) ->
   ProductPlan`. A step runs a command with `await host.run(cmd)`, which
   passes the string to the host's shell and returns a `Result` (`is_ok` is
   false when the command fails; it does not raise). A command that needs
   root takes `sudo=True`; `plan` does not see that, so write its line as
   `sudo <cmd>` yourself. Return the
   first failed result and skip the steps after it, as every example does:
   a failed install stops the install of the entries after it, while
   uninstall still tries every entry.
2. **A field you add is a key of the entry.** Decorate the class with
   `@dataclass(kw_only=True)` and the field's name becomes a key of the entry.
   A `str`, `int`, `bool`, `Path` or `list[str]` field is checked against the
   entry's value; any other annotation takes the value as written. A field with
   no default must be set. A field added without `@dataclass` is refused,
   saying so. The kind classes are dataclasses already, so a hook reads your
   field, and the kind's own keys, as `self.<name>`.
3. **`is_installed` is true only when the kind's own answer is.** otto reads
   `is_installed` before every product install and skips a product that
   answers true (`install-tools` does not ask a dev tool:
   {ref}`customize-shell-tool`).
   Ask `await super().is_installed(host)` first and add your own check after
   it, so a host that lost the kind's half (a module unloaded by a reboot) is
   installed again.

   `async def is_current(self, host) -> bool` is the second question, asked
   only of a product whose `is_installed` answered true, by that install skip
   and by `otto run status`. False means the installed copy is out of date:
   the install updates it (`<product>: installed, not current — updating`)
   and status prints it as `installed, out of date`. The default answers
   true; the `docker_compose` kind overrides it. In your own override, return
   false when the host cannot be read, so the product is installed again, and
   raise only to stop the install.
4. **Override `plan` to preview your own steps.** `otto -n` shows what each
   hook would do from the plan, which a hook's code cannot give it. Start from
   the kind's plan and add the lines for your steps:

   ```python
   def plan(self, host):
       plan = super().plan(host)  # the kind's own lines
       if not plan.install_refused:  # the kind found the install will not run
           plan.install.append("my-step --flag")
       plan.uninstall.append("my-undo")
       return plan
   ```

   The plan is a {class}`~otto.host.product.ProductPlan` with four lists,
   `stage`, `install`, `uninstall` and `unchecked` (one line per fact the
   preview could not read off the host). `install_refused` is true when the
   kind's plan found the install will not run; add an install line only
   when it is false. It covers only what the plan can know: a fact listed
   under `unchecked` (the `kmodcov` interface check, `docker` on the PATH)
   can still fail the real install, and then no step after it runs. Per kind:

   | Kind | `install_refused` is true when |
   |---|---|
   | `shell`, `kmod`, `kmodcov` | no staging directory exists: no `stage_dir`, no `default_dest_dir`, and a host with no login home (an embedded target). A login home the plan has not read yet shows as `<login home>` and is not a refusal |
   | `kmod` with `coverage: 'module'` | that, or the host has no `kmodcov` dev tool to load first |
   | `docker_image` | the tarball form with no staging directory; a registry reference is never refused in the plan |
   | `embedded` | the host has no binary loader |
   | `docker_compose` | the use-case does not resolve on the host (its plan's `unchecked` line says why) |

   Only an `embedded` product refuses its uninstall as well (its plan's
   uninstall list is then empty), so an added uninstall line is tested only
   there; every other kind always shows its uninstall lines. A
   step that runs before the kind's goes in with `insert(0, ...)`. A plan
   must not read the host: for the file the kind stages, call
   `planned_final_path(self, host)` ({func}`~otto.host.planned_final_path`),
   the path the kind's plan names for it. For the directory alone, call
   `self.planned_stage_dir(host)`, which returns the directory the
   kind's plan names (`None` when it refuses, or when the kind stages nothing: an embedded
   product, or a docker image pulled by reference). A hook, which may read the
   host, gets the staged file's real path from `await staged_path(self, host)`
   ({func}`~otto.host.staged_path`), and the directory alone from
   `await self.resolved_stage_dir(host)`. `staged_path` and
   `planned_final_path` name the file's final place, `install_dir` when the
   entry sets one, so a class that replaces `stage` must put the file there
   ({ref}`install-dir-key`).

**Without a `plan` override** otto still shows the kind's lines and adds a
noted step ({ref}`noted step <noted-step>`) for each hook your class replaces, under
`not checked:`. When the kind has lines for that hook:

```text
install: WordcountWithData.install replaces KmodProduct.install (code, not previewed); the install steps shown run only if it calls super().install(); override plan() to describe it
```

and when it has none (the `Agent` class of {doc}`../setup/options-classes`, whose entry has no `install` key):

```text
install: Agent.install (code, not previewed); override plan() to describe it
```

A class that overrides `plan` gets no note: its plan is taken as written.
`--list-products` and `--list-tools` show the class path as the entry's kind.

A hook reads a project option with `otto.get_options(Cls)`, since it has no
`ctx` in hand; {doc}`../setup/options-classes` shows a one-hook `shell`
subclass that does, and
[which commands run which hook](../setup/options-advanced.md#which-commands-run-which-hook)
says that `install` runs under more commands than `otto run install`.

**A class or a custom kind.** A subclass changes what one kind does, for the
entries that name it. A registered kind ({ref}`custom-kinds`) is for a factory
that must choose what to build from the host it is matched to, or for a kind
of artifact none of the built-in kinds handles.

(one-definition)=

## One definition

A product (or dev tool) name is defined by a declared entry **or** by a
provider, never both. When a provider returns a name a declared entry placed
on the host, the lab refuses to load:

```text
.otto/products.jsonnet[0] 'firmware' (project acme) is also defined by provider acme.init:products (project acme) — a product is defined in data OR in code; to give a declared entry custom behaviour, give it a `class` of `pkg.mod:Class`
```

Two entries with one name are selection, not two definitions: list
order, first match wins. Two providers with one name keep registration
order; the loser is listed as shadowed.

(product-variants)=

## Variants

`variant: 'debug'` or `'field'` marks an entry for one run variant; an
entry without it matches any run. The root `--field/--debug` flag (env
`OTTO_FIELD_PRODUCTS`, default `--debug`) selects the run's. A Python caller
passes `variant="field"` to
[`open_context`](../extend/python-library.md#recommended-open_context); the
lower-level `otto.context.set_variant` sets it directly, before any context is
installed (the
[manual pattern](../extend/python-library.md#bring-your-own-cli-lower-level-primitives)),
and a caller that does neither reads `debug`. `set_variant` refuses while a
context is installed; to run some work under another variant there, nest an
`open_context(variant=...)`. A variant entry
is a more specific entry and goes before its fallback, exactly as a `match`
does:

```jsonnet
[
  { name: 'fw', kind: 'shell', variant: 'field', artifact: 'build/fw-field.bin' },
  // the fallback: any variant
  { name: 'fw', kind: 'shell', artifact: 'build/fw-debug.bin' },
]
```

`otto run install` stages `fw-debug.bin`; `otto --field run install` stages
`fw-field.bin`. An entry passed over for its variant is listed under *not
used* by `otto --lab X --list-products` as `variant 'field' (run is debug)`,
and the listing's `instrumented` column says whether each artifact carries
coverage instrumentation — the question a debug variant exists to answer
({ref}`list-products-flag`).

(install-dir-key)=

## `install_dir` — where the file ends up

`install_dir: '<absolute path>'` on a `shell` or `kmod` entry puts the file
in the directory the system expects, without a `mv` in your install command.
otto delivers the artifact to `stage_dir` as always, then moves it:

```jsonnet
{
  name: 'agentctl',
  kind: 'shell',
  artifact: 'build/agentctl',
  stage_dir: '/tmp/stage',
  install_dir: '/usr/local/bin',  // agentctl ends up at /usr/local/bin/agentctl
}
```

With no `install_dir` the file stays in `stage_dir`. The rules:

- **Absolute.** A relative `install_dir` fails the lab load, naming the entry.
  An empty string means unset.
- **Kinds.** `shell` and `kmod` products, and `shell`, `kmod` and `kmodcov`
  dev tools, and a `class` entry whose class subclasses one of those kind
  classes. Every other kind refuses it at lab load, naming the kind.
- **Privilege.** The move, and the `mkdir -p` that makes a missing
  `install_dir`, run under `sudo` unless the session is already root, as
  `insmod` does; on a container they run as root, without `sudo`, as its
  transfers do. The host must run `mkdir` and `mv`; one that cannot refuses
  the key at lab load.
- **Same directory.** When `install_dir` is the same directory as `stage_dir`
  the move is skipped.
- **No collisions.** Two entries on one host whose files would end at the same
  path, `stage_dir` or `install_dir` alike, fail the lab load, naming both. So
  does an entry that stages into another's `install_dir` a file of the same
  name, since its transfer would overwrite the file moved there.
- **A replaced `stage`.** The move is part of the kind's `stage`. A `class`
  subclass that replaces `stage` without calling `super().stage()` gets no
  move, and must put the file where `staged_path` says
  ({ref}`customize-shell-product`).
- **Previewed.** `otto -n run install` shows the move after the transfer
  ({ref}`dry-run-lab-verbs`).

```{warning}
otto keeps no record of what was in `install_dir` before it ran. A file
already at `<install_dir>/<artifact basename>`, such as a system copy of
`agentctl`, is **replaced** by install (`mv -f`) and **removed** by
`otto run cleanup`. Choose a directory and a file name otto may own.
`cleanup` removes only the file, never the `install_dir` directory itself.
```

(install-order-key)=

## `install_order` — which wave a product installs in

`install_order: <integer>` on a product entry puts the product in an
install wave. Products install from the lowest order to the highest, and the
products of one order install together. A product that sets nothing is order 0:

```jsonnet
[
  // order 0: installs first
  { name: 'db', kind: 'shell', artifact: 'build/db', match: { id: 'host-a' } },
  {
    name: 'web',
    kind: 'shell',
    artifact: 'build/web',
    install_order: 1,  // installs after every order-0 product
    match: { id: 'host-b' },
  },
]
```

The rules:

- **A strict integer.** `1` is accepted; `"1"`, `1.5` and `true` fail the lab
  load, naming the entry. Negative values are allowed (`-1` installs before
  order 0).
- **Products only.** A dev-tool entry that sets it fails the lab load:
  dev tools install one after another with no waves.
- **Any kind.** Every kind and a `class` entry take it. A Python product
  class can set `install_order` as a class attribute for its default, and an
  explicit setting in the entry overrides it. A provider's product has no
  entry: it sets the attribute in code, or takes the class default.

`otto --list-products` shows each product's wave in its `wave` column
({ref}`list-products-flag`). What a wave means across hosts, in what order
uninstall runs, and how a failure stops the walk is in {ref}`install-waves`.

## The `embedded` kind

Built in, products only: a binary loaded into an embedded target's runtime
(a Zephyr LLEXT extension, today). An extension has no filesystem home — the
load *is* the transfer — so `stage` is a no-op, `install` loads the object,
and `uninstall` unloads it. The entry's `name` is the `<product>` segment of
{ref}`the run tree <run-tree>`, and the instrumentation scan reads the
extension's own `.gcda` strings. There is no `stage_dir` either: nothing is
placed on a filesystem to name a directory for.

The kind is not tied to Zephyr: it loads through the host's binary loader,
and `llext-hex` is only the first one otto ships.

| Param | Meaning |
|---|---|
| `artifact` | the local LLEXT extension (the `.llext` file the extension's build writes, not the board's `zephyr.elf` firmware image; otto does not check the file name, only the loader can tell); required |
| `call_after_load` | exported functions called, in order, right after a successful load (`["cov_init"]` runs the embedded-gcov constructor) |
| `dump_fn` | the exported function the embedded coverage collector calls to dump counters; default `cov_dump` |
| `reset_fn` | the exported function {doc}`../cli/cov/clean` calls to zero counters in place; default `cov_reset`. See {ref}`coverage-embedded-reset` |
| `instrumented` | as the `shell` kind |
| `debug_log_globs` | as the `shell` kind |

There is no `{cov_dir}`/`{name}` substitution here: an `embedded` entry declares
no command strings to substitute into. `build_root` is not accepted either: a
Zephyr gcov dump never uses `GCOV_PREFIX_STRIP`.

The matched host must carry a **binary loader** — the object is pushed through
`host.load`, and `is_installed` asks the loader's own list command what is
resident. An `embedded` entry matched to a host without one is refused at lab
load, naming the host. An entry with no `match` matches every host, so in a
lab with any other host an `embedded` entry needs a `match`:
`match: { loader: 'llext-hex' }` selects every host with that loader. See
{doc}`../cli/cov/instrumenting/embedded-reference`.

```jsonnet
// One board's build of the extension, on the host whose id is `host`.
local covExt(version, host) = {
  name: 'cov_ext',
  kind: 'embedded',
  artifact: 'build/%s/cov_ext.stripped.llext' % version,
  call_after_load: ['cov_init'],
  match: { id: host },
};

[
  covExt('v3_7', 'zephyr37-llext'),
  covExt('v4_4', 'zephyr44-llext'),  // same name, a different board's build
]
```

Two entries sharing one `name` is how per-version artifacts are declared: the
first entry per name whose `match` admits the host wins, so each board gets
its own object while everything downstream — the tree's
`cov/<host_id>/cov_ext/` segment, the capture's product, the dump command —
sees a single product. Exactly one entry attaches per host, so each
version-specific entry carries **every** param it needs: nothing is inherited
from the entry above it. A function, as above, writes the shared params once.

(customize-embedded-product)=

### Customizing an `embedded` product

`StoppedMathops` tells the extension to stop before the kind unloads it. A
call right after the load needs no code (`call_after_load`); a call before the
unload does, so the class overrides `uninstall`, sends the call and then
runs `super().uninstall`. `self.call(host, fn)` sends a call exactly as the
kind sends `call_after_load`'s, and `self.call_line(host, fn)` is the line a
plan shows for it, or `None` on a host with no binary loader, where the kind
refuses the install and the uninstall alike. The step comes first, so `plan`
inserts it at the front of the kind's uninstall lines. The Zephyr shell
answers a call of a function the extension does not export with silent
success, so a call that must have run prints something your step checks
for in the result's `output`, which holds what the device printed ({doc}`../cli/cov/instrumenting/embedded-reference`). The ground rules for any subclass are in {ref}`class-entries`.

```{literalinclude} ../examples/quickstart-embedded/pylib/quickstart_embedded/custom_embedded.jsonnet
:language: jsonnet
```

```{literalinclude} ../examples/quickstart-embedded/pylib/quickstart_embedded/custom_embedded.py
:language: python
:start-after: "# doc: begin example"
```

`otto -n run install` and `otto -n run uninstall` print, for this entry on a host
`dut`:

```{literalinclude} ../examples/quickstart-embedded/pylib/quickstart_embedded/custom_embedded.dry-run.out
:language: text
```

## The `kmod` kind

Built in, in both seams: a Linux kernel module, loaded with `insmod` and
unloaded with `rmmod`. A product's `kmod` and a dev tool's `kmod` are two
classes, `KmodProduct` and `KmodTool`, each registered in its own seam — the
product form can carry coverage; the dev-tool form is a plain module with none.

Of the params below, a `kmod` product needs only `artifact`. This is a
complete entry, and otto loads, unloads and tests the module with it:

```jsonnet
{ name: 'mymod', kind: 'kmod', artifact: 'module/mymod.ko', match: { id: 'dut' } }
```

Coverage is optional and separate. Its default is `"none"`, and the
`otto_kmodcov` library ([the kmodcov subtype](#the-kmodcov-subtype)) is needed
only for `coverage: 'module'`.
[Choosing a method](../cli/cov/instrumenting/kernel-modules.md#choosing-a-method)
says when to use each value and what each needs.

| Param | Meaning |
|---|---|
| `artifact` | **Required.** The local `.ko`. The stage step puts it on the host (before any install wave), `insmod` loads it from there, and otto never deletes it afterwards: `rmmod` unloads the module and the file stays until `otto run cleanup` |
| `stage_dir` | Where the stage step puts the `.ko`, as the `shell` kind |
| `install_dir` | Optional absolute directory the `.ko` is moved to, and where `insmod` loads it from ({ref}`install-dir-key`) |
| `module_name` | Defaults to the artifact stem with `-` → `_` (what `/proc/modules` shows) |
| `params` | Appended to `insmod` **unquoted**, apart from the `cov_dir=` token otto itself adds for `coverage: 'module'` — a value with whitespace is the user's to quote. `{cov_dir}`/`{name}` placeholders, as the `shell` kind; `{gcov_prefix_strip}` is refused |
| `coverage` | `"none"` (default), `"module"`, or `"kernel"` |
| `gcov_path` | Required with `coverage: 'kernel'`: the module's own subtree under `/sys/kernel/debug/gcov/`, as a full path; refused outside it |
| `cov_dir`, `instrumented`, `debug_log_globs` | As the `shell` kind, and likewise products only |

A `kmod` takes no `build_root`: its counters keep their full baked path under
`cov_dir`, so there is no strip to count.

Refused at lab load on any host missing `load`/`unload`/`lsmod` (today only a
`UnixHost`), naming the host. With `coverage: 'module'` otto appends
`cov_dir=<cov_dir>` to `params` itself so the `otto_kmodcov` runtime
({doc}`../cli/cov/instrumenting/kernel-modules`) knows where to write; a
`params` that also sets `cov_dir=` is a validation error. gcov counts arcs as
they run, so a dump taken inside a module's exit routine already holds
everything that routine executed before the dump call — `coverage: 'module'`
dumps there, and `coverage: 'kernel'` keeps a module's counters after unload
(`gcov_persist=1`, the kernel default) — so either way that coverage reaches a
run's report only when the module is unloaded before the post-run fetch, which
is what a test's teardown fixture does. The kernel wrote the counter files as root, so
every delete a `kmod` product's coverage hooks issue runs under sudo. See
{doc}`../cli/cov/instrumenting/kernel-modules` for the runtime, the worked
example, and how a report reads back what it captured.

(customize-kmod-product)=

### Customizing a `kmod` product

`WordcountWithData` is a module that reads a data file from a directory of
its own. The file is already on the host (`data_file`, here where a firmware
package installed it); after the kind's load the class creates `data_dir`
and copies the file into it, and after the kind's unload it removes the copy.
It reports installed only when the module is loaded **and** the copy is
there: otto skips an install that `is_installed` reports done, so answering
from the file alone would leave the module unloaded after a reboot. The two
fields it adds are settings keys, so the class is a
`@dataclass(kw_only=True)`. The commands need root, so they run with
`sudo=True`, and the plan spells them with the `sudo` prefix the kind's own
lines use. The same class works with `coverage: 'module'`: the kind still
loads `otto_kmodcov` first. The ground rules for any subclass are in {ref}`class-entries`.

```{literalinclude} ../examples/quickstart-kmod/pylib/quickstart_kmod/custom_kmod.jsonnet
:language: jsonnet
```

```{literalinclude} ../examples/quickstart-kmod/pylib/quickstart_kmod/custom_kmod.py
:language: python
:start-after: "# doc: begin example"
```

`otto -n run install` and `otto -n run uninstall` print, for this entry on a host
`dut`:

```{literalinclude} ../examples/quickstart-kmod/pylib/quickstart_kmod/custom_kmod.dry-run.out
:language: text
```

### As a dev tool

A dev-tool entry of `kind: 'kmod'` is a kernel module a project places on
a host as tooling — a tracer, a test driver — rather than as software under
test: `install-tools` loads it with `insmod` before any product,
`uninstall-tools` (or `cleanup`, after every product) unloads it with `rmmod`,
and it is never part of a product's `is_installed` answer.

| Param | Meaning |
|---|---|
| `artifact` | **Required.** The local `.ko`, as the product form |
| `stage_dir` | Where the `.ko` is staged before the `insmod`, as the product form |
| `install_dir` | Where the `.ko` is moved to and loaded from, as the product form ({ref}`install-dir-key`) |
| `module_name` | Defaults to the artifact stem with `-` → `_`, as the product form |
| `params` | Appended to `insmod` verbatim — **no placeholders**: a dev tool has no `cov_dir` to substitute |

Refused at lab load on any host missing `load`/`unload`/`lsmod`, naming the
host — the same check as the product form. There is no `coverage`,
`gcov_path`, `cov_dir`, `instrumented` or `debug_log_globs` param here: a dev
tool has no coverage of its own.

(customize-kmod-tool)=

#### Customizing a `kmod` dev tool

`OpenTestDriver` subclasses {class}`~otto.host.kmod_tool_kind.KmodTool`
and opens the driver's device node to the (non-root) test user after the
kind's load. The kind's `install` skips a module that is already resident,
and the added step runs either way, so it is one that is safe to repeat. The ground rules for any subclass are in {ref}`class-entries`.

```{literalinclude} ../examples/quickstart-kmod/pylib/quickstart_kmod/custom_kmod_tool.jsonnet
:language: jsonnet
```

```{literalinclude} ../examples/quickstart-kmod/pylib/quickstart_kmod/custom_kmod_tool.py
:language: python
:start-after: "# doc: begin example"
```

`otto -n run install-tools` and `otto -n run uninstall-tools` print, for this entry on a host
`dut`:

```{literalinclude} ../examples/quickstart-kmod/pylib/quickstart_kmod/custom_kmod_tool.dry-run.out
:language: text
```

The `kmodcov` subtype — otto's own coverage library declared as a `kmod` dev
tool — is documented next.

### The kmodcov subtype

`kind: 'kmodcov'` is the `kmod` dev tool with `module_name` fixed to
`otto_kmodcov`: one entry per kernel, matched by `match` exactly as any other
dev tool. Declare it only for a host that carries a `kmod` product with
`coverage: 'module'`. A `kmod` product with no coverage, or with
`coverage: 'kernel'`, needs no such entry.

| Param | Meaning |
|---|---|
| `artifact` | **Required.** The built `.ko`, as the `kmod` form |
| `stage_dir` | Where the `.ko` is staged before the `insmod`, as the `kmod` form |
| `install_dir` | Where the `.ko` is moved to and loaded from, as the `kmod` form ({ref}`install-dir-key`) |
| `params` | Appended to `insmod` verbatim, as the `kmod` form — must not set `cov_dir=`, which is the consumer's own parameter (see below) |
| `source` | Optional: the vendored directory (`otto init --kmodcov` / `otto cov kmodcov export`) this build came from, project-anchored — named in the interface-mismatch remedy below |

`module_name` is not a kmodcov key: it is fixed to `otto_kmodcov`, and declaring
it is an unknown-param error.

```jsonnet
{
  name: 'kmodcov-6.8',
  kind: 'kmodcov',
  artifact: 'build/lib/otto_kmodcov.ko',
  source: 'third_party/otto_kmodcov',
  match: { id: 'test[12]' },
}
```

Two refusals, on top of the `kmod` kind's own:

- **Wrong interface.** A built `.ko`'s `MODULE_VERSION` reports
  `<version>+kmodcov<n>`; when `n` does not match this otto's own interface
  number, the entry is refused at lab load if the file already exists, and
  the same check always runs again at `install` — so a `.ko` built later,
  after lab load found no file to check, is still refused before the
  library is ever loaded — naming the tool, the artifact, both interface
  numbers, and the re-export remedy: `otto cov kmodcov export <source>` when
  the entry declares `source`, and otherwise an instruction to re-export the
  vendored library and declare `source` so it can be named. The artifact's
  own directory is never offered: that is the build directory, and exporting
  into it would put sources where the `.ko` lands. A `.ko` with no
  `MODULE_VERSION` at all is refused the same way, naming it as not built
  from exported sources.
- **Two kmodcov entries on one host.** A host runs one kernel and holds one
  otto_kmodcov; a host whose `match` tables select two `kmodcov` entries is
  refused at lab load, naming the host and both entries.

Which product needs the library, and how otto loads it on demand before that
product's own module, is the consumer's side — see
{doc}`../cli/cov/instrumenting/kernel-modules`.

(customize-kmodcov-tool)=

#### Customizing a `kmodcov` dev tool

`LoggedKmodcov` subclasses {class}`~otto.host.kmod_tool_kind.KmodcovTool`
and prints the loaded library's version into the run's log. `super().install`
runs the kind's interface check before the load, so a subclass keeps it. A
`kmod` product with `coverage: 'module'` loads its library through this
class, and that product's plan shows the added line too. The ground rules for any subclass are in {ref}`class-entries`.

```{literalinclude} ../examples/quickstart-kmod/pylib/quickstart_kmod/custom_kmodcov_tool.jsonnet
:language: jsonnet
```

```{literalinclude} ../examples/quickstart-kmod/pylib/quickstart_kmod/custom_kmodcov_tool.py
:language: python
:start-after: "# doc: begin example"
```

`otto -n run install-tools` and `otto -n run uninstall-tools` print, for this entry on a host
`dut`:

```{literalinclude} ../examples/quickstart-kmod/pylib/quickstart_kmod/custom_kmodcov_tool.dry-run.out
:language: text
```

(docker-image-kind)=

## The `docker_image` kind

Built in, products only: a docker image, installed with `docker run -d` and
removed with `docker rm -f -v`. Registered for every host — nothing is checked
at declaration; `install` itself probes `docker` on the host's `PATH` and
fails loud naming the host when it is not.

| Param | Meaning |
|---|---|
| `image` | **Required.** A `registry/name:tag` reference, or the path of a `docker save` tarball (`.tar`, `.tar.gz`, `.tgz`) |
| `stage_dir` | Tarball form only: where the tarball is put for `docker load`, as the `shell` kind |
| `pull` | `false` (default): a reference must already be present (`docker image inspect`, fail loud naming it); `true`: `docker pull` first. Reference form only — declaring `pull: true` on a tarball entry is refused when the product is built |
| `run_args` | Extra `docker run` arguments; `{cov_dir}`/`{name}`/`{gcov_prefix_strip}` placeholders substituted as the `shell` kind does, but inserted unquoted — quote any value of your own that contains whitespace. Must not set `GCOV_PREFIX` or `GCOV_PREFIX_STRIP` in any `-e`/`--env` spelling, instrumented or not: otto sets both, and the entry is refused at lab load otherwise. `--env-file` is allowed; otto's flags come after it and win |
| `container_name` | `--name`; defaults to the product name |
| `cov_dir`, `instrumented`, `debug_log_globs` | As the `shell` kind, and likewise products only |
| `build_root` | As the `shell` kind; for an image built inside a container, the directory the build ran in there |

`install` runs `docker run -d --name <container_name> -v
<cov_dir>:<cov_dir> <run_args> -e GCOV_PREFIX=<cov_dir> -e
GCOV_PREFIX_STRIP=<n> <image>`, where `<n>` is counted from the product's
`build_root`. The two `-e` flags go only to an instrumented product
(`instrumented: true`): otto never cleans or fetches an uninstrumented one's
counters, so it does not ask it to write any — the bind mount is the whole coverage story: an instrumented
binary inside the container writes its counters under `<cov_dir>`, on the
daemon host, where the ordinary
fetcher and the default hooks already work, no collector and no host class
needed. A tarball entry's staged copy under its `stage_dir` is removed right
after a successful `docker load` — it is an intermediate the load has already
consumed, not the product itself.

Before `docker run`, after the load or pull has succeeded, `install` runs
`docker rm -v <container_name>`:

- a stopped or never-started container of that name is removed, with its
  anonymous volumes (named volumes are untouched), and install logs
  `removed stopped container <container_name> before install`; no container
  of that name is nothing to remove;
- an active container (running, paused or restarting) makes docker refuse
  the removal, and install fails with docker's own message;
- "installed" still means *running*: `is_installed` asks the daemon whether
  the container is running, so a stopped one answers not installed until the
  next install replaces it.

A host or lab install reads `is_installed` before it stages anything, so a
running container is skipped (`<name>: skipped — already installed`) and
never reaches `docker rm -v`; a stopped one is replaced as above.

Replacing a stopped container has two side effects: its `docker logs` go with
it, and for a tarball product the image it ran stays loaded but is no longer
used by any container: install never removes it.

`uninstall` runs `docker rm -f -v <container_name>` and nothing else, for a
tarball product as for a reference one (idempotent — a missing container is
not a failure). Uninstall only stops: otto removes no product image, loaded,
pulled or already there, and `cleanup` does not either;
{ref}`what cleanup leaves behind <cleanup-leaves>` says how to remove one. A
second `install` after an `uninstall` loads the tarball again; an image that
is still there is harmless.

An `image` path ending in one of the tarball suffixes above is always
`unknown` under the instrumentation scan — those suffixes are a subset of
the archive suffixes the `shell` kind's own `instrumented` row above
names, which the scan never opens — so an instrumented tarball entry
declares `instrumented: true` itself, the same as any other archive. A
reference has no local artifact for the scan to look at either,
so it too reads `unknown` unless `instrumented` says otherwise. See
{doc}`../cli/cov/instrumenting/containers` for the bind mount, the
tarball/reference split, and how a docker-compose service under test
(`[docker.use_cases]`) differs from this kind.

(customize-docker-image-product)=

### Customizing a `docker_image` product

`CheckedBanner` counts the install as done only once the container answers:
after the kind's `docker run -d` it runs a command inside the container.
`container_name` is the kind's own field (the product name unless the entry
sets it), so the class reads it rather than restating it. With `pull: true`
the kind's install lines start with `docker pull <image>`, and the
"image is present" `not checked:` line is gone. This entry is a
registry reference, which the plan never refuses, so the
`install_refused` test matters only to a tarball entry. The ground rules for
any subclass are in {ref}`class-entries`.

```{literalinclude} ../examples/quickstart-docker/pylib/quickstart_docker/custom_docker_image.jsonnet
:language: jsonnet
```

```{literalinclude} ../examples/quickstart-docker/pylib/quickstart_docker/custom_docker_image.py
:language: python
:start-after: "# doc: begin example"
```

`otto -n run install` and `otto -n run uninstall` print, for this entry on a host
`dut`:

```{literalinclude} ../examples/quickstart-docker/pylib/quickstart_docker/custom_docker_image.dry-run.out
:language: text
```

(docker-compose-kind)=

## The `docker_compose` kind

Built in, products only: a compose use-case ({doc}`../cli/docker/use-cases`)
installed as a product. Declare it on the host that should run the stack,
which must be docker-capable. `install` deploys the use-case there, as
`otto docker compose up --build --parent <that host>` would: it builds the
images the use-case's projects declare, sends the build contexts and the
compose files to the host, and runs `docker compose up`. `uninstall` takes
the stack down. {doc}`../cli/docker/deliverable` is the worked example, from
the build context to a product inside the container and its coverage.

```jsonnet
{
  name: 'api-stack',
  kind: 'docker_compose',
  use_case: 'deliverable',
  match: { id: 'docker-host' },
}
```

| Param | Meaning |
|---|---|
| `use_case` | **Required.** The name of a use-case a project declares in `[[docker.use_cases]]`. The product's own project must declare a fragment of it |
| `build` | `true` (default): build the declared images before `up`. `false`: `up` alone, so the images must already be on the host |
| `env_files` | A list of local `KEY=VALUE` files merged into the deploy's env, as `--env-file` merges them for `otto docker compose up` ({ref}`the env channels <docker-env-channels>`). A relative path is anchored to the project root |

Every key other than these three and the reserved ones (`name`, `kind` or
`class`, `match`, `variant`) is refused by name, including the keys other
kinds take (`artifact`, `stage_dir`, `cov_dir` and the rest): the kind
stages no artifact of its own and has no coverage counters.

**Lab load checks every `docker_compose` product**, for every command that
loads the lab. It refuses the lab, naming the product and its host, when one
of its `env_files` is not on disk; when its use-case is not declared, or its
own project declares no fragment of it; when its host is not
`docker_capable`; and when two products on one host name the same use-case.
Once the lab is loaded, the use-case's containers are lab hosts under the
product's host, named `<host>.<use_case>.<service>`, so a product can
`match` one before the stack has ever been deployed ({ref}`host-identity`).

**Installed and current are two questions.** The product is *installed*
when the compose project has a container of one of its services on its
host, running or not, so `uninstall` still takes down a stopped or partial
stack. It is *current*
when the stack is healthy and was deployed from the inputs this machine holds
now. An installed product that is not current is deployed again by
`otto run install` ({ref}`class-entries`, ground rule 3), and
`otto run status` lists it as out of date
({ref}`Stacks that are products <stacks-that-are-products>`).

- **Healthy**: at least one container is running, and every container that
  is not running exited with code 0, such as a one-shot job that finished.
  A container that crashed, is restarting, or was never started makes the
  stack unhealthy, so the next install repairs it. This needs Docker 20.10
  or later on the host; an older docker reads as not current every time.
- **One-off containers are not the stack**: a container you started with
  `docker compose run` under the same project counts for neither question,
  and `uninstall` leaves an exited one where it is, as `docker compose down`
  does. Remove it with `docker rm`: while any container of the project
  remains, a one-off included, `otto run cleanup` keeps the stack's staging
  directory on the host and says so.
- **The same inputs**: each deploy leaves a small receipt in its staging
  directory on the host, a digest of its inputs. It covers the compose files
  and the `env_file:` files they name, the product's `env_files`, the
  use-case's `env` with its fact references resolved, the `pass_env` values,
  and, when the product builds, every file of each image's build context
  (`context_files` included), its Dockerfile, `build_args` and `target`.
  Change any of them, and the stack is out of date.

A use-case otto refuses to resolve (two composes that declare conflicting
users for one service, say) reads as installed but not current, with a
WARNING naming why; the install that follows then stops with that error.

More about the receipt:

- It holds only two digests (one for the deploy inputs, one for the
  build), never the values themselves.
- Every live `otto docker compose up` writes it too. With `--build`, each
  build context is read once more to fingerprint it.
- No receipt on the host (its staging directory was removed, or the stack
  was never deployed by otto) reads as not current, so the next install
  deploys again.
- `pass_env` values are read from the shell that asks. A `status` or
  `install` run from a shell that lacks a variable the deploy had reads the
  stack as out of date.
- Answering "current" contacts the host: `status` and `install` list the
  stack's containers and read the receipt there.

The limits of that answer:

- One long-running service stopped cleanly while another keeps running is
  not noticed.
- A stack made only of one-shot jobs is never healthy, so it is deployed
  again on every install.
- A running container whose own `healthcheck` reports unhealthy still counts
  as running.
- What a project's adapter ({ref}`docker-project-adapter`) adds, changes or
  names is not in the receipt: a change only the adapter sees does not make
  the stack out of date.
- A base image tag that moved upstream (`FROM alpine:3.20` now naming a newer
  image) is not seen: the receipt holds the Dockerfile's text, not the image
  it pulled.
- Two lab hosts that reach the same docker daemon are not known to be one.
- A stack brought up by hand with `otto docker compose up` counts as current
  only when it was deployed with exactly the product's inputs: the same build
  (`--build` when the product builds), the same env files in the same order
  (`--env-file`), no `--env`, and no named services. Otherwise the next
  `otto run install` deploys it again.

**Order.** The product's host installs first and is torn down last
({ref}`Stacks that are products <stacks-that-are-products>`).

**Preview.** `otto -n run install` shows the build commands and the `up`
command; `otto -n run uninstall` shows the `down`. What the plan leaves out,
and how it is checked, is in {ref}`product-kind-plan`.

**Logs.** When product logs are hauled (`otto run uninstall` and `cleanup`
do it before anything is removed), each service's `docker compose logs`
lands in the product's debug directory as `<service>.log`. A stack that is
already gone has no logs to collect, which is not a failure.

The `otto docker compose` verbs reach the product's stack by their own
parent rule ({ref}`Which host <docker-which-host>`).

Otto registers the kind when it composes a project, before any init module
runs. A project that registers its own kind under the name `docker_compose`
({ref}`custom-kinds`) uses its own: registered from an init module or later,
it replaces otto's with a warning, and a name the project already holds is
left alone. Pass `overwrite=True` to `register_product_kind` to replace otto's
kind without the warning.

(customize-docker-compose-product)=

### Customizing a `docker_compose` product

`PrunedStack` removes the image the stack's build made once the stack is
down. Otto itself never removes an image ({ref}`cleanup-leaves`); this class
is the project's own code doing it. `docker image rm` fails while another
container still uses the image: the uninstall result is then not ok, and
the image stays. Its `uninstall` hook runs for both
`otto run uninstall` and `otto run cleanup`, so the image goes with either. `image` is
a field of the class, so it is a key of the entry. It must name the image the
use-case builds: a `[[docker.images]]` entry's `name` with the tag `latest`,
here `deliverable-api:latest`. The class adds an
uninstall line to the kind's plan; it adds no install step, so it does not
read `install_refused`. The ground rules for any subclass are in
{ref}`class-entries`.

```{literalinclude} ../examples/docker-deliverable/pylib/deliverable/custom_compose.jsonnet
:language: jsonnet
```

```{literalinclude} ../examples/docker-deliverable/pylib/deliverable/custom_compose.py
:language: python
:start-after: "# doc: begin example"
```

To use it, put the entry in `.otto/products.jsonnet` in place of the stack's
entry, and make the class importable through the project's
`libs` key: `libs = ["pylib"]` for the example project, which ships the
class under `pylib/` ({doc}`settings`, {ref}`class-entries`). The `custom_compose.jsonnet` file beside it is read only by otto's
docs test, never by the example project. In the
{doc}`../cli/docker/deliverable` project, with this entry in place of
its products, `otto -n run install` and `otto -n run uninstall` print:

```{literalinclude} ../examples/docker-deliverable/pylib/deliverable/custom_compose.dry-run.out
:language: text
```

(custom-kinds)=

## Custom kinds

A custom kind is a factory the project registers under a new `kind` name.
Use one when what to build depends on the host the entry is matched to (a
different class, or different arguments, per host), or for a kind of artifact
none of the built-in kinds handles. To change what a built-in kind does,
subclass its class instead ({ref}`class-entries`):

```python
# register_dev_tool_kind is the twin, in otto.host.dev_tool
from otto.host.product import register_product_kind


def make_ipk(entry, host):
    return IpkProduct(name=entry.name, **entry.params)


register_product_kind("ipk", make_ipk)
```

Register from an init module listed in `settings.toml`, like every other
extension hook. The factory gets the parsed entry (`entry.params` carries
the non-reserved keys; `entry.base_dir` anchors local paths) and the
matched host, and returns the instance to attach.

The factory may return an instance of a kind's class or of your own subclass
of one, so a custom kind can choose among subclasses per host.

**A `class` entry for your kind.** Pass the kind's class as
`kind_class=` so that a `class` entry may subclass it:
`register_product_kind("ipk", make_ipk, kind_class=IpkProduct)`. The class
needs a `from_entry(entry, host)` classmethod, which builds it from the
entry's keys, as the built-in kind classes have. `kind_class` may also be a
`"package.module:ClassName"` string, which must name the module that
defines the class, not one that re-exports it.

**Two class flags** tell otto what a kind's products are:

- `uses_cov_dir = False`: the kind writes no coverage counters of its own,
  so otto leaves its products' `cov_dir` unset and unchecked. Its `instrumented()` must then answer
  `False`. The `docker_compose` kind sets it.
- `creates_hosts = True`: installing the product brings up lab hosts that
  other products are installed on. Its host is installed first and torn
  down last ({ref}`Stacks that are products <stacks-that-are-products>`).
  The `docker_compose` kind sets it.

A kind that can tell its installed copy is out of date overrides
`is_current` ({ref}`class-entries`, ground rule 3).

A `Product` subclass written for an earlier otto keeps working: `is_current`
defaults to true and the two flags to the old behaviour. One that already
defines a member of one of these names must match it: `is_current` is
`async def is_current(self, host) -> bool`, and otto reads `uses_cov_dir`
and `creates_hosts` as class attributes.

(declared-toml-arrays)=

## The `[[products]]` and `[[dev_tools]]` arrays (deprecated)

Before the list files, a project declared its entries as arrays of tables in
`.otto/settings.toml`, with the same keys:

```toml
[[products]]
name = "firmware"
kind = "shell"
artifact = "build/fw.bin"
match = { hw_version = "rev2" }
```

The arrays still load exactly as before, but they are deprecated and are
removed in otto 0.26.0. A project whose settings hold either key, even as an
empty array, gets a warning at startup, on stderr, naming the key, the file to
move it to and the command that moves it. An entry's error names its array
(`[[products]] 'firmware'`) where a list file's entry is named by file and
index.

An array is its list's one source ({ref}`declared-list-files`): an array and a
list file for the same list refuse to load, naming both. So products and dev
tools can move one at a time.

`otto init --migrate-declared` moves them for you: it writes each array as
`.otto/products.jsonnet` / `.otto/dev_tools.jsonnet` (`.json` where no Jsonnet
binding is installed), checks that the files read back as the same entries,
and removes the arrays from `settings.toml`; `otto -n init --migrate-declared`
shows what it would write ({ref}`init-migrate-declared`). The command is
removed in otto 0.26.0 with the arrays.
