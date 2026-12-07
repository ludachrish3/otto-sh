# Defining products and tools

*How-to guide.*

Define what goes **on** your hosts: the products under test and the tools
otto installs beside them. To describe the hosts themselves, see
{doc}`../configuration/lab-config`.

This page's examples come from the worked example: otto's own test bed, whose
hosts {doc}`../developing/bed-case-study/index` defines.

Two things go on a host, and they have the same shape:

- A **{term}`product`** is a unit of the software under test. Whether the lab
  is installed is a question about its products.
- A **{term}`dev tool`** is the project's own tooling that helps test the
  product, such as a trace probe or a scratch helper. otto places and removes
  it on its own schedule, and it never counts toward whether the lab is
  installed.

Neither is ever named in lab data: lab data describes machines, and what goes
on them lives in the project's `.otto/settings.toml`. Most products need no
Python at all.

## A product

A product is one artifact, the directory it is copied to on the host, and
three command strings: install, uninstall, and a check that answers "is it
installed right now?". Declare it in `.otto/settings.toml`:

```toml
[[products]]
name = "agent"
kind = "shell"
artifact = "build/agent"
stage_dir = "/opt/agent"
install = "chmod +x /opt/agent/agent && /opt/agent/agent --install"
uninstall = "/opt/agent/agent --uninstall; rm -f /opt/agent/agent"
check = "test -x /opt/agent/agent"
match = { os_type = ["unix", "busybox"] }
```

Each key has one job:

| Key | What it does |
| --- | --- |
| `name` | The product's name in every report and listing. |
| `kind` | Which built-in behavior drives install, uninstall and check. `shell` runs the command strings. |
| `artifact` | The local file to copy, relative to the project root. |
| `stage_dir` | The directory on the host the artifact is copied to (*staged*). |
| `install`, `uninstall`, `check` | Shell commands run on the host. `check` succeeding means "installed". |
| `match` | Which hosts get the product. |

To have the file end up somewhere other than `stage_dir`, add
`install_dir = "/usr/local/bin"`: otto moves the staged file there
({ref}`install-dir-key`).

Leave a command string out and otto assumes the least:

- No `install` means that copying the artifact was the install.
- No `check` means otto assumes the product is not installed, so every
  `otto run install` copies the artifact again.
- No `uninstall` means otto runs nothing to remove it. A product with a
  process to stop stops it in `uninstall`.

otto's own `uninstall` step does not remove the staged file, though your
`uninstall` command may; `otto run cleanup` removes it either way
({ref}`the staged-file lifecycle <staged-file-lifecycle>`). Every key is in
{doc}`../configuration/declared-products-tools`.

Then install it, and ask otto whether the lab is installed:

```console
$ otto --lab bench1 run install
$ otto --lab bench1 run status
```

### Placeholders in command strings

Three placeholders expand inside `install` and `check`:

| Placeholder | Expands to |
| --- | --- |
| `{name}` | the entry's `name` |
| `{cov_dir}` | the product's {term}`coverage directory`, where an instrumented build writes its counters |
| `{gcov_prefix_strip}` | how many leading directories to strip from the build's paths, counted from the entry's `build_root` |

`uninstall` takes `{name}` and `{gcov_prefix_strip}` but refuses `{cov_dir}`:
an uninstall leaves coverage data alone, and `otto run cleanup` removes it. An
install that points an instrumented build at its coverage directory looks like
this:

```toml
[[products]]
name = "app"
kind = "shell"
artifact = "build/app"
stage_dir = "/opt/app"
install = "GCOV_PREFIX={cov_dir} GCOV_PREFIX_STRIP={gcov_prefix_strip} /opt/app/{name} --daemon"
uninstall = "pkill -x {name}; true"
check = "pgrep -x {name}"
match = { id = "dut" }
```

The whole table, with what each kind accepts, is in
{ref}`the placeholders <declared-placeholders>`.

### The `[project]` table

Declaring a product makes the `[project]` table required: the project has to
say which labs and hosts it is speaking for. The worked example declares the
four labs it works in and the boards it works on, in `lab_patterns` and
`host_patterns`, both regular expressions that must match a whole name. They
are defined in {ref}`project-scope` in {doc}`../configuration/lab-config`;
{doc}`../developing/bed-case-study/boards-of-interest` shows the table. A
minimal one names the labs:

```toml
[project]
lab_patterns = ["bench[0-9]+"]
```

### When a command string is not enough

A command string can do a lot: placeholders expand in it, and the shell can
chain checks. What it cannot carry is a value that differs per host. The
placeholders are the same on every host, and a `match` table can pick one of a
few known values but not carry a free-form one. The worked example's install
must pass each {term}`element`'s `role` from lab metadata to the agent, so that
one step is code. The entry names a class, and the class overrides the one
method:

