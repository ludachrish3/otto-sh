# Extending otto for new embedded targets

*How-to guide.*

Add support for an embedded target otto does not ship: its shell dialect, its
on-device filesystem and how binaries load onto it. For a connection or
file-transfer backend instead, see {doc}`extending-backends`.

Three seams matter, each registered from your own project the same way as
instructions and options classes:

- a **command frame** — the shell *dialect*: how a command is wrapped to send
  and how its echoed output is parsed back into `(output, retcode)`;
- an **embedded filesystem** — the on-device file API: where files live and
  what shell commands read, write, and stat them;
- a **binary loader** — how a binary is loaded into the device's runtime (see
  *Adding a binary loader* below).

The first two stories often pair (a new RTOS usually has both a new shell and a new
filesystem), but they are independent — you can add one without the other.
All three register from an `init` module listed in `.otto/settings.toml`, so the
registration runs before any lab data loads. For the lab-data fields that
select them (`command_frame`, `filesystem`, `loader`), see {doc}`../configuration/lab-config`; for the
host class that carries them, see {doc}`custom-host-classes`.

## Adding a shell dialect (a `CommandFrame`)

otto drives a remote shell by wrapping each command in unique sentinels — a
BEGIN marker, the command, a way to recover the exit code, and an END marker —
then parsing the echoed byte stream back into `(output, retcode)`. *How* that
wrapping and parsing happen is the shell's dialect, and it differs per target:
a POSIX **bash** shell bakes `$?` into the END marker, while the **Zephyr** RTOS
shell has no `$?` and no generic `echo`, so it appends a stock `retval` builtin
and parses output positionally.

A {class}`~otto.host.command_frame.CommandFrame` makes that dialect a
first-class, **stateless value object** that a session *holds* rather than *is*.
The per-session sentinels (unique per connection so two sessions can't
cross-talk) are passed to the frame as a
{class}`~otto.host.command_frame.SessionMarkers` value.

### The seven methods (and one optional)

Subclass `CommandFrame` and implement seven methods — a *render half* (command
→ bytes to write) and a *parse half* (bytes read → structured result).

| Method | Half | Responsibility |
|--------|------|----------------|
| `handshake(m, prefix="")` | render | Readiness-probe payload printing `m.ready`, with `prefix` (the statements every fresh shell is told first: `script_parsing()` (in the optional overrides below), then `quiet_history()`; empty for a dialect that overrides neither) placed in the same line, after anything that has to open it. It may be rendered with markers other than the session's own (a closing probe after a resend carries its own), so it must set nothing in the shell keyed by `m`. |
| `frame(cmd, m=m)` | render | Full payload that runs `cmd` bracketed by the sentinels. |
| `recover(m)` | render | Post-timeout re-sync payload echoing `m.recover`. Like `handshake`, it may be rendered with markers other than the session's own. |
| `end_pattern(m)` | parse | Regex marking the end of a command's output (the session compiles it once and uses it to detect completion and bound parsing). |
| `marks_begin(data, m=m)` | parse | `True` if `data` is the chunk carrying the BEGIN sentinel. |
| `parse_output(buffer, cmd=cmd, m=m)` | parse | Extract a finished command's output from the accumulated `buffer` (END has arrived). When the session measured its terminal as `onlcr`, `buffer` arrives already folded (each `\r\n` back to `\n`; see {ref}`command-output-contract`). |
| `extract_retcode(buffer, m=m)` | parse | Recover the exit code; return `-1` when none can be read. |
| `restore_interactive()` | render | *Optional.* Line that undoes what `handshake` did to a terminal for a human (`None` by default); the `login` bridge sends it after a session-setup hook, and an embedded host's `login` always sends it, as the last line before the person types. |
| `save_terminal(m)` / `restore_terminal(saved)` | render | *Optional.* On a console, whose line outlives the session: a handshake-prefix statement that prints the terminal's settings behind `m.saved` (empty by default), and the line that puts the printed record back (`restore_interactive()` by default), sent at the `login` hand-back and before the session closes. |

Set a unique `type_name` class attribute — the string lab data uses to select
the frame.

The two in-tree implementations are the reference to read side by side:
{class}`~otto.host.command_frame.BashFrame` (`"bash"`) and
{class}`~otto.host.command_frame.ZephyrFrame` (`"zephyr"`), both in
`otto.host.command_frame`. `BashFrame` brackets with `echo` and embeds `$?` in
the END marker; `ZephyrFrame` sends four CR-separated lines
(`BEGIN` / `cmd` / `retval` / `END`) and parses positionally.

