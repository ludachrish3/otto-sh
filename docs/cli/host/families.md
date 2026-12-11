<!-- GENERATED FILE -- do not edit by hand.
     scripts/render_support_matrix.py renders this from the `capabilities`
     declaration on each host class, on every Sphinx build (docs/conf.py,
     builder-inited). Edits are overwritten. -->

# Host families

*Reference.*

What each family of host declares for `run`, `exec`, `put` and `get`: its
`user=` answer, session identity and transfer backends. What a command's exit
code, output and timeout mean on each kind of host is
{ref}`Command contracts <command-contracts>`.

The kinds of host do not all answer the four verbs the same way. A serial
console has no second user to become; a container has no credentials for one;
a unix box has both. Each row below is what that family's host class
**declares** in its `capabilities` object. What a run **measured** against
real hardware, cell by cell, is in {doc}`../../architecture/support-matrix`.
Whether `--user` works on your kind of host, and how otto becomes that user, is in
{doc}`users`: what otto did when run against simulated hosts, not yet measured on a
real one.

A class registered from your own repository must declare one too:
`register_host_class` refuses a class without it.

## What the `user=` answers mean

| answer | what it means |
|---|---|
| `authenticate` | The verb rides a connection opened AS that user, so it runs with that user's real credentials and permissions rather than an elevation from the login user. |
| `chown` | The verb runs as the login identity, elevating where it must, and switches the result to the named user -- a `chown` over files that have landed, or `docker exec -u` for a command. The named user's own credentials are never needed. |
| `switch` | The verb runs in a shell session switched to that user, reached the way an interactive login reaches them -- directly, or by replaying the proxy hops their cred declares. On an SSH host, a user with a direct cred is instead authenticated on a connection of their own. |
| `ignored` | The argument is accepted and validated, and has no other effect. |
| `refused` | The verb raises `NotImplementedError`, and refuses under a dry run too. On `run` and `exec` it is `UnsupportedOptionError`, carrying the family's declared reason. |

## Where a session's identity comes from

`run` drives a **persistent** session; `exec`, `put` and `get` are stateless. So
`run(user=)` is a question about an identity that already exists, and each family
answers it one of the ways below.

| identity | what it means |
|---|---|
| `as_user scoped` | `async with host.as_user(...)` switches the live session and restores the previous identity when the block exits. |
| `bound at open` | Each user's channel picks its user when it opens; `as_user` and `switch_user` route calls to another user's channel, and nothing switches a live shell. |
| `none` | The connection's own identity is the only identity there is; nothing switches it. |

## The families

**Progress bar** is about the family's own transfer leg: whether the bytes move
through a backend that can report while they are moving. Per-backend strides
are published with the backends themselves, in {ref}`matrix-progress-promises`.

| family | how selected | `run(user=)` | `exec(user=)` | `put(user=)` | `get(user=)` | progress bar | session identity | transfer | note |
|---|---|---|---|---|---|---|---|---|---|
| `unix` | `os_type: unix` | `switch` | `switch` | `chown` | `chown` | yes | `as_user scoped` | `ftp`, `nc`, `scp`, `sftp` and `shell` | `exec --user` reaches any login — direct creds authenticate on their own SSH connection; otherwise, and on a proxied or hooked host, it runs in a pooled shell opened as that user. `put`/`get --user` act with that user's permissions: a user with no direct cred, and root when root's own login is refused, are reached by moving the files as the login and elevating (sudo when the login can use it, else su with root's password); any other user with a direct cred, root included, is authenticated on their own SSH connection. Never over the `ftp` backend, which authenticates separately with its own credentials. `scp`, `sftp` and `nc` fan a batch out under `max_concurrent_transfers`; `shell` and `ftp` move one file at a time. |
| `embedded` | `os_type: embedded` | `refused` | `refused` | `refused` | `refused` | yes | `none` | `console` and `tftp` | A serial console has no user to switch to, and transfer ownership follows the connection's own identity. Refuses `put`/`get` with `--recursive`; moves one file at a time, with or without `--no-concurrency`. |
| `zephyr` | `os_type: zephyr` | `refused` | `refused` | `refused` | `refused` | yes | `none` | `console` and `tftp` | A serial console has no user to switch to, and transfer ownership follows the connection's own identity. Refuses `put`/`get` with `--recursive`; moves one file at a time, with or without `--no-concurrency`. |
| `container` | a `[docker]` service, started by `otto docker compose up` (see {doc}`../docker/index`) | `chown` | `chown` | `chown` | `ignored` | no | `bound at open` | the parent host's own backend for the staging leg, then `docker cp` across the container boundary; the run's `--concurrency` setting governs the staging leg | `user=` defaults to the service's declared user, and falls back to the image's own `USER` when neither is set. Each user `run` is asked for has a channel of its own (`docker exec -u`); `sudo` is `root`'s. |
| `local` | implicit -- the machine otto itself runs on | `switch` | `switch` | `refused` | `refused` | no | `as_user scoped` | `shutil.copy2` on the machine's own filesystem, one file at a time | `run` and `exec` switch from the invoking user as a unix host switches from its login; local copies keep the invoking user's ownership, so `put` and `get` take no `user=`. |

The CLI pages for the verbs themselves — {doc}`exec`,
{doc}`put`, {doc}`get` — say how to pass `--user`; this
page says what each family will do with it.
