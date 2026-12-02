# Defining products and tools

*How-to guide.*

Define what goes **on** your hosts: the products under test and the tools
otto installs beside them. To describe the hosts themselves, see
{doc}`../configuration/lab-config`.

This page's examples come from the worked example: otto's own test bed, whose
hosts {doc}`../developing/bed-case-study/index` defines.

Two things go on a host, and they are the same shape:

- a **product** — a unit of the software under test. Whether the lab is
  installed is a question about products.
- a **dev tool** — the project's own tooling that helps test the product: a trace
  probe, a scratch helper. It is placed and removed on its own schedule and is
  never part of the installed-or-not answer.

Neither is ever named in lab data: lab data describes machines, and what goes
on them lives in the project. Most products need no code at all.

## A product

A product is one artifact, where it stages on the host, and three command
strings — install, uninstall, and a check that answers "is it installed right
now". Declare it in `.otto/settings.toml`. `kind` says which built-in
behaviour drives the verbs: `shell` runs the command strings, and the
{doc}`configuration page <../configuration/declared-products-tools>` lists the
others.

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

`match` picks the hosts; `install`/`uninstall`/`check` run on each. Leave a
string out and otto assumes the least: no `install` means staging was the
install, and no `check` means otto assumes the product is not installed, so
every `run install` copies the artifact again. A product with something to
stop stops it in `uninstall`. otto's own `uninstall` step does not remove the
staged file, though your `uninstall` command may: `otto run cleanup` removes it
either way
({ref}`the staged-file lifecycle <staged-file-lifecycle>`). Every key is in
{doc}`../configuration/declared-products-tools`.

Declaring a product makes the `[project]` table required — the project has to say
which labs and hosts it is speaking for. The worked example declares the
four labs it works in and the boards it works on, in `lab_patterns` and
`host_patterns`, both fullmatched regexes, defined in {ref}`project-scope` in
{doc}`../configuration/lab-config`; {doc}`../developing/bed-case-study/boards-of-interest`
shows the table.

### When a command string is not enough