### Optional overrides and class flags

Beyond the seven methods, `CommandFrame` has methods and class attributes with
working defaults. Override them only when your dialect differs
from the default:

| Member | Default | Override when |
|--------|---------|---------------|
| `quiet_history()` | `""`: nothing to suppress | Your shell keeps a persistent command history. Return a statement prefix that stops it recording. otto hands it to `handshake` as `prefix`, to place in the first line written into a fresh shell, and resends that line until it lands, so it must print nothing and be safe to repeat. |
| `script_parsing()` | `""`: nothing to change | Your shell reads a typed line differently from a script line (bash and zsh expand `!word` from history, an interactive zsh reads `#` as a word, on bash, zsh and mksh the line editor completes on TAB). Return one string of statements that turn those differences off, ending in `; ` so `quiet_history()`'s can follow. They must print nothing, be safe to repeat, and hold no quote character, because a terminal may cut the first line. otto places them in `prefix` ahead of `quiet_history()`'s. |
| `own_body(*, cmd)` | returns `cmd`: the command is placed as written | Your shell expands aliases. Return text that runs `cmd`, a command otto wrote ({ref}`otto-own-exec`), with no alias expanded, and that leaves the session's aliases as they were. `BashFrame`, and the ash frame derived from it, wraps the command in a subshell that clears the aliases before the command is read (the wrapper's text and its cost are on the [line-length record](../architecture/subsystems/busybox-support.md#run-command-line-length)). Whatever it returns, `frame` and `frame_exec` receive as their `cmd`, so it must be a complete command. |
| `work_shell(prefix=)` | `None`: no work shell | Your dialect is a POSIX shell on a console whose shell may outlive the session ({ref}`console-shell-outlives-session`); derive from `BashFrame` where you can, which offers one. Return the lines of the protocol below. |
| `compare_line(*, want, ready)` | `None`: no such command | Your dialect is a shell that can read a line and compare it. Return a command that prints `ready`, reads one line from the terminal exactly as it arrives, and then prints `same` if that line is `want` and `other` if it is not. If the read fails, print neither and end with an exit status other than 0. `otto host <id> probe` runs it to find out whether {ref}`faster commands through a hop <telnet-through-a-hop>` are possible; without it that is not measured. `BashFrame` has it |
| `parse_partial_output(buffer, m=m)` | The text after the last BEGIN marker and BEGIN's own line ending, with one final line ending removed; `""` before BEGIN has arrived | Your shell prints more between BEGIN and the command's output than BEGIN's own line (a prompt, an exit-code report), so `parse_output`'s parse needs a finished frame. It is a timed-out command's value: `buffer` is what was read up to the deadline, folded as for `parse_output`, with no END and nothing printed after the command. `ZephyrFrame` overrides it to skip the BEGIN rejection and its prompt (`shell_lines_after_begin`, `2`; the getting-started 2.7 frame sets `3`). Without an override such a frame's timed-out value carries those shell lines. |
| `command_over(m=m)`, with `tells_command_over = True` | `None`, and `False`: cannot tell, so on a line that serves one client otto closes after `release_quiet` seconds of silence ({ref}`how long the line must be silent <release-quiet>`) | You can tell from the reply that your shell has sent everything, its prompt included. otto then closes such a line at once after a `run()`, and does not take a pause of the device for the end. Return a new callable for each command. otto calls it with each new piece of the reply, raw: colour codes and line ends are still in it. It is asked only about a `run()` whose reply your frame alone bounds, not about one that ends at a prompt. It returns `True` when nothing more will come, `False` while part of the reply is missing, and `None` when the reply holds something you cannot account for. A wrong `True` closes the line while the device still sends, so read the prompt from the reply and do not write its text into the frame. `ZephyrFrame` compares what follows END with what followed BEGIN in the same reply. A subclass that overrides `frame`, `frame_exec`, `own_body`, `quoted_body`, `identity_guard`, `typed` or `end_pattern` under an inherited `True` cannot tell, until it sets `tells_command_over = True` itself. The getting-started 2.7 frame does so, and gives the form of its exit code line in `retcode_line`. |
| `recover_pattern(m)` | The bare `m.recover` token | Your shell can echo the token without running the probe (an echoing REPL). Return a pattern only a real execution can produce, as `BashFrame` does with the exit code. |
| `streams_output_live` | `False`: the session buffers to the END sentinel and logs `parse_output(buffer)` | Your stream between the markers can be logged line by line as it arrives, after the three seams below shape it. The invariant to keep: the lines streamed live must equal the lines of what `parse_output` returns, since otto logs each line as it completes and never reads the value to correct them. A frame that streams and also trims or rewrites in `parse_output` other than through `clean_output` logs lines that are not in its `output`. `ZephyrFrame` streams with its tail held back. |
| `live_skip_lines` | `0` | Your shell prints lines between BEGIN's line and the output (`ZephyrFrame`: `shell_lines_after_begin - 1`, the prompt; the 2.7 frame's code line and prompt). Those lines are never logged. |
| `live_hold_lines` | `0` | Your shell sends lines after the output and before END (a prompt, an exit-code line). The session holds this many of the newest lines until END, then logs the lines of `parse_output`'s value it has not logged and drops what it held; at a timeout it logs the complete lines of the timed-out value (`parse_partial_output`) it has not logged. A held line a credential answer was cut from is logged as cut, never from the value. Count the line an output with no final newline ends on, glued to what follows it: `ZephyrFrame` holds `3` (prompt, `retval`'s line, prompt), set from the count its `parse_output` cuts; the 2.7 frame `2` (`retCode = <n>`, prompt). Only the session's log reads it, never a parse: your `parse_output` finds its own tail, so a wrong count changes what is logged when, never an `output`. The hold is not how streaming is turned off: a `ZephyrFrame` subclass that keeps its parent's `parse_output` and streams with a hold below `3` is refused when the class is defined; to log the output once, at END, set `streams_output_live = False`. |
| `clean_output(text)` | returns `text` | Your `parse_output` removes bytes the shell adds inside the output (`ZephyrFrame`: level colouring and each `\r\n`'s `\r`). Make `parse_output` remove them through this method too: the session applies it to each line it logs, so the two cannot drift. |
| `output_of(body, line_ending=...)` | `clean_output(body)` with exactly one trailing `line_ending` removed ({ref}`command-output-contract`). The `line_ending` is given as the terminal showed it, and is cleaned the same way as the body before one is removed | Rarely: override `clean_output` instead. Call it from your `parse_output` on the body you cut out, as the built-in frames do. An application shell's `cmd()` makes its `output` through it too, so on your frame `cmd()` and `run()` give the same `output` for the same text. A `parse_output` that does not call it keeps working, and `cmd()` still uses it. |
| `launch_line(*, launch, args, env)` | `launch` and the arguments joined with spaces; a non-empty `env`, or an argument that would need quoting, is refused with {class}`~otto.host.errors.UnsupportedOptionError` naming the frame | Your shell can quote: return the line that starts an application shell's application, its `env`, then `launch` as written, then its `args`, each quoted for your shell. `BashFrame` (and the ash frame) writes `NAME=<quoted value>` words, then `launch`, then each argument through `shlex.quote`. Before it is called, otto has already refused an `env` name that is not a shell variable name, a line break in a value or an argument, a value or an argument that is not a string, and `args` given as one string, so your override need not check them. |
| `single_client_console` | `False` | Your console serves one client at a time (a serial line, a single-session debug port). A failed readiness handshake is then reported as a held slot rather than an unresponsive device. Waiting for the line to go quiet before closing it is the host's setting, not this one: `telnet_options.single_client_console` ({ref}`single-client-console`). |
| `types_begin_first` | `False`: the whole `frame()` payload is typed at once | Your console takes its input through a small receive buffer (a UART shell), so what arrives while the shell answers the BEGIN line can be lost. otto then types the payload's first line, waits until `marks_begin` finds its answer, and types the rest. This adds one round trip per command. If the command and your closing lines together exceed the buffer, set the term's `write_chunk_size` and `write_chunk_delay` as well. Your shell must answer the BEGIN line before it is given more. A payload whose first line does not hold the BEGIN marker is typed whole. So is every payload of a class that overrides `marks_begin` under an inherited `True`, until it sets `True` itself. `ZephyrSerialFrame` sets it. |
| `reads_frame_before_running` | `False`: an AppShell launch types the bare launch line and waits for the app's prompt alone, so a failed launch is reported as a timeout | Your shell reads the whole `frame()` payload before the command starts, the END record is printed by the shell after the command ends (never typed input), and `frame()` leaves the command's stdin as the session's input. Your `extract_retcode` also reads a status from a buffer that holds only the END record, with no BEGIN: on a session whose launch was bracketed, an AppShell `cmd()` reads the app's exit that way, on the one read that holds the END record. Then set `True`: an AppShell launch runs inside the frame, and a launch that ends before its prompt raises {class}`~otto.host.app_shell.AppShellLaunchError` at once. `BashFrame` sets it; `ZephyrFrame`, whose frame is several separately typed lines, does not. A wrong `True` types the frame's tail into the launched app. A class that overrides `frame()` under an inherited `True` launches with the bare line until it sets `True` itself. |
| `measures_terminal_mapping` | `False`: the session is `unmeasured` and nothing changes | Your shell runs on a terminal and you want its line-ending translation undone exactly ({ref}`command-output-contract`). `True` means `handshake` must print the calibration line (`otto.host.terminal_mapping.CALIBRATION_COMMAND`) immediately before READY, and READY must end its line. A `BashFrame` subclass inherits `True`, so one that overrides `handshake` without the calibration line logs an `unknown` WARNING on every session and gets no fold. A `handshake()` override must keep, as `BashFrame` does: <br>- the `prefix` argument, placed in its line, so the script-line statements and history suppression ride the first line (a `handshake()` that drops `prefix` loses both); <br>- printing nothing but READY and the calibration line, and being safe to repeat, since otto resends the line until it lands; <br>- the calibration line, in a line built with {func}`otto.host.command_frame.whole_line_echo`, so a line the shell ran only the tail of never prints READY; <br>- `otto.host.terminal_mapping.establish_exec_state(replace=True)`, which saves the shell's terminal record ({ref}`the exec frame's variables <exec-frame-shell-state>`): without it every pooled `exec` reports its record lost, logs a WARNING, and the pool closes its session after each call. |
| `ready_rest` | `""`: nothing follows READY | Your shell answers the `handshake` probe with more than the marker (`ZephyrFrame`: `: command not found`; the 2.7 frame's `retCode` line after it as well). A regular expression for the rest of the answer, up to its last line ending. Match only what the shell always prints, and not its prompt: otto waits for all of it. Without it an interactive login with a `session_setup` hook shows the user that rest. Not read where `measures_terminal_mapping` is `True`. |
| `exact_output` | `None`: `parse_output` returns the command's exact output, with one trailing newline removed ({ref}`command-output-contract`) | Your device makes the exact output impossible to recover (it trims every answer, say). An `unknown(...)` terminal mapping is not a limitation to declare: it is undefined behaviour, which the session reports with a WARNING. Set it to a {class}`~otto.host.limitation.Limitation` with `kind="device"`, the `reason`, and `measured_on` naming what you measured it on. Declare it on the frame's own class body: registration refuses a subclass that would inherit its parent's `Limitation` unseen. |

(frame-work-shell)=

### A work shell of its own (optional)

On a console whose shell outlives the session, otto runs the session in a
child shell it starts there and leaves at close, so the console's own shell
keeps its settings ({ref}`console-shell-outlives-session` says when, and
what a user sees). A frame offers that by returning a
{class}`~otto.host.command_frame.WorkShellLines` from `work_shell(prefix=)`;
`None`, the default, runs the session in the shell it finds. *prefix* is the
history suppression the new shell needs (`quiet_history()`'s, or empty where
history is kept), and nothing else.

The record has five fields. otto types these lines in this order:

1. The first handshake, in the console's own shell. Its prefix carries the
   terminal save (`save_terminal()`), but neither the history suppression
   nor the script-parsing statements (`script_parsing()`). It measures and
   saves the terminal and changes no shell setting.
2. **`start`**: one raw line ending in its one newline, typed once after
   READY and never resent, with no reply awaited. It starts a shell of the
   same kind unless the shell reading it already owns the mark or is
   restricted (an `r` in its `$-`: a child of a restricted shell can run
   unrestricted), and hands the child a start mark only the child sees
   (`BashFrame` passes `__otto_child=1` as an assignment before the
   command, and starts nothing under `case $- in *r*)`).
3. The entry proof, which carries **`proof`** and **`readback`**. otto
   places `proof`, statements ending in `; `, on an anchored probe line (the
   one a login-proxy hop is proved with), and expands `readback` on that
   line's echo. `proof` turns the start mark into ownership and runs
   *prefix* only where the mark is owned. `readback` expands to `1` only
   there, and to nothing elsewhere. otto resends the line until one lands,
   so both must be safe to repeat. A readback other than `1`, or no answer,
   refuses the open: otto never runs the session in the shell it found.
   otto also reads the answering shell's `$-` on that echo itself, and
   refuses a restricted shell with its own reason, so your lines need
   nothing for that check; but only your `start` can keep a restricted
   shell from starting an unrestricted child, which would then answer.
4. The ordinary handshake, in the work shell, with the whole `prefix`.
5. At close, the terminal's restore, then **`exit`**. otto types `exit` as
   a command through the current frame's `frame()`, with no reply awaited,
   and only while the session's current frame still offers a work shell (a
   hook may have entered another dialect). It leaves the shell only where
   the shell owns the mark, and does nothing elsewhere (a shell that
   `switch_user` started above the work shell, say).

**`lead`**, spaces, goes before each line that can run in the console's own
shell: the first handshake, the start line, the proof, and each close line
({func}`~otto.host.command_frame.led`). The commands of the session, framed
by `run` or `exec` in the work shell, get no lead. `BashFrame`'s one space
keeps a led line out of a history that ignores lines starting with one.

Ownership must be a mark no child inherits. A variable is not one: an
exported variable, or any variable under `set -a`, reaches every child, so a
shell started inside the work shell would pass for it. `BashFrame` uses an
alias, `__otto_as_w`, as its identity mark does: no shell exports an alias.
The work-shell lines define and query that alias themselves, not through
`identity_mark_statement()` or `identity_guard()`, so a subclass that marks
its switched shells another way keeps a working work shell. Its name is
fixed, so a session finds a work shell an earlier one left behind, types
the start line and the proof into it again, and reuses it.

Every field keeps {func}`~otto.host.command_frame.whole_line_echo`'s cut
rules: a console can deliver a line in pieces, so a shell may run only a
tail of one, and no tail may leave it waiting for more input. So no field
holds a quote. The start line and the proof's line both reach a shell whose
reading of a typed line otto has not changed, so they hold no `!` or TAB,
and no `#` that starts a word (the script-parsing statements come on the
ordinary handshake after them). Each line otto types, its lead included, is
at most 1022 bytes ({data}`~otto.host.userland.ASH_ECHOING_LINE_MAX`), the
longest line BusyBox ash takes from a terminal that still echoes.
`WorkShellLines` refuses the fields it can check, naming the field.
{func}`~otto.host.command_frame.register_command_frame` builds the frame,
asks its `work_shell` with no prefix and with the frame's own history
suppression, and refuses one that raises or returns anything but a
`WorkShellLines` or `None`.

