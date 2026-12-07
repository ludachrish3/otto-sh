# Skipping and disabling the check

*Reference.*

Bypass the reservation check for one run with `-R`, or turn it off for a whole
project. To run the check on its own, see {doc}`check`.

## Synopsis

```text
otto -R <command> ...
otto --skip-reservation-check <command> ...
```

| Option | Type | Default | Description |
| ------ | ---- | ------- | ----------- |
| `--skip-reservation-check`, `-R` | flag | off | Bypass the reservation check entirely. Intended only for emergencies. A top-level option, so it goes before the command. |

## Examples

```console
$ otto -R run some_instruction
$ otto --skip-reservation-check test TestSmoke
```

`-R` bypasses the check and says so, twice: once as a log line that records
who skipped what, so a later review of the logs can find the runs that
skipped, and once in bold red on the console. Here with `-n`, so nothing is
contacted:

```console
$ otto -n -R --lab example_lab tunnel list
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will be contacted.
WARN     Reservation check skipped for user 'chris' on lab 'example_lab'. Required: ['example-device']
⚠  Reservation check SKIPPED for user 'chris' on lab 'example_lab'. Required resources: ['example-device']
dry run — no device was contacted, so no host was scanned; otto cannot say which tunnels are live, which are degraded, or which hosts are unreachable
```

The warning names the resources the run would have required. It prints
whatever the backend, `none` included, because `-R` skips the check before
any backend is consulted.

## When to use it

`-R` exists for two realistic situations:

1. **Reservation-system outage.** The scheduler is down and you need to keep
   working. With `-R` otto does not even build the backend, so a scheduler
   that hangs cannot block you.
2. **Data mistakes.** Your name is spelled wrong in the booking tool, or the
   entry got dropped, and you cannot wait for it to be fixed.

It is *not* a normal path. If your team runs with `-R` routinely, the check is
miscalibrated: fix the data instead.

`-R` does not change `otto reservation check` or `whoami`, which always run
the check or build the backend, since that is their job.

## Which error messages mention `-R`

Only one kind does: a gated command that cannot build the backend, such as
an unregistered backend name, an unreachable scheduler or bad credentials. It
ends with:

```text
Pass --skip-reservation-check / -R to proceed without the check.
```

Every other failure stops without the hint:

- a resource you do not hold, where the message lists what is missing and
  who holds it;
- an error raised while the backend answers, such as a JSON reservation file
  that is missing, malformed or invalid (see {doc}`json-backend`).

## Turning the check off for a project

A team with no scheduler yet, or one that runs only isolated sandbox labs, can
turn the check off:

```toml
[reservations]
backend = "none"
```

A project with no `[reservations]` table behaves the same way: `whoami`
reports the backend as `none`. When the table is present, `backend` is
required. The `none` backend is never queried. A gated command runs with no
line, warning or error, and `otto reservation check` lists the required
resources with `n/a` in the `held` column and passes.

There is one `[reservations]` table per project, so the backend cannot vary by
lab.

## See also

- {doc}`index`, for what the gate checks and its fail-closed behavior.
- {doc}`check`, to run the check by hand.
- {doc}`identity`, when the booking is in someone else's name.
