<!-- GENERATED FILE -- do not edit by hand.
     scripts/render_support_matrix.py (render_command_contracts) renders this
     from the `entries` marker on each command contract checked
     through `run`.
     Regenerate with `uv run python -m scripts.render_support_matrix`;
     edits are overwritten. -->

(command-contract-run)=

# `run`: a command in the host's session

*Reference.*

`run` sends a command to the host's one persistent shell session, so what
one command changes there (the working directory, a variable) is still
there for the next. You call it from Python, as
{meth}`Host.run <otto.host.host.Host.run>`; the CLI has no `run`.
The rules every command shares -- what a contract is, what its promises
mean, and how to read what is not promised -- are on
{ref}`Command contracts <command-contracts>`.

## Which session `run` takes

`run` always uses the host's one persistent shell session, whatever the
host's term. On an embedded host, such as a Zephyr board, that session is
the board's one console session.

## What `run` promises

Each promise below is checked through `run` on every kind of host the
conformance suite reaches ({ref}`the list <command-contracts-checked>`), except
where its **Not checked** column says otherwise; the numbered notes below say why.

| With `run` you can | Not checked | {ref}`Promise id <command-contracts-promise-id>` |
| --- | --- | --- |
| run a command and trust the exit code otto hands back | -- | `exec-exit-code` |
| read a command's output without otto's own prompts, echo and markers mixed into it | -- | `exec-framing` |
| read a command's output exactly as the command wrote it -- blank lines, spaces, tabs and carriage returns intact -- with only the one final newline removed | -- | `exec-output-exact` |
| read a command's output -- none, one line or many, or a line that only looks like one of otto's markers -- with none of the markers otto frames each command with in it, on the console or in `console.log` and `verbose.log` | -- | `frame-output` |
| open a named session with `open_session` and read its commands' output with none of otto's markers in it, on the console or in `console.log` and `verbose.log` | not on a Zephyr board, a BusyBox device over `console` and a GNU/Linux machine over `console` (note 1) | `frame-session` |
| run a command as another user -- with `user=`, inside `as_user()`, on a named session after `switch_user`, with `sudo=True`, or as a user reached through a login proxy -- and read its output with none of otto's markers in it, on the console or in `console.log` and `verbose.log` | not on a BusyBox device and a Zephyr board (note 2); otto's sudo prompt line in a `sudo=True` value (note 3); `switch_user` on a named session over `console` (note 4); a user reached through a login proxy, where none is declared (note 5) | `frame-identity` |
| drive an application shell with `AppShell.cmd`, on a session of its own or on a borrowed named session, and read exactly its replies, with none of otto's markers in any reply, on the console or in `console.log` and `verbose.log` | not on a Zephyr board, the local machine, BusyBox's applets run on the local machine, a BusyBox device over `console` and a GNU/Linux machine over `console` (note 6) | `frame-app-shell` |
| trust that a command that failed part-way through a sequence is reported as a failure rather than as success | -- | `exec-failure-in-sequence` |
| read `retcode` 128+N for a command killed by signal N, as a shell reports it, and keep using the host afterwards | not on a Zephyr board (note 7) | `exec-signal-exit` |
| `cd`, `export` or `set` in one `run` and have the next `run` on that host start there | not on a Zephyr board (note 8) | `run-keeps-state` |
| read the host log and find the lines of each command's `output`, one record per line, blank lines and a program's own `\r` kept, under `log=NORMAL` and `log=QUIET`, and nothing under `log=NEVER` | -- | `exec-log` |
| run a command under a dry run and have it reach no device, getting back a `NotRun` result with `retcode == -1`, `command` the line a live call would type, and an `output` that raises `CommandNotRunError` | not on a Zephyr board (note 9) | `exec-dry-run` |
| pass `expects=`, `sudo=` or `user=` to `run` or `exec`, alone or together, on a `ShellCommand` or inside `as_user()`, and get the same effect on every entry; where the device cannot honour an option, the call raises `UnsupportedOptionError` naming it, and nothing is typed | `expects=` on a Zephyr board (note 10); `sudo=` with `user=` on a device (note 11); `user=` and `as_user()` without a second user (note 12) | `exec-options` |
| type a command holding punctuation, a TAB, UTF-8 text or an unquoted `!word`, or one ending in a `#` comment, and have the shell receive it byte for byte, the comment read as a comment; one holding a control character a terminal would act on reaches a session without a terminal intact, and on a session with one is refused with `UntypableCommandError` before anything is typed | not on a Zephyr board (note 13) | `typed-input` |
| pass `terminal=True` or `terminal=False` and have the command run with a terminal or without one, as asked, or see otto refuse the value by name | -- | `terminal-switch` |
| give a command a time budget and have a breach reported the same way on every host, with the process otto started stopped, the call returned once the budget and otto's bounded cleanup have passed, even when the command closed its output, and the session usable afterwards | not on a Zephyr board (note 14) | `timeout` |

