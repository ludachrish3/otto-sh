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
| run a command as another user -- with `user=`, inside `as_user()`, with `sudo=True`, or as a user reached through a login proxy -- and read its output with none of otto's markers in it, on the console or in `console.log` and `verbose.log` | not on a BusyBox device and a Zephyr board (note 1); otto's sudo prompt line in a `sudo=True` value (note 2); a user reached through a login proxy, where none is declared (note 3) | `frame-identity` |
| trust that a command that failed part-way through a sequence is reported as a failure rather than as success | -- | `exec-failure-in-sequence` |
| read `retcode` 128+N for a command killed by signal N, as a shell reports it, and keep using the host afterwards | not on a Zephyr board (note 4) | `exec-signal-exit` |
| issue an `exec` between two `run` calls and have the second `run` start where the first left off: the `exec`'s `cd`, variables, options and `exit` do not reach it | not on a Zephyr board (note 5) | `run-after-exec` |
| `cd`, `export` or `set` in one `run` and have the next `run` on that host start there | not on a Zephyr board (note 6) | `run-keeps-state` |
| read the host log and find the lines of each command's `output`, one record per line, blank lines and a program's own `\r` kept, under `log=NORMAL` and `log=QUIET`, and nothing under `log=NEVER` | -- | `exec-log` |
| run a command under a dry run and have it reach no device, getting back a `NotRun` result with `retcode == -1`, `command` the line a live call would type, and an `output` that raises `CommandNotRunError` | not on a Zephyr board (note 7) | `exec-dry-run` |
| pass `expects=`, `sudo=` or `user=` to `run` or `exec`, alone or together, on a `ShellCommand` or inside `as_user()`, and get the same effect on every entry; where the device cannot honour an option, the call raises `UnsupportedOptionError` naming it, and nothing is typed | `expects=` on a Zephyr board (note 8); switching user without a second user (note 9) | `exec-options` |
| send a command as another user -- with `user=`, inside `as_user()`, or as root with `sudo=True` -- and have it run as that user: asking who it runs as answers that user, a file only the login may read is refused to that user and read once anyone may read it, and a file only root may read is read as root; `sudo=True` with a second user's name runs as root with that user as `SUDO_USER`, or is refused where sudo refuses that user. `user="root"` runs as root where the host declares a password for root. A user whose own login the server refuses is denied by name: the call does not go through root or `su`, and the next command answers as the login | not on a Zephyr board (note 10); file permissions on the local machine (note 11); `user="root"` with a password for root (note 12); a declared user with no credential, reached through root (issue #2343) (note 13) | `identity-command` |
| rely on otto to refuse a command with `user="root"` where the host declares no password for root: it raises `LoginProxyError` naming root rather than answer the password prompt itself, and the next command answers as the login | not on a BusyBox device, a Zephyr board, the local machine, the local machine logged in to over SSH and BusyBox's applets run on the local machine (note 14) | `identity-command-root-refused` |
| type a command holding punctuation, a TAB, UTF-8 text or an unquoted `!word`, or one ending in a `#` comment, and have the shell receive it byte for byte, the comment read as a comment | not on a Zephyr board (note 15) | `typed-input` |
| send a command holding a control character a terminal would act on: it reaches a session without a terminal intact, and on a session with one is refused with `UntypableCommandError` before anything is typed | not on a Zephyr board (note 15) | `typed-input-bel` |
| pass `terminal=True` or `terminal=False` and have the command run with a terminal or without one, as asked, or see otto refuse the value by name | -- | `terminal-switch` |
| pass `terminal=True` or `terminal=False` on some calls and have the calls that leave it unset still answered, and, where the device can tell, in the mode they had | the mode itself on a Zephyr board (note 16) | `terminal-switch-keeps-default` |
| issue a command and then another, and read each one's own answer and exit code, with nothing of an earlier call's left on the line | -- | `answer-follow-up` |
| turn on the shell's trace (`set -x`) and then read, for the next command and the three after it, each one's exit code and its own answer among the trace lines, with none of otto's frame in any value | not on a Zephyr board (note 17) | `answer-traced-prior` |
| take a session whose shell a setup hook already set to trace, and read each command's exit code and its own answer among the trace lines, with none of otto's frame in any value | not on a Zephyr board, the local machine, BusyBox's applets run on the local machine, a BusyBox device over `console`, a BusyBox device over `telnet`, a GNU/Linux machine over `console` and a GNU/Linux machine over `telnet` (note 18) | `answer-traced-at-open` |
| answer a prompt with `expects` whose pattern names one of its own groups again by number, as in `(a)\1`, have it matched and answered once, and read the next call's own answer | not on a Zephyr board (note 19) | `answer-backreference` |
| give a command a time budget and have a breach reported the same way on every host, with the process otto started stopped, the call returned once the budget and otto's bounded cleanup have passed, even when the command closed its output, and the session usable afterwards | not on a Zephyr board (note 20) | `timeout` |

