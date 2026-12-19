# Identity and overrides

*Reference.*

Which user otto checks reservations as, and how to act as someone else with
`--holder`. To print the identity otto resolved, see {doc}`whoami`.

By default otto queries the backend using `getpass.getuser()` — i.e.
your shell login.  Pass `--holder` on the top-level callback to query
as someone else:

```bash
otto --holder alice test TestSmoke
otto --holder alice host router1 exec "uname -a"
```

When `--holder` is on the command line, otto prints a bold-magenta
banner before the command runs:

```text
[reservations] acting as alice (--holder)
```

The banner fires only in that one case.  On a normal run (no
`--holder`) there is no banner — you already know who you are.

## Username tab-completion

If your backend can enumerate its users, otto offers them as `--holder`
tab-completion values. A backend opts in by implementing the optional
[`SupportsUsernameCompletion`](../../api/reservations.rst) capability — a single
`list_usernames() -> list[str]` method. Otto detects it structurally; backends
that can't list users simply omit it and `--holder` still accepts free-form
input.

The values are kept in otto's completion cache for five minutes at a time.
A TAB answers from what is kept, and once they are older the cache's
background refresher asks the backend again; the first TAB, with nothing kept
yet, waits for that answer a couple of seconds at most. A backend that fails
to list users yields no suggestions rather than an error, and
`otto cache clear` drops what is kept.

Real situations where `--holder` is the right tool:

- A teammate has a shared rack booked under their name; you need to run
  a one-off `otto host` command against it without rebooking.
- Oncall takes over from someone else mid-incident; the booking is in
  the original person's name.
- A CI job needs to run against a rack booked under a service account.

If your process never hits these, you can just leave the flag alone —
otto will always operate as `$USER`.
