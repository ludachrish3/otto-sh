<!-- GENERATED FILE -- do not edit by hand.
     scripts/render_identity_page.py renders this from the identity record in
     tests/unit/host_record/record/. Run
     `uv run python -m scripts.render_identity_page` to regenerate it;
     tests/unit/docs/test_identity_page.py fails when it is stale. -->

# Acting as a user: breaks and refusals

*Reference.*

```{important}
What otto did against simulated hosts, not yet measured on a real one: see
{ref}`what that means <users-stand-ins>`.
```

Where otto breaks the promise on {doc}`../users` today, every refusal it prints
when a call names a user, and what the runs leave out. All of it was read from
calls made against in-memory stand-ins for a host, not measured on a real host.

The pages show each user with the call's other options left as they are.
Of the 4725 calls tried, 2248 vary something else (a terminal, a mode, a
password on the call, an earlier call): they are read for the breaks and refusals
below but have no cell.

## Breaks of the promise

Each way a call breaks the promise today, with the issue that fixes it, the kinds
of host it shows on, in how many calls, and how those calls end once it is fixed.
A call counts once, whether its live run or its dry run shows the break, and the
same call is counted once on each setup of a host that tries it. A count is not
how common a break is.

How a call ends *once fixed* is a prediction: what the design says the call will do
after the fix, read from the design by rule, not something the runs observed. Follow
it on the break's issue. Where the ending awaits a ruling, a cell says *breaks Bn*
with no ending.

(users-break-1)=
**B1.** With no user named, the work is done as another account than the host's login: a `put`'s file is another account's, a `get` reads the source as another account, or the payload is carried as another account. Issue: [#1823](https://github.com/ludachrish3/otto-sh/issues/1823). Shows on 1 kind of host: a unix host over ssh, in 30 calls.

- 3 calls: will still complete once fixed, with the result the promise asks for.
- 1 call: will fail once fixed, when the host denies the user the write.
- 12 calls: will be refused once fixed, by a refusal that names what is missing.
- 14 calls: will work once fixed.

(users-break-2)=
**B2.** Inside `as_user()`, a `put` or `get` is carried, read or written as another account than the block's user. Issue: [#1823](https://github.com/ludachrish3/otto-sh/issues/1823). Shows on 2 kinds of host: a unix host over ssh, a unix host over telnet, in 152 calls.

- 2 calls: how it ends once fixed awaits a ruling.
- 69 calls: will still complete once fixed, with the result the promise asks for.
- 12 calls: will be refused once fixed, by a refusal that names what is missing.
- 69 calls: will work once fixed.

