# The seams: who owns what between access, session, identity and operation

**Status:** draft 9, 2026-12-31. The author and Astra converged after eight rounds on draft 8, and a fresh reader's six planning questions are answered in the text (clause 12 and the places it names). The log is `2026-12-31-host-seams-design-review-log.md`. Draft 9 records the maintainer's decision of clause 8 (2026-12-31), including his answer on the one point that was open; nothing else changed. Section 14 lists the author's calls for him to check. Issue #1821.

**What this is.** The addition that the host parts design (`2026-12-31-host-parts-conformance-design.md`, sections 5.5, 5.6 and step 3s) and the December design (`docs/superpowers/specs/2026-12-08-host-access-layers-design.md`, "Before landing 4 — the seams") both call for. It changes no code. It says who owns each thing that two parts of the host code touch, so that steps 4 to 8 build against one written answer instead of each deciding again.

**How to read a clause.** Each clause has a **Rule** (what the code must do once the step named in **Built by** has moved it), a **Today** (where the decision is made now), and a **Checked in 3s** (what the session and terminal record of step 1(d) must show for the rule to stand). A rule that the record contradicts is reopened before step 4 builds on it. Names of types are illustrative; the plans fix them.

**What it does not decide.** How an implementation is measured (the step that builds it does that). The result of a `put` onto an existing file, root work inside a block, and `--user` on the built-up verbs (the main design's section 12).

## 1. Layers, and which way each may call

The four layers are the December ones (ruling 5). The parts of the main design sit in them like this:

| Layer | Its one job | Parts of the main design | It must not decide |
|---|---|---|---|
| 1. Access | Reach an endpoint as an account | The term driver, the route (bytes), a file client, a socket | Who the work is for; a shell command; who owns a file |
| 2. Session | Turn a route into a shell that one caller owns at a time | The session core: landing frame, command frame, command channel, the line's turn, stopping | A credential; the user; an elevation; where a file goes |
| 3. Identity | Make the work happen as the user | The planner (no I/O) and the executor (transition, credentials, proof, undo) | The protocol; how a backend copies bytes; a terminal default |
| 4. Operation | Do what was asked | The verbs (`run`, `exec`, a named session, an application shell, `put`, `get`, `login`), life cycle, services | A credential; a session of its own; a `su` or `sudo` line of its own |

**Rule.**

1. A layer calls the layer directly below it. Nothing calls upward: what a lower layer has to tell comes back as a return value, an outcome or an exception.
2. Every operation gets its session from layer 3, including for the host's login. "Already the user" requires that the session selected is at that user: a login can itself need a chain, and a held session can have been switched away from it.
3. Two uses by the seven operations go below layer 3: a transfer's native carrier takes a file client from layer 1, opened as the account that layer 3's plan names, and the netcat backend opens a socket to the endpoint, which layer 1 reaches for it. The protocol survey and tunnels work on layer 1 directly. Power, forgetting a host key, logout, and the hard arm and the wait of `reboot` are outside those operations.
4. A container's access may use its parent's operations, as the parent's user. An SSH hop is different: it is a dependency of access, with its own transport, its scoped credential, its ownership of the forwarding and its cycle check. It takes no shell on the hop.
5. A setup hook types on the handle it is lent. Re-entry into any host that is opening above it is refused by name. Its calls to other hosts obey clause 4's lock order. A login proxy and a frame are each restricted to the interfaces they are handed.
6. Every layer reads the facts snapshot. No layer measures a fact that another part owns (clause 5).

**Today.** The layers are not module boundaries: `host/session.py` holds layer 2 and parts of 3, and `host/host.py` holds parts of 2, 3 and 4. Only the setup hook has the guard of rule 5 (`host/session_setup.py:193-208`, `host/host.py:4275-4293`); calls from a hook to other hosts are supported and tested (`tests/unit/host/test_line_turn.py:486-529`); a proxy gets its own interface (`host/login_proxy.py:828-839`). A hop is built in `host/remote_host.py:927-1032` and `host/connections.py:1093-1104`.

**Built by.** Step 4 (layers 1 and 2), step 8 (layer 3). **Checked in 3s.** For each entry in the record: which layer chose the account, the session and the terminal mode. A choice made in a layer that must not decide it is listed with its site.

## 2. The planner's answer

**Rule.** One synchronous function with no I/O answers, for one call, everything that depends on who the work is for. The session work reads the answer and never asks the identity side again. The answer is frozen before the call's concurrent work starts.

What the planner is given:

- **the user**, resolved in this order: the call (an application class's default included); an enclosing block or a switched identity; a service user or an image's default; then the login, or the user the process runs as. On a borrowed handle, the call or the application class still wins; otherwise the handle supplies its current user. The answer records which of these it was;
- **where the call is**: free to open what it needs, on a handle the caller holds (and the account that handle is at), or on a line that serves one client;
- **what the call needs**, stated as needs and never as the name of a verb: a terminal request (unset, true or false); an elevation; a password the caller supplies; prompts to answer and who may answer them; whether the command is the user's or otto's own; state kept between calls; how many channels it needs and which needs hold at the same time; a session to itself;
- **for a transfer**: the direction, the carrier's protocol and the destination;
- the facts snapshot, and the credentials with their scopes.

What it answers, as one value with parts:

| Part | Content |
|---|---|
| User | The user, and where that answer came from |
| Access | The account that logs in, its credential, the protocol and the realm |
| Transition | None, or the ordered steps from the access account to the user (a chain hop, a switch, an elevation), with the account each step is made by and who answers each prompt (a credential, the caller's password, a person, nobody) |
| Session | Which session the work goes to (the default line, a pooled one, the held handle, a new one), its terminal request, whether it must be exclusive, what it keeps, and how many channels at once |
| Transfer | Only for a transfer: the parts of clause 3 |

Instead of an answer it may give one of two other values: **a fact it lacks**, by name (clause 5), or **a refusal** with its reason (clause 9).

**What `run` keeps.** The kept session follows the login, or an explicit `switch_user()`. A separate login made for one call, or a temporary switch, keeps no state across calls: state as a user across calls is what a block (clause 8) or a named session is for. Containers with independent channels keep one per user, for explicit `run(user=U)` calls too. Their `send` and `expect` follow the switched or declared default today; following a block's user instead is a change of step 8. Clause 4 governs a parent that serves one client.

**Today.** Some decisions are shared, but no single plan serves all entries: `run` (`host/host.py:3009-3045`), `exec` (`:3467-3514`), the default user of a call (`:3719-3738`), a session's opening (`host/session.py:8136-8169`), an application shell (`host/app_shell.py:600-630`, `:764-786`) and a transfer and `login` (`host/unix_host.py:1084-1185`, `:1204-1245`). `host/interact.py` carries out the bridge's choice; it does not make it.

**Built by.** Step 8, moved differentially first, then its fixes. Step 6's inventory lists the verbs that decide identity for themselves. **Checked in 3s.** For every row of the record (entry, kind of user, terminal request, hook, proxy, handle, `expects`): the session used and the transition typed. The planner's table (clause 6) reproduces each row, or the row is listed as a planned change with its issue.

## 3. Placement

**Rule.**

1. **Carriage moves bytes and decides nothing about who owns the result.** For `put`, the user creates any directories the operation is to make (#1805) and makes the final write. For `get`, the user lists and reads the source, directly or into a stage, before carriage; a read that is denied writes nothing locally; the local copy belongs to the account otto runs as.
2. **A direct write must meet the contract.** Where the carrier got in as the user, in the host's own realm, its direct operation must meet the placement contract, and a defect in it is fixed in the carrier. ftp, and a copy made with a daemon's authority, always stage. On a device with no accounts the file system's own permissions apply, and no account is invented.
3. **One runner.** The commands of a command carrier and of a stage use layer 3's runner, a project's public `exec` override included. Carriage nested inside a transfer never chooses the user again.
4. **The plan's transfer part** says: whether carriage may write the destination; where the stage is, which account makes it, which hands it across and which removes it; and the stage's path in each view it is used from.
5. **Paths.** Layer 4 resolves a leading `~` before defaults and before recursion. On either local side, and on the local host, it is the home of otto's real UID in the account database. Remotely it is the work user's home in the view that was reached. A home that is not available, and `~name`, are refused before carriage; the refusal of `~name` stands pending #1722 and #1830, and relative paths on an embedded mount await #1835. A relative path on the host is relative to the work user's home, except where a destination base for `put` is configured. A relative path on the local side is relative to otto's working directory. An ftp path is the host's own path unless the entry maps it. The stage is verified in every view it is used from, a proxy's included. No backend expands `~` or computes a mapping.
6. **Measuring and cleaning up.** Layer 3's executor owns the work user's UID, GID and home and the carrying account's UID, each measured only as needed, in the view it applies to (clause 5). The placement code owns the check that the staging directory can be trusted, for each use. The account the plan names attempts a bounded, shielded cleanup on every way out, and reports what it could not remove or could not confirm. A loss of the connection can leave a stage behind; the result says so.
7. **Handing a stage across.** For `put`, no hand-over is needed where the staged file is already the work user's in the host's view. For `get`, none is needed where the carrying account can already read the private copy that the work user made. Otherwise a proven private hand-over is used, which today goes through root. Whether a private crossing without root exists is measured before one is promised. Where none is available the call is refused before carriage. A shared writable directory is never trusted merely because both accounts can use it. Today's refusal compares the uploading account with the commands' account even where root is available; the December design marks that for change.

**Today.** `host/elevated_transfer.py` decides and measures: the account lookup (`:231-249`), the elevation by the session's account (`:310-317`), the refusal of split accounts with the check of the staging directory, which are coupled (`:394-424`), and the cleanup (`:491-519`). A container's copy is in `host/docker_host.py:501-565`.

**Built by.** Step 7 (the files part and the declarations), step 8 (the plan). **Checked in 3s.** Nothing in the session record; the transfer rows of the support matrix are the evidence, per backend and way in.

## 4. Holds

A hold is the right to use something that only one caller may use at a time.

| What is held | Its one owner at a time | Today |
|---|---|---|
| A byte stream or a protocol exchange | One consumer. A connection may carry several independent streams | SSH shares one connection between channels (`host/connections.py:1121-1168`). ftp serialises per backend object, so two objects that share a client are not covered (`host/transfer/ftp.py:251-258`) |
| A line's turn | One call | `_LineTurn` (`host/host.py:1938-1964`): callers wait in the order they asked; re-entrant within the holder's own context; the host's default sessions share the host's turn |
| A session's application | The innermost attached application | A stack on the session (`host/app_shell.py:635-670`) |

**Rule.**

1. **One consumer of each stream.** Nobody else reads or writes it. A hand-over is explicit and passes the bytes left unread (clause 7).
2. **The turn.** One per line. Callers get it in the order they asked. It is re-entrant only inside the holder's own context, while the holder holds it. A task that outlives its holder's turn waits like any other caller. Tasks that re-enter and type on the same line run one at a time and finish before the holder leaves. Inheriting an identity alone grants no turn. The turn enforces this, where today it is the holder's duty: commands of re-entered tasks take the line one at a time; when the holder leaves, the release waits for a re-entered command that is still running; and the claim of the holder's child tasks is revoked then, so that their next call waits like any other caller's.
3. **One order of acquisition.** Within a host: claim the loop and refuse re-entry into an opening host before waiting for anything; take the default turn before the host's open, userland and console locks, where they are needed; a session that is not yet published types under its own turn. Between hosts: holds that can conflict, open locks and capacity reservations included, are acquired dependent before provider (a container before its parent). The order covers everything that can be waited for: turns, open locks, capacity reservations, a line's reservation, and a loan (the borrower counts as holding what it was lent). An acquisition that reverses the order for a provider's hold that the dependent needs is refused always, whether or not it would have had to wait. An independent channel alone creates no inversion. A parent's setup hook may call a resolved container's `run` through its own SSH channel, as today. A call that re-enters the opening parent is refused. Before any wait, between related hosts too, the wait is refused if it would close a cycle of holds. Continuing a reservation that exists is no fresh acquisition. A hop's transport is independent and takes no turn on the hop host.
4. **A second caller gets one of three answers, and no fourth.**
   - **It runs inside the hold:** it is the holder's own nested call on the same line, and the hold can serve it. This never applies across hosts.
   - **It waits its turn.** Ordinary contention waits in order for the release, and the wait can be cancelled. A command's timeout starts at its turn, as documented. Only an acquisition deadline that is given separately bounds the wait. A cancelled waiter never takes the turn.
   - **It is refused at once, by name:** re-entry into a host that is opening; a second live session of the same name; an application attachment or operation that does not fit the one attached; a second console login on the same connection; work during a connection's teardown; needs that can never be met at the same time; the holder asking for something its hold cannot give (it is never queued behind itself). A refusal that depends on state is checked again inside the turn.

   Where a reservation belongs to a handle or a block (a named session, an application, a block under clause 8's C), its holder includes the context that opened it, the contexts that inherit its live claim, and every context that has used the handle. The claim ends with the reservation. A holder's call that the reservation cannot serve is refused before it waits. Anyone else waits in order for the release.

   A line that is busy on the far side (the console server answers end of file) is a dial failure, not a hold.
5. **How long each holder holds a line that serves one client.**

   | Holder | From | Until |
   |---|---|---|
   | `run`, `exec`, `send`, `expect` | The call's turn | Its result |
   | A command transfer, or a native transfer's placement on the line | Before its first dependent command or switch | Its last dependent command and its cleanup, also when it has no stage |
   | An application shell | Its block's entry | Its block's exit, the return to the enclosing prompt proven |
   | An interactive `login` | Before the existing session is surrendered, reset, opened or borrowed | After the bridge has stopped, its readers have finished, and the line is restored and released |
   | A named session | Its open: the handle owns the exclusive reservation, whatever task opened it | Its close. Its calls take turns in order |
   | A switch in a block | Before its first hop | The proof of its undo |
   | A switch without a block | Before its first hop | Its proof and its stamp |
   | A transfer's listener | The listener and the control capacity it needs at the same time are reserved before launch, or the transfer is refused where they are not available | Its bounded reaping and the release of its port |
   | A container's `exec` through a parent that serves one client | The parent's turn | Its result |
   | A container's `run` through such a parent | The parent's turn: one `run` sequence uses one container shell | Outside a reservation it leaves that shell after the sequence, so no shell state is kept between calls, and the route declares that. Under clause 8's C the block keeps the shell and the parent's reservation through its undo |
   | A container's named session, application shell or `login` through such a parent | The parent's line, reserved as a nested level | Its close |

6. **A named session on a line that serves one client** is a shell nested inside the line's shell, under an exclusive reservation: its state is its own, other callers wait until it is closed, and closing it proves the outer prompt. It never shares `run`'s state silently. Whether a profile can nest a shell is a fact; where it cannot, the refusal stays, and is classed `cannot` only with the evidence of impossibility that the class requires: nesting is this document's choice of how to build a named session there, and a device that cannot nest has not shown that none is possible. An application shell there is the nested level itself and needs no shell around it. A container reached through such a line follows the table above: `run` exists there, as every verb does on every kind of host, but keeping a shell requires reserving the parent's line for as long as that shell is kept. Outside a reservation, `run` keeps no shell state between sequences. Under clause 8's C the block keeps the shell through its undo. A named session keeps its own state. A raw `send` and the `expect` that follows it need the same live container shell; step 3s settles the lifetime and the release of that reservation, calls outside a block included, before step 4(b).
7. **A loan** (a setup hook's handle, an application's borrowed session) ends at the earliest end of an enclosing loan or hold. It is revoked then, and the lender's handle stays usable. Use of a revoked loan is an error by name, never a write to the line.
8. **Stopping.** The session that typed a command owns stopping it, under one bound, shielded from cancellation. The outcome is one of three: the session recovered; the session is unusable; the remote end is unknown. The hold is not released before the outcome is known. After "unusable" or "unknown" the session is discarded, and fresh proof is required before work is typed, or the call is refused: reopening a console that stays logged in proves nothing by itself.
9. **Close and abandon.** Close performs the restore, the logout and the drain that apply, bounded by the teardown deadline. Abandon waits for nothing and exchanges nothing, and leaves the remote end unknown. Only an owner may do either.
10. **A rebuild** revokes the old generation, work in flight included. Whatever was held from it (a handle, a session, a remembered measurement) is invalid and says so by name when used. Its cleanup cannot affect the new generation.
11. **One event loop** owns a host's connections at a time. A turn is bound to its loop.
12. **A hold is released on every way out** (a result, an error, a cancellation), after its cleanup. A failure inside the cleanup marks the thing unusable; it never keeps the hold.

**Today.**

- **The order across hosts is not an invariant today.** A container's `run` can hold its turn and its open lock while it probes the parent; persistent sessions take the parent's SSH directly; a delegated `exec` need not hold a child's turn (`host/docker_host.py:757-769`, `:891-903`, `:961-963`, `:1344`, `:1574`; `host/session.py:5821-5847`; `host/host.py:4210-4234`).
- **Waiting and refusing.** Queue time is not charged to a command's timeout (`docs/extend/sessions.md:127-128`; `host/host.py:1987-1998`, `:2015-2035`). The refusals of rule 4 exist per site (`host/host.py:4270-4293`; `host/session.py:2572-2578`, `:2844-2850`, `:9473-9492`; `host/app_shell.py:647-670`; `host/console.py:434-447`; `host/connections.py:1339-1350`).
- **`login`.** An embedded host already holds the line around its bridge (`host/embedded_host.py:436-468`). A Unix console closes and dials again without that enclosing turn (`host/unix_host.py:1204-1237`, `host/remote_host.py:777-803`).
- **Switches.** `host/privilege.py:832-855`, `:917`; `host/embedded_host.py:415-424`, `:572`, `:642`.
- **Named and application sessions.** An application shell aimed at a host normally opens a named session; borrowed and nested applications reuse one (`host/app_shell.py:609-620`). A named open on a console is refused, which is no evidence about nesting (`host/session.py:8608-8650`). A one-client telnet line still attempts another opening (#1802; `host/unix_host.py:1344-1346`).
- **Loans.** A loan ends today as a claim on the turn; the borrowed handle itself is not revoked (`host/host.py:1910-1929`).
- **Re-entry.** Tasks gathered inside a turn are not serialised against each other, and a task still running when its holder leaves keeps typing beside the next holder; the docstring makes both the holder's duty (`host/host.py:1960-1964`).
- **A container's parent.** A container's kept sessions take the parent's SSH directly (`host/session.py:5821-5847`), so who holds a one-client parent's line is undecided today (#1826).
- **Stopping, closing, rebuilding.** A bounded stop marks an unconfirmed recovery dead, and disposable pooled commands are discarded. Close, abandon, loop ownership and generation checks exist, but stale handles and remembered measurements are not invalidated everywhere (`host/session.py:3686-3724`, `:8923-8934`, `:9562-9618`; `host/host.py:4152-4173`, `:4314-4339`, `:4389-4423`; `host/unix_host.py:798-806`).

**Built by.** Step 4(a) moves existing behaviour unchanged. Step 4(b) makes the observable fixes of ownership and of one line, named and application sessions included. Step 8 supplies identity. **Checked in 3s.** For each holder in the record: when the hold began and ended, and what a second caller got. Whether a console can nest, what a stop really does, and the hand-back of a line need a device; a simulated record cannot establish them, so step 2 adds them as behaviours first.

## 5. Measurement

**Rule.**

1. A fact that only the host can tell has one owner, the part that knows how to ask.
2. One owner fulfils one request per missing fact, per key it depends on, per lifetime. A bounded sequence of commands, or a batch, may fulfil it.
3. The planner has no I/O. Where it lacks a fact, it answers with the fact's name. The executor has the owner measure it and asks the planner again. A request that got no answer is never repeated within a plan. Where the fact explicitly permits a safe provisional value, the plan goes on with it, marked as assumed and unsettled; such a value cannot satisfy a proof that is required, and identity and a home never have one. Otherwise the call fails with the fact named. The rounds are bounded by the number of distinct requests the plan can need, counting the keys and lifetimes they depend on.
4. No fact is measured for a call that does not need it.
5. Requests in flight are shared only for the same key and lifetime.
6. Each measured fact states its lifetime, and an answer is remembered no wider than that. Stage trust can change and is checked per use. Identity is invalidated on every transition and on every loss. Layer 3 owns the measurement of which mechanism elevates; it is remembered per endpoint and access account until the connections are rebuilt, and no wider.
7. Ordinary resolution trusts a declared tool or a declared form of `sudo`. A declared elevation mechanism still needs proof that it can be used, where it is needed. `probe` measures the declarations independently and reports each as verified, contradicted or unchecked. Evidence is kept apart from the immutable declarations.

**Today.** A backend with no bound user can read the session's identity again for each command. The current user is a stamp on the session that can change: it is seeded, updated on transitions, and proven separately where a pooled session is reused under guard. A rebuild clears a transfer's answers but leaves the Unix userland's and the login home's (`host/unix_host.py:900-928`, `:798-806`, `:2045-2067`; `host/host.py:3719-3726`; `host/session.py:8121-8127`, `:8282-8316`, `:9246-9281`). A measurement may take several probes or share a batch (`host/userland.py:1241-1279`, `:1636-1658`, `:2642-2657`). Elevated transfers prove a declared mechanism before use (`host/elevated_transfer.py:324-341`, `host/unix_host.py:628-644`); ordinary command resolution trusts declarations, and an unanswered measurement can yield a provisional value (`host/privilege.py:449-497`, `host/userland.py:1241-1253`, `:1639-1658`). The three verdicts on a declaration exist (`host/userland.py:879-894`).

**Built by.** Step 3 (the declaration of a fact carries its owner and lifetime), steps 7 and 8 (the owners), step 9 (`probe` for every part). **Checked in 3s.** For each measurement in the record: which call asked, how often, and whether the call needed it.

## 6. The order of getting in and becoming the user

**Rule.** The December order (part 2, with rulings 6 and 9) is one table that the planner reads. It is not restated per verb.

0. **Refused first:** a user the lab does not declare for the host. A device with no accounts has no user to name. A login named explicitly on a term that authenticates needs a credential valid for that protocol; Without that credential otto refuses the named login before it starts `su`. On an interactive login that was admitted, a prompt otto cannot answer goes to the person.
1. **Already the user:** nothing is done.
2. **Get in as the user themselves**, where a credential of theirs applies to the protocol that carries the call and declares no chain, and the route can open a login of theirs. Entering the local process and docker's `-u` need no transport credential; `-u` is omitted only when neither the call, an enclosing block, a switch nor the service supplies a user. A call on a held handle, or on a one-client line in use, cannot open a login and goes to 3.
3. **Otherwise a transition**, from the account the handle or line is at, or else from the host's login with its chain replayed. It stops once the target is reached. The first that applies: the chain the user's credential declares; a switch answered with the user's own credential; for a user other than root with no credential that applies, a plain switch where it is not challenged or the caller gives a password, otherwise through root, naming a shell that works where the account's own refuses a login; for root with no login of its own, elevation, by the account the session is at. On a held container shell a switch is made inside the container.

Fixed beside the order:

- A declared direct credential that the server refuses denies the call, with no fallback to a switch, for root as for anyone. A rejected credential or a rejected supplied password ends the attempt.
- A credential is chosen by its scope. One scoped to another protocol is never borrowed.
- Ordinarily `sudo=True` means that the resolved user elevates to root, answering sudo as that user or su as root. A container's `run` and `exec` select `-u root` instead, and refuse an explicit `user` beside `sudo`.
- A native carrier uses the user's direct credential where one applies, otherwise its protocol's default resolved to the direct account. It never replays a shell chain. A command carrier uses the term's runner. Placement follows the term's order. A refused direct login, ftp's and root's included, ends the call.

The table's rows are the kinds of user (the host's login; root; a declared user with a credential for the protocol; one with a chain; one with no credential that applies; an undeclared user), by where the call is (free; on a held handle; on a one-client line in use), by the protocol (the term's; the carrier's), by what the call needs. A new kind of user is a row of this table, never a row per verb.

**Today.** SSH `exec` and named opens can authenticate directly. Other pooled opens switch, and a console's `exec` can switch in place. On Unix, `run(user=)` for a user reached by a switch uses `as_user`. A Unix interactive login replays chains with the existing direct login and refuses another direct login. For an explicit user, Unix transfers other than ftp test for a direct SSH credential. Root falls back to elevation after a refused direct login. Users without a direct credential, users with a chain included, take the elevated path. ftp refuses `user=` (`host/session.py:8136-8169`, `:9414-9435`; `host/unix_host.py:1138-1169`, `:1221-1230`, `:1329-1338`, `:1393-1405`, `:1499-1512`; `host/host.py:3021-3045`; `host/elevated_transfer.py:141-182`).

**Built by.** Step 8. **Checked in 3s.** The whole table of today's outcomes, with its exceptions and the differential comparisons, is written from the record, and each cell where today's outcome differs from the order is listed as a planned change. This clause gives the order; the table waits for the record.

## 7. Setup order, cancellation, and the bytes left unread

**Rule.**

1. **One sequence opens a session, with only the steps that apply:** authenticate where the route requires it; confirm a framed landing; replay the planned hops, each with the full scoped credential of the account it is made by; switch to the user, before the ordinary setup; run the session setup hook; then confirm the target frame afresh. A raw landing permits only the hook's bootstrap I/O until a frame is entered. A transition that needs a shell before one exists is refused. A direct bridge with no frame performs no artificial handshake.
2. **A switched pooled session** has its identity proven and marked after setup, where the host supports it. Every reuse is guarded. A switched session is never kept unguarded.
3. **The undo.** Each completed hop is recorded at once. The completed prefix is undone in reverse, with the full scoped credentials, also when the entry was cancelled, and only on the original live session. It is shielded from cancellation and bounded by the teardown deadline. If the proof of the undo fails, the session is invalidated; it is never left "probably the old user". What a console shell that survives a close does with hops made without a block is #1388.
4. **A cancelled open** leaves nothing half open: each step is complete or undone, and what was opened is closed before the cancellation goes on. A close that races an open leaves no orphan. No step runs on a session whose host was closed meanwhile. A session that did not finish the sequence never enters a pool and is never handed to a caller.
5. **A cancelled hold** is cleaned up by its holder before it is released: a running command is stopped (clause 4, rule 8), a stage's cleanup attempted, a listener reaped, an application left or its session discarded, a transition undone. The cleanup is bounded; past the bound the thing is marked unusable and discarded. The cancellation goes on after the cleanup, and no result is made up for it.
6. **Bytes left unread.** The output pending for a command is captured before an interrupt is sent, so a timeout's result keeps it. A recovery consumes only its own traffic, up to its confirmation. Bytes beyond the match are passed once to the next reader. A bridge logs and shows its prelude before it starts its pumps. No byte is delivered twice and none is dropped.
7. **Settings.** An isolated `exec` on a shared line is restored to the settings it started with, and a pooled one to its baseline. A session keeps its settings between turns. A terminal that survives is restored at an orderly close. At a hand-over to a person, the landing's and the target's restores that apply are used, the embedded one last and unframed. The bridge never suppresses the person's history.

**Today.** Hop replay has three implementations: default and named openings share the manager's (`host/session.py:8175-8222`, `:8382-8404`, `:8938-8949`, `:9387-9443`), and both copies in the bridge lose the full credential of the via account (`host/interact.py:648-651`, `:724-732`; #736). A successful switch returns its completed hops for the reverse undo; a cancelled entry can lose the completed prefix (#1696) (`host/login_proxy.py:925-934`, `:974-978`; `host/session.py:6175-6218`). The stop is bounded and shielded (`host/session.py:3686-3724`); pending output and residual bytes are handled in `host/session.py:3431-3442`, `:4617-4629` and `host/interact.py:786-807`; the restores in `host/session.py:1807-1825`, `:8803-8817` and `host/interact.py:625-630`, `:652-656`, `:684-691`. A raw landing and the frame entry after the hook are in `host/command_frame.py:2333-2347`, `host/session.py:2553-2564` and `host/session_setup.py:193-208`.

**Built by.** Step 8 (the one sequence), step 4 (rules 4 to 7). **Checked in 3s.** For each opening in the record: the order of its steps. For each cancelled case: what was left behind.

## 8. `as_user()`: the maintainer's decision

**Today.** On POSIX hosts, entering the block switches the default session, and the exit attempts the undo on that same live session. Each switch holds a turn; the body of the block holds none. So other calls that use that identity can observe the switch; calls with an explicit user, and independent handles, need not. Containers already bind identity to the task and reuse a channel per user. A block on a handle switches that handle (`host/privilege.py:879-918`; `host/docker_host.py:1370-1387`, `:1449-1477`; `host/session.py:6146-6229`).

**The three ways it could work.** These concern a host's `as_user()`. A handle's own `as_user()` switches that handle and covers its calls, in every one of them.

| | A. The host's (today, on POSIX hosts) | B. The task's, on its own session | C. The task's, reserving the shared session |
|---|---|---|---|
| Who is switched | Every caller that uses the default identity | Only the task that entered the block and the tasks it starts inside | The same as B |
| When | At entry | When a call inside first needs it | When a call inside first needs it |
| Where the block's `run` goes | The shared session | A session the block owns, as the user, by clause 6 | The shared session, reserved until the undo |
| Where it starts from | The shared shell, with directory and environment as the transition leaves them | A separate shell | The shared shell, as A |
| Other tasks meanwhile | Can run as the wrong user | Unaffected | Wait until the block ends |

In all three, state persists between compatible `run` calls on the same live shell, and none promises state across a fresh login, a change of mode, a failed session or an isolated `exec`.

The choice of when to switch concerns users reached by a transition. Where a fresh direct login is available, every option follows clause 6. The hold of a switch in a block (clause 4, rule 5) applies to a switch made per call and to C; option A leaves the body of the block unreserved.

**Proposal.** B where the host can open another session, and C on a line that serves one client, where there is no other session to open. A user is then a property of the work, not of the host, which is what clause 2 needs: a call's user is fixed before its concurrent work starts (ruled 2026-12-08). Under C, the block reserves the shared line from its first use through the undo; calls inside the reservation still take turns; a child task that outlives the block loses the reservation; a nested call that conflicts is refused before it can wait on itself; and lifetimes that overlap incompatibly on one line are refused explicitly. Under B and C alike, a named session opened in the block keeps the user it was opened with after the block. A `login` inside the block takes the user it names explicitly, otherwise the block's user; on a single line that is already reserved it borrows that line for the bridge, without a second login, and returns it under the same reservation if it is still usable.

**Decided (maintainer, 2026-12-31).** The proposal: B where the host can open another session, and C on a line that serves one client ("C is definitely needed in cases where you have a single session that all users or all sessions must share"). He added what "its own session" must mean. A block is, conceptually, a switch of user; "I wouldn't necessarily want a separate network connection for each one"; it should "just use the existing network connection"; and a separate network connection is for the cases where the user "cannot be accessed as that current user". So the session a block owns is the first of these that the host offers:

1. another shell on the connection otto already has, where the transport carries more than one (a channel of the ssh connection), with the transition typed in it. No connection is opened and nobody logs in again. A pooled session is opened this way today;
2. where the transport carries one shell per connection and the host accepts another (telnet), another connection as the host's login, with the transition typed in it, as the pool opens one today;
3. a connection as the user themselves, where clause 6 gets in by a login of theirs, or where no transition from the account the existing connection is at reaches them.

Whichever it is, a block never opens a connection for each call. Its shell is opened when a call inside first needs it, serves every compatible call of the block, and is closed or given back when the block ends. A connection as a user, once opened, is one per host and user: blocks, calls and transfers for that user share it, each with a shell of its own where the transport carries more than one.

**The order stands (maintainer, 2026-12-31: "as_user should stay as it was. No change.").** The question put to him was a user who has a login credential of their own for the protocol and declares no chain: December's order (clause 6, step 2; his, 2026-12-08) gets in as them directly for every operation, which on ssh is a connection as them, while a switch on the existing connection first would have changed that order inside a block. He kept the order. So a block and a call with `user=` reach a user the same way: by a login of theirs where they have one, with one connection per host and user as bounded above, and otherwise by a transition in a shell on the connection otto already has. The author reads "as it was" as December's order, in answer to that question, and not as a return to option A; the reading was put to him in the same exchange.

**What it changes.** Each of these has to be accounted for, and the record names the rows: errors that move from entry to first use; `current_user`; what other tasks see; blocking (under C); shared shell state; a container's reuse of channels per user; the block's password becoming the one answer used by every operation inside that needs it; refusals of a direct login; the identity and the persistence of named sessions and application shells opened in the block; refusals for want of a terminal; interactive login; and a transfer's identity, paths and permissions.

**`switch_user()`** is settled by the December design as the host's: on POSIX hosts it changes the kept session's identity; on a container it selects the default channel until a close, a rebuild or another switch; named handles that exist keep their identity. Its documentation does not warn about concurrent use today, and must (`host/privilege.py:810-830`, `host/docker_host.py:1406-1425`).

**Built by.** Step 8. **Checked in 3s.** The record names the rows that change under B and C; it cannot choose the trade.

## 9. Admission

**Rule.**

1. Every incompatibility that can be decided without the host is refused before contact, also under a dry run.
2. Bounded preflight measurements, and the preparation of a stage, are permitted before the requested work or payload.
3. Before carriage, otto becomes each account the plan names. Admission also checks: the capacity needed at once across the whole route; the stage's trust and its hand-off; every view of each path; the file modes asked for.
4. It tells apart a missing means, an incompatible means, a rejected credential and a connection failure.
5. What fails after admission, cleanup included, keeps its actual outcome. A cancellation goes on after the bounded cleanup. The public shapes of the failures await #2031 where they apply.
6. It reads facts and needs ("one client", "a control channel beside a foreground job"), never the name of a connection type or of a backend.
7. A refusal has a stable reason code and a common base that keeps today's catchable types. The refusal that was observed is recorded apart from the promise and the verdict. Its class is December's: `cannot` cites a measured limitation; `ruled` cites the reason, the date and the ruling; `not built` gives the reason and an open issue; `unclassified` has a pin that only falls and awaits a ruling, and step 8 leaves none. Independently of that, each behaviour and route promises one of the main design's five: works, refuses, the device cannot, does not apply, or not covered yet with its reason. An observed refusal can fail a promise to work.

**Today.** A console with netcat can already fail while the menu is resolved or overridden (`host/capability.py:111-134`, `run_context.py:290-298`). The backend's guard tests a supplied user against the login target, and elevated transfers have separate checks (`host/unix_host.py:891-894`, `:955-985`; `host/elevated_transfer.py:310-317`, `:394-424`). The terminal refusal includes the mode resolver and the test that is `exec`'s own (`host/host.py:3555-3597`).

**Built by.** Step 4(b) provides the reason codes and the common base; steps 7 and 8 complete the call's facts and the classification. **Checked in 3s.** For each refusal in the record: whether anything was typed or carried before it, and whether that was a permitted preflight.

## 10. What a project registers, and what it gets

**Rule.** Adding any of these needs no edit to a central switch and no row per verb. What a project gets depends on its facts: a device with no accounts gets no users, and a line that serves one client gets no second independent connection, though it may support nested sessions.

| A project adds | It supplies | It gets |
|---|---|---|
| A connection type | A term driver: its facts (the realm of its accounts, whether it authenticates, the terminal modes, clients and channels it has at once, whether it dials the host's own address); how to open a route; unread bytes; terminal operations; the route's lifetime; what a stop does | Sessions, commands, named sessions, application shells and `login`, as far as its facts allow; transitions; command carriers; the standard refusals |
| A transfer backend | Carriage: its protocol and realm; a file client, or a need for commands; what it needs at once; whether its direct write meets the placement contract; its stage and path mapping | The user, placement, permission checks, cleanup and the common result |
| A login proxy | The lines to type, the prompts and the undo; where it changes the namespace, its stage mapping | The full credential at every entry, the proof of identity, the bounded wait, the undo, and use by commands, `login` and placement |
| A landing frame or command frame | Its dialect, its begin and end records, whether it reports an exit status, its restore step. A raw landing supplies no command records | The result mapping, and otto's frame hidden at every level |
| An elevation method | What it needs, its proof and its undo | Use by every operation through the planner |
| A session setup hook | What to run once per opening | Its place in the one sequence (clause 7), on a handle that refuses re-entry into the opening host |
| A host class | How it is built, which parts it has, its declared limits; a class that overrides `exec` answers for the user its override is handed | Every operation, the identity and session rules, conformance, and its verbs on the command line at two levels |

**Old registrations.**

- Registration is extended compatibly. `register_term_backend` keeps its signature.
- Step 4(a), which changes no outcome, preserves each behaviour that is selected by a name today, while keeping the replacement's own `host_families`, `authenticates`, `dials_host`, factory and overrides. Protocol scope and facts that depend on options are preserved. The differential coverage includes replacements and new names.
- Step 4 inventories what depends on a connection's name today: credential selection, protocol mappings, open and release budgets, retry, pooling, session mode, command sizing, login, survey, menus and overrides, forwarding, link protection, Docker eligibility and completion.
- The overrides `_shares_one_line`, `_idle_exec_sessions_kept` and `_plans_plain_exec` are preserved or explicitly migrated.
- Removing the temporary adapters in step 10 leaves existing public registrations usable.

**Today.** A manager under a new name builds, but the stock remote session dispatch rejects it; a replacement under a stock name keeps dispatch (`host/connections.py:2096-2164`, `host/session.py:8578-8669`). An overwrite replaces the metadata (`host/connections.py:2134-2150`). Sites that depend on a name: `host/specs.py:242`, `host/capability.py:381`, `host/survey/engine.py:778`, `host/connections.py:876-925`, `:953-1065`, `host/transfer/registry.py:273-284`, `host/telnet.py:388-444`, `host/session.py:7930-7976`, `host/transfer/unix_base.py:143`, `link/protect.py:221-345`, `docker/observe.py:557`, `cli/remote_completion.py:226`; the lint list has the comparisons (`scripts/shrinking_rules_baseline.txt`).

**Built by.** Step 4 (connection types), step 7 (transfer backends), step 8 (proxies, elevation), step 10 (published). **Checked in 3s.** The hostless stand-in connection type under a new name (main design 7.6, step 1(c)): what it lacks today is the list of what step 4 must give it.

## 11. The terminal contract

**Rule.**

1. **The opening fixes whether a terminal is attached.** Compatible default sessions keep separate state per mode. Another session is never substituted for a held handle.
2. **Three requests:** true, false and unset. Unset is never itself refused. A user's `exec` prefers a terminal; otto's own `exec` chooses by need. The documented exceptions per entry stay until they are ruled on, and 3s writes the table of what unset means per entry and route from the record.
3. **Input.** An isolated `exec` receives the end of input unless the caller's `expects` need stdin. An elevation can read from a separate descriptor. SSH without a terminal refuses switches, sudo and an `exec` with `expects`, and is not available with a proxy or a setup hook today. Local pipes support answers to prompts. A kept shell's input is never closed to signal the end of one command's input.
4. **Echo and secrets.** Echo is measured, and echo that is unknown or remains is accounted for. A framed answer is gated on a complete, authentic begin record, never on echoed text. A sudo prompt is fresh for each use, and a credential is answered at most once. Login and switch use their own proofs of the prompt, and the measured flush precaution where it is needed. Secrets stay wrapped and unlogged.
5. **Settings** follow clause 7, rule 7.
6. **Nesting.** Each level has its own prompt, and a shell level its own frame. An application level has no frame, and only the frame below it can supply its exit status. `starts`, a failed launch, a broken state, interrupt and the return to the enclosing level keep their behaviour.
7. **Hand-over to a person** (`login`): the prelude first; the window size forwarded only on routes that support it (an embedded login sends none); Zephyr leaves by the escape with no logout; a console's logout follows the configured policy. Its behaviour stays as it is.

**Today.** `host/host.py:315-337`, `:3333-3362`, `:3555-3597` (the modes and the refusals); `host/session.py:7930-8006` (session mode per term), `:2486-2493`, `:4265-4277`, `:4390-4409` (echo and the gate on the begin record); `host/privilege.py:594-615` and `host/secret_wire.py:28-64` (the prompt and the wrapped secret); `host/command_frame.py:1492-1506` (end of input); `host/app_shell.py:1085-1099`, `:1125-1197`; `host/embedded_host.py:441-468`; `host/host.py:2733-2749`. The defaults differ by entry and kind of host (`host/local_host.py:225-265`, `host/docker_host.py:1226-1255`, `host/unix_host.py:1271-1300`).

**Built by.** Step 4 (rules 1 to 3, 5, 6), step 8 (rule 4 for every way in, and the gaps: local, application shell, hooked and proxied sessions). **Checked in 3s.** The combinations of unset, true and false across users, hooks, proxies, handles, `expects` and otto's own commands.

## 12. What the steps build against before layer 3 is built

The main design builds the route and the session core (step 4) before identity (step 8), the reverse of December's order. So until step 8, "layer 3" is today's code behind interfaces that do not change afterwards. This clause is also the shared interface of steps 4, 5 and 6 that the main design's section 9 asks for.

**Rule.**

1. **Interfaces first, layer 3's implementation last.** Step 4 introduces the Session part of the plan (clause 2) as a value, the session request, and one function of the session core that serves it. Each of today's sites that decide identity (clause 2, "Today") fills that request through a thin adapter, until step 8 replaces them with the planner. The fixes of step 4(b) are therefore made once, behind the request, and not once per site.
2. **The runner.** Step 7's placement, `~` and stage code calls one function for "run this as user U" (layer 3's runner) and one for the account facts. Until step 8, today's logic is behind them, and the runner at first preserves which commands use `run_own` and which use `exec_own`. Routing every transfer command through a project's public `exec` is an observable change, landed apart from the move. Step 8 replaces what is behind the two functions and not their callers.
3. **The adapters are temporary.** Until step 8 they also supply the resolved user and the execution choices that the public device step needs. Each is listed where it is added, and step 8 removes it, or step 10 at the latest.
4. **What the channel returns.** Step 4(a) introduces an internal command outcome with: the command; the output; the diagnostic; how it ended, and the cause; the producer's evidence that the command completed (yes, no, or not stated); the frame's reading of the status; and a stop's outcome where there is one. A device's statuses and a process's signals stay distinct. One function maps the outcome to today's `CommandResult`, unchanged, proven differentially. The same mapping accepts outcomes made above the channel, for an exhausted budget and for a dry run, and preserves the dry run's host and its unreadable measurements. Parsing follows the mapping. Step 5 completes the outcome and changes the mapping, the frames' production and decoding, the readers, the stopping of a container and exact output, in the order of the main design's 5.7 and section 9.
5. **A stop's outcome.** The session core owns the stop, through any disposal that is needed to finish it. It records recovery, unusability or an unknown remote end from the evidence it has, independently of the decision to keep the session. The operation need not act on it. A cancellation and a refused password go on after the cleanup with no command result.
6. **The public step of `run` and `exec`** (the main design's 5.8, step 6) receives the resolved work user and the session request. A whole `exec` override answers for the user it is handed. The stock wrapper keeps validation, the dry run, locking and cleanup. The executor takes the turn from the session core and checks the session's identity again there: a temporary switch made for one call never supplies another caller's default user. The elevation probe, the switch, the command sequence and the undo share one turn. The synchronous decision of the mode stays available to planning and to command sizing.
7. **No further addition.** The additions that the December design left to its landings 5 and 6 are not written as documents. Step 4 settles compatibility for overrides of `_shares_one_line`, `_idle_exec_sessions_kept` and `_plans_plain_exec`. Step 7 specifies the confined ftp stage, the host-entry field that maps its paths, and the measured hand-over. Step 8 specifies how a connection opened as another user reaches the interactive bridge, and the local host's isolated execution and placement as another user. Each of these decisions comes before the change that uses it, with the maintainer where it changes public behaviour.

**Today.** The overridable steps of `exec` are `_plans_plain_exec` and `_run_exec` (`host/host.py:3260-3265`). The result is built in `host/session.py`, and `host/host.py` chooses how a command runs.

**Built by.** Step 4 (rules 1, 4 and 5), step 6 (rule 6), step 7 (rule 2), step 8 (rule 3). **Checked in 3s.** The record gives, per entry, every field of today's result; the outcome of rule 4 must carry each of them.

## 13. What step 3s does with this document

| What | Where it stands |
|---|---|
| **Final now** | The corrected rules of ownership (clauses 1 to 5, 7, 9) and of the terminal (clause 11), the principles for stdin included; the selection order (clause 6); the registration contracts (clause 10) |
| **The maintainer's** | The scope of a block (clause 8), and the compatibility choices it leaves |
| **Waits for the record of 1(d)** | The lifetime and release of a container's reservation on a parent that serves one client, for `send` and `expect` and for calls outside a block; each holder's actual begin and end; when each refusal is made; the exceptions to the selection order and the differential comparisons; the traces of setup and of cancelled cases; how replacements behave; the terminal combinations |
| **Waits for the hostless stand-in of 1(c)** | Registration under a new name |
| **Needs a device** | Whether a line can nest a shell; what a stop does; capacity; a container's entry; how a terminal is really restored and handed back |

A contradiction between the record and a rule reopens the clause, with the record's rows, before step 4 is planned.

## 14. Calls the author made, and the maintainer's decision

**The maintainer's:** clause 8, the three ways `as_user()` could work. Decided 2026-12-31: B and C as proposed, with the existing connection used first, and December's order of getting in unchanged (clause 8).

**The author's calls, for the maintainer to check:**

1. A named session on a line that serves one client is a nested shell under an exclusive reservation where the device can nest, and stays refused where it cannot (clause 4, rule 6).
2. An application shell on such a line is the nested level itself and needs no shell around it (clause 4, rule 6).
3. Between hosts, holds that can conflict are acquired dependent before provider; this is not an invariant of today's code (clause 4, rule 3; see call 13).
4. A borrowed handle is itself revoked when its loan ends; today only the claim on the turn ends (clause 4, rule 7).
5. An unanswered measurement goes on with a provisional value only where the fact explicitly permits a safe one, marked as assumed, and never for a required proof, an identity or a home; otherwise the call fails with the fact named (clause 5, rule 3).
6. A `login` inside a block borrows the line the block has reserved, without a second login (clause 8).
7. Layer 3's executor measures the carrying account's UID, and the placement code checks the staging directory's trust for each use (clause 3, rule 6).
8. Interfaces first: step 4 introduces the session request, and today's sites fill it through adapters until step 8 (clause 12, rules 1 to 3).
9. The channel returns an internal command outcome from step 4(a). Step 5 completes it and changes the mapping, the frames' production and decoding, the readers, the stopping of a container and exact output (clause 12, rules 4 and 5).
10. The public step of `run` and `exec` receives the resolved user and the session request; the stock wrapper keeps validation, the dry run, locking and cleanup (clause 12, rule 6).
11. Through a parent that serves one client, one `run` sequence of a container uses one container shell and leaves it afterwards unless a reservation keeps it, C's included; a named session, an application shell and a `login` reserve the parent's line; what `send` and `expect` need there is settled in step 3s (clause 4, rule 5).
12. The turn itself enforces that re-entered tasks type one at a time, and its release waits for one that is still running (clause 4, rule 2).
13. An acquisition that reverses the order for a provider's hold that the dependent needs is refused always; an independent channel alone is no inversion; and before any wait, a wait that would close a cycle of holds is refused (clause 4, rule 3).
14. The holder of a reservation is the context that opened it, those that inherit its live claim and every context that has used it; a call of theirs that it cannot serve is refused, and anyone else waits (clause 4, rule 4).
15. A login made for one call, or a temporary switch, keeps no state across calls. Containers with independent channels keep one per user. Clause 4 governs a parent that serves one client (clause 2).
16. A stage is handed across only by a proven private hand-over, through root today; one without root is measured before it is promised (clause 3, rule 7).
17. No further document is written for December's landings 5 and 6; steps 4, 7 and 8 each settle the named decisions before the change that uses them (clause 12, rule 7).

**Settled elsewhere, and not the author's calls:** a caller that waits for a line is not bounded by its command's timeout (the timeout starts at its turn, as documented); `switch_user()` is the host's (December); declarations and evidence stay apart (main design 5.2, 5.3 and 5.9), and the three verdicts on a declaration already exist; step 4(a) keeps every behaviour that a name selects, by the main design's rule for a move.
