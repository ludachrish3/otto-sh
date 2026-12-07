# Glossary

The words these docs use for otto's parts. Each entry says what the word means
in a sentence or two and links to the section that explains it.

```{glossary}
action
  A project's body for a {term}`project instruction`, as in "the project's
  `install` action".

coverage directory
  The directory on the host where a product's instrumented build writes its
  `.gcda` counters, named by the product's `cov_dir` (`/tmp/<name>` when it is
  left out). See
  [Tell otto where counters land](setup/coverage.md#tell-otto-where-counters-land).

coverage tier
  A named layer of coverage data, declared under `[coverage.tiers.<name>]`. Its
  `kind` (`e2e`, `unit` or `manual`) says how `otto cov report` collects it;
  with no tiers declared, a project has one tier, `system`, of kind `e2e`. See
  {ref}`coverage-tier-kinds`.

declared product
  A product written as a `[[products]]` entry in `.otto/settings.toml`, rather
  than computed by a {term}`provider`; a product name is defined in one or the
  other, never both. See {doc}`configuration/declared-products-tools`.

dev tool
  The project's own tooling that helps test a product, such as a trace probe.
  It is declared like a product, in `[[dev_tools]]`, but goes on and comes off
  on its own schedule, and `otto run status` never counts it. See
  [A dev tool](setup/defining-products-and-tools.md#a-dev-tool).

element
  One piece of equipment in lab data, with the host entries that address it.
  It carries identity, lab membership and metadata, and its `name` is the
  start of each of its hosts' IDs. See {doc}`configuration/lab/elements`.

ensure marker
  `@pytest.mark.ensure("installed")` and its siblings: a marker that brings the
  lab to a state before a test runs, through the same project instruction
  bodies `otto run install`, `uninstall` and `cleanup` run. See
  [Declaring lab state](setup/test-reference.md#declaring-lab-state-the-ensure-marker).

fleet
  The hosts a run acts on: those the run's projects admit in their `[project]`
  tables, or the whole loaded lab when none declares one. `all_hosts()` walks
  it, leaving out the `local` host and container hosts unless asked. See
  {ref}`fleet-of-interest`.

fleet of interest
  Another name for the {term}`fleet`.

hop
  A host otto connects through to reach another host (an SSH jump host), named
  in that host's `hop` field. Hops chain. A hop is a management path, not a
  {term}`link`. See [Hops](configuration/lab/hops-and-embedded.md#hops).

host
  A machine otto can talk to: a Unix machine over SSH or telnet, the machine
  otto runs on, an embedded target on a serial console, or a container. Every
  host answers the same calls, such as `run` and `exec`. See
  [Hosts](overview.md#hosts).

host family
  The kinds of host otto drives, one host class each: `UnixHost`,
  `LocalHost`, `EmbeddedHost` (with `ZephyrHost`) and
  `DockerContainerHost`. A family declares how it answers `run`, `exec`,
  `put` and `get`. See {doc}`cli/host/families`.

host id
  The name otto knows a host by: its element's name, then its board and slot
  when set, each slugged and joined with `-` (`test1-bb-0`). Patterns,
  `get_host()` and `otto host <id>` all use it. See {ref}`host-identity`.

host scope
  The name of the page on how widely one host connection is shared under
  `otto test`: the whole run by default, or one class or one test when a
  fixture or a loop pin narrows it. Which hosts a project may target is its
  {term}`project scope` instead. See {doc}`setup/host-scopes`.

init module
  A Python module named in the `init` list of `.otto/settings.toml`. otto
  imports it at startup for every command, so it is where a project declares
  its options classes and registers its instructions. See
  [A project-wide option](setup/options-classes.md#a-project-wide-option).

instruction
  An async function decorated with `@instruction()` that becomes a subcommand
  of `otto run`. It comes in two forms, the {term}`standalone instruction` and
  the {term}`project instruction`. See
  [Instructions](overview.md#instructions-otto-run).

kind
  The `kind` key of a product or dev tool entry: what drives its install,
  uninstall and check. Products have five built-in kinds (`shell`, which
  runs the entry's command strings, `kmod`, `docker_image`, `docker_compose`
  and `embedded`) and dev tools three (`shell`, `kmod` and `kmodcov`), and a
  project can register its own. A {term}`coverage tier` has a separate `kind`
  (`e2e`, `unit` or `manual`). "Hosts by kind" in these docs is plain English
  for the host's class, such as `UnixHost`. See
  {doc}`configuration/declared-products-tools`.

lab
  A named set of hosts and the routes between them, declared in lab data
  (`lab.json` files, unless the project uses another source backend) and
  chosen for a run with `--lab` (or `OTTO_LAB`); `--lab a+b` combines two. See
  {doc}`configuration/lab-config`.

link
  A data-plane route between two hosts' interfaces, declared in the lab data's
  `links` or derived from each host's hop. `otto link impair` impairs it, and
  tunnels ride over it. See {ref}`lab-links`.

local host
  The built-in host `local`, the machine otto runs on. Every lab has it with no
  configuration, and fleet walks leave it out unless asked. See
  {ref}`The local host <overview-local-host>`.

monitor
  otto's live metrics collector and web dashboard: `otto monitor --live`
  charts CPU, memory, disk and network on a lab's hosts, and a test can start
  one through the `monitor` fixture. See {doc}`cli/monitor/index`.

options class
  A class decorated with `@otto.options(verbs=[...])` or
  `@otto.options(verbs=otto.EVERY_VERB)` whose fields become
  flags on the commands it names. A test or an instruction reads the values with
  `ctx.options(...)`, code with no context with `otto.get_options(...)`, and otto
  validates them before anything runs. See {doc}`setup/options-classes`.

OTTOPATH
  The environment variable listing the project roots otto loads, separated
  like `PATH`. It is the only place otto looks for projects; the current
  directory is never searched. See
  [Projects, project roots and OTTOPATH](overview.md#projects-project-roots-and-ottopath).

output directory
  The directory otto creates for one run of a command,
  `<xdir>/<command>/<timestamp>[_<subcommand>]/`, holding that run's logs and
  artifacts. Its path is printed at the end of the run. See
  {ref}`invocation-output-directory`.

product
  A unit of the software under test that otto puts on hosts: an artifact, where
  it stages on the host, and how to install, uninstall and check it. Whether a
  lab is installed is a question about its products. See
  [A product](setup/defining-products-and-tools.md#a-product).

project
  The unit otto works on, named by the `name` in its `.otto/settings.toml`. It
  holds the libraries, tests, instructions and products, and its `[project]`
  table scopes it to labs and hosts. See
  [Projects, project roots and OTTOPATH](overview.md#projects-project-roots-and-ottopath).

project instruction
  An `otto run` command that every project shares: one name, one fixed walk
  across the projects, one body per project. otto declares seven, such as
  `install` and `status`; a project replaces its own body, or adds a new
  project instruction, on its `ProjectActions` subclass. See
  {doc}`setup/customizing-project-instructions`.

project root
  The directory holding one copy of a project: its `.otto/settings.toml`, its
  libraries and its tests. Two clones of one project are two project roots,
  and otto refuses to load both. See
  [Projects, project roots and OTTOPATH](overview.md#projects-project-roots-and-ottopath).

project scope
  A project's `[project]` table: `lab_patterns` names the labs it applies to and
  `host_patterns` the hosts it targets in them. `lab_patterns` is required
  once the project declares or provides products or dev tools, and the scopes
  together decide the {term}`fleet`. See {ref}`project-scope`.

provider
  A function that computes a host's products when a `[[products]]` entry cannot
  express them, such as one product per version in the host's metadata. otto
  runs it once per host as the lab loads. See {doc}`extend/product-providers`.
  Docker's "provider competition" is a different thing: two projects offering
  the same service, of which only one runs
  ([Provider competition](cli/docker/use-cases.md#provider-competition-swapping-a-mock-for-the-real-thing)).

reservation
  A booking of lab hardware, kept in your team's own scheduler. otto only
  reads it: once a project configures a reservation backend, otto refuses to
  start a command that touches hardware the current user does not hold. See
  {doc}`cli/reservation/index`.

run directory
  Another name for an {term}`output directory`.

standalone instruction
  An `@instruction()` on a plain async function: one body, in one project, and
  its own subcommand of `otto run` (`async def check_disk` becomes
  `otto run check-disk`). See {doc}`setup/running-instructions`.

suite
  What other frameworks call a pytest test class, a `Test`-prefixed class that
  groups tests. See {term}`test`.

test
  A pytest test: a `test_`-prefixed function or method, often grouped in a
  `Test`-prefixed class. `otto test` selects tests by name or marker, and
  fixtures, markers and `conftest.py` work as pytest documents them. See
  {doc}`setup/writing-tests`.

tier
  Short for {term}`coverage tier`.

toolchain tool
  A host-wide artifact, such as a cross-built `gdbserver`, declared in the
  host's lab data entry. It belongs to the host, not to any project. See
  {doc}`configuration/lab/toolchain-tools`.

track
  One of the four worked examples that build a project from end to end:
  {doc}`command-line tools <setup/tracks/shell>`,
  {doc}`a kernel module <setup/tracks/kmod>`,
  {doc}`a Zephyr board <setup/tracks/embedded>` and
  {doc}`tools in containers <setup/tracks/docker>`.

tunnel
  A chain of `socat` processes on lab hosts that carries a service's traffic
  across one or more links; `otto tunnel add` builds one. See
  {doc}`cli/tunnel/index`.

variant
  Which build of a product a run installs. An entry marked `variant = "debug"`
  or `"field"` matches only runs of that variant, and the root
  `--field`/`--debug` flag picks the run's (`debug` by default). See
  {ref}`product-variants`.

workspace
  The set of projects active together, one `OTTOPATH` value. Each workspace has
  its own home under `~/.otto`. See
  [Projects, project roots and OTTOPATH](overview.md#projects-project-roots-and-ottopath).

xdir
  The directory every output directory lands under: `--xdir` or `OTTO_XDIR`,
  else `$OTTO_HOME/otto-xdir` (`~/.otto/otto-xdir` by default). See
  {ref}`invocation-output-directory`.
```