### An exec frame of its own (optional)

By default an `exec` that reaches a shell session is framed exactly as a `run`
is ({meth}`~otto.host.command_frame.CommandFrame.frame_exec` returns `frame`),
so it shares the session's shell state: what Zephyr's frames do. A dialect
that can run one command in isolation overrides `frame_exec(cmd, m=m,
stdin_eof=..., restore=...)`, as `BashFrame` does with a subshell, and that
override is a promise: nothing the command changes (working directory,
variables, options, an `exit`, the terminal's settings) reaches the next
command, and its stdin is at end of file when `stdin_eof` is true. `restore`
names which terminal record to put back: `BASELINE`, the one the session's
handshake recorded (`BashFrame`'s handshake keeps it in `__otto_base`), or
`START`, the terminal as this `exec` found it. `START` is what a console's
default session passes: the command runs on the shell `run` uses, so
`BashFrame` first saves the terminal as it found it and puts that back at
the end ({ref}`exec-frame-shell-state`); a frame of your own decides from
`restore` too, so the line budget measures what it types.
{attr}`~otto.host.command_frame.CommandFrame.isolates_exec` is derived from the
override alone, so an override that only delegates to `frame` claims an
isolation the frame does not give: override it to isolate, or not at all.

A frame that overrides it also supplies what the session needs around it:

| Member | Responsibility |
|--------|----------------|
| `extract_exec_retcode(buffer, m=m)` | The status of what `frame_exec` ran (`extract_retcode` by default). |
| `restore_line(restore, m)` / `restored_pattern(m)` | The line the session writes once after recovering from an interrupted `exec` (a timeout, a refused password), whose own end may not have run, and the pattern proving it ran. Both `None` by default; a session that would need them and finds `None` marks itself unusable. |
| `exec_baseline_present(buffer, m=m)` | Whether the terminal record the `exec` restores was there when it ended (`True` by default). |

Registration refuses a frame that overrides `frame_exec` but keeps the default
`restore_line` or `restored_pattern`, and a subclass that re-spells `frame` or
`end_pattern` below the class whose `frame_exec` it inherits: the inherited
exec frame would print a record the new parser cannot read. Override
`frame_exec` too, or derive from a frame that does not isolate.

Registration also refuses a `reads_frame_before_running` that is not a
`bool`. A `True` counts only for the class that states it and the classes
below it that keep its `frame()`. If your class re-spells `frame()` (a
subclass of `BashFrame` that overrides `frame`, or a mixin listed before
`BashFrame`), an inherited `True` does not apply to it: its AppShell launches
type the bare line, as with `False`. To bracket launches, set
`reads_frame_before_running = True` on your class, and only if your shell
still reads the whole frame before it runs the command.

A `BashFrame` subclass whose `frame` or `frame_exec` writes `(` right before
`{cmd}` makes `((` with the wrapper that `own_body` puts around otto's own
commands, and bash, ksh and zsh read `((` as arithmetic. Put `{ ` or `; `
there, as otto's frames do.

The getting-started example's `PyReplFrame`
(`docs/examples/getting-started/libs/gs_example/pyrepl_frame.py`) overrides
`recover_pattern` and sets `streams_output_live`.

### Registering and selecting it

Register the frame from an `init` module, then select it by `type_name` in lab
data:

```python
# myproject/otto_frames.py
import re
from otto.host.command_frame import CommandFrame, SessionMarkers, register_command_frame


class MyShellFrame(CommandFrame):
    type_name = "myshell"

    def handshake(self, m: SessionMarkers, *, prefix: str = "") -> str:
        return f"{prefix}{m.ready}\n"

    def frame(self, cmd: str, *, m: SessionMarkers) -> str:
        # The braces and the newline before "}" keep a command ending in "&"
        # or a "#" comment from swallowing the END echo. An empty group is a
        # syntax error, so an empty command becomes ":".
        body = cmd if cmd.strip() else ":"
        return f"echo {m.begin}; {{ {body}\n}}; echo {m.end_prefix}$?__\n"

    def recover(self, m: SessionMarkers) -> str:
        return f"echo {m.recover}\n"

    def end_pattern(self, m: SessionMarkers) -> re.Pattern[str]:
        return re.compile(re.escape(m.end_prefix) + r"(\d+)__")

    def marks_begin(self, data: str, *, m: SessionMarkers) -> bool:
        return data.rstrip("\r\n").endswith(m.begin)

    # slice between the BEGIN marker and end_pattern
    def parse_output(self, buffer: str, *, cmd: str, m: SessionMarkers) -> str: ...

    def extract_retcode(self, buffer: str, *, m: SessionMarkers) -> int:
        match = self.end_pattern(m).search(buffer)
        return int(match.group(1)) if match and match.groups() else -1


register_command_frame("myshell", MyShellFrame)
```

```json
{
  "name": "mote", "labs": ["embedded"],
  "hosts": [{ "ip": "192.0.2.7", "os_type": "embedded", "command_frame": "myshell" }]
}
```

### Proving the frame reports exact output

{func}`otto.testing.assert_command_frame_conforms` runs your frame against
every case of {data}`otto.testing.EXACT_OUTPUT_CASES` and raises one
`AssertionError` listing every case it gets wrong:

```python
from otto.testing import assert_command_frame_conforms


def myshell_transcript(case, m):
    # What the device sends back for case.command: BEGIN, the output, END.
    return f"{m.begin}\n{case.text}{m.end_prefix}{case.retcode}__\n"


def test_myshell_frame_conforms():
    assert_command_frame_conforms(MyShellFrame, transcript=myshell_transcript)
```

- **`transcript(case, m)`** builds the buffer your device sends back for one
  case: the bytes the program writes (`case.text`) inside your frame's markers
  (`m`, a {class}`~otto.host.command_frame.SessionMarkers`), as the session
  hands it to `parse_output` after any terminal translation is undone. Write
  it from a real reply your device gave, so the kit checks the frame against
  the device rather than against itself. The kit expects `extract_retcode` to
  return `case.retcode` and `parse_output` to return `case.value`.
- **`holds_instead(case)`** is required exactly when the frame declares an
  `exact_output` {class}`~otto.host.limitation.Limitation`, and refused
  otherwise. It returns what `parse_output` holds for the case instead of
  `case.value` (for a frame that trims, `case.value.strip()`). At least one
  case must differ from its `value`: a limitation that no case shows is
  refused.

Each failure line starts with the case's id, so the report names the command
that broke.

For a target that should carry the frame as its default (the way `ZephyrHost`
defaults to `ZephyrFrame`), ship a host subclass instead — see
{doc}`custom-host-classes`. That subclass inherits `EmbeddedHost`'s refusals
of `sudo=` and `user=`, whose measurements are Zephyr's: redeclare them with
your own device's, as that page shows.

### Bringing a new shell up

When a new shell doesn't quite cooperate — different unknown-command wording,
different `retval`-equivalent output, different ANSI noise — the loop is **not**
"read the source," it's "watch the bytes":

1. Raise the `otto.host` logger to DEBUG (standard Python logging — no env var,
   no custom dial). From the CLI verbose flag, from
   `logging.getLogger("otto.host").setLevel(logging.DEBUG)`, or from a plain
   pytest run with `log_level = "DEBUG"`. Under `otto test`, run
   `otto --log-level DEBUG test ...`: the lines show on otto's console and in
   `verbose.log`.
2. Run a single command against the target (`await host.run("...")`).
3. Read the log. The session logs the framed write and the marker matching, so
   you see the exact bytes that came back and the buffer each parse method was
   handed — without writing any per-frame logging.
4. If a method's slice is wrong, the logged buffer shows exactly what it had to
   chew on. Fix that one method; the other six are unaffected.

Things you should **not** do:

- **Don't write a read loop, expect handler, or recovery code.** The session
  owns the engine; the frame only supplies dialect. A correct frame inherits
  all of it.
- **Don't add per-frame logging or an env-var verbosity dial.** The session
  already logs at the call site of every framing method; DEBUG is the contract.
- **Don't modify the target's firmware.** otto meets the target as-is. Any
  sentinel behavior the framing relies on must come from what the shell
  *already* does (e.g. Zephyr's unknown-command echo, or a builtin like
  `retval`). If the target can't frame a command, the right answer is a clear
  capability error — not a custom command added to the firmware.

## Adding a filesystem (an `EmbeddedFileSystem`)

An embedded host's on-device filesystem is a typed object on the host —
{class}`~otto.host.embedded_filesystem.EmbeddedFileSystem`. It is the source of
truth for:

- the **mount path** (`/RAM:`, `/lfs`, …) — used as the default destination
  directory and the target of `fs statvfs` in the disk metric;
- the optional **`mount_cmd`** that must run once before the first transfer
  (for filesystems Zephyr can't auto-mount via `zephyr,fstab`). Before running
  it, the transfer checks whether the filesystem is already mounted, with
  `mount_probe_command` (`fs ls /`) read by `lists_mount`. A device logs no error
  for that listing, even when nothing is mounted yet;
- the **command-formation hooks** (`read_command`, `write_command`,
  `rm_command`, `trunc_command`, `ls_command`, `statvfs_command`) that
  {class}`~otto.host.transfer.EmbeddedFileTransfer` and the embedded
  monitor's disk parser drive when they talk to the device.

A console `put` writes the file with `write_command` and then truncates it to
the written length with `trunc_command`, so a longer previous file leaves no
stale tail. It does **not** remove the destination first: on a new file that
`rm` fails, and a Zephyr device logs the failure to the console about a second
later, where a close can land on it and kill the device's telnet backend.

If a write reports no space (`-ENOSPC`, errno 28) or the truncate fails for any
reason, the put removes the destination and writes the whole file once more
with no truncate. That also frees the old file's space on a nearly full
copy-on-write filesystem. A shell with no truncate should return `None` from
`trunc_command`: its puts then take that remove-then-write pass from the start.
If it returns the stock `fs trunc` instead, every put costs one failing
command and a double write, and on Zephyr each failing command logs an error to
the console.

Return `None` only when the shell really has no truncate. A filesystem that
returns `None` still starts each put with a remove, and on a new file that
remove fails; on a Zephyr-like device the failure is logged to the console.

A put cancelled over an existing file can leave the new bytes followed by the
old file's tail. Put the file again, or remove it.

The three built-ins — `NoFileSystem` (`none`), `FatRamFileSystem` (`fat-ram`),
`LittleFsFileSystem` (`littlefs`) — assume the stock Zephyr `fs` shell. The
transfer code and disk parser never hardcode the literal `fs …` strings, so a
subclass that overrides one hook composes cleanly with the inherited defaults.

### Shallow path — new mount, same shell syntax

The common case: a custom build with a filesystem otto doesn't ship a class for
(a non-default FAT mount, NFFS, …) but the same Zephyr `fs` shell. Subclass,
set the class constants, register:

```python
# myproject/otto_filesystems.py
from otto.host.embedded_filesystem import EmbeddedFileSystem, register_filesystem


class NffsFileSystem(EmbeddedFileSystem):
    """NewtNFFS on simulated flash, mounted at /nffs."""

    type_name = "nffs"
    mount = "/nffs"
    # NFFS auto-mounts via zephyr,fstab — no mount_cmd needed.


register_filesystem("nffs", NffsFileSystem)
```

```json
{
  "name": "mote_nffs", "labs": ["embedded"],
  "hosts": [{ "ip": "192.0.2.7", "os_type": "embedded", "filesystem": "nffs" }]
}
```

That's the whole change. The host factory resolves `"nffs"` through the
registry to an `NffsFileSystem` on `host.filesystem`; transfers go through
`fs read`/`fs write` at the new mount, and the disk metric reports
`fs statvfs /nffs`.

### Deep path — different on-device command syntax

When the device-side tool is not the stock `fs` shell (a vendor build using
`myfs read` instead of `fs read`), override only the hooks that differ:

```python
class MyFsFileSystem(EmbeddedFileSystem):
    type_name = "myfs"
    mount = "/data"

    def read_command(self, path):
        return f"myfs read {path}"

    def write_command(self, path, *, offset, hexbytes):
        return f"myfs write {path} {offset} {hexbytes}"

    def rm_command(self, path):
        return f"myfs rm {path}"

    def trunc_command(self, path, *, length):
        return None  # this shell has no truncate: a put removes first instead

    # ls_command, statvfs_command inherit the stock `fs <verb> ...`
    # defaults — override only if the vendor shell differs.


register_filesystem("myfs", MyFsFileSystem)
```

`supports_transfer` and `supports_disk_metric` derive from `mount`
(`supports_disk_metric` defaults to `supports_transfer`); override either if
your filesystem can transfer but lacks `statvfs`, or vice versa.

### Validation

The host factory rejects an unknown `filesystem` before the host is
constructed, listing every registered type so a typo (`"fatram"` vs
`"fat-ram"`) is diagnosable from the message alone. A host whose `filesystem`
resolves to `NoFileSystem` short-circuits transfers with a clear, FS-aware
error before sending any shell command — no hang, no garbled response — and the
disk parser yields nothing for it. Both behaviors are static, declared in lab
data, not runtime-detected.

## Adding a binary loader (a `BinaryLoader`)

Loading a binary into a device's executable runtime (Zephyr's LLEXT
`llext load_hex` is the built-in example, registered as `llext-hex`) is not a
file transfer: there is no destination file, the binary goes straight into the
target's loader. A {class}`~otto.host.binary_loader.BinaryLoader` is a small
stateless ABC that only formats the device's commands and reads their output;
the host runs them. Subclass it, set the lab-data string as `type_name`, and
implement its abstract methods: `load_command`, `check_loaded`,
`unload_command`, `is_fully_unloaded`, `list_command`, `is_loaded` and
`call_command`. `reports_not_loaded` and `max_unload_rounds` are optional.

Register it from an `init` module with
{func}`~otto.host.binary_loader.register_binary_loader`, passing the same
string as `type_name`. A mismatch with the class's `type_name` raises, as does
a duplicate name unless you pass `overwrite=True`.

A host selects its loader with the `loader` field, a string in lab data (or a
`BinaryLoader` instance in code). The host resolves the string through the
registry when it is constructed. A host with no `loader` fails loud, naming the
missing field, when `load()` or `unload()` is called.

```json
{ "name": "mote", "labs": ["embedded"],
  "hosts": [{ "ip": "192.0.2.7", "os_type": "zephyr", "loader": "my-loader" }] }
```

## See also

- {doc}`../cli/host/embedded` — the embedded-host CLI page (selecting frames/filesystems)
- {doc}`custom-host-classes` — registering a custom host class that bundles these
- {doc}`../configuration/lab-config` — the `command_frame` / `filesystem` / `loader` lab-data fields
