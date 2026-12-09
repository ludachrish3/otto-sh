<!-- GENERATED FILE -- do not edit by hand.
     scripts/render_identity_page.py renders this from the identity record in
     tests/unit/host_record/record/. Run
     `uv run python -m scripts.render_identity_page` to regenerate it;
     tests/unit/docs/test_identity_page.py fails when it is stale. -->

# Acting as a user: a container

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

`put` and `get`: not simulated yet, so no table shows them.

- S1: its parent is a unix host over `ssh` (`container-on-unix-ssh`)
- S2: its parent is the local host (`container-on-local`)

## No user named

On the command line, `exec`: ran as `app`; its steps: `ssh` login as `alice` → `docker exec` on the parent as `alice` → ran as `app`. Python's `run`: ran as `app`.

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | S1 | completed: `ssh` login as `alice` → `docker exec` on the parent as `alice` → ran as `app` |
| `exec` (CLI) | S2 | completed: local shell as `carol` → `docker exec` on the parent as `carol` → ran as `app` |
| `login` (CLI) | S1 | completed: `ssh` login as `alice` → `docker exec` on the parent as `alice` → container shell as `app` → interactive shell as `app` |
| `login` (CLI) | S2 | {ref}`refused <users-refusal-15>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
| `run` (Python) | S1 | completed: `ssh` login as `alice` → `docker exec` on the parent as `alice` → container shell as `app` → ran as `app` |
| `run` (Python) | S2 | {ref}`refused <users-refusal-14>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
| on a named session (Python) | S1 | completed: `ssh` login as `alice` → `docker exec` on the parent as `alice` → container shell as `app` → ran as `app` |
| on a named session (Python) | S2 | {ref}`refused <users-refusal-14>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
| `AppShell` (Python) | S1 | completed: `ssh` login as `alice` → `docker exec` on the parent as `alice` → container shell as `app` → program as `app` |
| `AppShell` (Python) | S2 | {ref}`refused <users-refusal-14>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
| `AppShell` on a named session (Python) | S1 | completed: `ssh` login as `alice` → `docker exec` on the parent as `alice` → container shell as `app` → program as `app` |
| `AppShell` on a named session (Python) | S2 | {ref}`refused <users-refusal-14>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |

## `svc`, named on the call; the service declares them

On the command line, `exec --user svc`: ran as that user; its steps: `ssh` login as `alice` → `docker exec` on the parent as `alice` → ran as `svc`. Python's `run`: ran as that user.

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | S1 | completed: `ssh` login as `alice` → `docker exec` on the parent as `alice` → ran as `svc` |
| `exec` (CLI) | S2 | completed: local shell as `carol` → `docker exec` on the parent as `carol` → ran as `svc` |
| `login` (CLI) | S1 | completed: `ssh` login as `alice` → `docker exec` on the parent as `alice` → container shell as `svc` → interactive shell as `svc` |
| `login` (CLI) | S2 | {ref}`refused <users-refusal-15>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
| `run` (Python) | S1 | completed: `ssh` login as `alice` → `docker exec` on the parent as `alice` → container shell as `svc` → ran as `svc` |
| `run` (Python) | S2 | {ref}`refused <users-refusal-14>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
| on a named session (Python) | S1 | failed after an attempt today: `ssh` login as `alice` → `docker exec` on the parent as `alice` → container shell as `svc`; breaks {ref}`B15 <users-break-15>` (works once fixed) |
| on a named session (Python) | S2 | {ref}`refused <users-refusal-14>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
| `AppShell` (Python) | S1 | completed: `ssh` login as `alice` → `docker exec` on the parent as `alice` → container shell as `svc` → program as `svc` |
| `AppShell` (Python) | S2 | {ref}`refused <users-refusal-14>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
| `AppShell` on a named session (Python) | S1 | completed: `ssh` login as `alice` → `docker exec` on the parent as `alice` → container shell as `svc` → program as `svc` |
| `AppShell` on a named session (Python) | S2 | {ref}`refused <users-refusal-14>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |

## `worker`, named on the call

On the command line, `exec --user worker`: ran as that user; its steps: `ssh` login as `alice` → `docker exec` on the parent as `alice` → ran as `worker`. Python's `run`: ran as that user.

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | S1 | completed: `ssh` login as `alice` → `docker exec` on the parent as `alice` → ran as `worker` |
| `exec` (CLI) | S2 | completed: local shell as `carol` → `docker exec` on the parent as `carol` → ran as `worker` |
| `login` (CLI) | S1 | completed: `ssh` login as `alice` → `docker exec` on the parent as `alice` → container shell as `worker` → interactive shell as `worker` |
| `login` (CLI) | S2 | {ref}`refused <users-refusal-15>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
| `run` (Python) | S1 | completed: `ssh` login as `alice` → `docker exec` on the parent as `alice` → container shell as `worker` → ran as `worker` |
| `run` (Python) | S2 | {ref}`refused <users-refusal-14>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
| on a named session (Python) | S1 | failed after an attempt today: `ssh` login as `alice` → `docker exec` on the parent as `alice` → container shell as `app`; breaks {ref}`B15 <users-break-15>` (works once fixed) |
| on a named session (Python) | S2 | {ref}`refused <users-refusal-14>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
| `AppShell` (Python) | S1 | completed: `ssh` login as `alice` → `docker exec` on the parent as `alice` → container shell as `worker` → program as `worker` |
| `AppShell` (Python) | S2 | {ref}`refused <users-refusal-14>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
| `AppShell` on a named session (Python) | S1 | failed after an attempt today: `ssh` login as `alice` → `docker exec` on the parent as `alice` → container shell as `app`; breaks {ref}`B15 <users-break-15>` (works once fixed) |
| `AppShell` on a named session (Python) | S2 | {ref}`refused <users-refusal-14>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |

## No user named; the service declares `svc`

On the command line, `exec`: ran as `svc`; its steps: `ssh` login as `alice` → `docker exec` on the parent as `alice` → ran as `svc`. Python's `run`: ran as `svc`.

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | S1 | completed: `ssh` login as `alice` → `docker exec` on the parent as `alice` → ran as `svc` |
| `exec` (CLI) | S2 | completed: local shell as `carol` → `docker exec` on the parent as `carol` → ran as `svc` |
| `run` (Python) | S1 | completed: `ssh` login as `alice` → `docker exec` on the parent as `alice` → container shell as `svc` → ran as `svc` |
| `run` (Python) | S2 | {ref}`refused <users-refusal-14>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |

## `sudo`, no user named

On the command line, `exec --sudo`: ran as `root`; its steps: `ssh` login as `alice` → `docker exec` on the parent as `alice` → ran as `root`. Python's `run`: ran as `root`.

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| `exec` (CLI) | S1 | completed: `ssh` login as `alice` → `docker exec` on the parent as `alice` → ran as `root` |
| `exec` (CLI) | S2 | completed: local shell as `carol` → `docker exec` on the parent as `carol` → ran as `root` |
| `run` (Python) | S1 | completed: `ssh` login as `alice` → `docker exec` on the parent as `alice` → container shell as `root` → ran as `root` |
| `run` (Python) | S2 | {ref}`refused <users-refusal-14>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
| on a named session (Python) | every setup | no such option |

## `switch_user()` with no user (root)

### Commands

| Call | Setups | What otto did |
| --- | --- | --- |
| on a named session (Python) | S1 | failed after an attempt today: `ssh` login as `alice` → `docker exec` on the parent as `alice` → container shell as `app`; breaks {ref}`B15 <users-break-15>` (works once fixed) |
| on a named session (Python) | S2 | {ref}`refused <users-refusal-14>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
