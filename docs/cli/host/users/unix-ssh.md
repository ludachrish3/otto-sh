<!-- GENERATED FILE -- do not edit by hand.
     scripts/render_identity_page.py renders this from the identity record in
     tests/unit/host_record/record/. Run
     `uv run python -m scripts.render_identity_page` to regenerate it;
     tests/unit/docs/test_identity_page.py fails when it is stale. -->

# Acting as a user: a unix host over ssh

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

Each other setup varies one condition. A row says which it holds for: *every*
setup, *all but* some, or the ones it names.

- S1: login `alice`; has `sudo` (asks for a password) and `su` (`unix-ssh`)
- S2: login `carol` through `alice`; has `su`; the login cannot become root (`unix-ssh-proxied-login`)
- S3: login `alice`; has `sudo` (asks for a password) and `su`; a session setup hook (`unix-ssh-setup-hook`)
- S4: login `root`; has `sudo` (asks for a password) and `su` (`unix-ssh-login-is-root`)
- S5: login `alice`; has `sudo` (asks for a password) and `su`; a login proxy of its own (`sudo -i`) (`unix-ssh-custom-proxy`)
- S6: login `alice`; has `sudo` (asks for a password) and `su`; an `ftp` credential declared first (`unix-ssh-transfer-credential-first`)
- S7: login `alice`; has `sudo` (asks for a password) and `su`; `sudo`'s shell form declared (`unix-ssh-sudo-asks-shell`)
- S8: login `alice`; has `sudo` (asks for a password) and `su`; only `sudo -v` admitted, and declared (`unix-ssh-sudo-asks-validate`)
- S9: login `alice`; has `sudo` (asks for a password) and `su`; only `sudo -v` admitted, found by the probe (`unix-ssh-sudo-asks-probed`)
- S10: login `alice`; has `sudo` (does not ask) and `su` (`unix-ssh-sudo-silent`)
- S11: login `alice`; has `su`; the login cannot become root (`unix-ssh-su-only`)
- S12: login `alice`; has neither `sudo` nor `su`; the login cannot become root (`unix-ssh-no-elevation`)
- S13: login `alice`; `su` refuses the login's credential; has `sudo` (asks for a password) and `su`; the login cannot become root (`unix-ssh-login-without-password`)

## No user named

On the command line, `exec`: ran as `alice`; its steps: `ssh` login as `alice` → ran as `alice`. Python's `run`: ran as `alice`.

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | all but S2, S4 | completed: `ssh` login as `alice` → ran as `alice` |
| `exec` (CLI) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` |
| `exec` (CLI) | S4 | completed: `ssh` login as `root` → ran as `root` |
| `login` (CLI) | all but S2, S4 | completed: `ssh` login as `alice` → interactive shell as `alice` |
| `login` (CLI) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → interactive shell as `carol` |
| `login` (CLI) | S4 | completed: `ssh` login as `root` → interactive shell as `root` |
| `run` (Python) | every setup | as `exec` |
| on a named session (Python) | every setup | as `exec` |
| `AppShell` (Python) | all but S2, S3, S4 | completed: `ssh` login as `alice` → program as `alice` |
| `AppShell` (Python) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → program as `carol` |
| `AppShell` (Python) | S3 | completed: `ssh` login as `alice` → ran as `alice` → program as `alice` |
| `AppShell` (Python) | S4 | completed: `ssh` login as `root` → program as `root` |
| `AppShell` on a named session (Python) | all but S2, S3, S4 | completed: `ssh` login as `alice` → program as `alice` |
| `AppShell` on a named session (Python) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → program as `carol` |
| `AppShell` on a named session (Python) | S3 | completed: `ssh` login as `alice` → ran as `alice` → program as `alice` |
| `AppShell` on a named session (Python) | S4 | completed: `ssh` login as `root` → program as `root` |

### Transfers

| Call | Setups | What otto did |
| --- | --- | --- |
| `put` over scp (CLI) | all but S2, S3, S4 | completed: `ssh` login as `alice` → `scp` carried as `alice` → file written as `alice` |
| `put` over scp (CLI) | S2 | completed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `scp` carried as `alice` → file written as `alice`; breaks {ref}`B1 <users-break-1>` (refused once fixed) |
| `put` over scp (CLI) | S3 | completed: `ssh` login as `alice` → ran as `alice` → `scp` carried as `alice` → file written as `alice` |
| `put` over scp (CLI) | S4 | completed: `ssh` login as `root` → `scp` carried as `root` → file written as `root` |
| `put` over sftp (CLI) | all but S2, S4 | completed: `ssh` login as `alice` → `sftp` carried as `alice` → file written as `alice` |
| `put` over sftp (CLI) | S2 | completed today: `ssh` login as `alice` → `sftp` carried as `alice` → file written as `alice`; breaks {ref}`B1 <users-break-1>` (refused once fixed) |
| `put` over sftp (CLI) | S4 | completed: `ssh` login as `root` → `sftp` carried as `root` → file written as `root` |
| `put` over nc (CLI) | all but S2, S4 | completed: `ssh` login as `alice` → ran as `alice` → `nc` carried as `alice` → file written as `alice` |
| `put` over nc (CLI) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `nc` carried as `carol` → file written as `carol` |
| `put` over nc (CLI) | S4 | completed: `ssh` login as `root` → ran as `root` → `nc` carried as `root` → file written as `root` |
| `put` over shell (CLI) | all but S2, S3, S4 | completed: `ssh` login as `alice` → `shell` carried as `alice` → ran as `alice` → file written as `alice` |
| `put` over shell (CLI) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `shell` carried as `carol` → ran as `carol` → file written as `carol` |
| `put` over shell (CLI) | S3 | completed: `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → file written as `alice` |
| `put` over shell (CLI) | S4 | completed: `ssh` login as `root` → `shell` carried as `root` → ran as `root` → file written as `root` |
| `put` over ftp (CLI) | all but S6 | backend not simulated |
| `put` over ftp (CLI) | S6 | completed today: `ftp` carried as `None` → `ftp` carried as `ftpuser` → file written as `ftpuser`; breaks {ref}`B1 <users-break-1>` (a different result once fixed) |
| `get` over scp (CLI) | all but S2, S3, S4 | completed: `ssh` login as `alice` → `scp` carried as `alice` |
| `get` over scp (CLI) | S2 | failed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `scp` carried as `alice`; breaks {ref}`B1 <users-break-1>` (works once fixed) |
| `get` over scp (CLI) | S3 | completed: `ssh` login as `alice` → ran as `alice` → `scp` carried as `alice` |
| `get` over scp (CLI) | S4 | completed: `ssh` login as `root` → `scp` carried as `root` |
| `get` over sftp (CLI) | all but S2, S4 | completed: `ssh` login as `alice` → `sftp` carried as `alice` |
| `get` over sftp (CLI) | S2 | failed today: `ssh` login as `alice` → `sftp` carried as `alice`; breaks {ref}`B1 <users-break-1>` (works once fixed) |
| `get` over sftp (CLI) | S4 | completed: `ssh` login as `root` → `sftp` carried as `root` |
| `get` over nc (CLI) | all but S2, S4 | completed: `ssh` login as `alice` → ran as `alice` → `nc` carried as `alice` |
| `get` over nc (CLI) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `nc` carried as `carol` |
| `get` over nc (CLI) | S4 | completed: `ssh` login as `root` → ran as `root` → `nc` carried as `root` |
| `get` over shell (CLI) | all but S2, S4 | completed: `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` |
| `get` over shell (CLI) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `shell` carried as `carol` |
| `get` over shell (CLI) | S4 | completed: `ssh` login as `root` → ran as `root` → `shell` carried as `root` |
| `get` over ftp (CLI) | all but S6 | backend not simulated |
| `get` over ftp (CLI) | S6 | failed today: `ftp` carried as `None` → `ftp` carried as `ftpuser`; breaks {ref}`B1 <users-break-1>` (works once fixed) |

## `alice`, the host's login

On S2 the user is `carol`, the host's login, reached through `alice`.
On S4 the user is `root`, the host's login.
On S6 the user is `alice`, the host's login, which the host refuses for `ftp` and takes for `ssh` and `su`.
On S13 the user is `alice`, the host's login, which the host refuses for `su` and takes for `ssh`.

On the command line, `exec --user alice`: ran as that user; its steps: `ssh` login as `alice` → ran as `alice`. Python's `run`: ran as that user (by a route that will change: {ref}`B4 <users-break-4>`).

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | all but S2, S4 | completed: `ssh` login as `alice` → ran as `alice` |
| `exec` (CLI) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` |
| `exec` (CLI) | S4 | completed: `ssh` login as `root` → ran as `root` |
| `login` (CLI) | all but S2, S4 | completed: `ssh` login as `alice` → interactive shell as `alice` |
| `login` (CLI) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → interactive shell as `carol` |
| `login` (CLI) | S4 | completed: `ssh` login as `root` → interactive shell as `root` |
| `run` (Python) | all but S2, S3, S4, S12, S13 | completed today: `ssh` login as `alice` → gave `alice`'s declared password → `su` to `alice` → ran as `alice`; breaks {ref}`B4 <users-break-4>` (ends the same once fixed) |
| `run` (Python) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `alice`'s declared password → `su` to `alice` → ran as `carol` |
| `run` (Python) | S3 | completed today: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `su` to `alice`; breaks {ref}`B4 <users-break-4>` (ends the same once fixed) |
| `run` (Python) | S4 | completed today: `ssh` login as `root` → `su` to `root` → ran as `root`; breaks {ref}`B4 <users-break-4>` (ends the same once fixed) |
| `run` (Python) | S12 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B4 <users-break-4>` (works once fixed) |
| `run` (Python) | S13 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B4 <users-break-4>` (works once fixed) |
| on a named session (Python) | all but S2, S3, S4, S12, S13 | completed today: `ssh` login as `alice` → gave `alice`'s declared password → `su` to `alice` → ran as `alice`; breaks {ref}`B4 <users-break-4>` (ends the same once fixed) |
| on a named session (Python) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `alice`'s declared password → `su` to `alice` → ran as `carol` |
| on a named session (Python) | S3 | completed today: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `su` to `alice`; breaks {ref}`B4 <users-break-4>` (ends the same once fixed) |
| on a named session (Python) | S4 | completed today: `ssh` login as `root` → `su` to `root` → ran as `root`; breaks {ref}`B4 <users-break-4>` (ends the same once fixed) |
| on a named session (Python) | S12 | completed today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B4 <users-break-4>` (ends the same once fixed) |
| on a named session (Python) | S13 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B4 <users-break-4>` (works once fixed) |
| `AppShell` (Python) | all but S2, S3, S4 | completed: `ssh` login as `alice` → program as `alice` |
| `AppShell` (Python) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → program as `carol` |
| `AppShell` (Python) | S3 | completed: `ssh` login as `alice` → ran as `alice` → program as `alice` |
| `AppShell` (Python) | S4 | completed: `ssh` login as `root` → program as `root` |
| `AppShell` on a named session (Python) | all but S2, S3, S4 | completed: `ssh` login as `alice` → program as `alice` |
| `AppShell` on a named session (Python) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → program as `carol` |
| `AppShell` on a named session (Python) | S3 | completed: `ssh` login as `alice` → ran as `alice` → program as `alice` |
| `AppShell` on a named session (Python) | S4 | completed: `ssh` login as `root` → program as `root` |

#### With `sudo`

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` | S1, S5, S6, S7 | completed today: `ssh` login as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root`; breaks {ref}`B14 <users-break-14>` (a different result once fixed) |
| `exec` | S2 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers); breaks {ref}`B11 <users-break-11>` (refused once fixed) |
| `exec` | S3 | completed today: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root`; breaks {ref}`B14 <users-break-14>` (a different result once fixed) |
| `exec` | S4 | completed: `ssh` login as `root` → `sudo` to `root` → ran as `root` |
| `exec` | S8, S9 | completed today: `ssh` login as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → ran as `alice`; breaks {ref}`B14 <users-break-14>` (a different result once fixed) |
| `exec` | S10 | completed today: `ssh` login as `alice` → `sudo` to `root` → ran as `root`; breaks {ref}`B14 <users-break-14>` (a different result once fixed) |
| `exec` | S11 | failed today: `ssh` login as `alice` → gave a password otto was never handed → `su` to `root` refused (password); breaks {ref}`B24 <users-break-24>` (ends the same once fixed) |
| `exec` | S12 | failed after an attempt: `ssh` login as `alice` |
| `exec` | S13 | failed today: `ssh` login as `alice` → `sudo` refused (no password was provided); breaks {ref}`B11 <users-break-11>` (refused once fixed) |
| `run` | all but S2, S3, S4, S11, S12, S13 | completed today: `ssh` login as `alice` → gave `alice`'s declared password → `su` to `alice` → `sudo` to `root` → ran as `root` → ran as `alice`; breaks {ref}`B4 <users-break-4>` (a different result once fixed), {ref}`B14 <users-break-14>` (a different result once fixed) |
| `run` | S2 | failed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `alice`'s declared password → `su` to `alice` → `sudo` refused (not in sudoers); breaks {ref}`B11 <users-break-11>` (refused once fixed) |
| `run` | S3 | completed today: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `su` to `alice` → `sudo` to `root` → ran as `root`; breaks {ref}`B4 <users-break-4>` (a different result once fixed), {ref}`B14 <users-break-14>` (a different result once fixed) |
| `run` | S4 | completed today: `ssh` login as `root` → `su` to `root` → `sudo` to `root` → ran as `root`; breaks {ref}`B4 <users-break-4>` (ends the same once fixed) |
| `run` | S11 | failed today: `ssh` login as `alice` → gave `alice`'s declared password → `su` to `alice` → gave a password otto was never handed → `su` to `root` refused (password); breaks {ref}`B4 <users-break-4>` (ends the same once fixed), {ref}`B24 <users-break-24>` (ends the same once fixed) |
| `run` | S12, S13 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B4 <users-break-4>` (refused once fixed) |

### Transfers

| Call | Setups | What otto did |
| --- | --- | --- |
| `put` over scp (CLI) | all but S2, S3, S4 | completed: `ssh` login as `alice` → `scp` carried as `alice` → file written as `alice` |
| `put` over scp (CLI) | S2 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers); breaks {ref}`B4 <users-break-4>` (refused once fixed) |
| `put` over scp (CLI) | S3 | completed: `ssh` login as `alice` → ran as `alice` → `scp` carried as `alice` → file written as `alice` |
| `put` over scp (CLI) | S4 | completed: `ssh` login as `root` → `scp` carried as `root` → file written as `root` |
| `put` over sftp (CLI) | all but S2, S4 | completed: `ssh` login as `alice` → `sftp` carried as `alice` → file written as `alice` |
| `put` over sftp (CLI) | S2 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers); breaks {ref}`B4 <users-break-4>` (refused once fixed) |
| `put` over sftp (CLI) | S4 | completed: `ssh` login as `root` → `sftp` carried as `root` → file written as `root` |
| `put` over nc (CLI) | all but S2, S4 | completed: `ssh` login as `alice` → ran as `alice` → `nc` carried as `alice` → file written as `alice` |
| `put` over nc (CLI) | S2 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers); breaks {ref}`B4 <users-break-4>` (works once fixed) |
| `put` over nc (CLI) | S4 | completed: `ssh` login as `root` → ran as `root` → `nc` carried as `root` → file written as `root` |
| `put` over shell (CLI) | all but S2, S3, S4 | completed: `ssh` login as `alice` → `shell` carried as `alice` → ran as `alice` → file written as `alice` |
| `put` over shell (CLI) | S2 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers); breaks {ref}`B4 <users-break-4>` (works once fixed) |
| `put` over shell (CLI) | S3 | completed: `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → file written as `alice` |
| `put` over shell (CLI) | S4 | completed: `ssh` login as `root` → `shell` carried as `root` → ran as `root` → file written as `root` |
| `put` over ftp (CLI) | all but S6 | backend not simulated |
| `put` over ftp (CLI) | S6 | {ref}`refused <users-refusal-26>` today; breaks {ref}`B21 <users-break-21>` |
| `get` over scp (CLI) | all but S2, S3, S4 | completed: `ssh` login as `alice` → `scp` carried as `alice` |
| `get` over scp (CLI) | S2 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers); breaks {ref}`B4 <users-break-4>` (works once fixed) |
| `get` over scp (CLI) | S3 | completed: `ssh` login as `alice` → ran as `alice` → `scp` carried as `alice` |
| `get` over scp (CLI) | S4 | completed: `ssh` login as `root` → `scp` carried as `root` |
| `get` over sftp (CLI) | all but S2, S4 | completed: `ssh` login as `alice` → `sftp` carried as `alice` |
| `get` over sftp (CLI) | S2 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers); breaks {ref}`B4 <users-break-4>` (works once fixed) |
| `get` over sftp (CLI) | S4 | completed: `ssh` login as `root` → `sftp` carried as `root` |
| `get` over nc (CLI) | all but S2, S4 | completed: `ssh` login as `alice` → ran as `alice` → `nc` carried as `alice` |
| `get` over nc (CLI) | S2 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers); breaks {ref}`B4 <users-break-4>` (works once fixed) |
| `get` over nc (CLI) | S4 | completed: `ssh` login as `root` → ran as `root` → `nc` carried as `root` |
| `get` over shell (CLI) | all but S2, S4 | completed: `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` |
| `get` over shell (CLI) | S2 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers); breaks {ref}`B4 <users-break-4>` (works once fixed) |
| `get` over shell (CLI) | S4 | completed: `ssh` login as `root` → ran as `root` → `shell` carried as `root` |
| `get` over ftp (CLI) | all but S6 | backend not simulated |
| `get` over ftp (CLI) | S6 | {ref}`refused <users-refusal-25>` today; breaks {ref}`B21 <users-break-21>` |

