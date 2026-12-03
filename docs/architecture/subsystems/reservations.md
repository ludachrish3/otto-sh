# Reservations — the gate

`otto reservation` has no pipeline; its value is *transparency*. The
reservation **gate** runs invisibly inside other commands' preambles
({doc}`../lifecycle`); this command exposes the same machinery so a user can ask
"who does otto think I am?" and "would my run pass the gate?" without
starting a run.

## What is unique about `reservation`

- **Lab-free by design.** Identity and backend come from project settings and
  root options, never from the lab and never from a host. `whoami` runs with
  no `--lab` at all; `check` is the one subcommand that loads the lab — the
  lab defines the required-resource list — and it does so lazily, through
  the same loud path the preamble uses. Neither contacts a remote host,
  which is also why the group opts out of per-invocation output directories.
- **`check` is the preamble's gate, standalone.** It computes the same
  required set the preamble does, asks the backend what the effective user
  holds, and reports what is missing and *who holds it* (a capable backend
  answers `holders` with a list of reservations — resources can have multiple
  concurrent holders, and each row carries when it frees up). A one-second pre-flight before a twenty-minute `otto test`.
- **Break-glass stays honest.** Under `-R` / `--skip-reservation-check` the
  backend is never even constructed — a hanging scheduler cannot block lab
  access — but a factory is kept so `reservation` subcommands can still
  build it on demand. Contention errors deliberately do *not* advertise
  `-R` — a suggestion would be friendly, but the flag gets abused the moment
  a user assumes it is a normal workaround; only backend-unreachable errors
  do, because there the user has no other way to proceed
  ({doc}`../../cli/reservation/index`). The loud red warning `-R` prints is
  deliberate friction for the same reason: the option should feel scary to
  reach for.

