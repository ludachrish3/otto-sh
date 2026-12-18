<!-- GENERATED FILE -- do not edit by hand.
     scripts/render_identity_page.py renders this from the identity record in
     tests/unit/host_record/record/. Run
     `uv run python -m scripts.render_identity_page` to regenerate it;
     tests/unit/docs/test_identity_page.py fails when it is stale. -->

# Acting as a user: a unix host over telnet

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

- S1: login `alice`; has `sudo` (asks for a password) and `su` (`unix-telnet`)

## No user named

On the command line, `exec`: ran as `alice`; its steps: line login as `alice` → ran as `alice`. Python's `run`: ran as `alice`.

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | the setup | completed: line login as `alice` → ran as `alice` |
| `login` (CLI) | the setup | completed: line login as `alice` → interactive shell as `alice` |
| `run` (Python) | the setup | as `exec` |
| on a named session (Python) | the setup | as `exec` |
| `AppShell` (Python) | the setup | completed: line login as `alice` → program as `alice` |
| `AppShell` on a named session (Python) | the setup | completed: line login as `alice` → program as `alice` |

### Transfers

| Call | Setups | What otto did |
| --- | --- | --- |
| `put` over ftp (CLI) | the setup | completed: `ftp` carried as `None` → `ftp` carried as `alice` → file written as `alice` |
| `put` over nc (CLI) | the setup | completed: `nc` carried as `alice` → line login as `alice` → ran as `alice` → file written as `alice` |
| `put` over shell (CLI) | the setup | completed: line login as `alice` → `shell` carried as `alice` → ran as `alice` → file written as `alice` |
| `put` over scp (CLI) | the setup | backend not simulated |
| `put` over sftp (CLI) | the setup | backend not simulated |
| `get` over ftp (CLI) | the setup | completed: `ftp` carried as `None` → `ftp` carried as `alice` |
| `get` over nc (CLI) | the setup | completed: `nc` carried as `alice` → line login as `alice` → ran as `alice` |
| `get` over shell (CLI) | the setup | completed: line login as `alice` → ran as `alice` → `shell` carried as `alice` |
| `get` over scp (CLI) | the setup | backend not simulated |
| `get` over sftp (CLI) | the setup | backend not simulated |

## `alice`, the host's login

On the command line, `exec --user alice`: ran as that user; its steps: line login as `alice` → ran as `alice`. Python's `run`: ran as that user (by a route that will change: {ref}`B4 <users-break-4>`).

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | the setup | completed: line login as `alice` → ran as `alice` |
| `login` (CLI) | the setup | completed: line login as `alice` → interactive shell as `alice` |
| `run` (Python) | the setup | completed today: line login as `alice` → gave `alice`'s declared password → `su` to `alice` → ran as `alice`; breaks {ref}`B4 <users-break-4>` (ends the same once fixed) |
| on a named session (Python) | the setup | completed today: line login as `alice` → gave `alice`'s declared password → `su` to `alice` → ran as `alice`; breaks {ref}`B4 <users-break-4>` (ends the same once fixed) |
| `AppShell` (Python) | the setup | completed: line login as `alice` → program as `alice` |
| `AppShell` on a named session (Python) | the setup | completed: line login as `alice` → program as `alice` |

#### With `sudo`

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` | the setup | completed today: line login as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root`; breaks {ref}`B14 <users-break-14>` (a different result once fixed) |
| `run` | the setup | completed today: line login as `alice` → gave `alice`'s declared password → `su` to `alice` → `sudo` to `root` → ran as `root` → ran as `alice`; breaks {ref}`B4 <users-break-4>` (a different result once fixed), {ref}`B14 <users-break-14>` (a different result once fixed) |

### Transfers

| Call | Setups | What otto did |
| --- | --- | --- |
| `put` over ftp (CLI) | the setup | {ref}`refused <users-refusal-26>` today; breaks {ref}`B21 <users-break-21>` (works once fixed) |
| `put` over nc (CLI) | the setup | completed: `nc` carried as `alice` → line login as `alice` → ran as `alice` → file written as `alice` |
| `put` over shell (CLI) | the setup | completed: line login as `alice` → `shell` carried as `alice` → ran as `alice` → file written as `alice` |
| `put` over scp (CLI) | the setup | backend not simulated |
| `put` over sftp (CLI) | the setup | backend not simulated |
| `get` over ftp (CLI) | the setup | {ref}`refused <users-refusal-25>` today; breaks {ref}`B21 <users-break-21>` (works once fixed) |
| `get` over nc (CLI) | the setup | completed: `nc` carried as `alice` → line login as `alice` → ran as `alice` |
| `get` over shell (CLI) | the setup | completed: line login as `alice` → ran as `alice` → `shell` carried as `alice` |
| `get` over scp (CLI) | the setup | backend not simulated |
| `get` over sftp (CLI) | the setup | backend not simulated |

## `bob`, a credential of their own