## `bob`, a credential of their own

On S6 the user is `bob`, a credential of their own, which the host refuses for `ftp` and takes for `ssh` and `su`.

On the command line, `exec --user bob`: ran as that user; its steps: `ssh` login as `bob` → ran as `bob`. Python's `run`: ran as that user (by a route that will change: {ref}`B5 <users-break-5>`).

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | every setup | completed: `ssh` login as `bob` → ran as `bob` |
| `login` (CLI) | every setup | {ref}`refused <users-refusal-18>` today; breaks {ref}`B17 <users-break-17>` (works once fixed) |
| `run` (Python) | all but S2, S3, S4, S12 | completed today: `ssh` login as `alice` → gave `bob`'s declared password → `su` to `bob` → ran as `bob`; breaks {ref}`B5 <users-break-5>` (ends the same once fixed) |
| `run` (Python) | S2 | completed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `bob`'s declared password → `su` to `bob` → ran as `bob`; breaks {ref}`B5 <users-break-5>` (ends the same once fixed) |
| `run` (Python) | S3 | completed today: `ssh` login as `alice` → ran as `alice` → gave `bob`'s declared password → `su` to `bob` → ran as `bob`; breaks {ref}`B5 <users-break-5>` (ends the same once fixed) |
| `run` (Python) | S4 | completed today: `ssh` login as `root` → `su` to `bob` → ran as `bob`; breaks {ref}`B5 <users-break-5>` (ends the same once fixed) |
| `run` (Python) | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B5 <users-break-5>` (works once fixed) |
| on a named session (Python) | all but S2, S3, S4, S12 | completed: `ssh` login as `alice` → gave `bob`'s declared password → `su` to `bob` → ran as `bob` |
| on a named session (Python) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `bob`'s declared password → `su` to `bob` → ran as `bob` |
| on a named session (Python) | S3 | completed: `ssh` login as `alice` → ran as `alice` → gave `bob`'s declared password → `su` to `bob` → ran as `bob` |
| on a named session (Python) | S4 | completed: `ssh` login as `root` → `su` to `bob` → ran as `bob` |
| on a named session (Python) | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `AppShell` (Python) | all but S2, S3, S4, S12 | completed today: `ssh` login as `alice` → gave `bob`'s declared password → `su` to `bob` → program as `bob`; breaks {ref}`B5 <users-break-5>` (ends the same once fixed) |
| `AppShell` (Python) | S2 | completed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `bob`'s declared password → `su` to `bob` → program as `bob`; breaks {ref}`B5 <users-break-5>` (ends the same once fixed) |
| `AppShell` (Python) | S3 | completed today: `ssh` login as `alice` → ran as `alice` → gave `bob`'s declared password → `su` to `bob` → program as `bob`; breaks {ref}`B5 <users-break-5>` (ends the same once fixed) |
| `AppShell` (Python) | S4 | completed today: `ssh` login as `root` → `su` to `bob` → program as `bob`; breaks {ref}`B5 <users-break-5>` (ends the same once fixed) |
| `AppShell` (Python) | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B5 <users-break-5>` (works once fixed) |
| `AppShell` on a named session (Python) | all but S2, S3, S4, S12 | completed: `ssh` login as `alice` → gave `bob`'s declared password → `su` to `bob` → program as `bob` |
| `AppShell` on a named session (Python) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `bob`'s declared password → `su` to `bob` → program as `bob` |
| `AppShell` on a named session (Python) | S3 | completed: `ssh` login as `alice` → ran as `alice` → gave `bob`'s declared password → `su` to `bob` → program as `bob` |
| `AppShell` on a named session (Python) | S4 | completed: `ssh` login as `root` → `su` to `bob` → program as `bob` |
| `AppShell` on a named session (Python) | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |

#### With `sudo`

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` | S1, S5, S6, S9, S10, S13 | failed after an attempt today: `ssh` login as `alice` → `ssh` login as `bob` → gave `bob`'s declared password → `sudo` refused (not in sudoers); breaks {ref}`B11 <users-break-11>` (refused once fixed) |
| `exec` | S2 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `ssh` login as `bob` → gave `bob`'s declared password → `sudo` refused (not in sudoers); breaks {ref}`B11 <users-break-11>` (refused once fixed) |
| `exec` | S3 | failed after an attempt today: `ssh` login as `alice` → ran as `alice` → `ssh` login as `bob` → ran as `bob` → gave `bob`'s declared password → `sudo` refused (not in sudoers); breaks {ref}`B11 <users-break-11>` (refused once fixed) |
| `exec` | S4 | failed after an attempt today: `ssh` login as `root` → `ssh` login as `bob` → gave `bob`'s declared password → `sudo` refused (not in sudoers); breaks {ref}`B11 <users-break-11>` (refused once fixed) |
| `exec` | S7, S8 | failed today: `ssh` login as `alice` → `ssh` login as `bob` → gave `bob`'s declared password → `sudo` refused (not in sudoers); breaks {ref}`B11 <users-break-11>` (refused once fixed) |
| `exec` | S11 | failed today: `ssh` login as `alice` → `ssh` login as `bob` → gave a password otto was never handed → `su` to `root` refused (password); breaks {ref}`B24 <users-break-24>` (ends the same once fixed) |
| `exec` | S12 | failed after an attempt: `ssh` login as `alice` |
| `run` | all but S2, S3, S4, S11, S12 | failed today: `ssh` login as `alice` → gave `bob`'s declared password → `su` to `bob` → `sudo` refused (not in sudoers) → `ssh` login as `bob`; breaks {ref}`B5 <users-break-5>` (refused once fixed), {ref}`B11 <users-break-11>` (refused once fixed) |
| `run` | S2 | failed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `bob`'s declared password → `su` to `bob` → `sudo` refused (not in sudoers) → `ssh` login as `bob`; breaks {ref}`B5 <users-break-5>` (refused once fixed), {ref}`B11 <users-break-11>` (refused once fixed) |
| `run` | S3 | failed today: `ssh` login as `alice` → ran as `alice` → gave `bob`'s declared password → `su` to `bob` → `sudo` refused (not in sudoers) → `ssh` login as `bob` → ran as `bob`; breaks {ref}`B5 <users-break-5>` (refused once fixed), {ref}`B11 <users-break-11>` (refused once fixed) |
| `run` | S4 | failed today: `ssh` login as `root` → `su` to `bob` → gave `bob`'s declared password → `sudo` refused (not in sudoers) → `ssh` login as `bob`; breaks {ref}`B5 <users-break-5>` (refused once fixed), {ref}`B11 <users-break-11>` (refused once fixed) |
| `run` | S11 | failed today: `ssh` login as `alice` → gave `bob`'s declared password → `su` to `bob` → gave a password otto was never handed → `su` to `root` refused (password) → `ssh` login as `bob`; breaks {ref}`B5 <users-break-5>` (ends the same once fixed), {ref}`B24 <users-break-24>` (ends the same once fixed) |
| `run` | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B5 <users-break-5>` (refused once fixed) |

### Transfers

| Call | Setups | What otto did |
| --- | --- | --- |
| `put` over scp (CLI) | all but S2, S3, S4 | completed: `ssh` login as `alice` → `ssh` login as `bob` → `scp` carried as `bob` → file written as `bob` |
| `put` over scp (CLI) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `ssh` login as `bob` → `scp` carried as `bob` → file written as `bob` |
| `put` over scp (CLI) | S3 | completed: `ssh` login as `alice` → ran as `alice` → `ssh` login as `bob` → `scp` carried as `bob` → file written as `bob` |
| `put` over scp (CLI) | S4 | completed: `ssh` login as `root` → `ssh` login as `bob` → `scp` carried as `bob` → file written as `bob` |
| `put` over sftp (CLI) | every setup | completed: `ssh` login as `bob` → `sftp` carried as `bob` → file written as `bob` |
| `put` over nc (CLI) | all but S2, S3, S4 | completed: `ssh` login as `alice` → `ssh` login as `bob` → ran as `bob` → `nc` carried as `bob` → file written as `bob` |
| `put` over nc (CLI) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `ssh` login as `bob` → ran as `bob` → `nc` carried as `bob` → file written as `bob` |
| `put` over nc (CLI) | S3 | completed: `ssh` login as `alice` → ran as `alice` → `ssh` login as `bob` → ran as `bob` → `nc` carried as `bob` → file written as `bob` |
| `put` over nc (CLI) | S4 | completed: `ssh` login as `root` → `ssh` login as `bob` → ran as `bob` → `nc` carried as `bob` → file written as `bob` |
| `put` over shell (CLI) | all but S2, S3, S4 | completed: `ssh` login as `alice` → `ssh` login as `bob` → `shell` carried as `bob` → ran as `bob` → file written as `bob` |
| `put` over shell (CLI) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `ssh` login as `bob` → `shell` carried as `bob` → ran as `bob` → file written as `bob` |
| `put` over shell (CLI) | S3 | completed: `ssh` login as `alice` → ran as `alice` → `ssh` login as `bob` → ran as `bob` → `shell` carried as `bob` → file written as `bob` |
| `put` over shell (CLI) | S4 | completed: `ssh` login as `root` → `ssh` login as `bob` → `shell` carried as `bob` → ran as `bob` → file written as `bob` |
| `put` over ftp (CLI) | all but S6 | backend not simulated |
| `put` over ftp (CLI) | S6 | {ref}`refused <users-refusal-26>` today; breaks {ref}`B21 <users-break-21>` |
| `get` over scp (CLI) | all but S2, S3, S4 | completed: `ssh` login as `alice` → `ssh` login as `bob` → `scp` carried as `bob` |
| `get` over scp (CLI) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `ssh` login as `bob` → `scp` carried as `bob` |
| `get` over scp (CLI) | S3 | completed: `ssh` login as `alice` → ran as `alice` → `ssh` login as `bob` → `scp` carried as `bob` |
| `get` over scp (CLI) | S4 | completed: `ssh` login as `root` → `ssh` login as `bob` → `scp` carried as `bob` |
| `get` over sftp (CLI) | every setup | completed: `ssh` login as `bob` → `sftp` carried as `bob` |
| `get` over nc (CLI) | all but S2, S3, S4 | completed: `ssh` login as `alice` → `ssh` login as `bob` → ran as `bob` → `nc` carried as `bob` |
| `get` over nc (CLI) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `ssh` login as `bob` → ran as `bob` → `nc` carried as `bob` |
| `get` over nc (CLI) | S3 | completed: `ssh` login as `alice` → ran as `alice` → `ssh` login as `bob` → ran as `bob` → `nc` carried as `bob` |
| `get` over nc (CLI) | S4 | completed: `ssh` login as `root` → `ssh` login as `bob` → ran as `bob` → `nc` carried as `bob` |
| `get` over shell (CLI) | all but S2, S3, S4 | completed: `ssh` login as `alice` → `ssh` login as `bob` → ran as `bob` → `shell` carried as `bob` |
| `get` over shell (CLI) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `ssh` login as `bob` → ran as `bob` → `shell` carried as `bob` |
| `get` over shell (CLI) | S3 | completed: `ssh` login as `alice` → ran as `alice` → `ssh` login as `bob` → ran as `bob` → `shell` carried as `bob` |
| `get` over shell (CLI) | S4 | completed: `ssh` login as `root` → `ssh` login as `bob` → ran as `bob` → `shell` carried as `bob` |
| `get` over ftp (CLI) | all but S6 | backend not simulated |
| `get` over ftp (CLI) | S6 | {ref}`refused <users-refusal-25>` today; breaks {ref}`B21 <users-break-21>` |

