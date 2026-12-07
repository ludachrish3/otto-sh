# otto reservation

*Reference.*

The gate that stops a command touching lab hardware booked by someone else,
and the two commands that show what it sees. otto only reads who holds what
from your team's own scheduler; to connect one, see
{doc}`../../extend/reservation-backends`.

Two people running against the same rack at once spoil both runs. So every
command that contacts lab hardware first asks the configured backend whether
you hold the resources the lab declares, and refuses to start if you do not.
otto never creates, edits or releases a reservation: the scheduler stays
authoritative. The rules and walkthroughs are under `otto reservation` in
{doc}`../topics`.

```{note}
Wiring up reservations is a one-time, team-level decision. See the
{ref}`team-setup-checklist` for the full onboarding map.
```

See {doc}`../../architecture/subsystems/reservations` for what makes
`reservation` unique among the first-party commands: lab-free identity,
`check` as the preamble's gate run on its own, and the break-glass design.

```{raw} html
:file: ../../_static/generated/termynal/help-reservation.html
```

## Synopsis

```text
Usage: otto reservation [OPTIONS] COMMAND [ARGS]...

Inspect and verify lab reservations.
```

```text
otto [--holder USERNAME] reservation whoami
otto --lab LAB [--holder USERNAME] reservation check
```

## Subcommands

| Subcommand | Description |
| ---------- | ----------- |
| {doc}`whoami` | Show the resolved reservation identity and backend (no lab required). |
| {doc}`check` | Check the reservations the selected lab requires, and report. |

## Options

`otto reservation` and its subcommands take only `-h` / `--help`. The options
that steer the gate belong to the top-level `otto` command, so they go before
the subcommand and apply to every gated command too:

| Option | Type | Default | Description |
| ------ | ---- | ------- | ----------- |
| `--holder` | `USERNAME` | your login name | Check reservations as `USERNAME` instead of the current user. See {doc}`identity`. |
| `--skip-reservation-check`, `-R` | flag | off | Bypass the reservation check entirely, with a warning. Intended only for emergencies. See {doc}`skipping`. |
| `--lab` | lab name | `OTTO_LAB` | The lab whose requirements `check` reads. `whoami` needs none. |

## Examples

Confirm who otto checks as, and against which backend:

```console
$ otto reservation whoami
username: chris
source:   $USER
backend:  none
lab:      <none>
```

Check a lab before a long run. Here the project uses the
{doc}`json backend <json-backend>` and someone else holds the lab's one
resource, so the command exits 1:

```console
$ otto --lab example_lab reservation check
 reservations required by lab example_lab for
           chris (1 host(s) in play)
╭────────────────┬───────┬─────────────┬──────╮
│ resource       │ level │ owner       │ held │
├────────────────┼───────┼─────────────┼──────┤
│ example-device │ lab   │ example_lab │ no   │
╰────────────────┴───────┴─────────────┴──────╯
User 'chris' does not hold all resources required by lab 'example_lab'. Missing:
  example-device  lab example_lab  (held by: alice until 16:00)
```

Check as the person whose booking you are borrowing:

```console
$ otto --lab example_lab --holder alice reservation check
```

## What gets checked, and where

The gate runs at the top of every live-lab subcommand:

| Command                    | Gated? | Notes                                              |
|----------------------------|--------|----------------------------------------------------|
| `otto run ...`             | yes    |                                                    |
| `otto test ...`            | yes    |                                                    |
| `otto host ...`            | yes    |                                                    |
| `otto link ...`            | yes    |                                                    |
| `otto tunnel ...`          | yes    |                                                    |
| `otto docker ...`          | yes    | Every command that contacts a docker host.         |
| `otto cov get`, `cov clean`| yes    | They read and reset counters on lab hosts.         |
| `otto monitor ...`         | yes    | Only in live collection mode; file replay is free. |
| `otto cov report ...`      | no     | Offline; never touches hardware.                   |
| `otto reservation ...`     | no     | The whoami/check helpers only *report* on state.   |

The commands that contact no host are exempt, and only those: `otto docker
use-cases` (it lists configuration), `otto cov report`, `check-stamp` and the
`kmodcov` and `embedded-gcov` groups (they work on local files).  The dry-run
flag `-n` is gated like the real command, before it prints its plan: a dry run
of a gated `docker` or `cov` command is refused without the reservation too.
The groups that only read configuration or local files (`init`, `env`, `cache`,
`inventory` and `schema`) never contact a lab host and are not gated.