On the command line, `exec --user bob`: ran as that user (by a route that will change: {ref}`B5 <users-break-5>`); its steps: line login as `alice` → gave `bob`'s declared password → `su` to `bob` → ran as `bob`. Python's `run`: ran as that user (by a route that will change: {ref}`B5 <users-break-5>`).

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | the setup | completed today: line login as `alice` → gave `bob`'s declared password → `su` to `bob` → ran as `bob`; breaks {ref}`B5 <users-break-5>` (ends the same once fixed) |
| `login` (CLI) | the setup | {ref}`refused <users-refusal-18>` today; breaks {ref}`B17 <users-break-17>` (works once fixed) |
| `run` (Python) | the setup | as `exec` |
| on a named session (Python) | the setup | completed: line login as `alice` → gave `bob`'s declared password → `su` to `bob` → ran as `bob` |
| `AppShell` (Python) | the setup | completed today: line login as `alice` → gave `bob`'s declared password → `su` to `bob` → program as `bob`; breaks {ref}`B5 <users-break-5>` (ends the same once fixed) |
| `AppShell` on a named session (Python) | the setup | completed: line login as `alice` → gave `bob`'s declared password → `su` to `bob` → program as `bob` |

#### Inside `as_user()`

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` | the setup | completed today: line login as `alice` → gave `bob`'s declared password → `su` to `bob` → ran as `bob`; breaks {ref}`B5 <users-break-5>` (ends the same once fixed) |
| `login` | the setup | completed today: line login as `alice` → gave `bob`'s declared password → `su` to `bob` → interactive shell as `alice`; breaks {ref}`B5 <users-break-5>` (a different result once fixed), {ref}`B16 <users-break-16>` (a different result once fixed) |
| `run` | the setup | as `exec` |

#### With `sudo`

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` | the setup | failed after an attempt today: line login as `alice` → gave `bob`'s declared password → `su` to `bob` → `sudo` refused (password); breaks {ref}`B5 <users-break-5>` (ends the same once fixed) |
| `run` | the setup | failed today: line login as `alice` → gave `bob`'s declared password → `su` to `bob` → `sudo` refused (password); breaks {ref}`B5 <users-break-5>` (ends the same once fixed), {ref}`B24 <users-break-24>` (ends the same once fixed) |

### Transfers

| Call | Setups | What otto did |
| --- | --- | --- |
| `put` over ftp (CLI) | the setup | {ref}`refused <users-refusal-26>` today; breaks {ref}`B21 <users-break-21>` (works once fixed) |
| `put` over nc (CLI) | the setup | completed today: `nc` carried as `bob` → line login as `alice` → gave `bob`'s declared password → `su` to `bob` → ran as `bob` → file written as `bob`; breaks {ref}`B5 <users-break-5>` (ends the same once fixed) |
| `put` over shell (CLI) | the setup | completed today: line login as `alice` → gave `bob`'s declared password → `su` to `bob` → `shell` carried as `bob` → ran as `bob` → file written as `bob`; breaks {ref}`B5 <users-break-5>` (ends the same once fixed) |
| `put` over scp (CLI) | the setup | backend not simulated |
| `put` over sftp (CLI) | the setup | backend not simulated |
| `get` over ftp (CLI) | the setup | {ref}`refused <users-refusal-25>` today; breaks {ref}`B21 <users-break-21>` (works once fixed) |
| `get` over nc (CLI) | the setup | completed today: `nc` carried as `bob` → line login as `alice` → gave `bob`'s declared password → `su` to `bob` → ran as `bob`; breaks {ref}`B5 <users-break-5>` (ends the same once fixed) |
| `get` over shell (CLI) | the setup | completed today: line login as `alice` → gave `bob`'s declared password → `su` to `bob` → ran as `bob` → `shell` carried as `bob`; breaks {ref}`B5 <users-break-5>` (ends the same once fixed) |
| `get` over scp (CLI) | the setup | backend not simulated |
| `get` over sftp (CLI) | the setup | backend not simulated |

#### Inside `as_user()`

| Call | Setups | What otto did |
| --- | --- | --- |
| `put` over ftp | the setup | completed today: `ftp` carried as `None` → `ftp` carried as `alice` → line login as `alice` → gave `bob`'s declared password → `su` to `bob` → file written as `alice`; breaks {ref}`B5 <users-break-5>` (a different result once fixed), {ref}`B2 <users-break-2>` (a different result once fixed) |
| `put` over nc | the setup | completed today: `nc` carried as `bob` → line login as `alice` → gave `bob`'s declared password → `su` to `bob` → ran as `bob` → file written as `bob`; breaks {ref}`B5 <users-break-5>` (ends the same once fixed) |
| `put` over shell | the setup | completed today: line login as `alice` → gave `bob`'s declared password → `su` to `bob` → `shell` carried as `bob` → ran as `bob` → file written as `bob`; breaks {ref}`B5 <users-break-5>` (ends the same once fixed) |
| `put` over scp | the setup | backend not simulated |
| `put` over sftp | the setup | backend not simulated |
| `get` over ftp | the setup | failed today: `ftp` carried as `None` → `ftp` carried as `alice` → line login as `alice` → gave `bob`'s declared password → `su` to `bob`; breaks {ref}`B5 <users-break-5>` (works once fixed), {ref}`B2 <users-break-2>` (works once fixed) |
| `get` over nc | the setup | completed today: `nc` carried as `bob` → line login as `alice` → gave `bob`'s declared password → `su` to `bob` → ran as `bob`; breaks {ref}`B5 <users-break-5>` (ends the same once fixed) |
| `get` over shell | the setup | completed today: line login as `alice` → gave `bob`'s declared password → `su` to `bob` → ran as `bob` → `shell` carried as `bob`; breaks {ref}`B5 <users-break-5>` (ends the same once fixed) |
| `get` over scp | the setup | backend not simulated |
| `get` over sftp | the setup | backend not simulated |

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
| on a named session (Python) | the setup | failed after an attempt today: line login as `alice`; breaks {ref}`B8 <users-break-8>` (works once fixed) |
