# The exec frame and sessions: the rules

*Reference.*

The frame otto wraps each `exec` in, the commands otto runs as its own, how a
session closes, and the hooks a new session transport implements. Using named
sessions is in {doc}`sessions`.

(exec-frame)=

## The exec frame

Every `exec` is typed into a shell: a **pooled shell**, a shell session otto
keeps for `exec` beside the one `run` uses, or on a console or an embedded
host the host's one session. Which one each host's `exec` takes, and what it
shares with `run`, is {ref}`exec-session`.

When otto types an `exec` into a shell, it wraps the command in an **exec
frame**: a line that runs the command in a subshell (where the frame
isolates; a Zephyr shell's does not), then restores the
terminal and prints otto's **end record**, a marker line carrying the
command's exit status that tells otto the command is over. Which shells each
rule below was measured on is {ref}`exec-frame-measured-shells`.

### What the command reads on stdin

Without `expects=`, an `exec`'s command reads end of file on stdin, so a
command that reads stdin does not wait for input: the exec frame redirects
the command's stdin away from the session's input.

With `expects=`, the command's stdin is the terminal, since otto types its
answers there.

File descriptor 3 exists only for an `exec` typed into a shell for which otto
answers a sudo or su password. That `exec` starts with fd 3 open on the
session's terminal, the password is read from fd 3, and fd 3 is closed before
the command runs, so the command still reads end of file on stdin. Every other
`exec` opens no fd 3, so its command never sees one. On BusyBox 1.16.1, whose
shell refuses to open fd 3 this way, an `exec` for which otto answers a
password fails ({ref}`Undefined <command-contracts-undefined>` says why).

sudo runs the command in one of two forms, chosen per host
({ref}`sudo-form`): by default one call,
`sudo -S "${SHELL:-/bin/sh}" -c 'exec </dev/null; <cmd>'`, whose `sudo` reads the password on
fd 3's terminal; or, under `validate`, `sudo -S -v` on fd 3 and then
`sudo -n <cmd>`. Either way a failed authentication runs nothing. su runs
`su -c 'exec </dev/null; <cmd>'`. With `expects=`, the shell form's
`"${SHELL:-/bin/sh}" -c` and `su -c` drop the redirect, and the command reads
the terminal.

### What the exec frame restores

The frame puts the terminal's settings back after the command, so an `stty`
in the command, or a program that left the terminal raw, does not reach the
next command.

On a pooled shell, the settings put back are the shell's **terminal record**:
the terminal settings otto saved for that shell when it opened the session, in
its **handshake** (the first line otto types into a new shell,
{ref}`described here <per-host-session-setup>`). That record is
taken after otto's own `stty`, so a `session_setup` hook's terminal changes
are part of it.

On a console, `exec` shares the shell `run` uses. There it puts back the
terminal settings it found when it started, so a change a `run` made stays.

Where the settings cannot be read (no `stty`, or a pipe rather than a
terminal), nothing is restored and the command runs as before.

The record lives in a shell variable (listed below). If a command removes it,
otto logs one WARNING, restores nothing more in that shell, and does not reuse
a pooled one. After a user switch, or its undo, a shell that has no record
yet saves the terminal's current settings as its record. A shell that already
has one keeps it. How such a command ends, times out or is stopped is on
{ref}`the results page <command-ends-abnormally>`.

(exec-frame-shell-state)=
### Shell state

The handshake of every bash-family session otto drives makes its shell read
a typed command as a script line, also on an interactive bash or zsh, which
would otherwise expand `!` (and, for zsh, read `#` as a word):
`!` is literal and `#` starts a comment. On bash, zsh and mksh a TAB is a
character too, never completion, even in a command typed before the shell is
back at its prompt (otto types the next command as soon as the previous one
has answered; {ref}`what otto sets in a shell it drives <per-host-session-setup>`).

Where an `exec` starts, and what it can leave behind:

- **A pooled shell** runs nothing but `exec`s, each in a subshell. Each one
  starts from the state the session was set up with (its handshake and any
  `session_setup` hook); no `run` touches it, and nothing an `exec` changes
  reaches the next one. On ssh it is the user's login shell, so the login
  profile has been read; on the local host it is `bash` with no profile,
  opened for the call from the Python process's current directory and
  environment.
- **A console's `exec`** runs in a subshell of the console's one shell, the
  shell `run` uses. It starts from what `run` left there: the same working
  directory, variables and shell options. Nothing it changes (a `cd`, a
  variable, an option, an `exit`) reaches a later `run` or `exec`. `$$`
  inside it is the console's one shell, so a command that kills `$$` ends
  the session, from `exec` as from `run`. On otto's pty test fixture that
  call returns an error result with `retcode` `-1` and an `output` beginning
  `Session died unexpectedly`; a real console line need not close when the
  device's shell dies. What the console promises is on
  {ref}`the console's promise <command-contracts-narrower>`.

The subshell inherits its shell's `set -e`: under it, the command stops at
its first failing statement and reports that status, while the shell itself
does not exit and still prints otto's end record.

When an `exec` times out, has its password refused, or is cancelled, the
frame's own end may not have run. A pooled shell is then stopped and closed, never
handed out again. On a console, otto types one line of its own once the shell
is back, before the call returns or the cancellation reaches you: it puts the
terminal record back and turns `set -e` on again where the shell had it. A
session that cannot confirm that line is dead ({ref}`closing-a-session`).
What the stop reaches is on {ref}`the results page <exec-stop-reach>`.

The same holds for a `run` that times out or is cancelled: otto types its
Ctrl-C before the call returns. If your own session has `set -e` on, that
interrupt can end the shell itself. otto then cannot confirm the shell, the
session is dead, and the next use opens a new session or fails as
{ref}`closing-a-session` describes.

To do this the shell keeps a few unexported variables of otto's:

- `__otto_base`: the terminal record of the handshake, kept for the
  session's life;
- `__otto_tty`: the terminal as a console `exec` found it;
- `__otto_e`: whether `set -e` was on;
- `__otto_rc` and `__otto_f`: the status and flag of the end record.

A probe line's `__otto_probe`, which holds the end of its marker, does not
stay: the line unsets it.

On a console whose shell outlives the session, a work shell
({ref}`console-shell-outlives-session`) also has the alias `__otto_as_w`, the
mark that says it is otto's work shell. The line that starts it hands the
child `__otto_child`, which the child unsets as it takes the mark. The
console's own shell has neither. It keeps `__otto_base`, `__otto_e` and
`__otto_tty` from the first handshake, which ran there. It also holds
`__otto_c`, the program the start line runs, for as long as the work shell
runs: the start line unsets it once the work shell exits, so it stays while
a work shell is left behind.

Each restore unsets `__otto_e` and `__otto_tty` once it has applied them, so
an `exec` whose frame never ran (`timeout=0`, or a frame cut before it saved
anything) restores nothing an earlier `exec` saved. A command that changes
these variables changes what otto restores.

### Line length

On a host declared as an ash shell (`command_frame: "ash"`, as BusyBox
devices are), a line the terminal would cut is refused before anything is
typed, for `run` and an `exec` on a session with a terminal alike. To send
such a command, split it into shorter lines, put it in a script file and run
that, or use `exec(..., terminal=False)` where the call can have it, whose
shell reads a pipe and cuts no line; the refusal says which applies
([the line-length record](../architecture/subsystems/busybox-support.md#run-command-line-length)). The
limits are a
{ref}`declared exception <exception-how-long-one-line-of-a-command-can-be-on-a-session-with-a-terminal>`.

(otto-own-exec)=
## The commands otto runs

otto runs commands of its own on a host: file operations such as `rm`,
transfers, probes, module and power commands, the monitor's parser commands,
reboot and shutdown, and the survey's scripts. No alias of the host's shell
reaches them: otto types each one so that the shell reads it with every alias
cleared, for that command alone (with the limits listed below). Your own
`run()` and `exec()` keep your aliases wherever the shell expands them. With
`alias rm='rm -i'` in the shell's startup files, `host.rm("f")` removes the
file. `host.exec("rm f")` asks its question and keeps the file under a
terminal ({ref}`what a command meets <terminal-what-a-command-meets>`), but
removes it on bash with `terminal=False`, where no alias is expanded
({ref}`the table in Moving from 0.20 <exec-moving-from-0-20>`).

Two other things change for otto's own commands:

- **When otto runs one of its commands with `run()`, it runs in a
  subshell.** A `cd`, `export`, `set` or variable that the command sets does
  not reach the next command. It can still read the shell's variables and
  functions. Put setup that must persist in your own `run()` or in a
  session-setup hook ({ref}`per-host-session-setup`).
- **otto types its own command as a longer line than the command.** The
  terminal holds one typed line in a buffer of fixed size, so a long command
  of otto's has less room left. The
  [line-length record](../architecture/subsystems/busybox-support.md#run-command-line-length)
  gives the figure.

**Commands you write in configuration.** A command that you write but otto
runs under a fixed contract is otto's own, because an alias would break
that contract. A power command (`power_control.on_cmd`, `off_cmd`,
`status_cmd`, {ref}`lab-power-control`) must drive the device, and a monitor
parser's command must print the text its parser reads. A command whose
effect is your own business is yours, and it runs as you would type it, with
your aliases. That covers a product's `install_cmd`, `uninstall_cmd` and
`check_cmd`, and your hooks.

**If you relied on an alias.** An alias that otto's commands, a power
command or a parser command used to pick up no longer applies
(`alias base64='busybox base64'`, say). Put an executable or a wrapper
script of that name on `PATH`, or spell the command out in full.

**Limits.** otto clears aliases, and only for the line it types. These still
reach otto's own commands, or still change them:

- **Shell functions still run.** A function named like a utility that otto
  runs (`rm`, `ls`, `base64`) runs in its place. A function named `eval` or
  `unalias` defeats the protection itself. `otto host <id> probe` names each
  such function it finds ({ref}`own-commands-survey`).
- **zsh suffix aliases** (`alias -s`) are not cleared. A zsh global alias
  (`alias -g`) on one of the words otto adds, `-a` or `:`, still expands.
- **A shell that the command starts is not covered.** That is sudo's
  `sh -c`, `su -c`, or a script's `#!` line. An alias that this shell's own
  startup files define applies inside it.
- **A shell with no `unalias`** runs otto's command anyway, with no refusal
  and no warning, and its aliases still apply. `otto host <id> probe` is how
  you find out: its aliases line reads `failed` there
  ({ref}`own-commands-survey`).
- **The shell's own aliases are cleared too.** mksh defines some of its
  builtins as aliases (`local`, `type`, `hash` and `integer` among them), and
  older ksh93 releases define `type` that way. otto's command loses them with
  every other alias, so a power or parser command of yours must spell them
  out: `typeset` for `local`, `whence -v` for `type`. On such a shell the
  probe's functions line reads `not checked`.
- **Caught signal handlers are reset** when otto runs one of its commands
  with `run()`. A handler that the shell set with `trap` goes back to the
  signal's default in the subshell, and an ignored signal stays ignored, except
  Ctrl-C (INT) on dash and BusyBox ash.
- **On dash and BusyBox ash, the subshell has an INT trap of otto's.** On a
  terminal, otto stops a command with Ctrl-C, and the trap makes the subshell
  wait until the command has ended, as bash, zsh and mksh do without one.
  `trap` in your command lists it. If your command needs an INT trap of its
  own, set it in a child process (`sh -c '...'`), not in the command itself,
  where it would replace otto's.
- **There, a command that gets a Ctrl-C reports 130**, whatever status it
  exits with, and nothing after it in the same command runs. This is what you
  see when an `expects` answer of yours sends the Ctrl-C.
- **A stop does not wait for everything a command starts.** A process your
  command puts in the background, or runs in a subshell of its own, can
  still be running for a moment after otto stops the command. On ksh93, so
  can the command itself. A command that catches Ctrl-C and keeps running
  holds the session until otto's recovery gives up.
- **A stop can end a session that has `set -e` on.** Stopping a command that
  otto runs with `run()` counts as a failure there.
- **otto's session lines are not covered.** These are the lines that open,
  recover and close a session and switch user with `su`, and the words otto
  puts around each command: the BEGIN and END `echo`, `case`, `set`, `unset`
  and the `stty` that restores the terminal. An alias named like one of
  these still reaches it.

`otto host <id> probe` checks, on the host's own shell, that no alias
reaches otto's commands ({ref}`own-commands-survey`).

### How otto's commands reach an `exec`

A user's `exec` with `terminal` unset runs under a terminal where the host
offers one ({ref}`terminal-switch`). otto's own commands take their mode in
one of two ways:

- On a host whose `exec` is `BaseHost.exec` (most built-in classes, and a
  subclass that does not override it), they run without a terminal wherever
  the same call with `terminal=False` would be
  {ref}`accepted <terminal-false-per-host>`. Anywhere else they run under a
  terminal, as a user's command does.
- On a host whose class overrides `exec`, or an instance whose `exec` was
  replaced, they are calls to that public `exec`, with `terminal` unset. So
  there they follow the public default: a terminal where the host offers one.

A power command is otto's own (above) and has no `terminal` choice, so it
runs on the controller the way otto's other commands do: on a direct ssh
controller of a stock class, without a terminal, as before.

An override of `exec` or `run` keeps them alias-free only if it names `_own`
and passes it on ({ref}`own-commands-in-an-override`).

(closing-a-session)=
## Closing a session and a given-up session

A session whose timed-out command could not be stopped is given up: it is
marked unusable, and its working directory and variables are lost. A given-up
session that is the host's default session is closed by the next operation
that uses that session; any other is closed when it or its host is closed.
On the local machine, which commands can leave a session given up is a
{ref}`known gap of run <command-contract-run-known-gaps>`.

Closing a local shell session sends TERM to its process group. Whatever is
still in the group 5 seconds later, the shell or a process that ignores TERM,
gets KILL; a group that is empty when the shell exits ends the close at once.
A process that left the group (`setsid`) is never signalled, and if the shell
had already exited before the close, nothing is signalled.

The local shell runs in a session of its own, with no controlling terminal, so
a Ctrl-C typed at otto's terminal does not reach the commands running in it.
Cancelling a `run` stops its command the way a timeout does, before the
cancellation reaches the caller: otto sends INT to the shell's own child
processes and checks that the shell answers again. A process those children
started is not signalled; it is stopped when the session or its host is
closed, which the CLI does as it exits.

(session-transport-hooks)=
## Implementing a session transport

A new way to reach a shell (a transport other than ssh, telnet or a local
process) is a {class}`~otto.host.session.ShellSession` subclass. The session
owns the framing, the handshake and recovery; the subclass implements the
transport's hooks, and the class cannot be constructed until each one marked
required is implemented:

| Hook | What it does |
|------|--------------|
| `open_transport()` | Required. Bring the transport up; the session calls it before its handshake. |
| `write_transport(data=...)` | Required. Write raw text; a `SecretStr` is revealed inside the transport call itself. |
| `read_transport_match(pattern=...)` or `read_transport_until(pattern=...)` | One of the two. Read until `pattern` matches. |
| `_take_unread()` | Required. Return what has arrived and no read has returned yet, and consume it. |
| `_arrived_unread()` | Optional. Return what has arrived and no read has returned yet, without consuming it. |
| `close()` | Required. Close the transport. |

`read_transport_until` returns the text read, the match included.
`read_transport_match` returns the same read as a `ReadMatch`: the text, where
the match starts in it, and the pattern's named groups that took part. A
command's read uses the match to tell which part of its pattern ended each read
(a line end, the end record, an expected prompt, an application's prompt).
Import it beside the session class:

```python
from otto.host import ReadMatch, ShellSession
```

A class implements one of the two hooks, and the other comes with it. A class
that defines both is read through `read_transport_until`. Implement
`read_transport_match` when your reader has the match in hand, and build its
value from the match your reader searched, over the text it had not returned
yet:

```python
matched = ReadMatch.from_match(match)  # match: the re.Match your reader found
```

A class that implements only `read_transport_until` works too. Whenever
`read_transport_until` is overridden or replaced (by a subclass, a mixin, or a
patch of the class or of one session), every read goes through it, and the
session works the match out from the text it returns. That is exact except in
two cases: two parts of the pattern that start at the same place and differ
only in what follows the match cannot be told apart; and a
`read_transport_until` that returns more than its match breaks its contract,
so an expected prompt followed by a line end in the same returned text is read
as a line. An override of `read_transport_until` must not call
`read_transport_match` unless the class implements it: the default
`read_transport_match` works the match out by calling `read_transport_until`,
so the two would call each other and the read would never end. A class that
implements neither cannot be constructed.

`_take_unread()` is called once a command's budget has run out, before
anything is written to interrupt it, so the timed-out result carries what the
command had printed ({ref}`what a timed-out output holds <timed-out-command-result>`).
It must:

- **never wait**: return only what has already arrived, `""` when nothing has;
- **consume**: a piece it returns is never returned again, by it or by
  `read_transport_until`;
- **include held state**: text the transport keeps between reads (data read
  past the last match, a buffered line, a partly decoded character once it is
  whole) is part of what it returns.

A wrong implementation shows up in the timed-out result and in the next
command: one that waits holds the timeout
past its budget; one that returns
nothing drops the command's last lines from the result; one that does not
consume hands the same text to the next read, where it is taken for that
command's output or makes it miss its BEGIN marker.

`_arrived_unread()` is optional. It is called before a line is typed to an
application shell (a `cmd()` line, or the quit line when its block is left)
on a frame that reports an application's end. An application that has
already ended has printed the frame's end record; when the record is in what
this hook returns, the line is not typed, since it would reach the shell
instead. It must never wait, and must consume nothing: the next read still
returns all of it, in order. What the transport has received but not yet
handed to a reader counts as arrived. Without it, the default returns `""`
and the line is typed as before.
