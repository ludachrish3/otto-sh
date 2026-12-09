<!-- GENERATED FILE -- do not edit by hand.
     scripts/render_identity_page.py renders this from the identity record in
     tests/unit/host_record/record/. Run
     `uv run python -m scripts.render_identity_page` to regenerate it;
     tests/unit/docs/test_identity_page.py fails when it is stale. -->

# Acting as a user

*Reference.*

```{important}
What otto did against simulated hosts, not yet measured on a real one: see
{ref}`what that means <users-stand-ins>`.
```

What otto does when you run a command, copy a file or log in as another user
(`--user`, `user=`, `as_user()`, `sudo`), for each kind of host and each kind of
user.

On the command line, `otto host <host> exec`, `put`, `get` and `login` each take
`--user` ({doc}`exec`, {doc}`put`, {doc}`get`, {doc}`login`), and `exec` also takes
`--sudo`. `run`, named sessions, `AppShell`, `as_user()` and `sudo=` are Python
only ({doc}`index`, {doc}`capabilities/privilege`). A *named session* is one from
`open_session()` ({ref}`named-sessions-vs-exec`); an `AppShell` drives a program
with a prompt of its own ({doc}`../../extend/drive-an-application`); `nc` and
`shell` are ways to carry a file, beside `scp`, `sftp` and `ftp`
({doc}`connections`).

(users-stand-ins)=

Each call on these pages was made once against in-memory stand-ins for a host: simulated hosts
inside otto's test suite. *Checked* means checked against the simulation. Only a
real host can confirm the work was done as that user, and nothing here has been
measured on one yet. These pages call those calls *the runs*.

How a user is declared, and what `user=` means on each family, is on
{doc}`capabilities/privilege` and {doc}`families`. Where the promise is broken
today, and every refusal, is on {doc}`users/breaks`.

## The promise

When a call names a user, it should look as if that user, holding credentials of
their own for everything, did the work, with nothing in between. That covers `run`,
`exec`, a named session, an `AppShell`, `put`, `get`, `login`, and the commands otto
types itself to carry a transfer. These pages call this *the promise*. In detail:

- A command, an interactive shell, the read of a file you `get` and the final write
  of a file you `put` are the user's, with that user's permissions. Carrying the file
  and staging it on the way may be done by other accounts.
- With no user named, the work is for the user of the innermost enclosing
  `as_user()`, or on a container the service's declared user, or else the host's
  login.
- Where a user's credential declares a login of their own, otto uses it. A user whose
  own login the server refuses is a refused credential, and the call ends there.
- A user other than root with no credential that applies is reached by a plain
  switch where it is not challenged; otherwise through root.
- Where the host has the user, a permitted way of being them exists, and that way can
  be combined with what the call needs, the call is not refused. Otherwise it is
  refused before the payload is carried, and the refusal names what is missing.
- What fails after that (a permission changed, a connection lost) is a failure of
  the run, not a refusal. A denial by the host comes at the final write and changes
  nothing at the destination.
- Nothing is let through that leaves the work done as another account.

## What affects you today

The breaks a command-line call meets whose result changes once fixed, on the plain
setup of each kind of host only: a host's page shows what its other setups add.
First a call that completes today but will end otherwise (it gives no sign), then
one that fails, then one otto refuses.

