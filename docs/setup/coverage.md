# Collecting coverage

*How-to guide.*

Make a product you install report which of its lines the lab actually ran,
from the instrumented build to the HTML report. For every `otto cov` command
and flag, see {doc}`../cli/cov/index`.

Coverage in otto is **per product**. A {term}`product` says where its counters
land, otto notices that the product is an instrumented build, and everything
after that (the fetch, the run tree, the report) is kept apart by host and
product. You configure nothing extra for a second product or a second host.

The steps, each a section below:

1. Build the product with coverage instrumentation.
2. Tell otto where the product writes its counters on the host.
3. Add a `[coverage]` table to switch collection on.
4. Run your tests; otto fetches the counters when they finish.
5. Render the report.

The project must be a git checkout, because each capture records the commit
it measured.

## Instrument the build

Coverage data exists only if the compiler put it there. Build *and link* the
product with `--coverage`, and keep the build tree. At build time the compiler
writes one `.gcno` notes file per object, and collection needs those files to
decode the `.gcda` counters the product writes when it runs.

```make
CFLAGS  += --coverage -O0
LDFLAGS += --coverage
```

{doc}`../cli/cov/instrumenting/gcc` covers GCC in full: the one build
requirement, version matching, cross toolchains and the guard against a stale
build. Its sibling pages cover clang and embedded targets.

## Tell otto where counters land

