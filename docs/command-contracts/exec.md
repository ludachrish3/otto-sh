<!-- GENERATED FILE -- do not edit by hand.
     scripts/render_support_matrix.py (render_command_contracts) renders this
     from the `entries` marker on each command contract checked
     through `exec`.
     Regenerate with `uv run python -m scripts.render_support_matrix`;
     edits are overwritten. -->

(command-contract-exec)=

# `exec`: a one-off command

*Reference.*

`exec` runs a one-off command. On most hosts it runs on a session of its
own and shares nothing with `run`. On a console it starts from what `run`
left and leaves nothing behind. On an embedded host it shares `run`'s
session too; a Zephyr shell, whose frame does not isolate, keeps what
it changes (not measured on a board)
({ref}`what an exec shares with run <exec-session>`,
{ref}`shell state <exec-frame-shell-state>`). From the
CLI it is `otto host <id> exec` ({doc}`/cli/host/exec`); from
Python, {meth}`Host.exec <otto.host.host.Host.exec>`.
The rules every command shares -- what a contract is, what its promises
mean, and how to read what is not promised -- are on
{ref}`Command contracts <command-contracts>`.

## Which session `exec` takes

- The host's one persistent shell session, the one `run` uses: when the host is reached over `console` (a console serves one client), or is an embedded host such as a Zephyr board, whatever the call needs; concurrent calls take turns on it. On a console a call with a `user` switches the session to that user for the call and back; an embedded host refuses `user`.
- A shell session otto keeps for `exec` beside the one `run` uses, with a terminal: when the host is reached over `telnet`; or over `ssh` where the call has a terminal: `terminal` unset or `True`, or a call that needs one (it passes `expects` (patterns otto answers while the command runs, such as a password prompt) or `sudo=True`), runs as a `user` otto cannot log in as directly, the host's login is **proxied** (otto logs in as one account and then switches to the one it runs as; [Credentials and login proxies](../configuration/host-sources.md#credentials-and-login-proxies)), or the host declares a **session-setup hook** (project code otto runs on every shell session it opens; {ref}`Session setup <per-host-session-setup>`); a call with a `user` runs in a session opened as that user, over their own SSH connection where they have SSH credentials of their own. What the suite checks through a proxied login is under {ref}`What is not covered at all <command-contracts-not-covered>`.
- A shell session otto keeps for `exec` beside the one `run` uses, without a terminal: when the host is reached over `ssh`, the call passes `terminal=False` and none of the cases above applies, including `exec(user=...)` for a user with SSH credentials of their own, over an SSH connection as that user; or the host is the local host, whose sessions read a pipe (each call opens one of its own and closes it after).
- `docker exec` through the container's parent host, as one of the parent's own `exec` calls: when the host is a docker container.

## What `exec` promises

Each promise below is checked through `exec` on every kind of host the
conformance suite reaches ({ref}`the list <command-contracts-checked>`), except
where its **Not checked** column says otherwise; the numbered notes below say why.