### Three reservable levels

A lab file declares reservation identifiers at three levels.  Every level is
optional, they combine freely, and the identifiers themselves are opaque
strings the backend matches byte-for-byte:

| Level | Where it is declared | What it stands for |
|-------|----------------------|--------------------|
| lab | `resources` in the lab's [`labs` table](../../configuration/lab/files-and-membership.md#the-labs-table) entry | Infrastructure the lab shares as a whole — a switch, a PDU, a bed. |
| element | `resources` on an [`elements`](../../configuration/lab/elements.md#elements) entry | The element reserved as one unit — a chassis. |
| host | `resources` on a [host entry](../../configuration/lab/host-fields.md#common-optional) | The slot. |

A lab whose every element carries a resource leaves nothing unguarded — every
reservable host in play then requires something (container hosts declare none,
ever, and the built-in `local` host is never in play at all) — but it is not
the same as a whole-lab
lock: distinct per-element identifiers can be held by different people at the
same time, which is usually the point.  A single lab-level identifier is what
*asks* the scheduler for one holder.  Otto enforces no exclusivity of its own:
it asks your backend who holds a resource, accepts a list, and will report
`held by: dana until 16:00, sam` without complaint — one entry per holder,
with the release time where the booking has one.  A chassis shared slot by slot needs
only host-level entries.  This `rig` has all three kinds of thing, so it
declares at all three levels:

<!-- template: reservation-rig -->
```jsonnet
// The chassis's slot n: 10.0.0.(10+n), reserved as chassis-1-slot-<n>.
local slot(n) = {
  ip: '10.0.0.' + (10 + n), board: 'slot', slot: n,
  resources: ['chassis-1-slot-' + n], creds: [{ login: 'admin', password: '…' }],
};

{
  labs: { rig: { resources: ['rig-pdu'] } },
  elements: [
    { name: 'chassis', id: 1, labs: ['rig'], resources: ['chassis-1'],
      hosts: [slot(1), slot(2)] },
    { name: 'gw', labs: ['rig'],
      hosts: [{ ip: '10.0.0.1', creds: [{ login: 'admin', password: '…' }] }] },
  ],
}
```

The two slots differ only by number, so the lab file is a Jsonnet template,
`lab_data/lab.jsonnet`, and `slot(n)` writes each slot's host entry
({ref}`When hosts share a shape <lab-config-shared-shape>`).

Taking the whole rig means holding `rig-pdu`; taking the chassis out of
service means holding `chassis-1`; one engineer per slot means one identifier
per host entry.  The same identifier may appear at more than one level, or on
two hosts that share a single physical lock — the required set is a set, so
that costs nothing.

(`board` and `slot` are what give the two chassis hosts distinct ids,
`chassis-slot-1` and `chassis-slot-2` — the element's `id` (`1`) is data and
never enters either; see {ref}`host-identity`.  A resource identifier is
unrelated to a host id — otto never derives one from the other.)

### The fleet the gate reserves for

The required set is computed over the
{ref}`hosts in play <project-scope-in-play>`.  The lab level always counts;
each host in play adds its element's identifiers and its own.

The built-in `local` host is never among them, so no reservation stands
between you and `otto host local <verb>`.  A lab that declares its *own*
`local` host entry is a different thing — otto injects no built-in host in
that case, and that entry's `resources` are enforced like any other's.

For a combined `--lab a+b` the lab level contributes the union of the
components' declared sets, and every lab-level row is attributed to the merged
name `a+b` rather than to the component that declared the identifier.

Naming a host explicitly — as the target or as the `--hop` — adds it to that
set, the built-in `local` host still excepted.  A `--hop` needs only lab
membership, not scope ({doc}`../host/index`), so a hop outside the fleet has
its OWN element- and host-level identifiers checked before the command runs —
including a jump box you only reach a fleet host through.

Otto then asks the configured backend which of those identifiers the effective
user holds.  Anything missing raises an error that names each missing
identifier, the level and owner that required it, and who holds it today — and
the command does not run.

`--hosts` on `otto monitor` / `otto tunnel` narrows that verb's walk inside a
run the gate has already admitted; it does not narrow the gate.  To reserve
fewer slots, narrow `[project] host_patterns` in the project that runs them, or
switch off for one run a project whose hosts you do not need (`-E`,
{ref}`projects-excluded-hosts-leave-play`).

### Two labs over one element

One consequence is worth planning for: two labs that share an element contend
with each other only if something they both hold locks that element.  The
`otto init` doctor warns about a pair that shares an element when **both**
labs reserve at least one resource, their lab-level sets have nothing in
common, **and** the shared element is unprotected — it declares no `resources`
of its own and not every one of its host entries does either.  Protect it at
either lower level and the pair is fine: reserving one lab now contends with
the other through that identifier.  The other two remedies the warning offers
are a shared lab identifier, or making one lab a sub-lab of the other.  A lab
that declares `resources: []` reserves nothing at all, so it is never half of
such a pair — there is no reservation for the shared element to protect.

## Writing your own backend

The `json` backend is a file; a team with a scheduler — Jira, a booking
service, a database — writes a backend that reads it: two read-only
methods, registered from an `init` module, selected by name in
`[reservations]`. {doc}`../../extend/reservation-backends` has the
contract, the conformance helper that proves a backend against it, and the
optional holder-lookup and username-completion capabilities. The bed case study
walks through one ({doc}`../../developing/bed-case-study/reservations`).

Already have a backend written against otto 0.10? The contract changed in
0.11.0 — three methods became two, and every backend now reports times. There
is no shim: see
[Migrating from 0.10](../../extend/reservation-backends.md#migrating-from-010)
for the mapping and the checklist.

## Fail-closed behavior

If otto cannot build the backend (an unregistered name, a scheduler that is
unreachable, bad credentials), a gated command exits 1 before it runs, and
the message names `-R`:

```text
Reservation backend unavailable: reservation backend 'jira' (not registered; configured in /…/.otto/settings.toml): lookup failed: Unknown reservation backend 'jira'. Registered: none, json. Custom entries can be added via otto.reservations.register_reservation_backend().
Pass --skip-reservation-check / -R to proceed without the check.
```

`otto reservation whoami` and `check` print the same first line without the
hint, since checking is their whole job.

Passing `-R` / `--skip-reservation-check` goes further: otto does **not
construct the backend at all**, so a scheduler that fails, or even hangs, in
its constructor can never block lab access. The two `otto reservation`
subcommands still build the backend when you run them.

Every other failure exits 1 without the `-R` hint. That covers a resource
you do not hold, and also an error the backend raises while it answers, such
as a JSON file that cannot be read.

## Exit codes

| Code | Meaning |
| ---- | ------- |
| `0` | `whoami` printed the identity; `check` found every required resource held, or nothing required. |
| `1` | A required resource is not held, or the backend could not be built or could not answer. A gated command refused by the gate also exits 1. |
| `2` | A usage error, such as an unknown option. |

## Troubleshooting

`User '<name>' does not hold all resources required by lab ...`
: Expected when the check is working. One line follows per missing
  identifier, with the level and owner that required it: read it as "reserve
  *this* thing" rather than "reserve the lab". Reserve the listed resources in
  your scheduler, pass `--holder` if the booking is in someone else's name, or,
  if you are certain the data is wrong, use `-R` for one command.

`... lookup failed: Unknown reservation backend '...'`
: `[reservations] backend` names a backend that was never registered. The
  message lists the registered names and the settings file the table came
  from. Check the name, and confirm that the `init` module that calls
  `register_reservation_backend(...)` is listed in `init = [...]`.

`Failed to read reservation file ...`
: The JSON backend cannot open the file. Check `path` in
  `[reservations.json]`, the file's permissions, and that a relative path is
  right relative to the project root.

`Invalid reservation file ...: version: Input should be 1`
: The JSON file's `version` is something other than `1`, the only version
  otto reads. See {doc}`json-backend`.

Check passes locally but fails in CI
: CI runs under a different user name, often a service account. Either
  reserve resources under that account, or pass `--holder SERVICE_USER` in
  the CI invocation so otto asks the scheduler about the right person.

## See also

- {doc}`identity`, for who otto checks as.
- {doc}`skipping`, for `-R` and turning the check off.
- {doc}`json-backend`, the built-in file backend.
- {doc}`windows`, for the expiry warning.
- {doc}`../../extend/reservation-backends`, to connect your own scheduler.

```{toctree}
:caption: Subcommands
:hidden:

whoami
check
```
