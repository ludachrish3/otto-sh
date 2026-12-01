# Declared products and dev tools

*Reference.*

`[[products]]` and `[[dev_tools]]` entries in `.otto/settings.toml` attach
products and dev tools to hosts without writing a provider. The two arrays
share one schema and one behavior; only the seam differs. Code providers ({doc}`../extend/product-providers`) are for products
that must be computed; a name is defined in data **or** in code
({ref}`one-definition`).

To see which hosts a product lands on, run `otto --lab X --list-products`
(`--list-tools` for dev tools); see {ref}`list-products-flag`.

To see what an install would do on those hosts before touching one, run
`otto -n run install`: for every kind below it prints each transfer and command
the product would make, and `otto -n run install-tools` does the same for dev
tools ({ref}`dry-run-lab-verbs`).

A project that declares a non-empty `[[products]]` or `[[dev_tools]]` array must
also declare its fleet in a `[project]` table; otherwise otto exits 1 at
startup with an error naming the project. See {ref}`project-scope-required` for
what to write. The same scope bounds fleet walks, `otto monitor` and coverage
collection ({ref}`project-scope-effects`).

```toml
[[products]]
name = "firmware"
kind = "shell"
artifact = "build/fw-rev2.bin"
match = { hw_version = "rev2" }

[[products]]                 # fallback: declared last, wins only when rev2 didn't
name = "firmware"
kind = "shell"
artifact = "build/fw.bin"

[[dev_tools]]
name = "trace-probe"
kind = "shell"
artifact = "tools/probe.sh"
match = { id = "bb.*", os_version = ">=3.7" }
```

Reserved keys: `name` (the product/tool identity), `match` (which hosts get
it), `variant` (which run selects it — {ref}`product-variants`), and exactly
one of `kind` (which registered kind builds it) or `class` (which
`DeclaredProduct` subclass does — {ref}`class-entries`). Every other key is a
parameter of the kind or a field of the class. A built-in kind (and any
`class =` entry) **refuses** a key it does not know — the entry fails to load,
naming the unknown key and listing the valid ones.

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

## Matching

`match` is a table ANDed across keys. A key names a fixed fact of a lab host:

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
  as `filesystem = "littlefs"`.
- A `site` or `rack` written as digits is an integer on the host.
- A key the host's family does not have never matches: `docker_capable` on an
  embedded host, `filesystem` on a unix host.

