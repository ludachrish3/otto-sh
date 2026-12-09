<!-- GENERATED FILE -- do not edit by hand.
     scripts/render_identity_page.py renders this from the identity record in
     tests/unit/host_record/record/. Run
     `uv run python -m scripts.render_identity_page` to regenerate it;
     tests/unit/docs/test_identity_page.py fails when it is stale. -->

# Acting as a user: a unix host on a console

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

- S1: login `alice`; has `sudo` (asks for a password) and `su` (`unix-console`)

## No user named

On the command line, `exec`: ran as `alice`; its steps: line login as `alice` → ran as `alice`. Python's `run`: ran as `alice`.

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | the setup | completed: line login as `alice` → ran as `alice` |
| `login` (CLI) | the setup | completed: line login as `alice` → interactive shell as `alice` |
| `run` (Python) | the setup | as `exec` |
| on a named session (Python) | the setup | {ref}`refused <users-refusal-13>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
| `AppShell` (Python) | the setup | {ref}`refused <users-refusal-13>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
| `AppShell` on a named session (Python) | the setup | {ref}`refused <users-refusal-13>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |

### Transfers

| Call | Setups | What otto did |
| --- | --- | --- |
| `put` over shell (CLI) | the setup | completed: line login as `alice` → `shell` carried as `alice` → ran as `alice` → file written as `alice` |
| `put` over scp (CLI) | the setup | backend not simulated |
| `put` over sftp (CLI) | the setup | backend not simulated |
| `put` over ftp (CLI) | the setup | backend not simulated |
| `get` over shell (CLI) | the setup | completed: line login as `alice` → ran as `alice` → `shell` carried as `alice` |
| `get` over scp (CLI) | the setup | backend not simulated |
| `get` over sftp (CLI) | the setup | backend not simulated |
| `get` over ftp (CLI) | the setup | backend not simulated |

## `alice`, the host's login

On the command line, `exec --user alice`: ran as that user; its steps: line login as `alice` → ran as `alice`. Python's `run`: ran as that user (by a route that will change: {ref}`B4 <users-break-4>`).

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | the setup | completed: line login as `alice` → ran as `alice` |
| `login` (CLI) | the setup | completed: line login as `alice` → interactive shell as `alice` |
| `run` (Python) | the setup | completed today: line login as `alice` → gave `alice`'s declared password → `su` to `alice` → ran as `alice`; breaks {ref}`B4 <users-break-4>` (ends the same once fixed) |
| on a named session (Python) | the setup | {ref}`refused <users-refusal-13>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
| `AppShell` (Python) | the setup | {ref}`refused <users-refusal-13>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
| `AppShell` on a named session (Python) | the setup | {ref}`refused <users-refusal-13>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |

#### With `sudo`

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` | the setup | completed today: line login as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root`; breaks {ref}`B14 <users-break-14>` (a different result once fixed) |
| `run` | the setup | completed today: line login as `alice` → gave `alice`'s declared password → `su` to `alice` → `sudo` to `root` → ran as `root` → ran as `alice`; breaks {ref}`B4 <users-break-4>` (a different result once fixed), {ref}`B14 <users-break-14>` (a different result once fixed) |

### Transfers

| Call | Setups | What otto did |
| --- | --- | --- |
| `put` over shell (CLI) | the setup | completed: line login as `alice` → `shell` carried as `alice` → ran as `alice` → file written as `alice` |
| `put` over scp (CLI) | the setup | backend not simulated |
| `put` over sftp (CLI) | the setup | backend not simulated |
| `put` over ftp (CLI) | the setup | backend not simulated |
| `get` over shell (CLI) | the setup | completed: line login as `alice` → ran as `alice` → `shell` carried as `alice` |
| `get` over scp (CLI) | the setup | backend not simulated |
| `get` over sftp (CLI) | the setup | backend not simulated |
| `get` over ftp (CLI) | the setup | backend not simulated |

## `bob`, a credential of their own

On the command line, `exec --user bob`: ran as that user; its steps: line login as `alice` → gave `bob`'s declared password → `su` to `bob` → ran as `bob`. Python's `run`: ran as that user.

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | the setup | completed: line login as `alice` → gave `bob`'s declared password → `su` to `bob` → ran as `bob` |
| `login` (CLI) | the setup | {ref}`refused <users-refusal-18>` today; breaks {ref}`B17 <users-break-17>` (works once fixed) |
| `run` (Python) | the setup | as `exec` |
| on a named session (Python) | the setup | {ref}`refused <users-refusal-13>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
| `AppShell` (Python) | the setup | {ref}`refused <users-refusal-13>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
| `AppShell` on a named session (Python) | the setup | {ref}`refused <users-refusal-13>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |

#### Inside `as_user()`

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` | the setup | completed: line login as `alice` → gave `bob`'s declared password → `su` to `bob` → ran as `bob` |
| `login` | the setup | completed today: line login as `alice` → gave `bob`'s declared password → `su` to `bob` → interactive shell as `alice`; breaks {ref}`B16 <users-break-16>` (a different result once fixed) |
| `run` | the setup | as `exec` |

#### With `sudo`

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` | the setup | failed after an attempt: line login as `alice` → gave `bob`'s declared password → `su` to `bob` → `sudo` refused (password) |
| `run` | the setup | failed: line login as `alice` → gave `bob`'s declared password → `su` to `bob` → `sudo` refused (password) |

### Transfers

| Call | Setups | What otto did |
| --- | --- | --- |
| `put` over shell (CLI) | the setup | {ref}`refused <users-refusal-31>` today; breaks {ref}`B22 <users-break-22>` (works once fixed) |
| `put` over scp (CLI) | the setup | backend not simulated |
| `put` over sftp (CLI) | the setup | backend not simulated |
| `put` over ftp (CLI) | the setup | backend not simulated |
| `get` over shell (CLI) | the setup | {ref}`refused <users-refusal-31>` today; breaks {ref}`B22 <users-break-22>` (works once fixed) |
| `get` over scp (CLI) | the setup | backend not simulated |
| `get` over sftp (CLI) | the setup | backend not simulated |
| `get` over ftp (CLI) | the setup | backend not simulated |

#### Inside `as_user()`

| Call | Setups | What otto did |
| --- | --- | --- |
| `put` over shell | the setup | completed: line login as `alice` → gave `bob`'s declared password → `su` to `bob` → `shell` carried as `bob` → ran as `bob` → file written as `bob` |
| `put` over scp | the setup | backend not simulated |
| `put` over sftp | the setup | backend not simulated |
| `put` over ftp | the setup | backend not simulated |
| `get` over shell | the setup | completed: line login as `alice` → gave `bob`'s declared password → `su` to `bob` → ran as `bob` → `shell` carried as `bob` |
| `get` over scp | the setup | backend not simulated |
| `get` over sftp | the setup | backend not simulated |
| `get` over ftp | the setup | backend not simulated |

## `sudo`, no user named

On the command line, `exec --sudo`: ran as `alice` today; breaks {ref}`B14 <users-break-14>` (a different result once fixed); its steps: line login as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root`. Python's `run`: ran as `alice` today; breaks {ref}`B14 <users-break-14>` (a different result once fixed).

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | the setup | completed today: line login as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root`; breaks {ref}`B14 <users-break-14>` (a different result once fixed) |
| `run` (Python) | the setup | completed today: line login as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → ran as `alice`; breaks {ref}`B14 <users-break-14>` (a different result once fixed) |
| on a named session (Python) | the setup | no such option |

## `switch_user()` with no user (root)

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| on a named session (Python) | the setup | {ref}`refused <users-refusal-13>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