## `bob`, a credential for `telnet` only

On the command line, `exec --user bob`: fails today (a password prompt otto had no password for; otto says `box: becoming 'bob' asked for a password and this cred has none`); breaks {ref}`B8 <users-break-8>` (works once fixed); its steps: `ssh` login as `alice`. Python's `run`: fails today (a password prompt otto had no password for; otto says `box: becoming 'bob' asked for a password and this cred has none`); breaks {ref}`B8 <users-break-8>` (works once fixed).

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | all but S2, S4, S11, S12, S13 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B8 <users-break-8>` (works once fixed) |
| `exec` (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` |
| `exec` (CLI) | S4 | completed: `ssh` login as `root` → `su` to `bob` → ran as `bob` |
| `exec` (CLI) | S11, S13 | failed after an attempt: `ssh` login as `alice` |
| `exec` (CLI) | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `login` (CLI) | all but S2, S11, S12, S13 | {ref}`refused <users-refusal-19>` today; breaks {ref}`B17 <users-break-17>` (works once fixed) |
| `login` (CLI) | S2, S11, S13 | {ref}`refused <users-refusal-19>` today; breaks {ref}`B17 <users-break-17>` |
| `login` (CLI) | S12 | {ref}`refused <users-refusal-19>` today; breaks {ref}`B17 <users-break-17>` (refused once fixed) |
| `run` (Python) | all but S3 | as `exec` |
| `run` (Python) | S3 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B8 <users-break-8>` (works once fixed) |
| on a named session (Python) | all but S3 | as `exec` |
| on a named session (Python) | S3 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B8 <users-break-8>` (works once fixed) |
| `AppShell` (Python) | all but S3, S4 | as `exec` |
| `AppShell` (Python) | S3 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B8 <users-break-8>` (works once fixed) |
| `AppShell` (Python) | S4 | completed: `ssh` login as `root` → `su` to `bob` → program as `bob` |
| `AppShell` on a named session (Python) | all but S3, S4 | as `exec` |
| `AppShell` on a named session (Python) | S3 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B8 <users-break-8>` (works once fixed) |
| `AppShell` on a named session (Python) | S4 | completed: `ssh` login as `root` → `su` to `bob` → program as `bob` |

### Transfers

| Call | Setups | What otto did |
| --- | --- | --- |
| `put` over scp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `bob` → ran as `bob` → `scp` carried as `alice` → file written as `bob` |
| `put` over scp (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers) |
| `put` over scp (CLI) | S4 | completed: `ssh` login as `root` → ran as `root` → `su` to `bob` → ran as `bob` → `scp` carried as `root` → file written as `bob` |
| `put` over scp (CLI) | S10 | completed: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `su` to `bob` → ran as `bob` → `scp` carried as `alice` → file written as `bob` |
| `put` over scp (CLI) | S11, S12 | failed after an attempt: `ssh` login as `alice` |
| `put` over scp (CLI) | S13 | failed after an attempt: `ssh` login as `alice` → `sudo` refused (a password is required) |
| `put` over sftp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `bob` → ran as `bob` → `sftp` carried as `alice` → file written as `bob` |
| `put` over sftp (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers) |
| `put` over sftp (CLI) | S4 | completed: `ssh` login as `root` → ran as `root` → `su` to `bob` → ran as `bob` → `sftp` carried as `root` → file written as `bob` |
| `put` over sftp (CLI) | S10 | completed: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `su` to `bob` → ran as `bob` → `sftp` carried as `alice` → file written as `bob` |
| `put` over sftp (CLI) | S11, S12 | failed after an attempt: `ssh` login as `alice` |
| `put` over sftp (CLI) | S13 | failed after an attempt: `ssh` login as `alice` → `sudo` refused (a password is required) |
| `put` over nc (CLI) | all but S2, S4, S10, S11, S12, S13 | completed: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `bob` → ran as `bob` → `nc` carried as `alice` → file written as `bob` |
| `put` over nc (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers) |
| `put` over nc (CLI) | S4 | completed: `ssh` login as `root` → ran as `root` → `su` to `bob` → ran as `bob` → `nc` carried as `root` → file written as `bob` |
| `put` over nc (CLI) | S10 | completed: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `su` to `bob` → ran as `bob` → `nc` carried as `alice` → file written as `bob` |
| `put` over nc (CLI) | S11, S12 | failed after an attempt: `ssh` login as `alice` |
| `put` over nc (CLI) | S13 | failed after an attempt: `ssh` login as `alice` → `sudo` refused (a password is required) |
| `put` over shell (CLI) | all but S2, S4, S10, S11, S12, S13 | completed: `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `bob` → ran as `bob` → file written as `bob` |
| `put` over shell (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers) |
| `put` over shell (CLI) | S4 | completed: `ssh` login as `root` → ran as `root` → `shell` carried as `root` → `su` to `bob` → ran as `bob` → file written as `bob` |
| `put` over shell (CLI) | S10 | completed: `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → `sudo` to `root` → ran as `root` → `su` to `bob` → ran as `bob` → file written as `bob` |
| `put` over shell (CLI) | S11, S12 | failed after an attempt: `ssh` login as `alice` |
| `put` over shell (CLI) | S13 | failed after an attempt: `ssh` login as `alice` → `sudo` refused (a password is required) |
| `put` over ftp (CLI) | all but S6 | backend not simulated |
| `put` over ftp (CLI) | S6 | {ref}`refused <users-refusal-26>` today; breaks {ref}`B21 <users-break-21>` (works once fixed) |
| `get` over scp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `bob` → ran as `bob` → `scp` carried as `alice` |
| `get` over scp (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers) |
| `get` over scp (CLI) | S4 | completed: `ssh` login as `root` → ran as `root` → `su` to `bob` → ran as `bob` → `scp` carried as `root` |
| `get` over scp (CLI) | S10 | completed: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `su` to `bob` → ran as `bob` → `scp` carried as `alice` |
| `get` over scp (CLI) | S11, S12 | failed after an attempt: `ssh` login as `alice` → ran as `alice` |
| `get` over scp (CLI) | S13 | failed after an attempt: `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required) |
| `get` over sftp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `bob` → ran as `bob` → `sftp` carried as `alice` |
| `get` over sftp (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers) |
| `get` over sftp (CLI) | S4 | completed: `ssh` login as `root` → ran as `root` → `su` to `bob` → ran as `bob` → `sftp` carried as `root` |
| `get` over sftp (CLI) | S10 | completed: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `su` to `bob` → ran as `bob` → `sftp` carried as `alice` |
| `get` over sftp (CLI) | S11, S12 | failed after an attempt: `ssh` login as `alice` → ran as `alice` |
| `get` over sftp (CLI) | S13 | failed after an attempt: `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required) |
| `get` over nc (CLI) | all but S2, S4, S10, S11, S12, S13 | completed: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `bob` → ran as `bob` → `nc` carried as `alice` |
| `get` over nc (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers) |
| `get` over nc (CLI) | S4 | completed: `ssh` login as `root` → ran as `root` → `su` to `bob` → ran as `bob` → `nc` carried as `root` |
| `get` over nc (CLI) | S10 | completed: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `su` to `bob` → ran as `bob` → `nc` carried as `alice` |
| `get` over nc (CLI) | S11, S12 | failed after an attempt: `ssh` login as `alice` → ran as `alice` |
| `get` over nc (CLI) | S13 | failed after an attempt: `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required) |
| `get` over shell (CLI) | all but S2, S4, S10, S11, S12, S13 | completed: `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `bob` → ran as `bob` |
| `get` over shell (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers) |
| `get` over shell (CLI) | S4 | completed: `ssh` login as `root` → ran as `root` → `shell` carried as `root` → `su` to `bob` → ran as `bob` |
| `get` over shell (CLI) | S10 | completed: `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → `sudo` to `root` → ran as `root` → `su` to `bob` → ran as `bob` |
| `get` over shell (CLI) | S11, S12 | failed after an attempt: `ssh` login as `alice` → ran as `alice` |
| `get` over shell (CLI) | S13 | failed after an attempt: `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required) |
| `get` over ftp (CLI) | all but S6 | backend not simulated |
| `get` over ftp (CLI) | S6 | {ref}`refused <users-refusal-25>` today; breaks {ref}`B21 <users-break-21>` (works once fixed) |

## `carol`, reached through `alice`

On S2 the user is `dave`, reached through `alice` then `carol`.
On S4 the user is `carol`, reached through `root`.

On the command line, `exec --user carol`: ran as that user; its steps: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol`. Python's `run`: ran as that user.

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | all but S2, S4, S5, S12 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` |
| `exec` (CLI) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → ran as `dave` |
| `exec` (CLI) | S4 | completed: `ssh` login as `root` → `su` to `carol` → ran as `carol` |
| `exec` (CLI) | S5 | completed: `ssh` login as `alice` → gave `alice`'s declared password → `su` to `carol` → ran as `carol` |
| `exec` (CLI) | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `login` (CLI) | all but S2, S4, S5, S12 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → interactive shell as `carol` |
| `login` (CLI) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → interactive shell as `dave` |
| `login` (CLI) | S4 | completed: `ssh` login as `root` → `su` to `carol` → interactive shell as `carol` |
| `login` (CLI) | S5 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B18 <users-break-18>` (works once fixed) |
| `login` (CLI) | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `run` (Python) | all but S3 | as `exec` |
| `run` (Python) | S3 | completed: `ssh` login as `alice` → ran as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` |
| on a named session (Python) | all but S3 | as `exec` |
| on a named session (Python) | S3 | completed: `ssh` login as `alice` → ran as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` |
| `AppShell` (Python) | all but S2, S3, S4, S5, S12 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → program as `carol` |
| `AppShell` (Python) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → program as `dave` |
| `AppShell` (Python) | S3 | completed: `ssh` login as `alice` → ran as `alice` → gave `carol`'s declared password → `su` to `carol` → program as `carol` |
| `AppShell` (Python) | S4 | completed: `ssh` login as `root` → `su` to `carol` → program as `carol` |
| `AppShell` (Python) | S5 | completed: `ssh` login as `alice` → gave `alice`'s declared password → `su` to `carol` → program as `carol` |
| `AppShell` (Python) | S12 | as `exec` |
| `AppShell` on a named session (Python) | all but S2, S3, S4, S5, S12 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → program as `carol` |
| `AppShell` on a named session (Python) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → program as `dave` |
| `AppShell` on a named session (Python) | S3 | completed: `ssh` login as `alice` → ran as `alice` → gave `carol`'s declared password → `su` to `carol` → program as `carol` |
| `AppShell` on a named session (Python) | S4 | completed: `ssh` login as `root` → `su` to `carol` → program as `carol` |
| `AppShell` on a named session (Python) | S5 | completed: `ssh` login as `alice` → gave `alice`'s declared password → `su` to `carol` → program as `carol` |
| `AppShell` on a named session (Python) | S12 | as `exec` |

#### Inside `as_user()`

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` | all but S2, S3, S4, S5, S12 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` |
| `exec` | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → ran as `dave` |
| `exec` | S3 | completed: `ssh` login as `alice` → ran as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` |
| `exec` | S4 | completed: `ssh` login as `root` → `su` to `carol` → ran as `carol` |
| `exec` | S5 | completed: `ssh` login as `alice` → gave `alice`'s declared password → `su` to `carol` → ran as `carol` |
| `exec` | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `login` | all but S2, S4, S5, S12 | completed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → interactive shell as `alice`; breaks {ref}`B16 <users-break-16>` (a different result once fixed) |
| `login` | S2 | completed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → interactive shell as `carol`; breaks {ref}`B16 <users-break-16>` (a different result once fixed) |
| `login` | S4 | completed today: `ssh` login as `root` → `su` to `carol` → interactive shell as `root`; breaks {ref}`B16 <users-break-16>` (a different result once fixed) |
| `login` | S5 | completed today: `ssh` login as `alice` → gave `alice`'s declared password → `su` to `carol` → interactive shell as `alice`; breaks {ref}`B16 <users-break-16>` (a different result once fixed) |
| `login` | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `run` | every setup | as `exec` |