A command string can do a lot: `{cov_dir}` expands in it, so an install can set
`GCOV_PREFIX` from the product's own {term}`coverage directory` ({ref}`the placeholders
<declared-placeholders>`), and the shell can chain checks. What it cannot carry
is a value that differs per host — the placeholders are only `{cov_dir}` and
`{name}`, and a `match` table can pick one of a few known values but not carry a
free-form one. The worked example's install must pass each {term}`element`'s `role` from lab
metadata to the agent, so that one step is code. The entry names a class, and
the class overrides the one method:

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
has a class like it, and the base class you subclass picks the entry's kind: a
subclass inherits staging, the declared strings and those defaults, and
replaces only what it overrides (`stage`, `install`, `uninstall`,
`is_installed`, `get_logs`). The entry's other keys are the class's fields — `cov_dir` is the
one coverage-shaped thing a product declares: the host-side directory its
instrumented build writes `.gcda` counters into ({doc}`coverage` is the whole
coverage walkthrough). The class is imported from the project's `libs` when the
entry is built; it is not listed in `init`. {ref}`class-entries` has the full
rules, including fields a subclass adds.

`otto -n run install` previews what an install would do. This class replaces
`install` without saying what its code runs, so the preview shows the entry's
lines and a note naming `AgentBinary.install` as code it cannot preview. A
subclass that overrides `plan` previews its own steps instead:
{ref}`customize-shell-product` is a worked `shell` example that does.

One rule follows: a product name is defined in data **or** in code
({ref}`one-definition`). A **{term}`provider`** is a function that computes a host's
products; the registry refuses a lab in which a `[[products]]` entry and a
provider both define one name, naming both — the entry's `class` key is how
data gets custom behaviour. Products that must be computed — one per version,
one per run {term}`variant` — are providers, in
{doc}`../extend/product-providers`.

Not sure whether a change belongs on the product or in the project's `install`
{term}`action`? [Which do I change?](customizing-project-instructions.md#which-do-i-change)
compares the options in one table.

### A kernel module

A Linux kernel module is a product of `kind = "kmod"`. It needs no command
strings, because otto knows the verbs: `insmod` to install, `rmmod` to
uninstall, and the loaded-module list to check. The entry is the artifact and
its hosts:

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

A module whose install needs one more step (a data file copied where it reads it, a
device node opened to the test user) subclasses `KmodProduct`, the class of
the `kmod` kind, and keeps the kind's `insmod` by calling `super()`:

```{literalinclude} ../examples/quickstart-kmod/pylib/quickstart_kmod/custom_kmod.py
:language: python
:start-after: "# doc: begin example"
```

The entry names the class in place of `kind`, and `data_dir`, the field the
class adds, is a key of it:

```{literalinclude} ../examples/quickstart-kmod/pylib/quickstart_kmod/custom_kmod.toml
:language: toml
```

{ref}`customize-kmod-product` explains each override and shows what
`otto -n run install` prints for it.

## A dev tool

A dev tool has the product's shape and a different lifecycle. Declare it the
same way, in `[[dev_tools]]`:

```{literalinclude} ../examples/getting-started/.otto/settings.toml
:language: toml
:start-after: "# doc: begin dev-tool"
:end-before: "# doc: end dev-tool"
```

A dev tool that needs code names a class the same way, but the class is the
dev-tool class of its kind: `ShellTool` for the `shell` kind, not
`ShellProduct`, which is refused in `[[dev_tools]]`.
{ref}`customize-shell-tool` is a worked example.

Dev tools go on with `otto run install-tools` and come off with `otto run
uninstall-tools` or `otto run cleanup`, never with `otto run uninstall`, and
`otto run status` never counts them: a host carrying nothing but a debug probe does not read as installed.

## What you get for free

With products declared and nothing else written, seven commands already work
against the lab, walking every configured project in dependency order:
`otto run install`, `uninstall`, `cleanup`, `get-logs`, `install-tools`,
`uninstall-tools` and `status`. Two of them are worth trying first.

`otto run status` reads and changes nothing. It exits `0` when every
[counted](../cli/run/defaults.md#reading-status) project is installed, `1`
when every counted project is uninstalled, and `2` for anything in
between — a *partial* lab, which is what a half-finished install leaves behind.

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
key a `match` table takes. On one host, products install and uninstall in
declaration order, so put first a product that another's `install` needs.
Two entries that would stage files with the same basename into one directory
on one host are refused: two artifacts both called `app` need
different `stage_dir`s ([when the check runs](../configuration/declared-products-tools.md)). Each product has its own `cov_dir`, `/tmp/<name>` by
default, so their counters never mix; two products on one host whose
`cov_dir`s are equal or nested are refused at lab load. The same product built differently for
two hosts keeps one `name` in two entries, each with its own `match`; on
each host the first entry that matches wins. A different `name` is a
different product in every report.

The verbs that act on the whole lab act on all of these at once:
`otto run uninstall`, `otto run install --ensure` on a partial lab and an
`ensure("installed")` marker ({ref}`--recover-partial <recover-partial>`). In a test,
`Host.uninstall()` takes every product off that host, not only the one the test
is about. Any of these can run every product's `uninstall` in the middle of a
coverage run, which is why an `uninstall` leaves coverage data alone
({ref}`the coverage lifecycle <cov-dir-lifecycle>`).
{ref}`teardown-recipe` is the order to take it all down in.

## Variants

A product can carry a `variant = "debug"` or `"field"` entry beside a generic
one; `otto --field run install` picks the field one. See {ref}`product-variants`.

## Next

The seven commands above are otto's own bodies for seven **{term}`project instructions <project instruction>`**.
A project can change what any of them do, and add flags of its own — that is
{doc}`customizing-project-instructions`.
