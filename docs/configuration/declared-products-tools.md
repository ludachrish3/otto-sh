# Declared products and dev tools

*Reference.*

Every key of a `[[products]]` or `[[dev_tools]]` entry in
`.otto/settings.toml`, for each built-in kind, with the rules otto checks when
the lab loads. For a walkthrough that builds your first entry, see
{doc}`../setup/defining-products-and-tools`; to compute products in Python
instead, see {doc}`../extend/product-providers`.

A **product** is a unit of the software under test. A **dev tool** is your
project's own tooling (a trace probe, a test driver) that otto places beside
the products and that never counts toward whether a host is installed. Both are
declared in the same table shape and attached to lab hosts by a `match` table,
so most projects need no Python to describe what they install.

## At a glance

Each entry names a **kind**, which decides what otto does to install, check
and uninstall it, and which keys the entry takes. otto ships these kinds:

| Kind | `[[products]]` | `[[dev_tools]]` | What it installs | Required keys |
|---|---|---|---|---|
| [`shell`](#the-shell-kind) | yes | yes | any file, with install, check and uninstall commands you write | `artifact` |
| [`kmod`](#the-kmod-kind) | yes | yes | a Linux kernel module, with `insmod` and `rmmod` | `artifact` (a `.ko`) |
| [`kmodcov`](#the-kmodcov-subtype) | | yes | otto's `otto_kmodcov` coverage library for one kernel | `artifact` (a `.ko`) |
| [`docker_image`](#the-docker_image-kind) | yes | | a container started from an image | `image` |
| [`embedded`](#the-embedded-kind) | yes | | a Zephyr LLEXT extension, loaded into a running target | `artifact` |
| [`docker_compose`](#the-docker_compose-kind) | yes | | a compose use-case, deployed with `docker compose up` | `use_case` |

Every entry also takes the [common keys](#keys-every-entry-takes): `name`,
`kind` or `class`, `match`, `variant` and, for products, `install_order`.

This complete `.otto/settings.toml` declares a user-space agent, a kernel
module with coverage, a container image and two dev tools:

```toml
name = "acme"
version = "1.4.0"
libs = ["pylib"]

[project]
lab_patterns = ["acme-.*"]      # required once a project declares any entry

# A user-space agent, built in this repository.
[[products]]
name = "agent"
kind = "shell"
artifact = "build/agent"
stage_dir = "/opt/agent"
install = "setsid /opt/agent/agent --daemon </dev/null >/tmp/agent.log 2>&1 &"
check = "pgrep -x agent"
uninstall = "pkill -x agent; rm -f /opt/agent/agent"
match = { os_type = "unix" }

# A kernel module, with coverage collected by otto_kmodcov.
[[products]]
name = "wordcount"
kind = "kmod"
artifact = "module/wordcount.ko"
coverage = "module"
match = { id = "acme-dut.*" }

# A container image, pulled from a registry.
[[products]]
name = "banner"
kind = "docker_image"
image = "registry.example.com/acme/banner:1.4.0"
pull = true
run_args = "-p 8080:8080"
match = { docker_capable = true }

# The coverage library the kmod product above needs, built for one kernel.
[[dev_tools]]
name = "kmodcov-6.8"
kind = "kmodcov"
artifact = "build/kmodcov/otto_kmodcov.ko"
source = "third_party/otto_kmodcov"
match = { id = "acme-dut.*" }

# A helper script that tests call on every host.
[[dev_tools]]
name = "trace-probe"
kind = "shell"
artifact = "tools/probe.sh"
install_dir = "/usr/local/bin"
```

Two commands show what a declaration does before anything touches a host:

- `otto --lab <lab> --list-products` (or `--list-tools`) prints which entry
  lands on which host, which entries were passed over and why, the install
  wave and whether each artifact is instrumented for coverage
  ({ref}`list-products-flag`).
- `otto -n run install` (or `otto -n run install-tools`) prints every
  transfer and command the install would run, for every kind
  ({ref}`dry-run-lab-verbs`).

```{important}
A project that declares a non-empty `[[products]]` or `[[dev_tools]]` array
must also declare which labs it targets, in a `[project]` table. Without one,
otto exits 1 at startup with an error naming the project. `lab_patterns =
[".*"]` targets every lab;
[narrow it](lab/project-scope.md#required-once-a-project-provides-products-or-dev-tools)
to the labs the project is for. The same scope bounds fleet walks,
`otto monitor` and coverage collection ({ref}`project-scope-effects`).
```

## Keys every entry takes

These keys are reserved: otto reads them itself, whatever the kind. Every
other key is passed to the kind, which checks it.

| Key | Type | Default | Required | What it does |
|---|---|---|---|---|
| `name` | string | | yes | The product or tool's identity. Several entries may share one name; the first that matches a host wins ([Matching](#matching)). |
| `kind` | string | | one of `kind` or `class` | The registered kind that builds the entry: a built-in kind above, or one your project registers ([Custom kinds](#custom-kinds)). |
| `class` | string, `"package.module:ClassName"` | | one of `kind` or `class` | Your subclass of a kind's class, in place of `kind` ({ref}`class-entries`). |
| `match` | table | `{}` (every host) | no | Which hosts get the entry ([Matching](#matching)). |
| `variant` | `"debug"` or `"field"` | unset (any run) | no | The run variant the entry is for ({ref}`product-variants`). |
| `install_order` | integer | `0` | no; products only | The install wave the product joins ({ref}`install-order-key`). |

otto checks these keys when it reads the settings file, so a mistake stops
every command, with the entry named:

```text
entry 'fw': set exactly one of `kind` or `class`
entry 'fw': variant must be 'debug' or 'field', got 'release'
entry 'fw': install_order must be an integer, got '1'
entry 'probe': install_order is for [[products]] only, not [[dev_tools]]
```

The kind checks every other key when the lab loads. A built-in kind, and
every `class =` entry, **refuses** a key it does not know, and lists the keys
it takes:

```text
[[products]] 'x': kind 'kmod' got unknown param(s): ['bogus']; valid: artifact, stage_dir, install_dir, module_name, params, coverage, gcov_path, cov_dir, instrumented, debug_log_globs
```

A key that was renamed is refused with its new name: `dest_dir` is now
`stage_dir`.

(one-definition)=

### One definition

A product (or dev tool) name is defined by a declared entry **or** by a
provider in Python, never both. When a provider returns a name that a
declared entry placed on the same host, the lab refuses to load:

```text
[[products]] 'firmware' (project acme) is also defined by provider acme.init:products (project acme) — a product is defined in data OR in code; to give a declared entry custom behaviour, set `class = "pkg.mod:Class"` on it
```

Two entries with one name are a selection, not two definitions: the first in
declaration order whose `match` admits the host wins. Two providers that
return one name keep registration order, and the loser is listed as shadowed.

## Matching

`match` is a table of conditions, all of which must hold (they are ANDed).
Each key names a fixed fact of a lab host:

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

Each key reads the host field of the same name ({doc}`lab/host-fields`);
`element.name` and `element.id` read the host's element. A value counts as
set whether the lab entry, the host's OS profile or its inventory record
supplies it.

- `filesystem` and `loader` take the registered name a lab file writes, such
  as `filesystem = "littlefs"`.
- A `site` or `rack` written as digits is an integer on the host.
- A key the host's family does not have never matches: `docker_capable` on an
  embedded host, `filesystem` on a unix host.

For anything else a lab carries, use a dotted path into the host's or the
element's metadata: `metadata.<key>` or `element.metadata.<key>`.

### Match values

The type of the value decides how it is compared:

| Value | Meaning | Example |
|---|---|---|
| a string | a regular expression that must match the whole value | `id = "bb.*-qemu"` |
| a string that starts with `>=`, `<=`, `==`, `~=`, `!=`, `>` or `<` | a version comparison | `os_version = ">=3.7"` |
| a boolean or a number | equality | `is_virtual = true`, `slot = 3` |
| a list | any one of its values | `hw_version = ["rev2", "rev3"]` |

```toml
[[dev_tools]]
name = "trace-probe"
kind = "shell"
artifact = "tools/probe.sh"
match = { id = "bb.*", os_version = ">=3.7", "metadata.rack_row" = "A" }
```

Three spellings catch people out:

- A version comparison needs a **quoted** string: `os_version = ">=3.7"`.
  A bare `os_version = 3.7` is a TOML float, which is compared by equality,
  never as a version.
- A boolean key takes a bare `true` or `false`. A quoted `"true"` is a
  regular expression, and it never matches a boolean.
- An entry with no `match`, or an empty one, applies to every host the
  project targets: there is no condition to fail.

### How an entry is chosen

- A key that has no value on the host never matches, and neither does a
  metadata key the lab does not carry.
- When several entries share a `name`, the **first** one that matches wins,
  in declaration order. Put specific entries first and a fallback last:

  ```toml
  [[products]]
  name = "firmware"
  kind = "shell"
  artifact = "build/fw-rev2.bin"
  match = { hw_version = "rev2" }

  [[products]]                 # fallback: wins only where rev2 did not
  name = "firmware"
  kind = "shell"
  artifact = "build/fw.bin"
  ```

- Across projects, "first" follows discovery order: when two projects declare
  the same name, the entry of the project earlier in `OTTOPATH` wins, whatever
  order their init modules registered in.
- Entries are bounded by the project's `[project]` targeting, as providers
  are. A project that is skipped because a required dependency is missing
  contributes no entries at all.

### Containers

A container host that otto starts is matched too, but it has only four of
the keys above: `id` (`<parent id>.<use_case>.<service>` for a use-case's
container; {ref}`docker-container-hosts`), `name` (`<parent id>:<service>`),
`is_virtual` (always `true`) and `source_lab` (its parent's). Every other key
never matches a container, so an entry that matches on `is_virtual = true`
alone also lands on containers.

### Errors

An unknown key is a settings error at startup, and a retired spelling
(`element`, `element_id`, `element_metadata.<key>`) names the key that
replaced it:

```text
entry 'fw': unknown match key 'hw'; valid keys: ['board', 'docker_capable', 'element.id', 'element.name', 'filesystem', 'hw_version', 'id', 'ip', 'is_virtual', 'loader', 'name', 'os_name', 'os_type', 'os_version', 'rack', 'shelf', 'site', 'slot', 'source_lab', 'sw_version'], or a dotted 'metadata.<key>' / 'element.metadata.<key>' path
entry 'fw': match key 'element' is now spelled 'element.name' — a key is the host attribute path
```

A regular expression that does not compile, and a malformed version
specifier, are refused the same way.

(product-variants)=

## Variants

`variant = "debug"` or `variant = "field"` marks an entry for one run
variant; an entry without `variant` matches every run. The run's variant comes
from the root `--field` / `--debug` flag (environment variable
`OTTO_FIELD_PRODUCTS`); the default is `--debug`.

A variant entry is a more specific entry, so it goes before its fallback,
exactly as a narrower `match` does:

```toml
[[products]]
name = "fw"
kind = "shell"
variant = "field"
artifact = "build/fw-field.bin"

[[products]]            # fallback: any variant
name = "fw"
kind = "shell"
artifact = "build/fw-debug.bin"
```

```console
$ otto --lab acme run install            # stages build/fw-debug.bin
$ otto --lab acme --field run install    # stages build/fw-field.bin
```

`otto --lab acme --list-products` lists an entry passed over for its variant
under *not used*, as `variant 'field' (run is debug)`. Its `instrumented`
column says whether each artifact carries coverage instrumentation, which is
usually what a debug variant is for ({ref}`list-products-flag`).

From Python, pass `variant="field"` to
[`open_context`](../extend/python-library.md#recommended-open_context). The
lower-level `otto.context.set_variant` sets it directly, before any context is
installed (the
[manual pattern](../extend/python-library.md#bring-your-own-cli-lower-level-primitives));
a caller that does neither gets `debug`. `set_variant` refuses while a context
is installed: to run some work under another variant there, nest an
`open_context(variant=...)`.

(install-order-key)=

## `install_order` — which wave a product installs in

`install_order = <integer>` on a `[[products]]` entry puts the product in an
install wave. Products install from the lowest order to the highest, and the
products of one order install together. A product that sets nothing is
order 0:

```toml
[[products]]
name = "db"
kind = "shell"
artifact = "build/db"
match = { id = "host-a" }              # order 0: installs first

[[products]]
name = "web"
kind = "shell"
artifact = "build/web"
install_order = 1                      # installs after every order-0 product
match = { id = "host-b" }
```

| Rule | Detail |
|---|---|
| Type | A strict integer. `1` is accepted; `"1"`, `1.5` and `true` are refused, naming the entry. Negative values are allowed: `-1` installs before order 0. |
| Seam | Products only. A `[[dev_tools]]` entry that sets it is refused: dev tools install one after another, with no waves. |
| Kinds | Every kind and every `class =` entry. A Python product class can set `install_order` as a class attribute for its default; the entry's value overrides it. A provider's product has no entry: it sets the attribute in code, or keeps the class default. |

`otto --list-products` shows each product's wave in its `wave` column
({ref}`list-products-flag`). What a wave means across hosts, the order
uninstall runs in, and how a failure stops the walk are in
{ref}`install-waves`.

(install-dir-key)=

## `install_dir` — where the file ends up

otto always copies an artifact to the host's **staging directory** first
(`stage_dir`). To have the file end up somewhere else, such as a directory on
the `PATH`, set `install_dir`: otto delivers the artifact to `stage_dir`, then
moves it there, without a `mv` in your install command.

```toml
[[products]]
name = "agentctl"
kind = "shell"
artifact = "build/agentctl"
stage_dir = "/tmp/stage"
install_dir = "/usr/local/bin"         # agentctl ends up at /usr/local/bin/agentctl
```

With no `install_dir`, the file stays in `stage_dir`.

| Rule | Detail |
|---|---|
| Absolute | A relative `install_dir` fails the lab load, naming the entry. An empty string means unset. |
| Kinds | `shell` and `kmod` products; `shell`, `kmod` and `kmodcov` dev tools; and a `class =` entry whose class subclasses one of those. Every other kind refuses the key at lab load, naming the kind. |
| Privilege | The move, and the `mkdir -p` that creates a missing `install_dir`, run under `sudo` unless the session is already root, as `insmod` does. On a container they run as root without `sudo`, as its transfers do. A host that cannot run `mkdir` and `mv` refuses the key at lab load. |
| Same directory | When `install_dir` is the same directory as `stage_dir`, there is no move. |
| No collisions | Two entries on one host whose files would end at the same path, in `stage_dir` or `install_dir` alike, fail the lab load, naming both. So does an entry that stages a file of the same name into another entry's `install_dir`, since its transfer would overwrite the file moved there. |
| A replaced `stage` | The move is part of the kind's `stage` step. A `class =` subclass that replaces `stage` without calling `super().stage()` gets no move, and must put the file where `staged_path` says ([Where the staged file is](#where-the-staged-file-is)). |
| Preview | `otto -n run install` shows the move after the transfer ({ref}`dry-run-lab-verbs`). |

```{warning}
otto keeps no record of what was in `install_dir` before it ran. A file
already at `<install_dir>/<artifact basename>`, such as a system copy of
`agentctl`, is **replaced** by install (`mv -f`) and **removed** by
`otto run cleanup`. Choose a directory and a file name otto may own.
`cleanup` removes only the file, never the `install_dir` directory itself.
```

## Kinds

A kind supplies what drives an entry's verbs (install, check, uninstall) and
how its coverage counters are collected. Use a built-in kind, or a kind your
project registers ([Custom kinds](#custom-kinds)), when something brings
runtime knowledge to those verbs. Anything else is a `shell` entry, whose
verbs are the shell commands you write.

| Kind | What drives its verbs | Coverage |
|---|---|---|
| `shell` | the `install` / `check` / `uninstall` commands you write | `.gcda` files under `cov_dir`, fetched with `find` |
| `embedded` | the host's binary loader (a Zephyr LLEXT extension) | dumped over the console by the embedded collector |
| `kmod` | the kernel's module loader (`insmod` / `rmmod`) | optional: `none` (the default); `kernel`, which copies `CONFIG_GCOV_KERNEL`'s debugfs tree to `cov_dir`; or `module`, where the `otto_kmodcov` runtime dumps to `cov_dir`, for a kernel with no gcov of its own |
| `docker_image` | a docker daemon (`docker load` / `pull`, `run -d`, `rm -f`) | `.gcda` files under `cov_dir`, bind-mounted into the container |
| `docker_compose` | a compose use-case's deploy (`docker build`, `docker compose up`, `down`) | none of its own: products in its containers are collected as on any host |

Each kind is a class in `otto.host` (`docker_compose`'s is in `otto.docker`),
and you change what a kind does by subclassing it ({ref}`class-entries`).
Every kind's section below ends with a worked example of such a subclass.

## The `shell` kind

The `shell` kind copies a file to the host and runs the commands you give it.
It works in both seams, and it is often all a simple product needs.

```toml
[[products]]
name = "agent"
kind = "shell"
artifact = "build/agent"
stage_dir = "/opt/agent"
install = "chmod +x /opt/agent/agent"
check = "test -x /opt/agent/agent"
uninstall = "rm -f /opt/agent/agent"
```

### Keys

| Key | Type | Default | Products | Dev tools | What it does |
|---|---|---|---|---|---|
| `artifact` | string (path) | | **required** | **required** | The local file to copy, written with forward slashes and anchored at the project root, never at the current directory. |
| `stage_dir` | string (absolute host path) | resolved per host | yes | yes | The directory on the host that the artifact is copied into ([staging directory](#the-staging-directory)). |
| `install_dir` | string (absolute host path) | unset | yes | yes | The directory the staged file is moved to ({ref}`install-dir-key`). |
| `install` | string (shell command) | unset (no-op) | yes | yes | Run on the host after staging. |
| `check` | string (shell command) | unset | yes | yes | Exits 0 when the entry is installed ([The commands](#the-commands)). |
| `uninstall` | string (shell command) | unset (no-op) | yes | yes | Run on the host to remove the entry. May not name `{cov_dir}`. |
| `cov_dir` | string (absolute host path) | `/tmp/<name>` | yes | refused | Where the product writes its coverage counters: its `GCOV_PREFIX` ([coverage keys](#coverage-keys)). |
| `debug_log_globs` | list of strings | `[]` | yes | refused | Host paths or globs of the product's own debug logs, collected into `logs/<host_id>/<product>/debug/` ({ref}`the run tree <run-tree>`). |
| `instrumented` | boolean | unset (detected) | yes | refused | Overrides the scan that decides whether the artifact carries coverage instrumentation. |
| `build_root` | string (path) | the project root | yes | refused | The directory the artifact's build ran in; otto counts `{gcov_prefix_strip}` from it ({ref}`declared-build-root`). |

The last four keys are **products only**: a dev tool is never under test, so
it has no coverage, and a `[[dev_tools]]` entry that names one is refused:

```text
[[dev_tools]] 'trace-probe': 'cov_dir' is a product-only param (dev tools have no coverage)
```

What otto does with the coverage keys is the subject of
{doc}`../cli/cov/index`; {doc}`../setup/coverage` is the walkthrough.

### The staging directory

`stage_dir` is accepted by every kind that places a file (`shell`, `kmod`,
`kmodcov` and the tarball form of `docker_image`). The artifact lands at
`<stage_dir>/<artifact basename>`.

- **Absolute.** A relative path, or one that starts with `~` (which no
  transfer backend expands), would mean one directory to the transfer and
  another to the command that names the file afterwards, so it is refused at
  lab load.
- **Default.** Leave it unset and otto picks, per host: the host's
  `default_dest_dir` when its lab entry declares one, otherwise the login
  user's home directory, read from the host once per host object.
- **Created.** A missing directory is created (`mkdir -p`) before the
  transfer. Only a creation that fails (no permission, a file in the way)
  fails staging, with the host's reason.
- **No collisions.** Two entries on one host, products and dev tools
  together, that would stage the same basename into the same directory are
  refused at lab load, naming both. Where an entry falls back to the login
  home, which otto only knows once it has read it from the host, the check
  runs again before such an entry is staged or cleaned up. The home is read
  only then, so an ordinary install costs no extra host command.

An `embedded` entry has no `stage_dir`: the load is the transfer, so there is
no directory to name.

### The commands

`install`, `check` and `uninstall` are optional shell commands run on the
host through `host.run`:

- Without `install` or `uninstall`, that step succeeds and does nothing
  (staging already placed the file).
- Without `check`, otto assumes the entry is **not** installed, so every
  product install stages and installs it again. That is safe for what this
  kind serves.
- Each runs under the host's default command timeout, 30 seconds; the
  `shell` kind passes no `timeout` of its own. An install that needs longer
  is a subclass whose `install` passes its own `timeout`
  ({ref}`customize-shell-product`).
- A command runs with **no working directory of its own**, so a relative
  `./app` resolves against the login shell's directory, not `stage_dir`.
  Spell the path out.

With `check` set, every product install runs it first, for each product,
before anything is staged (a dev tool's `check` does not gate
`install-tools`; see {ref}`customize-shell-tool`):

| `check` result | What the install does |
|---|---|
| exits 0 | skips the product: it is neither staged nor installed, and the run prints `<name>: skipped — already installed` |
| exits non-zero | installs the product |
| raises an error (the host cannot be reached) | stops before any product is staged |

So `check` runs **before** the artifact is in place. Write it to read the host
only, never change it, and never depend on the staged file. To install a
product again, uninstall it first.

(declared-long-running)=

#### A product that keeps running

A daemon or a server under test must let go of the command once it starts,
or `install` waits on it until the timeout. End the command with `&`, and
detach the process from otto's session as well: `setsid` gives it a session
of its own, so it outlives otto's shell, and `</dev/null >log 2>&1` lets go of
the terminal:

```toml
install = "setsid /opt/app/app </dev/null >/tmp/app.log 2>&1 &"
```

A bare `/opt/app/app &` returns, but the process can be hung up when otto
closes the session. On a container host, a long-running process belongs in
the image's `CMD` instead (or in a {ref}`docker_image <docker-image-kind>`
product): otto runs `install` through `docker exec`, and the container's main
process is what docker keeps alive.

(declared-placeholders)=

### Placeholders

For **products only**, `install`, `check` and `uninstall` are expanded before
they run. A dev tool's commands are passed through untouched.

| Placeholder | Expands to | Valid in |
|---|---|---|
| `{cov_dir}` | the entry's `cov_dir`, or the `/tmp/<name>` default | `install`, `check`; refused in `uninstall` ({ref}`why <cov-dir-lifecycle>`) |
| `{name}` | the entry's `name` | all three |
| `{gcov_prefix_strip}` | the number of path components in the entry's `build_root` | all three |

```toml
[[products]]
name = "app"
kind = "shell"
artifact = "build/app"
stage_dir = "/opt/app"
install = "GCOV_PREFIX={cov_dir} GCOV_PREFIX_STRIP={gcov_prefix_strip} setsid /opt/app/{name} </dev/null >/tmp/{name}.log 2>&1 &"
```

Expansion is **strict**. Any other field name, and any conversion
(`{cov_dir!r}`), format spec (`{cov_dir:>12}`), attribute or index access or
positional field, is refused when the lab loads, naming the entry and the
valid placeholders. It is never quietly rewritten into the command that runs
on the host. Write a literal brace twice, `{{` and `}}`, as an
`awk '{{print $1}}'` program or a shell `${{VAR}}` needs.

(declared-build-root)=

#### `build_root` and `{gcov_prefix_strip}`

`GCOV_PREFIX_STRIP` drops that many leading components from the path the
build baked into the binary; {ref}`gcc's page <coverage-gcov-prefix>` says what
`GCOV_PREFIX` and `GCOV_PREFIX_STRIP` do together. otto counts the number from
`build_root`, never from the artifact, so the build need not have run yet.

- `build_root` defaults to the project root: the convention is that the
  artifact was built inside the project, at the path otto sees.
- A build that ran somewhere else (a CI checkout, or inside an image) sets
  `build_root` to that directory.
- A relative value is anchored at the project root, as `artifact` is. A
  leading `~` expands to the home directory of the machine running otto, not
  the build machine's.
- An absolute value is taken as written: otto never resolves symlinks or
  reads the directory.
- An empty value, or one that contains `..`, is refused at lab load, naming
  the entry.

Python code reads the same number as
{attr}`Product.gcov_prefix_strip <otto.host.product.Product.gcov_prefix_strip>`.

### Coverage keys

`cov_dir` must be an absolute, normalized path of at least two components:
`/tmp/x`, never `/`, `/tmp`, a path with `..` or `//`, or one with a
trailing slash. The empty string is refused. On one host, two products whose
`cov_dir`s are equal, or one inside the other, are refused at lab load, naming
both.

`instrumented` answers the question the artifact scan cannot: an archive
(`.tar`, `.tar.gz`, `.zip` and the like) always scans as `unknown`, because
the scan cannot see inside it. Set `instrumented = true` for an instrumented
archive. A product otto cannot tell is instrumented is never swept by
cleanup ([Coverage counters](#coverage-counters)).

(customize-shell-product)=

### Customizing a `shell` product

`SelfTestedAgent` keeps the entry's `install` command (`super().install`) and
then runs the installed binary's self-test, so an install that leaves a
binary that cannot start fails. Its `plan` adds that line after the kind's:
`install_refused` is true when the kind found the install will not run, and
`planned_final_path(self, host)` is where the kind's plan puts the file
({ref}`the ground rules <class-entries>` explain both). The class goes in the
project's `libs` (here `libs/gs_example/custom_shell_product.py`) and the
entry in `.otto/settings.toml`.

```{literalinclude} ../examples/getting-started/libs/gs_example/custom_shell_product.toml
:language: toml
```

```{literalinclude} ../examples/getting-started/libs/gs_example/custom_shell_product.py
:language: python
:start-after: "# doc: begin example"
```

`otto -n run install` and `otto -n run uninstall` print, for this entry on a
host `dut`:

```{literalinclude} ../examples/getting-started/libs/gs_example/custom_shell_product.dry-run.out
:language: text
```

(customize-shell-tool)=

### Customizing a `shell` dev tool

A `[[dev_tools]]` entry subclasses {class}`~otto.host.dev_tool.ShellTool`,
not `ShellProduct`. `CheckedProbe` keeps the entry's `install` command and
then runs the script once, so a probe that cannot run fails `install-tools`
rather than the first test that uses it. The ground rules for any subclass
are in {ref}`class-entries`.

`install-tools` stages and installs every dev tool each time it runs: unlike
a product install, it does not ask `is_installed` first, so an added step
runs on every `install-tools` and must be safe to repeat. A dev tool's
`check` (and an `is_installed` override) answers only whether the host is
clean (`is-clean`); with no `check`, a `shell` tool never reports installed.

```{literalinclude} ../examples/getting-started/libs/gs_example/custom_shell_tool.toml
:language: toml
```

```{literalinclude} ../examples/getting-started/libs/gs_example/custom_shell_tool.py
:language: python
:start-after: "# doc: begin example"
```

`otto -n run install-tools` and `otto -n run uninstall-tools` print, for this
entry on a host `dut`:

```{literalinclude} ../examples/getting-started/libs/gs_example/custom_shell_tool.dry-run.out
:language: text
```

## The `embedded` kind

The `embedded` kind loads a binary into an embedded target's runtime: today, a
Zephyr LLEXT extension. It is for products only. An extension has no home on a
filesystem (the load *is* the transfer), so `stage` does nothing, `install`
loads the object and `uninstall` unloads it.

```toml
[[products]]
name = "cov_ext"
kind = "embedded"
artifact = "build/v3_7/cov_ext.stripped.llext"
call_after_load = ["cov_init"]
match = { id = "zephyr37-llext" }
```

### Keys

| Key | Type | Default | Required | What it does |
|---|---|---|---|---|
| `artifact` | string (path) | | yes | The local LLEXT extension: the `.llext` file the extension's build writes, not the board's `zephyr.elf` firmware image. otto does not check the file name; only the loader can tell. |
| `call_after_load` | list of strings | `[]` | no | Exported functions called, in order, right after a successful load. `["cov_init"]` runs the embedded gcov constructor. |
| `dump_fn` | string | `"cov_dump"` | no | The exported function the embedded coverage collector calls to dump counters. Must not be empty. |
| `reset_fn` | string | `"cov_reset"` | no | The exported function {doc}`../cli/cov/clean` calls to zero the counters in place ({ref}`coverage-embedded-reset`). Must not be empty. |
| `instrumented` | boolean | unset (detected) | no | As the `shell` kind. The scan reads the extension's own `.gcda` strings. |
| `debug_log_globs` | list of strings | `[]` | no | As the `shell` kind. |

There are no placeholders, since an `embedded` entry has no command strings,
and no `stage_dir` or `build_root`: a Zephyr gcov dump never uses
`GCOV_PREFIX_STRIP`. The entry's `name` is the `<product>` segment of
{ref}`the run tree <run-tree>`.

### The host must have a binary loader

The object is pushed through `host.load`, and `is_installed` asks the loader's
own list command what is resident. An `embedded` entry matched to a host
without a loader is refused at lab load, naming the host. An entry with no
`match` matches every host, so in a lab with any other host an `embedded`
entry needs one: `match = { loader = "llext-hex" }` selects every host with
that loader. The kind is not tied to Zephyr; `llext-hex` is only the first
loader otto ships. See {doc}`../cli/cov/instrumenting/embedded-reference`.

### One product, a build per board

Two entries that share one `name` declare per-version artifacts. The first
entry whose `match` admits the host wins, so each board gets its own object,
while everything downstream (the tree's `cov/<host_id>/cov_ext/` segment, the
capture's product, the dump command) sees a single product:

```toml
[[products]]
name = "cov_ext"
kind = "embedded"
artifact = "build/v3_7/cov_ext.stripped.llext"
call_after_load = ["cov_init"]
match = { id = "zephyr37-llext" }

[[products]]                 # same name, a different board's build
name = "cov_ext"
kind = "embedded"
artifact = "build/v4_4/cov_ext.stripped.llext"
call_after_load = ["cov_init"]
match = { id = "zephyr44-llext" }
```

Exactly one entry attaches per host, so each version's entry repeats
**every** key it needs: nothing is inherited from the entry above it.

(customize-embedded-product)=

### Customizing an `embedded` product

`StoppedMathops` tells the extension to stop before the kind unloads it. A
call right after the load needs no code (`call_after_load`); a call before the
unload does, so the class overrides `uninstall`, sends the call and then runs
`super().uninstall`. `self.call(host, fn)` sends a call exactly as the kind
sends `call_after_load`'s, and `self.call_line(host, fn)` is the line a plan
shows for it, or `None` on a host with no binary loader, where the kind
refuses the install and the uninstall alike. The step comes first, so `plan`
inserts it at the front of the kind's uninstall lines.

The Zephyr shell answers a call of a function the extension does not export
with silent success, so a call that must have run prints something your step
checks for in the result's `output`, which holds what the device printed
({doc}`../cli/cov/instrumenting/embedded-reference`). The ground rules for any
subclass are in {ref}`class-entries`.

```{literalinclude} ../examples/quickstart-embedded/pylib/quickstart_embedded/custom_embedded.toml
:language: toml
```

```{literalinclude} ../examples/quickstart-embedded/pylib/quickstart_embedded/custom_embedded.py
:language: python
:start-after: "# doc: begin example"
```

`otto -n run install` and `otto -n run uninstall` print, for this entry on a
host `dut`:

```{literalinclude} ../examples/quickstart-embedded/pylib/quickstart_embedded/custom_embedded.dry-run.out
:language: text
```

## The `kmod` kind

The `kmod` kind loads a Linux kernel module with `insmod` and unloads it with
`rmmod`. It works in both seams, as two classes: `KmodProduct`, which can
carry coverage, and `KmodTool`, a plain module with none
([As a dev tool](#as-a-dev-tool)).

A `kmod` product needs only `artifact`. This is a complete entry, and otto
loads, unloads and tests the module with it:

```toml
[[products]]
name = "mymod"
kind = "kmod"
artifact = "module/mymod.ko"
match = { id = "dut" }
```

### Keys

| Key | Type | Default | Required | What it does |
|---|---|---|---|---|
| `artifact` | string (path) | | yes | The local module, which must end in `.ko`. The stage step puts it on the host before any install wave; `insmod` loads it from there. `rmmod` unloads the module and the file stays until `otto run cleanup`. |
| `stage_dir` | string (absolute host path) | resolved per host | no | Where the stage step puts the `.ko`, as the `shell` kind ([staging directory](#the-staging-directory)). |
| `install_dir` | string (absolute host path) | unset | no | The directory the `.ko` is moved to and loaded from ({ref}`install-dir-key`). |
| `module_name` | string | the artifact stem, `-` replaced by `_` | no | The name `/proc/modules` shows, which `rmmod` and the installed check use. |
| `params` | string | `""` | no | Appended to `insmod` **unquoted**: quote a value with whitespace yourself. `{cov_dir}` and `{name}` expand as in the `shell` kind; `{gcov_prefix_strip}` is refused. |
| `coverage` | `"none"`, `"module"` or `"kernel"` | `"none"` | no | How the module's coverage is collected ([Coverage](#coverage)). |
| `gcov_path` | string (host path) | | with `coverage = "kernel"` | The module's own subtree under `/sys/kernel/debug/gcov/`, as a full path. Refused outside that tree, and refused with any other `coverage`. |
| `cov_dir`, `instrumented`, `debug_log_globs` | | | no | As the `shell` kind's [coverage keys](#coverage-keys). |

A `kmod` takes no `build_root`: its counters keep their full baked path under
`cov_dir`, so there is no strip to count.

A `kmod` entry matched to a host without `load`, `unload` and `lsmod` (today,
anything but a Unix host) is refused at lab load, naming the host:

```text
[[products]] 'mymod': kind 'kmod' matched host mcu1, which has no load/unload/lsmod — only Unix hosts can carry a kernel module
```

### Coverage

Coverage is optional, and the default is `"none"`.
[Choosing a method](../cli/cov/instrumenting/kernel-modules.md#choosing-a-method)
says when to use each value and what each needs.

- `coverage = "module"` needs the `otto_kmodcov` library on the host, declared
  as a [`kmodcov` dev tool](#the-kmodcov-subtype). otto appends
  `cov_dir=<cov_dir>` to `params` itself, so the runtime knows where to
  write, and a `params` that also sets `cov_dir=` is refused. The module dumps
  its counters from its exit routine.
- `coverage = "kernel"` reads the kernel's own gcov tree, and needs
  `gcov_path`. The kernel keeps a module's counters after unload
  (`gcov_persist=1`, the kernel default).

Either way, coverage reaches a run's report only when the module is unloaded
before the post-run fetch, which is what a test's teardown fixture does. The
kernel writes the counter files as root, so every delete that a `kmod`
product's coverage hooks issue runs under `sudo`. See
{doc}`../cli/cov/instrumenting/kernel-modules` for the runtime, a worked
example, and how a report reads back what it captured.

(customize-kmod-product)=

### Customizing a `kmod` product

`WordcountWithData` is a module that reads a data file from a directory of
its own. The file is already on the host (`data_file`, here where a firmware
package installed it); after the kind's load, the class creates `data_dir`
and copies the file into it, and after the kind's unload it removes the copy.
It reports installed only when the module is loaded **and** the copy is
there: otto skips an install that `is_installed` reports done, so answering
from the file alone would leave the module unloaded after a reboot.

The two fields it adds are settings keys, so the class is a
`@dataclass(kw_only=True)`. The commands need root, so they run with
`sudo=True`, and the plan spells them with the `sudo` prefix the kind's own
lines use. The same class works with `coverage = "module"`: the kind still
loads `otto_kmodcov` first. The ground rules for any subclass are in
{ref}`class-entries`.

```{literalinclude} ../examples/quickstart-kmod/pylib/quickstart_kmod/custom_kmod.toml
:language: toml
```

```{literalinclude} ../examples/quickstart-kmod/pylib/quickstart_kmod/custom_kmod.py
:language: python
:start-after: "# doc: begin example"
```

`otto -n run install` and `otto -n run uninstall` print, for this entry on a
host `dut`:

```{literalinclude} ../examples/quickstart-kmod/pylib/quickstart_kmod/custom_kmod.dry-run.out
:language: text
```

### As a dev tool

A `[[dev_tools]]` entry of `kind = "kmod"` is a kernel module your project
places on a host as tooling (a tracer, a test driver) rather than as software
under test. `install-tools` loads it with `insmod` before any product;
`uninstall-tools`, or `cleanup` after every product, unloads it with `rmmod`.
It is never part of a product's installed answer. A module of the same name
that is already loaded is left in place, so `install-tools` can run twice.

```toml
[[dev_tools]]
name = "test-driver"
kind = "kmod"
artifact = "build/test_driver.ko"
params = "debug=1"
match = { id = "dut" }
```

| Key | Type | Default | Required | What it does |
|---|---|---|---|---|
| `artifact` | string (path) | | yes | The local `.ko`, as the product form. |
| `stage_dir` | string (absolute host path) | resolved per host | no | Where the `.ko` is staged before the `insmod`. |
| `install_dir` | string (absolute host path) | unset | no | Where the `.ko` is moved to and loaded from ({ref}`install-dir-key`). |
| `module_name` | string | the artifact stem, `-` replaced by `_` | no | As the product form. |
| `params` | string | `""` | no | Appended to `insmod` as written. Takes **no placeholders**: a dev tool has no `cov_dir`, so any `{` or `}` is refused. |

The host check is the same as the product form's. There is no `coverage`,
`gcov_path`, `cov_dir`, `instrumented` or `debug_log_globs` key: a dev tool
has no coverage of its own.

(customize-kmod-tool)=

#### Customizing a `kmod` dev tool

`OpenTestDriver` subclasses {class}`~otto.host.kmod_tool_kind.KmodTool` and
opens the driver's device node to the (non-root) test user after the kind's
load. The kind's `install` skips a module that is already resident, and the
added step runs either way, so it is one that is safe to repeat. The ground
rules for any subclass are in {ref}`class-entries`.

```{literalinclude} ../examples/quickstart-kmod/pylib/quickstart_kmod/custom_kmod_tool.toml
:language: toml
```

```{literalinclude} ../examples/quickstart-kmod/pylib/quickstart_kmod/custom_kmod_tool.py
:language: python
:start-after: "# doc: begin example"
```

`otto -n run install-tools` and `otto -n run uninstall-tools` print, for this
entry on a host `dut`:

```{literalinclude} ../examples/quickstart-kmod/pylib/quickstart_kmod/custom_kmod_tool.dry-run.out
:language: text
```

### The kmodcov subtype

`kind = "kmodcov"` is the `kmod` dev tool with `module_name` fixed to
`otto_kmodcov`: otto's own coverage library, built for one kernel. Declare one
entry per kernel, matched by `match` like any other dev tool, and only for a
host that carries a `kmod` product with `coverage = "module"`. A `kmod`
product with no coverage, or with `coverage = "kernel"`, needs none.

```toml
[[dev_tools]]
name = "kmodcov-6.8"
kind = "kmodcov"
artifact = "build/lib/otto_kmodcov.ko"
source = "third_party/otto_kmodcov"
match = { id = "test[12]" }
```

| Key | Type | Default | Required | What it does |
|---|---|---|---|---|
| `artifact` | string (path) | | yes | The built `.ko`, as the `kmod` form. |
| `stage_dir` | string (absolute host path) | resolved per host | no | Where the `.ko` is staged before the `insmod`. |
| `install_dir` | string (absolute host path) | unset | no | Where the `.ko` is moved to and loaded from ({ref}`install-dir-key`). |
| `params` | string | `""` | no | Appended to `insmod` as written, with no placeholders. Must not set `cov_dir=`, which is the consuming product's own parameter. |
| `source` | string (path) | unset | no | The vendored directory (`otto init --kmodcov` or `otto cov kmodcov export`) this build came from, anchored at the project root. It is named in the interface-mismatch fix below. |

`module_name` is not a `kmodcov` key: it is fixed to `otto_kmodcov`, and
declaring it is an unknown-key error.

Two refusals come on top of the `kmod` kind's own:

- **Wrong interface.** A built `.ko`'s `MODULE_VERSION` reports
  `<version>+kmodcov<n>`. When `n` does not match this otto's interface
  number, the entry is refused: at lab load if the file already exists, and
  again, always, at `install`, so a `.ko` built after the lab loaded is still
  refused before it is ever loaded. The message names the tool, the
  artifact, both interface numbers and the fix: `otto cov kmodcov export
  <source>` when the entry declares `source`, and otherwise an instruction to
  re-export the vendored library and declare `source`. The artifact's own
  directory is never offered, since exporting into the build directory would
  put sources where the `.ko` lands. A `.ko` with no `MODULE_VERSION` at all
  is refused as not built from exported sources.
- **Two kmodcov entries on one host.** A host runs one kernel and holds one
  `otto_kmodcov`, so a host whose `match` tables select two `kmodcov` entries
  is refused at lab load, naming the host and both entries.

Which product needs the library, and how otto loads it on demand before that
product's own module, is the consumer's side: see
{doc}`../cli/cov/instrumenting/kernel-modules`.

(customize-kmodcov-tool)=

#### Customizing a `kmodcov` dev tool

`LoggedKmodcov` subclasses {class}`~otto.host.kmod_tool_kind.KmodcovTool` and
prints the loaded library's version into the run's log. `super().install` runs
the kind's interface check before the load, so a subclass keeps it. A `kmod`
product with `coverage = "module"` loads its library through this class, and
that product's plan shows the added line too. The ground rules for any
subclass are in {ref}`class-entries`.

```{literalinclude} ../examples/quickstart-kmod/pylib/quickstart_kmod/custom_kmodcov_tool.toml
:language: toml
```

```{literalinclude} ../examples/quickstart-kmod/pylib/quickstart_kmod/custom_kmodcov_tool.py
:language: python
:start-after: "# doc: begin example"
```

`otto -n run install-tools` and `otto -n run uninstall-tools` print, for this
entry on a host `dut`:

```{literalinclude} ../examples/quickstart-kmod/pylib/quickstart_kmod/custom_kmodcov_tool.dry-run.out
:language: text
```

(docker-image-kind)=

## The `docker_image` kind

The `docker_image` kind runs a container from an image: `docker run -d` to
install, `docker rm -f -v` to uninstall. It is for products only. It can be
declared for any host; nothing is checked at declaration, and `install` itself
looks for `docker` on the host's `PATH` and fails, naming the host, when it is
not there.

The image comes in one of two forms:

::::{md-tab-set}
:::{md-tab-item} Registry reference
```toml
[[products]]
name = "banner"
kind = "docker_image"
image = "registry.example.com/acme/banner:1.4.0"
pull = true
run_args = "-p 8080:8080"
```
:::
:::{md-tab-item} docker save tarball
```toml
[[products]]
name = "banner"
kind = "docker_image"
image = "build/banner.tar"       # staged, loaded, then deleted
stage_dir = "/var/tmp/images"
instrumented = true
```
:::
::::

### Keys

| Key | Type | Default | Required | What it does |
|---|---|---|---|---|
| `image` | string | | yes | A `registry/name:tag` reference, or the local path of a `docker save` tarball. A value ending in `.tar`, `.tar.gz` or `.tgz` is a tarball. Must not be empty. |
| `stage_dir` | string (absolute host path) | resolved per host | no | Tarball form only: where the tarball is put for `docker load` ([staging directory](#the-staging-directory)). |
| `pull` | boolean | `false` | no | Reference form only. `false`: the image must already be on the host (`docker image inspect`), or install fails naming it. `true`: `docker pull` first. `pull = true` on a tarball entry is refused. |
| `run_args` | string | `""` | no | Extra `docker run` arguments. `{cov_dir}`, `{name}` and `{gcov_prefix_strip}` expand as in the `shell` kind, but the text is inserted unquoted: quote any value of your own that contains whitespace. |
| `container_name` | string | the product `name` | no | The container's `--name`. |
| `cov_dir`, `instrumented`, `debug_log_globs` | | | no | As the `shell` kind's [coverage keys](#coverage-keys). |
| `build_root` | string (path) | the project root | no | As the `shell` kind; for an image built inside a container, the directory the build ran in there. |

`run_args` must not set `GCOV_PREFIX` or `GCOV_PREFIX_STRIP`, in any `-e` or
`--env` spelling, instrumented or not: otto sets both, and the entry is
refused at lab load otherwise. `--env-file` is allowed; otto's own flags come
after it and win.

### What install and uninstall run

`install` loads or pulls the image, then runs:

```text
docker run -d --name <container_name> -v <cov_dir>:<cov_dir> <run_args> -e GCOV_PREFIX=<cov_dir> -e GCOV_PREFIX_STRIP=<n> <image>
```

where `<n>` is counted from the product's `build_root`. The two `-e` flags go
only to a product with `instrumented = true`: otto never cleans or fetches an
uninstrumented product's counters, so it does not ask it to write any. The
bind mount is the whole coverage story: an instrumented binary inside the
container writes its counters under `<cov_dir>` on the daemon's host, where
otto's ordinary fetcher collects them. A tarball's staged copy is removed
right after a successful `docker load`.

Before `docker run`, `install` runs `docker rm -v <container_name>`:

- A stopped or never-started container of that name is removed, with its
  anonymous volumes (named volumes are untouched), and install logs
  `removed stopped container <container_name> before install`. No container
  of that name is nothing to remove.
- An active container (running, paused or restarting) makes docker refuse
  the removal, and install fails with docker's own message.
- *Installed* means **running**: `is_installed` asks the daemon whether the
  container is running, so a stopped one reads as not installed until the
  next install replaces it.

A host or lab install reads `is_installed` before it stages anything, so a
running container is skipped (`<name>: skipped — already installed`) and
never reaches `docker rm -v`. Replacing a stopped container discards its
`docker logs`, and for a tarball product the image it ran stays loaded but
unused: install never removes it.

`uninstall` runs `docker rm -f -v <container_name>` and nothing else, for
both forms. A missing container is not a failure. otto removes no product
image, whether loaded, pulled or already there, and `cleanup` does not
either; {ref}`what cleanup leaves behind <cleanup-leaves>` says how to remove
one. A second `install` after an `uninstall` loads the tarball again; an image
that is still there is harmless.

### Coverage and the instrumentation scan

A tarball always scans as `unknown`, because the scan never opens an archive,
and a reference has no local file to scan at all. So an instrumented image, in
either form, declares `instrumented = true` itself. See
{doc}`../cli/cov/instrumenting/containers` for the bind mount, the two forms,
and how a compose service under test (`[docker.use_cases]`) differs from this
kind.

(customize-docker-image-product)=

### Customizing a `docker_image` product

`CheckedBanner` counts the install as done only once the container answers:
after the kind's `docker run -d`, it runs a command inside the container.
`container_name` is the kind's own field (the product name unless the entry
sets it), so the class reads it rather than restating it. With `pull = true`
the kind's install lines start with `docker pull <image>`, and the "image is
present" `not checked:` line is gone. This entry is a registry reference,
which the plan never refuses, so the `install_refused` test matters only to a
tarball entry. The ground rules for any subclass are in {ref}`class-entries`.

```{literalinclude} ../examples/quickstart-docker/pylib/quickstart_docker/custom_docker_image.toml
:language: toml
```

```{literalinclude} ../examples/quickstart-docker/pylib/quickstart_docker/custom_docker_image.py
:language: python
:start-after: "# doc: begin example"
```

`otto -n run install` and `otto -n run uninstall` print, for this entry on a
host `dut`:

```{literalinclude} ../examples/quickstart-docker/pylib/quickstart_docker/custom_docker_image.dry-run.out
:language: text
```

(docker-compose-kind)=

## The `docker_compose` kind

The `docker_compose` kind installs a compose use-case
({doc}`../cli/docker/use-cases`) as a product. It is for products only.
Declare it on the host that should run the stack, which must be
docker-capable. `install` deploys the use-case there, as
`otto docker compose up --build --parent <that host>` would: it builds the
images the use-case's projects declare, sends the build contexts and compose
files to the host, and runs `docker compose up`. `uninstall` takes the stack
down. {doc}`../cli/docker/deliverable` is the worked example, from the build
context to a product inside the container and its coverage.

```toml
[[products]]
name = "api-stack"
kind = "docker_compose"
use_case = "deliverable"
env_files = ["deploy/lab.env"]
match = { id = "docker-host" }
```

### Keys

| Key | Type | Default | Required | What it does |
|---|---|---|---|---|
| `use_case` | string | | yes | The name of a use-case declared in `[[docker.use_cases]]`. The product's own project must declare a fragment of it. Must not be empty. |
| `build` | boolean | `true` | no | `true`: build the declared images before `up`. `false`: `up` alone, so the images must already be on the host. |
| `env_files` | list of strings (paths) | `[]` | no | Local `KEY=VALUE` files merged into the deploy's environment, as `--env-file` merges them for `otto docker compose up` ({ref}`the env channels <docker-env-channels>`). A relative path is anchored at the project root. |

Every other key except the common ones is refused by name, including the keys
other kinds take (`artifact`, `stage_dir`, `cov_dir` and the rest): the kind
stages no artifact of its own and has no coverage counters.

### Checks at lab load

Every command that loads the lab checks every `docker_compose` product, and
refuses the lab, naming the product and its host, when:

- one of its `env_files` is not on disk;
- its use-case is not declared, or its own project declares no fragment of
  it;
- its host is not `docker_capable`;
- two products on one host name the same use-case.

Once the lab is loaded, the use-case's containers are lab hosts under the
product's host, named `<host>.<use_case>.<service>`, so another product can
`match` one before the stack has ever been deployed ({ref}`host-identity`).

### Installed and current

Two questions decide what `install` and `status` do with a stack:

- **Installed**: the compose project has a container of one of its services
  on its host, running or not. So `uninstall` still takes down a stopped or
  partial stack.
- **Current**: the stack is healthy, and was deployed from the inputs this
  machine holds now. An installed product that is not current is deployed
  again by `otto run install` ({ref}`class-entries`, ground rule 3), and
  `otto run status` lists it as out of date
  ({ref}`Stacks that are products <stacks-that-are-products>`).

A stack is **healthy** when at least one container is running and every
container that is not running exited with code 0, such as a one-shot job that
finished. A container that crashed, is restarting or never started makes the
stack unhealthy, so the next install repairs it. This needs Docker 20.10 or
later on the host; an older docker reads as not current every time.

A one-off container that you started with `docker compose run` under the same
project counts for neither question, and `uninstall` leaves an exited one
where it is, as `docker compose down` does. Remove it with `docker rm`: while
any container of the project remains, a one-off included, `otto run cleanup`
keeps the stack's staging directory on the host and says so.

A use-case that otto refuses to resolve (two composes that declare
conflicting users for one service, for example) reads as installed but not
current, with a WARNING naming why; the install that follows then stops with
that error.

:::{admonition} How otto knows a stack is current: the deploy receipt
:collapsible:

Each deploy leaves a small receipt in its staging directory on the host: a
digest of its inputs. It covers the compose files and the `env_file:` files
they name, the product's `env_files`, the use-case's `env` with its fact
references resolved, the `pass_env` values, and, when the product builds,
every file of each image's build context (`context_files` included), its
Dockerfile, `build_args` and `target`. Change any of them, and the stack is
out of date.

- The receipt holds only two digests (one for the deploy inputs, one for the
  build), never the values themselves.
- Every live `otto docker compose up` writes it too. With `--build`, each
  build context is read once more to fingerprint it.
- No receipt on the host (its staging directory was removed, or otto never
  deployed the stack) reads as not current, so the next install deploys
  again.
- `pass_env` values are read from the shell that asks. A `status` or
  `install` run from a shell that lacks a variable the deploy had reads the
  stack as out of date.
- Answering "current" contacts the host: `status` and `install` list the
  stack's containers and read the receipt there.

What the answer does not see:

- One long-running service stopped cleanly while another keeps running.
- A stack made only of one-shot jobs is never healthy, so it is deployed
  again on every install.
- A running container whose own `healthcheck` reports unhealthy still counts
  as running.
- What a project's adapter ({ref}`docker-project-adapter`) adds, changes or
  names is not in the receipt.
- A base image tag that moved upstream (`FROM alpine:3.20` now naming a newer
  image): the receipt holds the Dockerfile's text, not the image it pulled.
- Two lab hosts that reach the same docker daemon are not known to be one.
- A stack brought up by hand with `otto docker compose up` counts as current
  only when it was deployed with exactly the product's inputs: the same build
  (`--build` when the product builds), the same env files in the same order
  (`--env-file`), no `--env`, and no named services. Otherwise the next
  `otto run install` deploys it again.
:::

### Order, preview and logs

- **Order.** The product's host installs first and is torn down last
  ({ref}`Stacks that are products <stacks-that-are-products>`).
- **Preview.** `otto -n run install` shows the build commands and the `up`
  command; `otto -n run uninstall` shows the `down`. What the plan leaves out,
  and how it is checked, is in {ref}`product-kind-plan`.
- **Logs.** When product logs are collected (`otto run uninstall` and
  `cleanup` do it before anything is removed), each service's
  `docker compose logs` lands in the product's debug directory as
  `<service>.log`. A stack that is already gone has no logs to collect, which
  is not a failure.

The `otto docker compose` verbs reach the product's stack by their own parent
rule ({ref}`Which host <docker-which-host>`).

otto registers this kind when it composes a project, before any init module
runs. A project that registers its own kind under the name `docker_compose`
([Custom kinds](#custom-kinds)) uses its own: registered from an init module
or later, it replaces otto's with a warning, and a name the project already
holds is left alone. Pass `overwrite=True` to `register_product_kind` to
replace otto's kind without the warning.

(customize-docker-compose-product)=

### Customizing a `docker_compose` product

`PrunedStack` removes the image the stack's build made once the stack is
down. otto itself never removes an image ({ref}`cleanup-leaves`); this class is
the project's own code doing it. `docker image rm` fails while another
container still uses the image: the uninstall result is then not OK, and the
image stays. Its `uninstall` hook runs for both `otto run uninstall` and
`otto run cleanup`, so the image goes with either.

`image` is a field of the class, so it is a key of the entry. It must name the
image the use-case builds: a `[[docker.images]]` entry's `name` with the tag
`latest`, here `deliverable-api:latest`. The class adds an uninstall line to
the kind's plan; it adds no install step, so it does not read
`install_refused`. The ground rules for any subclass are in
{ref}`class-entries`.

```{literalinclude} ../examples/docker-deliverable/pylib/deliverable/custom_compose.toml
:language: toml
```

```{literalinclude} ../examples/docker-deliverable/pylib/deliverable/custom_compose.py
:language: python
:start-after: "# doc: begin example"
```

To use it, put the entry in `.otto/settings.toml` in place of the stack's
`[[products]]` entry, and make the class importable through the project's
`libs` key: `libs = ["pylib"]` for the example project, which ships the class
under `pylib/` ({doc}`settings`, {ref}`class-entries`). The
`custom_compose.toml` file beside it is read only by otto's docs test, never by
the example project. In the {doc}`../cli/docker/deliverable` project, with
this entry in place of its products, `otto -n run install` and
`otto -n run uninstall` print:

```{literalinclude} ../examples/docker-deliverable/pylib/deliverable/custom_compose.dry-run.out
:language: text
```

## Coverage counters and staged files

Two rules decide what each verb leaves on a host:

- **Uninstall unloads; cleanup removes what otto placed**, coverage counters
  included.
- **Uninstall leaves the staged file; cleanup removes it.**

(cov-dir-lifecycle)=

### Coverage counters

Because uninstall must leave coverage alone, `uninstall` may not name
`{cov_dir}` (it is refused at lab load). otto clears, collects and removes the
counters of the instrumented products on the `[coverage] hosts` at these
points, and no others:

| When | What otto does |
|---|---|
| `otto test` with coverage on (automatic or `--cov`), before the first test | clears every product's counters (`--cov-clean`, on by default) |
| `otto test`, after the last test | fetches every product's counters, then clears those of each product that captured ({doc}`../cli/cov/during-tests`) |
| `otto cov get` | fetches; clears only with `--clean` ({doc}`../cli/cov/get`) |
| `otto cov clean` | clears ({doc}`../cli/cov/clean`) |
| `otto run uninstall`, `--recover-partial`, `ensure("uninstalled")`, `Host.uninstall()` | neither: they run each product's own `uninstall`, which leaves `cov_dir` alone |
| `otto run cleanup`, `ensure("clean")`, `Host.cleanup()` | removes its counters and the directories they leave empty |

Counters add up between the two `otto test` rows, across every install and
uninstall the tests do.

- A `cov_dir` that survived the first clear (which removes a `cov_dir` it
  leaves empty) and is gone at collection loses that product's coverage, and
  otto logs a WARNING naming the directory, the host and the product.
- A `cov_dir` that did not exist after that clear stays quiet: gcov creates it
  the first time the product exits, so a product the tests never ran has
  none.
- With `--no-cov-clean`, and for a standalone `otto cov get`, otto has no
  record of what existed, and a missing directory is only a DEBUG line.

Cleanup's removal is narrow. Under each instrumented product's `cov_dir` it
deletes regular files named `*.gcda`, then each directory that is left empty,
and nothing else. `cov_dir` itself goes too when the session can remove it;
one it cannot remove (its parent is root's, as `/var/cov` is) stays, empty. A
`cov_dir` that also holds other files keeps them, and itself, and the
directories that lead to them. Either way cleanup logs at INFO that the
`cov_dir` was kept, and counts the product clean. `is-clean` asks the same
question: any counter, or any empty directory under a `cov_dir`, left means
not clean.

A `docker_image` or `kmod` product's `cov_dir` is root-owned, so its removal
runs through `sudo`; the check runs without `sudo` first and re-runs elevated
only when it cannot read the directory. A product otto cannot tell is
instrumented (`instrumented` unset on a build the scan reads as unknown) is
never swept.

A cleanup that removes counters while `otto test --cov` is running discards
what was collected so far, and logs a WARNING once per run, whichever way it
was reached (`ensure("clean")`, a project's cleanup, or a test's own
`await host.cleanup()`). A coverage suite therefore marks itself
`ensure("uninstalled")` rather than `ensure("clean")`
({doc}`../setup/test-reference`). A cleanup from another invocation while a run
on the same lab is still collecting is a user error that the bed lease and
reservations exist to prevent; otto does not detect it.

Clearing deletes the `.gcda` files under `cov_dir`, the only place a
file-backed product's counters persist. A kernel module's counters are also in
its memory while it is loaded, and an embedded product's live only there:
clearing zeroes them in place through each product's reset hook, and an
embedded product loses its counts when it is unloaded
({ref}`coverage-embedded-reset`). A process that is still running keeps its
counts through a clear
({ref}`zeroing a running process <coverage-clean-running-process>`).

(staged-file-lifecycle)=

### Staged files

otto's own `uninstall` step only stops, exits or unloads, so it never removes
the file otto staged. A `shell` product's `uninstall` is your command and may
remove it, as the examples' `rm -f` does. `cleanup` removes it either way,
after the dev tools are uninstalled, by its declared path
(`<stage_dir>/<artifact basename>`, or `<install_dir>/<artifact basename>` when
the entry sets an `install_dir`), then tries one `rmdir` on each `stage_dir`
an entry declared:

| Kind | Staged file after `install` | `uninstall` | `cleanup` |
|---|---|---|---|
| `shell` product or dev tool, and a provider's product built on the `shell` class | stays: it is the product | runs your `uninstall` command | removes the file |
| `kmod` product, `kmod` and `kmodcov` dev tools | stays, in `stage_dir` or its `install_dir`: `insmod` runs on it there | `rmmod` | removes the `.ko` |
| `docker_image`, tarball form | deleted once `docker load` has run | `docker rm -f -v` of the container, nothing else | removes a tarball a failed `docker load` left |
| `docker_image`, reference form; `embedded` | nothing is staged | | nothing |

A `class =` entry whose class replaces `stage` is not covered: its own code
decides where the file goes. A path that is absent is success, and a file that
exists and cannot be removed fails the cleanup, naming it. `is-clean` is false
while such a file remains, so `ensure("clean")` runs cleanup for it. It asks
about files only: an empty `stage_dir` does not make a host unclean. What the
removal leaves, and the one cost of naming a file by its declaration, is in
{ref}`what cleanup leaves behind <cleanup-leaves>`.

(class-entries)=

## `class` — customizing a kind

Each built-in kind is a class in `otto.host`, or in `otto.docker` for
`docker_compose`. To change what one entry does, subclass the class of the
kind you want, override the hook that differs, and name your class with
`class = "package.module:ClassName"` in place of `kind`. The class must be
importable from the project's `libs` ({doc}`settings`).

```toml
[[products]]
name = "agent"
class = "acme_lib.products:SelfTestedAgent"   # a subclass of otto.host.ShellProduct
artifact = "build/agent"
stage_dir = "/opt/agent"
install = "chmod +x /opt/agent/agent"
```

**The base class picks the kind.** A `class =` entry is parsed exactly as an
entry of its base class's kind: the same keys, the same defaults, the same
refusals. A subclass of {class}`~otto.host.kmod_kind.KmodProduct` is a `kmod`
product, so its plan shows the kind's `insmod` and `rmmod` lines, and a
`coverage = "module"` entry still loads `otto_kmodcov` first.

| Kind | `[[products]]` class | `[[dev_tools]]` class | Worked example |
|---|---|---|---|
| `shell` | `otto.host.ShellProduct` | `otto.host.ShellTool` | {ref}`product <customize-shell-product>`, {ref}`dev tool <customize-shell-tool>` |
| `kmod` | `otto.host.KmodProduct` | `otto.host.KmodTool` | {ref}`product <customize-kmod-product>`, {ref}`dev tool <customize-kmod-tool>` |
| `kmodcov` | | `otto.host.KmodcovTool` | {ref}`dev tool <customize-kmodcov-tool>` |
| `docker_image` | `otto.host.DockerImageProduct` | | {ref}`product <customize-docker-image-product>` |
| `embedded` | `otto.host.EmbeddedProduct` | | {ref}`product <customize-embedded-product>` |
| `docker_compose` | `otto.docker.DockerComposeProduct` | | {ref}`product <customize-docker-compose-product>` |

A product class in `[[dev_tools]]`, a dev-tool class in `[[products]]`, or a
class that subclasses none of these refuses the entry, naming the class to
subclass. So do an unknown key, a missing required field and an import that
fails. A `class` value that is not `package.module:ClassName` is refused when
the settings file is read.

### The ground rules

1. **Call `super()` to keep the kind's step.** `await super().install(host)`
   runs what the kind does (the `install` command, the `insmod`, the
   `docker run`); your code runs before or after it. A hook that does not call
   `super()` replaces the kind's step, and the kind's key for it (`install =`
   on a `shell` entry, say) is then unused. A step you add runs even when the
   kind skipped its own (a `kmod` dev tool already resident skips the
   `insmod`), so make it safe to repeat.

   The hooks are `async def stage/install/uninstall(self, host) -> Result`,
   `async def is_installed(self, host) -> bool` and
   `def plan(self, host) -> ProductPlan`. A step runs a command with
   `await host.run(cmd)`, which passes the string to the host's shell and
   returns a `Result` (`is_ok` is false when the command fails; it does not
   raise). A command that needs root takes `sudo=True`; `plan` does not see
   that, so write its line as `sudo <cmd>` yourself. Return the first failed
   result and skip the steps after it, as every example does: a failed install
   stops the install of the entries after it, while uninstall still tries
   every entry.
2. **A field you add is a settings key.** Decorate the class with
   `@dataclass(kw_only=True)` and the field's name becomes a key of the entry.
   A `str`, `int`, `bool`, `Path` or `list[str]` field is checked against the
   TOML value; any other annotation takes the value as written. A field with
   no default must be set. A field added without `@dataclass` is refused,
   saying so. The kind classes are dataclasses already, so a hook reads your
   field, and the kind's own keys, as `self.<name>`.
3. **`is_installed` is true only when the kind's own answer is.** otto reads
   `is_installed` before every product install and skips a product that
   answers true (`install-tools` does not ask a dev tool:
   {ref}`customize-shell-tool`). Ask `await super().is_installed(host)` first
   and add your own check after it, so a host that lost the kind's half (a
   module unloaded by a reboot) is installed again.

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
   kind's plan found the install will not run; add an install line only when
   it is false. It covers only what the plan can know: a fact listed under
   `unchecked` (the `kmodcov` interface check, `docker` on the `PATH`) can
   still fail the real install, and then no step after it runs.

   | Kind | `install_refused` is true when |
   |---|---|
   | `shell`, `kmod`, `kmodcov` | no staging directory exists: no `stage_dir`, no `default_dest_dir`, and a host with no login home (an embedded target). A login home the plan has not read yet shows as `<login home>` and is not a refusal |
   | `kmod` with `coverage = "module"` | that, or the host has no `kmodcov` dev tool to load first |
   | `docker_image` | the tarball form with no staging directory; a registry reference is never refused in the plan |
   | `embedded` | the host has no binary loader |
   | `docker_compose` | the use-case does not resolve on the host (its plan's `unchecked` line says why) |

   Only an `embedded` product refuses its uninstall as well (its plan's
   uninstall list is then empty), so an added uninstall line is tested only
   there; every other kind always shows its uninstall lines. A step that runs
   before the kind's goes in with `insert(0, ...)`.

### Where the staged file is

A plan must not read the host. For the file the kind stages, call
`planned_final_path(self, host)` ({func}`~otto.host.planned_final_path`), the
path the kind's plan names for it. For the directory alone, call
`self.planned_stage_dir(host)`, which returns the directory the kind's plan
names (`None` when it refuses, or when the kind stages nothing: an embedded
product, or a docker image pulled by reference).

A hook, which may read the host, gets the staged file's real path from
`await staged_path(self, host)` ({func}`~otto.host.staged_path`), and the
directory alone from `await self.resolved_stage_dir(host)`. `staged_path` and
`planned_final_path` name the file's final place, the `install_dir` when the
entry sets one, so a class that replaces `stage` must put the file there
({ref}`install-dir-key`).

### Without a `plan` override

otto still shows the kind's lines and adds a noted step
({ref}`noted step <noted-step>`) for each hook your class replaces, under
`not checked:`. When the kind has lines for that hook:

```text
install: WordcountWithData.install replaces KmodProduct.install (code, not previewed); the install steps shown run only if it calls super().install(); override plan() to describe it
```

and when it has none (the `Agent` class of {doc}`../setup/options-classes`,
whose entry has no `install` key):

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

**A class or a custom kind?** A subclass changes what one kind does, for the
entries that name it. A registered kind ([Custom kinds](#custom-kinds)) is for
a factory that must choose what to build from the host it is matched to, or
for a kind of artifact that none of the built-in kinds handles.

(custom-kinds)=

## Custom kinds

A custom kind is a factory your project registers under a new `kind` name.
Use one when what to build depends on the host the entry is matched to (a
different class, or different arguments, per host), or for a kind of artifact
none of the built-in kinds handles. To change what a built-in kind does,
subclass its class instead ({ref}`class-entries`).

```python
# register_dev_tool_kind is the twin, in otto.host.dev_tool
from otto.host.product import register_product_kind


def make_ipk(entry, host):
    return IpkProduct(name=entry.name, **entry.params)


register_product_kind("ipk", make_ipk)
```

```toml
[[products]]
name = "router-fw"
kind = "ipk"                 # the name registered above
package = "build/router-fw.ipk"
```

Register from an init module listed in `settings.toml`, like every other
extension hook. The factory gets the parsed entry and the matched host, and
returns the instance to attach:

- `entry.params` carries every key that is not reserved;
- `entry.base_dir` is the declaring project's root, which local paths are
  anchored at.

The factory should check its keys and raise `ValueError` naming the entry on a
bad one, so a wrongly declared entry fails the lab load, as a built-in kind's
does. It may return an instance of a kind's class or of your own subclass of
one, so a custom kind can choose among subclasses per host.

**A `class =` entry for your kind.** Pass the kind's class as `kind_class=` so
that a `class =` entry may subclass it:
`register_product_kind("ipk", make_ipk, kind_class=IpkProduct)`. The class
needs a `from_entry(entry, host)` classmethod, which builds it from the entry's
keys, as the built-in kind classes have. `kind_class` may also be a
`"package.module:ClassName"` string, which must name the module that defines
the class, not one that re-exports it.

**Two class flags** tell otto what a kind's products are:

| Flag | Default | Set it to say | Set by |
|---|---|---|---|
| `uses_cov_dir = False` | `True` | the kind writes no coverage counters of its own, so otto leaves its products' `cov_dir` unset and unchecked. Its `instrumented()` must then answer `False`. | `docker_compose` |
| `creates_hosts = True` | `False` | installing the product brings up lab hosts that other products are installed on. Its host is installed first and torn down last ({ref}`Stacks that are products <stacks-that-are-products>`). | `docker_compose` |

A kind that can tell its installed copy is out of date overrides
`is_current` ({ref}`class-entries`, ground rule 3).

A `Product` subclass written for an earlier otto keeps working: `is_current`
defaults to true and the two flags to the old behavior. One that already
defines a member of one of these names must match it: `is_current` is
`async def is_current(self, host) -> bool`, and otto reads `uses_cov_dir` and
`creates_hosts` as class attributes.