```{literalinclude} ../examples/getting-started/.otto/settings.toml
:language: toml
:start-after: "# doc: begin product"
:end-before: "# doc: end product"
```

```{literalinclude} ../examples/getting-started/libs/gs_example/products.py
:language: python
:start-after: "# doc: begin product-class"
:end-before: "# doc: end product-class"
```

`ShellProduct` is the class every `kind = "shell"` entry builds. Every kind
has a class like it, and the base class you subclass picks the entry's kind,
so an entry with `class` has no `kind`. A subclass inherits staging, the
declared strings and those defaults, and replaces only what it overrides:
`stage`, `install`, `uninstall`, `is_installed` or `get_logs`.

The entry's other keys become the class's fields. `cov_dir` is the one
coverage-shaped thing a product declares: the host-side directory its
instrumented build writes `.gcda` counters into ({doc}`coverage` is the whole
coverage walkthrough). `staged_path(self, host)` returns where otto put the
artifact on the host, taking `stage_dir` and `install_dir` into account.

otto imports the class from the project's `libs` when it builds the entry; do
not list its module in `init`. {ref}`class-entries` has the full rules,
including fields that a subclass adds.

`otto -n run install` previews what an install would do. This class replaces
`install` without saying what its code runs, so the preview shows the entry's
lines and a note naming `AgentBinary.install` as code it cannot preview. A
subclass that overrides `plan` previews its own steps instead:
{ref}`customize-shell-product` is a worked `shell` example that does.

One rule follows: a product name is defined in data **or** in code
({ref}`one-definition`). A **{term}`provider`** is a function that computes a
host's products. The registry refuses a lab in which a `[[products]]` entry and
a provider both define one name, naming both; the entry's `class` key is how
data gets custom behavior. Products that must be computed, such as one per
version or one per run {term}`variant`, are providers, described in
{doc}`../extend/product-providers`.

