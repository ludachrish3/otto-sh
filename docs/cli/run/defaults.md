# Default lab actions

Every project with products gets a working `otto run install` — and `uninstall`,
`cleanup`, `get-logs`, `install-tools`, `uninstall-tools` and `status` — for
free. Otto declares those seven itself, before it imports any project's init
modules (the Python modules a project's `init` setting names,
{doc}`../../configuration/settings`), so a lab that has only declared its
products can already be installed, torn down, and asked what state it is in.

They are **project instructions**: an `@instruction(...)` declared on a
`ProjectActions` method rather than on a free function, which gives one name a
fixed walk across the lab's projects and **one body per project**. Otto's seven are
declared exactly the way a project declares its own — the same decorator, the same
table. `otto run --list-instructions` shows them in their own panel,
attributed to otto rather than to a project.

## The four surfaces, and the one override point

The same seven behaviors are available in four places, and all four dispatch
through the same code:

| Surface | Looks like |
| ------- | ---------- |
| An instruction | `otto run install` |
| A script | `await otto.project.install()` |
| A test body | the same call, inside a test |
| A test marker | `@pytest.mark.ensure("installed")` on the class or test |

```{important}
**A standalone instruction is never an override point.** A project customizes lab
behavior by declaring the method on a registered `ProjectActions` subclass —
never by defining a standalone instruction of its own named `install`.
```

