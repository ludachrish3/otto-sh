# Docker container identity: `--user`, `--sudo` and app shells (#1788, #1793)

**Status:** approved by Chris 2026-12-08, for 0.22.0. Reviewed by Astra and Fable over two rounds.

## Why

A user on 0.21 reports that `--user` on a container "got hung up on user credentials", and that an
application shell does not work inside a container. Chris: it is critical that the user can be
changed when entering a Docker container, and that an application shell can run inside one. The
Python API and CLI this settles must be durable; a later conformance effort fills the gaps left
here.

## Measured on the bed, 2026-12-08

test3, `DockerContainerHost` driven directly, on project1's `api` (alpine:3.20, root) and a
throwaway alpine running as uid 1000 (`app`, passwords set, no `sudo`).

- `exec` with `user=`, `sudo=True`, `user=root`: correct on both. `sudo` is `docker exec -u root`.
- `run(sudo=True)`: fails on both with `sh: sudo: not found`. otto types `sudo -S …` into the
  container's shell (`PosixPrivilege._elevate`), and a container host has no credentials. On an
  image that has `sudo` and runs as a non-root user with a password, that prompt is never answered:
  the likeliest cause of the reported hang.
- `run(id)` then `run(id, user=nobody)` on one host: `RuntimeError`, the run channel is bound to
  the first user.
- `AppShell(host, user=X)`: `LoginProxyError` after 5 s. otto types `su` inside the container.
- `AppShell(host)` with no user, and on an `open_session(terminal=True)` session: works.

## The rule

On a container, identity is chosen by `docker exec -u` when a channel opens. otto never types `su`
or `sudo` inside a container.

## Design

1. **`sudo=True` is the root identity.** `run(sudo=True)`, single commands, sequences and otto's own
   commands, is normalized to the root identity before the generic elevation and terminal checks,
   sharing one decision with `exec`. `sudo` and `user` together are refused, as on `exec`.
2. **One persistent run channel per identity.** Run channels are internal named sessions owned by
   the container's session manager, keyed by the requested identity string verbatim (`"1000"`,
   `"app"` and `"app:grp"` are different keys; nothing is canonicalized). `run(user=X)` uses X's
   channel and opens `docker exec -it -u X <cid> sh` on first use. The default identity (the
   declared `user`, else the image's `USER`) is the existing default channel, and `send`/`expect`
   stay on it. Each session receives its identity explicitly and is stamped with it as its
   `current_user`. The host-global "bound user" state and its `RuntimeError` are removed.
3. **An unknown user fails fast** with Docker's own message, and registers nothing.
4. **Channel budget: no otto cap.** A live channel is never closed by otto. When the parent's sshd
   refuses a new channel, that call fails with an error naming the identities that hold channels
   and pointing at `close()` or `exec(user=…)`, which holds none. Nothing is retried.
5. **`open_session(name, user=X)`** becomes a public keyword on `BaseHost.open_session` and the
   `Host` protocol, dry run included. It is named `user`, as on `run`, `exec`, `login`, `put` and
   `AppShell`. On a container it opens the channel as X. On other families it opens the session and
   switches it to X, which `SessionManager.open_session(as_user=)` already does; no family that
   calls `open_session(name)` without it changes behaviour.
6. **App shells.** `AppShell(host, user=X)` passes `user=X` to `open_session` on hosts whose
   identity is chosen at open (containers), and only when a user is set; other families keep
   open-then-switch. A borrowed container session whose user differs is refused up front, naming
   `open_session(user=…)`.
7. **Host-level `as_user(X)` on a container** types nothing: it is a task-local scope that routes
   `run` to X's channel and `exec` to `-u X`, and nests and resets correctly (otto's toolchain
   install uses `as_user(ROOT_LOGIN)`). Host-level `switch_user(X)` makes X the host's default
   identity, so `send`/`expect` follow. Switching users inside an already-open container session
   (`HostSession.switch_user`/`as_user`) is refused up front.
8. **`login --user`** is unchanged: it already runs `docker exec -it -u X … /bin/sh`.

## Out of scope (left as gaps, for the post-0.22 conformance effort)

- Container sessions without a terminal (`open_session(terminal=False)`, `run(terminal=False)`).
  They stay refused. They would need stderr merged inside the container and a way to stop the
  command inside the container on timeout. An app shell in a container runs on a terminal.
- The other container conformance cells: timeout, cancel, output, log, dry-run (#1794).

## Behaviour changes to document

- A first `run(user=X)` no longer captures `send`/`expect`; they stay on the default identity.
- Each identity's channel keeps its own working directory and environment.
- Switching users inside an open container session is refused rather than attempted.
- `capabilities.run_user` stays `chown`; `SessionIdentity.bound_at_open` is reworded.

## Tests

- Unit: sudo normalization (single, sequences, owned commands); per-identity channels open, reuse
  and close; the ambient scope's routing and nesting; the refusals; `AppShell` passes `as_user`
  only on a container; `run_login`'s built command.
- Bed: on test3's alpine root container and a fixture-started non-root container that has `sudo`,
  `su` and a passworded user: `exec`/`run`/`login` with default, `user=nobody`, `user=root`,
  `sudo=True`, an unknown user and a declared user; `run(user=A)` then `run(user=B)`; the CLI's
  `otto host <container> run|exec --user/--sudo`; `AppShell` with and without a user. Each asserts
  bounded time and that no `sudo` or `su` was typed.
