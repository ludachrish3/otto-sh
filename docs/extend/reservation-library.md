# Using the reservation library in your own CLI

*How-to guide.*

otto's own reservation commands are in {doc}`../cli/reservation/index`, and the
backend contract in {doc}`reservation-backends`. The library itself —
`otto.reservations` — has no dependency on Typer, rich, or any other part of
otto's CLI, so a completely separate tool (a deploy script, a CI gate, your
own CLI) can run the exact same check without going through `otto` at all.
The example CLI below does it the way otto's own commands do, in five steps:

1. **Parse** the flags. `--holder` and `-R` / `--skip-reservation-check` are
   otto's own spellings; reuse them so your tool reads like otto.
2. **Construct** the gate with
   [`gate_from_settings`](../api/reservations.rst). Under `-R` it neither
   prepares nor builds a backend, so a scheduler that hangs in its constructor
   cannot block the break-glass; its identity and backend rules are documented with
   `gate_from_settings` and `build_backend` there.
3. **Call** one library entry point: `gate.evaluate(lab=lab)` to gate a run, or
   `gate.report(lab)` for a status report. Passing the `Lab` explicitly needs
   no otto context.
4. **Render** the result yourself. `evaluate()` returns a
   `ReservationGateResult` whose `warning` is plain text, and the report is
   plain data; the library never touches your terminal, so styling is your
   call.
5. **Translate** errors in one place. `MissingReservationError` and
   `ReservationBackendError` (the same two exceptions from
   [Fail-closed behavior](../cli/reservation/index.md#fail-closed-behavior))
   become exit 1 and a message in a single function, so no command
   re-derives them.

Steps 2 and 5 are the two pieces worth copying verbatim:

```{literalinclude} ../../src/otto/examples/reservations_cli.py
:language: python
:pyobject: _gate
```

```{literalinclude} ../../src/otto/examples/reservations_cli.py
:language: python
:pyobject: translate
```

| Exception                 | Raised by                                                      | Means                                                                       |
|---------------------------|-----------------------------------------------------------------|------------------------------------------------------------------------------|
| `MissingReservationError` | `evaluate()` / `check_hosts()` / `check_reservations()`                       | The identity doesn't hold every required resource. Also raised by `MissingReservationError.from_report(report)`, as `check_report()` does. |
| `ReservationBackendError` | `gate_from_settings()` (construction) or `evaluate()` / `report()` (query time) | The backend itself couldn't answer — network, credentials, malformed data. |

A complete, runnable example ships as
[`otto.examples.reservations_cli`](../api/examples.rst)
(`src/otto/examples/reservations_cli.py`) — copy it as a starting point. Its
`check_report()` is steps 3-4, kept separate from the Typer command so it is
directly testable against a gate around the
[`ExampleReservationBackend`](../api/examples.rst) sample, with no real
scheduler or CLI invocation:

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

Run the full example as a standalone CLI — with no `--backend` flag it falls
back to the Null backend, so this needs no scheduler either:

```bash
python -m otto.examples.reservations_cli --resource rack1 gate
python -m otto.examples.reservations_cli --resource rack1 check
```

The example's `--backend` takes only backends that need no configuration
(`none`, `example`); a backend such as `json` needs its settings table, which
the example does not pass.

`open_context` applies this same gate for you; see
{doc}`python-library`.

If you're also writing a custom backend for your tool (rather than reusing
`json` or `none`), see [Verify your backend](reservation-backends.md#verify-your-backend) —
`otto.testing.assert_reservation_backend_conforms` checks the same contract
whether the backend ends up wired into `otto`, your own CLI, or both.
