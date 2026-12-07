# Using the reservation library in your own CLI

*How-to guide.*

Run otto's reservation check from a tool of your own, such as a deploy
script or an in-house CLI, without going through `otto`. For otto's own
reservation commands, see {doc}`../cli/reservation/index`.

The `otto.reservations` package has no dependency on Typer, rich or any
other part of otto's CLI, so any Python program can ask "does this user hold
everything this lab needs?" with the same answer `otto` would give. This
guide builds a small CLI that does it, in five steps.

## Before you start

You need a project whose `.otto/settings.toml` selects a reservation
backend: the built-in `json` backend ({doc}`../cli/reservation/json-backend`)
or one you wrote ({doc}`reservation-backends`). Without one, the check uses
the `none` backend, which requires nothing and always passes.

## 1. Parse the flags

Reuse otto's own spellings so your tool reads like otto:

- `--holder USER` checks reservations as another user instead of the login
  name.
- `-R` / `--skip-reservation-check` skips the check, the break-glass for a
  scheduler outage.

## 2. Construct the gate

Build a {class}`~otto.reservations.ReservationGate` with
[`gate_from_settings`](../api/reservations.rst), passing the project's
`[reservations]` table, the project root and the two flags as keywords. It
resolves the identity before it builds the backend for it, and under `-R` it
neither prepares nor builds a backend, so a scheduler that hangs in its
constructor cannot block the break-glass. Its identity and backend rules are
documented with `gate_from_settings` and `build_backend` in the API
reference.

The shipped example builds its gate like this:

```{literalinclude} ../../src/otto/examples/reservations_cli.py
:language: python
:pyobject: _gate
```

A real tool passes the project's whole `[reservations]` table instead of the
example's one-key dictionary, so a backend's `[reservations.<name>]`
sub-table reaches it.

## 3. Call one library entry point

- `gate.evaluate(lab=lab)` gates a run: it returns a
  `ReservationGateResult` when the user holds everything, and raises
  `MissingReservationError` when they do not.
- `gate.report(lab)` returns a `ReservationReport` for a status display: one
  row per required resource, with whether it is held.

Pass the `Lab` explicitly; an explicit lab needs no otto context. Both
methods also take `host_ids=` to narrow the check to the hosts a run uses.

## 4. Render the result

The library never touches your terminal, so styling is your choice.
`evaluate()` returns a `ReservationGateResult` whose `warning` is plain text
(for example, a booking about to expire), and the report is plain data.

## 5. Translate errors in one place

Two exceptions cover every refusal:

| Exception | Raised by | Means |
| --------- | --------- | ----- |
| `MissingReservationError` | `evaluate()`, `check_hosts()`, `check_reservations()`, and `MissingReservationError.from_report(report)` (as the example's `check_report()` does) | The identity does not hold every required resource. |
| `ReservationBackendError` | `gate_from_settings()` (construction) or `evaluate()` and `report()` (query time) | The backend could not answer: network, credentials, malformed data. |

These are the two exceptions described in
[Fail-closed behavior](../cli/reservation/index.md#fail-closed-behavior).
Turn both into an exit status and a message in a single function, so no
command works them out again:

```{literalinclude} ../../src/otto/examples/reservations_cli.py
:language: python
:pyobject: translate
```

## Try the complete example

A complete, runnable example ships as
[`otto.examples.reservations_cli`](../api/examples.rst)
(`src/otto/examples/reservations_cli.py`); copy it as a starting point. Its
`check_report()` is steps 3 and 4, kept separate from the Typer command so
you can test it against a gate around the
[`ExampleReservationBackend`](../api/examples.rst) sample, with no real
scheduler and no CLI invocation:

```{doctest}
>>> from otto.lab import Lab
>>> from otto.examples.reservations import ExampleReservationBackend
>>> from otto.examples.reservations_cli import check_report, translate
>>> from otto.reservations import ReservationGate, resolve_username
>>> demo = Lab(name="demo", resources={"lab-a"})
>>> def gate_for(user):
...     backend = ExampleReservationBackend(username=user)
...     return ReservationGate(backend=backend, identity=resolve_username(user))
>>> translate(lambda: check_report(gate_for("alice"), lab=demo))
lab-a  lab demo  held
OK
0
>>> translate(lambda: check_report(gate_for("carol"), lab=demo))
lab-a  lab demo  missing
User 'carol' does not hold all resources required by lab 'demo'. Missing:
  lab-a  lab demo  (held by: alice)
1
```

Run it as a standalone CLI. With no `--backend` it uses the `none` backend,
so it needs no scheduler; `n/a` in the report means that backend requires
nothing:

```console
$ python -m otto.examples.reservations_cli --resource rack1 gate
OK
$ python -m otto.examples.reservations_cli --resource rack1 check
rack1  lab example  n/a
OK
```

The example's `--backend` takes a registered backend name, and passes no
settings table. So out of the box only `none` works: the `example` backend
is not registered unless an init module registers it, and `json` needs its
`[reservations.json]` table. Any other name fails through `translate` with
the backend-unavailable message and exit status 1.

## Related

- `open_context` applies this same gate for you when you drive otto from
  Python; see {doc}`python-library`.
- To write a backend for your own scheduler rather than reuse `json` or
  `none`, see {doc}`reservation-backends`. Its
  [Verify your backend](reservation-backends.md#verify-your-backend) section
  shows `otto.testing.assert_reservation_backend_conforms`, which checks the
  same contract whether the backend ends up wired into `otto`, your own CLI,
  or both.