(users-break-3)=
**B3.** A `put` or `get` naming a user inside an `as_user()` block for another user fails with `StagingRefusedError`. Issue: [#1823](https://github.com/ludachrish3/otto-sh/issues/1823). Shows on 1 kind of host: a unix host over ssh, in 96 calls.

- 24 calls: will be refused once fixed, by a refusal that names what is missing.
- 72 calls: will work once fixed.

(users-break-4)=
**B4.** Asked to be the account the session already is, otto does work to become it: it types `su` to that account, or demands root to transfer as it. Issue: [#1833](https://github.com/ludachrish3/otto-sh/issues/1833). Shows on 4 kinds of host: a unix host over ssh, the local host, a unix host over telnet, a unix host on a console, in 99 calls.

- 11 calls: will still complete once fixed, with the result the promise asks for.
- 2 calls: will fail once fixed, when the host denies the user the write.
- 6 calls: will be refused once fixed, by a refusal that names what is missing.
- 56 calls: will end as it does today once fixed; only the way otto gets there changes.
- 24 calls: will work once fixed.

(users-break-5)=
**B5.** For a user with a credential of their own that the server accepts, a command, an application shell, a transfer or a `login` for them (named on the call or by `as_user()`) types a switch to that user in another account's session, in this call or in the earlier call that built the session it reuses (or fails trying), instead of doing the work on a login of theirs. Issue: [#1823](https://github.com/ludachrish3/otto-sh/issues/1823). Shows on 2 kinds of host: a unix host over ssh, a unix host over telnet, in 227 calls.

- 2 calls: how it ends once fixed awaits a ruling.
- 40 calls: will still complete once fixed, with the result the promise asks for.
- 2 calls: will fail once fixed, when the host denies the user the write.
- 20 calls: will be refused once fixed, by a refusal that names what is missing.
- 127 calls: will end as it does today once fixed; only the way otto gets there changes.
- 36 calls: will work once fixed.

(users-break-6)=
**B6.** For a user whose own declared login the server refuses (root here), otto reaches them another way (a switch, or the login and elevation) instead of ending at the refusal. Issue: [#1823](https://github.com/ludachrish3/otto-sh/issues/1823). Shows on 1 kind of host: a unix host over ssh, in 320 calls.

- 320 calls: will fail once fixed, when the host refuses the user's own login.

(users-break-7)=
**B7.** A `put` or `get` as a user whose credential declares a chain is placed through root, never through the chain; where the login cannot reach root it fails. Issue: [#1823](https://github.com/ludachrish3/otto-sh/issues/1823). Shows on 1 kind of host: a unix host over ssh, in 308 calls.

- 4 calls: will still complete once fixed, with the result the promise asks for.
- 82 calls: will fail once fixed, when the host denies the user the write.
- 44 calls: will be refused once fixed, by a refusal that names what is missing.
- 148 calls: will end as it does today once fixed; only the way otto gets there changes.
- 30 calls: will work once fixed.

(users-break-8)=
**B8.** A user with no credential that applies (root included) is not reached through root where the login can elevate: the call fails asking for a password. Issue: [#1823](https://github.com/ludachrish3/otto-sh/issues/1823). Shows on 3 kinds of host: a unix host over ssh, the local host, a unix host over telnet, in 170 calls.

- 16 calls: will be refused once fixed, by a refusal that names what is missing.
- 154 calls: will work once fixed.

(users-break-9)=
**B9.** A password given to `as_user()` answers the block's own switch but not the `su` typed by an operation inside it, which is never answered; the operation fails (asking for a password, unable to probe the userland, or with a bare failed result). Issue: [#1823](https://github.com/ludachrish3/otto-sh/issues/1823). Shows on 1 kind of host: a unix host over ssh, in 66 calls.

- 66 calls: will work once fixed.

(users-break-10)=
**B10.** On a host with no `su`, a switch to a user with no other means fails saying "a rejected password is the usual cause", instead of a refusal saying `su` is missing. Issue: [#1834](https://github.com/ludachrish3/otto-sh/issues/1834). Shows on 1 kind of host: a unix host over ssh, in 87 calls.

- 87 calls: will be refused once fixed, by a refusal that names what is missing.

(users-break-11)=
**B11.** When `sudo` refuses the user for a missing right (not in sudoers, or no password to give), otto does not say so: it fails listing a wrong password among possible causes, or returns a bare failed result. Issue: [#1834](https://github.com/ludachrish3/otto-sh/issues/1834). Shows on 1 kind of host: a unix host over ssh, in 51 calls.

- 51 calls: will be refused once fixed, by a refusal that names what is missing.

(users-break-12)=
**B12.** For a user with a declared credential of their own (root here), otto never tries that login: it types a switch in the login's session, and the call fails there. Issue: [#1823](https://github.com/ludachrish3/otto-sh/issues/1823). Shows on 1 kind of host: a unix host over ssh, in 27 calls.

- 27 calls: will fail once fixed, when the host refuses the user's own login.

(users-break-13)=
**B13.** On an embedded device, an application shell given a user, or a named session's `switch_user()` or `as_user()`, starts and then fails, instead of refusing the user before anything is done. Issue: [#1826](https://github.com/ludachrish3/otto-sh/issues/1826). Shows on 1 kind of host: an embedded device over telnet, in 9 calls.

- 9 calls: will be refused once fixed, by a refusal that names what is missing.

(users-break-14)=
**B14.** With `sudo=True`, only the first command of a compound command runs as root; the rest runs as the user. Issue: [#1086](https://github.com/ludachrish3/otto-sh/issues/1086). Shows on 4 kinds of host: a unix host over ssh, the local host, a unix host over telnet, a unix host on a console, in 44 calls.

- 44 calls: will still complete once fixed, with the result the promise asks for.

(users-break-15)=
**B15.** A switch of user on a container's named session (`switch_user()`, `as_user()`, an application shell's user) is refused, where it should be a `su` typed in the container. Issue: [#1826](https://github.com/ludachrish3/otto-sh/issues/1826). Shows on 1 kind of host: a container, in 18 calls.

- 18 calls: will work once fixed.

(users-break-16)=
**B16.** `login` inside `as_user()` opens as the host's login, not as the block's user. Issue: [#1823](https://github.com/ludachrish3/otto-sh/issues/1823). Shows on 3 kinds of host: a unix host over ssh, a unix host over telnet, a unix host on a console, in 26 calls.

- 26 calls: will still complete once fixed, with the result the promise asks for.

(users-break-17)=
**B17.** `login --user U` is refused as a direct login otto does not open, before any login is tried, whatever U's means: it is not the promise's refusal, which names the missing means. Issue: [#1823](https://github.com/ludachrish3/otto-sh/issues/1823). Shows on 3 kinds of host: a unix host over ssh, a unix host over telnet, a unix host on a console, in 77 calls.

- 9 calls: how it ends once fixed awaits a ruling.
- 24 calls: will fail once fixed, when the host refuses the user's own login.
- 3 calls: will be refused once fixed, by a refusal that names what is missing.
- 41 calls: will work once fixed.

(users-break-18)=
**B18.** `login --user` for a user reached through a custom proxy fails asking for the via account's password, which `run` has and the login bridge does not pass. Issue: [#736](https://github.com/ludachrish3/otto-sh/issues/736). Shows on 1 kind of host: a unix host over ssh, in 2 calls.

- 2 calls: will work once fixed.

(users-break-19)=
**B19.** With the host's `default_dest_dir` set, a relative `get` reads the file from the user's home, not from under that directory, where a relative `put` writes. Issue: [#1835](https://github.com/ludachrish3/otto-sh/issues/1835). Shows on 3 kinds of host: a unix host over ssh, a unix host over telnet, a unix host on a console, in 54 calls.

- 54 calls: will still complete once fixed, with the result the promise asks for.

(users-break-20)=
**B20.** On an embedded device, a relative `get` asks the device for the bare name, which it resolves against its root, while a relative `put` writes under the mount. Issue: [#1835](https://github.com/ludachrish3/otto-sh/issues/1835). Shows on 1 kind of host: an embedded device over telnet, in 2 calls.

- 2 calls: will work once fixed.

(users-break-21)=
**B21.** `put` and `get` with a named user over `ftp` are refused. Issue: [#1823](https://github.com/ludachrish3/otto-sh/issues/1823). Shows on 2 kinds of host: a unix host over ssh, a unix host over telnet, in 41 calls.

- 6 calls: how it ends once fixed awaits a ruling.
- 6 calls: will fail once fixed, when the host refuses the user's own login.
- 6 calls: will fail once fixed, when the host denies the user the write.
- 23 calls: will work once fixed.

(users-break-22)=
**B22.** On a console, a `put` or `get` as a user other than the host's login is refused. Issue: [#1823](https://github.com/ludachrish3/otto-sh/issues/1823). Shows on 1 kind of host: a unix host on a console, in 3 calls.

- 1 call: will fail once fixed, when the host denies the user the write.
- 2 calls: will work once fixed.

(users-break-23)=
**B23.** A verb or a session is not built on this kind of host, and otto says so: `login` on a container whose parent is the local host; `login` on an embedded device; `login` on the local host; a named session (`open_session()`) on a console; a session on a container whose parent is the local host. Issue: [#1826](https://github.com/ludachrish3/otto-sh/issues/1826) (46 calls), [#1836](https://github.com/ludachrish3/otto-sh/issues/1836) (3 calls), [#1837](https://github.com/ludachrish3/otto-sh/issues/1837) (5 calls). Shows on 4 kinds of host: the local host, a unix host on a console, an embedded device over telnet, a container, in 54 calls.

- 1 call: will be refused once fixed, by a refusal that names what is missing.
- 53 calls: will work once fixed.

(users-break-24)=
**B24.** After the host refuses a credential (`sudo=True` or `user=`), otto does not end the call at that refusal: it waits out the command's timeout or starts new work on the host. Issue: [#1852](https://github.com/ludachrish3/otto-sh/issues/1852). Shows on 2 kinds of host: a unix host over ssh, a unix host over telnet, in 19 calls.

- 8 calls: will fail once fixed, when the host refuses the user's own login.
- 11 calls: will end as it does today once fixed; only the way otto gets there changes.

## Refusals

Each refusal as otto prints it, by why it is refused, with its issue where it has
one, and in how many calls, counted as above. `<user>` and
`<session>` stand for the user and the session the call named.
17 refusals, in 148 calls, are
*refused: undecided whether this stays*. Of these, R18, R19, R20, R21, R22, R23, R24, R25, R26, R27, R28, R31 also break the promise: the break says what changes.

### Refused: cannot be done on this host

(users-refusal-1)=
#### R1

```text
dev: sudo= is not supported on this host: The device shell has no privilege levels to elevate between: it offers no `sudo` or `su`, and every command already runs with the shell's one identity. Measured on Zephyr; a family for another RTOS declares its own measurement.
```

In 2 calls.

(users-refusal-2)=
#### R2

```text
dev: user= is not supported on this host: The device shell has no user accounts to switch to: it offers no `su`, `whoami` or `id`, and the console's one identity is the only one there is. Measured on Zephyr; a family for another RTOS declares its own measurement.
```

In 2 calls.

### Refused by design

(users-refusal-3)=
#### R3

```text
dev: terminal= is not supported on this host: terminal=False is not available on an embedded host, whose console is a terminal
```

In 4 calls.

(users-refusal-4)=
#### R4

```text
box: terminal= is not supported on this host: terminal=False cannot answer prompts (expects=): they are answered on a terminal
```

In 11 calls.

(users-refusal-5)=
#### R5

```text
box: terminal= is not supported on this host: terminal=False cannot reach a login that is proxied through another user
```

In 8 calls.

(users-refusal-6)=
#### R6

```text
box: terminal= is not supported on this host: terminal=False cannot run as '<user>', who is reached by switching users on a terminal
```

In 11 calls.

(users-refusal-7)=
#### R7

```text
box: terminal= is not supported on this host: terminal=False cannot run the session setup 'host-record-hook', which is written for a terminal
```

In 8 calls.

(users-refusal-8)=
#### R8

```text
box: terminal= is not supported on this host: terminal=False cannot switch users (user=, sudo=True, as_user(), switch_user()): the password prompt is answered on a terminal
```

In 22 calls.

(users-refusal-9)=
#### R9

```text
box: terminal= is not supported on this host: terminal=False needs an ssh transport; this host's is console
```

In 6 calls.

(users-refusal-10)=
#### R10

```text
box: terminal= is not supported on this host: terminal=False needs an ssh transport; this host's is telnet
```

In 6 calls.

(users-refusal-11)=
#### R11

```text
dev: put(recursive=True) is not supported on EmbeddedHost — a console transfer of a tree needs its own measurement; transfer files one by one
```

In 1 call.

(users-refusal-12)=
#### R12

```text
dev: get(recursive=True) is not supported on EmbeddedHost — a console transfer of a tree needs its own measurement; transfer files one by one
```

In 1 call.

### Refused: not built yet

(users-refusal-13)=
#### R13

```text
box: console is single-client (cs:4001, dial=direct); named sessions are not available on this term — use run() or exec(), or select another term
```

In 18 calls. Not built: a named session (`open_session()`) on a console. Issue: [#1826](https://github.com/ludachrish3/otto-sh/issues/1826).

(users-refusal-14)=
#### R14

```text
DockerContainerHost persistent shell requires an SSH-based UnixHost parent; got LocalHost. Use exec() with chained `&&` commands instead, or configure an SSH-based parent.
```

In 24 calls. Not built: a session on a container whose parent is the local host. Issue: [#1826](https://github.com/ludachrish3/otto-sh/issues/1826).

(users-refusal-15)=
#### R15

```text
DockerContainerHost.login() requires an SSH-based parent host; got parent of type LocalHost.
```

In 4 calls. Not built: `login` on a container whose parent is the local host. Issue: [#1826](https://github.com/ludachrish3/otto-sh/issues/1826).

(users-refusal-16)=
#### R16

```text
Interactive sessions for embedded hosts are not yet implemented
```

In 3 calls. Not built: `login` on an embedded device. Issue: [#1836](https://github.com/ludachrish3/otto-sh/issues/1836).

(users-refusal-17)=
#### R17

```text
The 'LocalHost' class does not support interactive sessions
```

In 4 calls. Not built: `login` on the local host. Issue: [#1837](https://github.com/ludachrish3/otto-sh/issues/1837).

### Refused: undecided whether this stays

(users-refusal-18)=
#### R18

```text
box: login is authenticated as '<login>', but --user '<user>' resolves to a direct login of '<user>'; starting a fresh connection as '<user>' is not supported.
```

In 39 calls.

(users-refusal-19)=
#### R19

```text
unknown login '<user>'; creds define: <'<user>' [telnet]>
```

In 13 calls.

(users-refusal-20)=
#### R20

```text
unknown login '<user>'; creds define: <none for '<user>'>
```

In 25 calls.

(users-refusal-21)=
#### R21

```text
Calc(user='<user>'): box:api: as_user on session '<session>': a container session's user is fixed when it opens (docker exec -u); open the session as that user with open_session(name, user=...)
```

In 1 call. Under a dry run only.

(users-refusal-22)=
#### R22

```text
Calc(user='<user>'): local:api: as_user on session '<session>': a container session's user is fixed when it opens (docker exec -u); open the session as that user with open_session(name, user=...)
```

In 1 call.

(users-refusal-23)=
#### R23

```text
CalcAsNamed(user='<user>'): box:api: as_user on session '<session>': a container session's user is fixed when it opens (docker exec -u); open the session as that user with open_session(name, user=...)
```

In 1 call. Under a dry run only.

(users-refusal-24)=
#### R24

```text
CalcAsNamed(user='<user>'): local:api: as_user on session '<session>': a container session's user is fixed when it opens (docker exec -u); open the session as that user with open_session(name, user=...)
```

In 1 call.

(users-refusal-25)=
#### R25

```text
box: get(user=...) over ftp — the ftp backend authenticates separately with its own creds
```

In 13 calls.

(users-refusal-26)=
#### R26

```text
box: put(user=...) over ftp — the ftp backend authenticates separately with its own creds
```

In 26 calls.

(users-refusal-27)=
#### R27

```text
box:api: switch_user on session '<session>': a container session's user is fixed when it opens (docker exec -u); open the session as that user with open_session(name, user=...)
```

In 5 calls. Under a dry run only.

(users-refusal-28)=
#### R28

```text
local:api: switch_user on session '<session>': a container session's user is fixed when it opens (docker exec -u); open the session as that user with open_session(name, user=...)
```

In 5 calls.

(users-refusal-29)=
#### R29

```text
box:api: terminal= is not supported on this host: terminal=False is not available for a container's run() and open_session(); its exec() has none
```

In 2 calls.

(users-refusal-30)=
#### R30

```text
local:api: terminal= is not supported on this host: terminal=False is not available for a container's run() and open_session(); its exec() has none
```

In 2 calls.

(users-refusal-31)=
#### R31

```text
box: console is single-client; a transfer runs on its one session as '<login>', so it cannot run as '<user>'
```

In 3 calls.

(users-refusal-32)=
#### R32

```text
as_user is not supported on 'EmbeddedHost'
```

In 9 calls.

(users-refusal-33)=
#### R33

```text
dev: put(user=...) is not supported on EmbeddedHost — transfer ownership follows the connection's own identity
```

In 1 call.

(users-refusal-34)=
#### R34

```text
dev: get(user=...) is not supported on EmbeddedHost — transfer ownership follows the connection's own identity
```

In 1 call.

## Refusals that only follow earlier calls

These need an earlier call on the same host, so the runs do not try them.

- a session name in use
- an application shell already attached
- a container session bound to another user: no such refusal today; the nearest is a name held by another user
- a stopped container
- a hook that re-enters

## Under a dry run

A call refused live with nothing asked of the host, that a dry run does not refuse.
*Declined*: the dry run stopped at the call and contacted nothing. *The setup
declined*: the dry run stopped before the call, at a step it needed first (an
`as_user()` block, for example). *Where*: the plain setup, the others, or both.

136 calls, grouped by kind of host, call and what the dry run did.

| Kind of host | Call | Under a dry run | Called for | Where |
| --- | --- | --- | --- | --- |
| A unix host over ssh | `login` (CLI) | declined | `bob`, a credential of their own · `bob`, a credential for `telnet` only · `erin`, no credential · `root`, no credential · `root`, a credential of their own, which the host refuses for `ssh` and takes for `su` · `root`, a credential of their own, which the host refuses for `ssh` and `su` · `bob`, a credential of their own, which the host refuses for `ftp` and takes for `ssh` and `su` · `root`, a credential of their own, which the host refuses for `ftp` and `ssh` and takes for `su` · `root`, a credential of their own, which the host refuses for `ftp` and `ssh` and `su` · `root`, a credential of their own, which the host refuses for `ssh` | the plain setup and 12 other setups |
| A unix host over ssh | `put` with a named user | the setup declined | `root`, no credential | 1 other setup |
| The local host | `login` (CLI) | declined | No user named · `carol`, the host's login · `bob`, a credential of their own | the plain setup |
| The local host | `login` with `exit` typed to leave | declined | No user named | the plain setup |
| A unix host over telnet | `login` (CLI) | declined | `bob`, a credential of their own | the plain setup |
| A unix host on a console | on a named session (Python) | declined | No user named · `alice`, the host's login · `bob`, a credential of their own · `switch_user()` with no user (root) | the plain setup |
| A unix host on a console | a named session's `run` with a password on the call and `switch_user()` | declined | `alice`, the host's login · `bob`, a credential of their own | the plain setup |
| A unix host on a console | a named session's `run` with `as_user()` on the session | the setup declined | `alice`, the host's login · `bob`, a credential of their own | the plain setup |
| A unix host on a console | a named session's `run` with `as_user()` on the session and a password on the call | the setup declined | `alice`, the host's login · `bob`, a credential of their own | the plain setup |
| A unix host on a console | `AppShell` (Python) | declined | No user named · `alice`, the host's login · `bob`, a credential of their own | the plain setup |
| A unix host on a console | `AppShell` with the user its class names | declined | No user named | the plain setup |
| A unix host on a console | `AppShell` on a named session (Python) | declined | No user named · `alice`, the host's login · `bob`, a credential of their own | the plain setup |
| A unix host on a console | `AppShell` with the user its class names and a named session | declined | No user named | the plain setup |
| A unix host on a console | `login` (CLI) | declined | `bob`, a credential of their own | the plain setup |
| A unix host on a console | `put` over shell (CLI) | declined | `bob`, a credential of their own | the plain setup |
| A unix host on a console | `put` with a destination file another user owns and a named user | declined | `bob`, a credential of their own | the plain setup |
| A unix host on a console | `get` over shell (CLI) | declined | `bob`, a credential of their own | the plain setup |
| An embedded device over telnet | `run` (Python), inside `as_user()` | the setup declined | `alice`, no credential | the plain setup |
| An embedded device over telnet | `run` (Python), inside `as_user()`, with a password | the setup declined | `alice`, no credential | the plain setup |
| An embedded device over telnet | `exec` (CLI), inside `as_user()` | the setup declined | `alice`, no credential | the plain setup |
| An embedded device over telnet | `exec` (CLI), inside `as_user()`, with a password | the setup declined | `alice`, no credential | the plain setup |
| An embedded device over telnet | `login` (CLI) | declined | No user named · `alice`, no credential | the plain setup |
| An embedded device over telnet | `login` with `exit` typed to leave | declined | No user named | the plain setup |
| An embedded device over telnet | `login` (CLI), inside `as_user()` | the setup declined | `alice`, no credential | the plain setup |
| An embedded device over telnet | `put` over console (CLI), inside `as_user()` | the setup declined | `alice`, no credential | the plain setup |
| An embedded device over telnet | `put` over console (CLI), inside `as_user()`, with a password | the setup declined | `alice`, no credential | the plain setup |
| An embedded device over telnet | `get` over console (CLI), inside `as_user()` | the setup declined | `alice`, no credential | the plain setup |
| An embedded device over telnet | `get` over console (CLI), inside `as_user()`, with a password | the setup declined | `alice`, no credential | the plain setup |
| A container | `run` (Python) | declined | No user named · `svc`, named on the call; the service declares them · `worker`, named on the call · `sudo`, no user named · No user named; the service declares `svc` | 1 other setup |
| A container | on a named session (Python) | declined | No user named | 1 other setup |
| A container | a named session's `run` with `as_user()` on the session | the setup declined | `svc`, named on the call; the service declares them · `worker`, named on the call | 1 other setup |
| A container | a named session's `run` with `as_user()` on the session and a password on the call | the setup declined | `svc`, named on the call; the service declares them · `worker`, named on the call | 1 other setup |
| A container | `AppShell` (Python) | declined | No user named · `svc`, named on the call; the service declares them · `worker`, named on the call | 1 other setup |
| A container | `AppShell` with the user its class names | declined | No user named | 1 other setup |
| A container | `AppShell` on a named session (Python) | declined | No user named · `svc`, named on the call; the service declares them | 1 other setup |
| A container | `run` with a second call after a first | the setup declined | `svc`, named on the call; the service declares them | 1 other setup |
| A container | `login` (CLI) | declined | No user named · `svc`, named on the call; the service declares them · `worker`, named on the call | 1 other setup |
| A container | `login` with `exit` typed to leave | declined | No user named | 1 other setup |

## What the runs leave out

- A user the host does not have (the call fails after the attempt).
- Other shell dialects than the default.
- The local host off POSIX.
- A console host with no login.
- One login with two passwords for two protocols.
- A host reached through a hop (it changes the connection, not who the work is done as).
- A built-in `su` with its parameters changed (`login_shell`, the prompt policy).
- A `sudo` that remembers an earlier password.
- Conditions on a container's parent beyond its kind.
- `put` and `get` on the local host and on a container (no transfer there has a stand-in).
- `sudo` asking again after a wrong password: the stand-in ends `sudo` at the first wrong answer, where real `sudo` asks up to three times.
- The relay program the local host starts for a terminal session.
- The terminal leg of `login`.
- `login`'s keyboard reader, which a pipe stands in for.
- Whatever the shell model does not implement, where it faults rather than guesses.