On some devices a promise above is narrower: see
{ref}`Where a device gets a narrower promise <command-contracts-narrower>`.

On some devices a promise above has a known gap: see
{ref}`Known gaps <command-contract-run-known-gaps>`.

## What a named session promises

`host.open_session(name)` opens a further shell session on the host, and you
run a command on it with the session's own `run`.

| On a named session you can | Not checked | {ref}`Promise id <command-contracts-promise-id>` |
| --- | --- | --- |
| open a named session with `open_session` and read its commands' output with none of otto's markers in it, on the console or in `console.log` and `verbose.log` | not on a Zephyr board, a BusyBox device over `console` and a GNU/Linux machine over `console` (note 21) | `frame-session` |
| switch the session to another user with `switch_user`, and read the output of a command you then run on it with none of otto's markers in it, on the console or in `console.log` and `verbose.log` | not on a BusyBox device and a Zephyr board (note 1); not on a GNU/Linux machine over `console` (note 22) | `frame-identity` |
| switch the session to another user with `switch_user`, and have the commands you then run on it run as that user: asking who they run as answers that user, and a file only the login may read is refused to that user and read once anyone may read it | not on a Zephyr board (note 10); file permissions on the local machine (note 11); a declared user with no credential, reached through root (issue #2343) (note 13); not on a GNU/Linux machine over `console`, a BusyBox device over `console`, a BusyBox device over `ssh` and a BusyBox device over `telnet` (note 23); a named session as a login the server refuses (note 24) | `identity-command` |
| issue a command and then another, and read each one's own answer and exit code, with nothing of an earlier call's left on the line | not on a GNU/Linux machine over `console`, a BusyBox device over `console`, a Zephyr board over `console` and a Zephyr board over `telnet` (note 25) | `answer-follow-up` |
| turn on the shell's trace (`set -x`) and then read, for the next command and the three after it, each one's exit code and its own answer among the trace lines, with none of otto's frame in any value | not on a Zephyr board (note 17); not on a GNU/Linux machine over `console` and a BusyBox device over `console` (note 26) | `answer-traced-prior` |
| take a session whose shell a setup hook already set to trace, and read each command's exit code and its own answer among the trace lines, with none of otto's frame in any value | not on a Zephyr board, the local machine, BusyBox's applets run on the local machine, a BusyBox device over `console`, a BusyBox device over `telnet`, a GNU/Linux machine over `console` and a GNU/Linux machine over `telnet` (note 18) | `answer-traced-at-open` |

On some devices a promise above is narrower: see
{ref}`Where a device gets a narrower promise <command-contracts-narrower>`.

On some devices a promise above has a known gap: see
{ref}`Known gaps <command-contract-run-known-gaps>`.

## What an application shell promises

An application shell is a program with a prompt of its own, such as a database
client, that you enter on a session and send commands to with its own `run`.

| In an application shell you can | Not checked | {ref}`Promise id <command-contracts-promise-id>` |
| --- | --- | --- |
| drive an application shell with `AppShell.cmd`, on a session of its own, and read exactly its replies, with none of otto's markers in any reply, on the console or in `console.log` and `verbose.log` | not on a Zephyr board, the local machine, BusyBox's applets run on the local machine, a BusyBox device over `console` and a GNU/Linux machine over `console` (note 27) | `frame-app-shell` |
| drive an application shell with `AppShell.cmd` on a named session you opened, and read exactly its replies, with none of otto's markers in any reply, on the console or in `console.log` and `verbose.log` | not on a Zephyr board, the local machine, BusyBox's applets run on the local machine, a BusyBox device over `console` and a GNU/Linux machine over `console` (note 27) | `frame-app-shell-borrowed` |
| issue a command and then another, and read each one's own answer, with nothing of an earlier call's left on the line | only on some hosts (note 28) | `answer-follow-up` |

## Where a promise is not checked

1. Not checked on a BusyBox device and a Zephyr board, so not promised there: the host declares no second user and no user reached through a login proxy, so there is no other user to run a command as.
2. With `sudo=True`, where sudo asks for a password, the value may begin with a line `otto-sudo-<id>:`, the prompt otto sets. This is measured, not promised: `run` has the line, and `exec` has it only where sudo asks every time.
3. Running as a user reached through a login proxy is checked only on hosts whose lab entry declares such a user.
4. Not checked on a Zephyr board, so not promised there: the Zephyr shell runs each command on its own thread rather than as a process, so there is no command a signal can kill there.
5. Not checked on a Zephyr board, so not promised there: otto has not measured whether an `exec` on a Zephyr board can change the shell state a later `run` sees, so this is not checked there.
6. Not checked on a Zephyr board, so not promised there: otto has not measured how the Zephyr shell's state carries from one `run` to the next, so this is not checked there.
7. Not checked on a Zephyr board, so not promised there: the Zephyr shell has no stock command that leaves an effect a later command can read back, so nothing on the device could show whether a command ran; a unit test checks that a dry run writes nothing to an open Zephyr session.
8. On a Zephyr board `expects=` is honoured, but its shell has no command that prompts and reads a line, so unit tests check it, not a device.
9. Switching to another user with `user=` and `as_user()` is checked only on hosts whose login has a second user to switch to. Where a host refuses `user=`, the refusal is checked on its own: the call raises `UnsupportedOptionError` naming the option, and nothing is typed.
10. Not checked on a Zephyr board, so not promised there: the host declares no other user to run a command as and its login is not root, or it has no way to say which user a command runs as, or nowhere to put a file.
11. On the local machine, directly and over `ssh`, only which user a command runs as is checked: the second user and root there are stand-ins that change the answer to that question alone, so no file permission and no `SUDO_USER` is checked.
12. `user="root"` running as root where the host declares a password for root is checked on no device: the GNU/Linux machines in the lab declare none, the BusyBox devices log in as root, and on the local machine root is a stand-in. Where the login may not become root with `sudo`, its `sudo` refusal is checked instead.
13. The lab format has no way yet to declare a user who has no credential and is to be reached through root (issue #2343), so no call as one is checked.
14. Not checked on a BusyBox device, a Zephyr board, the local machine, the local machine logged in to over SSH and BusyBox's applets run on the local machine, so not promised there: the login is root, or may not become root with `sudo`, or the host declares a password for root; or it has no way to say which user a command runs as; and on the local machine, directly and over `ssh`, a stand-in `su` asks no password, so there is no prompt to refuse.
15. Not checked on a Zephyr board, so not promised there: no command of the Zephyr shell reads its own argument back as data, and its line editor takes a TAB as completion.
16. On a Zephyr board only that the calls that leave `terminal` unset are still answered is checked: its shell has no command that reads whether it has a terminal.
17. Not checked on a Zephyr board, so not promised there: a Zephyr shell has no trace to turn on.
18. Not checked on a Zephyr board, the local machine, BusyBox's applets run on the local machine, a BusyBox device over `console`, a BusyBox device over `telnet`, a GNU/Linux machine over `console` and a GNU/Linux machine over `telnet`, so not promised there: the suite opens a host through a setup hook only over `ssh`, where you log in directly, and a Zephyr shell has no trace to turn on.
19. Not checked on a Zephyr board, so not promised there: a Zephyr shell has no command that reads its input.
20. Not checked on a Zephyr board, so not promised there: otto does not test what happens when a Zephyr command runs longer than its timeout, so it promises nothing about it. The Zephyr shell runs one command at a time, on its own thread, so a command made to outlive its budget would block the very shell the test then has to find still answering; and the bed firmware has no command that blocks for a chosen time (issue #1066).
21. Not checked on a Zephyr board, a BusyBox device over `console` and a GNU/Linux machine over `console`, so not promised there: a named session there would be a second connection to a console that serves one client; the contract does not dial it, because a refused connection can leave a Zephyr board refusing every connection until it is restarted.
22. Not checked on a GNU/Linux machine over `console`: a named session there would be a second connection to a console that serves one client.
23. Not checked on a GNU/Linux machine over `console`, a BusyBox device over `console`, a BusyBox device over `ssh` and a BusyBox device over `telnet`: a named session is switched to a second user of the host, which a BusyBox device does not declare; and it is a connection of its own, which a console that serves one client refuses.
24. A user the lab declares by login name alone signs in by ssh key or agent. That the call is denied where the server refuses that login is checked with `user=` and inside `as_user()` on the GNU/Linux machines, not by `switch_user` on a named session.
25. Not checked on a GNU/Linux machine over `console`, a BusyBox device over `console`, a Zephyr board over `console` and a Zephyr board over `telnet`: a named session there would be a second connection to a console that serves one client.
26. Not checked on a GNU/Linux machine over `console` and a BusyBox device over `console`: a named session there would be a second connection to a console that serves one client.
27. Not checked on a Zephyr board, the local machine, BusyBox's applets run on the local machine, a BusyBox device over `console` and a GNU/Linux machine over `console`, so not promised there: an application shell needs a session of its own or a named one, which on a console that serves one client would be a second connection; and the contract drives `sh -i`, which it asks only of a unix host or a BusyBox device.
28. Checked only on a GNU/Linux machine over `ssh`, a GNU/Linux machine over `telnet`, a BusyBox device over `ssh`, a BusyBox device over `telnet` and the local machine logged in to over SSH: an application shell is a second connection, which a console that serves one client refuses, and is asked only of a unix host or a BusyBox device.

## Declared exceptions and undefined behaviour

These declared exceptions apply to `run`; each is described on
{ref}`Command contracts <command-contracts>`:

- {ref}`How long one line of a command can be, on a session with a terminal <exception-how-long-one-line-of-a-command-can-be-on-a-session-with-a-terminal>`
- {ref}`A 0xFF byte in a command's output, on a console whose host record sets console_options.escapes_iac: false <exception-a-0xff-byte-in-a-command-s-output-on-a-console-whose-host-record-sets-console-options-escapes-iac-false>`
- {ref}`Elevating a command with sudo= on run and exec, on the embedded and zephyr host families <exception-elevating-a-command-with-sudo-on-run-and-exec-on-the-embedded-and-zephyr-host-families>`
- {ref}`Another user= on run, exec and login, on the embedded and zephyr host families <exception-another-user-on-run-exec-and-login-on-the-embedded-and-zephyr-host-families>`

What is never measured, so not promised, for `run` as for every command:
{ref}`Undefined <command-contracts-undefined>`.

(command-contract-run-known-gaps)=
### Known gaps (not device limitations)

- On the local machine, a timed-out `run` of a command inside a subshell, or of a list or loop whose remainder runs long, can end the session: it is marked unusable, and its working directory and variables are lost; a lone command or pipeline is stopped and the session kept. What closing that session stops is on {ref}`What the stop reaches <exec-stop-reach>`, and when a given-up session is closed is on {ref}`Closing a session <closing-a-session>` (issue #1101).
- `identity-command`: For a user the lab declares by login name alone, whose login the server refuses, only `exec` with `user=` over `ssh` is denied as that login; `run`, `as_user()`, and `exec` over `telnet` or a serial console type `su` instead, and fail on its password prompt (issue #1823).
- `identity-command`: After otto refuses `user=` for a user the host declares no password for, a `run`, or an `exec` over a serial console, leaves its session at `su`'s password prompt: the next command on that session times out or is reported as never run, and a serial console stays logged in until it is logged out (issue #2211).
- `identity-command-root-refused`: After otto refuses `user=` for a user the host declares no password for, a `run`, or an `exec` over a serial console, leaves its session at `su`'s password prompt: the next command on that session times out or is reported as never run, and a serial console stays logged in until it is logged out (issue #2211).
- `answer-traced-prior`: After `set -x`, every other command reads as never run, each answer arrives with a later command's, and otto's own markers show in the logs (issue #1906).
- `answer-traced-at-open`: On a shell a setup hook set to trace, every other command reads as never run, its answer arrives with the next one's, and otto's own markers show in the logs (issue #1986).
- `answer-backreference`: A pattern of `expects` that names one of its own groups again by number, as in `(a)\1`, is refused with `re.error` (issue #1683).
