# Default lab actions

*Reference.*

Every project that declares products gets seven lab commands, from `install`
to `status`, with no code of its own. To change what one does for your
project, see {doc}`../../setup/customizing-project-instructions`.

The seven are `install`, `uninstall`, `cleanup`, `get-logs`, `install-tools`,
`uninstall-tools` and `status`. Otto declares them before it imports any
project's init modules (the Python modules a project's `init` setting names;
see {doc}`../../configuration/settings`). A lab whose projects have only
declared their products can already be installed, taken down and asked what
state it is in.

They are **project instructions**: each one is an `@instruction(...)` declared
on a `ProjectActions` method rather than on a free
function. That gives one name a fixed walk across the lab's projects and
**one body per project**. Otto declares its seven exactly the way a project
declares its own, with the same decorator. `otto run --list-instructions`
lists them in their own panel, attributed to otto rather than to a project.

## Synopsis

```text
otto --lab LAB [--dry-run] run install [--ensure] [--no-recover-partial]
otto --lab LAB [--dry-run] run uninstall [--no-product-logs] [--no-debug-logs]
otto --lab LAB [--dry-run] run cleanup [--no-product-logs] [--no-debug-logs]
                                       [--no-reset-impairments] [--no-remove-tunnels]
otto --lab LAB run get-logs [--no-product-logs] [--no-debug-logs] [--require-product-logs]
otto --lab LAB [--dry-run] run install-tools [--no-dev] [--toolchain]
otto --lab LAB [--dry-run] run uninstall-tools [--no-dev] [--toolchain]
otto --lab LAB run status [--full]
```