#### Inside `as_user()`, with a password

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` | all but S2, S3, S4, S5, S12 | failed after an attempt: `ssh` login as `alice` → gave the password handed to the call → `su` to `carol` refused (password) |
| `exec` | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave the password handed to the call → `su` to `dave` refused (password) |
| `exec` | S3 | failed after an attempt: `ssh` login as `alice` → ran as `alice` → gave the password handed to the call → `su` to `carol` refused (password) |
| `exec` | S4 | completed: `ssh` login as `root` → `su` to `carol` → ran as `carol` |
| `exec` | S5 | completed: `ssh` login as `alice` → gave `alice`'s declared password → `su` to `carol` → ran as `carol` |
| `exec` | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `run` | every setup | as `exec` |

#### With `sudo`

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` | S1, S6, S9, S10, S13 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers); breaks {ref}`B11 <users-break-11>` (refused once fixed) |
| `exec` | S2 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → `sudo` refused (not in sudoers); breaks {ref}`B11 <users-break-11>` (refused once fixed) |
| `exec` | S3 | failed after an attempt today: `ssh` login as `alice` → ran as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers); breaks {ref}`B11 <users-break-11>` (refused once fixed) |
| `exec` | S4 | failed after an attempt today: `ssh` login as `root` → `su` to `carol` → gave `carol`'s declared password → `sudo` refused (not in sudoers); breaks {ref}`B11 <users-break-11>` (refused once fixed) |
| `exec` | S5 | failed after an attempt today: `ssh` login as `alice` → gave `alice`'s declared password → `su` to `carol` → gave `carol`'s declared password → `sudo` refused (not in sudoers); breaks {ref}`B11 <users-break-11>` (refused once fixed) |
| `exec` | S7, S8 | failed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers); breaks {ref}`B11 <users-break-11>` (refused once fixed) |
| `exec` | S11 | failed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave a password otto was never handed → `su` to `root` refused (password); breaks {ref}`B24 <users-break-24>` (ends the same once fixed) |
| `exec` | S12 | failed after an attempt: `ssh` login as `alice` |
| `run` | S1, S6, S9, S10, S13 | failed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers); breaks {ref}`B11 <users-break-11>` (refused once fixed) |
| `run` | S2 | failed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → `sudo` refused (not in sudoers); breaks {ref}`B11 <users-break-11>` (refused once fixed) |
| `run` | S3 | failed today: `ssh` login as `alice` → ran as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers) → ran as `carol`; breaks {ref}`B11 <users-break-11>` (refused once fixed) |
| `run` | S4 | failed today: `ssh` login as `root` → `su` to `carol` → gave `carol`'s declared password → `sudo` refused (not in sudoers); breaks {ref}`B11 <users-break-11>` (refused once fixed) |
| `run` | S5 | failed today: `ssh` login as `alice` → gave `alice`'s declared password → `su` to `carol` → gave `carol`'s declared password → `sudo` refused (not in sudoers); breaks {ref}`B11 <users-break-11>` (refused once fixed) |
| `run` | S7, S8, S11 | as `exec` |
| `run` | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |

### Transfers

| Call | Setups | What otto did |
| --- | --- | --- |
| `put` over scp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `carol` → ran as `carol` → `scp` carried as `alice` → file written as `carol`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `put` over scp (CLI) | S2 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers); breaks {ref}`B7 <users-break-7>` (refused once fixed) |
| `put` over scp (CLI) | S4 | completed today: `ssh` login as `root` → ran as `root` → `su` to `carol` → ran as `carol` → `scp` carried as `root` → file written as `carol`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `put` over scp (CLI) | S10 | completed today: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `su` to `carol` → ran as `carol` → `scp` carried as `alice` → file written as `carol`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `put` over scp (CLI) | S11, S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B7 <users-break-7>` (refused once fixed) |
| `put` over scp (CLI) | S13 | failed after an attempt today: `ssh` login as `alice` → `sudo` refused (a password is required); breaks {ref}`B7 <users-break-7>` (refused once fixed) |
| `put` over sftp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `carol` → ran as `carol` → `sftp` carried as `alice` → file written as `carol`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `put` over sftp (CLI) | S2 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers); breaks {ref}`B7 <users-break-7>` (refused once fixed) |
| `put` over sftp (CLI) | S4 | completed today: `ssh` login as `root` → ran as `root` → `su` to `carol` → ran as `carol` → `sftp` carried as `root` → file written as `carol`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `put` over sftp (CLI) | S10 | completed today: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `su` to `carol` → ran as `carol` → `sftp` carried as `alice` → file written as `carol`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `put` over sftp (CLI) | S11, S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B7 <users-break-7>` (refused once fixed) |
| `put` over sftp (CLI) | S13 | failed after an attempt today: `ssh` login as `alice` → `sudo` refused (a password is required); breaks {ref}`B7 <users-break-7>` (refused once fixed) |
| `put` over nc (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `carol` → ran as `carol` → `nc` carried as `alice` → file written as `carol`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `put` over nc (CLI) | S2 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers); breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `put` over nc (CLI) | S4 | completed today: `ssh` login as `root` → ran as `root` → `su` to `carol` → ran as `carol` → `nc` carried as `root` → file written as `carol`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `put` over nc (CLI) | S10 | completed today: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `su` to `carol` → ran as `carol` → `nc` carried as `alice` → file written as `carol`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `put` over nc (CLI) | S11 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `put` over nc (CLI) | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B7 <users-break-7>` (refused once fixed) |
| `put` over nc (CLI) | S13 | failed after an attempt today: `ssh` login as `alice` → `sudo` refused (a password is required); breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `put` over shell (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `carol` → ran as `carol` → file written as `carol`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `put` over shell (CLI) | S2 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers); breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `put` over shell (CLI) | S4 | completed today: `ssh` login as `root` → ran as `root` → `shell` carried as `root` → `su` to `carol` → ran as `carol` → file written as `carol`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `put` over shell (CLI) | S10 | completed today: `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → `sudo` to `root` → ran as `root` → `su` to `carol` → ran as `carol` → file written as `carol`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `put` over shell (CLI) | S11 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `put` over shell (CLI) | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B7 <users-break-7>` (refused once fixed) |
| `put` over shell (CLI) | S13 | failed after an attempt today: `ssh` login as `alice` → `sudo` refused (a password is required); breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `put` over ftp (CLI) | all but S6 | backend not simulated |
| `put` over ftp (CLI) | S6 | {ref}`refused <users-refusal-26>` today; breaks {ref}`B21 <users-break-21>` (works once fixed) |
| `get` over scp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `carol` → ran as `carol` → `scp` carried as `alice`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `get` over scp (CLI) | S2 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers); breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `get` over scp (CLI) | S4 | completed today: `ssh` login as `root` → ran as `root` → `su` to `carol` → ran as `carol` → `scp` carried as `root`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `get` over scp (CLI) | S10 | completed today: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `su` to `carol` → ran as `carol` → `scp` carried as `alice`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `get` over scp (CLI) | S11 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `get` over scp (CLI) | S12 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B7 <users-break-7>` (refused once fixed) |
| `get` over scp (CLI) | S13 | failed after an attempt today: `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required); breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `get` over sftp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `carol` → ran as `carol` → `sftp` carried as `alice`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `get` over sftp (CLI) | S2 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers); breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `get` over sftp (CLI) | S4 | completed today: `ssh` login as `root` → ran as `root` → `su` to `carol` → ran as `carol` → `sftp` carried as `root`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `get` over sftp (CLI) | S10 | completed today: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `su` to `carol` → ran as `carol` → `sftp` carried as `alice`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `get` over sftp (CLI) | S11 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `get` over sftp (CLI) | S12 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B7 <users-break-7>` (refused once fixed) |
| `get` over sftp (CLI) | S13 | failed after an attempt today: `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required); breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `get` over nc (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `carol` → ran as `carol` → `nc` carried as `alice`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `get` over nc (CLI) | S2 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers); breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `get` over nc (CLI) | S4 | completed today: `ssh` login as `root` → ran as `root` → `su` to `carol` → ran as `carol` → `nc` carried as `root`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `get` over nc (CLI) | S10 | completed today: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `su` to `carol` → ran as `carol` → `nc` carried as `alice`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `get` over nc (CLI) | S11 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `get` over nc (CLI) | S12 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B7 <users-break-7>` (refused once fixed) |
| `get` over nc (CLI) | S13 | failed after an attempt today: `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required); breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `get` over shell (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `carol` → ran as `carol`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `get` over shell (CLI) | S2 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers); breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `get` over shell (CLI) | S4 | completed today: `ssh` login as `root` → ran as `root` → `shell` carried as `root` → `su` to `carol` → ran as `carol`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `get` over shell (CLI) | S10 | completed today: `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → `sudo` to `root` → ran as `root` → `su` to `carol` → ran as `carol`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `get` over shell (CLI) | S11 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `get` over shell (CLI) | S12 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B7 <users-break-7>` (refused once fixed) |
| `get` over shell (CLI) | S13 | failed after an attempt today: `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required); breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `get` over ftp (CLI) | all but S6 | backend not simulated |
| `get` over ftp (CLI) | S6 | {ref}`refused <users-refusal-25>` today; breaks {ref}`B21 <users-break-21>` (works once fixed) |

#### Inside `as_user()`