An instrumented binary writes its `.gcda` files to the absolute paths baked in
at compile time, which are the build machine's, not the target's.
`GCOV_PREFIX` redirects them when the program runs, and a product's `cov_dir`
names the directory it redirects them to: the one place `otto cov` looks
(the product's {term}`coverage directory`).

```{code-block} toml
:caption: .otto/settings.toml

[[products]]
name = "agent"
kind = "shell"
artifact = "build/agent"
stage_dir = "/opt/agent"
cov_dir = "/var/cov/agent"
check = "test -x /opt/agent/agent"
install = "chmod +x /opt/agent/agent && GCOV_PREFIX={cov_dir} GCOV_PREFIX_STRIP={gcov_prefix_strip} /opt/agent/agent --install"
```

What each part does:

- **`check`** is how otto asks the host whether this product is already
  there: a command that exits zero means installed, and staging and installing
  are skipped. Declare one. Without it the answer is always "no", so every run
  stages and installs the product again.
- **`install`** runs under the host's default command timeout, 30 seconds, and
  must return within it. Anything that keeps running, such as a daemon or an
  agent like this one, is put in the background with a trailing `&`, or the
  install fails on the timeout rather than on anything being wrong.
- **`uninstall`** and your tests' teardown must make that process exit, not
  kill it: `kill -9` loses every count it holds
  ({ref}`how it must stop <coverage-process-exit>`).

A command-line tool that the tests run once each needs nothing about coverage
in `install`: each test sets the variables itself
({ref}`a tool run once per test <coverage-run-per-test-case>`).

### Placeholders

`install` and `check` accept three placeholders, filled in when settings load:

| Placeholder | Becomes |
| --- | --- |
| `{cov_dir}` | the product's `cov_dir` |
| `{name}` | the product's name |
| `{gcov_prefix_strip}` | the `GCOV_PREFIX_STRIP` number that pairs with the product's `build_root` |

`uninstall` takes all but `{cov_dir}`, and any other placeholder is refused
when settings load. Coverage data is otto's to clear, collect and remove
({ref}`the coverage lifecycle <cov-dir-lifecycle>`). Write a literal brace
doubled: `awk '{{print $1}}'`, a shell `${{VAR}}`. See
{doc}`../configuration/declared-products-tools` for the whole `shell`
{term}`kind`.

### A product written in Python

The entry above sets `GCOV_PREFIX` in its `install` string, with no code. A
product whose install needs code names a Python class with `class =` instead.
The worked example's `AgentBinary` from {doc}`defining-products-and-tools`
does, because it passes each {term}`element`'s `role` from lab metadata, a
per-host value a command string cannot carry. Its `install` sets the same
variables, from `self.cov_dir` and `self.gcov_prefix_strip`, when it builds
the command:

```{literalinclude} ../examples/getting-started/libs/gs_example/products.py
:language: python
:pyobject: AgentBinary.install
:dedent: 4
```

### Defaults

- **Whether the build is instrumented** needs no code: the entry names an
  `artifact`, so otto scans that file and answers on its own. A product
  defined purely in Python, with no `artifact` to scan, is asked by calling
  `instrumented()`, and the base implementation answers "cannot tell": the
  `unknown` verdict below, which counts as not instrumented.
- **`cov_dir`** is optional. Left out, it defaults to `/tmp/<name>`. Either
  way `self.cov_dir` is set by the time the product is attached to a host, so
  building a command from it always works.
- **`{gcov_prefix_strip}`** is a number otto counts from the entry's
  `build_root`, the directory the build ran in, which defaults to the
  {term}`project root`. It leaves each `.gcda` at its project-relative path
  under `cov_dir`, where otto pairs it with its `.gcno`, so it meets the
  {ref}`one build requirement <coverage-build-requirement>` without a number
  of your own. A product built somewhere else sets `build_root`
  ({ref}`build_root <declared-build-root>`).

## Switch coverage on

Retrieval is automatic, but not unconditional: otto collects only for a
project whose `[coverage]` table declares something to collect (the rule is
in {ref}`settings-coverage`). The smallest table that works names the hosts
to collect from:

```{code-block} toml
:caption: .otto/settings.toml

[coverage]
hosts = ".*"
```

`hosts` is a regular expression, matched in full against each host's otto id:
`".*"` is every host in the lab, and `"test[12]"` is those two. A pattern may
also name compose container hosts ({ref}`their ids <host-identity>`), alone or
with others. A container is collected exactly like any other host, except
that its stack must be up when coverage is fetched (the
{ref}`worked example <coverage-container-host-example>`).

A {term}`tier <coverage tier>` is optional. With no `[coverage.tiers]` table,
otto assumes a single tier named `system`, of the `e2e` kind, which is the one
a lab run collects into. {doc}`../cli/cov/tiers` explains the tier model, and
the unit views at the bottom of this page are the second tier most projects
add.

A coverage command that finds no `[coverage]` table to collect into refuses,
and its message links back to this section.

## Run tests

With the `[coverage]` table in place, nothing else is needed. `otto test`
looks at every product on every coverage host, decides for itself whether any
of them is an instrumented build, and turns retrieval on when one is:

```console
$ otto test TestMyDevice
```

It says so in the log, naming what it found:

```text
otto test: coverage retrieval on — instrumented products detected:
  test1: agent — yes
  test2: agent — yes
```

The verdict is read locally, from the artifact otto is about to stage: a
build compiled with `--coverage` carries its own `.gcda` path strings, and
otto looks for those. So a missing or unreadable artifact is not "no", it is
"cannot tell", and an unknown counts as not instrumented. **A product whose
artifact your tests build during the run must be built before `otto test`**,
or declare `instrumented = true` on its entry and skip the scan.

Three modes, because automatic is not always what you want:

| Flag | Meaning |
| --- | --- |
| *(none)* | Automatic: on when some product is instrumented and `[coverage]` is configured |
| `--cov` | Insist. An error, before a single test runs, when nothing is instrumented |
| `--no-cov` | Off, whatever the lab looks like |

The `--cov` refusal is one line plus a table of every product it looked at
and what it concluded (an excerpt, at a narrow terminal):

```text
        coverage instrumentation
╭───────┬─────────┬──────────────╮
│ host  │ product │ instrumented │
├───────┼─────────┼──────────────┤
│ test1 │ agent   │ no           │
│ test2 │ agent   │ unknown      │
╰───────┴─────────┴──────────────╯
 unknown = the product cannot tell: override Product.instrumented(),
        or set `instrumented = true` on the [[products]] entry

error: otto test --cov: no instrumented product — coverage cannot be collected.
```

The caption is the remedy, and it appears only when something came back
`unknown`: an artifact the scan cannot see inside, such as an archive. A run
with *some* products instrumented goes ahead and warns about the rest, so a
product that quietly stopped being a coverage build shows up in the log
instead of silently missing from the report.

`--cov` also refuses when no project's `[coverage]` table declares something
to collect ({ref}`settings-coverage`): there is nowhere to collect into. In
automatic mode, with an instrumented product found, the same situation is one
warning and no coverage; the tests still run.

A few more flags shape where coverage goes and whether a report comes with
the run:

```console
$ otto test --cov-report TestMyDevice                  # also render the HTML report
$ otto test --cov-dir ./cov-run TestMyDevice           # stage coverage in ./cov-run/cov
$ otto test --cov --no-cov-clean TestMyDevice          # keep counters already on the hosts
```

`--cov-report` writes the report to `<output dir>/cov_report` unless
`--cov-report-dir` names another directory. {doc}`../cli/cov/during-tests` has
the rest of the flags.

## Where it lands

`otto test` writes its run into a fresh directory under the {term}`xdir`
(`$OTTO_HOME/otto-xdir` unless `--xdir` or `OTTO_XDIR` says otherwise), named
`test/<timestamp>/`, and prints the path when the run ends. Counters are
fetched into that directory, one directory per host per product, mirroring
the `logs/` layout. {ref}`The run tree <run-tree>` shows the shape, and it is
the same tree the logs are written into.

Two products on one host never collide, because they never share a directory:
not in the tree, and not on the host either, where the `/tmp/<name>` default
already keeps them apart. `otto cov get` and `otto cov clean` walk each
product's own `cov_dir` in turn.

## Report

The report is rendered from those captures. Point `otto cov report` at the
{term}`run directory <output directory>` from the last step and tell it where
to write:

```console
$ otto --lab my_lab cov report path/to/run_output/ --dir ./cov_report
```

That writes a self-contained HTML report into `./cov_report`. Open
`cov_report/index.html` in a browser. There is no server to start, and the
whole directory can be copied or published as it is. A second run into the
same `--dir` is refused unless you pass `--overwrite-dir`.

Every run in the report carries its product: the runs page lists them as
`<host>/<product>`, so a lab with two products says which one each number came
from, and you can pin one of them to narrow every page to its runs.
{doc}`../cli/cov/report` is the full tour of the report, pinning included.

(coverage-kernel-module)=
## A kernel module

A Linux kernel module is a product too, declared with `kind = "kmod"` instead
of `kind = "shell"`. The product entry is all otto needs to load, unload and
test the module. Coverage for it is a separate, optional choice, made by the
entry's `coverage` field: `"none"` (the default), `"kernel"` or `"module"`
([Choosing a method](../cli/cov/instrumenting/kernel-modules.md#choosing-a-method)).

A module has no process that writes `GCOV_PREFIX` counters on exit, so
something in the kernel has to keep them. Where the kernel has its own gcov,
it does. Where it does not, `otto_kmodcov` does that job for your module
alone. It is an optional convenience that makes coverage work on any kernel,
needed only when the kernel cannot provide a gcov tree in debugfs
(`/sys/kernel/debug/gcov`), which is what `coverage = "module"` is for. The
example below uses it:

```{literalinclude} ../examples/quickstart-kmod/.otto/settings.toml
:language: toml
:start-after: "# doc: begin product"
:end-before: "# doc: end product"
```

```{literalinclude} ../examples/quickstart-kmod/.otto/settings.toml
:language: toml
:start-after: "# doc: begin library"
:end-before: "# doc: end library"
```

The library, `otto_kmodcov`, is not a product, since nothing measures it. It
is a `[[dev_tools]]` entry of kind `kmodcov`, one per kernel, and otto loads it
on demand when a module that uses it installs; which command unloads it is
under
[Declaring the module and its library](../cli/cov/instrumenting/kernel-modules.md#declaring-the-module-and-its-library).

The module that uses it, `qs_wordcount`, sets `coverage = "module"`. On
install, otto appends `cov_dir=<cov_dir>` to *its own* `insmod` line: the
parameter `KMODCOV_DECLARE()` declares on the module. The module hands that
value to the `otto_kmodcov` runtime at `KMODCOV_INIT()`. A write to the
module's sysfs control file (`/sys/module/qs_wordcount/kmodcov/dump`) then
dumps its counters there as ordinary `.gcda` files, fetched exactly like any
other product's.

Which of a module's lines a run can count, its init and exit routines
especially, is in {ref}`kmod-init-coverage`.
{doc}`../cli/cov/instrumenting/kernel-modules` has the rest: choosing a
method, the `coverage = "kernel"` method, and instrumenting a module of your
own for `otto_kmodcov`. {doc}`tracks/kmod` builds one module from start to
finish.

## A Zephyr extension

A loadable extension on a Zephyr board is a product too, declared with
`kind = "embedded"`. The board has no file system for otto to fetch `.gcda`
files from, so the extension carries the embedded-gcov runtime and dumps its
counters as a hexdump over the console, which otto decodes:

```{literalinclude} ../examples/quickstart-embedded/.otto/settings.toml
:language: toml
:start-after: "# doc: begin declare"
:end-before: "# doc: end declare"
```

{doc}`../cli/cov/instrumenting/embedded` has the rest: the runtime, its patch
for current compilers, and what the build must do. {doc}`tracks/embedded`
builds one extension from start to finish.

## A container image

A container image run by a docker daemon is a product too, declared with
`kind = "docker_image"` instead of `kind = "shell"`. `install` checks that the
image is present (a reference, here) and runs it with `docker run -d`, with
the product's `cov_dir` bind-mounted at the same path inside the container:

```{literalinclude} ../examples/quickstart-docker/.otto/settings.toml
:language: toml
:start-after: "# doc: begin image-product"
:end-before: "# doc: end image-product"
```

The entry sets `instrumented = true` because a reference has no local
artifact for the scan to look at, so on its own it answers *unknown*.
`cov_dir` is bind-mounted at the same path, so the counters land on the daemon
host and the ordinary fetch collects them
({ref}`the bind mount <coverage-container-bind-mount>`).

```console
$ otto test --cov TestTools
```

`image` can also be the path of a `docker save` tarball, which `install`
stages and loads, and a reference can set `pull = true` to fetch it on every
install rather than requiring it to be present already.
{doc}`../cli/cov/instrumenting/containers` has the rest: tarballs and
references, what `uninstall` removes, and how this differs from running a
service *inside* a container as the thing under test. {doc}`tracks/docker`
builds one from start to finish.

## Several products, one container

A compose-built container host takes products exactly like any other host
({ref}`coverage-container-host-example`), so a container running two products
reports two products. That is a service under test *inside* a compose-built
container; for an image you run *as* a product, see
{doc}`../cli/cov/instrumenting/containers`.

## Unit test views

Unit coverage is collected at report time by sweeping build directories, and
it can be split per product the same way, so one product filter shows a
product's end-to-end and unit evidence together:

```toml
[coverage.tiers.unit]
kind = "unit"
precedence = 2

[coverage.tiers.unit.products]
agent = ["build/agent-tests"]
```

- `kind = "unit"` makes the tier a sweep of build directories at report time
  instead of a collection from the lab.
- `precedence` orders the tiers when two of them cover the same line; the
  lower number wins.
- The paths are project-relative, resolved against the project that declares
  `[coverage]`, never the directory you happen to run from.
- Each view is named for the product it tests, and each build directory is
  declared in one view only
  ({ref}`one place per directory <coverage-unit-one-place>`, which also covers
  a library two products link).

Each view needs its **own** build directory. `.gcno` files sit beside the
objects they describe, so two views built from one tree cannot be told apart.
{doc}`../cli/cov/tiers` has the rule and the rest of the tier model.

The sweep reads the counters with the tools the build's own stamps choose,
the same rule as for a product's counters. A tier that needs another reader names
it in its own `toolchain` table
({ref}`coverage-unit-toolchain`).

## Next

{doc}`../cli/cov/index` is the command reference for the whole workflow:
`otto cov get`, `otto cov clean`, `otto cov report`, tiers, exclusions,
thresholds, and per-ticket attribution.
