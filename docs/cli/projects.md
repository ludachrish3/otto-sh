# Project activation

*Reference.*

Which projects a command deals with, decided by the labs you load, and the
switches that override that in either direction. To declare the labs and hosts
a project targets, see {doc}`../configuration/lab/project-scope`.

A project that is not active for an invocation is not walked, cannot have its
instructions dispatched, and cannot fail your run by being broken.

## Common tasks

Run a command for one project only, by switching the others off:

```console
$ otto --lab bench -E radio-fw,radio-app run install
```

Run a project's instruction under a lab its `lab_patterns` do not match:

```console
$ otto --lab bench -I radio-fw run flash-radio
```

See which labs each project applies to:

```console
$ otto --list-labs
```

Run without a broken project you are not using: switch it off, and unless an
active project requires it, its load error becomes a warning
([below](#a-broken-project-you-are-not-using-is-a-warning-not-a-failure)).

```console
$ otto --lab bench -E fleet-tools run status
```

## The model

Resolution order, stated once and consulted by every enforcement point:

**explicit switch > lab inference > default-on**

- An explicit `--exclude-projects` wins over everything; then
  `--include-projects`; a name in both is a usage error.
- Otherwise, if the project declared a `[project]` table, its `lab_patterns` and
  `host_patterns` are matched against the loaded labs. A project no loaded lab
  applies to — or one whose `host_patterns` match no host in the labs that do,
  a *host-starved* project — is inactive. See {ref}`project-scope`
  for that schema.
- Otherwise the project is active. **A project that declared no `[project]` table is
  always active**, so a single-project workspace is unaffected and activation is
  opt-in.

With no lab loaded there is no inference to make, so every project that `-E`
has not switched off is active.

## The switches

| Switch | Meaning |
| ------ | ------- |
| `--include-projects`, `-I` | Force these projects **active**, overriding lab inference |
| `--exclude-projects`, `-E` | Switch these projects **off**, overriding lab inference |

Both are root options, so they go **before** the subcommand. Both repeat, and
each occurrence also splits on commas: `-E a,b` and `-E a -E b` are the same
selection. **Only** the comma separates — unlike `OTTOPATH`, which
splits only on the OS path separator.
Segments are stripped, and an empty one is dropped rather than refused, so a
trailing comma or a shell-built `-E "$NAMES"` is harmless.

Names are matched against the discovered projects' `name` fields the way project
dependencies are: PEP 503-normalized, so case and `_`/`-`/`.` punctuation do
not matter. `-I radio_FW` finds `radio-fw`.

A name that matches no discovered project is a usage error, not a silent no-op:

```console
$ otto --lab radio -E radio-fww run flash-radio
no project 'radio-fww' — did you mean 'radio-fw'?
```

So is a line that says both things about one project:

```console
$ otto --lab radio -I radio-fw -E radio-fw run flash-radio
Usage: otto [OPTIONS] COMMAND [ARGS]...
Try 'otto -h' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────╮
│ Invalid value for --include-projects / --exclude-projects: project(s)        │
│ radio-fw appear in both --include-projects and --exclude-projects — pick one │
╰──────────────────────────────────────────────────────────────────────────────╯
```

Both exit **2**: they are things you typed, not things the lab decided.

Tab completion offers the discovered project names. It is fed by discovery alone —
never by a full bootstrap — so `otto -I <TAB>` cannot be slowed or hung by
another project's `init` module.

## What enforcement looks like

Activation bounds every surface: what a command lists, walks, targets or
dispatches comes only from the projects that take part and the hosts they
target ({ref}`project-scope`). The exceptions, the commands and lookups that
must see the whole lab, are listed in {ref}`project-scope-exceptions`. Where
activation leaves something out, otto says which axis decided, as below.

### Fleet walks skip the project, out loud

The project verbs (`install`, `uninstall`, `status`, and the rest) walk the
active projects and log a line for each one they left out. Switched off:

```console
$ otto --lab radio -E radio-fw run status
WARN     project 'radio-fw' switched off for this run (--exclude-projects radio-fw)
         — skipping it for status
```

Left out by the labs, where the answer *is* the display, so `status` prints a
row instead of a warning:

```console
$ otto --lab bench run status
radio-fw  not applicable (labs: bench)
lab is uninstalled
```

(projects-excluded-hosts-leave-play)=
### Its hosts leave play

The hosts a switched-off project declares in `[project] host_patterns` are no
longer in play for the run. No host-wide walk reaches them (cleanup,
toolchain, debug logs, `otto monitor`, coverage collection), and the
reservation gate, including its shell-completion check, no longer requires
their resources, so `-E fleet-tools` is also how you run without holding the
fleet-tools rig. A host that an active project also declares stays in play.

Switching off *every* project that declares a fleet leaves no host in play. It
never falls back to the whole lab, which is reserved for runs where no project
declares `[project]` at all. A command that would act on the lab then refuses
before it runs ({ref}`project-scope-empty` lists the ones that still run),
naming the switch rather than your `host_patterns`
({ref}`project-scope-empty` tells the two refusals apart):

```text
no host is in play: every project whose [project] declaration admits a host in
the loaded labs was switched off for this run (--exclude-projects), so every
fleet walk would be empty.

    switched off: fleet-tools

Drop --exclude-projects for a project whose hosts this run should reach.
```

`otto reservation check` does not refuse: with no host in play, it requires
only the lab's own resources.

### Instruction dispatch refuses, and tells you how to undo it

An instruction belongs to the project that registered it. Ask for one whose owner
is inactive and otto refuses **before the body runs**, naming the axis and
handing you a runnable fix:

```console
$ otto --lab bench run flash-radio
'flash-radio' belongs to project 'radio-fw', which is inactive for the loaded lab(s) [bench] (lab_patterns: radio)
  activate it: -l radio    or: -I radio-fw
```

```console
$ otto --lab radio -E radio-fw run flash-radio
'flash-radio' belongs to project 'radio-fw', which was switched off for this run (--exclude-projects radio-fw)
  activate it: remove --exclude-projects radio-fw    or: -I radio-fw
```

Both exit **1**. The hint is printed unwrapped whatever your terminal width,
so it can be pasted as-is.  `-I radio-fw` makes the project take part but adds
no host: under `bench`, where radio-fw's patterns match none, what runs
depends on whether another project puts a host in play
({ref}`what a project forced on with -I meets <project-scope-forced-on>`).

A third shape appears when the labs match but the hosts do not — the project's
`host_patterns` select nothing in the loaded labs — and it names the patterns
rather than the labs.

A project's root command (one its `init` module registered with
`register_cli_command` or `@cli_command`) is refused the same way, with the
same exit code and hint. A lab-free command is judged before any lab is
loaded, from `-l` (or `OTTO_LAB`), `-I` and `-E` alone, so a project whose
`host_patterns` match nothing still takes part there.

Neither is refused when a participating project requires the owner, directly
or through a chain of required dependencies, the same rule that keeps such a
project's load errors fatal.

First-party instructions and commands (`status`, `install`, `otto inventory`
and the rest of the built-ins) have no owning project and are never refused.

Help and tab completion follow the same rule before the command runs:
`otto --lab bench run --help` does not list `flash-radio`, and
`otto --lab bench run <TAB>` does not offer it. Only the listing hides it;
typed in full, it reaches the refusal above. What help and TAB offer, and how
to see a hidden entry, is in {ref}`project-scope-help`.

### Tests and listings search only the active projects

`otto test`, `--list-tests`, the dry run and `--list-markers` look only in the
projects that take part. A project left out has no tree and no marker panel,
and is never collected. A run logs one line for each project it left out, the
fleet walks' line with `test` as the verb:

```console
$ otto --lab alpha test test_in_a
WARN     project 'project_b' is not applicable to the loaded lab(s) [alpha]
         (lab_patterns: beta) — skipping it for test
```

The listings and the dry run log no such line; they say it with the
not-searched lines below when it decides the answer. A `--list-tests` that
selects no test, because every project was left out for example, prints those
lines after any trees and still exits **0**.

A name only a left-out project holds is an unknown name: the command exits **2**
with did-you-mean suggestions from the projects that were searched, then one
line per project left out, each saying how to search it (`-I <project>`, or
dropping the `-E`):

```console
$ otto --lab alpha test --list-tests test_only_b
Usage: otto test [OPTIONS] [NAMES...]...
Error: Invalid value for NAMES: no collected test matches: 'test_only_b' (did you mean: test_in_a?)
project project_b was not searched: its lab_patterns (beta) do not match the loaded lab(s) alpha. Use -I project_b to search it anyway.
```

(not-searched-lines)=
The line takes one of three forms, by why the project was left out (lists are
joined with `, `):

```text
project {name} was not searched: its lab_patterns ({patterns}) do not match the loaded lab(s) {labs}. Use -I {name} to search it anyway.
project {name} was not searched: its host_patterns ({patterns}) match no host in the loaded lab(s) {labs}. Use -I {name} to search it anyway.
project {name} was not searched: it was switched off with -E {name}. Remove -E {name} to search it.
```

`No tests matched the selection.` (exit **1**) is for a selection no table
knows a name for, or an empty `-m` selection; it carries the same lines.
`--list-labs` shows only the labs each project applies to, and the other
listings follow the same rule. Without `--lab` there is no lab to decide, so
the listings show every project the switches leave in and say so
({ref}`project-scope-active`).

### A broken project you are not using is a warning, not a failure

If a project whose `init` module fails to import is inactive, the failure demotes
to one line and the run continues:

```console
$ otto --lab bench --show-lab
warning: project root /work/radio-fw: failed to load radio_fw: ModuleNotFoundError("No module named 'does_not_exist_anywhere'")
warning: project 'radio-fw' failed to load, but is inactive for this run (not applicable to lab(s) [bench]) — continuing without it
╭──────────────────────────╮
│ lab bench                │
│ ├── ...                  │
```

Load a lab it *is* part of and the same breakage is fatal again:

```console
$ otto --lab radio --show-lab
warning: project root /work/radio-fw: failed to load radio_fw: ModuleNotFoundError("No module named 'does_not_exist_anywhere'")
Cannot run commands while a project fails to load (see warnings above).
```

**A project you `-I` stays fatal when it is broken.**

**So does a broken project that an active project requires.** If an active
project declares a **required** `[dependencies]` entry on the broken project,
directly or through a chain of required dependencies, its error is fatal even
when the broken project is switched off with `-E` or outside the loaded labs.
The active project's own `init` module has already run against whatever the
broken project registered before it failed, so otto does not continue on that
basis. `-E` says that you handle the project's *install* yourself (see
[below](#dependencies-of-a-project-you-switched-off)). It does not excuse the
project failing to load. An **optional** dependency does not make a broken
project fatal. The refusal names the active projects that require the broken
one:

```console
$ otto --lab radio -E radio-fw --show-lab
warning: project root /work/radio-fw: failed to load radio_fw: ModuleNotFoundError("No module named 'does_not_exist_anywhere'")
error: project 'radio-fw' failed to load and is inactive for this run (--exclude-projects radio-fw), but active project 'radio-app' requires it — switch 'radio-app' off too with --exclude-projects, or fix 'radio-fw'
Cannot run commands while a project fails to load (see warnings above).
```

To run without the broken project, switch off the projects that require it as
well, or fix it. A library caller finds the same facts on
{class}`otto.session.ProjectLoadError`'s `required` list, one
{class}`otto.session.RequiredProject` per broken project.

```{note}
This gate demotes on the **lab axis only** — the explicit switches plus
`lab_patterns` — because it runs before the lab is built. A project that would
have been inactive only because its `host_patterns` match no host in the lab
is not yet known to be inactive here, so its import error is still fatal.
```

## Dependencies of a project you switched off

A project can declare `[dependencies]` on other projects (see
{doc}`../configuration/settings`). Dropping a provider that something else
requires is a real decision, and otto splits it by *which axis* dropped it.

**The labs dropped it** — the dependent says the provider must be handled, the
labs say it cannot be here. That is a contradictory configuration, so a walk
that would build on top of it refuses before contacting any device, naming both
fixes:

```console
$ otto --lab bench run install
error: project 'radio-app' requires 'radio-fw', but radio-fw is not applicable to
the loaded lab(s) [bench] (lab_patterns: radio). Load a lab radio-fw applies to,
or pass --exclude-projects=radio-fw to declare it handled externally.
```

**You dropped it** with `-E` — that is you signing off on exactly this case
("I installed that one by hand"), so it warns and proceeds:

```console
$ otto --lab radio -E radio-fw run install
WARN     project 'radio-fw' switched off for this run (--exclude-projects radio-fw)
         — skipping it for install
WARN     project 'radio-app' requires 'radio-fw', which was switched off
         (--exclude-projects radio-fw) — proceeding as though radio-fw is
         handled externally
```

Only **build-up** walks (`install`, `install_tools`) refuse. A teardown or a
read-only verb warns and carries on.

An **optional** dependency never refuses on either axis. It logs that it went
unsatisfied and names the axis that dropped it.

## Edge notes

**Excluding the project you are standing in is allowed.** `-E` of the driving project
is not special-cased: the lab still loads from it, and the walks simply skip it.

```console
$ otto --lab bench -E fleet-tools run status
WARN     project 'fleet-tools' switched off for this run (--exclude-projects
         fleet-tools) — skipping it for status
```

**`-I` does not invent a fleet.** Forcing a project active whose `host_patterns`
match no host in the loaded labs makes its own fleet walk fail loudly rather
than quietly doing nothing:

```console
$ otto --lab radio -I radio-fw run install
error: project 'radio-fw' applies to loaded lab(s) radio, but its [project]
host_patterns match no host there, so every fleet walk it drives would be
empty.
    host_patterns: nosuchhost
Widen host_patterns in /work/radio-fw/.otto/settings.toml (['.*'] is every
host in those labs), or load a lab that holds the hosts this project targets.
```

That refusal exits 1, and it is what you see when another project puts a host
in play.  When none does, the empty-scope refusal comes first; every command's
outcome, `otto run cleanup`'s skip line included, is in
{ref}`the forced-on table <project-scope-forced-on>`.

**Help and completion are decided before the lab loads.** They read only `-l`,
`-I`, `-E` and `lab_patterns`, never `host_patterns`. If radio-fw's
`host_patterns` match no host in `radio`, `otto --lab radio run --help` still
lists `flash-radio`, though running it there is refused: with the empty-scope
refusal when no other project puts a host in play, else naming the patterns
([the third shape](#instruction-dispatch-refuses-and-tells-you-how-to-undo-it)).
The rest of what help and TAB offer is in {ref}`project-scope-help`.

## See also

- {doc}`../configuration/lab/project-scope`: declaring the labs and hosts a
  project targets.
- {doc}`global-options`: `-I`, `-E` and the other root options.
- {doc}`selecting-a-lab`: choosing and combining labs.