| Call | Setups | What otto did |
| --- | --- | --- |
| `put` over scp | S1, S6, S7, S8, S9, S10 | completed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `scp` carried as `alice` → file written as `alice`; breaks {ref}`B2 <users-break-2>` (a different result once fixed) |
| `put` over scp | S2 | completed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → `scp` carried as `alice` → file written as `alice`; breaks {ref}`B2 <users-break-2>` (refused once fixed) |
| `put` over scp | S3 | completed today: `ssh` login as `alice` → ran as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `scp` carried as `alice` → file written as `alice`; breaks {ref}`B2 <users-break-2>` (a different result once fixed) |
| `put` over scp | S4 | completed today: `ssh` login as `root` → `su` to `carol` → `scp` carried as `root` → file written as `root`; breaks {ref}`B7 <users-break-7>` (a different result once fixed), {ref}`B2 <users-break-2>` (a different result once fixed) |
| `put` over scp | S5 | completed today: `ssh` login as `alice` → gave `alice`'s declared password → `su` to `carol` → `scp` carried as `alice` → file written as `alice`; breaks {ref}`B2 <users-break-2>` (a different result once fixed) |
| `put` over scp | S11, S13 | completed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `scp` carried as `alice` → file written as `alice`; breaks {ref}`B2 <users-break-2>` (refused once fixed) |
| `put` over scp | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `put` over sftp | S1, S6, S7, S8, S9, S10 | completed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sftp` carried as `alice` → file written as `alice`; breaks {ref}`B2 <users-break-2>` (a different result once fixed) |
| `put` over sftp | S2 | completed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → `sftp` carried as `alice` → file written as `alice`; breaks {ref}`B2 <users-break-2>` (refused once fixed) |
| `put` over sftp | S3 | completed today: `ssh` login as `alice` → ran as `alice` → gave `carol`'s declared password → `su` to `carol` → `sftp` carried as `alice` → file written as `alice`; breaks {ref}`B2 <users-break-2>` (a different result once fixed) |
| `put` over sftp | S4 | completed today: `ssh` login as `root` → `su` to `carol` → `sftp` carried as `root` → file written as `root`; breaks {ref}`B7 <users-break-7>` (a different result once fixed), {ref}`B2 <users-break-2>` (a different result once fixed) |
| `put` over sftp | S5 | completed today: `ssh` login as `alice` → gave `alice`'s declared password → `su` to `carol` → `sftp` carried as `alice` → file written as `alice`; breaks {ref}`B2 <users-break-2>` (a different result once fixed) |
| `put` over sftp | S11, S13 | completed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sftp` carried as `alice` → file written as `alice`; breaks {ref}`B2 <users-break-2>` (refused once fixed) |
| `put` over sftp | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `put` over nc | all but S2, S3, S4, S5, S12 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `nc` carried as `carol` → file written as `carol` |
| `put` over nc | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → ran as `dave` → `nc` carried as `dave` → file written as `dave` |
| `put` over nc | S3 | completed: `ssh` login as `alice` → ran as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `nc` carried as `carol` → file written as `carol` |
| `put` over nc | S4 | completed today: `ssh` login as `root` → `su` to `carol` → ran as `carol` → `nc` carried as `carol` → file written as `carol`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `put` over nc | S5 | completed: `ssh` login as `alice` → gave `alice`'s declared password → `su` to `carol` → ran as `carol` → `nc` carried as `carol` → file written as `carol` |
| `put` over nc | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `put` over shell | all but S2, S3, S4, S5, S12 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `shell` carried as `carol` → ran as `carol` → file written as `carol` |
| `put` over shell | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → `shell` carried as `dave` → ran as `dave` → file written as `dave` |
| `put` over shell | S3 | completed: `ssh` login as `alice` → ran as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `shell` carried as `carol` → file written as `carol` |
| `put` over shell | S4 | completed today: `ssh` login as `root` → `su` to `carol` → `shell` carried as `carol` → ran as `carol` → file written as `carol`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `put` over shell | S5 | completed: `ssh` login as `alice` → gave `alice`'s declared password → `su` to `carol` → `shell` carried as `carol` → ran as `carol` → file written as `carol` |
| `put` over shell | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `put` over ftp | all but S6 | backend not simulated |
| `put` over ftp | S6 | completed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `ftp` carried as `None` → `ftp` carried as `ftpuser` → file written as `ftpuser`; breaks {ref}`B2 <users-break-2>` (a different result once fixed) |
| `get` over scp | all but S2, S3, S4, S5, S12 | failed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `scp` carried as `alice`; breaks {ref}`B2 <users-break-2>` (works once fixed) |
| `get` over scp | S2 | failed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → `scp` carried as `alice`; breaks {ref}`B2 <users-break-2>` (works once fixed) |
| `get` over scp | S3 | failed today: `ssh` login as `alice` → ran as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `scp` carried as `alice`; breaks {ref}`B2 <users-break-2>` (works once fixed) |
| `get` over scp | S4 | completed today: `ssh` login as `root` → `su` to `carol` → `scp` carried as `root`; breaks {ref}`B7 <users-break-7>` (a different result once fixed), {ref}`B2 <users-break-2>` (a different result once fixed) |
| `get` over scp | S5 | failed today: `ssh` login as `alice` → gave `alice`'s declared password → `su` to `carol` → `scp` carried as `alice`; breaks {ref}`B2 <users-break-2>` (works once fixed) |
| `get` over scp | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `get` over sftp | all but S2, S3, S4, S5, S12 | failed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sftp` carried as `alice`; breaks {ref}`B2 <users-break-2>` (works once fixed) |
| `get` over sftp | S2 | failed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → `sftp` carried as `alice`; breaks {ref}`B2 <users-break-2>` (works once fixed) |
| `get` over sftp | S3 | failed today: `ssh` login as `alice` → ran as `alice` → gave `carol`'s declared password → `su` to `carol` → `sftp` carried as `alice`; breaks {ref}`B2 <users-break-2>` (works once fixed) |
| `get` over sftp | S4 | completed today: `ssh` login as `root` → `su` to `carol` → `sftp` carried as `root`; breaks {ref}`B7 <users-break-7>` (a different result once fixed), {ref}`B2 <users-break-2>` (a different result once fixed) |
| `get` over sftp | S5 | failed today: `ssh` login as `alice` → gave `alice`'s declared password → `su` to `carol` → `sftp` carried as `alice`; breaks {ref}`B2 <users-break-2>` (works once fixed) |
| `get` over sftp | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `get` over nc | all but S2, S3, S4, S5, S12 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `nc` carried as `carol` |
| `get` over nc | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → ran as `dave` → `nc` carried as `dave` |
| `get` over nc | S3 | completed: `ssh` login as `alice` → ran as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `nc` carried as `carol` |
| `get` over nc | S4 | completed today: `ssh` login as `root` → `su` to `carol` → ran as `carol` → `nc` carried as `carol`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `get` over nc | S5 | completed: `ssh` login as `alice` → gave `alice`'s declared password → `su` to `carol` → ran as `carol` → `nc` carried as `carol` |
| `get` over nc | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `get` over shell | all but S2, S3, S4, S5, S12 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `shell` carried as `carol` |
| `get` over shell | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → ran as `dave` → `shell` carried as `dave` |
| `get` over shell | S3 | completed: `ssh` login as `alice` → ran as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `shell` carried as `carol` |
| `get` over shell | S4 | completed today: `ssh` login as `root` → `su` to `carol` → ran as `carol` → `shell` carried as `carol`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `get` over shell | S5 | completed: `ssh` login as `alice` → gave `alice`'s declared password → `su` to `carol` → ran as `carol` → `shell` carried as `carol` |
| `get` over shell | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `get` over ftp | all but S6 | backend not simulated |
| `get` over ftp | S6 | failed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `ftp` carried as `None` → `ftp` carried as `ftpuser`; breaks {ref}`B2 <users-break-2>` (works once fixed) |

## `dave`, reached through `alice` then `carol`

On S4 the user is `dave`, reached through `root` then `carol`.

On the command line, `exec --user dave`: ran as that user; its steps: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → ran as `dave`. Python's `run`: ran as that user.

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | all but S2, S4, S5, S12 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → ran as `dave` |
| `exec` (CLI) | S4 | completed: `ssh` login as `root` → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → ran as `dave` |
| `exec` (CLI) | S5 | completed: `ssh` login as `alice` → gave `alice`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → ran as `dave` |
| `exec` (CLI) | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `login` (CLI) | all but S2, S4, S5, S12 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → interactive shell as `dave` |
| `login` (CLI) | S4 | completed: `ssh` login as `root` → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → interactive shell as `dave` |
| `login` (CLI) | S5 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B18 <users-break-18>` (works once fixed) |
| `login` (CLI) | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `run` (Python) | all but S2, S3 | as `exec` |
| `run` (Python) | S3 | completed: `ssh` login as `alice` → ran as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → ran as `dave` |
| on a named session (Python) | all but S2, S3 | as `exec` |
| on a named session (Python) | S3 | completed: `ssh` login as `alice` → ran as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → ran as `dave` |
| `AppShell` (Python) | all but S2, S3, S4, S5, S12 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → program as `dave` |
| `AppShell` (Python) | S3 | completed: `ssh` login as `alice` → ran as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → program as `dave` |
| `AppShell` (Python) | S4 | completed: `ssh` login as `root` → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → program as `dave` |
| `AppShell` (Python) | S5 | completed: `ssh` login as `alice` → gave `alice`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → program as `dave` |
| `AppShell` (Python) | S12 | as `exec` |
| `AppShell` on a named session (Python) | all but S2, S3, S4, S5, S12 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → program as `dave` |
| `AppShell` on a named session (Python) | S3 | completed: `ssh` login as `alice` → ran as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → program as `dave` |
| `AppShell` on a named session (Python) | S4 | completed: `ssh` login as `root` → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → program as `dave` |
| `AppShell` on a named session (Python) | S5 | completed: `ssh` login as `alice` → gave `alice`'s declared password → `su` to `carol` → gave `dave`'s declared password → `su` to `dave` → program as `dave` |
| `AppShell` on a named session (Python) | S12 | as `exec` |

### Transfers

| Call | Setups | What otto did |
| --- | --- | --- |
| `put` over scp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `dave` → ran as `dave` → `scp` carried as `alice` → file written as `dave`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `put` over scp (CLI) | S4 | completed today: `ssh` login as `root` → ran as `root` → `su` to `dave` → ran as `dave` → `scp` carried as `root` → file written as `dave`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `put` over scp (CLI) | S10 | completed today: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `su` to `dave` → ran as `dave` → `scp` carried as `alice` → file written as `dave`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `put` over scp (CLI) | S11, S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B7 <users-break-7>` (refused once fixed) |
| `put` over scp (CLI) | S13 | failed after an attempt today: `ssh` login as `alice` → `sudo` refused (a password is required); breaks {ref}`B7 <users-break-7>` (refused once fixed) |
| `put` over sftp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `dave` → ran as `dave` → `sftp` carried as `alice` → file written as `dave`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `put` over sftp (CLI) | S4 | completed today: `ssh` login as `root` → ran as `root` → `su` to `dave` → ran as `dave` → `sftp` carried as `root` → file written as `dave`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `put` over sftp (CLI) | S10 | completed today: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `su` to `dave` → ran as `dave` → `sftp` carried as `alice` → file written as `dave`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `put` over sftp (CLI) | S11, S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B7 <users-break-7>` (refused once fixed) |
| `put` over sftp (CLI) | S13 | failed after an attempt today: `ssh` login as `alice` → `sudo` refused (a password is required); breaks {ref}`B7 <users-break-7>` (refused once fixed) |
| `put` over nc (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `dave` → ran as `dave` → `nc` carried as `alice` → file written as `dave`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `put` over nc (CLI) | S4 | completed today: `ssh` login as `root` → ran as `root` → `su` to `dave` → ran as `dave` → `nc` carried as `root` → file written as `dave`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `put` over nc (CLI) | S10 | completed today: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `su` to `dave` → ran as `dave` → `nc` carried as `alice` → file written as `dave`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `put` over nc (CLI) | S11 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `put` over nc (CLI) | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B7 <users-break-7>` (refused once fixed) |
| `put` over nc (CLI) | S13 | failed after an attempt today: `ssh` login as `alice` → `sudo` refused (a password is required); breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `put` over shell (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `dave` → ran as `dave` → file written as `dave`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `put` over shell (CLI) | S4 | completed today: `ssh` login as `root` → ran as `root` → `shell` carried as `root` → `su` to `dave` → ran as `dave` → file written as `dave`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `put` over shell (CLI) | S10 | completed today: `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → `sudo` to `root` → ran as `root` → `su` to `dave` → ran as `dave` → file written as `dave`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `put` over shell (CLI) | S11 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `put` over shell (CLI) | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B7 <users-break-7>` (refused once fixed) |
| `put` over shell (CLI) | S13 | failed after an attempt today: `ssh` login as `alice` → `sudo` refused (a password is required); breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `put` over ftp (CLI) | all but S2, S6 | backend not simulated |
| `put` over ftp (CLI) | S6 | {ref}`refused <users-refusal-26>` today; breaks {ref}`B21 <users-break-21>` (works once fixed) |
| `get` over scp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `dave` → ran as `dave` → `scp` carried as `alice`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `get` over scp (CLI) | S4 | completed today: `ssh` login as `root` → ran as `root` → `su` to `dave` → ran as `dave` → `scp` carried as `root`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `get` over scp (CLI) | S10 | completed today: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `su` to `dave` → ran as `dave` → `scp` carried as `alice`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `get` over scp (CLI) | S11 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `get` over scp (CLI) | S12 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B7 <users-break-7>` (refused once fixed) |
| `get` over scp (CLI) | S13 | failed after an attempt today: `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required); breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `get` over sftp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `dave` → ran as `dave` → `sftp` carried as `alice`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `get` over sftp (CLI) | S4 | completed today: `ssh` login as `root` → ran as `root` → `su` to `dave` → ran as `dave` → `sftp` carried as `root`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `get` over sftp (CLI) | S10 | completed today: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `su` to `dave` → ran as `dave` → `sftp` carried as `alice`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `get` over sftp (CLI) | S11 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `get` over sftp (CLI) | S12 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B7 <users-break-7>` (refused once fixed) |
| `get` over sftp (CLI) | S13 | failed after an attempt today: `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required); breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `get` over nc (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `dave` → ran as `dave` → `nc` carried as `alice`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `get` over nc (CLI) | S4 | completed today: `ssh` login as `root` → ran as `root` → `su` to `dave` → ran as `dave` → `nc` carried as `root`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `get` over nc (CLI) | S10 | completed today: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `su` to `dave` → ran as `dave` → `nc` carried as `alice`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `get` over nc (CLI) | S11 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `get` over nc (CLI) | S12 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B7 <users-break-7>` (refused once fixed) |
| `get` over nc (CLI) | S13 | failed after an attempt today: `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required); breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `get` over shell (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `dave` → ran as `dave`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `get` over shell (CLI) | S4 | completed today: `ssh` login as `root` → ran as `root` → `shell` carried as `root` → `su` to `dave` → ran as `dave`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `get` over shell (CLI) | S10 | completed today: `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → `sudo` to `root` → ran as `root` → `su` to `dave` → ran as `dave`; breaks {ref}`B7 <users-break-7>` (ends the same once fixed) |
| `get` over shell (CLI) | S11 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `get` over shell (CLI) | S12 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B7 <users-break-7>` (refused once fixed) |
| `get` over shell (CLI) | S13 | failed after an attempt today: `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required); breaks {ref}`B7 <users-break-7>` (works once fixed) |
| `get` over ftp (CLI) | all but S2, S6 | backend not simulated |
| `get` over ftp (CLI) | S6 | {ref}`refused <users-refusal-25>` today; breaks {ref}`B21 <users-break-21>` (works once fixed) |

## `erin`, no credential

On the command line, `exec --user erin`: fails today (a password prompt otto had no password for; otto says `box: becoming 'erin' asked for a password and this cred has none`); breaks {ref}`B8 <users-break-8>` (works once fixed); its steps: `ssh` login as `alice`. Python's `run`: fails today (a password prompt otto had no password for; otto says `box: becoming 'erin' asked for a password and this cred has none`); breaks {ref}`B8 <users-break-8>` (works once fixed).

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | all but S2, S4, S11, S12, S13 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B8 <users-break-8>` (works once fixed) |
| `exec` (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` |
| `exec` (CLI) | S4 | completed: `ssh` login as `root` → `su` to `erin` → ran as `erin` |
| `exec` (CLI) | S11, S13 | failed after an attempt: `ssh` login as `alice` |
| `exec` (CLI) | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `login` (CLI) | all but S2, S11, S12, S13 | {ref}`refused <users-refusal-20>` today; breaks {ref}`B17 <users-break-17>` (works once fixed) |
| `login` (CLI) | S2, S11, S13 | {ref}`refused <users-refusal-20>` today; breaks {ref}`B17 <users-break-17>` |
| `login` (CLI) | S12 | {ref}`refused <users-refusal-20>` today; breaks {ref}`B17 <users-break-17>` (refused once fixed) |
| `run` (Python) | all but S3 | as `exec` |
| `run` (Python) | S3 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B8 <users-break-8>` (works once fixed) |
| on a named session (Python) | all but S3 | as `exec` |
| on a named session (Python) | S3 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B8 <users-break-8>` (works once fixed) |
| `AppShell` (Python) | all but S3, S4 | as `exec` |
| `AppShell` (Python) | S3 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B8 <users-break-8>` (works once fixed) |
| `AppShell` (Python) | S4 | completed: `ssh` login as `root` → `su` to `erin` → program as `erin` |
| `AppShell` on a named session (Python) | all but S3, S4 | as `exec` |
| `AppShell` on a named session (Python) | S3 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B8 <users-break-8>` (works once fixed) |
| `AppShell` on a named session (Python) | S4 | completed: `ssh` login as `root` → `su` to `erin` → program as `erin` |