Each command also shows the flags your projects add (see [One command, every
project's flags](#one-command-every-projects-flags)). Run
`otto run <command> --help` to see the full list for your lab.

## The seven at a glance

| Command | Options class | Flags (default) | Walk |
| ------- | ------------- | --------------- | ---- |
| `install` | {class}`~otto.project.InstallOptions` | `--ensure` (off), `--recover-partial` (on; only used with `--ensure`, see {ref}`recovering a partial install <recover-partial>`) | dependencies first, stops at the first failure |
| `uninstall` | {class}`~otto.project.UninstallOptions` | `--product-logs` (on), `--debug-logs` (on) | dependents first, best-effort |
| `cleanup` | {class}`~otto.project.CleanupOptions` | `--product-logs` (on), `--debug-logs` (on), `--reset-impairments` (on), `--remove-tunnels` (on) | dependents first, best-effort |
| `get-logs` | {class}`~otto.project.GetLogsOptions` | `--product-logs` (on), `--debug-logs` (on), `--require-product-logs` (off) | dependencies first, best-effort |
| `install-tools` | {class}`~otto.project.InstallToolsOptions` | `--dev` (on), `--toolchain` (off) | dependencies first, stops at the first failure |
| `uninstall-tools` | {class}`~otto.project.UninstallToolsOptions` | `--dev` (on), `--toolchain` (off) | dependents first, best-effort |
| `status` | {class}`~otto.project.StatusOptions` | `--full` (off) | reads only, changes nothing |

Every flag is a `--flag / --no-flag` pair. Here is what each one does:

| Flag | On | Does |
| ---- | -- | ---- |
| `--ensure` | `install` | Converge instead of install: read the lab's state first, skip an installed lab, recover a partial one. |
| `--recover-partial` | `install` | With `--ensure`, uninstall a partially installed lab before installing it again. |
| `--product-logs` | `uninstall`, `cleanup`, `get-logs` | Collect each project's product logs; on teardown, before that project comes down. |
| `--debug-logs` | `uninstall`, `cleanup`, `get-logs` | Sweep every host's debug logs once, after every project is done. |
| `--require-product-logs` | `get-logs` | Fail when a product that declares logs gave up none. |
| `--reset-impairments` | `cleanup` | Repair every lab link, clearing otto's netem impairments. |
| `--remove-tunnels` | `cleanup` | Remove every otto tunnel in the lab, as the very last step. |
| `--dev` | `install-tools`, `uninstall-tools` | Install or remove each project's own dev tools. |
| `--toolchain` | `install-tools`, `uninstall-tools` | Also place or remove each host's shared toolchain tools. |
| `--full` | `status` | Also report cleanliness: dev tools, toolchains, impairments and tunnels. |

The global `--dry-run` (`-n`) previews `install`, `uninstall`, `cleanup`,
`install-tools` and `uninstall-tools` host by host
({ref}`dry-run-lab-verbs`). For `get-logs` and `status` it prints the options
the run would use and stops.

## Examples

Install every project's products on a lab:

```bash
otto --lab my_lab run install
```

Bring a lab to the installed state, whatever state it is in now:

```bash
otto --lab my_lab run install --ensure
```

Preview an install before you run it. This output comes from a project made
with `otto init`, whose lab has one device:

```console
$ otto --lab example_lab --dry-run run install
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will be
         contacted.
demo
  phase 1: example-device
dry run: no command body was run and no device was contacted
  would run: otto run install
  options:
    InstallOptions: ensure=False, recover_partial=True
    ProjectOptions: demo_message='hello from demo'
    RunOptions: demo_loud=False
  lab: example_lab (2 hosts)
```

The `options:` lines show every options class the run fills, otto's and your
project's. Preview a cleanup the same way to see each removal it would make:

```console
$ otto --lab example_lab --dry-run run cleanup
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will be
         contacted.
demo
  phase 1: example-device
  not checked:
    example-device: product logs: each product's get_logs files and its debug_log_globs are collected before anything is removed
after every project
  lab
    impairments  would attempt to clear otto-owned impairments on eligible links (live eligibility unchecked)
    tunnels      would remove otto tunnels on every tunnel-capable host
dry run: no command body was run and no device was contacted
  would run: otto run cleanup
  options:
    CleanupOptions: product_logs=True, debug_logs=True, reset_impairments=True, remove_tunnels=True
    ProjectOptions: demo_message='hello from demo'
    RunOptions: demo_loud=False
  lab: example_lab (2 hosts)
```

Take products off but keep the logs where they are:

```bash
otto --lab my_lab run uninstall --no-product-logs --no-debug-logs
```

Gather logs and fail if a product that declares logs has none:

```bash
otto --lab my_lab run get-logs --require-product-logs
```

Branch a script on the lab's install state ([Reading `status`](#reading-status)):

```bash
otto --lab my_lab run status
case $? in
  0) echo "installed" ;;
  1) echo "uninstalled" ;;
  2) otto --lab my_lab run install --ensure ;;
esac
```

## Exit codes

| Code | Meaning |
| ---- | ------- |
| `0` | Success. For `status`, every counted project is installed. A teardown that declined a step (kept something on purpose) also exits `0`. |
| `1` | A step failed, or the run was refused. For `status`, every counted project is uninstalled. |
| `2` | A usage error, such as an unknown flag. For `status`, the lab is partially installed. |

## The four surfaces, and the one override point

The same seven behaviors are available in four places, and all four go
through the same code:

| Surface | Looks like |
| ------- | ---------- |
| An instruction | `otto run install` |
| A script | `await otto.project.install()` |
| A test body | the same call, inside a test |
| A test marker | `@pytest.mark.ensure("installed")` on the class or test |

```{important}
**A standalone instruction is never an override point.** A project customizes lab
behavior by declaring the method on a registered `ProjectActions` subclass,
never by defining a standalone instruction of its own named `install`.
```

A standalone instruction that tries to take a project instruction's name (any
of them, not only otto's seven) is refused at registration; see
[The collision error](../../setup/project-instructions.md#the-collision-error).

## Zero effort: one project, one command

With products registered (see
{doc}`Registering products <../../configuration/declared-products-tools>`) and nothing else done:

```bash
otto --lab my_lab run install
```

That walk goes like this:

1. Otto takes every parsed project in dependency order from the run's context
   (`ctx.unscoped.ordered_projects`, one snapshot of what bootstrap computed;
   {ref}`project-scope-python`). It skips each project that does not take part
   in the run, and says why ({doc}`../projects`).
2. Each project gets its `ProjectActions`: the subclass it registered, or
   otto's default. It is built with that project and that project's *view* of
   the live context.
3. Each project's `install()` fans out across its **fleet of interest**,
   `ctx.all_hosts()`. That leaves out the built-in `local` host, every Docker
   container the project owns nothing on, and every host outside the
   project's declared universe (see [The fleet of
   interest](#the-fleet-of-interest)). Hosts proceed in parallel.
4. The project's products install in layers (check, stage, then waves by
   `install_order`), one wave at a time across all of its hosts
   ({ref}`install-waves`). Within a wave, a host installs the project's
   products in declaration order.
5. The first project that fails to install stops the walk.

Each project's walk covers only its own products, so on a host that two
projects share, one project's `install` never touches the other's products.

A project adds its own flags to any of the seven by registering an options
class, or by overriding the body; see [Your project's flags on a
default](#your-projects-flags-on-a-default). `--help` shows the union across
every project that takes part.

`uninstall` takes products off and leaves dev tools installed (a loaded
`otto_kmodcov` stays loaded). `uninstall-tools` is the other half on its own:
each project's dev tools come off and products stay. With `--toolchain` it
also removes the host-global toolchain tools, even after a dev tool refused to
go.

`uninstall` acts on every project in the run and every product each one has
on its hosts. It has no option for one project or one product. To keep a
project's products on, switch that project off for the run with `-E`
({doc}`../projects`). `otto host <id> uninstall` narrows to one host, and
takes every product on it off ({doc}`../host/index`).

`cleanup` does everything `uninstall` does, and more. Each project also gives
up its own dev tools, its products' coverage counters
({ref}`the coverage lifecycle <cov-dir-lifecycle>`) and the files otto staged
for them ({ref}`the staged-file lifecycle <staged-file-lifecycle>`). The
host-global toolchain tools come off, and so do the lab's own leftovers:
netem impairments are reset and every otto tunnel is removed. [What `cleanup`
takes off the lab](#what-cleanup-takes-off-the-lab) says what those last two
do and do not touch. The order to take a lab down in is
{ref}`teardown-recipe`.

(recover-partial)=

**`--ensure` and `--recover-partial`.** `--ensure` turns `install` into a
converge, which is also what an `ensure("installed")` marker does before a
test. It reads the lab's state first ([Reading `status`](#reading-status)). An
installed lab is a skip, unless a product on it is out of date: then the
install runs, and updates that product. An uninstalled lab is installed. A partially
installed lab is not topped up: with `--recover-partial` (on by default) otto
runs `uninstall` over the whole lab, every project and every product, then
installs everything again. That uninstall runs the waves highest order first,
and the install then runs them lowest first ({ref}`install-waves`). If that
uninstall fails, nothing is installed.
`--no-recover-partial` goes straight to the install instead, and that install
passes over every product that is already installed, so only the missing ones
are installed. That recovery runs
`uninstall`, never `cleanup`, so it leaves coverage data alone
({ref}`the coverage lifecycle <cov-dir-lifecycle>`).

(stacks-that-are-products)=

## Stacks that are products

A `docker_compose` product ({ref}`docker-compose-kind`) brings up lab hosts
when it installs: its stack's containers, which can carry products of their
own. For a project that declares one, the default bodies work in two phases,
by host:

- `install` installs the hosts that carry such a product first, on their
  own. It then lists the fleet again, so the containers the stack just
  brought up are live hosts, and installs every other host. Each phase runs
  its own `install_order` waves ({ref}`install-waves`). The second
  phase runs only when the first one succeeded: when the stack's host
  fails to install, the other hosts are not attempted.
- `uninstall` and `cleanup` work the other way round: every other host
  first, then the stack's host last, with all of the project's products on
  it. The products in the containers are uninstalled, and with `cleanup`
  their coverage counters and staged files are removed, while the containers
  still exist ({ref}`the coverage lifecycle <cov-dir-lifecycle>`). Then the
  stack goes down.

Each preview (`otto -n run install`, `uninstall`, `cleanup`) lists the
hosts in the order that command walks them. A project with no such product walks its fleet once, as above.

The phases and the `install_order` waves belong to the default bodies. A project that overrides
`install`, `uninstall` or `cleanup` gets none in the body it overrides, unless
the body calls `super()`, which runs the whole phased walk once, and
one that overrides `uninstall` gets none in `cleanup` either. These bodies
are the project's instructions, not the product hooks of the same names
({doc}`../host/capabilities/products`): a project `uninstall` override that
does not call `super().uninstall()` runs no product's `uninstall` hook unless
it runs one itself, so the stack stays up, and so does its `cleanup`, which
calls that override. The phases are
also per project: a project whose products live in another project's stack
must declare that project in its `[dependencies]`
({doc}`../../configuration/settings`), so the stack is up before
it installs and goes down after it uninstalls.

## What a run prints

Each host says what became of every product as it goes: `staged`, then
`installed`, or `skipped — <reason>`, or, at WARNING, the failed status and its
message. `install` reads each product's installed check first, so a product
that is already there prints `skipped — already installed` and is neither
staged nor installed again. There is no force mode: to install it again, run
`uninstall` first. The one exception is an installed product that is not
current ({ref}`class-entries`, ground rule 3). A run over several hosts and products therefore shows which one passed
and which one stopped it. `stage`, `uninstall`, the dev-tool install and the
dev-tool uninstall report the same way.

The `fleet of interest: N of M lab hosts` line counts every host a project's
`[project]` table admits, whether or not it has products. `otto -n run install`
lists every one of them too, so a host with nothing to install shows its name
and no steps.

```text
@router1   | app: staged
@router1   | app: installed
@router2   | app: staged
@router2   | app: failed — service did not start
```

With `--ensure`, a lab that is already installed does no work and says so,
rather than finishing silently:

```text
$ otto --lab my_lab run install --ensure
skipped: already installed
```

A project instruction that returns `ensure_uninstalled()` or `ensure_clean()`
renders the same way (`skipped: already uninstalled`, `skipped: already clean`).

## Your project's flags on a default

A project adds a flag to one of the seven with an options class registered
for that command, such as `@otto.options(verbs=["run install"])`, and reads it
with `otto.get_options` in a product's `install` hook or a host method, or with
`ctx.options` on an annotated `ctx: OttoContext` in a test. No override is involved; the example is
[An option for one instruction](../../setup/options-classes.md#an-option-for-one-instruction).

A project changes what one of the seven does by declaring that method on its
`ProjectActions` subclass, with otto's options class for it or one that
inherits it. The rules for that override, and the walk keywords a
declaration fixes, are in
[Project instructions](../../setup/project-instructions.md#project-instructions);
{doc}`../../setup/customizing-project-instructions` works one through.

(fleet-of-interest)=

## The fleet of interest

Step 3 above says the walk fans out across "the fleet". The fleet is not
automatically the whole loaded lab: it is the set of hosts the projects in this
run declared an interest in.

A project declares that in the `[project]` table of its `.otto/settings.toml`
({ref}`project-scope`). From there, which hosts a walk reaches is decided by
**which object the call goes through**, never by an argument the call site has to remember:

| Walk goes through | Base set |
| ----------------- | -------- |
| `self.ctx` inside a `ProjectActions` (the project's view) | that project's universe |
| the plain context (`otto.context.get_context()`, host-global steps) | the {ref}`hosts in play <project-scope-in-play>` |

Two things are **outside** the fleet: the built-in `local` host (pass
`include_local=True`) and Docker containers (`include_containers=True`).
Both flags are applied *after* scoping, so they still work under a
declaration.

(fleet-owned-containers)=

**One exception: a project's own containers.** A project's walk (its view,
so `install`, `uninstall`, `cleanup`, `status` and their `ProjectActions`
overrides) also reaches every container host that project owns a product or
dev tool on, without `include_containers`. A product declared for
`test2.stack.app` is installed, reported and cleaned up like one on `test2`.
A container whose stack is down is never started for you, and the verbs
treat it differently:

- `status` counts its products as not installed, so `install --ensure`
  installs again;
- `install` reaches it and fails at once, naming
  `otto docker compose up` (otto never starts a container because you used
  it);
- `uninstall` and `cleanup` find nothing there to remove and say so.

Host-global steps (the debug-log sweep, the toolchain, impairments and
tunnels) and `otto monitor` still walk without containers.

### Narrowing further: `filter=` and `pattern=`

A walk narrows that base set with a `filter=` function or with `pattern=`, its
id-regex shorthand ({doc}`/setup/selecting-hosts` is the home for both). Either
picks a **subset**, never a superset:

```python
await self.ctx.do_for_all_hosts(_dispatch_install, filter=lambda h: h.id.startswith("sensor-"))
```

A body that installs this way gets no ordering across hosts
({ref}`install-waves`).

`pattern=` says the same by id alone, and is a full match:

```python
import re

await self.ctx.do_for_all_hosts(_dispatch_install, pattern=re.compile("sensor-.*"))
```

A pattern that matches none of the hosts the walk may reach is an empty walk:
the loop body never runs. A walk passed `allow_empty=False`
({ref}`allow-empty`) raises
{class}`otto.lab.EmptySelectionError <otto.config.scope.EmptySelectionError>`
instead, and so do the selections otto makes itself (`[coverage].hosts`,
`otto monitor --hosts`, `--monitor-hosts`). The error reads:

```text
pattern 'sensor' fullmatches none of the 6 host(s) this run may walk,
so the selection is empty and nothing would be contacted.

Host patterns are FULL matches, never substring searches. To match by prefix,
append a wildcard — 'sensor.*' — wrapping any alternation first, as
'(sensor).*'.
```

With `allow_empty=False`, or in otto's own selections, when the pattern *did*
match and `include_containers` / `include_local` then removed every match, the
same class is raised with the other of its two messages — that one names the
flag and tells you **not** to widen the regex, because the regex was already
right.

That flag advice (pass `include_containers=True` or `include_local=True`) is
for a Python caller, who can pass those keywords — including an instruction's
own `all_hosts(..., allow_empty=False)` call, whose error reaches the console
as raised. The selections otto makes itself take no such switch:
`otto monitor --live --hosts`, `--monitor-hosts`, `otto cov`, the coverage step
of `otto test` (with or without `--cov`), `ctx.cov`, and the coverage library
calls behind them. They word the message without the keyword instead, from
{meth}`~otto.config.scope.EmptySelectionError.cli_message`. A monitor
selection says `this command`; a coverage one names `coverage`, because a
Python caller of `otto.coverage` reads it too:

```text
pattern 'local' fullmatches 1 of the 4 host(s) this run may walk,
but coverage does not walk the built-in 'local' host, so nothing would be contacted.

The built-in 'local' host is the machine otto runs on, never a lab host:
name a lab host in the pattern instead.
```

The remedy depends on what was held out. For a container host the regex was
right — the message says `The regex is correct — do not widen it` and points
at `otto host <id> <verb>`, which reaches the container directly. For the
built-in `local` host the regex is what to change: no walk that holds `local`
out ever reaches it, so name a lab host instead.

Coverage walks always include container hosts and never the built-in `local`
host, so for `[coverage] hosts` only a `local`-only pattern lands here.

### Explicit targeting is scoped too

`otto host <id> <verb>`, `ctx.get_host("id")` and the host-id listing reach
only the hosts the run may target; {ref}`project-scope-hosts` has the rule,
its exceptions and the refusal.

### When a declaration and the loaded lab disagree

The consequence depends on **whose** declaration it is:

- **The driving project** — the first `OTTOPATH` entry, whose run this is
  — applying to none of the loaded labs, or applying but targeting no host in
  them, **aborts** at every project instruction. The error names the loaded
  labs, the declared patterns, and the `settings.toml` to edit; the two cases
  get different messages, because "load a different lab" and "widen
  `host_patterns`" are different fixes. The abort happens at the instruction,
  not at startup, so `otto host <id> <verb>` still works while you fix it.
- **A dependency** whose declaration admits no host here is **skipped**,
  loudly — one `WARNING` per project instruction. Either shape can be the
  reason, and each gets the text its own fix needs. No loaded lab applies to
  it:

  ```text
  project 'sensors' is not applicable to the loaded lab(s) [floor] (lab_patterns:
  bench.*) — skipping it for install
  ```

  …or a loaded lab does apply and no host in it matches:

  ```text
  project 'sensors' applies to lab(s) [bench] but its [project] host_patterns
  (gw-.*) match no host there — skipping it for install
  ```

  `otto run status` shows it as a row of its own and leaves it out of the
  tri-state fold, so a skipped dependency can neither vanish from the report
  nor drag the lab to PARTIAL — and the row says which of the two it was:

  ```text
  acme     installed
  sensors  not applicable (labs: floor)
  gateway  no matching hosts (host_patterns: gw-.*)
  ```

- **Every project's declaration excluding every host** fails the fleet walk itself
  with the same class of error, {class}`~otto.bootstrap.ProjectScopeError`,
  naming the loaded labs and each declaring project still contributing,
  rather than quietly touching nothing. Under the whole-lab fallback the same
  emptiness stays silent: an empty walk over an undeclared fleet means the
  *lab* itself is empty. When `-E` is what emptied it, the error names the
  switch instead ({ref}`projects-excluded-hosts-leave-play`). Through a
  project's own view (`self.ctx.all_hosts()`), the walk raises when that
  project's own scope admits no host, even if another project's does.

`otto run status --full` prints the resolved answer for every project — the labs
it applies to, and the hosts it targets:

```text
fleet of interest
acme     labs: bench1        hosts: sensor-1, sensor-2
sensors  labs: bench1, bench2  hosts: sensor-1
```

Every project otto resolved gets a row, declared or not — a project with no
`[project]` table shows every loaded lab and every host, which is what the
fallback means. Those are the sets as they stood when the run resolved them:
display data, not a walk's answer, since a walk re-derives membership live so a
container that joins later is scoped rather than frozen out.

A project the dependency pass skipped gets a row too, ending in
`skipped (unmet dependencies)`. No walk acts on it, but its declaration still
narrows the fleet, so it is listed where the fleet is explained. The bare
`otto run status` table leaves it out.

Context creation also logs one line at INFO, and only when something actually
narrowed:

```text
fleet of interest: 2 of 5 lab hosts (2 project(s), 0 excluded); outside it: h3 (only switched-off projects target it); h4 (no declared project targets it)
```

The `; outside it:` part names each lab host the fleet leaves out, and why: no
declared project targets it, or only projects switched off with
`--exclude-projects` do. It is absent when no host is left out, and otto's
{ref}`built-in local host <overview-local-host>` is never named there, though it
still counts in the lab total.

## What `cleanup` takes off the lab

The last two steps of `cleanup` are lab infrastructure, and each goes through
the library that owns it rather than issuing `tc` or `kill` itself:

| Step | Call | Scope |
| ---- | ---- | ----- |
| `--reset-impairments` | `otto.link.manage.repair_all(lab=ctx.unscoped.lab)` | every static link in the lab, in the run's scope or not — only the impairable ones can carry otto's netem |
| `--remove-tunnels` | `otto.tunnel.manage.remove_all_tunnels(lab=ctx.unscoped.lab)` | every otto tunnel in the lab, found by scanning |

Both run even when no host is in play; {ref}`project-scope-empty` says what
`cleanup` declines then.

Two consequences worth knowing before you rely on either.

**A qdisc otto did not create is left alone.** `repair_all` refuses to clear a
foreign root qdisc — the `tc` configuration a colleague put on a shared host is
not otto's to delete. Those refusals are
reported: `cleanup` comes back `Skipped` naming each declined link, which is
`is_ok` (a decline is not a teardown failure and does not abort the rest of a
best-effort cleanup) but is *not* `Success` — something may still be on that
netdev, and otto has just declined to take it off. A link with one end on a
host the loaded lab does not contain is declined the same way when otto
cleared an impairment on the end it can see, and is not mentioned when it
cleared nothing (see
[When one end is out of scope](../link/repair.md#when-one-end-is-out-of-scope)).
A link otto tried and failed to repair is a failure, as usual.

**A link that could never have been impaired is not a decline at all.**
`repair_all` files those in the same bucket (an implicit edge to the local
host is one), and `cleanup` drops them before reporting, asking the same
pure `impairment_refusal` predicate `otto link list` prints its reasons
from, so they never appear in `cleanup`'s `Skipped` message. A link with an
end whose route otto could not look up is different: otto could not tell
whether it is clean, so `cleanup` counts it as not repaired (see
[When the route moves](../link/repair.md#when-the-route-moves)).

**The tunnel reap is owner-agnostic and verified.** It finds tunnels by
scanning every `has_bash` host for otto's process tag, so a tunnel left behind
by a crashed run comes down with the rest — and it re-scans after killing. A
process still present in that second scan, or a host the scan could not reach,
fails the cleanup: those are the two ways a tunnel outlives its own reap.

**Order: the tunnel reap is last of all** — a tunnel can *be* the access path
to a host — with the impairment reset immediately before it.

**Docker staging goes with each project.** On every docker-capable host,
each project's `cleanup` also removes what otto staged for it in the
parent's private staging directory ({ref}`docker-staging`): its compose
stack's files (where its builds stage too) and each of its use-cases' files. `otto docker compose down` never removes
them, because the next `down` reads them back to scope what it stops. So a
compose project that still has containers under its label, running or stopped,
keeps its staging, and `cleanup` comes back `Skipped` naming it: `cleanup`
never takes a stack down, except a stack declared as a `docker_compose`
product, whose uninstall is part of `cleanup` ([Stacks that are
products](#stacks-that-are-products)). A stack whose containers cannot be listed keeps its
staging the same way, and `--full` shows its project's row as unknown. The
trees are named for the current `OTTO_COMPOSE_SUFFIX` (or your login when it
is unset; see
{func}`~otto.docker.compose.get_user_compose_project`), so a deployment made
under another suffix, or under an explicit compose project name, is not
found. `--full` and `ensure_clean` ask the same question: a tree `cleanup`
would remove makes its project's `products, coverage data, dev tools, staged files & staging` row dirty,
and a kept stack's tree does not.

Do not run `cleanup` while the same stack is being deployed or built: the same
project under the same login and `OTTO_COMPOSE_SUFFIX`, from another terminal
or session. Nothing locks a staging tree against that. The removal of a
stack's tree checks its containers again in the same shell command, so a stack
whose containers appeared since the survey is kept, but a deployment that has
staged its files and not yet started a container can still lose them: its
`up` then fails, or a later `down` without them falls back to removing by
label. A distinct suffix per session keeps sessions apart.

(cleanup-leaves)=

### What `cleanup` leaves behind

`cleanup` removes the file each product and dev tool was staged as, by its
declared path: `<stage_dir>/<artifact basename>`
({ref}`the staged-file lifecycle <staged-file-lifecycle>`). otto keeps no record
of what it staged, so the path comes from the declaration alone. On a host where
the product was never installed, a file of the same name in the same directory
is removed too, exactly as an install would have overwritten it. That is most
likely to matter for the default stage directory, the login home, where other
files live. The local host, the machine otto runs on, is no exception: an
entry that declares a `stage_dir` is staged there, and cleanup removes the
file of that name from that directory, unless that file is the artifact itself
(the `stage_dir` is the artifact's own directory): the copy onto itself fails,
so nothing was staged and cleanup leaves the build output alone.

`cleanup`, and the `lab is clean` line of `--full`, cover only the steps
above. These stay on the hosts:

- a stage directory that still holds something. After the files are gone,
  cleanup tries one `rmdir` on each `stage_dir` an entry declared, deepest first,
  and `rmdir` removes only an empty directory. One that is not empty, or whose
  parent the session cannot write (under `/opt`, say), is kept and logged at
  INFO, never a failure. A directory one component below `/` (`/tmp`, `/opt`)
  is never tried, and a sticky directory (`/var/tmp`) is never removed, so a
  shared system directory survives even when it is empty. A kept or empty
  directory does not make `is-clean` false: it asks about files only;
- the default stage directory. An entry that declares no `stage_dir` stages into
  the host's `default_dest_dir`, or the login user's home, and cleanup never
  removes either;
- the parents of a declared stage directory. Staging makes a missing directory
  with `mkdir -p`; cleanup removes only the directory the entry named;
- whatever a product's own `install` command placed outside its staged file;
- docker images. otto removes no product image at all: loaded, pulled, built
  or already there. A tarball names an image without showing that otto placed
  it, and another product may share it. `uninstall` of a `docker_image`
  product removes only its container ({ref}`docker-image-kind`). Remove an
  image with {doc}`../docker/image/rm` (`docker image rm`), and the untagged
  image an older tarball leaves after a rebuild with `docker image prune`;
- the docker staging root on the daemon host, `/tmp/otto-docker-<login>`
  ({ref}`where otto stages files on the parent <docker-staging>`). `cleanup`
  removes each project's tree under it, and the build inputs staged there, but
  never the root. Every session that logs in as the same account shares the
  root, otto creates it with mode 0700 and refuses one with any other mode, so
  removing it while another session is staging would break that session's
  host. Remove it on the host, as its owner, when you are done with the
  account's deployments;
- a toolchain tool's destination directory (`dest`). `cleanup` removes the
  tool files otto copied, never the directory: on a remote host otto never
  creates it, so it is not otto's to remove. A directory that was there before
  the install is still there, with whatever else it holds. A local host's
  transfer does create a missing `dest`, and that directory stays too;
- the parent directories of a containerised product's `cov_dir`. docker, not
  otto, creates a missing bind-mount source as root when the container
  starts. `cleanup` removes the emptied `cov_dir` itself
  ({ref}`the coverage lifecycle <cov-dir-lifecycle>`) and nothing above it.
  Remove a directory that is left with `rmdir` as root;
- any file a test or you made on a host.

## Many projects: composition and order

Composition is by *iteration over resolved projects in dependency order*, never by
cross-project subclassing.

- **Build-up walks dependencies first.** `install` and `install-tools` take the
  order bootstrap computed. An optional dependency that is present is simply in
  the walk; an absent one simply is not. A `coverage = "module"` kernel-module
  product also loads its host's `otto_kmodcov` dev tool at `install` when it is
  not resident, so `install-tools` before it costs nothing, and `cleanup`'s
  products-then-dev-tools order unloads the library after its consumers.
- **Teardown walks it reversed.** `uninstall`, `uninstall-tools` and `cleanup`
  bring the dependent down before the thing it depends on.
- **Building is fail-fast, tearing down is best-effort.** On teardown every
  project is attempted and the first failure is what gets reported — named:
  `uninstall failed in project 'widget': …`. With no failure, the first
  decline is reported instead of success — a step that kept something on
  purpose, such as a stopped container passed over or a docker stack's
  staging kept: `cleanup declined in project 'widget': host 'test3': …`. The
  exit status stays 0.
- **Host-global steps happen once, at the ends.** The debug sweep runs after
  every project has torn down, so it captures teardown-time activity; the
  toolchain removal follows it, so no log retrieval depends on tooling that
  step is deleting. `cleanup` then finishes with the lab's own
  infrastructure — impairments, and the tunnel reap last of all.

Ordering beyond dependency order is not configurable, and the orchestrator
itself is not open to override: a project customizes by overriding its own actions.

### One command, every project's flags

`otto run <name>` shows the **union** of the fields every registered body's
options class declares, for every project that takes part in the command: the
lab you select and `-I`/`-E` decide that, and a project that is out of scope
offers none of its flags ([When a project is out of
scope](../../setup/options-advanced.md#when-a-project-is-out-of-scope)). A
project that takes part but has no host in the loaded lab still offers its
flags, and a value passed for a project the run skips is accepted and unused.

A project instruction has one body per project and no single owner, so the walk
decides whether it runs. The walk visits each project that takes part and skips
each other one with a warning. When only one of the projects that declare
`deploy` takes part, its body runs and the others are skipped.

When otto has no body of its own for the name and **no** project that declares
one takes part, there is nothing to walk, and `otto -l bench run deploy` refuses
with exit 1. The refusal names the first declaring project the run left out, and
how to bring it in:

```text
'deploy' belongs to project 'radio', which is inactive for the loaded lab(s) [bench] (lab_patterns: radio-.*)
  activate it: -l radio-.*    or: -I radio
```

The same refusal comes from `otto -n -l bench run deploy`, and from
`otto.instructions.run_instruction(ctx, name="deploy")`, which raises
{class}`~otto.session.InstructionInactiveError`. A project that another
project taking part requires is still left out of the walk, so its project
instruction needs `-I` too, where its standalone instructions run. Otto's seven
never refuse this way: otto's own body is every project's, so they walk each
project that takes part.

The bodies' classes meet on one command, so the rule of [One flag per name
on a command](../../setup/options-advanced.md#one-flag-per-name-on-a-command)
decides between them. What is particular to project instructions:

- Two projects both inheriting `--ensure` from `InstallOptions` share one
  declaring class, which is why the first-party flags stay single however many
  projects override the body. Its value reaches every body whose class carries
  that field.
- A clash between two projects' body classes names the instruction, the field
  and the project on each side, with the fix: *share one base class, in a
  required dependency or a library package, or rename the field.*
- One project with the same field on two instructions has no conflict: they are
  separate commands.

**The field name is the key**, on this path as on every other: a value someone
gave reaches every class with a field of that name, including the `status` and
`uninstall` bodies that `--ensure` runs; see [The name is the
key](../../setup/options-advanced.md#the-name-is-the-key).

**Where a shared base lives.** In a project the sharing projects **require**, or in a
library package — never in an optional project. Bootstrap imports every configured
project's init, so an optional project that is merely inactive still works; but one
absent from the workspace is not importable, and the project whose init dies on
that import drops out of the run.

## Where the logs land

Retrieval writes into a documented tree, keyed by host id and then product —
{ref}`The run tree <run-tree>` has the shape, and it is a contract: an
override that retrieves logs its own way should still land them there wherever
a host attribution exists. `<run>` is the active command's output directory
(see [Logging and artifacts](index.md#logging-and-artifacts)) unless a caller
passes an explicit `dest=`.

Product logs are owner-scoped and hauled per project, each product into its own
subtree; debug logs come in two flavours — a product's `debug_log_globs`
land under that product, and the host's own are swept once into
`logs/<host_id>/debug/`. `uninstall` and `cleanup` gather product logs **before**
each project's teardown and sweep debug logs **after** the last one. Retrieving
zero logs is success. A glob with no matches collects nothing, and so does a
concrete `debug_log_globs` path that is not there (an uninstall commonly
removes its own log file, so a second `cleanup` finds none): the haul notes it
and carries on. `--require-product-logs` is how a run whose whole purpose was
the logs turns an empty haul into a failure, and it is asked only of hosts the
project actually has products on.

(run-status)=

## Reading `status`

`otto run status` prints each counted project's state and exits on the lab-level
aggregate, so a script can branch without parsing the table:

| Exit | Aggregate | Meaning |
| ---- | --------- | ------- |
| `0` | INSTALLED | every counted project is installed |
| `1` | UNINSTALLED | every counted project is uninstalled |
| `2` | PARTIAL | anything in between — `otto run install --ensure` recovers it |

In a project that is installed, a product that is not current (its
`is_current` answers False, as a `docker_compose` stack's does when its
inputs changed; {ref}`docker-compose-kind`) gets one line after the table:

```text
  docker-host/api-stack: installed, out of date (run install to update)
```

It is still installed: the line changes neither the project's state nor the
exit code. `otto run install`, and `install --ensure`, update it.

A project with nothing to say about its install state — no products anywhere, no
registered actions, a docs-only project — is **not counted**: it is absent from the
table rather than listed with a made-up state, and it cannot drag the aggregate
to PARTIAL forever.

A project whose declaration **admits no host** in this run is left out for a
different reason and shown differently — `not applicable (labs: …)` or
`no matching hosts (host_patterns: …)` on a row of its own. It is never asked,
because its fleet is empty by declaration, so it has no state to fold;
see [When a declaration and the loaded lab
disagree](#when-a-declaration-and-the-loaded-lab-disagree).

`await otto.project.is_uninstalled()` is that first row as a boolean, for a
script that only wants to know whether the lab is empty. There is **no**
`is_installed()` at this layer — `False` on it would cover PARTIAL and
UNINSTALLED alike — so every other question reads `status()`.

### `--full`: the lab's other axis

`status` answers about *products*. `otto run status --full` adds the second
axis — everything [`cleanup` takes off the lab](#what-cleanup-takes-off-the-lab)
— one row per thing it would act on:

```text
acme     installed
widgets  uninstalled
products, coverage data, dev tools, staged files & staging  acme     clean
                                                            widgets  dirty
toolchain tools                                             test1    clean
                                                            test2    unknown — the toolchain probe did not answer: …
impairments                                                 core     dirty — a->b
                                                            edge     clean
tunnels                                                     lab      unknown — the scan could not reach test2
lab is dirty — otto run cleanup takes it off
lab is partially installed; otto run install --ensure recovers it
```

Three things about that are contracts rather than styling:

- **The exit code does not move.** It still means install state and nothing
  else — the run above exits `2` because the *install* aggregate is PARTIAL,
  and a fully installed lab with dev tools left on it and a tunnel up still
  exits `0`. The cleanliness aggregate is its own line, just above the
  install answer.
- **`unknown` is a cell, not a crash.** `is_clean()` *raises* on a state nobody
  could read; `--full` shows it as `unknown`, so an unreachable host does not
  hide the hosts that answered. Both read the same probes, so the rows and the
  boolean agree.
- **It costs device work.** Bare `otto run status` counts products and
  nothing else. `--full` adds a netem read per impairable link and a process
  scan per `has_bash` host — the same reads the `clean` ensure step makes.
  Links otto refuses to impair get no row at all, such as a hop edge to the
  local host. A refused link is never read, so there is no state to show; `cleanup` names
  the scan-found refusals in its own `Skipped` message. A lab with no link
  otto can impair has no `impairments` section at all. A link with an end
  whose route otto could not look up, and an impairment of otto's that no
  link places (see
  [Impairments no link places](../link/list.md#impairments-no-link-places)),
  each show as `unknown`, not clean. So does a host otto could not fully
  read while looking for such impairments.

The install answer still prints after the cleanliness line: `lab is installed`
(exit `0`), `lab is uninstalled` (exit `1`) or `lab is partially installed`
(exit `2`). The two lines answer different questions. `lab is dirty` above
`lab is installed` means the products are on and `cleanup` would still find
something to take off, which is the normal state of a lab in use. The
cleanliness line sets no exit code; a script asks `await
otto.project.is_clean()` instead. What `lab is clean` does not cover is in
{ref}`cleanup-leaves`.

The same report is a library call: `await otto.project.cleanliness()` returns
one `CleanlinessItem` per row, grouped in `cleanup`'s own step order, plus the
`overall` aggregate — in which a **dirty** row outranks an unreadable one.

## See also

- {doc}`index`: the `otto run` command and its options.
- {doc}`taking-a-lab-down`: the order to run these commands in.
- {doc}`../../setup/customizing-project-instructions`: override one of the seven.
- {doc}`../dry-run`: what `--dry-run` shows for each command.
