# A session name is one session at a time (#1589, #1273)

Approved 2026-12-06.

## Why

`host.open_session("aux")` under a name that is already open hands the second
caller the first caller's session. Either holder's `close()`, or the end of
either `async with` block, closes it for both. When the first session is dead,
the name is given to a new session, and the first handle's later `close()`
removes the new session's registry entry (#1273), so `host.close()` no longer
closes it.

Neither is something a caller intends, and neither holder is told.

## Goals

- No user path closes or replaces another holder's session by reusing its name.
- The refusal tells a caller who holds no handle how to get out of it.
- One rule, decided at one site.

## Non-goals

- A get-or-create option, or a lookup of a session by name. Code that shares a
  session passes the handle.
- Reserving otto's internal name prefixes (#1706).
- An open that finishes after `host.close()` began (#1704).
- Reclaiming per-name locks (#1705).

## Approaches

1. **Refuse a live name, replace a dead one (chosen).** A dead session cannot
   be used again, and opening its name again is the recovery the architecture
   page teaches and a bed test relies on.
2. Refuse every registered name until its holder closes it. One simpler rule,
   but recovery after a reboot then needs the old handle or `host.close()`.
3. Hand the second caller another handle to the same session. It needs a rule
   for who closes it; the issue calls it the messier path.

## The rules

1. **A live name is refused.** `SessionManager.open_session(name=...)` raises
   `SessionNameInUseError` (`OttoError`, `ValueError`; `otto.host.errors`) when
   the registry holds a live session of that name. Nothing is built or typed
   by the manager. The message starts with the host id, names the session, and
   says: close it before opening it again (its handle's `close()`, or
   `host.close()` when the handle is lost), or open this one under another
   name.
   - The check is one helper, called inside the per-name lock and once more
     just before the new session is registered. On the second call a refusal
     closes the session just built. The check before the lock is removed.
   - Option validation that runs before the check today still runs first.
   - `_refuse_other_user` and `_refuse_other_mode` are removed: every live
     name is refused, whatever user or terminal mode is asked.
2. **A dead name is replaced.** The dead entry's session is closed and a new
   session takes the name.
3. **A handle removes only its own entry.** `HostSession`'s one-argument
   `deregister` callback keeps its shape; the manager's callback knows which
   session it was made for and removes the entry only when the entry is still
   that session.
4. **A closed session never opens again.** `ShellSession` records that it was
   closed (by `close()`, by a replacing open, by `_abandon()`), and refuses to
   initialise after that: the transport is not reopened and no process is
   spawned. `HostSession` words the error: "session 'aux' is closed", and for
   a handle whose name was given to a newer session, that it was replaced and
   a new handle is needed. A session that is dead but not closed keeps today's
   "session is not alive" error; `HostSession` adds that a named session can be
   opened again by name.
5. **Dry run is unchanged.** A declined session is not registered, so a
   repeated name is not refused.

## What a 0.21.0 caller sees

Breaking (`feat(host)!`):

- Opening a live name raises instead of returning the existing session. Most
  likely hit: a named session opened without `async with` and never closed, on
  a host shared across tests; the next test's open of that name got the
  leftover session. The fix is `async with host.open_session(...)`, or closing
  the handle.
- Concurrent opens of one free name: one opens, the others are refused.

Not breaking, named in the commit:

- Using a handle after its `close()` raises on every transport. On ssh, docker
  and local hosts 0.21.0 quietly opened a new shell that skipped the user
  switch and the setup hook and that `host.close()` did not close.
- The other-user and other-mode refusals of a live name are now the one
  name-in-use error; it is still a `ValueError`.

## Docs

- `docs/extend/sessions.md`: a name is one session at a time; the refusal and
  the leaked-handle cause.
- `docs/architecture/subsystems/hosts.md`: the sentences that describe
  opening a name again.
- `docs/extend/dry-run-contract.md`: a dry run does not refuse a repeated name.
- `docs/extend/custom-host-classes.md`: an `open_session` override that does
  not call the base owns its own name rule.
- The `open_session` docstrings.

## Tests

Unit, in `tests/unit/host`:

- a live name is refused, naming host and session, and no transport is built;
- a nested `async with` of one name is refused and the outer session stays
  alive and registered;
- 30 concurrent opens of a free name: one session, 29 refusals; of a dead
  name: one replacement, the rest refused;
- a dead name is replaced; the stale handle's `close()` leaves the replacement
  registered and alive, and `close_all()` closes it;
- a name is free again after `close()`;
- a closed handle's `run`, `send` and `expect` raise and reopen nothing, on
  the ssh, telnet and local session fakes; a replaced handle's error says it
  was replaced;
- a second registration under a cleared lock is refused and its session closed;
- the exec pool still runs.

Bed, in `tests/integration/host`: the live refusal on a real host; the dead
name reopened, the stale close leaving the new session registered, and
`host.close()` closing it.

## Left to the builder

Where the closed flag lives in `ShellSession` and how `HostSession` learns it
was replaced; the exact wording of the messages within the rules above.
