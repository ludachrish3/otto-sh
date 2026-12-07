# Reservation backends

*Reference.*

Write a reservation backend that reads who holds which lab, element or host
from your team's scheduler, then register it and prove it with the
conformance helper. To keep reservations in a JSON file with the built-in
backend, see {doc}`../cli/reservation/json-backend`.

Before otto runs against a lab, it can check that you hold every resource
the run needs ({doc}`../cli/reservation/index`). It reads reservation state
through a **reservation backend**: a small read-only class that answers "who
holds this resource right now, and until when?" against whatever scheduler
your team already uses. The `json` backend ships with otto; anything else is
a class you register from your own project.

## When you need one

Write a backend when your team already tracks lab bookings somewhere: Jira,
a booking web app, a database, a shared calendar. otto then reads the same
bookings everyone else sees, and the scheduler stays the only place anyone
books or releases hardware. otto never writes to it.

## The interface

A backend implements two read-only methods. The recommended way is to
subclass [`ReservationBackendBase`](../api/reservations.rst) and implement
its two abstract methods:

```python
def fetch_reservations(
    self, username: str, *, start: datetime | None = None, end: datetime | None = None
) -> list[Reservation]: ...

def backend_name(self) -> str: ...
```

`fetch_reservations(username, *, start=None, end=None)`
: Return *username*'s bookings that overlap the window `[start, end]`, as
  [`Reservation`](../api/reservations.rst) rows: one row per
  `(user, resource)` window. `start` and `end` are keyword-only, and both
  default to **this instant**, so the unbounded call asks "what does this
  user hold right now?". The rules the rows must obey are in
  [The query window](#the-query-window) and
  [Contract rules for implementers](#contract-rules-for-implementers).

`backend_name()`
: A short, stable identifier for the backend, such as `"json"`. It is shown
  by `otto reservation whoami` and in skip warnings.

A `Reservation` has four fields: `user`, `resource`, `start` and `end`. The
two times are timezone-aware `datetime` values, or `None` for a bound the
scheduler does not know. {doc}`../cli/reservation/windows` describes what
otto does with the times once a backend reports them.

```{warning}
**`None` means opposite things on the two sides of this call.** Getting it
backwards is the one mistake here that fails *open*: otto admits a user
whose booking has already lapsed, and nothing downstream catches it, because
the gate does not filter by `end` again. The conformance helper checks both
directions, but only the dropping one is provable against any fixture; see
[How the window predicate is checked](#how-the-window-predicate-is-checked).

| `None` on… | means | so the unbounded call is |
|---|---|---|
| the **query** parameters `start` / `end` | **this instant**: substitute `now` for the missing bound | the **tightest** query there is: "what is active right now?" |
| a returned **`Reservation`**'s `start` / `end` | **unbounded**: held since before you know, or open-ended and never expiring | a row that matches every window |

Reading the query's `start=None` as "minus infinity" is the failure: you then
return every booking that ever existed, expired ones included.
```

## The query window

Substitute `now` for each missing *query* bound, then return a row **if and
only if**:

```python
(row.start is None or row.start <= end) and (row.end is None or row.end > start)
```

That is **overlap**, not containment: a booking that began before `start`
and ends after `end` is active during the window and must come back. The
strict `>` in the second clause is what drops rows that have already lapsed
at the instant asked about; dropping lapsed rows is this comparison, not a
separate pass. A `None` on a *row* satisfies its clause unconditionally,
which is what "unbounded" means.

The strict `>` differs from the inclusive `<=` in
[`Reservation.is_active`](../api/reservations.rst), which asks about a single
instant rather than a range. The two disagree about exactly one row: one
whose `end` is the very instant asked about. The query drops it;
`is_active` still holds it.

A backend whose rows carry both bounds writes the predicate out once:

```python
from datetime import datetime, timezone

from otto.reservations import Reservation


def fetch_reservations(
    self, username: str, *, start: datetime | None = None, end: datetime | None = None
) -> list[Reservation]:
    now = datetime.now(timezone.utc)
    window_start = start if start is not None else now
    window_end = end if end is not None else now
    return [
        Reservation(user=username, resource=b.resource, start=b.begins, end=b.ends)
        for b in self._bookings_for(username)
        if (b.begins is None or b.begins <= window_end)
        and (b.ends is None or b.ends > window_start)
    ]
```

The shipped JSON backend is the one-sided case of exactly this: its file
format records no start, so `b.begins` is always `None`, the first clause is
always true, and only `b.ends > window_start` can exclude an entry.

## Writing the class

### Example: bookings from a CSV export

This backend reads bookings exported from a scheduler as CSV, with ISO 8601
times and an empty cell for a bound the scheduler leaves open:

```text
user,resource,start,end
alice,rack3-psu,2026-12-07T08:00:00+00:00,2026-12-07T18:00:00+00:00
alice,bench-07,,
bob,rack4-psu,2026-12-07T09:00:00+00:00,
```

```python
# libs/bench_reservations.py
import csv
from datetime import datetime, timezone
from pathlib import Path

from typing_extensions import override

from otto.reservations import Reservation, ReservationBackendBase, ReservationBackendError


def _when(text: str) -> datetime | None:
    return datetime.fromisoformat(text) if text else None


class BookingSheetBackend(ReservationBackendBase):
    """Bookings from a CSV export: user, resource, start, end."""

    def __init__(
        self,
        *,
        url: str | None = None,
        project_root: Path | None = None,
        username: str | None = None,
        path: str,
    ) -> None:
        super().__init__(url=url, project_root=project_root, username=username)
        # This backend's own setting, anchored to the project root otto passes.
        self._path = (self.project_root or Path()) / path

    def _rows(self) -> list[Reservation]:
        try:
            with self._path.open(newline="") as f:
                return [
                    Reservation(
                        user=row["user"],
                        resource=row["resource"],
                        start=_when(row["start"]),
                        end=_when(row["end"]),
                    )
                    for row in csv.DictReader(f)
                ]
        except (OSError, KeyError, ValueError) as e:
            # Fail closed: an unreadable schedule is not an empty one.
            raise ReservationBackendError(f"{self._path}: cannot read bookings: {e}") from e

    @staticmethod
    def _overlaps(row: Reservation, start: datetime, end: datetime) -> bool:
        return (row.start is None or row.start <= end) and (row.end is None or row.end > start)

    @override
    def fetch_reservations(
        self, username: str, *, start: datetime | None = None, end: datetime | None = None
    ) -> list[Reservation]:
        now = datetime.now(timezone.utc)
        start = start if start is not None else now
        end = end if end is not None else now
        return [
            r for r in self._rows() if r.user == username and self._overlaps(r, start, end)
        ]

    def holders(self, resource: str) -> list[Reservation]:
        now = datetime.now(timezone.utc)
        return [r for r in self._rows() if r.resource == resource and self._overlaps(r, now, now)]

    @override
    def backend_name(self) -> str:
        return "booking-sheet"
```

Three things to notice:

- Every read failure, a malformed row included, raises
  `ReservationBackendError`. otto turns that into a fail-closed startup
  error; returning `[]` instead would tell otto the user holds nothing.
- An empty cell becomes `None`, never a made-up date.
- `holders` is optional ([below](#the-optional-holders-capability)); it makes
  otto's refusal messages name who holds a resource.

otto ships two more samples you can copy: the in-memory
[`otto.examples.reservations.ExampleReservationBackend`](../api/examples.rst)
(`src/otto/examples/reservations.py`), and the text-file backend of the bed
case study ({doc}`../developing/bed-case-study/reservations`).

### Why inherit the base class

The base class is the recommended starting point, not a requirement. Two
checks apply to your class, and they are not the same size:

- **At startup**, otto checks the
  [`ReservationBackend`](../api/reservations.rst) protocol, which any class
  with the two methods satisfies. The protocol leaves out the
  `reservations` member on purpose: `isinstance()` against a runtime-checkable
  protocol evaluates a non-method member, so declaring it there would make
  every type check query the scheduler.
- **The contract**, which [the conformance helper](#verify-your-backend)
  checks, also requires that `reservations` member, holding the invoking
  user's active rows.

So satisfying the protocol does **not** make a backend conforming. A class
with the two methods and no `reservations` starts cleanly, then fails at
gate time with "has no 'reservations' attribute", and the conformance helper
fails it too. Inheriting closes that gap. It gives you:

- a `TypeError` naming any method you forgot, the moment the class is
  instantiated;
- the cached `reservations` member every consumer reads;
- a constructor that already keeps `url`, `project_root` and `username`, the
  values your factory hands it from otto's environment
  ([below](#selecting-it-in-settings)).

Declare your own settings as further keyword parameters and forward the
otto-owned ones to `super().__init__`, as the example does. Decorate both
required methods with `@override`; see
[A note on `@override` in the samples](#a-note-on-override-in-the-samples).

## One query per run

`reservations` is a `cached_property` on the base: the resolved user's
bookings, active right now. It is queried **lazily, on first access, and
never again**, so one otto run makes one scheduler query and every consumer
reads the same list. It raises `ReservationBackendError` when no username
was resolved, which happens only for a backend built by hand without one.

Nothing fetches at construction time, and your backend should not either:

- The base constructor runs on the `super().__init__()` line, before your
  subclass has assigned its own state, so an eager fetch would read
  `self._path` or `self._session` before they exist.
- Merely *building* a backend must not contact the scheduler. otto builds one
  for commands that turn out to require no reservation at all, and those
  runs must survive a scheduler outage.

A backend that wants to fail fast may pre-seed the cache with
`self.reservations = self.fetch_reservations(self.username)` after
`super().__init__()`: assigning to a `cached_property`'s name seeds the
instance's `__dict__`. This is available but **not recommended**, for the two
reasons above.

The cached list is handed to every caller as the same object. `Reservation`
is frozen, so rows are safe; treat the list itself as read-only, because
changing it corrupts the cache for the rest of the run.

## The optional `holders` capability

`fetch_reservations` answers "what does user X hold?". The *inverted*
question, "who holds resource Y, and until when?", is the optional
[`SupportsResourceHolders`](../api/reservations.rst) capability:

```python
def holders(self, resource: str) -> list[Reservation]: ...
```

Implement it if your scheduler can answer it, by listing its schedule or by
a targeted lookup. otto uses it in one place: the refusal message, which
then names who holds the resource you were denied and when it frees up:

```text
  rack3-psu  host bench-07  (held by: alice until 15:30)
  rack4-psu  host bench-08  (held by: dana until 16:00, sam)
```

A scheduler that answers only per-user queries omits the method and is
**fully supported**: the gate, `otto reservation check`, remote-path
completion and the expiry warning all work unchanged. Only that one message
degrades, to `(held by: unknown — this backend cannot report other users)`.
otto checks for the capability before calling it and never infers absence
from an empty result: an empty list is a definite "nobody", so return one
only when nobody holds the resource.

`holders` is *not* cached. otto calls it once per missing resource, on a path
that is already refusing the run, so a backend that implements it by listing
its schedule scans once per missing resource in a refusal.

The shipped sample implements a multi-holder `holders`, a stable
`backend_name` and the optional `list_usernames` completion capability:

```{doctest}
>>> from otto.examples.reservations import ExampleReservationBackend
>>> backend = ExampleReservationBackend(username="alice")
>>> backend.backend_name()
'example'
>>> [r.resource for r in backend.reservations]
['lab-a', 'shared']
>>> sorted(h.user for h in backend.holders("shared"))
['alice', 'bob']
>>> backend.list_usernames()
['alice', 'bob']
```

## Selecting it in settings

A reservation backend is a configured backend ({ref}`configured-backends`):
a config model parses the backend's own `[reservations.<name>]` sub-table,
and a factory builds the backend from it. Register both under a bare name
with {func}`~otto.reservations.register_reservation_backend`, from an init
module listed in `.otto/settings.toml`:

```python
# libs/bench_reservations_backend.py, listed in init = [...]
from pydantic import ConfigDict

from otto.models import OttoModel
from otto.registry import Configured
from otto.reservations import ReservationEnv, register_reservation_backend

from bench_reservations import BookingSheetBackend


class BookingSheetConfig(OttoModel):
    model_config = ConfigDict(frozen=True)

    path: str


def booking_sheet(c: Configured[BookingSheetConfig, ReservationEnv]) -> BookingSheetBackend:
    return BookingSheetBackend(
        url=c.env.url,
        project_root=c.env.project_root,
        username=c.env.username,
        path=c.config.path,
    )


register_reservation_backend("booking-sheet", config=BookingSheetConfig, factory=booking_sheet)
```

Then select it in `[reservations]`, with its options in the sub-table named
after it:

```toml
[reservations]
backend = "booking-sheet"

[reservations.booking-sheet]
path = "bookings.csv"
```

A backend for a web scheduler takes the `[reservations]` table's `url` as
well:

```toml
[reservations]
backend = "my-team-jira"
url = "https://jira.example.com"

[reservations.my-team-jira]
api_key_env = "JIRA_API_KEY"
```

What otto does with the tables:

- **Parsing.** otto parses the `[reservations.<name>]` sub-table with your
  config model, so an unknown key or a value of the wrong type fails when the
  table is read. The error names the field, the backend and the settings
  file, and never quotes the rejected value.
- **The environment.** The factory receives the parsed configuration as
  `c.config` and a {class}`~otto.reservations.ReservationEnv` as `c.env`:

  | Field | Meaning |
  | ----- | ------- |
  | `url` | The `[reservations]` table's `url`, or `None`. Use it, or hard-code your endpoint and ignore it. |
  | `project_root` | The root of the project whose table is in effect. Anchor any relative path-like setting to it. |
  | `username` | The resolved identity (`--holder`, or your login name). Pass it on: it is whose bookings `reservations` fetches. |
  | `origin` | The settings file, for messages. |

- **Errors.** A factory that raises, or returns something without a callable
  `fetch_reservations` and `backend_name`, fails with
  {class}`~otto.reservations.ReservationConstructionError` naming the stage,
  the backend, the settings file and the module that registered it. So does
  selecting an unregistered name, which lists the registered backends. An
  init module always imports before the reservation check runs, so the name
  is registered in time.
- **Lazy preparation.** Under `-R` (`--skip-reservation-check`) otto neither
  parses the sub-table nor builds the backend, so neither a bad setting nor
  a scheduler that hangs can block the break-glass. A status report that
  does need the backend parses the table once and builds a fresh backend from
  that one parse each time it asks.

See {doc}`Extension points <../architecture/subsystems/extension-points>`
for the registry machinery behind this and every other seam.

When the scheduler is on HTTPS behind an internal certificate authority,
build the client with {func}`otto.tls.os_trust_session` so it trusts the
certificate store the machine already has; see {doc}`https-clients`.

## Verify your backend

{func}`~otto.testing.assert_reservation_backend_conforms` checks a backend
against the full contract and reports every violation at once, in a single
`AssertionError`. The shipped sample conforms:

```{doctest}
>>> from otto.testing import assert_reservation_backend_conforms
>>> from otto.examples.reservations import ExampleReservationBackend
>>> assert_reservation_backend_conforms(
...     ExampleReservationBackend(username="alice"),
...     known_user="alice",
...     known_resources=["lab-a", "shared"],
... )
```

Call it from your own suite. `known_user` and `known_resources` (resources
that user is known to hold) turn on the round-trip consistency rules against
your own fixture:

```python
from otto.testing import assert_reservation_backend_conforms

from bench_reservations import BookingSheetBackend


def test_booking_sheet_conforms(tmp_path):
    (tmp_path / "bookings.csv").write_text(
        "user,resource,start,end\n"
        "alice,bench-07,,\n"
        "alice,rack3-psu,2020-01-01T00:00:00+00:00,2020-01-02T00:00:00+00:00\n"
    )
    assert_reservation_backend_conforms(
        BookingSheetBackend(project_root=tmp_path, username="alice", path="bookings.csv"),
        known_user="alice",
        known_resources=["bench-07"],
        expect_holders=True,
    )
```

The fixture holds one open-ended booking and one that lapsed years ago, so
the lapsed-row rule below has something to catch.

### How the window predicate is checked

The [window predicate](#the-query-window) gets its own rule, and it has to be
a **differential** one: otto never writes reservations, so the helper cannot
stage a booking that straddles a boundary. Instead it asks unbounded, then
asks again for a narrow window bracketing right now, and requires every
resource from the first answer back in the second. A correct backend
satisfies that; one that reads the window as containment does not.

A backend whose user currently holds nothing is **reported as skipped** for
this rule rather than passing silently, so pass `known_user=` for someone
who does hold something.

The other direction, returning **too much**, gets its own rule, because the
differential cannot see it: it computes "unbounded minus narrow", so a
backend that over-returns in *both* calls subtracts to nothing. That is the
misreading of `start=None` as "minus infinity", which pulls in every booking
that ever existed. So the helper reads the second clause of the predicate
back against the unbounded answer: every row it returns must satisfy
`row.end is None or row.end > now`. A row whose `end` has passed fails,
naming the resource and the instant it ended. `end is None` is open-ended and
always passes.

Two things to know about that rule:

- **It forgives one second.** Your scheduler's clock is not the helper's,
  and the round trip takes time; a booking that lapsed microseconds before
  the answer came back is a race, not a defect. One second is also exactly
  the bracket the differential rule uses, so a row legitimately returned for
  `[now - 1 s, now + 1 s]` is never failed as lapsed.
- **It proves nothing on a fixture with nothing lapsed.** Conformance runs
  against *your* data, and the helper does not fabricate a row your backend
  never returned. If every booking you hand it is open-ended, as both of
  otto's own samples are, the rule cannot fire, and a green run is no
  evidence that your filter works. Point it at a fixture containing an
  expired booking, as the test above does, when you want that evidence.

### Assert the capability you mean to keep

`holders` is optional, and by default the helper honours that: when the
backend does not implement it, **the holder rules are skipped, not failed**.
That is correct for a per-user-only scheduler and a trap for everyone else.
Implement `holders`, ship, then lose it in a later cleanup, and the helper
keeps passing while your users start seeing `held by: unknown` in every
refusal.

So if your backend *is* meant to answer the inverted query, say so with
`expect_holders=True`, as the test above does. A missing `holders` then
stops being a skipped rule and becomes a named failure. The default is
`False`: a backend without `holders` is fully conforming, so the keyword
asserts *your* capability set rather than tightening the contract.

{doc}`Lab source backends <lab-source-backends>` have the same switch,
`expect_host_summaries=`, for their own optional capability.

## Contract rules for implementers

- **Never write.** otto only reads from the scheduler. Bookings, releases and
  extensions all stay in the scheduler's own interface.
- **Return the user's full set** from `fetch_reservations`. Do not pre-filter
  against what otto "might need": otto does that itself, and doing it twice
  loses information for the error message.
- **One row per `(user, resource)` window.** A booking covering three racks
  is three `Reservation` rows. On rows from `fetch_reservations(username)`,
  `user` equals the username you were asked about; the conformance helper
  checks it. Order does not matter; otto sorts where it displays.
- **Honour the window predicate**, written out in
  [The query window](#the-query-window): overlap rather than containment,
  and `None` meaning *this instant* on a query bound but *unbounded* on a
  row. This is the one rule here that fails open.
- **Times are timezone-aware when present.** A naive `datetime` is a
  contract violation, not a UTC guess.
- **A bound you do not know is `None`, never a placeholder date.**
  `start is None` means the booking has been held since before this backend
  knows; `end is None` means it is open-ended and never expires. The Unix
  epoch and a far-future year are made-up instants that no reader can tell
  from real ones.
- **Raise [`ReservationBackendError`](../api/reservations.rst)** for *every*
  failure that prevents a definitive answer: network errors, timeouts,
  credential failures, malformed responses, missing data files. Do not
  swallow it, and do not return an empty list. The CLI turns this exception
  into a fail-closed startup error with a hint about `-R`; swallowing it
  means otto proceeds as if the user holds nothing.
- **Match strings exactly.** The resource strings you return must match the
  identifiers otto computes from the lab (lab, element and host levels
  alike), byte for byte. Normalize inside your backend, not in otto.
- **Keep `backend_name()` stable.** It shows up in diagnostics and skip
  warnings; changing it between versions breaks searches of old logs.
- **`url` is optional on both sides.** `c.env.url` is `None` when the
  setting is absent; use it, or hard-code your endpoint and ignore it.
- **Pass `username` through.** Your factory hands `c.env.username` to the
  backend: it is the identity `reservations` queries for. Anchor any relative
  path-like setting to `c.env.project_root`, the same way lab source backends
  do.
- **Optionally implement `list_usernames()`** to power cached `--holder`
  completion (see
  [Username tab-completion](../cli/reservation/identity.md#username-tab-completion)).
- **Optionally implement `holders()`** if your scheduler can answer the
  inverted question; see
  [above](#the-optional-holders-capability).

## Signalling optional capabilities

Implementing the method **is** the signal. otto detects each capability with
`isinstance` against a runtime-checkable protocol:
[`SupportsUsernameCompletion`](../api/reservations.rst) is "has a callable
`list_usernames`", and [`SupportsResourceHolders`](../api/reservations.rst) is
"has a callable `holders`". There is no flag to set, nothing to register and
nothing on the base class to override: add the method to your subclass and
the feature is on from the next run. Leaving the method out declares that
you cannot.

To make the intent visible in the class header, name the capability protocol
as an extra base, such as
`class BookingSheetBackend(ReservationBackendBase, SupportsResourceHolders)`.
That changes nothing at runtime; it lets a type checker hold your signature to
the contract.

### A note on `@override` in the samples

otto's own samples decorate `fetch_reservations` and `backend_name` with
`typing_extensions.override`, and **not** `holders`:

- `@override` on the two required methods says "this implements the base
  class's abstract method".
- `holders` carries no `@override` because it overrides nothing: it is not on
  the base class, and defining it *is* the capability signal.

## Migrating from 0.10

otto 0.11.0 replaced the three-method, string-returning contract with the
two-method `Reservation` one. It is a hard cutover: there is no shim and no
deprecation period.

**Port `who_reserved` to `holders` first.** It is the one removal that does
not fail loudly. A backend missing `fetch_reservations` or `backend_name`
fails when otto builds it, naming the missing method. A backend that ports
`fetch_reservations` and never notices this one starts cleanly, then
reports `held by: unknown` in refusals it used to answer, and otto does not
warn about it.

| 0.10 | 0.11 |
|------|------|
| `who_reserved(resource) -> list[str]` | `holders(resource) -> list[Reservation]`: now **optional**, and returns rows carrying `user` and `end` |
| `get_reserved_resources(username) -> set[str]` | `fetch_reservations(username, *, start=None, end=None) -> list[Reservation]` |
| `get_reservation_windows(username)`, the `SupportsReservationWindows` capability, `ReservationWindow` | deleted: every backend now reports times, in `Reservation` |
| epoch `start` and far-future `end` placeholders | `None` on either bound |
| `__init__(self, *, url=None, project_root=None)` | `__init__(self, *, url=None, project_root=None, username=None)`, forwarded to `super().__init__` |
| a query per consumer | the cached `reservations` member, queried once per run |

The checklist:

1. Rename `who_reserved` to `holders` and return `Reservation` rows instead
   of usernames. Then pass `expect_holders=True` to the conformance helper
   ([Assert the capability you mean to keep](#assert-the-capability-you-mean-to-keep)).
   By default the helper skips the holder rules for a backend without
   `holders`, so a call without `expect_holders=True` passes a backend that
   lost the method.
2. Collapse `get_reserved_resources` and `get_reservation_windows` into one
   `fetch_reservations`, honouring [the window predicate](#the-query-window).
3. **Inherit `ReservationBackendBase` now, or provide `reservations`
   yourself.** A 0.10 backend that matched the protocol structurally (the
   right methods, no base class) has no `super().__init__` to add `username`
   to in step 4 and no `reservations` member at all. Nothing refuses it at
   startup: it fails later, at gate time, with "has no 'reservations'
   attribute". Inheriting the base is the short way; a backend that cannot
   inherit must expose `reservations` as the invoking user's active rows
   itself.
4. Add `username` to the constructor and forward it to `super().__init__`.
5. Replace any placeholder dates with `None`.
6. Run `assert_reservation_backend_conforms` again, with
   `expect_holders=True` from step 1.