#### Inside `as_user()`, with a password

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` | all but S2, S3, S4, S12 | failed after an attempt today: `ssh` login as `alice` → gave the password handed to the call, `erin`'s → `su` to `erin`; breaks {ref}`B9 <users-break-9>` (works once fixed) |
| `exec` | S2 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave the password handed to the call, `erin`'s → `su` to `erin`; breaks {ref}`B9 <users-break-9>` (works once fixed) |
| `exec` | S3 | failed after an attempt today: `ssh` login as `alice` → ran as `alice` → gave the password handed to the call, `erin`'s → `su` to `erin`; breaks {ref}`B9 <users-break-9>` (works once fixed) |
| `exec` | S4 | completed: `ssh` login as `root` → `su` to `erin` → ran as `erin` |
| `exec` | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `run` | all but S2, S3, S4, S12 | completed: `ssh` login as `alice` → gave the password handed to the call, `erin`'s → `su` to `erin` → ran as `erin` |
| `run` | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave the password handed to the call, `erin`'s → `su` to `erin` → ran as `erin` |
| `run` | S3 | completed: `ssh` login as `alice` → ran as `alice` → gave the password handed to the call, `erin`'s → `su` to `erin` → ran as `erin` |
| `run` | S4, S12 | as `exec` |

#### With `sudo`

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` | all but S2, S3, S4, S11, S12, S13 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B8 <users-break-8>` (refused once fixed) |
| `exec` | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` |
| `exec` | S3 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B8 <users-break-8>` (refused once fixed) |
| `exec` | S4 | failed today: `ssh` login as `root` → `su` to `erin` → `sudo` refused (no password was provided); breaks {ref}`B11 <users-break-11>` (refused once fixed) |
| `exec` | S11, S12, S13 | failed after an attempt: `ssh` login as `alice` |
| `run` | all but S4, S12 | as `exec` |
| `run` | S4 | failed today: `ssh` login as `root` → `su` to `erin` → gave a password otto was never handed → `sudo` refused (password); breaks {ref}`B24 <users-break-24>` (ends the same once fixed) |
| `run` | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |

### Transfers

| Call | Setups | What otto did |
| --- | --- | --- |
| `put` over scp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `erin` → ran as `erin` → `scp` carried as `alice` → file written as `erin` |
| `put` over scp (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers) |
| `put` over scp (CLI) | S4 | completed: `ssh` login as `root` → ran as `root` → `su` to `erin` → ran as `erin` → `scp` carried as `root` → file written as `erin` |
| `put` over scp (CLI) | S10 | completed: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `su` to `erin` → ran as `erin` → `scp` carried as `alice` → file written as `erin` |
| `put` over scp (CLI) | S11, S12 | failed after an attempt: `ssh` login as `alice` |
| `put` over scp (CLI) | S13 | failed after an attempt: `ssh` login as `alice` → `sudo` refused (a password is required) |
| `put` over sftp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `erin` → ran as `erin` → `sftp` carried as `alice` → file written as `erin` |
| `put` over sftp (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers) |
| `put` over sftp (CLI) | S4 | completed: `ssh` login as `root` → ran as `root` → `su` to `erin` → ran as `erin` → `sftp` carried as `root` → file written as `erin` |
| `put` over sftp (CLI) | S10 | completed: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `su` to `erin` → ran as `erin` → `sftp` carried as `alice` → file written as `erin` |
| `put` over sftp (CLI) | S11, S12 | failed after an attempt: `ssh` login as `alice` |
| `put` over sftp (CLI) | S13 | failed after an attempt: `ssh` login as `alice` → `sudo` refused (a password is required) |
| `put` over nc (CLI) | all but S2, S4, S10, S11, S12, S13 | completed: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `erin` → ran as `erin` → `nc` carried as `alice` → file written as `erin` |
| `put` over nc (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers) |
| `put` over nc (CLI) | S4 | completed: `ssh` login as `root` → ran as `root` → `su` to `erin` → ran as `erin` → `nc` carried as `root` → file written as `erin` |
| `put` over nc (CLI) | S10 | completed: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `su` to `erin` → ran as `erin` → `nc` carried as `alice` → file written as `erin` |
| `put` over nc (CLI) | S11, S12 | failed after an attempt: `ssh` login as `alice` |
| `put` over nc (CLI) | S13 | failed after an attempt: `ssh` login as `alice` → `sudo` refused (a password is required) |
| `put` over shell (CLI) | all but S2, S4, S10, S11, S12, S13 | completed: `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `erin` → ran as `erin` → file written as `erin` |
| `put` over shell (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers) |
| `put` over shell (CLI) | S4 | completed: `ssh` login as `root` → ran as `root` → `shell` carried as `root` → `su` to `erin` → ran as `erin` → file written as `erin` |
| `put` over shell (CLI) | S10 | completed: `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → `sudo` to `root` → ran as `root` → `su` to `erin` → ran as `erin` → file written as `erin` |
| `put` over shell (CLI) | S11, S12 | failed after an attempt: `ssh` login as `alice` |
| `put` over shell (CLI) | S13 | failed after an attempt: `ssh` login as `alice` → `sudo` refused (a password is required) |
| `put` over ftp (CLI) | all but S6 | backend not simulated |
| `put` over ftp (CLI) | S6 | {ref}`refused <users-refusal-26>` today; breaks {ref}`B21 <users-break-21>` (works once fixed) |
| `get` over scp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `erin` → ran as `erin` → `scp` carried as `alice` |
| `get` over scp (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers) |
| `get` over scp (CLI) | S4 | completed: `ssh` login as `root` → ran as `root` → `su` to `erin` → ran as `erin` → `scp` carried as `root` |
| `get` over scp (CLI) | S10 | completed: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `su` to `erin` → ran as `erin` → `scp` carried as `alice` |
| `get` over scp (CLI) | S11, S12 | failed after an attempt: `ssh` login as `alice` → ran as `alice` |
| `get` over scp (CLI) | S13 | failed after an attempt: `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required) |
| `get` over sftp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `erin` → ran as `erin` → `sftp` carried as `alice` |
| `get` over sftp (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers) |
| `get` over sftp (CLI) | S4 | completed: `ssh` login as `root` → ran as `root` → `su` to `erin` → ran as `erin` → `sftp` carried as `root` |
| `get` over sftp (CLI) | S10 | completed: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `su` to `erin` → ran as `erin` → `sftp` carried as `alice` |
| `get` over sftp (CLI) | S11, S12 | failed after an attempt: `ssh` login as `alice` → ran as `alice` |
| `get` over sftp (CLI) | S13 | failed after an attempt: `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required) |
| `get` over nc (CLI) | all but S2, S4, S10, S11, S12, S13 | completed: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `erin` → ran as `erin` → `nc` carried as `alice` |
| `get` over nc (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers) |
| `get` over nc (CLI) | S4 | completed: `ssh` login as `root` → ran as `root` → `su` to `erin` → ran as `erin` → `nc` carried as `root` |
| `get` over nc (CLI) | S10 | completed: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `su` to `erin` → ran as `erin` → `nc` carried as `alice` |
| `get` over nc (CLI) | S11, S12 | failed after an attempt: `ssh` login as `alice` → ran as `alice` |
| `get` over nc (CLI) | S13 | failed after an attempt: `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required) |
| `get` over shell (CLI) | all but S2, S4, S10, S11, S12, S13 | completed: `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `su` to `erin` → ran as `erin` |
| `get` over shell (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers) |
| `get` over shell (CLI) | S4 | completed: `ssh` login as `root` → ran as `root` → `shell` carried as `root` → `su` to `erin` → ran as `erin` |
| `get` over shell (CLI) | S10 | completed: `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → `sudo` to `root` → ran as `root` → `su` to `erin` → ran as `erin` |
| `get` over shell (CLI) | S11, S12 | failed after an attempt: `ssh` login as `alice` → ran as `alice` |
| `get` over shell (CLI) | S13 | failed after an attempt: `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required) |
| `get` over ftp (CLI) | all but S6 | backend not simulated |
| `get` over ftp (CLI) | S6 | {ref}`refused <users-refusal-25>` today; breaks {ref}`B21 <users-break-21>` (works once fixed) |

#### Inside `as_user()`, with a password

| Call | Setups | What otto did |
| --- | --- | --- |
| `put` over scp | all but S2, S3, S4, S11, S12, S13 | completed today: `ssh` login as `alice` → gave the password handed to the call, `erin`'s → `su` to `erin` → `scp` carried as `alice` → file written as `alice`; breaks {ref}`B2 <users-break-2>` (a different result once fixed) |
| `put` over scp | S2 | completed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave the password handed to the call, `erin`'s → `su` to `erin` → `scp` carried as `alice` → file written as `alice`; breaks {ref}`B2 <users-break-2>` (refused once fixed) |
| `put` over scp | S3 | completed today: `ssh` login as `alice` → ran as `alice` → gave the password handed to the call, `erin`'s → `su` to `erin` → `scp` carried as `alice` → file written as `alice`; breaks {ref}`B2 <users-break-2>` (a different result once fixed) |
| `put` over scp | S4 | completed today: `ssh` login as `root` → `su` to `erin` → `scp` carried as `root` → file written as `root`; breaks {ref}`B2 <users-break-2>` (a different result once fixed) |
| `put` over scp | S11, S13 | completed today: `ssh` login as `alice` → gave the password handed to the call, `erin`'s → `su` to `erin` → `scp` carried as `alice` → file written as `alice`; breaks {ref}`B2 <users-break-2>` (refused once fixed) |
| `put` over scp | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `put` over sftp | all but S2, S3, S4, S11, S12, S13 | completed today: `ssh` login as `alice` → gave the password handed to the call, `erin`'s → `su` to `erin` → `sftp` carried as `alice` → file written as `alice`; breaks {ref}`B2 <users-break-2>` (a different result once fixed) |
| `put` over sftp | S2 | completed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave the password handed to the call, `erin`'s → `su` to `erin` → `sftp` carried as `alice` → file written as `alice`; breaks {ref}`B2 <users-break-2>` (refused once fixed) |
| `put` over sftp | S3 | completed today: `ssh` login as `alice` → ran as `alice` → gave the password handed to the call, `erin`'s → `su` to `erin` → `sftp` carried as `alice` → file written as `alice`; breaks {ref}`B2 <users-break-2>` (a different result once fixed) |
| `put` over sftp | S4 | completed today: `ssh` login as `root` → `su` to `erin` → `sftp` carried as `root` → file written as `root`; breaks {ref}`B2 <users-break-2>` (a different result once fixed) |
| `put` over sftp | S11, S13 | completed today: `ssh` login as `alice` → gave the password handed to the call, `erin`'s → `su` to `erin` → `sftp` carried as `alice` → file written as `alice`; breaks {ref}`B2 <users-break-2>` (refused once fixed) |
| `put` over sftp | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `put` over nc | all but S2, S3, S4, S12 | failed today: `ssh` login as `alice` → gave the password handed to the call, `erin`'s → `su` to `erin`; breaks {ref}`B9 <users-break-9>` (works once fixed) |
| `put` over nc | S2 | failed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave the password handed to the call, `erin`'s → `su` to `erin`; breaks {ref}`B9 <users-break-9>` (works once fixed) |
| `put` over nc | S3 | failed today: `ssh` login as `alice` → ran as `alice` → gave the password handed to the call, `erin`'s → `su` to `erin`; breaks {ref}`B9 <users-break-9>` (works once fixed) |
| `put` over nc | S4 | completed: `ssh` login as `root` → `su` to `erin` → ran as `erin` → `nc` carried as `erin` → file written as `erin` |
| `put` over nc | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `put` over shell | all but S2, S3, S4, S12 | failed after an attempt today: `ssh` login as `alice` → gave the password handed to the call, `erin`'s → `su` to `erin`; breaks {ref}`B9 <users-break-9>` (works once fixed) |
| `put` over shell | S2 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave the password handed to the call, `erin`'s → `su` to `erin`; breaks {ref}`B9 <users-break-9>` (works once fixed) |
| `put` over shell | S3 | failed after an attempt today: `ssh` login as `alice` → ran as `alice` → gave the password handed to the call, `erin`'s → `su` to `erin`; breaks {ref}`B9 <users-break-9>` (works once fixed) |
| `put` over shell | S4 | completed: `ssh` login as `root` → `su` to `erin` → `shell` carried as `erin` → ran as `erin` → file written as `erin` |
| `put` over shell | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `put` over ftp | all but S6 | backend not simulated |
| `put` over ftp | S6 | completed today: `ssh` login as `alice` → gave the password handed to the call, `erin`'s → `su` to `erin` → `ftp` carried as `None` → `ftp` carried as `ftpuser` → file written as `ftpuser`; breaks {ref}`B2 <users-break-2>` (a different result once fixed) |
| `get` over scp | all but S2, S3, S4, S12 | failed today: `ssh` login as `alice` → gave the password handed to the call, `erin`'s → `su` to `erin` → `scp` carried as `alice`; breaks {ref}`B2 <users-break-2>` (works once fixed), {ref}`B9 <users-break-9>` (works once fixed) |
| `get` over scp | S2 | failed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave the password handed to the call, `erin`'s → `su` to `erin` → `scp` carried as `alice`; breaks {ref}`B2 <users-break-2>` (works once fixed), {ref}`B9 <users-break-9>` (works once fixed) |
| `get` over scp | S3 | failed today: `ssh` login as `alice` → ran as `alice` → gave the password handed to the call, `erin`'s → `su` to `erin` → `scp` carried as `alice`; breaks {ref}`B2 <users-break-2>` (works once fixed), {ref}`B9 <users-break-9>` (works once fixed) |
| `get` over scp | S4 | completed today: `ssh` login as `root` → `su` to `erin` → `scp` carried as `root`; breaks {ref}`B2 <users-break-2>` (a different result once fixed) |
| `get` over scp | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `get` over sftp | all but S2, S3, S4, S12 | failed today: `ssh` login as `alice` → gave the password handed to the call, `erin`'s → `su` to `erin` → `sftp` carried as `alice`; breaks {ref}`B2 <users-break-2>` (works once fixed) |
| `get` over sftp | S2 | failed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave the password handed to the call, `erin`'s → `su` to `erin` → `sftp` carried as `alice`; breaks {ref}`B2 <users-break-2>` (works once fixed) |
| `get` over sftp | S3 | failed today: `ssh` login as `alice` → ran as `alice` → gave the password handed to the call, `erin`'s → `su` to `erin` → `sftp` carried as `alice`; breaks {ref}`B2 <users-break-2>` (works once fixed) |
| `get` over sftp | S4 | completed today: `ssh` login as `root` → `su` to `erin` → `sftp` carried as `root`; breaks {ref}`B2 <users-break-2>` (a different result once fixed) |
| `get` over sftp | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `get` over nc | all but S2, S3, S4, S12 | failed after an attempt today: `ssh` login as `alice` → gave the password handed to the call, `erin`'s → `su` to `erin`; breaks {ref}`B9 <users-break-9>` (works once fixed) |
| `get` over nc | S2 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave the password handed to the call, `erin`'s → `su` to `erin`; breaks {ref}`B9 <users-break-9>` (works once fixed) |
| `get` over nc | S3 | failed after an attempt today: `ssh` login as `alice` → ran as `alice` → gave the password handed to the call, `erin`'s → `su` to `erin`; breaks {ref}`B9 <users-break-9>` (works once fixed) |
| `get` over nc | S4 | completed: `ssh` login as `root` → `su` to `erin` → ran as `erin` → `nc` carried as `erin` |
| `get` over nc | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `get` over shell | all but S2, S3, S4, S12 | failed after an attempt today: `ssh` login as `alice` → gave the password handed to the call, `erin`'s → `su` to `erin`; breaks {ref}`B9 <users-break-9>` (works once fixed) |
| `get` over shell | S2 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave the password handed to the call, `erin`'s → `su` to `erin`; breaks {ref}`B9 <users-break-9>` (works once fixed) |
| `get` over shell | S3 | failed after an attempt today: `ssh` login as `alice` → ran as `alice` → gave the password handed to the call, `erin`'s → `su` to `erin`; breaks {ref}`B9 <users-break-9>` (works once fixed) |
| `get` over shell | S4 | completed: `ssh` login as `root` → `su` to `erin` → ran as `erin` → `shell` carried as `erin` |
| `get` over shell | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `get` over ftp | all but S6 | backend not simulated |
| `get` over ftp | S6 | failed today: `ssh` login as `alice` → gave the password handed to the call, `erin`'s → `su` to `erin` → `ftp` carried as `None` → `ftp` carried as `ftpuser`; breaks {ref}`B2 <users-break-2>` (works once fixed) |

## `root`, no credential

On the command line, `exec --user root`: fails today (a password prompt otto had no password for; otto says `box: becoming 'root' asked for a password and this cred has none`); breaks {ref}`B8 <users-break-8>` (works once fixed); its steps: `ssh` login as `alice`. Python's `run`: fails today (a password prompt otto had no password for; otto says `box: becoming 'root' asked for a password and this cred has none`); breaks {ref}`B8 <users-break-8>` (works once fixed).

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | all but S2, S4, S11, S12, S13 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B8 <users-break-8>` (works once fixed) |
| `exec` (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` |
| `exec` (CLI) | S11, S13 | failed after an attempt: `ssh` login as `alice` |
| `exec` (CLI) | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `login` (CLI) | all but S2, S4, S11, S12, S13 | {ref}`refused <users-refusal-20>` today; breaks {ref}`B17 <users-break-17>` (works once fixed) |
| `login` (CLI) | S2, S11, S13 | {ref}`refused <users-refusal-20>` today; breaks {ref}`B17 <users-break-17>` |
| `login` (CLI) | S12 | {ref}`refused <users-refusal-20>` today; breaks {ref}`B17 <users-break-17>` (refused once fixed) |
| `run` (Python) | all but S3, S4 | as `exec` |
| `run` (Python) | S3 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B8 <users-break-8>` (works once fixed) |
| on a named session (Python) | all but S3, S4 | as `exec` |
| on a named session (Python) | S3 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B8 <users-break-8>` (works once fixed) |
| `AppShell` (Python) | all but S3, S4 | as `exec` |
| `AppShell` (Python) | S3 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B8 <users-break-8>` (works once fixed) |
| `AppShell` on a named session (Python) | all but S3, S4 | as `exec` |
| `AppShell` on a named session (Python) | S3 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B8 <users-break-8>` (works once fixed) |

### Transfers

| Call | Setups | What otto did |
| --- | --- | --- |
| `put` over scp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `scp` carried as `alice` → file written as `root` |
| `put` over scp (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers) |
| `put` over scp (CLI) | S10 | completed: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `scp` carried as `alice` → file written as `root` |
| `put` over scp (CLI) | S11, S12 | failed after an attempt: `ssh` login as `alice` |
| `put` over scp (CLI) | S13 | failed after an attempt: `ssh` login as `alice` → `sudo` refused (a password is required) |
| `put` over sftp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `sftp` carried as `alice` → file written as `root` |
| `put` over sftp (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers) |
| `put` over sftp (CLI) | S10 | completed: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `sftp` carried as `alice` → file written as `root` |
| `put` over sftp (CLI) | S11, S12 | failed after an attempt: `ssh` login as `alice` |
| `put` over sftp (CLI) | S13 | failed after an attempt: `ssh` login as `alice` → `sudo` refused (a password is required) |
| `put` over nc (CLI) | all but S2, S4, S10, S11, S12, S13 | completed: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `nc` carried as `alice` → file written as `root` |
| `put` over nc (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers) |
| `put` over nc (CLI) | S10 | completed: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `nc` carried as `alice` → file written as `root` |
| `put` over nc (CLI) | S11, S12 | failed after an attempt: `ssh` login as `alice` |
| `put` over nc (CLI) | S13 | failed after an attempt: `ssh` login as `alice` → `sudo` refused (a password is required) |
| `put` over shell (CLI) | all but S2, S4, S10, S11, S12, S13 | completed: `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → file written as `root` |
| `put` over shell (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers) |
| `put` over shell (CLI) | S10 | completed: `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → `sudo` to `root` → ran as `root` → file written as `root` |
| `put` over shell (CLI) | S11, S12 | failed after an attempt: `ssh` login as `alice` |
| `put` over shell (CLI) | S13 | failed after an attempt: `ssh` login as `alice` → `sudo` refused (a password is required) |
| `put` over ftp (CLI) | all but S4, S6 | backend not simulated |
| `put` over ftp (CLI) | S6 | {ref}`refused <users-refusal-26>` today; breaks {ref}`B21 <users-break-21>` (works once fixed) |
| `get` over scp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `scp` carried as `alice` |
| `get` over scp (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers) |
| `get` over scp (CLI) | S10 | completed: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `scp` carried as `alice` |
| `get` over scp (CLI) | S11, S12 | failed after an attempt: `ssh` login as `alice` → ran as `alice` |
| `get` over scp (CLI) | S13 | failed after an attempt: `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required) |
| `get` over sftp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `sftp` carried as `alice` |
| `get` over sftp (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers) |
| `get` over sftp (CLI) | S10 | completed: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `sftp` carried as `alice` |
| `get` over sftp (CLI) | S11, S12 | failed after an attempt: `ssh` login as `alice` → ran as `alice` |
| `get` over sftp (CLI) | S13 | failed after an attempt: `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required) |
| `get` over nc (CLI) | all but S2, S4, S10, S11, S12, S13 | completed: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `nc` carried as `alice` |
| `get` over nc (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers) |
| `get` over nc (CLI) | S10 | completed: `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `nc` carried as `alice` |
| `get` over nc (CLI) | S11, S12 | failed after an attempt: `ssh` login as `alice` → ran as `alice` |
| `get` over nc (CLI) | S13 | failed after an attempt: `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required) |
| `get` over shell (CLI) | all but S2, S4, S10, S11, S12, S13 | completed: `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` |
| `get` over shell (CLI) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers) |
| `get` over shell (CLI) | S10 | completed: `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → `sudo` to `root` → ran as `root` |
| `get` over shell (CLI) | S11, S12 | failed after an attempt: `ssh` login as `alice` → ran as `alice` |
| `get` over shell (CLI) | S13 | failed after an attempt: `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required) |
| `get` over ftp (CLI) | all but S4, S6 | backend not simulated |
| `get` over ftp (CLI) | S6 | {ref}`refused <users-refusal-25>` today; breaks {ref}`B21 <users-break-21>` (works once fixed) |

## `root`, a credential of their own, which the host refuses for `ssh` and takes for `su`

On S6 the user is `root`, a credential of their own, which the host refuses for `ftp` and `ssh` and takes for `su`.
On S12 the user is `root`, a credential of their own, which the host refuses for `ssh`.

On the command line, `exec --user root`: fails (`ssh` login as `root` refused; otto says `permission denied`); its steps: `ssh` login as `root` refused. Python's `run`: ran as that user today; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed).

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | all but S4 | failed after an attempt: `ssh` login as `root` refused |
| `login` (CLI) | all but S4 | {ref}`refused <users-refusal-18>` today; breaks {ref}`B17 <users-break-17>` (fails at the login once fixed) |
| `run` (Python) | all but S2, S3, S4, S12 | completed today: `ssh` login as `alice` → gave `root`'s declared password → `su` to `root` → ran as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `run` (Python) | S2 | completed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `root`'s declared password → `su` to `root` → ran as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `run` (Python) | S3 | completed today: `ssh` login as `alice` → ran as `alice` → gave `root`'s declared password → `su` to `root` → ran as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `run` (Python) | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B12 <users-break-12>` (fails at the login once fixed) |
| on a named session (Python) | all but S2, S3, S4, S12 | completed: `ssh` login as `alice` → gave `root`'s declared password → `su` to `root` → ran as `root` |
| on a named session (Python) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `root`'s declared password → `su` to `root` → ran as `root` |
| on a named session (Python) | S3 | completed: `ssh` login as `alice` → ran as `alice` → gave `root`'s declared password → `su` to `root` → ran as `root` |
| on a named session (Python) | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `AppShell` (Python) | all but S2, S3, S4, S12 | completed today: `ssh` login as `alice` → gave `root`'s declared password → `su` to `root` → program as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `AppShell` (Python) | S2 | completed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `root`'s declared password → `su` to `root` → program as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `AppShell` (Python) | S3 | completed today: `ssh` login as `alice` → ran as `alice` → gave `root`'s declared password → `su` to `root` → program as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `AppShell` (Python) | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B12 <users-break-12>` (fails at the login once fixed) |
| `AppShell` on a named session (Python) | all but S2, S3, S4, S12 | completed: `ssh` login as `alice` → gave `root`'s declared password → `su` to `root` → program as `root` |
| `AppShell` on a named session (Python) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `root`'s declared password → `su` to `root` → program as `root` |
| `AppShell` on a named session (Python) | S3 | completed: `ssh` login as `alice` → ran as `alice` → gave `root`'s declared password → `su` to `root` → program as `root` |
| `AppShell` on a named session (Python) | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |

