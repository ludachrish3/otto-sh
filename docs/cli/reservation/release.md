# otto reservation release

*Reference.*

Give back the lab reservations you hold — all of them in one step, a few
named resources, or everything a lab requires. To see what you hold first, run
{doc}`check`.

```bash
otto reservation release --all                    # everything you hold, in any lab
otto reservation release --resource chassis-1-slot-2   # one identifier (repeatable)
otto --lab rig reservation release                # what lab rig requires
```

Give exactly one of the three forms:

| Form | Releases |
|------|----------|
| `--all` | Every reservation you hold right now, whatever lab it belongs to. |
| `--resource ID` / `-r ID` | Exactly these identifiers. Repeat the option for more than one. |
| neither, with `--lab LAB` | The resources the lab requires for the hosts in play — the rows {doc}`check` lists. |

`--all` and `--resource` together are refused, and so is a bare
`otto reservation release` with no lab selected: otto never guesses what you
meant to give back.

## Whose reservations

Only your own. The identity is the one {doc}`whoami` prints — your login name,
or `--holder NAME` when you pass it ({doc}`identity`). Another user's booking
is never touched, even on a resource you name: otto reports it as
`not held by <you>`.

## What it prints

One line per resource released, one line per named resource you did not hold,
then a total:

```console
$ otto reservation release --resource rig-pdu --resource chassis-1
released chassis-1 (held by alice)
not held by alice: rig-pdu
Released 1 reservation(s) for alice.
```

Releasing what is already free changes nothing and still exits 0, so running
the command twice is harmless.

## Which backends can release

Releasing changes your scheduler, which only some backends can do. It is an
optional backend capability:

| Backend | Release |
|---------|---------|
| `json` | Yes: it rewrites the reservation file without your released bookings ({doc}`json-backend`). |
| `none` | Yes, trivially: it holds nothing, so nothing is released. |
| your team's own | Only if its author implemented `release` ({doc}`../../extend/reservation-backends`). |

A backend that cannot release says so and changes nothing:

```text
the 'my-team-jira' reservation backend cannot release reservations: it does not
implement SupportsRelease. Release them in the scheduler itself.
```

`release` contacts no lab host and is not gated by the reservation check.
Under `-R` the backend is still built, because releasing needs it. With `-n`
otto prints what would run and releases nothing.