| With `exec` you can | Not checked | {ref}`Promise id <command-contracts-promise-id>` |
| --- | --- | --- |
| run a command and trust the exit code otto hands back | not on BusyBox's applets run on the local machine (note 1) | `exec-exit-code` |
| read a command's output without otto's own prompts, echo and markers mixed into it | not on BusyBox's applets run on the local machine (note 1) | `exec-framing` |
| read a command's output exactly as the command wrote it -- blank lines, spaces, tabs and carriage returns intact -- with only the one final newline removed | not on BusyBox's applets run on the local machine (note 1) | `exec-output-exact` |
| read a command's output -- none, one line or many, or a line that only looks like one of otto's markers -- with none of the markers otto frames each command with in it, on the console or in `console.log` and `verbose.log` | not on BusyBox's applets run on the local machine (note 1) | `frame-output` |
| run a command as another user -- with `user=`, inside `as_user()`, with `sudo=True`, or as a user reached through a login proxy -- and read its output with none of otto's markers in it, on the console or in `console.log` and `verbose.log` | not on BusyBox's applets run on the local machine (note 1); not on a BusyBox device and a Zephyr board (note 2); otto's sudo prompt line in a `sudo=True` value (note 3); a user reached through a login proxy, where none is declared (note 4) | `frame-identity` |
| read `retcode` 128+N for a command killed by signal N, as a shell reports it, and keep using the host afterwards | not on BusyBox's applets run on the local machine (note 1); not on a Zephyr board (note 5) | `exec-signal-exit` |
| run an `exec` that starts from the state its session was set up with (a console's narrower promise is linked below the table), and trust that its `cd`, variables, options, `exit` and, where it runs on a terminal, its terminal settings reach no later `exec` | not on BusyBox's applets run on the local machine (note 1); not on a Zephyr board (note 6) | `exec-isolated` |
| run an `exec` without `expects=` and have its command read end of file on stdin, rather than wait on a terminal nobody types into | not on BusyBox's applets run on the local machine (note 1); not on a Zephyr board (note 7) | `exec-stdin` |
| gather several `exec` calls on one host and have each return its own command's output, never another call's | not on BusyBox's applets run on the local machine (note 1) | `exec-concurrent` |
| cancel an `exec` and have otto stop its command before the cancellation reaches you (on the local machine: its process group terminated, and what is left in it after the grace killed, as {ref}`What the stop reaches <exec-stop-reach>` says), with the host answering the next command | not on BusyBox's applets run on the local machine (note 1); not on a Zephyr board, a BusyBox device over `console` and a GNU/Linux machine over `console` (note 8) | `exec-cancel` |
| read the host log and find the lines of each command's `output`, one record per line, blank lines and a program's own `\r` kept, under `log=NORMAL` and `log=QUIET`, and nothing under `log=NEVER` | not on BusyBox's applets run on the local machine (note 1) | `exec-log` |
| run a command under a dry run and have it reach no device, getting back a `NotRun` result with `retcode == -1`, `command` the line a live call would type, and an `output` that raises `CommandNotRunError` | not on BusyBox's applets run on the local machine (note 1); not on a Zephyr board (note 9) | `exec-dry-run` |
| pass `expects=`, `sudo=` or `user=` to `run` or `exec`, alone or together, on a `ShellCommand` or inside `as_user()`, and get the same effect on every entry; where the device cannot honour an option, the call raises `UnsupportedOptionError` naming it, and nothing is typed | not on BusyBox's applets run on the local machine (note 1); `expects=` on a Zephyr board (note 10); switching user without a second user (note 11) | `exec-options` |
| send a command as another user -- with `user=`, inside `as_user()`, or as root with `sudo=True` -- and have it run as that user: asking who it runs as answers that user, a file only the login may read is refused to that user and read once anyone may read it, and a file only root may read is read as root; `sudo=True` with a second user's name runs as root with that user as `SUDO_USER`, or is refused where sudo refuses that user. `user="root"` runs as root where the host declares a password for root. A user whose own login the server refuses is denied by name: the call does not go through root or `su`, and the next command answers as the login | not on BusyBox's applets run on the local machine (note 1); not on a Zephyr board (note 12); file permissions on the local machine (note 13); `user="root"` with a password for root (note 14); a declared user with no credential, reached through root (issue #2343) (note 15) | `identity-command` |
| rely on otto to refuse a command with `user="root"` where the host declares no password for root: it raises `LoginProxyError` naming root rather than answer the password prompt itself, and the next command answers as the login | not on a BusyBox device, a Zephyr board, the local machine, the local machine logged in to over SSH and BusyBox's applets run on the local machine (note 16) | `identity-command-root-refused` |
| type a command holding punctuation, a TAB, UTF-8 text or an unquoted `!word`, or one ending in a `#` comment, and have the shell receive it byte for byte, the comment read as a comment | not on BusyBox's applets run on the local machine (note 1); not on a Zephyr board (note 17) | `typed-input` |
| send a command holding a control character a terminal would act on: it reaches a session without a terminal intact, and on a session with one is refused with `UntypableCommandError` before anything is typed | not on BusyBox's applets run on the local machine (note 1); not on a Zephyr board (note 17) | `typed-input-bel` |
| pass `terminal=True` or `terminal=False` and have the command run with a terminal or without one, as asked, or see otto refuse the value by name | not on BusyBox's applets run on the local machine (note 1) | `terminal-switch` |
| pass `terminal=True` or `terminal=False` on some calls and have the calls that leave it unset still answered, and, where the device can tell, in the mode they had | not on BusyBox's applets run on the local machine (note 1); the mode itself on a Zephyr board (note 18) | `terminal-switch-keeps-default` |
| send a 4,000-character command through `exec` and get its own answer and exit code back, then the next command's own answer; on a BusyBox device reached over `ssh` otto refuses such a command today before sending it, with `UnsupportedOnUserlandError` (issue #1223) | not on BusyBox's applets run on the local machine (note 1); not on a GNU/Linux machine, a Zephyr board, a BusyBox device over `console` and a BusyBox device over `telnet` (note 19) | `failure-long-exec` |
| time out or cancel an `exec` in a docker container and find its command stopped inside the container; today otto does not do this: the command keeps running inside the container after the call returns (issue #1200), and the container answers the next command | not on BusyBox's applets run on the local machine (note 1); not on a GNU/Linux machine, a BusyBox device, a Zephyr board, the local machine and the local machine logged in to over SSH (note 20) | `failure-container-stop` |
| issue a command and then another, and read each one's own answer and exit code, with nothing of an earlier call's left on the line | not on BusyBox's applets run on the local machine (note 1) | `answer-follow-up` |
| answer a prompt with `expects` whose pattern names one of its own groups again by number, as in `(a)\1`, have it matched and answered once, and read the next call's own answer | not on BusyBox's applets run on the local machine (note 1); not on a Zephyr board (note 21) | `answer-backreference` |
| give a command a time budget and have a breach reported the same way on every host, with the process otto started stopped, the call returned once the budget and otto's bounded cleanup have passed, even when the command closed its output, and the session usable afterwards | not on BusyBox's applets run on the local machine (note 1); not on a Zephyr board (note 22) | `timeout` |

On some devices a promise above is narrower: see
{ref}`Where a device gets a narrower promise <command-contracts-narrower>`.

On some devices a promise above has a known gap: see
{ref}`Known gaps <command-contract-exec-known-gaps>`.

## Where a promise is not checked

1. Not checked on BusyBox's applets run on the local machine: there the applets are put on the `PATH` of the `run` session only, which a one-off `exec` session never sees.
2. Not checked on a BusyBox device and a Zephyr board, so not promised there: the host declares no second user and no user reached through a login proxy, so there is no other user to run a command as.
3. With `sudo=True`, where sudo asks for a password, the value may begin with a line `otto-sudo-<id>:`, the prompt otto sets. This is measured, not promised: `run` has the line, and `exec` has it only where sudo asks every time.
4. Running as a user reached through a login proxy is checked only on hosts whose lab entry declares such a user.
5. Not checked on a Zephyr board, so not promised there: the Zephyr shell runs each command on its own thread rather than as a process, so there is no command a signal can kill there.
6. Not checked on a Zephyr board, so not promised there: otto has not measured whether one `exec` on a Zephyr board can change the shell state the next one sees, so this is not checked there.
7. Not checked on a Zephyr board, so not promised there: the Zephyr shell runs each command on its own thread rather than as a process with a stdin, so there is nothing to read there.
8. Not checked on a Zephyr board, a BusyBox device over `console` and a GNU/Linux machine over `console`, so not promised there: otto checks a cancelled `exec` on a Zephyr board and on a console with unit tests rather than on a device. The bed firmware has no command that blocks (issue #1066), and a Zephyr guest is never driven to a cancellation (issue #260); and a console takes one client, so otto cannot watch the command from a second connection while it cancels it.
9. Not checked on a Zephyr board, so not promised there: the Zephyr shell has no stock command that leaves an effect a later command can read back, so nothing on the device could show whether a command ran; a unit test checks that a dry run writes nothing to an open Zephyr session.
10. On a Zephyr board `expects=` is honoured, but its shell has no command that prompts and reads a line, so unit tests check it, not a device.
11. Switching to another user with `user=` and `as_user()` is checked only on hosts whose login has a second user to switch to. Where a host refuses `user=`, the refusal is checked on its own: the call raises `UnsupportedOptionError` naming the option, and nothing is typed.
12. Not checked on a Zephyr board, so not promised there: the host declares no other user to run a command as and its login is not root, or it has no way to say which user a command runs as, or nowhere to put a file.
13. On the local machine, directly and over `ssh`, only which user a command runs as is checked: the second user and root there are stand-ins that change the answer to that question alone, so no file permission and no `SUDO_USER` is checked.
14. `user="root"` running as root where the host declares a password for root is checked on no device: the GNU/Linux machines in the lab declare none, the BusyBox devices log in as root, and on the local machine root is a stand-in. Where the login may not become root with `sudo`, its `sudo` refusal is checked instead.
15. The lab format has no way yet to declare a user who has no credential and is to be reached through root (issue #2343), so no call as one is checked.
16. Not checked on a BusyBox device, a Zephyr board, the local machine, the local machine logged in to over SSH and BusyBox's applets run on the local machine, so not promised there: the login is root, or may not become root with `sudo`, or the host declares a password for root; or it has no way to say which user a command runs as; and on the local machine, directly and over `ssh`, a stand-in `su` asks no password, so there is no prompt to refuse.
17. Not checked on a Zephyr board, so not promised there: no command of the Zephyr shell reads its own argument back as data, and its line editor takes a TAB as completion.
18. On a Zephyr board only that the calls that leave `terminal` unset are still answered is checked: its shell has no command that reads whether it has a terminal.
19. Not checked on a GNU/Linux machine, a Zephyr board, a BusyBox device over `console` and a BusyBox device over `telnet`, so not promised there: otto checks a long command on a BusyBox device reached over `ssh`, where otto refuses it today, and on the local machine, directly and over `ssh`, where it passes; it promises nothing about a long command anywhere else. otto refuses because the line it would type, the command with otto's own framing added, is longer than the 4095 characters a terminal delivers intact, and a longer line would be cut with no error ([run-command-line-length](../architecture/subsystems/busybox-support.md#run-command-line-length)).
20. Not checked on a GNU/Linux machine, a BusyBox device, a Zephyr board, the local machine and the local machine logged in to over SSH, so not promised there: otto checks this only in two containers its tests start, an Alpine one and a CentOS one, each on a GNU/Linux machine; no other host is a container.
21. Not checked on a Zephyr board, so not promised there: a Zephyr shell has no command that reads its input.
22. Not checked on a Zephyr board, so not promised there: otto does not test what happens when a Zephyr command runs longer than its timeout, so it promises nothing about it. The Zephyr shell runs one command at a time, on its own thread, so a command made to outlive its budget would block the very shell the test then has to find still answering; and the bed firmware has no command that blocks for a chosen time (issue #1066).

## Declared exceptions and undefined behaviour

These declared exceptions apply to `exec`; each is described on
{ref}`Command contracts <command-contracts>`:

- {ref}`How long one line of a command can be, on a session with a terminal <exception-how-long-one-line-of-a-command-can-be-on-a-session-with-a-terminal>`
- {ref}`A 0xFF byte in a command's output, on a console whose host record sets console_options.escapes_iac: false <exception-a-0xff-byte-in-a-command-s-output-on-a-console-whose-host-record-sets-console-options-escapes-iac-false>`
- {ref}`Elevating a command with sudo= on run and exec, on the embedded and zephyr host families <exception-elevating-a-command-with-sudo-on-run-and-exec-on-the-embedded-and-zephyr-host-families>`
- {ref}`Another user= on run, exec and login, on the embedded and zephyr host families <exception-another-user-on-run-exec-and-login-on-the-embedded-and-zephyr-host-families>`

What is never measured, so not promised, for `exec` as for every command:
{ref}`Undefined <command-contracts-undefined>`.

(command-contract-exec-known-gaps)=
### Known gaps (not device limitations)

- `failure-long-exec`: A line typed into a shell through a terminal is SILENTLY CUT past 4095 characters -- the kernel holds one typed line in a 4096-byte buffer, its newline included -- so a different, shorter command runs and its success is reported as the caller's ([`run-command-line-length`](../architecture/subsystems/busybox-support.md#run-command-line-length)).
- `identity-command`: For a user the lab declares by login name alone, whose login the server refuses, only `exec` with `user=` over `ssh` is denied as that login; `run`, `as_user()`, and `exec` over `telnet` or a serial console type `su` instead, and fail on its password prompt (issue #1823).
- `identity-command`: After otto refuses `user=` for a user the host declares no password for, a `run`, or an `exec` over a serial console, leaves its session at `su`'s password prompt: the next command on that session times out or is reported as never run, and a serial console stays logged in until it is logged out (issue #2211).
- `identity-command-root-refused`: After otto refuses `user=` for a user the host declares no password for, a `run`, or an `exec` over a serial console, leaves its session at `su`'s password prompt: the next command on that session times out or is reported as never run, and a serial console stays logged in until it is logged out (issue #2211).
- `answer-backreference`: A pattern of `expects` that names one of its own groups again by number, as in `(a)\1`, is refused with `re.error` (issue #1683).

(command-contract-exec-host-forms)=
### Per-host forms

- An `exec(sudo=True)` sent through a shell session on a host that elevates with sudo types one of two forms, set per host by `userland_options.sudo_form` ({ref}`sudo-form`). Unset, otto asks the host's sudo `sudo -l "$SHELL"` once per login, on that login's first such `exec`: `shell` on a yes, `validate` when sudo says not allowed and then holds a timestamp (`sudo -n -v`); a refusal after the password with no timestamp fails that `exec` without a second password; any other outcome is unread, uses `shell` and is asked again. One login's answer is never used for another. `run(sudo=True)` does not read it and types `sudo -S <cmd>` (issue #1086).
- `shell` (the default): one sudo call, `sudo -S "$SHELL" -c '<cmd>'`, so the whole command string runs as root, in a new shell of the login's own kind (not the pooled shell: its functions, aliases and unexported variables are not seen). It needs the host's sudoers to allow the login's shell; where it does not, the `exec` returns sudo's refusal (status 1) and nothing runs: set `sudo_form` to `validate` (`tests/unit/host/test_exec_stdin.py`).
- `validate`: `sudo -S -v`, then `sudo -n <cmd>`, so only the command's first simple command runs as root. It needs the host's sudo to keep its timestamp between the two calls; on a sudo with `timestamp_timeout=0` the password is accepted and the command is then refused (`sudo: a password is required`, status 1) and does not run: set `sudo_form` to `shell` (`tests/unit/host/test_exec_stdin.py`).