- **The gate runs in completion too, on its own terms.** Remote-path tab
  completion for `otto host <id> get` / `put` ([Remote path completion](../../cli/shell-completion.md#remote-path-completion))
  contacts a lab host, so the same required-resource check runs first — before
  a remote connection is opened. Two deliberate differences from the command
  path: `-R` does *not* bypass it (the loud skip warning has nowhere to print
  mid-TAB, and a silent break-glass is not one), and a backend failure fails
  closed to *no suggestions* rather than to an error, because a completer that
  prints is a completer that corrupts the user's prompt.
- **Booking times are required, and the inverted query is the optional
  capability.** Every backend returns
  {class}`~otto.reservations.protocol.Reservation` rows carrying `start` and
  `end`, so the expiry warning fires for every backend rather than only for
  the ones that opted in (the rules those bounds obey are the implementer's
  contract — {doc}`../../extend/reservation-backends`). What stays optional
  is
  {class}`~otto.reservations.protocol.SupportsResourceHolders` — `holders`,
  the inverted "who holds this?" query, isinstance-detected like
  `SupportsUsernameCompletion`; a scheduler that answers only per-user queries
  omits it and degrades only the refusal message. Completion uses the booking
  edges to invalidate its cached reservation answer the moment a boundary
  passes. Owner ruling: that cache is completion-only — command execution
  always queries the backend live, because stale reservation data is an
  acceptable trade for a deliberate TAB and never for a recalled command. A
  unit test enforces that boundary by AST-scanning the tree: nothing but
  `otto.cli.remote_completion` may import the cache.
- **The expiry warning is deliberately narrow.** Its five-minute window is a
  module constant, not a setting: it is a nudge, and a configurable nudge is a
  support question with no right answer. It names only resources the run
  requires, since racks held but not touched would be noise on every gated
  command. It never refuses, and `-R` does not silence it inside
  `otto reservation check`: `-R` means "do not block me", and the command
  whose whole job is reporting reservation status should still say a booking
  is lapsing.

Backends are a registry like everything else (`json`, `none` built in;
custom schedulers register by name — {doc}`registries`), and
{func}`otto.testing.assert_reservation_backend_conforms` verifies a custom
one against the contract. See {doc}`../../cli/reservation/index` for the
built-in JSON backend's configuration, `--holder`, `-R`, and the full
walkthrough for writing and registering a custom backend.

## Three levels, one reader

A lab declares reservation identifiers at three levels — the lab as a whole,
an element, a host entry — and the gate has to answer one question from all
three: *what must this user hold before this run starts?*

The answer is a list of **origins**, not a bare set of strings.
{class}`~otto.reservations.check.ResourceOrigin` carries the identifier, the
level that declared it (`lab`/`element`/`host`), and the owner at that level —
the lab name, the element's slug, or the host id.
{func}`~otto.reservations.check.required_resource_origins` builds them;
{func}`~otto.reservations.check.required_resources` is the projection down to
the identifiers, so there is one derivation and two views of it. Keeping the
origin is what lets a failure say *which slot* is missing rather than only
which string, and what lets `otto reservation check` explain a requirement it
would otherwise just assert.

Carriage is by the road each level's neighbour already travels: the lab set
stays on `host.lab_info.resources`, the element's rides the `Element` every
host of that element carries, as `host.element.resources` (beside
`host.element.metadata`), and the host entry's is `host.resources`. Both
host-side sets are `frozenset[str]`,
so no caller can mutate one lab's declaration through a host it happens to
hold.

The set is computed over the **fleet of interest**, not the whole lab:
{meth}`~otto.context.OttoContext.admissible_ids` — the same set every fleet
walk starts from, public since this work precisely so the gate and the walks
cannot disagree about which hosts a run may touch. One definition, two
readers. A declared fleet that admits no host in the loaded lab is **zero
hosts in play**, not a refusal: the requirement narrows to the lab's own set
and every reservation reader passes `require_nonempty=False` to say so.

Reservation readers reach that set through one function,
`otto.reservations.check._hosts_in_play`, which applies the one adjustment the
gate makes and the walks do not: the built-in `local` host is subtracted.
{func}`otto.fleet.get_hosts_in_play` is that function applied to the
context. The gate
calls it on the active run ({func}`~otto.invocation.require_run`, installed by
`otto.context.set_context`; see {doc}`../lifecycle`), so
`otto.reservations` imports nothing of `otto.config`. Otto can always run on
the machine it is running on, so requiring a slot to reach it would be a
footgun with no upside. The subtraction is by host identity, not by the id
string (`otto.host.builtin_hosts.is_builtin_host`) — a lab that declares its
own `local` entry suppresses the built-in host altogether, and that entry's
`resources` are enforced like any other's. All four reservation readers — the
gate (in `evaluate` and in the `check_hosts` that the explicit-target check in
`otto host` calls), `otto reservation check`, and completion's cached gate —
go through that function, so none can drift from the others.

The
fleet-shaped `ProjectScopeError` stays with the WALK — a run that walks still
aborts on it, with the same message, exactly where it did before this gate
existed — so the gate never becomes a new abort surface. Completion's gate
builds a temporary context and passes that context's ids, so a TAB and a run
agree about what is needed.

A named host outside the fleet — the `--hop` of `otto host <id>`, or the
target of a host verb that opts out of scoping — has its own element- and
host-level identifiers added to the required set. A scoped target is in the
fleet already. Otherwise holding the fleet's slots would be permission to touch
hardware nobody reserved, and reaching a fleet host through an unreserved jump
box is still using the jump box.

## One report, many readers

{func}`otto.reservations.report.build_report` is the only place a reservation
*check* queries a backend (completion's cache reads raw rows for its own store).
It decides when the answer is not needed at all (nothing required, or
the `none` backend), so a scheduler outage cannot fail a run that needs
nothing. Everything else reads the
{class}`~otto.reservations.report.ReservationReport` it returns:

- the gate's {meth}`~otto.reservations.check.ReservationGate.evaluate`
- {meth}`~otto.reservations.check.ReservationGate.check_hosts`
- {meth}`~otto.reservations.check.ReservationGate.report`
- `otto reservation check`
- {func}`~otto.context.open_context`, which applies the same gate a CLI run
  does

The rules live in the API docs, not here, and no reader re-derives them.

## Where the code lives

- {mod}`otto.reservations` — the gate (`ReservationGate`), identity
  resolution, and the backend registry
- {mod}`otto.reservations.report` — the report every reservation check reads
- {mod}`otto.reservations.protocol` — the `ReservationBackend` Protocol every
  backend implements
- {mod}`otto.reservations.json_backend` / {mod}`otto.reservations.null_backend`
  — the two built-in backends
- {func}`otto.testing.assert_reservation_backend_conforms` — the conformance
  helper for custom backends