On some devices a promise above is narrower: see
{ref}`Where a device gets a narrower promise <command-contracts-narrower>`.

## Where a promise is not checked

1. Not checked on a Zephyr board, a BusyBox device over `console` and a GNU/Linux machine over `console`, so not promised there: a named session there would be a second connection to a console that serves one client; the contract does not dial it, because a refused connection can leave a Zephyr board refusing every connection until it is restarted.
2. Not checked on a BusyBox device and a Zephyr board, so not promised there: the host declares no second user and no user reached through a login proxy, so there is no other user to run a command as.
3. With `sudo=True`, where sudo asks for a password, the value may begin with a line `otto-sudo-<id>:`, the prompt otto sets. This is measured, not promised: `run` has the line, and `exec` has it only where sudo asks every time.
4. On a machine reached over `console`, `switch_user` on a named session is not checked: a named session there would be a second connection to a console that serves one client.
5. Running as a user reached through a login proxy, and that user being refused a file only the login may read, is checked only on hosts whose lab entry declares such a user.
6. Not checked on a Zephyr board, the local machine, BusyBox's applets run on the local machine, a BusyBox device over `console` and a GNU/Linux machine over `console`, so not promised there: an application shell needs a session of its own or a named one, which on a console that serves one client would be a second connection; and the contract drives `sh -i`, which it asks only of a unix host or a BusyBox device.
7. Not checked on a Zephyr board, so not promised there: the Zephyr shell runs each command on its own thread rather than as a process, so there is no command a signal can kill there.
8. Not checked on a Zephyr board, so not promised there: otto has not measured how the Zephyr shell's state carries from one `run` to the next, so this is not checked there.
9. Not checked on a Zephyr board, so not promised there: the Zephyr shell has no stock command that leaves an effect a later command can read back, so nothing on the device could show whether a command ran; a unit test checks that a dry run writes nothing to an open Zephyr session.
10. On a Zephyr board `expects=` is honoured, but its shell has no command that prompts and reads a line, so unit tests check it, not a device.
11. `sudo=` together with `user=` is not run on a device yet: the suite does not yet answer sudo's password for a second user, so only a stand-in `sudo` on the local machine checks it.
12. `user=` and `as_user()` are checked only on hosts whose login has a second user to switch to.
13. Not checked on a Zephyr board, so not promised there: no command of the Zephyr shell reads its own argument back as data, and its line editor takes a TAB as completion.
14. Not checked on a Zephyr board, so not promised there: otto does not test what happens when a Zephyr command runs longer than its timeout, so it promises nothing about it. The Zephyr shell runs one command at a time, on its own thread, so a command made to outlive its budget would block the very shell the test then has to find still answering; and the bed firmware has no command that blocks for a chosen time (issue #1066).

## Declared exceptions and undefined behaviour

These declared exceptions apply to `run`; each is described on
{ref}`Command contracts <command-contracts>`:

- {ref}`How long one line of a command can be, on a session with a terminal <exception-how-long-one-line-of-a-command-can-be-on-a-session-with-a-terminal>`
- {ref}`A 0xFF byte in a command's output, on a console whose host record sets console_options.escapes_iac: false <exception-a-0xff-byte-in-a-command-s-output-on-a-console-whose-host-record-sets-console-options-escapes-iac-false>`
- {ref}`Elevating a command with sudo= on run and exec, on the embedded and zephyr host families <exception-elevating-a-command-with-sudo-on-run-and-exec-on-the-embedded-and-zephyr-host-families>`
- {ref}`Running a command as another user= on run and exec, on the embedded and zephyr host families <exception-running-a-command-as-another-user-on-run-and-exec-on-the-embedded-and-zephyr-host-families>`

What is never measured, so not promised, for `run` as for every command:
{ref}`Undefined <command-contracts-undefined>`.

(command-contract-run-known-gaps)=
### Known gaps (not device limitations)

- On the local machine, a timed-out `run` of a command inside a subshell, or of a list or loop whose remainder runs long, can end the session: it is marked unusable, and its working directory and variables are lost; a lone command or pipeline is stopped and the session kept. What closing that session stops is on {ref}`What the stop reaches <exec-stop-reach>`, and when a given-up session is closed is on {ref}`Closing a session <closing-a-session>` (issue #1101).