A standalone instruction that tries to claim a project instruction's name — any
of them, not only otto's seven — is refused at registration; see
[The collision error](../../setup/project-instructions.md#the-collision-error).

## Zero effort: one project, one command

With products registered (see
{doc}`Registering products <../../configuration/declared-products-tools>`) and nothing else done:

```bash
otto --lab my_lab run install
```

That walk is:

1. Otto takes every parsed project in dependency order from the run's context
   (`ctx.unscoped.ordered_projects`, one snapshot of what bootstrap computed;
   {ref}`project-scope-python`), and skips each one that does not take part in
   the run, saying why ({doc}`../projects`).
2. Each project gets its `ProjectActions` — the subclass it registered, or otto's
   default — constructed with that project and that project's *view* of the live
   context.
3. Each project's `install()` fans out across its **fleet of interest**:
   `ctx.all_hosts()`, which leaves out the built-in `local` host, every Docker
   container the project owns nothing on, and every host outside the
   project's declared universe (see [The fleet of
   interest](#the-fleet-of-interest)). Hosts proceed in parallel.
4. On each host, `install(owner=<project name>)` installs that project's products in
   declaration order.
5. The first project that will not install stops the walk.

Because of the `owner=` scope in step 4, on a host shared by two projects one
project's `install` never touches the other's products.

The other six follow the same shape:

| Instruction | First-party flags (default) | Walk |
| ----------- | ----------------- | ---- |
| `install` | `--ensure` (off), `--recover-partial` (on, meaningful with `--ensure`; {ref}`what it does <recover-partial>`) | dependencies first, fail-fast |
| `uninstall` | `--product-logs` (on), `--debug-logs` (on) | dependents first, best-effort |
| `cleanup` | `--product-logs` (on), `--debug-logs` (on), `--reset-impairments` (on), `--remove-tunnels` (on) | dependents first, best-effort |
| `get-logs` | `--product-logs` (on), `--debug-logs` (on), `--require-product-logs` (off) | order immaterial, best-effort |
| `install-tools` | `--dev` (on), `--toolchain` (off) | dependencies first, fail-fast |
| `uninstall-tools` | `--dev` (on), `--toolchain` (off) | dependents first, best-effort |
| `status` | `--full` (off) | reads only; changes nothing |

Every one of those is a `--flag / --no-flag` pair, as usual. A project adds its own
flags to any of these by overriding the body — see [Your project's flags on a
default](#your-projects-flags-on-a-default) — and `--help` shows the union across
every configured project.

`uninstall` takes products off and leaves dev tools installed (a loaded
`otto_kmodcov` stays loaded). `uninstall-tools` is the other half on its own:
each project's dev tools come off, products stay, and `--toolchain` also removes
the host-global toolchain tools, even after a dev tool refused to go.

`uninstall` acts on every project in the run and every product each one has
on its hosts. It has no option for one project or one product. To keep a
project's products on, switch that project off for the run with `-E`
({doc}`../projects`). `otto host <id> uninstall` narrows to one host, and
takes every product on it off ({doc}`../host/index`).

`cleanup` is strictly more than `uninstall`: each project also gives up its own dev
tools, its products' coverage counters
({ref}`the coverage lifecycle <cov-dir-lifecycle>`) and the files otto staged for
them ({ref}`the staged-file lifecycle <staged-file-lifecycle>`), the host-global toolchain tools come off, and the lab's own leftovers go
with them — netem impairments are reset and every otto tunnel is reaped. See
[What `cleanup` takes off the lab](#what-cleanup-takes-off-the-lab) for what
those last two do and do not touch, and `otto --lab my_lab -n run cleanup` to
see every removal it would make, host by host ({ref}`dry-run-lab-verbs`). The
order to take a lab down in is {ref}`teardown-recipe`.

(recover-partial)=

**`--ensure` and `--recover-partial`.** `--ensure` turns `install` into a
converge, which is also what an `ensure("installed")` marker does before a
test. It reads the lab's state first ([Reading `status`](#reading-status)). An
installed lab is a skip, and an uninstalled one is installed. A partially
installed lab is not topped up: with `--recover-partial` (on by default) otto
runs `uninstall` over the whole lab, every project and every product, then
installs everything again. If that uninstall fails, nothing is installed.
`--no-recover-partial` goes straight to the install instead, and that install
passes over every product that is already installed, so only the missing ones
are installed. That recovery runs
`uninstall`, never `cleanup`, so it leaves coverage data alone
({ref}`the coverage lifecycle <cov-dir-lifecycle>`).

## What a run prints

Each host says what became of every product as it goes: `staged`, then
`installed`, or `skipped — <reason>`, or, at WARNING, the failed status and its
message. `install` reads each product's installed check first, so a product
that is already there prints `skipped — already installed` and is neither
staged nor installed again. There is no force mode: to install it again, run
`uninstall` first. A run over several hosts and products therefore shows which one passed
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
with `otto.get_options` wherever it is needed: a product's `install` hook, a
host method, a test. No override is involved; the example is
[An option for one instruction](../../setup/options-classes.md#an-option-for-one-instruction).

A project changes what one of the seven does by declaring that method on its
`ProjectActions` subclass, with otto's options class for it or one that
inherits it:

```{literalinclude} ../../examples/getting-started/libs/gs_example/actions.py
:language: python
:start-after: "# doc: begin actions"
:end-before: "# doc: end actions"
```

`otto run install` now carries `--ensure`, `--recover-partial` **and**
`--channel`. The body above receives the first two on its own class and reads
the third from `BedChannel`, the class registered for `"run install"`.

Three rules govern that:

- **The options class must be, or inherit, the first-party class for that name.**
  `InstallOptions`,
  `UninstallOptions`,
  `CleanupOptions`,
  `GetLogsOptions`,
  `InstallToolsOptions` and
  `StatusOptions` are exported from
  `otto.project` for exactly this. An override whose class does not inherit
  the right one is refused at registration, naming the project, the instruction
  and the class it must inherit.
- **Each body receives its own class**, constructed from the parsed flags its
  class declares and validated by pydantic. A body never sees another project's
  fields, so its type annotation is exact.
- **The lab-wide steps read the same instance.** `--debug-logs`,
  `--reset-impairments` and `--remove-tunnels` are fields on otto's options
  class, so a project's `CleanupOpts(CleanupOptions)` carries them by
  inheritance and the orchestrator reads them off the project's instance. The CLI
  and a converge cannot disagree about them.

Two of otto's bodies call another one — `cleanup`'s product half calls
`uninstall`, and `is_uninstalled()` probes `status` — and **your override is
what runs**, handed an instance of your own options class. Otto rebuilds the
instance it was holding as that class by the same declaring-class rule: fields
you share with otto's class arrive (`otto run cleanup --no-product-logs`
reaches your `uninstall` body's `product_logs`), and the fields you added take
their defaults.

A field you added with **no default** is the one shape that cannot work:
`cleanup` holds a `CleanupOptions` and `is_uninstalled()` holds nothing at all,
so there is no value to pass and none to fall back on. Otto refuses it by name
— the class, the field and the method to override. Give the field a default,
or override `cleanup` / `is_uninstalled` as well and call your own body from
there.

An override supplies `options=` and a body; it does **not** need to restate the
walk shape. Those six keywords are fixed by the *first* declaration of a name —
for the six, by otto, before any project is imported. A project that restates one
with the same value is accepted; a project that restates one with a **different**
value fails at init, naming the keyword:

| Keyword | What it fixes |
| ------- | ------------- |
| `walk` | `"forward"` (a dependency before its dependents) or `"reverse"` (the order a teardown wants). |
| `continue_on_failure` | `True` attempts every project and reports the first failure seen; `False` stops the walk at the first failing project. |
| `require_dependencies` | `True` refuses to start when a kept project's required dependency was dropped by the loaded lab; `False` walks whatever is present. |
| `combine_results` | Folds `{project name: that body's return}` into the instruction's single return value; the default reports the first failure, else the first decline (a step that answered `Skipped`), with the project name stamped into the message. |
| `render` | Turns that combined value into what the command prints and exits on; `None` leaves the leaf's ordinary handling in place. |
| `dry_run_preview` | `True` makes `otto -n run <name>` print the plan of what the instruction would do before the dry-run block ({ref}`the lab-level verbs <dry-run-lab-verbs>`). Honoured only for `install`, `uninstall`, `cleanup`, `install-tools` and `uninstall-tools`, otto's own; declaring it on any other name is refused at init. |

A project declaring a name otto has never heard of *is* the first declaration, so
it sets all six, and a second project declaring the same name inherits them.

**One actions class per project.** `register_project_actions` keys the class by
the project whose init import registers it, and refuses a call made anywhere
else. Registering a second class for the same project is refused unless the call
passes `overwrite=True`, which replaces the class and every body it declared:
a name the new class no longer declares loses that project's body, and when that
project was the name's first declarer, the walk shape comes from the next
declarer instead. See
[Project instructions](../../setup/project-instructions.md#project-instructions)
for the declaration in full.

(fleet-of-interest)=

## The fleet of interest

Step 3 above says the walk fans out across "the fleet". The fleet is not
automatically the whole loaded lab: it is the set of hosts the projects in this
run declared an interest in.

A project declares that in the `[project]` table of its `.otto/settings.toml` —
`lab_patterns` and `host_patterns`, both matched with `re.fullmatch` (see
{ref}`project-scope` for the schema):

```toml
[project]
lab_patterns  = ["bench.*"]
host_patterns = ["sensor-.*"]
```

From there, which hosts a walk reaches is decided by **which object the call
goes through**, never by an argument the call site has to remember:

| Walk goes through | Base set |
| ----------------- | -------- |
| `self.ctx` inside a `ProjectActions` (the project's view) | that project's universe |
| the plain context (`otto.context.get_context()`, host-global steps) | the hosts in play ({ref}`project-scope-hosts`) |

The hosts in play are the union of the declaring projects' hosts, less
`-E`; when no project declares `[project]` they are the whole loaded lab.
{ref}`project-scope-hosts` is the one home of that rule.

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

### Narrowing further: `pattern=`

`pattern=` picks a **subset** of that base set, never a superset, and it is a
full match:

```python
import re

await self.ctx.do_for_all_hosts(_dispatch_install, pattern=re.compile("sensor-.*"))
```

A pattern that matches none of the hosts the walk may reach raises
{class}`otto.lab.EmptySelectionError <otto.config.scope.EmptySelectionError>` rather than doing nothing:

```text
pattern 'sensor' fullmatches none of the 6 host(s) this run may walk,
so the selection is empty and nothing would be contacted.

Host patterns are FULL matches, never substring searches. To match by prefix,
append a wildcard — 'sensor.*' — wrapping any alternation first, as
'(sensor).*'.
```

When the pattern *did* match and `include_containers` / `include_local` then
removed every match, the same class is raised with the other of its two
messages — that one names the flag and tells you **not** to widen the regex,
because the regex was already right.

That flag advice is for a Python caller, who can pass the keyword — including
an instruction's own `all_hosts` call, whose error reaches the console as
raised. The selections otto makes itself take no such switch:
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
  with the same class of error, naming the loaded labs and each declaring project
  still contributing.
  Under the whole-lab fallback the same emptiness stays silent: an empty walk
  over an undeclared fleet means the *lab* itself is empty.
  When `-E` is what emptied it, the error names the switch instead
  ({ref}`projects-excluded-hosts-leave-play`).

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
not otto's to delete — and it refuses a management or hop-transit interface for
the self-lockout reasons `link impair` refuses them. Those refusals are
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
`repair_all` files those in the same bucket — every implicit hop edge is one,
since they carry no named interface — and `cleanup` drops them before
reporting, asking the same pure `impairment_refusal` predicate `otto link list`
prints its reasons from, so they never appear in `cleanup`'s `Skipped`
message.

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
never takes a stack down. A stack whose containers cannot be listed keeps its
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

(teardown-recipe)=

## Taking a lab down

Take a lab down in this order:

1. `otto --lab my_lab run uninstall` takes every project's products off and
   leaves their coverage data ({ref}`the coverage lifecycle <cov-dir-lifecycle>`).
2. `otto --lab my_lab run uninstall-tools` takes their dev tools off.
3. `otto --lab my_lab docker compose down <use-case>`, for each use-case you
   brought up ({doc}`../docker/compose/down`). `cleanup` never takes a stack
   down, so this comes before it. Steps 1 and 2 come before this one, while
   the products and tools on the stack's containers can still be reached.
4. `otto --lab my_lab run cleanup` removes the rest: the coverage counters, the
   staged files, the toolchain tools, the docker staging, impairments and tunnels.

Without a compose stack, step 4 alone does all of this, since `cleanup` also
takes the products and dev tools off. Steps 1 and 2 matter only because step 3
makes a container's products unreachable.

On a lab you share, run step 4 as:

```bash
otto --lab my_lab run cleanup --no-reset-impairments --no-remove-tunnels
```

The impairment reset and the tunnel removal reach every impairment and tunnel
in the lab, other people's
included. The toolchain tools come off either way.

After step 3, `cleanup` prints `skipped: cleanup declined in project '…':
host '…': container not running` for each container host it passes over. The
container is gone, so there is nothing of it to remove, and `cleanup` exits 0.
What is still on the hosts after step 4 is in {ref}`cleanup-leaves`.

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
itself is not overrideable: a project customizes by overriding its own actions.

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

## Reading `status`

`otto run status` prints each counted project's state and exits on the lab-level
aggregate, so a script can branch without parsing the table:

| Exit | Aggregate | Meaning |
| ---- | --------- | ------- |
| `0` | INSTALLED | every counted project is installed |
| `1` | UNINSTALLED | every counted project is uninstalled |
| `2` | PARTIAL | anything in between — `otto run install --ensure` recovers it |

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
  Links otto refuses to impair get no row at all — every implicit hop edge,
  and also the management or hop-transit interfaces a scan turns down.
  A refused link is never read, so there is no state to show; `cleanup` names
  the scan-found refusals in its own `Skipped` message. A lab with no link
  otto can impair has no `impairments` section at all.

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

