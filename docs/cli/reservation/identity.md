# Identity and overrides

*Reference.*

Which user otto checks reservations as, and how to act as someone else with
`--holder`. To print the identity otto resolved, see {doc}`whoami`.

## Synopsis

```text
otto --holder USERNAME <command> ...
```

`--holder` is a top-level option, so it goes before the command:

| Option | Type | Default | Description |
| ------ | ---- | ------- | ----------- |
| `--holder` | `USERNAME` | your login name | Check reservations as `USERNAME` instead of the current user. An empty value counts as not given. |

## Where the default name comes from

Without `--holder`, otto asks the backend about your login name. It takes the
first of the `LOGNAME`, `USER`, `LNAME` and `USERNAME` environment variables
that is set, then the account name of your user id, and `anon` if neither
names anyone. `whoami` reports this source as `$USER`, whichever of them
supplied the name. There is no setting or dedicated environment variable for
the identity: `--holder` is the only override.

## Acting as someone else

```console
$ otto --holder alice test TestSmoke
$ otto --holder alice host router1 exec "uname -a"
```

When `--holder` is given, otto logs one line before the command runs, in bold
magenta:

```text
INFO     [reservations] acting as 'alice' (--holder)
```

On a normal run, with no `--holder`, there is no such line: you already know
who you are.

Real situations where `--holder` is the right tool:

- A teammate has a shared rack booked under their name, and you need to run
  a one-off `otto host` command against it without rebooking.
- On-call takes over from someone else mid-incident, and the booking is in the
  original person's name.
- A CI job runs against a rack booked under a service account.

If your process never hits these, leave the option alone: otto then always
checks as you.

## Username tab-completion

If your backend can list its users, otto offers them as `--holder`
completion values. A backend opts in by implementing the optional
[`SupportsUsernameCompletion`](../../api/reservations.rst) capability, a single
`list_usernames() -> list[str]` method. otto detects it structurally. A backend
that cannot list users leaves it out, and `--holder` still accepts any name.

The values are cached like host ids, in otto's completion cache, cleared by a
change to the settings and by `otto cache clear`, except that the list lives
only 5 minutes rather than a day. A missing or expired cache is rebuilt by the
next TAB, or by a root `otto --help`, which asks the backend once. A backend
that fails to list users yields no suggestions rather than an error.

## See also

- {doc}`whoami`, to print the identity otto resolved.
- {doc}`check`, to check a lab as that identity.
- {doc}`../../extend/reservation-backends`, for the completion capability.