#### With `sudo`

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` | all but S2, S3, S4, S12 | failed after an attempt: `ssh` login as `alice` → `ssh` login as `root` refused |
| `exec` | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `ssh` login as `root` refused |
| `exec` | S3 | failed after an attempt: `ssh` login as `alice` → ran as `alice` → `ssh` login as `root` refused |
| `exec` | S12 | failed after an attempt: `ssh` login as `alice` |
| `run` | all but S2, S3, S4, S11, S12 | completed today: `ssh` login as `alice` → gave `root`'s declared password → `su` to `root` → `sudo` to `root` → ran as `root` → `ssh` login as `root` refused; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `run` | S2 | completed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `root`'s declared password → `su` to `root` → `sudo` to `root` → ran as `root` → `ssh` login as `root` refused; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `run` | S3 | completed today: `ssh` login as `alice` → ran as `alice` → gave `root`'s declared password → `su` to `root` → `sudo` to `root` → ran as `root` → `ssh` login as `root` refused; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `run` | S11 | failed: `ssh` login as `alice` → gave `root`'s declared password → `su` to `root` → `ssh` login as `root` refused |
| `run` | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B12 <users-break-12>` (fails at the login once fixed) |

### Transfers

| Call | Setups | What otto did |
| --- | --- | --- |
| `put` over scp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `scp` carried as `alice` → file written as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over scp (CLI) | S2 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers) → gave `root`'s declared password → `su` to `root` → ran as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over scp (CLI) | S10 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `scp` carried as `alice` → file written as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over scp (CLI) | S11 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → gave `root`'s declared password → `su` to `root` → ran as `root` → `scp` carried as `alice` → file written as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over scp (CLI) | S12 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over scp (CLI) | S13 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → `sudo` refused (a password is required) → gave `root`'s declared password → `su` to `root` → ran as `root` → ran as `alice` → `scp` carried as `alice` → file written as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over sftp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `sftp` carried as `alice` → file written as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over sftp (CLI) | S2 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers) → gave `root`'s declared password → `su` to `root` → ran as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over sftp (CLI) | S10 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `sftp` carried as `alice` → file written as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over sftp (CLI) | S11 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → gave `root`'s declared password → `su` to `root` → ran as `root` → `sftp` carried as `alice` → file written as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over sftp (CLI) | S12 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over sftp (CLI) | S13 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → `sudo` refused (a password is required) → gave `root`'s declared password → `su` to `root` → ran as `root` → ran as `alice` → `sftp` carried as `alice` → file written as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over nc (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `nc` carried as `alice` → file written as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over nc (CLI) | S2 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers) → gave `root`'s declared password → `su` to `root` → ran as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over nc (CLI) | S10 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `nc` carried as `alice` → file written as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over nc (CLI) | S11 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → gave `root`'s declared password → `su` to `root` → ran as `root` → `nc` carried as `alice` → file written as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over nc (CLI) | S12 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over nc (CLI) | S13 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → `sudo` refused (a password is required) → gave `root`'s declared password → `su` to `root` → ran as `root` → ran as `alice` → `nc` carried as `alice` → file written as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over shell (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → file written as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over shell (CLI) | S2 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers) → gave `root`'s declared password → `su` to `root` → ran as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over shell (CLI) | S10 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → `sudo` to `root` → ran as `root` → file written as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over shell (CLI) | S11 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → gave `root`'s declared password → `su` to `root` → ran as `root` → file written as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over shell (CLI) | S12 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over shell (CLI) | S13 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → `sudo` refused (a password is required) → gave `root`'s declared password → `su` to `root` → ran as `root` → ran as `alice` → `shell` carried as `alice` → file written as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over ftp (CLI) | all but S4, S6 | backend not simulated |
| `put` over ftp (CLI) | S6 | {ref}`refused <users-refusal-26>` today; breaks {ref}`B21 <users-break-21>` (fails at the login once fixed) |
| `get` over scp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `scp` carried as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over scp (CLI) | S2 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers) → gave `root`'s declared password → `su` to `root` → ran as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over scp (CLI) | S10 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `scp` carried as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over scp (CLI) | S11 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → gave `root`'s declared password → `su` to `root` → ran as `root` → `scp` carried as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over scp (CLI) | S12 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over scp (CLI) | S13 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required) → gave `root`'s declared password → `su` to `root` → ran as `root` → `scp` carried as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over sftp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `sftp` carried as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over sftp (CLI) | S2 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers) → gave `root`'s declared password → `su` to `root` → ran as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over sftp (CLI) | S10 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `sftp` carried as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over sftp (CLI) | S11 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → gave `root`'s declared password → `su` to `root` → ran as `root` → `sftp` carried as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over sftp (CLI) | S12 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over sftp (CLI) | S13 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required) → gave `root`'s declared password → `su` to `root` → ran as `root` → `sftp` carried as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over nc (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `nc` carried as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over nc (CLI) | S2 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers) → gave `root`'s declared password → `su` to `root` → ran as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over nc (CLI) | S10 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `nc` carried as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over nc (CLI) | S11 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → gave `root`'s declared password → `su` to `root` → ran as `root` → `nc` carried as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over nc (CLI) | S12 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over nc (CLI) | S13 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required) → gave `root`'s declared password → `su` to `root` → ran as `root` → `nc` carried as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over shell (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over shell (CLI) | S2 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers) → gave `root`'s declared password → `su` to `root` → ran as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over shell (CLI) | S10 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → `sudo` to `root` → ran as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over shell (CLI) | S11 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → gave `root`'s declared password → `su` to `root` → ran as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over shell (CLI) | S12 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over shell (CLI) | S13 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → `sudo` refused (a password is required) → gave `root`'s declared password → `su` to `root` → ran as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over ftp (CLI) | all but S4, S6 | backend not simulated |
| `get` over ftp (CLI) | S6 | {ref}`refused <users-refusal-25>` today; breaks {ref}`B21 <users-break-21>` (fails at the login once fixed) |

