(userland-capabilities)=

# Userland capabilities

*Reference.*

How otto finds out a host's userland, such as its elevation mechanism, its
`timeout` form and whether it has `base64`, and how to pin the answers. To
probe and pin a lab's hosts step by step, see
{doc}`../../../configuration/lab/probing-hosts`.

otto adapts to the device's userland rather than assuming a GNU one: which
elevation mechanism exists, which `timeout` calling convention the applet
speaks, whether `base64` is there at all. Those answers are settled by a probe
round the first time a fresh host object needs one — cheap on a server, slow on
a BusyBox device — and they can be *pinned* in that host's `userland_options`
so the round never happens again.

`probe` is how you get the pin, and how you check one:

```text
otto host <id> probe
```

It measures every capability, including the ones the host already declares,
and prints a table, then the same call's {doc}`protocol survey <protocols>`,
then one pin to paste. Ordinary commands trust what is declared and never
ask the device about it; only `probe` measures a declared value.

## The table

The table has one row per capability: the value the device gave, where that
value came from, what the host's entry declares for it, and whether the
declared value holds. This host declares `elevation: su`, `checksum: absent`
and a `base64_flag` of `--weird`:

```text
                             userland
╭─────────────────┬───────────┬────────┬──────────┬──────────────╮
│ capability      │ value     │ source │ declared │ verdict      │
├─────────────────┼───────────┼────────┼──────────┼──────────────┤
│ applet_base64   │ absent    │ probed │ —        │ —            │
│ applet_nc       │ absent    │ probed │ —        │ —            │
│ applet_poweroff │ absent    │ probed │ —        │ —            │
│ applet_scp      │ present   │ probed │ —        │ —            │
│ applet_shutdown │ absent    │ probed │ —        │ —            │
│ applet_uudecode │ absent    │ probed │ —        │ —            │
│ applet_uuencode │ absent    │ probed │ —        │ —            │
│ base64_flag     │ absent    │ probed │ --weird  │ unchecked    │
│ checksum        │ md5sum    │ probed │ absent   │ contradicted │
│ command_frame   │ bash      │ probed │ —        │ —            │
│ elevation       │ sudo      │ probed │ su       │ verified     │
│ stat_size       │ stat      │ probed │ —        │ —            │
│ sudo_form       │ shell     │ probed │ —        │ —            │
│ timeout_style   │ coreutils │ probed │ —        │ —            │
╰─────────────────┴───────────┴────────┴──────────┴──────────────╯
```

`source` is `probed` when the device answered, so the value is worth pinning,
and `assumed` when otto could not ask, so the value is only what otto did
before it asked anything. `declared` is what this host's entry in its lab
file or template pins, or `—` when it pins nothing.

(probe-verdicts)=

### Verdicts

Every key the host declares in `userland_options`, and its `command_frame`
and `sudo_form`, is judged on its own by trying the declared value itself:

`verified`
: The declared value works on this host. It may differ from the value
  column: above, `su` works although otto would choose `sudo`, and the pin
  keeps `su`.

`contradicted`
: The measurement shows the declared value cannot work: the declared tool or
  form is refused or missing, or the entry declares a tool `absent` that the
  host has, as `checksum` above does.

`unchecked`
: No definite answer came: a question timed out, the session was lost, or no
  question otto asks measures the declared value. The declared value stays as
  written.

A row with no declaration reads `—`. Under the table, one line gives the
reason for each declared value that is not `verified`:

```text
base64_flag "--weird": unchecked: no question the probe asks measures '--weird'; it tells apart ['-d', '--decode', 'absent'].
checksum "absent": contradicted: `md5sum < /dev/null` exited 0.
```

Each contradiction is also logged as one warning, before the report:

```text
WARN     host dut1: checksum is declared "absent" but measured "md5sum"
```

(probe-exit-code)=

### Why probe exits with code 3

`probe` exits with code 3 (`Status.Unstable`) when any declared value is contradicted,
in the userland table or in the {ref}`protocol survey <protocol-survey>`.
The whole report still prints, and its last line says how many:

```text
1 declared value cannot work on this host (each is warned above), so probe exits 3.
```

To fix the lab file, paste {ref}`the pin <probe-pin>`: it carries the
measured value in place of each contradicted one. If no declaration is contradicted but the host’s own session
failed to open, the probe exits 2 and names the host and cause. For example,
a connection timeout can leave a declaration unchecked. If another term
logged in, the error suggests which term to set. Otherwise the probe exits 0. A partial table, an unchecked value
and a host with no userland resolver are all answers, not failures. A loop over a lab's hosts can stop on exit 3 and
leave the rest alone.

(probe-pin)=

## The pin

