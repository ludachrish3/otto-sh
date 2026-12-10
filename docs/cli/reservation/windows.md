# Reservation times

*Reference.*

How otto uses the start and end of each reservation: the expiry warning, and
what tab completion does with them. To write a backend that returns these
times, see {doc}`../../extend/reservation-backends`.

Every reservation otto reads carries the times of the booking that holds it.
There is no opt-in and no capability to check: a backend returns
[`Reservation`](../../api/reservations.rst) records, and each one has a
`start` and an `end`.

```python
Reservation(user="alice", resource="rack3-psu", start=..., end=...)
```

That is what lets otto tell you a booking is about to lapse (below) and lets
tab-completion notice when one begins or ends. Backends whose scheduler
records no times report `None`.

## Where the rules live

For backend implementers, the timing contract is in
[Contract rules for implementers](../../extend/reservation-backends.md#contract-rules-for-implementers)
and [The query window](../../extend/reservation-backends.md#the-query-window).

Two consequences are worth knowing as a user, whichever backend your team
runs. A booking your scheduler cannot put an end on is reported as
open-ended, so nothing below ever warns about it or treats it as stale. And a
backend whose format records only an expiry, such as the built-in JSON one,
reports no start at all, which costs you nothing here.

## The expiry warning

Because every backend reports `end`, otto can warn, once per booking per run,
when a reservation the current command needs is about to run out. It is a
`WARN` log line; here from `otto reservation check`:

```console
$ otto --lab example_lab reservation check
...
WARN     ⚠  Reservation for 'example-device' expires in 3 minute(s) (at 04:47).
OK — all required resources are reserved.
```

The clock time is in your local time zone, whatever zone the backend answered
in.

The rules:

- The window is **5 minutes**, and it is not configurable.
- Only resources **this run requires** are mentioned, not every rack you
  hold.
- A booking with `end is None` never warns. One whose `end` has already passed
  does, as `expires in 0 minute(s)`, if the backend still returns it. The JSON
  backend drops expired entries, so with it that booking reads as not held
  instead.
- It is a warning, never a refusal. An expiring reservation is still a valid
  one, and the command proceeds.
- In a gated command it comes after the check passes, so a refusal is never
  followed by it. `otto reservation check` prints it after the table and
  before the verdict.
- `-R` / `--skip-reservation-check` suppresses it wherever it suppresses the
  gate itself. It does **not** suppress it in `otto reservation check`
  ({doc}`check`).

## What tab-completion does with them

Remote-path tab completion
([Remote path completion](../shell-completion.md#remote-path-completion)) caches its reservation answer for
up to two minutes, and a booking edge cuts that short. Cross the start or end
of one of your bookings and the very next TAB re-asks the backend instead of
trusting a cached answer that a boundary just made wrong. A `None` bound
contributes no edge, so an open-ended booking simply runs the full two
minutes.

```{important}
This cache is read by tab completion and by nothing else. Every real command
invocation checks reservations live, straight against the backend.
```

## What the conformance helper checks

[`assert_reservation_backend_conforms`](../../extend/reservation-backends.md#verify-your-backend)
enforces those contract rules for every backend, not just the ones that opt
in, including two checks of the window predicate. For what those checks can
and cannot see, read
[How the window predicate is checked](../../extend/reservation-backends.md#how-the-window-predicate-is-checked).

## See also

- {doc}`check`, which shows the warning beside the table.
- {doc}`json-backend`, whose `expires` field supplies `end`.
- {doc}`../../extend/reservation-backends`, for the full contract.
