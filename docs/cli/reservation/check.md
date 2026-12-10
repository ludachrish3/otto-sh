# otto reservation check

*Reference.*

Find out, before anything touches hardware, whether you hold what the lab
requires. To bypass the check when the scheduler is wrong or down, see
{doc}`skipping`.

## Synopsis

```text
Usage: otto reservation check [OPTIONS]

Check the reservations the selected lab requires, and report.
```

```text
otto --lab LAB [--holder USERNAME] reservation check
```

Run it as a pre-flight before a long `otto test` run: you find out in a second
instead of twenty minutes in. `check` is the one reservation subcommand that
needs a lab, chosen with `--lab` or `OTTO_LAB`, because the lab defines what is
required. It reads lab *data* only and contacts no host.

`check` runs the same gate every hardware-touching command runs in its
preamble. See {doc}`index` for what that gate covers and {doc}`skipping` for
the break-glass override.

## Options

`check` takes only `-h` / `--help`. These top-level options shape it:

| Option | Type | Default | Description |
| ------ | ---- | ------- | ----------- |
| `--lab` | lab name | `OTTO_LAB` | The lab whose requirements are checked. Required. |
| `--holder` | `USERNAME` | your login name | Check as this user instead. See {doc}`identity`. |

`-R` has no effect on `check`: its job is to run the check.

## Examples

A lab whose one resource someone else holds, with the
{doc}`json backend <json-backend>`:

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

The same lab once the booking is yours, with a few minutes left on it. The
expiry warning ({doc}`windows`) comes after the table and before the verdict:

```console
$ otto --lab example_lab reservation check
 reservations required by lab example_lab for
           chris (1 host(s) in play)
╭────────────────┬───────┬─────────────┬──────╮
│ resource       │ level │ owner       │ held │
├────────────────┼───────┼─────────────┼──────┤
│ example-device │ lab   │ example_lab │ yes  │
╰────────────────┴───────┴─────────────┴──────╯
WARN     ⚠  Reservation for 'example-device' expires in 3 minute(s) (at 04:47).
OK — all required resources are reserved.
```

A resource nobody holds reads `(held by: nobody)`.

## What it prints

First the requirement, as a table with one row per (resource, origin) pair:

| Column | What it holds |
|--------|---------------|
| `resource` | The identifier, exactly as declared.  Opaque to otto. |
| `level` | `lab`, `element` or `host` — the level that required it. |
| `owner` | The lab name, the element slug, such as `chassis`, or the host id. |
| `held` | `yes` or `no` for the effective user.  `n/a` under `backend = "none"`, which is never queried. |

Rows are sorted by resource, then level, then owner, so the same lab always
prints in the same order.  Level sorts widest-first — `lab`, then `element`,
then `host` — not alphabetically, so one identifier declared at two levels
reads top-down from the coarsest thing that required it.  Each such declaration
gets its own row: the table explains *why* something is required, not just
*that* it is.  The title names the lab, the identity being checked, and how
many hosts are in play; that count is the fleet of interest ({doc}`index`), not
the whole lab when a project narrows it.  It never counts the built-in `local`
host, on the whole-lab fallback or under any `[project]` declaration.  A lab
declaring its own `local` entry is counted like any other host.

Then the verdict — `OK — all required resources are reserved.`, or the same
error a gated command would fail with, one line per missing identifier and
origin.  For the three-level `rig` on {doc}`index`, checked as a user who
holds everything but the second slot:

```text
reservations required by lab rig for chris (3 host(s)
                       in play)
╭──────────────────┬─────────┬────────────────┬──────╮
│ resource         │ level   │ owner          │ held │
├──────────────────┼─────────┼────────────────┼──────┤
│ chassis-1        │ element │ chassis        │ yes  │
│ chassis-1-slot-1 │ host    │ chassis-slot-1 │ yes  │
│ chassis-1-slot-2 │ host    │ chassis-slot-2 │ no   │
│ rig-pdu          │ lab     │ rig            │ yes  │
╰──────────────────┴─────────┴────────────────┴──────╯
User 'chris' does not hold all resources required by lab 'rig'. Missing:
  chassis-1-slot-2  host chassis-slot-2  (held by: dana until 16:00)
```

Each `held by:` clause names the current holders and, for any booking that has
an end, when it frees up — so you can tell whether it is worth waiting.
Multiple holders join with `, `, and a holder whose booking is open-ended
contributes a bare name with no `until`. Naming holders at all is an
[optional backend capability](../../extend/reservation-backends.md#the-optional-holders-capability):
a scheduler that can only answer per-user queries yields
`(held by: unknown — this backend cannot report other users)` instead, and
nothing else about the check changes.

A lab that requires nothing of the hosts in play prints one line instead of an
empty box — `(this lab requires no reservation for the hosts in play)` — and
the backend is never queried, so a scheduler that is up but unhappy cannot turn
an empty requirement into a failure.  The backend is still *constructed* first,
though, so a constructor that raises fails the command as usual (see
{doc}`index`'s fail-closed section).

## Exit codes

| Code | Meaning |
| ---- | ------- |
| `0` | Every required resource is held, or the lab requires nothing of the hosts in play. Under `backend = "none"`, or with no `[reservations]` table, every row reads `n/a` and the check passes. |
| `1` | A required resource is not held, the backend could not be built or could not answer, or the lab could not be loaded. |
| `2` | A usage error, such as an unknown option. |

A backend error while answering prints one line and no table:

```console
$ otto --lab example_lab reservation check
Error: Invalid reservation file /…/.otto/reservations.json: reservations.0.resources: Field required [type=missing]; reservations.0.resource: Extra inputs are not permitted [type=extra_forbidden]
```

## See also

- {doc}`index`, for the gate and the three reservable levels.
- {doc}`whoami`, to confirm the identity and backend first.
- {doc}`identity`, to check as someone else.
- {doc}`skipping`, to bypass the gate for one run.