Not sure whether a change belongs on the product or in the project's `install`
{term}`action`? [Which do I change?](customizing-project-instructions.md#which-do-i-change)
compares the options in one table.

### A kernel module

A Linux kernel module is a product of `kind = "kmod"`. It needs no command
strings, because otto knows the steps: `insmod` to install, `rmmod` to
uninstall, and the list of loaded modules to check. The entry is the artifact
and its hosts:

```toml
[[products]]
name = "mymod"
kind = "kmod"
artifact = "module/mymod.ko"
match = { id = "dut" }
```

That is all it takes for otto to manage the module and for tests to run
against it. Measuring the module's coverage is a separate, optional step
({ref}`coverage-kernel-module`); the `otto_kmodcov` library you may see
mentioned there is one way to collect coverage, and a module you do not
measure never needs it. {doc}`tracks/kmod` builds one module from start to
finish.

A module whose install needs one more step, such as a data file copied where
the module reads it or a device node opened to the test user, subclasses
`KmodProduct`, the class of the `kmod` kind, and keeps the kind's `insmod` by
calling `super()`:

```{literalinclude} ../examples/quickstart-kmod/pylib/quickstart_kmod/custom_kmod.py
:language: python
:start-after: "# doc: begin example"
```

The entry names the class in place of `kind`, and `data_dir`, a field the
class adds, is a key of it:

```{literalinclude} ../examples/quickstart-kmod/pylib/quickstart_kmod/custom_kmod.toml
:language: toml
```

{ref}`customize-kmod-product` explains each override and shows what
`otto -n run install` prints for it.

### The built-in kinds

| Kind | For | Its class | Section |
| --- | --- | --- | --- |
| `shell` | anything installed by shell commands | `ShellProduct` | this page |
| `kmod` | a Linux kernel module | `KmodProduct` | [A kernel module](#a-kernel-module) |
| `docker_image` | a container image | `DockerImageProduct` | {doc}`../configuration/declared-products-tools` |
| `embedded` | firmware on an embedded target | `EmbeddedProduct` | {doc}`../configuration/declared-products-tools` |
| `docker_compose` | a compose stack, which creates hosts of its own | | {ref}`stacks-that-are-products` |

A project can also register a kind of its own ({ref}`custom-kinds`).

## A dev tool

A dev tool has the product's shape and a different lifecycle. Declare it the
same way, in `[[dev_tools]]`:

```{literalinclude} ../examples/getting-started/.otto/settings.toml
:language: toml
:start-after: "# doc: begin dev-tool"
:end-before: "# doc: end dev-tool"
```

The dev-tool kinds are `shell`, `kmod` and `kmodcov`. A dev tool that needs
code names a class the same way, but the class is the dev-tool class of its
kind: `ShellTool` for the `shell` kind, not `ShellProduct`, which is refused
in `[[dev_tools]]`. {ref}`customize-shell-tool` is a worked example. A dev tool
takes no `install_order`; dev tools install one after another.

Dev tools have their own commands:

```console
$ otto --lab bench1 run install-tools
$ otto --lab bench1 run uninstall-tools
```

`otto run cleanup` also removes them. `otto run uninstall` never does, and
`otto run status` never counts them: a host carrying nothing but a debug probe
does not read as installed.

## What you get for free

With products declared and nothing else written, seven commands already work
against the lab, walking every configured project in dependency order:
`otto run install`, `uninstall`, `cleanup`, `get-logs`, `install-tools`,
`uninstall-tools` and `status`. Two of them are worth trying first.

`otto run status` reads and changes nothing. Its exit code is the answer:

| Exit code | Meaning |
| --- | --- |
| `0` | every [counted](../cli/run/defaults.md#reading-status) project is installed |
| `1` | every counted project is uninstalled |
| `2` | anything in between: a *partial* lab, which is what a half-finished install leaves behind |

```console
$ otto --lab bench1 run status
$ echo $?
0
```

`otto run install --ensure` converges rather than installs blindly: it reads
the lab's current state first. An installed lab is left alone, and a partial
lab is uninstalled whole, every product of every project, then installed again
({ref}`--recover-partial <recover-partial>`). That is exactly what a test marked
`@pytest.mark.ensure("installed")` runs before its body.

{doc}`../cli/run/defaults` is the full treatment: every flag, the walk
order across projects, what `cleanup` does and does not take off the lab, and how
to read `status`.

(several-products)=

## Several products, several hosts

A project declares one `[[products]]` entry per product. Two products on one
host are two entries whose `match` admits that host; a product for other hosts
names those in its own `match`:

```toml
[[products]]
name = "server"
kind = "shell"
artifact = "build/server"
stage_dir = "/opt/demo"
check = "test -x /opt/demo/server"
match = { id = "dut" }

[[products]]
name = "client"
kind = "shell"
artifact = "build/client"
stage_dir = "/opt/demo"
check = "test -x /opt/demo/client"
match = { id = "dut" }

[[products]]
name = "probe"
kind = "shell"
artifact = "build/probe"
stage_dir = "/opt/demo"
check = "test -x /opt/demo/probe"
match = { id = "peer[12]" }

[project]
lab_patterns = ["my_lab"]
host_patterns = ["dut", "peer[12]"]
```

`match` picks hosts from inside `[project] host_patterns` only: a host that
`match` names but `host_patterns` does not admit gets nothing. Left out,
`host_patterns` admits every host of the labs `lab_patterns` names
({ref}`project-scope`).
[Matching](../configuration/declared-products-tools.md#matching) lists every
key a `match` table takes.

A few rules keep products apart:

- **Staged files must not collide.** Two entries that would stage files with
  the same basename into one directory on one host are refused: two artifacts
  both called `app` need different `stage_dir`s
  ([when the check runs](../configuration/declared-products-tools.md)).
- **Coverage directories must not overlap.** Each product has its own
  `cov_dir`, `/tmp/<name>` by default, so their counters never mix. Two
  products on one host whose `cov_dir`s are equal or nested are refused when
  the lab loads.
- **One product, several builds.** The same product built differently for two
  hosts keeps one `name` in two entries, each with its own `match`. On each
  host the first entry that matches wins. A different `name` is a different
  product in every report.

The verbs that act on the whole lab act on all of these at once:
`otto run uninstall`, `otto run install --ensure` on a partial lab and an
`ensure("installed")` marker ({ref}`--recover-partial <recover-partial>`). In a test,
`Host.uninstall()` takes every product off that host, not only the one the test
is about. Any of these can run every product's `uninstall` in the middle of a
coverage run, which is why an `uninstall` leaves coverage data alone
({ref}`the coverage lifecycle <cov-dir-lifecycle>`).
{ref}`teardown-recipe` is the order to take it all down in.

(install-waves)=

### Installing one product before another

Give each product an `install_order` ({ref}`the key <install-order-key>`), an
integer. Products of the same order form a *wave*. Waves install from the
lowest order to the highest, and a wave finishes on every host before the next
one starts on any. Say host A's product must be up before the products of B
and C install:

```toml
[[products]]
name = "db"
kind = "shell"
artifact = "build/db"
stage_dir = "/opt/demo"
install = "/opt/demo/db --start"
check = "test -x /opt/demo/db"
match = { id = "host-a" }            # order 0: the default

[[products]]
name = "web"
kind = "shell"
artifact = "build/web"
stage_dir = "/opt/demo"
install = "/opt/demo/web --start"
check = "test -x /opt/demo/web"
install_order = 1
match = { id = "host-b" }

[[products]]
name = "cache"
kind = "shell"
artifact = "build/cache"
stage_dir = "/opt/demo"
install = "/opt/demo/cache --start"
check = "test -x /opt/demo/cache"
install_order = 1
match = { id = "host-c" }
```

`db` installs alone. Then `web` and `cache` install, on their two hosts at
the same time. A project that sets no `install_order` has one wave, order 0.
`otto -n run install` previews the waves ({ref}`dry-run-lab-verbs`), and the
`wave` column of `otto --list-products` shows each product's wave
({ref}`list-products-flag`):

```console
$ otto --lab my_lab -n run install
$ otto --lab my_lab --list-products
```

**The layers.** Every install path (`otto run install`, `otto host <id>
install`, `await host.install()`, `--ensure` and an `ensure("installed")`
marker) runs in layers, and each layer finishes on every host before the next
starts:

1. *check*: every host reads which of its products are already installed;
2. *stage*: every pending product of every order is staged;
3. *install waves*: one wave at a time, lowest order first.

So a product's `check` and its staging cannot depend on what a lower-order
product installs: only the `install` steps are ordered. A compose stack stages
inside its own `install`, and a shell product with no `stage_dir` or artifact
has no staging apart from its install, so for those the ordering covers
everything. The probes `--ensure` runs before anything installs must likewise
tolerate a lower-order prerequisite that is not there yet.

**One host, one product at a time.** The hosts run each layer concurrently with
one another. On one host, products go one at a time, in declaration order
inside a wave, so two products never share one session. Declaration order
orders products of the same wave on one host; `install_order` orders the waves.

**When a host fails.** A host whose check or staging fails, or raises (a
stopped container, a host otto cannot reach), drops out with that failure, and
the other hosts carry on to their install waves. A host that drops out does
not hold back later waves, even when it carried a lower order. In the install
waves, a host stops at its first failure, since a later product may need the
failed one, and that host drops out. The other hosts finish the wave that is
running and carry on through the project's later waves.

To stop every host instead, so that no later wave of the project starts once
any host fails, set
{ref}`halt_install_on_failure <settings-halt-install-on-failure>` in the
project's `.otto/settings.toml`. Each project reads its own:

```toml
halt_install_on_failure = true
```

Whatever the setting, a failed compose stack phase
({ref}`stacks-that-are-products`) stops the install before the other hosts,
because the stack creates hosts they may need.

An exception that a product's `install` or `uninstall` raises comes back as
that product's failed result. One raised by a check comes back as the host's
`Error` result, without a product name.

**Uninstall and cleanup** run the waves highest order first, and in reverse
declaration order inside a wave on a host, the mirror of install. They are
best-effort: a failure does not stop the later waves. Their product logs are
collected once per phase, before that phase's first teardown wave.

**A compose stack goes first.** Hosts that a `docker_compose` product creates
({ref}`stacks-that-are-products`) form the first phase on install and the last
on uninstall, and otto lists the fleet again between phases. Each phase runs
its own waves, so `install_order` compares products only within a phase: it
cannot put a product ahead of the stack's own phase.

**A host class that replaces `install` or `uninstall`** runs whole, so it
cannot be split into waves. In a phase whose products share one order it runs
whole as before. In a phase with more than one order, `otto run install`,
`uninstall` and `cleanup` refuse the whole walk before any host is touched,
naming the host. Specialize the host's per-product steps
(`install_product` and `uninstall_product`) instead, or give the phase's
products one `install_order`. A host that the compose stack creates does not
exist yet when the walk starts, so for `install` its refusal comes when the
fleet is listed again, after the stack's phase has installed.

**A project `install` body that walks the hosts itself**, calling each host's
`install` through `self.ctx.do_for_all_hosts(...)`, gets each host's own waves
but no ordering across hosts. Call `super().install()` for the waved walk
({doc}`customizing-project-instructions`).

`otto -n run install` shows the phases, a stage step and each wave, host by
host ({ref}`dry-run-lab-verbs`).

## Variants

A product can carry a `variant = "debug"` or `variant = "field"` entry beside
a generic one, and the root `--field` or `--debug` flag picks between them. A
run with neither flag is a debug run. The variant entry is the more specific
one, so it goes first, and the generic entry is the fallback:

```toml
[[products]]
name = "agent"
kind = "shell"
artifact = "build/release/agent"
variant = "field"
match = { id = "dut" }

[[products]]            # fallback: any variant
name = "agent"
kind = "shell"
artifact = "build/debug/agent"
match = { id = "dut" }
```

```console
$ otto --lab bench1 --field run install
```

`--field` installs `build/release/agent`; any other run installs the debug
build. The rules are in {ref}`product-variants`.

## Next

The seven commands above are otto's own bodies for seven
**{term}`project instructions <project instruction>`**. A project can change
what any of them do, and add flags of its own: that is
{doc}`customizing-project-instructions`.