- A unix host over ssh, `put` and `get` over `scp`, `sftp`, `nc`, `shell`, for `root`, a credential of their own, which the host refuses for `ssh` and takes for `su`; `root`, a credential of their own, which the host refuses for `ssh` and `su`: completes today; will fail once fixed, when the host refuses the user's own login. {ref}`B6 <users-break-6>`, [#1823](https://github.com/ludachrish3/otto-sh/issues/1823).
- A unix host over ssh, `exec`, for `bob`, a credential for `telnet` only; `erin`, no credential; `root`, no credential: fails today (otto says `box: becoming 'bob' asked for a password and this cred has none`); will work once fixed. {ref}`B8 <users-break-8>`, [#1823](https://github.com/ludachrish3/otto-sh/issues/1823).
- A unix host over ssh, `login`, for `bob`, a credential of their own; `bob`, a credential for `telnet` only; `erin`, no credential; `root`, no credential: {ref}`refused <users-refusal-18>` today; will work once fixed. {ref}`B17 <users-break-17>`, [#1823](https://github.com/ludachrish3/otto-sh/issues/1823).
- A unix host over ssh, `login`, for `root`, a credential of their own, which the host refuses for `ssh` and takes for `su`; `root`, a credential of their own, which the host refuses for `ssh` and `su`: {ref}`refused <users-refusal-18>` today; will fail once fixed, when the host refuses the user's own login. {ref}`B17 <users-break-17>`, [#1823](https://github.com/ludachrish3/otto-sh/issues/1823).
- The local host, `login`, for no user named; `carol`, the host's login; `bob`, a credential of their own: {ref}`refused <users-refusal-17>` today; will work once fixed. {ref}`B23 <users-break-23>`, [#1837](https://github.com/ludachrish3/otto-sh/issues/1837).
- A unix host over telnet, `login`, for `bob`, a credential of their own: {ref}`refused <users-refusal-18>` today; will work once fixed. {ref}`B17 <users-break-17>`, [#1823](https://github.com/ludachrish3/otto-sh/issues/1823).
- A unix host over telnet, `put` and `get` over `ftp`, for `alice`, the host's login; `bob`, a credential of their own: {ref}`refused <users-refusal-26>` today; will work once fixed. {ref}`B21 <users-break-21>`, [#1823](https://github.com/ludachrish3/otto-sh/issues/1823).
- A unix host on a console, `login`, for `bob`, a credential of their own: {ref}`refused <users-refusal-18>` today; will work once fixed. {ref}`B17 <users-break-17>`, [#1823](https://github.com/ludachrish3/otto-sh/issues/1823).
- A unix host on a console, `put` and `get` over `shell`, for `bob`, a credential of their own: {ref}`refused <users-refusal-31>` today; will work once fixed. {ref}`B22 <users-break-22>`, [#1823](https://github.com/ludachrish3/otto-sh/issues/1823).
- An embedded device over telnet, `login`, for no user named: {ref}`refused <users-refusal-16>` today; will work once fixed. {ref}`B23 <users-break-23>`, [#1836](https://github.com/ludachrish3/otto-sh/issues/1836).
- An embedded device over telnet, `login`, for `alice`, no credential: {ref}`refused <users-refusal-16>` today; will be refused once fixed, by a refusal that names what is missing. {ref}`B23 <users-break-23>`, [#1836](https://github.com/ludachrish3/otto-sh/issues/1836).

## Summary

For the plain setup of each kind of host (the one the others vary), each kind of
user and each verb, as a live call: the command line's verbs first, then Python's.
Calls inside `as_user()`, `sudo` with a user, and the other setups of a host
(`sudo`'s form, a hook, a proxied login, no `su`, ...) are on each host's page.
*On a named session*: with a user, `switch_user()` on the session; with
none, a `run` on it. Each phrase in a cell is explained under
[How to read a cell](#how-to-read-a-cell).

The users in the tables (`alice`, `bob`, `carol`, `dave`, `erin`, `root`) are examples. Find your row by how the user is
declared in the host's `creds` in your lab ({doc}`../../configuration/host-sources`,
{ref}`cred-protocols`):

| Row | In the host's `creds` |
| --- | --- |
| `alice`, the host's login | `{"login": "alice", "password": "…"}`, first in the list: the first entry is the default login |
| `bob`, a credential of their own | `{"login": "bob", "password": "…"}` |
| `bob`, a credential for `telnet` only | `{"login": "bob", "password": "…", "protocols": ["telnet"]}` |
| `carol`, reached through `alice` | `{"login": "carol", "proxy": "su", "via": "alice", "password": "…"}` |
| `dave`, reached through `alice` then `carol` | `{"login": "dave", "proxy": "su", "via": "carol", "password": "…"}` |
| `erin`, no credential | no entry for them |
| `root`, no credential | no entry for them |
| `root`, a credential of their own, which the host refuses for `ssh` and takes for `su` | `{"login": "root", "password": "…"}` |
| `root`, a credential of their own, which the host refuses for `ssh` and `su` | `{"login": "root", "password": "…"}` |

For example, on a unix host over `ssh` where `bob` has a credential of
their own,

```bash
otto --lab my_lab host router1 exec "whoami" --user bob
```

is the row `bob`, a credential of their own, column `exec`.

### A unix host over ssh

The plain setup: login `alice`; has `sudo` (asks for a password) and `su`. See {doc}`every cell, and how it differs on 12 other setups <users/unix-ssh>`.

| User | `exec` (CLI) | `put` (CLI) | `get` (CLI) | `login` (CLI) | `run` (Python) | on a named session (Python) | `AppShell` (Python) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| no user named | ran as `alice` | `scp`, `sftp`, `nc`, `shell`: written as `alice`; `ftp`: backend not simulated | `scp`, `sftp`, `nc`, `shell`: fetched (who read it is not shown); `ftp`: backend not simulated | shell as `alice` | ran as `alice` | ran as `alice` | ran as `alice` |
| `alice`, the host's login | ran as that user | `scp`, `sftp`, `nc`, `shell`: written as that user; `ftp`: backend not simulated | `scp`, `sftp`, `nc`, `shell`: fetched (who read it is not shown); `ftp`: backend not simulated | shell as that user | ran as that user (by a route that will change: {ref}`B4 <users-break-4>`) | ran as that user (by a route that will change: {ref}`B4 <users-break-4>`) | ran as that user |
| `bob`, a credential of their own | ran as that user | `scp`, `sftp`, `nc`, `shell`: written as that user; `ftp`: backend not simulated | `scp`, `sftp`, `nc`, `shell`: fetched (who read it is not shown); `ftp`: backend not simulated | {ref}`refused <users-refusal-18>` today; breaks {ref}`B17 <users-break-17>` (works once fixed) | ran as that user (by a route that will change: {ref}`B5 <users-break-5>`) | ran as that user | ran as that user (by a route that will change: {ref}`B5 <users-break-5>`) |
| `bob`, a credential for `telnet` only | fails today (a password prompt otto had no password for; otto says `box: becoming 'bob' asked for a password and this cred has none`); breaks {ref}`B8 <users-break-8>` (works once fixed) | `scp`, `sftp`, `nc`, `shell`: written as that user; `ftp`: backend not simulated | `scp`, `sftp`, `nc`, `shell`: fetched (who read it is not shown); `ftp`: backend not simulated | {ref}`refused <users-refusal-19>` today; breaks {ref}`B17 <users-break-17>` (works once fixed) | fails today (a password prompt otto had no password for; otto says `box: becoming 'bob' asked for a password and this cred has none`); breaks {ref}`B8 <users-break-8>` (works once fixed) | fails today (a password prompt otto had no password for; otto says `box: becoming 'bob' asked for a password and this cred has none`); breaks {ref}`B8 <users-break-8>` (works once fixed) | fails today (a password prompt otto had no password for; otto says `box: becoming 'bob' asked for a password and this cred has none`); breaks {ref}`B8 <users-break-8>` (works once fixed) |
| `carol`, reached through `alice` | ran as that user | `scp`, `sftp`, `nc`, `shell`: written as that user (by a route that will change: {ref}`B7 <users-break-7>`); `ftp`: backend not simulated | `scp`, `sftp`, `nc`, `shell`: fetched (who read it is not shown; by a route that will change: {ref}`B7 <users-break-7>`); `ftp`: backend not simulated | shell as that user | ran as that user | ran as that user | ran as that user |
| `dave`, reached through `alice` then `carol` | ran as that user | `scp`, `sftp`, `nc`, `shell`: written as that user (by a route that will change: {ref}`B7 <users-break-7>`); `ftp`: backend not simulated | `scp`, `sftp`, `nc`, `shell`: fetched (who read it is not shown; by a route that will change: {ref}`B7 <users-break-7>`); `ftp`: backend not simulated | shell as that user | ran as that user | ran as that user | ran as that user |
| `erin`, no credential | fails today (a password prompt otto had no password for; otto says `box: becoming 'erin' asked for a password and this cred has none`); breaks {ref}`B8 <users-break-8>` (works once fixed) | `scp`, `sftp`, `nc`, `shell`: written as that user; `ftp`: backend not simulated | `scp`, `sftp`, `nc`, `shell`: fetched (who read it is not shown); `ftp`: backend not simulated | {ref}`refused <users-refusal-20>` today; breaks {ref}`B17 <users-break-17>` (works once fixed) | fails today (a password prompt otto had no password for; otto says `box: becoming 'erin' asked for a password and this cred has none`); breaks {ref}`B8 <users-break-8>` (works once fixed) | fails today (a password prompt otto had no password for; otto says `box: becoming 'erin' asked for a password and this cred has none`); breaks {ref}`B8 <users-break-8>` (works once fixed) | fails today (a password prompt otto had no password for; otto says `box: becoming 'erin' asked for a password and this cred has none`); breaks {ref}`B8 <users-break-8>` (works once fixed) |
| `root`, no credential | fails today (a password prompt otto had no password for; otto says `box: becoming 'root' asked for a password and this cred has none`); breaks {ref}`B8 <users-break-8>` (works once fixed) | `scp`, `sftp`, `nc`, `shell`: written as that user; `ftp`: backend not simulated | `scp`, `sftp`, `nc`, `shell`: fetched (who read it is not shown); `ftp`: backend not simulated | {ref}`refused <users-refusal-20>` today; breaks {ref}`B17 <users-break-17>` (works once fixed) | fails today (a password prompt otto had no password for; otto says `box: becoming 'root' asked for a password and this cred has none`); breaks {ref}`B8 <users-break-8>` (works once fixed) | fails today (a password prompt otto had no password for; otto says `box: becoming 'root' asked for a password and this cred has none`); breaks {ref}`B8 <users-break-8>` (works once fixed) | fails today (a password prompt otto had no password for; otto says `box: becoming 'root' asked for a password and this cred has none`); breaks {ref}`B8 <users-break-8>` (works once fixed) |
| `root`, a credential of their own, which the host refuses for `ssh` and takes for `su` | fails (`ssh` login as `root` refused; otto says `permission denied`) | `scp`, `sftp`, `nc`, `shell`: written as that user today; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed); `ftp`: backend not simulated | `scp`, `sftp`, `nc`, `shell`: fetched today (who read it is not shown); breaks {ref}`B6 <users-break-6>` (fails at the login once fixed); `ftp`: backend not simulated | {ref}`refused <users-refusal-18>` today; breaks {ref}`B17 <users-break-17>` (fails at the login once fixed) | ran as that user today; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) | ran as that user | ran as that user today; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed) |
| `root`, a credential of their own, which the host refuses for `ssh` and `su` | fails (`ssh` login as `root` refused; otto says `permission denied`) | `scp`, `sftp`, `nc`, `shell`: written as that user today; breaks {ref}`B6 <users-break-6>` (fails at the login once fixed); `ftp`: backend not simulated | `scp`, `sftp`, `nc`, `shell`: fetched today (who read it is not shown); breaks {ref}`B6 <users-break-6>` (fails at the login once fixed); `ftp`: backend not simulated | {ref}`refused <users-refusal-18>` today; breaks {ref}`B17 <users-break-17>` (fails at the login once fixed) | fails today (`su` to `root` refused (password); otto says `box: after becoming 'root' the shell answered as 'alice', not 'root' — the transition did not take`); breaks {ref}`B12 <users-break-12>` (fails at the login once fixed) | fails (`su` to `root` refused (password); otto says `box: after becoming 'root' the shell answered as 'alice', not 'root' — the transition did not take`) | fails today (`su` to `root` refused (password); otto says `box: after becoming 'root' the shell answered as 'alice', not 'root' — the transition did not take`); breaks {ref}`B12 <users-break-12>` (fails at the login once fixed) |

### The local host

The plain setup: login `carol`; has `sudo` (asks for a password) and `su`. See {doc}`every cell <users/local>`.

| User | `exec` (CLI) | `put` (CLI) | `get` (CLI) | `login` (CLI) | `run` (Python) | on a named session (Python) | `AppShell` (Python) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| no user named | ran as `carol` | not simulated yet | not simulated yet | {ref}`refused <users-refusal-17>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) | ran as `carol` | ran as `carol` | ran as `carol` |
| `carol`, the host's login | ran as that user | not simulated yet | not simulated yet | {ref}`refused <users-refusal-17>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) | ran as that user (by a route that will change: {ref}`B4 <users-break-4>`) | ran as that user (by a route that will change: {ref}`B4 <users-break-4>`) | ran as that user |
| `bob`, a credential of their own | ran as that user | not simulated yet | not simulated yet | {ref}`refused <users-refusal-17>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) | ran as that user | ran as that user | ran as that user |

### A unix host over telnet

The plain setup: login `alice`; has `sudo` (asks for a password) and `su`. See {doc}`every cell <users/unix-telnet>`.

| User | `exec` (CLI) | `put` (CLI) | `get` (CLI) | `login` (CLI) | `run` (Python) | on a named session (Python) | `AppShell` (Python) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| no user named | ran as `alice` | `ftp`, `nc`, `shell`: written as `alice`; `scp`, `sftp`: backend not simulated | `ftp`, `nc`, `shell`: fetched (who read it is not shown); `scp`, `sftp`: backend not simulated | shell as `alice` | ran as `alice` | ran as `alice` | ran as `alice` |
| `alice`, the host's login | ran as that user | `ftp`: {ref}`refused <users-refusal-26>` today; breaks {ref}`B21 <users-break-21>` (works once fixed); `nc`, `shell`: written as that user; `scp`, `sftp`: backend not simulated | `ftp`: {ref}`refused <users-refusal-25>` today; breaks {ref}`B21 <users-break-21>` (works once fixed); `nc`, `shell`: fetched (who read it is not shown); `scp`, `sftp`: backend not simulated | shell as that user | ran as that user (by a route that will change: {ref}`B4 <users-break-4>`) | ran as that user (by a route that will change: {ref}`B4 <users-break-4>`) | ran as that user |
| `bob`, a credential of their own | ran as that user (by a route that will change: {ref}`B5 <users-break-5>`) | `ftp`: {ref}`refused <users-refusal-26>` today; breaks {ref}`B21 <users-break-21>` (works once fixed); `nc`, `shell`: written as that user (by a route that will change: {ref}`B5 <users-break-5>`); `scp`, `sftp`: backend not simulated | `ftp`: {ref}`refused <users-refusal-25>` today; breaks {ref}`B21 <users-break-21>` (works once fixed); `nc`, `shell`: fetched (who read it is not shown; by a route that will change: {ref}`B5 <users-break-5>`); `scp`, `sftp`: backend not simulated | {ref}`refused <users-refusal-18>` today; breaks {ref}`B17 <users-break-17>` (works once fixed) | ran as that user (by a route that will change: {ref}`B5 <users-break-5>`) | ran as that user | ran as that user (by a route that will change: {ref}`B5 <users-break-5>`) |

### A unix host on a console

The plain setup: login `alice`; has `sudo` (asks for a password) and `su`. See {doc}`every cell <users/unix-console>`.

| User | `exec` (CLI) | `put` (CLI) | `get` (CLI) | `login` (CLI) | `run` (Python) | on a named session (Python) | `AppShell` (Python) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| no user named | ran as `alice` | `shell`: written as `alice`; `scp`, `sftp`, `ftp`: backend not simulated | `shell`: fetched (who read it is not shown); `scp`, `sftp`, `ftp`: backend not simulated | shell as `alice` | ran as `alice` | {ref}`refused <users-refusal-13>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) | {ref}`refused <users-refusal-13>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
| `alice`, the host's login | ran as that user | `shell`: written as that user; `scp`, `sftp`, `ftp`: backend not simulated | `shell`: fetched (who read it is not shown); `scp`, `sftp`, `ftp`: backend not simulated | shell as that user | ran as that user (by a route that will change: {ref}`B4 <users-break-4>`) | {ref}`refused <users-refusal-13>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) | {ref}`refused <users-refusal-13>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |
| `bob`, a credential of their own | ran as that user | `shell`: {ref}`refused <users-refusal-31>` today; breaks {ref}`B22 <users-break-22>` (works once fixed); `scp`, `sftp`, `ftp`: backend not simulated | `shell`: {ref}`refused <users-refusal-31>` today; breaks {ref}`B22 <users-break-22>` (works once fixed); `scp`, `sftp`, `ftp`: backend not simulated | {ref}`refused <users-refusal-18>` today; breaks {ref}`B17 <users-break-17>` (works once fixed) | ran as that user | {ref}`refused <users-refusal-13>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) | {ref}`refused <users-refusal-13>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) |

### An embedded device over telnet

The plain setup: no accounts. See {doc}`every cell <users/embedded-telnet>`.

| User | `exec` (CLI) | `put` (CLI) | `get` (CLI) | `login` (CLI) | `run` (Python) | on a named session (Python) | `AppShell` (Python) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| no user named | ran as `(device shell)` | completed (whose it was is not shown) | fetched (who read it is not shown) | {ref}`refused <users-refusal-16>` today; breaks {ref}`B23 <users-break-23>` (works once fixed) | ran as `(device shell)` | ran as `(device shell)` | ran as `(device shell)` |
| `alice`, no credential | {ref}`refused: cannot be done on this host <users-refusal-2>` | {ref}`refused: undecided whether this stays <users-refusal-33>` | {ref}`refused: undecided whether this stays <users-refusal-34>` | {ref}`refused <users-refusal-16>` today; breaks {ref}`B23 <users-break-23>` (refused once fixed) | {ref}`refused: cannot be done on this host <users-refusal-2>` | fails today (otto says `switch_user is not supported on this host's sessions`); breaks {ref}`B13 <users-break-13>` (refused once fixed) | fails today (otto says `Calc(user='alice'): switch_user is not supported on this host's sessions`); breaks {ref}`B13 <users-break-13>` (refused once fixed) |

### A container

The plain setup: its parent is a unix host over `ssh`. See {doc}`every cell, and how it differs on 1 other setup <users/container>`.

| User | `exec` (CLI) | `put` (CLI) | `get` (CLI) | `login` (CLI) | `run` (Python) | on a named session (Python) | `AppShell` (Python) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| no user named | ran as `app` | not simulated yet | not simulated yet | shell as `app` | ran as `app` | ran as `app` | ran as `app` |
| `svc`, named on the call; the service declares them | ran as that user | not simulated yet | not simulated yet | shell as that user | ran as that user | fails today (otto says `box.shop.api: switch_user on session 'aux': a container session's user is fixed when it opens (docker exec -u); open the session as that user with open_session(name, user=...)`); breaks {ref}`B15 <users-break-15>` (works once fixed) | ran as that user |
| `worker`, named on the call | ran as that user | not simulated yet | not simulated yet | shell as that user | ran as that user | fails today (otto says `box.shop.api: switch_user on session 'aux': a container session's user is fixed when it opens (docker exec -u); open the session as that user with open_session(name, user=...)`); breaks {ref}`B15 <users-break-15>` (works once fixed) | ran as that user |
| no user named; the service declares `svc` | ran as that user | not simulated yet | not simulated yet | not tried | ran as that user | not tried | not tried |

## How to read a cell

A cell on a kind of host's page starts with how the call ended, then the steps
otto took, joined by →, each said once, in the order it first took them. A
summary cell says only how the call ended and whose the work was. Each phrase the
pages use:

- *ran as that user*, *ran as `x`*: the checked result shows the command ran as the named user, or as another account.
- *written as that user*: the checked result shows whose the file is.
- *shell as that user*: the interactive shell `login` gives was that user's.
- *fetched (who read it is not shown)*: a `get` is checked for the bytes it fetched; whom the source was read as shows only as a break.
- *completed (whose it was is not shown)*: the result names no account.
- *fails (…)*: the call failed: the brackets name the step it stopped at and the first sentence of what otto said.
- *refused today; breaks Bn*: otto refused the call, and the refusal is itself the break: the link goes to otto's message.
- *refused: cannot be done on this host*: the device or a library makes it impossible.
- *refused: undecided whether this stays*: refused today; whether it should stay is not decided.
- *… (by a route that will change: Bn)*: the call ends as the promise says, but otto gets there in a way the promise does not allow; fixing Bn changes only the way.
- *… today; breaks Bn (… once fixed)*: how the call ends today, and the break that changes how it ends; the brackets after Bn say how it ends once fixed.
- *not tried*: the runs did not make that call for that user.
- *backend not simulated*: the host offers that backend; the runs do not simulate it.
- *not simulated yet*: the host has the verb; the runs do not simulate it yet.
- *completed*: the call returned its result.
- *failed*: the call returned a failed result.
- *failed after an attempt*: the call raised an error after it had started the work.
- *no such option*: the call has no such option on this kind of host.
- *`ssh` login as `alice`*: an `ssh` login, and its account.
- *`ssh` login as `alice` refused*: an `ssh` login the host refused.
- *line login as `alice`*: a login on a telnet or console line, and its account.
- *local shell as `alice`*: a shell started on the local host, and its account.
- *`docker exec` on the parent as `alice`*: `docker exec` on the container's parent, and as whom.
- *container shell as `alice`*: a shell in the container, and its account.
- *gave …*: a password prompt, answered: whose password, the next lines say.
- *`su` to `bob`*: a switch of user with `su`.
- *`su` to `bob` refused (password)*: a switch with `su` that the host refused, and why.
- *`sudo` to `bob`*: a switch of user with the means named (`sudo` or `su`).
- *`sudo` refused (password)*: a `sudo` the host refused, and why.
- *ran as `alice`*: who a command ran as.
- *`scp` carried as `alice`*: who carried the file over `scp`.
- *`sftp` carried as `alice`*: who carried the file over `sftp`.
- *`shell` carried as `alice`*: who carried the file through the shell.
- *`ftp` carried as `alice`*: who carried the file over `ftp`.
- *`nc` carried as `alice`*: who carried the file over `nc`.
- *program as `alice`*: who a program ran as.
- *device shell read*: the device shell read the file (the device has one identity).
- *device shell write*: the device shell wrote the file.
- *device shell truncate*: the device shell truncated the file.
- *gave `bob`'s declared password*: the password a credential in the lab declares for that user (*for `ssh`*: the credential is scoped to it).
- *gave the password handed to the call*: a `password=` on the call, a named session's method or an enclosing `as_user()`.
- *gave a password otto was never handed*: otto typed a password it was never given.
- *which the host refuses*: the host refuses that password for the switch or `sudo` it answered.
- *interactive shell as `x`*: on `login`, whose the shell you get is.
- *file written as `x`*: on `put`, whose the file is once written. Who *carried* it may be another account: the promise allows that.
- *`ssh` login as `alice` → `ssh` login as `bob`*: the first login is the host's own connection, which every call opens; the second is the call's own login as the user.
- *as `exec`*: the cell is the same, word for word, as the `exec` row of the same table.

How a call ends *once fixed* is a prediction: what the design says the call will do
after the fix, read from the design by rule, not something the runs observed. Follow
it on the break's issue. Where the ending awaits a ruling, a cell says *breaks Bn*
with no ending.
