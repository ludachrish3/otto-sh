(protocol-survey)=

# Protocol survey

*Reference.*

What `otto host <id> probe` reports about the terminal, transfer and
monitoring protocols a host supports, and on which ports. To probe and pin a
lab's hosts step by step, see {doc}`../../../configuration/lab/probing-hosts`.

The survey runs after the {doc}`userland section <userland>` and
prints one table, a few footnotes, one terminal-mapping line per term it
opened a shell session on, the lines on {ref}`otto's own commands
<own-commands-survey>`, a drift table when something disagrees with the lab
record, and a pasteable pin.

## Synopsis

```text
otto host <id> probe [--user LOGIN] [--scan-ports PORTS]
```

| Option | Default | Effect |
|--------|---------|--------|
| `--user LOGIN` | the host's login user | Open the probing session as this login, through the cred's proxy chain, with no `sudo` or `su` wrapping the inventory ([owners](#owners-and-running-as-root)). Netcat strategies measured this way stay out of the pin. |
| `--scan-ports PORTS` | none | Extra TCP ports or ranges to dial, such as `2000-2010,8080` (see the sweep under Embedded hosts below). |

`probe` exits 0 once the survey has run, whatever states it reports. A bad
`--scan-ports` value, or `--user` on a family that cannot open a session as
another login, exits 1 before anything is sent. Under `otto --dry-run` it
contacts nothing.

## Example: the built-in `local` host

`local` has no userland resolver and no network terms, so its survey is the
shortest there is. Abridged to the protocol table and its footnotes:

```text
                                      protocols
╭──────────┬──────────┬──────┬───────────┬─────────┬─────────┬──────────────────────╮
│ protocol │ kind     │ port │ state     │ tier    │ vantage │ detail               │
├──────────┼──────────┼──────┼───────────┼─────────┼─────────┼──────────────────────┤
│ shell    │ transfer │ —    │ supported │ session │ local   │ the carrying session │
╰──────────┴──────────┴──────┴───────────┴─────────┴─────────┴──────────────────────╯
not applicable to this family: console, ftp, nc, scp, sftp, ssh, telnet, tftp
3 loopback-only listeners not shown
owners incomplete: inventory ran as the invoking user without root
other listeners: 2024/tcp unknown
own commands (local, as root, a pipe): aliases not checked: this shell expands no aliases here
own commands (local, as root, a pipe): shadowing functions passed
```

A networked Unix host adds login rows for its terms and transfers, one row
per port tried, and the terminal-mapping lines.

## The tiers

The survey checks from the strongest evidence down, and a row names the
tier that produced it:

- **login** — a real login over the protocol on that port. The only tier
  that can say a term or ftp is *supported*. One attempt per protocol and
  port, with the first cred in the host's `creds` that applies to the
  protocol; the row names it (`login 'admin'`, or `login 'admin [ftp]'`
  when the cred is scoped, or `login 'admin' (--user)` when `--user` forced
  the pick). A refused login is never retried.
- **session** / **userland** — checks made from inside the session that
  logged in: `shell` is the session itself, `scp` and `nc` are the
  binaries the userland recon found, `sftp` is the subsystem opening.
- **inventory** — the listening sockets and their owning programs, read
  from inside the session (`ss`, else `netstat`, else `/proc`). On an
  embedded host an external sweep replaces it — from the hop when the host
  is hopped, else from the controller.
- **dial** — a TCP connect and a banner read from the real connect path:
  through the hop when the host is hopped, else from the controller. The
  snmp check files under this tier too — an unauthenticated probe against a
  candidate port, over UDP with a `sysUpTime` GET instead of a banner read.

## States

| state | meaning |
|---|---|
| `supported` | verified at an authoritative tier |
| `login-failed` | the service answered, the login was refused |
| `service-mismatch` | the port answered with a different service, or a binary is absent |
| `closed` | the connect was refused, or the inventory shows nothing bound |
| `listening` | a socket is bound; no authoritative check ran (the owner is in `detail`) |
| `timeout` | no answer within the check's own timeout, or the survey's whole budget ran out (the detail says which) — never folded into `closed` |
| `no-session` | needs a session the survey could not get |
| `not-checkable` | no honest check exists; the reason is stated |

`listening`, `timeout`, `no-session` and `not-checkable` are unknowns: they
never appear in the drift table and never feed the pin.

## Port and vantage

Every row names the port it was reached on, so ssh can show `22 closed`
beside `2222 supported`. `vantage` is where the observation was made from:
`controller`, `hop:<id>`, `session:<term>` for in-session tiers, or `local`
for the machine otto itself runs on. snmp is the one exception: pysnmp
issues the GET itself, a local UDP call never routed through a hop the way
a dial or a login is, so its row always reads `controller` — even when
every other row on that same hopped host reads `hop:<id>`.

## Terminal mapping

Every term the survey opened a shell session on gets one more line, naming how
that session's terminal maps line endings, as its handshake measured them:

```text
terminal mapping (ssh): onlcr
terminal mapping (telnet): onlcr
```

The value is one of `identity`, `onlcr`, `unknown(<what was seen>)` or
`unmeasured`, and {ref}`command-output-contract` says what each one means for
a command's output. The line reports what was observed and never guesses why.
There is nothing to pin: every session measures its own terminal for free
when it opens, and a recorded value that went stale would corrupt output
without anyone noticing. A term whose login failed opened no session, so it
gets no line.

(own-commands-survey)=

## otto's own commands and aliases

otto keeps the host's aliases away from the commands it runs for itself
({ref}`otto-own-exec`). The survey, which is what `otto host <id> probe`
runs, checks that on the session it opened. It prints two lines, then one
more for each shell function it finds in the way:

```text
own commands (session:ssh, as admin, a terminal): aliases passed
own commands (session:ssh, as admin, a terminal): shadowing functions passed
```

**The alias self-test** proves that otto's method works on this shell, and
no more. It makes four runs:

1. A plain run defines a throwaway alias, `__otto_t`, that prints
   `__otto_aliased`.
2. A plain run of `__otto_t` must print `__otto_aliased`. This is the
   check of the check: it shows that the shell expands the alias at all, so
   that the next step can prove something.
3. The same word runs as one of otto's own commands, followed by a marker
   that shows the command ran. The alias must not expand, and the marker
   must print.
4. The alias is removed, whatever happened before.

The aliases line reads:

- `passed`: the alias expanded in the plain run, and not in otto's own
  command.
- `failed`: the alias expanded in otto's own command too. A shell with no
  `unalias` reads `failed`: otto's command runs there, aliases and all
  ({ref}`otto-own-exec`).
- `not checked`, with the reason: the test proved nothing. That is the case
  when the alias would not define, when the shell expands no aliases here
  (bash reading a pipe, for one), when a run failed or timed out, or when
  otto's own command printed no marker. `not checked` never means `passed`.

**The function report.** otto's commands escape aliases, not shell functions
(the limits in {ref}`otto-own-exec`). So the survey runs `type`, in the C
locale, over every utility otto's own commands use, and adds one line for
each that a shell function shadows:

```text
function shadows rm: otto's own commands run it; rename it, put a wrapper on PATH, or log in as a plain account
```

A utility the host does not have (no `insmod` in a container, say) is not a
failure. The functions line reads `passed` when no function shadows a
utility, `failed` when one does, and `not checked` when `type`'s output
could not be read, as on mksh, where `type` is an alias that otto's command
clears ({ref}`otto-own-exec`). The output counts as read only when it holds
`type`'s answer for `eval`: every shell has `eval` built in, so a missing
answer for it means the output was not understood, not that no function
exists.

**Where it ran.** Each line names its vantage, the place the observation was
made from ([port and vantage](#port-and-vantage)): the session's term, its
user, and whether otto typed into a terminal or a pipe
(`local, as <user>, a pipe` on the machine otto runs on). It certifies that
vantage and no other: a session as another user, over another term or in
the other mode may differ. The check runs again on every survey, and nothing
is stored. Neither line is a protocol verdict, so neither changes what the
survey reports as drifted from the lab record or suggests that you pin
([the pin](#the-pin)).

## Owners, and running as root

Owner names for root-owned daemons need root. The inventory runs elevated
only when the userland resolved `sudo` or `su` **and** the cred can answer
the prompt; otherwise it runs plain and the report says so:

```text
owners incomplete: inventory ran as 'admin' without root; run otto host <id> probe --user root for owner names
```

`--user root` opens the session as that login through the cred's proxy
chain, exactly as `otto host <id> login --user root` does — which may
itself run through `su`, when the cred's proxy is (or defaults to) `su` —
and the inventory then runs there **unwrapped**: no per-command `sudo` or
`su` wraps the inventory script itself.

## Embedded hosts: the sweep and `--scan-ports`

A host with no shell has no in-session inventory, so the survey dials a
bounded set of TCP ports from the hop: the family defaults, a short list of
common alternates, and ssh's 22 and 2222. Never a range by default; the
sweep itself runs two dials at a time, half a second each, to spare an RTOS
target's small socket pool. The declared console port is not among them
— its verdict is the host's own console connection — and neither is snmp,
whose check is the controller-issued GET described above.

`--scan-ports 2000-2010,8080` adds ports or ranges to that sweep. It is not
embedded-only: a unix host accepts it too, adding those ports to its
ordinary dial tier — one at a time, at the same 2 s timeout every other
dial on that host uses, not the sweep's tighter budget. A bad value — a
reversed range, a port outside 1..65535, or a range wider than 1024 ports —
is refused before the survey makes any contact with the device.

A telnet banner on an unexpected port is a discovered console port and
gets a real console open; an ssh banner lands in the *other listeners*
footnote — the hint that a device may be misfiled as embedded. On a
Zephyr 3.7 guest a dead port reads `timeout`, not `closed`: its stack
answers a SYN to a closed port badly.

## The pin

Recon once, then pin. When something differs from the lab record, or the
survey measured a {ref}`netcat strategy <netcat-strategy-probe>` (without
`--user`), the report ends with a plain-text block to paste into the
host's entry:

```text
valid_terms = ["ssh"]
"ssh_options": {"port": 2222}
```

A pinned menu is the host's own menu, in the host's own order, with only
the changes the survey has evidence for:

- an entry the drift table reports as `declared-but-dead` is dropped, unless
  the survey found it working on another port (then it stays, and a
  `*_options` fragment moves the port when exactly one such port was found);
- a protocol the survey found supported and the menu does not name is added
  at the end.

Everything else keeps its place: an entry whose state is an unknown, an
entry the survey has no row for, and a term the survey cannot dial, such as
`console`. A menu with nothing to change is not printed.

The order is kept because it decides the default: otto uses the first entry
of `valid_terms` and of `valid_transfers` unless the host's `term` or
`transfer` field, or a
{doc}`[host_preferences] <../../../configuration/lab/host-preferences>`
selector, picks another. So pasting the pin changes the first entry only
when the declared one is dead. To make a newly found protocol the first
choice, move it to the front by hand.

A `*_options` fragment appears for a protocol whose working port differs
from the declared one (`"snmp": {"port": N}` for the monitoring block), and
an `nc_options` fragment also when the survey measured a netcat strategy
without `--user`.
Two or more supported ports that
are all undeclared produce no fragment at all — just a footnote naming the
choice: `ssh: supported on 2222 and 2223; choose one in ssh_options.port`.
Nothing is applied for you.

(netcat-strategy-probe)=
### Netcat strategies

When the survey finds `nc` supported (or `nc_options.exec_name` names
another netcat) and the session is not a console, it also measures which {doc}`netcat strategy <../netcat>` works on the host:
a port strategy for finding a free port (`port_strategy`) and a listener
check for confirming the listener is up (`listener_check`). It tries each
one whose tool is on the host, in the `auto` order, and keeps the first
that works. To measure the listener checks, the probe opens one netcat
listener on a free port for a moment, asks each listener check to count it,
and closes it. Once it is closed, nothing of it is left on the host.

A measured strategy goes into the pin, in the same `nc_options` fragment
as a moved `port`:

```text
"nc_options": {"port_strategy": "ss", "listener_check": "ss"}
```

Paste it into the host's
{ref}`nc_options <nc-options-reference>`, as with the rest of the pin.
Pinning is optional: under `auto`, the first netcat transfer in a session
runs one command to pick both strategies.

The listener is opened on any Unix host that has netcat, whatever the
host's own `transfer` setting is. There is no option to turn it off. It
stays open only for the few commands the listener checks take. If otto
loses the session before closing it, and the host can install a lifetime
cap, the listener ends by itself within 90 seconds of its start. When the
port strategy is pinned and the listener check is not, the pinned port
strategy runs once to find the port.

Under `--user` the listener is opened and the strategies are measured as
that user, so each gets a line of its own and none goes into the pin, which
applies to every login of the host: run the probe without `--user` to get
one.

A strategy that is not in the pin gets a line of its own above it:

- `nc port_strategy: "proc" is declared in nc_options, so it was not
  measured` — the entry already pins that strategy, so the survey reports
  it as declared and does not measure it. For a pinned `listener_check`, no
  listener is opened.
- `nc listener_check: not measured: <reason>` — nothing was measured; the
  reason says why (one line names both options when they share it), for
  example that `nc` is not supported, that no strategy's tool is on the
  host (then it says how to set `custom`), that no listener check counted
  the listener in time, that the listener otto opened ended before otto
  closed it or was lost while otto closed it, that the checks could not be
  run, or that the survey budget ran out. Each reason says what to do: a
  command to run on the host, the probe to run again, or a `custom` check to
  set. A transfer still picks its strategy when it runs.
- `nc strategy "ss" failed for port_strategy: <reason>` — the strategy's
  tool is on the host but its script failed, timed out or gave no answer;
  the survey went on to the next one.

A listener check before the first one that counts the probe's listener
correctly is named as failed; the ones after it are not reported.
`did not see the listener otto opened on :<port>` means the check is blind
to this netcat; another listener check may have counted it. `counted <n>
listeners on :<port>, where otto opened one` means the listener check
miscounts this netcat or another process holds the same port. Running the
probe again may tell the two apart; the same result twice does not prove
either. Either way, pin a listener check that counted one in
{ref}`nc_options <nc-options-reference>`. Which listener check works with
which netcat is in {doc}`../netcat-compatibility`.

When the netcat in `nc_options.exec_name` is not found (status 127) or
cannot be run (status 126), the listener checks are not measured and the
reason says so. Install netcat, make it executable, or point `exec_name` at
the one the host has. For any other status, including 0, the reason gives
the likely causes and a command to run on the host to see how the netcat
behaves, or says to run the probe again.

otto ends its listener by connecting to the port and closing. Where that
connection cannot reach the port (only SSH is open between the controller
and the host, for example), otto stops the listener's command and the
lifetime cap ends anything that is left. Nothing needs doing and nothing is
printed.

Only when otto could not confirm that its listener ended and no lifetime cap
could be installed, one more line names the port and ends `No lifetime cap
could be installed, so it may stay until it is ended on the host`. Look for
the netcat on that port and end it.
