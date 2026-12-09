<!-- GENERATED FILE -- do not edit by hand.
     scripts/render_identity_page.py renders this from the identity record in
     tests/unit/host_record/record/. Run
     `uv run python -m scripts.render_identity_page` to regenerate it;
     tests/unit/docs/test_identity_page.py fails when it is stale. -->

# Acting as a user: an embedded device over telnet

*Reference.*

```{important}
What otto did against simulated hosts, not yet measured on a real one: see
{ref}`what that means <users-stand-ins>`.
```

What otto did on this kind of host for each kind of user, and with no user named,
run against in-memory stand-ins for a host. How to read a
cell and the promise are on {doc}`../users`; what each break and refusal is, on
{doc}`breaks`.

## Setups

A setup is one way the runs configured this kind of host. S1 is the plain one,
which most readers want.

- S1: no accounts (`embedded-telnet`)

## No user named

On the command line, `exec`: ran as `(device shell)`; its steps: ran as `(device shell)`. Python's `run`: ran as `(device shell)`.

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | the setup | completed: ran as `(device shell)` |
| `login` (CLI) | the setup | {ref}`refused <users-refusal-16>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
| `run` (Python) | the setup | as `exec` |
| on a named session (Python) | the setup | as `exec` |
| `AppShell` (Python) | the setup | completed: program as `(device shell)` |
| `AppShell` on a named session (Python) | the setup | completed: program as `(device shell)` |

### Transfers

| Call | Setups | What otto did |
| --- | --- | --- |
| `put` over console (CLI) | the setup | completed: device shell write → device shell truncate |
| `get` over console (CLI) | the setup | completed: device shell read |

## `alice`, no credential

On the command line, `exec --user alice`: {ref}`refused: cannot be done on this host <users-refusal-2>`. Python's `run`: {ref}`refused: cannot be done on this host <users-refusal-2>`.

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | the setup | {ref}`refused: cannot be done on this host <users-refusal-2>` |
| `login` (CLI) | the setup | {ref}`refused <users-refusal-16>` today; breaks {ref}`B23 <users-break-23>` (refused once fixed) |
| `run` (Python) | the setup | as `exec` |
| on a named session (Python) | the setup | failed after an attempt today; breaks {ref}`B13 <users-break-13>` (refused once fixed) |
| `AppShell` (Python) | the setup | failed after an attempt today; breaks {ref}`B13 <users-break-13>` (refused once fixed) |
| `AppShell` on a named session (Python) | the setup | failed after an attempt today; breaks {ref}`B13 <users-break-13>` (refused once fixed) |

#### Inside `as_user()`

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` | the setup | {ref}`refused: undecided whether this stays <users-refusal-32>` |
| `login` | the setup | {ref}`refused: undecided whether this stays <users-refusal-32>` |
| `run` | the setup | as `exec` |

#### Inside `as_user()`, with a password

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` | the setup | {ref}`refused: undecided whether this stays <users-refusal-32>` |
| `run` | the setup | as `exec` |

### Transfers

| Call | Setups | What otto did |
| --- | --- | --- |
| `put` over console (CLI) | the setup | {ref}`refused: undecided whether this stays <users-refusal-33>` |
| `get` over console (CLI) | the setup | {ref}`refused: undecided whether this stays <users-refusal-34>` |

#### Inside `as_user()`

| Call | Setups | What otto did |
| --- | --- | --- |
| `put` over console | the setup | {ref}`refused: undecided whether this stays <users-refusal-32>` |
| `get` over console | the setup | {ref}`refused: undecided whether this stays <users-refusal-32>` |

#### Inside `as_user()`, with a password

| Call | Setups | What otto did |
| --- | --- | --- |
| `put` over console | the setup | {ref}`refused: undecided whether this stays <users-refusal-32>` |
| `get` over console | the setup | {ref}`refused: undecided whether this stays <users-refusal-32>` |

## `sudo`, no user named

On the command line, `exec --sudo`: {ref}`refused: cannot be done on this host <users-refusal-1>`. Python's `run`: {ref}`refused: cannot be done on this host <users-refusal-1>`.

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | the setup | {ref}`refused: cannot be done on this host <users-refusal-1>` |
| `run` (Python) | the setup | as `exec` |
| on a named session (Python) | the setup | no such option |

## `switch_user()` with no user (root)

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| on a named session (Python) | the setup | failed after an attempt today; breaks {ref}`B13 <users-break-13>` (refused once fixed) |