A container host that otto starts is matched too, and it has only four of
these keys: `id`, `name` (`<parent id>:<service>`), `is_virtual` (always
`true`) and `source_lab` (its parent's). Every other key never matches a
container. An entry that matches on `is_virtual = true` alone therefore also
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

A version comparison needs a **quoted** TOML string — `os_version = ">=3.7"`,
not `os_version = 3.7`. The bare number is a TOML float, which `match`
compares by equality against the host's `os_version`, never as a version; it
will not do what a specifier-prefixed string does.

A boolean key takes a bare `true` or `false`. A quoted `"true"` is a regex,
and it never matches a boolean.

An entry with no `match` at all — and an entry whose `match` is an empty
table — applies to every host: there is no clause to fail, so the entry is the
project's blanket declaration, bounded only by its `[project]` targeting below.

A key with no value on the host never matches, and neither does a metadata
key the lab does not carry. Declare a fallback entry last if one should apply.
When several entries share a `name`, the first matching one wins, in declaration order.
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
| `stage_dir` | Staging directory on the *host*, accepted by **every kind that places a file**. Must be an **absolute** path — a relative one (or a `~`, which no transfer backend expands) would mean a different directory to the transfer that puts the artifact and to the command that names it afterwards, so it is refused at lab load. Leave it empty and otto resolves it: the host's `default_dest_dir` when the host record declares one, otherwise the login user's home, read from the host once per host object. A missing directory is created (`mkdir -p`) before the artifact is transferred; only a creation that fails (no permission, a file in the way) fails staging, with the host's reason. The artifact lands at `<stage_dir>/<artifact basename>`; a `shell` product's stays there after `install` (it is the product), while the transient kinds (`kmod`, `docker_image`, the kernel-module dev tools) delete their copy once it is consumed. otto's own `uninstall` step never deletes the staged file of any kind (a `shell` product's `uninstall` is your command and may); `cleanup` removes whatever is left, and then a declared `stage_dir` that is empty ({ref}`the staged-file lifecycle <staged-file-lifecycle>`). Two entries on ONE host — products and dev tools together — that would stage the same basename into the same directory are refused at lab load, naming both. Where an entry falls back to the login home, which is only known once otto has read it from the host, the check runs again once it is known: before an entry that could collide through that home (the same basename, one entry falling back and one declaring the home's path) is staged or cleaned up. Only then is the home read, so an ordinary install costs no extra host command. An `embedded` entry has no `stage_dir`: the load is the transfer, so there is no directory to name |
| `install` / `uninstall` / `check` | optional command strings run on the host |
| `cov_dir` | host directory the product writes its coverage counters under (its `GCOV_PREFIX`); default `/tmp/<name>`. It must be an absolute, normalized path of at least two components (`/tmp/x`, never `/`, `/tmp`, a `..`, a `//` or a trailing slash), and unique and un-nested per host: two products on one host whose `cov_dir`s are equal or one inside the other are refused at lab load, naming both. The empty string is refused too |
| `debug_log_globs` | host paths or globs of the product's own debug logs, hauled into `logs/<host_id>/<product>/debug/` ({ref}`the run tree <run-tree>`) |
| `instrumented` | `true`/`false`, overriding the artifact scan — the answer for an archive (`.tar`, `.tar.gz`, `.zip`, …), which always scans `unknown` because the scan cannot see inside it |
| `build_root` | the directory the artifact's build ran in, on the machine that compiled it; otto counts `{gcov_prefix_strip}` from it ({ref}`below <declared-build-root>`). Default: the project root |

The last four are **products only**: a `[[dev_tools]]` entry naming any of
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
(`<stage_dir>/<artifact basename>`), then tries one `rmdir` on each `stage_dir`
an entry declared:

| Kind | Staged file after `install` | `uninstall` | `cleanup` |
|---|---|---|---|
| `shell` product or dev tool, and a provider's product built on the `shell` class | stays: it is the product | runs your `uninstall` command | removes the file |
| `kmod` product, `kmod` and `kmodcov` dev tools | deleted once the module is loaded | `rmmod` | removes a `.ko` a killed load left, or one `otto host stage` put with no install after it |
| `docker_image`, tarball form | deleted once `docker load` has run | `docker rm -f -v` of the container, nothing else | removes a tarball a failed `docker load` left |
| `docker_image`, reference form; `embedded` | nothing is staged | | nothing |

A `class =` entry whose class replaces `stage` is not covered: its own code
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

With `check`, every install runs it first, for each product, before anything
is staged:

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
that needs longer belongs to a project-registered kind instead.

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

```toml
[[products]]
name = "app"
kind = "shell"
artifact = "build/app"
stage_dir = "/opt/app"               # where staging puts the artifact
install = "GCOV_PREFIX={cov_dir} GCOV_PREFIX_STRIP={gcov_prefix_strip} setsid /opt/app/{name} </dev/null >/tmp/{name}.log 2>&1 &"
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

(class-entries)=

## `class` — a declared entry with its own behaviour

`class = "package.module:ClassName"` names a subclass of
{class}`~otto.host.declared_product.DeclaredProduct` importable from the
project's `libs` ({doc}`settings`). The entry's other keys are the class's fields: every `shell`
key (`artifact`, `stage_dir`, `install`, `uninstall`, `check`, `cov_dir`,
`debug_log_globs`, `instrumented`, `build_root`) and any field the subclass adds with
`@dataclass`. A class that replaces a hook replaces its key too: with
`install` overridden, an `install =` key is unused unless the override calls
`super().install(host)`. `artifact` has no default, so every entry sets it, a `class =`
entry included; the other `shell` keys are optional. A `str`, `int`, `bool`,
`Path` or `list[str]` field is checked
against the TOML value; any other annotation takes the value as written. A
field without a default must be set (a subclass that adds one uses
`@dataclass(kw_only=True)`). An unknown key, a missing required field, an
import that fails or a class that is not a `DeclaredProduct` subclass each
refuse the entry, naming it.

```toml
[[products]]
name = "firmware"
class = "my_lab_instructions.products:Firmware"
artifact = "build/fw.bin"
stage_dir = "/opt/fw"
check = "test -f /opt/fw/fw.bin"
```

```python
import otto
from otto.host import DeclaredProduct

from my_lab_instructions import Acme


class Firmware(DeclaredProduct):
    async def install(self, host):
        level = otto.get_options(Acme).debug_level
        stage = await self.resolved_stage_dir(host)
        return await host.run(f"fwload --log-level {level} {stage / self.artifact.name}")
```

The class's hooks have no `ctx` in hand, so they read a project option with
`otto.get_options(Cls)`. `ctx.options(Cls)` and `otto.get_options(Cls)` take
the same options class and return the same values: use `ctx.options` where you
have `ctx`, and `otto.get_options` where you do not. `Acme` here is the
project's options class, declared in
[A project-wide option](../setup/options-classes.md#a-project-wide-option), and
the `fwload` flag is illustrative. `install` runs under more commands than
`otto run install`: see
[which commands run which hook](../setup/options-advanced.md#which-commands-run-which-hook).

`otto -n run install` previews the declared strings; a hook the subclass
replaced is reported unchecked — `install: Firmware.install (code; no plan)` —
never as a string that will not run. A subclass that wants a real preview
overrides `plan`. `--list-products` shows the class path as the kind.

A registered kind ({ref}`custom-kinds`) is still the tool when a factory
needs the host to decide what to build, or when many entries share one shape;
`class` is for one entry that needs one method.

(one-definition)=

## One definition

A product (or dev tool) name is defined by a declared entry **or** by a
provider, never both. When a provider returns a name a declared entry placed
on the host, the lab refuses to load:

```text
[[products]] 'firmware' (project acme) is also defined by provider acme.init:products (project acme) — a product is defined in data OR in code; to give a declared entry custom behaviour, set `class = "pkg.mod:Class"` on it
```

Two entries with one name are selection, not two definitions: declaration
order, first match wins. Two providers with one name keep registration
order; the loser is listed as shadowed.

(product-variants)=

## Variants

`variant = "debug"` or `"field"` marks an entry for one run variant; an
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

`otto run install` stages `fw-debug.bin`; `otto --field run install` stages
`fw-field.bin`. An entry passed over for its variant is listed under *not
used* by `otto --lab X --list-products` as `variant 'field' (run is debug)`,
and the listing's `instrumented` column says whether each artifact carries
coverage instrumentation — the question a debug variant exists to answer
({ref}`list-products-flag`).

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
| `artifact` | the local `.llext` object; required |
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
load, naming the host. See {doc}`../cli/cov/instrumenting/embedded-reference`.

```toml
[[products]]
name = "cov_ext"
kind = "embedded"
artifact = "build/v3_7/cov_ext.stripped.llext"
call_after_load = ["cov_init"]
match = { id = "zephyr37-llext" }

[[products]]                 # same NAME, a different board's build
name = "cov_ext"
kind = "embedded"
artifact = "build/v4_4/cov_ext.stripped.llext"
call_after_load = ["cov_init"]
match = { id = "zephyr44-llext" }
```

Two entries sharing one `name` is how per-version artifacts are declared: the
first entry per name whose `match` admits the host wins, so each board gets
its own object while everything downstream — the tree's
`cov/<host_id>/cov_ext/` segment, the capture's product, the dump command —
sees a single product. Exactly one entry attaches per host, so each
version-specific entry repeats **every** param it needs: nothing is inherited
from the entry above it.

## The `kmod` kind

Built in, in both seams: a Linux kernel module, loaded with `insmod` and
unloaded with `rmmod`. A product's `kmod` and a dev tool's `kmod` are two
separate factories, each registered in its own registry — the product form
can carry coverage; the dev-tool form is a plain module with none.

Of the params below, a `kmod` product needs only `artifact`. This is a
complete entry, and otto loads, unloads and tests the module with it:

```toml
[[products]]
name = "mymod"
kind = "kmod"
artifact = "module/mymod.ko"
match = { id = "dut" }
```

Coverage is optional and separate. Its default is `"none"`, and the
`otto_kmodcov` library ([the kmodcov subtype](#the-kmodcov-subtype)) is needed
only for `coverage = "module"`.
[Choosing a method](../cli/cov/instrumenting/kernel-modules.md#choosing-a-method)
says when to use each value and what each needs.

| Param | Meaning |
|---|---|
| `artifact` | **Required.** The local `.ko`; `load` transfers it, `insmod`s it, and removes it — no staged copy is left on the host |
| `stage_dir` | Where that transfer lands before the `insmod`, as the `shell` kind |
| `module_name` | Defaults to the artifact stem with `-` → `_` (what `/proc/modules` shows) |
| `params` | Appended to `insmod` **unquoted**, apart from the `cov_dir=` token otto itself adds for `coverage = "module"` — a value with whitespace is the user's to quote. `{cov_dir}`/`{name}` placeholders, as the `shell` kind; `{gcov_prefix_strip}` is refused |
| `coverage` | `"none"` (default), `"module"`, or `"kernel"` |
| `gcov_path` | Required with `coverage = "kernel"`: the module's own subtree under `/sys/kernel/debug/gcov/`, as a full path; refused outside it |
| `cov_dir`, `instrumented`, `debug_log_globs` | As the `shell` kind, and likewise products only |

A `kmod` takes no `build_root`: its counters keep their full baked path under
`cov_dir`, so there is no strip to count.

Refused at lab load on any host missing `load`/`unload`/`lsmod` (today only a
`UnixHost`), naming the host. With `coverage = "module"` otto appends
`cov_dir=<cov_dir>` to `params` itself so the `otto_kmodcov` runtime
({doc}`../cli/cov/instrumenting/kernel-modules`) knows where to write; a
`params` that also sets `cov_dir=` is a validation error. gcov counts arcs as
they run, so a dump taken inside a module's exit routine already holds
everything that routine executed before the dump call — `coverage = "module"`
dumps there, and `coverage = "kernel"` keeps a module's counters after unload
(`gcov_persist=1`, the kernel default) — so either way that coverage reaches a
run's report only when the module is unloaded before the post-run fetch, which
is what a test's teardown fixture does. The kernel wrote the counter files as root, so
every delete a `kmod` product's coverage hooks issue runs under sudo. See
{doc}`../cli/cov/instrumenting/kernel-modules` for the runtime, the worked
example, and how a report reads back what it captured.

### As a dev tool

A `[[dev_tools]]` entry of `kind = "kmod"` is a kernel module a project places on
a host as tooling — a tracer, a test driver — rather than as software under
test: `install-tools` loads it with `insmod` before any product,
`uninstall-tools` (or `cleanup`, after every product) unloads it with `rmmod`,
and it is never part of a product's `is_installed` answer.

| Param | Meaning |
|---|---|
| `artifact` | **Required.** The local `.ko`, as the product form |
| `stage_dir` | Where the `.ko` is staged before the `insmod`, as the product form |
| `module_name` | Defaults to the artifact stem with `-` → `_`, as the product form |
| `params` | Appended to `insmod` verbatim — **no placeholders**: a dev tool has no `cov_dir` to substitute |

Refused at lab load on any host missing `load`/`unload`/`lsmod`, naming the
host — the same check as the product form. There is no `coverage`,
`gcov_path`, `cov_dir`, `instrumented` or `debug_log_globs` param here: a dev
tool has no coverage of its own.

The `kmodcov` subtype — otto's own coverage library declared as a `kmod` dev
tool — is documented next.

### The kmodcov subtype

`kind = "kmodcov"` is the `kmod` dev tool with `module_name` fixed to
`otto_kmodcov`: one entry per kernel, matched by `match` exactly as any other
dev tool. Declare it only for a host that carries a `kmod` product with
`coverage = "module"`. A `kmod` product with no coverage, or with
`coverage = "kernel"`, needs no such entry.

| Param | Meaning |
|---|---|
| `artifact` | **Required.** The built `.ko`, as the `kmod` form |
| `stage_dir` | Where the `.ko` is staged before the `insmod`, as the `kmod` form |
| `params` | Appended to `insmod` verbatim, as the `kmod` form — must not set `cov_dir=`, which is the consumer's own parameter (see below) |
| `source` | Optional: the vendored directory (`otto init --kmodcov` / `otto cov kmodcov export`) this build came from, project-anchored — named in the interface-mismatch remedy below |

`module_name` is not a kmodcov key: it is fixed to `otto_kmodcov`, and declaring
it is an unknown-param error.

```toml
[[dev_tools]]
name = "kmodcov-6.8"
kind = "kmodcov"
artifact = "build/lib/otto_kmodcov.ko"
source = "third_party/otto_kmodcov"
match = { id = "test[12]" }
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
| `pull` | `false` (default): a reference must already be present (`docker image inspect`, fail loud naming it); `true`: `docker pull` first. Reference form only — declaring `pull = true` on a tarball entry is refused when the product is built |
| `run_args` | Extra `docker run` arguments; `{cov_dir}`/`{name}`/`{gcov_prefix_strip}` placeholders substituted as the `shell` kind does, but inserted unquoted — quote any value of your own that contains whitespace. Must not set `GCOV_PREFIX` or `GCOV_PREFIX_STRIP` in any `-e`/`--env` spelling, instrumented or not: otto sets both, and the entry is refused at lab load otherwise. `--env-file` is allowed; otto's flags come after it and win |
| `container_name` | `--name`; defaults to the product name |
| `cov_dir`, `instrumented`, `debug_log_globs` | As the `shell` kind, and likewise products only |
| `build_root` | As the `shell` kind; for an image built inside a container, the directory the build ran in there |

`install` runs `docker run -d --name <container_name> -v
<cov_dir>:<cov_dir> <run_args> -e GCOV_PREFIX=<cov_dir> -e
GCOV_PREFIX_STRIP=<n> <image>`, where `<n>` is counted from the product's
`build_root`. The two `-e` flags go only to an instrumented product
(`instrumented = true`): otto never cleans or fetches an uninstrumented one's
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
declares `instrumented = true` itself, the same as any other archive. A
reference has no local artifact for the scan to look at either,
so it too reads `unknown` unless `instrumented` says otherwise. See
{doc}`../cli/cov/instrumenting/containers` for the bind mount, the
tarball/reference split, and how a docker-compose service under test
(`[docker.use_cases]`) differs from this kind.

(custom-kinds)=

## Custom kinds

Needs beyond the built-ins are a custom kind:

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

For one entry that needs one method, `class` ({ref}`class-entries`) needs no registration.
