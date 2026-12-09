<!-- GENERATED FILE -- do not edit by hand.
     scripts/render_identity_page.py renders this from the identity record in
     tests/unit/host_record/record/. Run
     `uv run python -m scripts.render_identity_page` to regenerate it;
     tests/unit/docs/test_identity_page.py fails when it is stale. -->

# Acting as a user: the local host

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

`put` and `get`: not simulated yet, so no table shows them.

- S1: login `carol`; has `sudo` (asks for a password) and `su` (`local`)

## No user named

On the command line, `exec`: ran as `carol`; its steps: local shell as `carol` → ran as `carol`. Python's `run`: ran as `carol`.

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | the setup | completed: local shell as `carol` → ran as `carol` |
| `login` (CLI) | the setup | {ref}`refused <users-refusal-17>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
| `run` (Python) | the setup | as `exec` |
| on a named session (Python) | the setup | as `exec` |
| `AppShell` (Python) | the setup | completed: local shell as `carol` → program as `carol` |
| `AppShell` on a named session (Python) | the setup | completed: local shell as `carol` → program as `carol` |

## `carol`, the host's login

On the command line, `exec --user carol`: ran as that user; its steps: local shell as `carol` → ran as `carol`. Python's `run`: ran as that user (by a route that will change: {ref}`B4 <users-break-4>`).

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | the setup | completed: local shell as `carol` → ran as `carol` |
| `login` (CLI) | the setup | {ref}`refused <users-refusal-17>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
| `run` (Python) | the setup | completed today: local shell as `carol` → gave `carol`'s declared password → `su` to `carol` → ran as `carol`; breaks {ref}`B4 <users-break-4>` (ends the same once fixed) |
| on a named session (Python) | the setup | completed today: local shell as `carol` → gave `carol`'s declared password → `su` to `carol` → ran as `carol`; breaks {ref}`B4 <users-break-4>` (ends the same once fixed) |
| `AppShell` (Python) | the setup | completed: local shell as `carol` → program as `carol` |
| `AppShell` on a named session (Python) | the setup | completed: local shell as `carol` → program as `carol` |

#### With `sudo`

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` | the setup | completed today: local shell as `carol` → gave `carol`'s declared password → `sudo` to `root` → ran as `root`; breaks {ref}`B14 <users-break-14>` (a different result once fixed) |
| `run` | the setup | completed today: local shell as `carol` → gave `carol`'s declared password → `su` to `carol` → `sudo` to `root` → ran as `root` → ran as `carol`; breaks {ref}`B4 <users-break-4>` (a different result once fixed), {ref}`B14 <users-break-14>` (a different result once fixed) |

## `bob`, a credential of their own

On the command line, `exec --user bob`: ran as that user; its steps: local shell as `carol` → gave `bob`'s declared password → `su` to `bob` → ran as `bob`. Python's `run`: ran as that user.

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | the setup | completed: local shell as `carol` → gave `bob`'s declared password → `su` to `bob` → ran as `bob` |
| `login` (CLI) | the setup | {ref}`refused <users-refusal-17>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
| `run` (Python) | the setup | as `exec` |
| on a named session (Python) | the setup | as `exec` |
| `AppShell` (Python) | the setup | completed: local shell as `carol` → gave `bob`'s declared password → `su` to `bob` → program as `bob` |
| `AppShell` on a named session (Python) | the setup | completed: local shell as `carol` → gave `bob`'s declared password → `su` to `bob` → program as `bob` |

#### Inside `as_user()`

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` | the setup | completed: local shell as `carol` → gave `bob`'s declared password → `su` to `bob` → ran as `bob` |
| `login` | the setup | failed after an attempt today: local shell as `carol` → gave `bob`'s declared password → `su` to `bob`; breaks {ref}`B23 <users-break-23>` (works once fixed) |
| `run` | the setup | as `exec` |

#### With `sudo`

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` | the setup | failed: local shell as `carol` → gave `bob`'s declared password → `su` to `bob` → `sudo` refused (password) |
| `run` | the setup | as `exec` |

## `sudo`, no user named

On the command line, `exec --sudo`: ran as `carol` today; breaks {ref}`B14 <users-break-14>` (a different result once fixed); its steps: local shell as `carol` → gave `carol`'s declared password → `sudo` to `root` → ran as `root`. Python's `run`: ran as `carol` today; breaks {ref}`B14 <users-break-14>` (a different result once fixed).

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | the setup | completed today: local shell as `carol` → gave `carol`'s declared password → `sudo` to `root` → ran as `root`; breaks {ref}`B14 <users-break-14>` (a different result once fixed) |
| `run` (Python) | the setup | completed today: local shell as `carol` → gave `carol`'s declared password → `sudo` to `root` → ran as `root` → ran as `carol`; breaks {ref}`B14 <users-break-14>` (a different result once fixed) |
| on a named session (Python) | the setup | no such option |

## `switch_user()` with no user (root)

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| on a named session (Python) | the setup | failed after an attempt today: local shell as `carol`; breaks {ref}`B8 <users-break-8>` (works once fixed) |