The report ends with one pin for the whole host: JSON members, in the keys a
host entry carries, joined by commas, to paste into the entry as they stand.
For the host above:

```json
"command_frame": "bash",
"userland_options": {
  "applet_base64": "absent",
  "applet_nc": "absent",
  "applet_poweroff": "absent",
  "applet_scp": "present",
  "applet_shutdown": "absent",
  "applet_uudecode": "absent",
  "applet_uuencode": "absent",
  "base64_flag": "--weird",
  "checksum": "md5sum",
  "elevation": "su",
  "stat_size": "stat",
  "sudo_form": "shell",
  "timeout_style": "coreutils"
}
```

The members come in this order: `command_frame`, `userland_options`, then the
survey's members (`valid_terms`, `valid_transfers` and the `*_options` or
`snmp` fragments, see {ref}`the survey's pin <protocol-survey-pin>`). Paste
them into the host's entry and the next connection issues no probe at all.
See {doc}`../../../configuration/host-options` for where the table lives and
how it layers.

What the pin writes for each value:

- **Measured, not declared:** the measured value, when it is `probed`.
- **Declared and verified, or declared and unchecked:** the declared value,
  as written. Pasting never swaps a working choice for otto's own preference,
  and never removes a value nothing showed to be wrong.
- **Declared and contradicted:** the measured value in its place
  (`"checksum": "md5sum"` above). When nothing was measured in its place, the
  key is left out, and a line under the pin says so and why. The entry's own
  `command_frame` stays when the pin has none, so that line also tells you to
  remove it by hand.
- **Assumed:** left out. Inside a JSON payload a guess is indistinguishable
  from a measurement, so the table is the only place an assumed value shows.
  A host that could answer nothing prints no userland members and says why.
  Don't pin an assumed value by hand: ordinary commands never ask about a
  pinned value again, so a guess would stick.

Pasting a table replaces the entry's own table whole. The pin never prints
a secret or a key that is withheld from lab output (`*_options.extra`,
`ftp_options.ssl`, `sftp_options.env`, `snmp.community`). When the entry
writes one in a table the pin carries, a note under the pin names the key
(never its value), so you keep it when you paste:

```text
ssh_options: the entry's "extra" is not printed; keep it when you paste
```

The shell is the one answer pinned outside the table. `command_frame` is the
host's own key ({doc}`../../../configuration/lab/host-fields`): it is also
what frames the host's sessions, and ordinary commands never ask about it
when it is declared. A measured shell does not change how sessions are
framed: sessions on a host that declares no `command_frame` are framed as
bash until you paste the pin. `probe` frames its own session by the declared
`command_frame` too, so when a host declares one and nothing answered, the
report says the frame may be the cause and to check it first. On an
`os_type: unix` host whose measured shell is not bash, the probe also prints
a note that the built-in `busybox` profile exists
({doc}`../../../configuration/os-profiles`); the note is prose, never part
of the pin.

`LocalHost`, `DockerContainerHost`, and `EmbeddedHost` build no capability
resolver at all, so `probe` on those says so plainly and pins no userland
value. A host class that has a resolver but no way to measure without its
pins (it overrides `_userland()` but not `measuring()`) is named as such:
none of its declared values is checked or pinned. Either way the protocol
survey still runs, and its contradictions alone decide exit 3.

(userland-when-otto-asks)=

## When otto asks again

The answers are cached in memory for the host object's lifetime, which is
normally one otto command, and nothing persists between commands, so the next
command that needs one asks the device again. Capabilities that got no answer
may be asked again after a cooldown. A question that timed out, never ran or
lost its session got no answer: the capability stays `assumed` and is asked
again after the cooldown, never taken as a "no". `sudo_form` is measured
separately, once per login ({ref}`below <sudo-form>`).

`probe` asks one round and never asks it again, cooldown or not, so every
verdict, the table and the pin read the same answers: a capability it could
not ask stays `unchecked` (or `assumed`) for that run.

Ordinary commands never measure a declared value; only `probe` does. Pinning stops
the userland probes for the values you pin, and only those: it does not turn off
other discovery, such as `$HOME` discovery for staging or terminal calibration
when a session opens. Ordinary commands never repeat the protocol survey; only
`probe` runs it.

(sudo-form)=

## How `exec(sudo=True)` elevates: `sudo_form`

An `exec(sudo=True)` that otto types into a shell session on a host that
elevates with sudo uses one of two forms. `sudo_form` in the host's
`userland_options` picks one:

`shell` (the default)
: One sudo call runs the whole command string in the login's shell:
  `SUDO_PROMPT='<prompt>' sudo -S "${SHELL:-/bin/sh}" -c '<cmd>'`. Every part
  of a compound command (`a; b`, a pipe, a redirect) runs as root, in the same
  shell language as the session (bash syntax on a bash login). The host's
  sudoers must allow the user to run that shell. The command runs in a new
  shell started by sudo, not in the pooled shell's own subshell: the pooled
  shell's functions, aliases and unexported variables are not there, and sudo
  resets the environment. Under `validate` only the first simple command ran
  under sudo; the rest ran in the pooled shell and saw those.

`validate`
: Two sudo calls: `sudo -S -v` checks the password and runs nothing, then
  `sudo -n <cmd>` runs the command. sudo receives the command itself, so only
  its first simple command runs as root, which is what a sudoers that lists
  single commands matches. The host's sudo must keep its timestamp between the
  two calls: on a sudo with `timestamp_timeout=0` the password is accepted and
  the command is then refused (`sudo: a password is required`, status 1).

When `sudo_form` is not set, the first such `exec` by each login asks the
host's sudo `sudo -l "${SHELL:-/bin/sh}"` once, as that login (after `as_user`
or a proxied login, the switched user), about the shell the `shell` form would
run. sudoers answers per user, so the answer is kept for that login only: one
login's answer is never used for another, and a declared `sudo_form` holds for
every login. `otto host <id> probe` asks the same question as the login it
opens (`--user`), so its table has a `sudo_form` row, it says which login
answered, and its pin carries that login's answer to paste. Unlike the other rows,
this one needs sudo itself: otto types the login's password from the host's
`creds` when it has one (at most once; the `exec` itself may type it once
more on a sudo that keeps no timestamp), and otherwise gives sudo end of file.

Only an answer from sudo about the shell is a measurement: status 0 gives
`shell`. A non-zero status after otto gave the password is ambiguous (a sudo
with `passwd_tries=1` exits 1 on a wrong password as on "not allowed"), so
otto asks `sudo -n -v` once, which reads no password: status 0 means sudo
holds a valid timestamp, the password was accepted and the shell was refused,
which gives `validate` (the form that needs that timestamp). Anything else
fails that `exec` with an error that says sudo refused the login and lists
the three causes sudo does not tell apart (the login may not use sudo, the
configured password is wrong, or sudo refuses the shell and keeps no
timestamp), and names `userland_options.sudo_form`. The password is not sent
again. Both
questions are one typed command, so they are asked on the same terminal (sudo
keeps its timestamp per terminal by default). The same refusal is what a
sudoer sees on a host whose sudo keeps no timestamp (`timestamp_timeout=0`) and
whose sudoers refuses the login's shell: the password was right, but neither
form can run there (`shell` is refused, `validate` needs the timestamp), so
`sudo_form` cannot be measured on such a host and setting it does not help. Everything
else is unread: no password configured and sudo did not say yes (it may want
the password otto does not have), a timeout, a question that could not be
asked. Unread is not pinned: `probe` prints the row as `unmeasured` with the
reason, the `exec` uses the default `shell`, and the next `exec` asks again.
A refused password fails that `exec` without a second try in the same call;
every later `exec` tries once, so count those against the account's lockout. A session that is
already root asks nothing (`unmeasured` in `probe`) and uses `shell`. The row
appears on a host whose measured elevation is `sudo`, and on any host that
declares `sudo_form`.

`probe` asks this question even when `sudo_form` is declared, as long as the
measured elevation is `sudo`, and judges the declared form
({ref}`probe-verdicts`). A declared `shell` is `contradicted` when sudo
accepted the password and refused the shell. A declared `validate` is
`verified` when sudo accepted the password, refused the shell and kept a
timestamp, which is what `validate` runs on; when sudo let the login run the
shell, that answer does not show sudo keeps a timestamp at all, so the
declared `validate` is `unchecked`. An unread answer, or a session that is
already root, leaves the declared form `unchecked`.

`probe` sends the password only on a measured elevation: when its round
could not settle the elevation, it asks no sudo question, declared form or
not, and says why. Once sudo refuses the password, `probe` sends it no
second time: the protocol survey's inventory then runs without root.

otto never switches forms on its own. When the host's sudo refuses the form,
the `exec` returns sudo's refusal (`Sorry, user ... is not allowed to execute
'/bin/bash'` for `shell` on a bash login, `sudo: a password is required` for `validate`) as a
failed result and nothing runs: set `sudo_form` to the other form.

```json
"userland_options": {
  "sudo_form": "validate"
}
```

Both forms keep `exec`'s stdin promise: without `expects=` the command reads
end of file; with `expects=` it reads the terminal, where otto types the
answers. `run(sudo=True)` does not read `sudo_form`: it types
`SUDO_PROMPT='<prompt>' sudo -S <cmd>` on every host.
