<!-- GENERATED FILE -- do not edit by hand.
     scripts/render_support_matrix.py (render_command_contracts) renders this
     from the `entries` marker on each command contract and the limitations
     declared on otto's built-in command frames, shell sessions and console settings.
     Regenerate with `uv run python -m scripts.render_support_matrix`;
     edits are overwritten. -->

(command-contracts)=

# Command contracts

A **command contract** is a promise otto makes about the result of a
command you run on a host -- its exit code, its output, its timeout --
together with the test that checks it. This page holds what every command
shares. Each command's own page, listed below, says which promises are
checked through it, and where.

## Three words

| Word | Means | Examples |
| --- | --- | --- |
| **term** | how otto reaches the host | `ssh`, `telnet`, `console` |
| **entry** | which call you made | `run`, `exec` |
| **session** | which shell session the command then ran on | listed in [Which session your command takes](#which-session-your-command-takes) |

A host's term is set in its record in the lab file
({doc}`Host options </configuration/host-options>`). The session follows from
the term, the entry and the call's arguments; each command's page says how.
Other words these pages use:

- **lab**: the hosts a project describes in its lab file, which otto connects to.
- **test bed**: the virtual machines and emulated boards otto's own lab tests against.
- **ash**: BusyBox's shell.
- **BusyBox applets**: the small commands BusyBox provides, one program standing in for many.
- **echo**: a terminal sending back each character typed, so it shows on screen.
- **IAC**: the telnet byte 0xFF, which starts a telnet command; `escapes_iac` in a console's settings says whether its server doubles a 0xFF the command wrote.
- **proxied login**: otto logs in as one account, then switches to the one it runs as ([Credentials and login proxies](../configuration/host-sources.md#credentials-and-login-proxies)).
- **session-setup hook**: project code otto runs on every shell session it opens ({ref}`Session setup <per-host-session-setup>`).

## What you see

From the CLI, `otto host <id> exec` shows the command's output as it runs and
exits with the command's exit code, or 255 when the command never finished.
A timed-out command prints `Command timed out after <N>s` as an error, after
the output it wrote before the budget expired, and the exit code is
255
({doc}`/cli/host/exec`, {ref}`the host exit codes <host-exit-codes>`). From
Python, `run` and `exec` hand back a {class}`~otto.result.CommandResult` whose
fields hold the same answers: `retcode` is the command's own return code,
`exit_code` is what the CLI exits with, and `output` is the text. For
example (the result built here stands for what `await host.exec(...)`
returns):

```{doctest}
>>> from otto.result import CommandResult
>>> from otto.utils import Status
>>> result = CommandResult(
...     status=Status.Success, retcode=0, output="hello"
... )
>>> result.retcode, result.timed_out, result.output
(0, False, 'hello')
```

## The commands covered

- {doc}`run <run>`: sends a command to the host's one persistent shell session.
- {doc}`exec <exec>`: runs a one-off command, on a session of its own or the host's one session.

A command not listed here has no contract yet: nothing on these pages is
promised for it.

```{toctree}
:hidden:

run
exec
```

### Login

`otto host <id> login` hands your terminal to the host's shell and gives you no command's result, so it has no page of its own.

`login-frame`: you can log in to a host with `otto host <id> login` and see none of otto's markers on your terminal or in the run's `session.log`. Checked on a GNU/Linux machine, a BusyBox device and a Zephyr board over `telnet`, and on a GNU/Linux machine and a Zephyr board over `console`, and on a GNU/Linux machine and a BusyBox device over `ssh`. Not checked on a BusyBox device's console served by QEMU's raw telnet bridge, where a login currently types stray bytes and drops your first keystroke (issue #2037).

`identity-login`: you can log in to a host with `otto host <id> login`, also with `--user` naming a user the host reaches, and land in a shell that is that user: asking who you are answers that user, and, for a different user who is not root, a file that only the account you connected as may read is refused to that user; `--user` naming a user whose own login the server refuses is denied by name, and otto starts no `su` in its place; a login reached by switching from an account that is not root ends when you type `exit`; where the host declares no credential for root, `--user root` shows you `su`'s password prompt for root, for you to answer. Checked on a GNU/Linux machine and a BusyBox device over `ssh` and `telnet`, and on a GNU/Linux machine over `console`. On a BusyBox device only a login naming no user is checked: it logs in as root and declares no other user.

Known gaps (not device limitations):

- `identity-login`: `--user` is refused by otto, before it connects, for a different account with a credential of its own (so where the server would refuse that login, the server is not asked), for a user otto would reach by switching from an account other than the one you connected as, and for root where the host declares no credential for it (you should get `su`'s password prompt instead). `--user` works for the account you connected as and for a user otto reaches by switching from it (issue #1823).
- `identity-login`: Typing `exit` in a login reached through a login proxy drops you to the shell of the account you connected as instead of ending the login (issue #1995).

`identity-login-library`: you can open a login from Python with `host.login()` and land in a shell that is the user it is for. Where the host's own login is reached through a login proxy, by one switch or two, that is the proxied login: asking who you are answers it, the shell was reached through each account the host declares on the way, and the login ends when you type `exit`. `host.login(user=)` naming a user whose own login the server refuses is denied by name, with no `su`. An embedded board has no accounts: there a login naming no user opens the board's shell, and a command typed at its prompt is answered. Checked on a GNU/Linux machine and a Zephyr board over `telnet`, and on a GNU/Linux machine over `ssh`, and on a Zephyr board over `console`. A login as another user through a login proxy (`--user`) is checked only on hosts that declare such a user: a GNU/Linux machine over `ssh` and `telnet`. Not checked on a GNU/Linux machine over a console, which serves one client, nor on a BusyBox device, which logs in as root and declares no other user.

Known gaps (not device limitations):

- `identity-login-library`: Where the host's own login is reached through a login proxy, typing `exit` drops you to the shell of the account the last switch was made from instead of ending the login (issue #1995).
- `identity-login-library`: `host.login(user=)` naming a different account with a credential of its own is refused by otto before it connects, so where the server would refuse that login, the server is not asked (issue #1823).

`identity-login-library-as-user`: you can open a login from Python with `host.login()` inside `as_user()`, and land in a shell that is the user the block names. Checked on a GNU/Linux machine over `ssh` and `telnet`. Inside `as_user()` it is checked for one user on each GNU/Linux machine, one with a login of their own, from a login that is not itself reached through a proxy.

Known gaps (not device limitations):

- `identity-login-library-as-user`: Inside `as_user()`, `host.login()` opens a shell that is the host's login, not the user the block names (issue #2320).

(command-contracts-checked)=

## How otto checks a contract

Each promise has a test in otto's conformance suite. The suite runs the test
once through each entry it declares, on each **kind of host** below. Some
need no lab and run on the machine running the suite; the rest are on the
lab's **test bed**, the virtual machines and emulated boards otto's own lab
tests against.

Needing no lab:

- **The local machine**: the machine otto itself runs on.
- **The local machine logged in to over SSH**: the same machine, reached over SSH as if it were remote.
- **BusyBox's applets run on the local machine**: BusyBox's commands (its applets) put on the `PATH` of a `run` session on the local machine, standing in for a BusyBox device without a lab.

On the lab's test bed:

- **A GNU/Linux machine**: a full Linux system, with the GNU tools and bash. Reached over `console`, `ssh` and `telnet`.
- **A BusyBox device**: a small Linux system whose commands and shell (ash) all come from BusyBox. Reached over `console`, `ssh` and `telnet`.
- **A Zephyr board**: a small board running the Zephyr operating system, driven through its own shell. Reached over `console` and `telnet`.

Whether a promise held, device by device, is in the
{doc}`support matrix </architecture/support-matrix>`.

(command-contracts-promise-id)=

Each promise has a **Promise id**: a fixed name, shared by every command's
page and by the support matrix. The `exec-` at the start of most ids is
historical; it does not mean the `exec` command.

## Which session your command takes

otto picks the session for each call. `run` always takes the host's one
persistent shell session; `exec` takes one of these:

- The host's one persistent shell session, the one `run` uses.
- A shell session otto keeps for `exec` beside the one `run` uses, with a terminal.
- A shell session otto keeps for `exec` beside the one `run` uses, without a terminal.
- `docker exec` through the container's parent host, as one of the parent's own `exec` calls.

Each command's page says when it takes each.

(command-contracts-not-promised)=

## How to read what is not promised

A promise holds where it is checked, unless a declared exception says
otherwise. Anything else is not promised, in one of three ways:

1. **Not checked.** The promise exists, but no test covers this kind of host
   or this entry, so it is not promised there. A command's page says where,
   beside each promise, with a numbered note saying why. For example,
   `answer-follow-up` is checked through `app_shell` only on a GNU/Linux machine over `ssh`, a GNU/Linux machine over `telnet`, a BusyBox device over `ssh`, a BusyBox device over `telnet` and the local machine logged in to over SSH.
2. **A declared exception.** The device, or a library otto is built on (such
   as telnetlib3), makes the promise impossible, and otto says so in its
   code. Each is listed [below](#declared-exceptions) with its measurements.
   For example, a long line typed into a terminal is cut.
3. **Undefined.** There is no promise at all, because no device has been
   measured behaving this way. Each is listed under
   [Undefined](#undefined-never-measured-so-not-promised). For example, what
   a tab looks like on a terminal that turns tabs into spaces.

## What the output and timeout promises mean

What a command's output holds, line by line, is defined in
{ref}`What a command's output holds <command-output-contract>`.

The time budget is the call's `timeout`: 30 seconds by
default ({data}`~otto.host.host.DEFAULT_COMMAND_TIMEOUT`), for `run` and
`exec` alike, and `--timeout` on the CLI. A command that outlives it does
not raise. Its result has `timed_out` set to `True`, `status`
`Status.Error`, `retcode` `-1` (the command
never finished, so it has no exit code of its own) and `exit_code`
`255`; `otto host <id> exec` exits 255.
Its `output` begins with the timeout line (for a 5-second budget,
`Command timed out after 5.0s`); the rest of its shape is in
{ref}`Timed out <timed-out-command-result>`. `retcode` `-1` also means
other things, so `timed_out` is the field that tells a timeout apart
([The Result family](../architecture/utilities/results.md#the-result-family)).

On a Zephyr board a command's `retcode` is the firmware's own return value,
in negative-errno style (`-8` for an unknown command), not a POSIX exit
status, and a failed command's `exit_code` is that same negative value
([Exit codes](../architecture/utilities/results.md#exit-codes) says the one
value it cannot carry).

A command that fails has `status` `Status.Failed`, and its `exit_code`
is its `retcode`. One killed by signal N fails the same way, with `retcode`
128+N: `kill -TERM` reads `143`, and `exit_code`
`143`
({ref}`A command killed, timed out or interrupted <command-ends-abnormally>`).

(command-contracts-narrower)=

## Where a device gets a narrower promise

On these devices the promise a test can check is narrower than a command's
page says, and only the narrower one is promised there, for every command:

- On a console whose host record sets `console_options.escapes_iac: false`, `exec-output-exact` does not cover a 0xFF byte in a command's output.
  - Otherwise you can read a command's output exactly as the command wrote it -- blank lines, spaces, tabs and carriage returns intact -- with only the one final newline removed.
  - What is lost: {ref}`A 0xFF byte in a command's output <exception-a-0xff-byte-in-a-command-s-output-on-a-console-whose-host-record-sets-console-options-escapes-iac-false>`.
- On a Zephyr board, `exec-output-exact` holds in a narrower form.
  - You can read a command's output exactly as the device's firmware wrote it, with only the one final newline and the colour codes the shell puts around its error and warning lines removed (checked against recordings of the firmware's own commands, because the Zephyr shell has no command that prints text you choose).
  - The colour codes removed are exactly `\x1b[1;31m`, `\x1b[1;33m` and `\x1b[m`, wherever they occur in the output, so a command that writes one of those sequences itself loses it.
- On a host whose `exec` goes through a pooled shell, `exec-isolated` holds in a narrower form.
  - You can run an `exec` that starts from the state its session was set up with -- nothing a `run` or an earlier `exec` changed -- and trust that its `cd`, variables, options, `exit` and terminal settings reach no later `exec`.
- On a console, `exec-isolated` holds in a narrower form.
  - You can run an `exec` on the console's one shell, the one `run` uses: it starts from `run`'s directory, variables and options, and its `cd`, variables, options, `exit` and terminal settings reach no later `exec`. A command that kills `$$` kills that shell, so it ends the session as the same command from `run` does.
- On a BusyBox device, `identity-command` holds in a narrower form.
  - You can send a command naming no user and have it run as the login, root on these devices (they log in as root and declare no other user, so running a command as another user is not checked on them).
- On the local host, whose commands have no terminal by default, `terminal-switch` holds in a narrower form.
  - You can leave `terminal` unset and have the command run without a terminal.
- On an embedded host, whose shell has no command that reads the mode, `terminal-switch` holds in a narrower form.
  - You can leave `terminal` unset and have the command answered.
  - You can pass `terminal=True` and have the command answered.
- On a host that gives a terminal and has a command that reads it (a unix host), `terminal-switch` holds in a narrower form.
  - You can pass `terminal=True` and have the command run with a terminal.
- On a host with one mode, no terminal (the local host), `terminal-switch` holds in a narrower form.
  - You can pass `terminal=True` and see otto refuse the value by name.
- On a host that opens a session without a terminal (ssh, reached directly, and the local host), `terminal-switch` holds in a narrower form.
  - You can pass `terminal=False` and have the command run without a terminal.
- On a host with one mode, a terminal (telnet, a console, an embedded host, an ssh host reached through a login proxy or with a session setup hook), `terminal-switch` holds in a narrower form.
  - You can pass `terminal=False` and see otto refuse the value by name.

(command-contracts-not-covered)=

## What is not covered at all

No host the conformance suite reaches has a **proxied** login of its
own. The suite gives some of its hosts one, and checks these promises
through it:
`frame-output`, `frame-session`, `frame-identity`, `frame-app-shell`, `login-frame`, `identity-command`, `identity-command-root-refused`, `identity-login` and `identity-login-library`.
Every other promise on these pages is covered through a proxied login by
unit tests only.

A docker container's `exec` is designed to follow its parent host's session
({ref}`What a command's output holds <command-output-contract>`). otto's tests
reach two containers, an Alpine one and a CentOS one, and check these
promises there:
`frame-output`, `frame-session`, `login-frame` and `failure-container-stop`.
There `login-frame` is checked for a login from Python, with
{meth}`~otto.host.BaseHost.login`, and not for `otto host <id> login`.
`failure-container-stop` is broken: a timed-out or cancelled `exec` leaves
its command running inside the container today (issue #1200). Nothing else
on these pages is promised for a container.

## Declared exceptions

Where a device's firmware or shell, or a library otto is built on, makes a
promise impossible, otto declares the exception in its code, next to what
it applies to. Each is described once, here; a command's page links the ones
that apply to it.

| Exception | In short |
| --- | --- |
| {ref}`How long one line of a command can be, on a session with a terminal <exception-how-long-one-line-of-a-command-can-be-on-a-session-with-a-terminal>` | in a shell session (the host's default one, a pooled or a named one), 4095 characters per line; 1022 on a BusyBox shell whose terminal still echoes |
| {ref}`A 0xFF byte in a command's output, on a console whose host record sets console_options.escapes_iac: false <exception-a-0xff-byte-in-a-command-s-output-on-a-console-whose-host-record-sets-console-options-escapes-iac-false>` | a 0xFF byte the command writes is lost, and sometimes the bytes after it |
| {ref}`Elevating a command with sudo= on run and exec, on the embedded and zephyr host families <exception-elevating-a-command-with-sudo-on-run-and-exec-on-the-embedded-and-zephyr-host-families>` | no `sudo` or `su` on the device shell |
| {ref}`Another user= on run, exec and login, on the embedded and zephyr host families <exception-another-user-on-run-exec-and-login-on-the-embedded-and-zephyr-host-families>` | no user accounts on the device shell |

Each section below gives the exception's **kind**: device: the device cannot do it; library: a library otto builds on behaves this way.

(exception-how-long-one-line-of-a-command-can-be-on-a-session-with-a-terminal)=

### How long one line of a command can be, on a session with a terminal

Where: a session with a terminal. Kind: device: the device cannot do it.

In a session otto types the command into a terminal, and the characters otto adds around the command count against the line's length. A Linux terminal cuts a typed line past 4095 characters, with no error: the kernel holds a typed line in a 4096-byte buffer, its newline included (measured on BusyBox guests). BusyBox's shell, ash, cuts a line at 1022 characters, but only while the terminal echoes what is typed back. otto turns echo off when it opens a session, so the limit is 4095 where that worked and 1022 where it did not (the device has no `stty`, or its `stty` refuses). otto also uses 1022 when it sizes a file transfer's lines before it has opened any session to the host, since it cannot yet know whether echo is off. `otto host <id> probe` prints the terminal mapping it measured, with `, echo on` after it where echo stayed on, so the limit there is 1022 on a BusyBox shell.

On a host whose `command_frame` is `ash`, and in a local host's named session with a terminal (the default of `open_session()`), `run` counts each line before typing it, and refuses a line over the limit with an error naming it; in that local session `send`, an app shell's `cmd` and its launch line are counted and refused the same way. On the local host the limit is the canonical line of the machine otto runs on: 4095; a session opened with `terminal=False`, and the local host's own `run()` and `exec()`, which read a pipe, carry a longer line. Elsewhere the terminal cuts it without an error.

Not limited this way: a session without a terminal. A Zephyr board's own shell buffer is a separate limit, never measured.

Measured (the lab detail, for the evidence):

- 2026-08-13, BusyBox 1.35.0 over dropbear 2022.83, OpenSSH and a local pty, typed by a raw harness into a shell whose terminal still echoed: 1022 characters arrive intact; at 1023 the line is cut, with no error
- 2026-08-13, BusyBox 1.16.1, 1.21.1, 1.28.1, 1.31.0 and 1.35.0 through a local pty, the same harness: the same 1022/1023 boundary on every release
- 2026-11-13, the five BusyBox QEMU guests over telnet, and BusyBox 1.35.0 over dropbear ssh and its serial console, through otto's own session after its handshake (echo off): 4095 characters arrive intact; at 4096 the line is cut to 4095, with no error
- 2026-11-13, the same sessions after `stty echo`: cut at 1022 on every release and route, the 2026-08-13 boundary
- 2026-11-13, BusyBox 1.35.0 over telnet, dropbear ssh and its serial console, through otto's session under the bed's normal (bash) frame after a hook turned echo back on and made `stty` fail: the handshake read `onlcr, echo on`, and a raw line of 1023 characters was cut to 1022; GNU bash on test1 over ssh, the same way, cut nothing
- 2026-11-13, the same three routes with the `ash` frame declared and the same hook: the line budget (the 1022-character limit less the characters otto adds around the command) read 984 and a 1023-character `run` was refused naming 1022

(exception-a-0xff-byte-in-a-command-s-output-on-a-console-whose-host-record-sets-console-options-escapes-iac-false)=

### A 0xFF byte in a command's output, on a console whose host record sets `console_options.escapes_iac: false`

Where: a console whose host record sets `console_options.escapes_iac: false`. Kind: device: the device cannot do it.

In the telnet protocol a 0xFF byte starts a command to the other end, so a server must send a 0xFF the command wrote as two. This console's server sends it as one, so otto reads it as the start of a telnet command and loses it, with some of the bytes after it:

- before an ordinary byte, only the 0xFF is lost;
- two 0xFF arrive as one;
- before a byte from 0xF1 to 0xF9, that byte is lost too;
- before a byte from 0xFB to 0xFE, that byte and the next are lost;
- before 0xFA, all output after it, the prompt included, is lost until a 0xFF 0xF0 arrives, so the command can seem to hang until its timeout.

When the output must be byte-exact, reach the host over ssh or telnet where it has one, or serve its console through a telnet server that doubles 0xFF.

Measured (the lab detail, for the evidence):

- 2026-11-13, BusyBox 1.35.0 guest bb1350, its ttyS1 bridged by QEMU's `-serial telnet:` on test1:2450: printf 'SA\377BE' arrives on the wire as 53 41 ff 42 45 (not ff ff), which telnetlib3 5.0.1 reads as 'SABE'; \377\377 arrives as ff ff and reads as one 0xFF; `run` and `exec` of printf '\377\n' answer ''
- 2026-11-13, same console: 0x00, 0x0D, 0xFB, 0xFD and 0xFE each arrive intact between two ASCII bytes
- 2026-11-13, replayed through telnetlib3 5.0.1 and otto's reader behind the captured QEMU greeting (no wire capture): after 'SA', ff 42 reads 'B', ff 00 reads 0x00, ff f0 reads 0xF0, ff f1 to ff f9 lose both bytes, ff fb to ff fe lose those and the option byte after them, ff fa 01 42 43 44 ff f0 45 reads only 'E', and ff fa with no ff f0 after it reads nothing more at all

(exception-elevating-a-command-with-sudo-on-run-and-exec-on-the-embedded-and-zephyr-host-families)=

### Elevating a command with `sudo=` on `run` and `exec`, on the `embedded` and `zephyr` host families

Where: the `embedded` and `zephyr` host families. Kind: device: the device cannot do it.

The device shell has no privilege levels to elevate between: it offers no `sudo` or `su`, and every command already runs with the shell's one identity. Measured on Zephyr; a family for another RTOS declares its own measurement.

Measured (the lab detail, for the evidence):

- 2026-11-18, Zephyr 2.7.6 (zephyr27_fat): `sudo true`, `su`, `whoami` and `id` each answer `<name>: command not found` (retcode -8); `help` lists no user or privilege command (tests/measurements/zephyr_privilege/zephyr27_fat.txt)
- 2026-11-18, Zephyr 3.7.2 (zephyr37_fat): `sudo true`, `su`, `whoami` and `id` each answer `<name>: command not found` (retcode -8); `help` lists no user or privilege command (tests/measurements/zephyr_privilege/zephyr37_fat.txt)
- 2026-11-18, Zephyr 4.4.1 (zephyr44_lfs): `sudo true`, `su`, `whoami` and `id` each answer `<name>: command not found` (retcode -8); `help` lists no user or privilege command (tests/measurements/zephyr_privilege/zephyr44_lfs.txt)

(exception-another-user-on-run-exec-and-login-on-the-embedded-and-zephyr-host-families)=

### Another `user=` on `run`, `exec` and `login`, on the `embedded` and `zephyr` host families

Where: the `embedded` and `zephyr` host families. Kind: device: the device cannot do it.

The device shell has no user accounts to switch to: it offers no `su`, `whoami` or `id`, and the console's one identity is the only one there is. Measured on Zephyr; a family for another RTOS declares its own measurement.

Measured (the lab detail, for the evidence):

- 2026-11-18, Zephyr 2.7.6 (zephyr27_fat): `sudo true`, `su`, `whoami` and `id` each answer `<name>: command not found` (retcode -8); `help` lists no user or privilege command (tests/measurements/zephyr_privilege/zephyr27_fat.txt)
- 2026-11-18, Zephyr 3.7.2 (zephyr37_fat): `sudo true`, `su`, `whoami` and `id` each answer `<name>: command not found` (retcode -8); `help` lists no user or privilege command (tests/measurements/zephyr_privilege/zephyr37_fat.txt)
- 2026-11-18, Zephyr 4.4.1 (zephyr44_lfs): `sudo true`, `su`, `whoami` and `id` each answer `<name>: command not found` (retcode -8); `help` lists no user or privilege command (tests/measurements/zephyr_privilege/zephyr44_lfs.txt)

(command-contracts-undefined)=

## Undefined: never measured, so not promised

These are not declared exceptions, because no device has been measured
producing them:

- A terminal that changes line endings in a way otto cannot undo exactly.
  The session reports its line-ending mapping as `unknown(...)`
  (`otto host <id> probe` prints it), returns the output as it arrived, and
  logs a warning once. What a command's output looks like there is not
  promised.
- A tab a command writes, on a terminal that turns tabs into spaces, where
  otto could not switch that off (with `stty tab0`; the device has no `stty`,
  or its `stty` refuses). The session reports its mapping with
  `, tabs expanded` after it, logs a warning once, and the tab arrives as
  spaces.
- Output after a command changes its own terminal settings on a shell
  session, whether `run` or `exec` reached it: for example
  `stty -onlcr`, which stops the terminal turning a newline into `\r\n`, or
  a program that leaves the terminal in raw mode, passing every byte through
  unchanged. The session measured its terminal when it opened and does not
  measure again until a new session opens
  ({ref}`What a command's output holds <command-output-contract>`).
- On a Zephyr board, output that no recording of a firmware command shows (`tests/unit/host/shell_transcripts/README.md`): a `\r` the program itself writes; output that does not end with a newline; empty output on Zephyr 3.7 and 4.4 (on Zephyr 2.7 a command with no output was recorded, and it arrives as nothing); spaces at the end of a line (spaces at the start of a line, as `help` writes, are recorded and kept); an info-level coloured line; plain output followed by an error line; a `\r\n` the command writes itself (seen once, not recorded: `log status` arrives as `\r\r\n`). Exact output is promised there only for the firmware's own commands, as above.
- An `exec(sudo=True)` whose sudo or su asks for a password that otto answers,
  where no device measures it. Password sudo over `ssh` is measured on the
  lab's test1 (sudo's default timestamp) and test3 (`timestamp_timeout=0`):
  the command reads end of file. Password sudo over `telnet` or on a console,
  and password su on any host (every lab host that elevates with su
  logs in as root), are checked only against a stand-in sudo and su.
  Whether the password prompt otto answers appears in the returned value is
  not promised either, for `run` and `exec` alike.
  On BusyBox 1.16.1, an `exec` for which otto answers a password
  is expected to fail with that shell's `Bad file descriptor` (status 2): otto
  keeps the terminal for the password on file descriptor 3 (`3<&0`), and
  BusyBox 1.16.1's shell refuses to copy file descriptor 0. The refusal of
  `3<&0` itself was seen on the lab's BusyBox 1.16.1 device on 2026-11-14;
  the password case has not been run on a device. An `exec` for which otto
  answers no password does not open file descriptor 3 and runs there.
- After a timed-out command on an ssh `exec`, or on a shell session (`run`, or an
  `exec` through a shell session), what happens to the processes the command
  started other than the one otto stops has never been measured.
- A command whose output reproduces this session's own end record (the session
  marker, optionally `B` or `N`, digits, `__`), or a time budget that expires
  while that record is arriving: its value and status are not promised
  (issue #1103).
- How long a line the Zephyr shell itself accepts. Its command buffer is a
  firmware build setting (`CONFIG_SHELL_CMD_BUFF_SIZE`) and has never been
  measured. Where otto sizes its own lines on a Zephyr board it uses the
  Linux terminal's limit ({ref}`How long one line of a command can be, on a session with a terminal <exception-how-long-one-line-of-a-command-can-be-on-a-session-with-a-terminal>`), which is not a
  measurement of any Zephyr board.

## For contributors: which test checks each promise

By promise id:

- `exec-exit-code`: `tests/conformance/test_exec_contract.py::test_exec_reports_the_documented_exit_code`
- `exec-framing`: `tests/conformance/test_exec_contract.py::test_exec_frames_output_without_prompt_noise`
- `exec-output-exact`: `tests/conformance/test_output_contract.py::test_a_commands_value_is_its_exact_output`
- `frame-output`: `tests/conformance/test_frame_contract.py::test_output_of_every_shape_keeps_the_frame_hidden`
- `frame-session`: `tests/conformance/test_frame_session_contract.py::test_a_named_session_keeps_the_frame_hidden`
- `frame-identity`: `tests/conformance/test_frame_identity_contract.py::test_each_way_in_keeps_the_frame_hidden`
- `frame-app-shell`: `tests/conformance/test_frame_app_shell_contract.py::test_an_application_shell_keeps_the_frame_hidden`
- `frame-app-shell-borrowed`: `tests/conformance/test_frame_app_shell_contract.py::test_an_application_shell_on_a_borrowed_session_keeps_the_frame_hidden`
- `login-frame`: `tests/conformance/test_frame_login_contract.py::test_a_login_shows_no_frame`
- `exec-failure-in-sequence`: `tests/conformance/test_exec_contract.py::test_a_failing_command_is_not_reported_as_success`
- `exec-signal-exit`: `tests/conformance/test_signal_contract.py::test_a_command_killed_by_a_signal_reports_128_plus_n`
- `exec-isolated`: `tests/conformance/test_state_contract.py::test_an_exec_starts_from_its_own_state_and_leaves_none`
- `run-after-exec`: `tests/conformance/test_state_contract.py::test_what_an_exec_does_reaches_no_later_run`
- `run-keeps-state`: `tests/conformance/test_state_contract.py::test_what_one_run_does_to_its_session_the_next_run_sees`
- `exec-stdin`: `tests/conformance/test_stdin_contract.py::test_an_exec_without_expects_reads_end_of_file`
- `exec-concurrent`: `tests/conformance/test_concurrency_contract.py::test_concurrent_execs_each_return_their_own_result`
- `exec-cancel`: `tests/conformance/test_cancel_contract.py::test_cancelling_an_exec_stops_its_command_and_leaves_the_host_usable`
- `exec-log`: `tests/conformance/test_log_contract.py::test_the_log_receives_the_lines_of_value`
- `exec-dry-run`: `tests/conformance/test_dry_run_contract.py::test_a_dry_run_reaches_no_device_and_returns_one_shape`
- `exec-options`: `tests/conformance/test_options_contract.py::test_an_option_has_the_same_effect_everywhere_or_is_refused_by_name`
- `identity-command`: `tests/conformance/test_identity_command_contract.py::test_a_command_runs_as_the_user_it_names`
- `identity-command-root-refused`: `tests/conformance/test_identity_root_refused_contract.py::test_root_by_name_is_refused_and_the_next_call_answers`
- `identity-login`: `tests/conformance/test_identity_login_contract.py::test_a_login_lands_as_the_user_it_names`
- `identity-login-library`: `tests/conformance/test_identity_login_library_contract.py::test_a_library_login_lands_as_the_user_it_is_for`
- `identity-login-library-as-user`: `tests/conformance/test_identity_login_as_user_contract.py::test_a_library_login_inside_as_user_is_the_blocks_user`
- `typed-input`: `tests/conformance/test_input_contract.py::test_a_typed_command_reaches_the_shell_byte_for_byte`
- `typed-input-bel`: `tests/conformance/test_input_contract.py::test_a_command_holding_a_control_character_arrives_or_is_refused_whole`
- `terminal-switch`: `tests/conformance/test_terminal_contract.py::test_a_command_sees_the_terminal_mode_it_asked_for`
- `terminal-switch-keeps-default`: `tests/conformance/test_terminal_contract.py::test_the_default_session_keeps_its_mode`
- `failure-long-exec`: `tests/conformance/test_failure_long_exec_contract.py::test_a_4000_character_exec_gives_its_own_result`
- `failure-container-stop`: `tests/conformance/test_failure_container_stop_contract.py::test_a_stopped_container_exec_leaves_no_command_running`
- `answer-follow-up`: `tests/conformance/test_answer_contract.py::test_a_follow_up_returns_only_its_own_answer`
- `answer-traced-prior`: `tests/conformance/test_answer_traced_contract.py::test_a_prior_set_x_leaves_each_answer_its_own`
- `answer-traced-at-open`: `tests/conformance/test_answer_traced_at_open_contract.py::test_a_shell_traced_at_open_leaves_each_answer_its_own`
- `answer-backreference`: `tests/conformance/test_answer_backreference_contract.py::test_a_backreference_in_expects_compiles_and_answers_once`
- `timeout`: `tests/conformance/test_timeout_contract.py::test_a_command_exceeding_its_budget_fails_the_documented_way`

The suite also checks `exec` on an SSH host that declares a session-setup
hook marking each session it sets up: such a host has no session without a
terminal, and the mark shows the hook ran as the user the session is for.
Those cells' labels name their kind with `-hooked`.