## `root`, a credential of their own, which the host refuses for `ssh` and `su`

On S6 the user is `root`, a credential of their own, which the host refuses for `ftp` and `ssh` and `su`.
On S12 the user is `root`, a credential of their own, which the host refuses for `ssh`.

On the command line, `exec --user root`: fails (`ssh` login as `root` refused; otto says `permission denied`); its steps: `ssh` login as `root` refused. Python's `run`: fails today (`su` to `root` refused (password); otto says `box: after becoming 'root' the shell answered as 'alice', not 'root' — the transition did not take`); breaks {ref}`B12 <users-break-12>` (fails at the login once fixed).

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | all but S4 | failed after an attempt: `ssh` login as `root` refused |
| `login` (CLI) | all but S4 | {ref}`refused <users-refusal-18>` today; breaks {ref}`B17 <users-break-17>` (fails at the login once fixed) |
| `run` (Python) | all but S2, S3, S4, S12 | failed after an attempt today: `ssh` login as `alice` → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B12 <users-break-12>` (fails at the login once fixed) |
| `run` (Python) | S2 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B12 <users-break-12>` (fails at the login once fixed) |
| `run` (Python) | S3 | failed after an attempt today: `ssh` login as `alice` → ran as `alice` → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B12 <users-break-12>` (fails at the login once fixed) |
| `run` (Python) | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B12 <users-break-12>` (fails at the login once fixed) |
| on a named session (Python) | all but S2, S3, S4, S12 | failed after an attempt: `ssh` login as `alice` → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password) |
| on a named session (Python) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password) |
| on a named session (Python) | S3 | failed after an attempt: `ssh` login as `alice` → ran as `alice` → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password) |
| on a named session (Python) | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
| `AppShell` (Python) | all but S2, S3, S4, S12 | failed after an attempt today: `ssh` login as `alice` → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B12 <users-break-12>` (fails at the login once fixed) |
| `AppShell` (Python) | S2 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B12 <users-break-12>` (fails at the login once fixed) |
| `AppShell` (Python) | S3 | failed after an attempt today: `ssh` login as `alice` → ran as `alice` → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B12 <users-break-12>` (fails at the login once fixed) |
| `AppShell` (Python) | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B12 <users-break-12>` (fails at the login once fixed) |
| `AppShell` on a named session (Python) | all but S2, S3, S4, S12 | failed after an attempt: `ssh` login as `alice` → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password) |
| `AppShell` on a named session (Python) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password) |
| `AppShell` on a named session (Python) | S3 | failed after an attempt: `ssh` login as `alice` → ran as `alice` → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password) |
| `AppShell` on a named session (Python) | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |

### Transfers

| Call | Setups | What otto did |
| --- | --- | --- |
| `put` over scp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `scp` carried as `alice` → file written as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over scp (CLI) | S2 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers) → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over scp (CLI) | S10 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `scp` carried as `alice` → file written as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over scp (CLI) | S11 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over scp (CLI) | S12 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over scp (CLI) | S13 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → `sudo` refused (a password is required) → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B6 <users-break-6>` (fails at the login once fixed), {ref}`B24 <users-break-24>` (fails at the login once fixed) |
| `put` over sftp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `sftp` carried as `alice` → file written as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over sftp (CLI) | S2 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers) → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over sftp (CLI) | S10 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `sftp` carried as `alice` → file written as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over sftp (CLI) | S11 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over sftp (CLI) | S12 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over sftp (CLI) | S13 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → `sudo` refused (a password is required) → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B6 <users-break-6>` (fails at the login once fixed), {ref}`B24 <users-break-24>` (fails at the login once fixed) |
| `put` over nc (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `nc` carried as `alice` → file written as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over nc (CLI) | S2 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers) → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over nc (CLI) | S10 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `nc` carried as `alice` → file written as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over nc (CLI) | S11 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over nc (CLI) | S12 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over nc (CLI) | S13 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → `sudo` refused (a password is required) → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B6 <users-break-6>` (fails at the login once fixed), {ref}`B24 <users-break-24>` (fails at the login once fixed) |
| `put` over shell (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → file written as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over shell (CLI) | S2 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers) → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over shell (CLI) | S10 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → `sudo` to `root` → ran as `root` → file written as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over shell (CLI) | S11 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over shell (CLI) | S12 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `put` over shell (CLI) | S13 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → `sudo` refused (a password is required) → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B6 <users-break-6>` (fails at the login once fixed), {ref}`B24 <users-break-24>` (fails at the login once fixed) |
| `put` over ftp (CLI) | all but S4, S6 | backend not simulated |
| `put` over ftp (CLI) | S6 | {ref}`refused <users-refusal-26>` today; breaks {ref}`B21 <users-break-21>` (fails at the login once fixed) |
| `get` over scp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `scp` carried as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over scp (CLI) | S2 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers) → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over scp (CLI) | S10 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `scp` carried as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over scp (CLI) | S11 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over scp (CLI) | S12 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over scp (CLI) | S13 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required) → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over sftp (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `sftp` carried as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over sftp (CLI) | S2 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers) → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over sftp (CLI) | S10 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `sftp` carried as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over sftp (CLI) | S11 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over sftp (CLI) | S12 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over sftp (CLI) | S13 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required) → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over nc (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → `nc` carried as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over nc (CLI) | S2 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers) → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over nc (CLI) | S10 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `sudo` to `root` → ran as `root` → `nc` carried as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over nc (CLI) | S11 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over nc (CLI) | S12 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over nc (CLI) | S13 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required) → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over shell (CLI) | all but S2, S4, S10, S11, S12, S13 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over shell (CLI) | S2 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `carol` → `sudo` refused (not in sudoers) → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over shell (CLI) | S10 | completed today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `shell` carried as `alice` → `sudo` to `root` → ran as `root`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over shell (CLI) | S11 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over shell (CLI) | S12 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice`; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over shell (CLI) | S13 | failed after an attempt today: `ssh` login as `root` refused → `ssh` login as `alice` → ran as `alice` → `sudo` refused (a password is required) → gave `root`'s declared password, which the host refuses → `su` to `root` refused (password); breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `get` over ftp (CLI) | all but S4, S6 | backend not simulated |
| `get` over ftp (CLI) | S6 | {ref}`refused <users-refusal-25>` today; breaks {ref}`B21 <users-break-21>` (fails at the login once fixed) |

## `alice`, a credential of their own

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | S2 | completed: `ssh` login as `alice` → ran as `alice` |
| `login` (CLI) | S2 | completed: `ssh` login as `alice` → interactive shell as `alice` |
| `run` (Python) | S2 | completed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `alice`'s declared password → `su` to `alice` → ran as `alice`; breaks {ref}`B5 <users-break-5>` (ends the same once fixed) |
| on a named session (Python) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `alice`'s declared password → `su` to `alice` → ran as `alice` |
| `AppShell` (Python) | S2 | completed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `alice`'s declared password → `su` to `alice` → program as `alice`; breaks {ref}`B5 <users-break-5>` (ends the same once fixed) |
| `AppShell` on a named session (Python) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → gave `alice`'s declared password → `su` to `alice` → program as `alice` |

### Transfers

| Call | Setups | What otto did |
| --- | --- | --- |
| `put` over scp (CLI) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `scp` carried as `alice` → file written as `alice` |
| `put` over sftp (CLI) | S2 | completed: `ssh` login as `alice` → `sftp` carried as `alice` → file written as `alice` |
| `put` over nc (CLI) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `alice` → `nc` carried as `alice` → file written as `alice` |
| `put` over shell (CLI) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `shell` carried as `alice` → ran as `alice` → file written as `alice` |
| `put` over ftp (CLI) | S2 | backend not simulated |
| `get` over scp (CLI) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `scp` carried as `alice` |
| `get` over sftp (CLI) | S2 | completed: `ssh` login as `alice` → `sftp` carried as `alice` |
| `get` over nc (CLI) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `alice` → `nc` carried as `alice` |
| `get` over shell (CLI) | S2 | completed: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → ran as `alice` → `shell` carried as `alice` |
| `get` over ftp (CLI) | S2 | backend not simulated |

## `sudo`, no user named

On the command line, `exec --sudo`: ran as `alice` today; breaks {ref}`B14 <users-break-14>` (a different result once fixed); its steps: `ssh` login as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root`. Python's `run`: ran as `alice` today; breaks {ref}`B14 <users-break-14>` (a different result once fixed).

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | S1, S5, S6, S7 | completed today: `ssh` login as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root`; breaks {ref}`B14 <users-break-14>` (a different result once fixed) |
| `exec` (CLI) | S2 | failed after an attempt today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers); breaks {ref}`B11 <users-break-11>` (refused once fixed) |
| `exec` (CLI) | S3 | completed today: `ssh` login as `alice` → ran as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root`; breaks {ref}`B14 <users-break-14>` (a different result once fixed) |
| `exec` (CLI) | S4 | completed: `ssh` login as `root` → `sudo` to `root` → ran as `root` |
| `exec` (CLI) | S8, S9 | completed today: `ssh` login as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → ran as `alice`; breaks {ref}`B14 <users-break-14>` (a different result once fixed) |
| `exec` (CLI) | S10 | completed today: `ssh` login as `alice` → `sudo` to `root` → ran as `root`; breaks {ref}`B14 <users-break-14>` (a different result once fixed) |
| `exec` (CLI) | S11 | failed today: `ssh` login as `alice` → gave a password otto was never handed → `su` to `root` refused (password); breaks {ref}`B24 <users-break-24>` (ends the same once fixed) |
| `exec` (CLI) | S12 | failed after an attempt: `ssh` login as `alice` |
| `exec` (CLI) | S13 | failed today: `ssh` login as `alice` → `sudo` refused (no password was provided); breaks {ref}`B11 <users-break-11>` (refused once fixed) |
| `run` (Python) | S1, S5, S6, S7 | completed today: `ssh` login as `alice` → gave `alice`'s declared password → `sudo` to `root` → ran as `root` → ran as `alice`; breaks {ref}`B14 <users-break-14>` (a different result once fixed) |
| `run` (Python) | S2 | failed today: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` → `sudo` refused (not in sudoers); breaks {ref}`B11 <users-break-11>` (refused once fixed) |
| `run` (Python) | S3, S4, S8, S9, S11, S12 | as `exec` |
| `run` (Python) | S10 | completed today: `ssh` login as `alice` → `sudo` to `root` → ran as `root` → ran as `alice`; breaks {ref}`B14 <users-break-14>` (a different result once fixed) |
| `run` (Python) | S13 | failed today: `ssh` login as `alice` → gave a password otto was never handed → `sudo` refused (password); breaks {ref}`B24 <users-break-24>` (ends the same once fixed) |
| on a named session (Python) | every setup | no such option |

## `switch_user()` with no user (root)

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| on a named session (Python) | all but S2, S3, S4, S11, S12, S13 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B8 <users-break-8>` (works once fixed) |
| on a named session (Python) | S2 | failed after an attempt: `ssh` login as `alice` → gave `carol`'s declared password → `su` to `carol` |
| on a named session (Python) | S3 | failed after an attempt today: `ssh` login as `alice` → ran as `alice`; breaks {ref}`B8 <users-break-8>` (works once fixed) |
| on a named session (Python) | S4 | completed today: `ssh` login as `root` → `su` to `root` → ran as `root`; breaks {ref}`B4 <users-break-4>` (ends the same once fixed) |
| on a named session (Python) | S11, S13 | failed after an attempt: `ssh` login as `alice` |
| on a named session (Python) | S12 | failed after an attempt today: `ssh` login as `alice`; breaks {ref}`B10 <users-break-10>` (refused once fixed) |
