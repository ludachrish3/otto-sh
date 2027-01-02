(protocol-survey)=

# Protocol survey

*Reference.*

What `otto host <id> probe` reports about the terminal, transfer and
monitoring protocols a host supports, and on which ports. To probe and pin a
lab's hosts step by step, see {doc}`../../../configuration/lab/probing-hosts`.

The survey runs after the {doc}`userland section <userland>` and
prints one table, a few footnotes, one terminal-mapping line per term it
opened a shell session on, the lines on {ref}`otto's own commands
<own-commands-survey>`, and a drift table when something disagrees with the lab
record. What it has to pin goes into `probe`'s one {ref}`pin <protocol-survey-pin>`
at the end of the report.

```bash
otto host <id> probe
```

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
| `login-failed` | the service answered, but the login did not complete; `detail` says what otto saw, such as a refused cred or a host key otto does not accept |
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

(probe-telnet-noop)=

## Faster commands through a hop

Where the run's own connection is telnet or a console through an ssh hop, the
survey also types a word with telnet's no-operation command in it and says what
the shell read. That helps you decide on `accepts_iac_nop`. What the setting
does, and what this check cannot show, is in {ref}`telnet-through-a-hop`. Each run
checks the one connection it uses, so run it once with each `--term`.

| The line says | What to do |
|---|---|
| "arrived intact" | The shell read the word intact. Check your server in {ref}`the table <telnet-through-a-hop>`, then turn the setting on. If commands arrive damaged afterwards, turn it off again |
| "was changed" | Keep the setting off, or turn it off where it is set |
| "not measured:" and the reason | Leave it off, or decide by hand |

"The setting is on" or "off" is what an ordinary run of the host uses for that
server, whatever your own code put over it for this one.

Where that is not what was measured, `probe` also prints what to paste: after
"arrived intact" the setting turned on, under the line, and after "was changed"
the setting turned off, in [the pin](#the-pin). It always comes with the server
that was measured: the `port`, and for a console the `server` and `dial` too.
Check that this is the server your entry is meant to reach.

Where a product's {ref}`[host_preferences] <host-preferences>` set the option or
the port, they win over the entry. Then there is nothing to paste. The option and
the port belong together in that product's `.otto/settings.toml`, and a selector
there can match other hosts, which were not measured. Turn the setting on for this
host only: each other host needs a measurement of its own. After the change, run
`probe` again without overrides: its line names the port and the setting that
otto then uses.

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
only when `probe` measured `sudo` or `su` **and** the cred can answer the
prompt, and never after sudo refused the password in the same `probe`;
otherwise it runs plain and the report says so. It elevates by the measured
mechanism, not a declared `elevation`, so a host that declares `su` because
its login may not use sudo still gets one `sudo` attempt here when sudo is
installed:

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
common alternates, and ssh's 22 and 2222. Never a range by default, and
at most two dials at a time, to spare an RTOS target's small socket pool.
A hop runs them one after the other. A port that greets or refuses takes
only as long as its answer; one that stays silent takes half a second, or
a whole second from a hop, where one that sends only a few bytes does too.
The whole survey has 90 seconds: a large range of silent ports can use them
up, and the sweep then reports none of its ports. The declared console port
is not among them — its verdict is the host's own console connection — and
neither is snmp, whose check is the controller-issued GET described above.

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

(protocol-survey-drift)=

## Drift and contradictions

The drift table lists every way the survey disagrees with the host's lab
record, one row each:

| drift | meaning |
|---|---|
| `declared-but-dead` | a protocol in `valid_terms` or `valid_transfers` answered dead on its port; the detail says how, and whether the entry writes that port (`closed on declared port 22`) or only inherits a default (`closed on inherited port 23`) |
| `working-but-undeclared` | a protocol the menus do not name was found supported |
| `working-on-other-port` | a protocol in the menus was found supported on one other port, and the entry writes no port for it, so it inherits a default |

Only what the entry writes is declared: a port it writes
(`<protocol>_options.port`, `snmp.port`), and a `valid_terms` or
`valid_transfers` list it writes. A default it inherits, from otto's own
defaults or from an OS profile, is not declared. These count as
contradictions, each with one warning, toward `probe`'s
{ref}`exit 3 <probe-exit-code>`:

- a dialling term or a transfer that is `declared-but-dead`, supported on no
  other port, and in a menu the entry writes (a non-dialling term such as
  `console` is never judged dead);
- a login that failed (`login-failed`) on a menu protocol: the
  contradiction is about the login, not the menu, so the warning names it as
  `ssh login "admin"`. The row's `detail` says what otto saw. Under `--user` the
  login is another one, so it is not judged;
- a written port whose protocol was found supported on exactly one other
  port;
- a declared {ref}`netcat strategy <netcat-strategy-probe>` that fails when
  it is run;
- a written `"accepts_iac_nop": true` where the check
  {ref}`found a changed word <probe-telnet-noop>` on the server that an ordinary
  run reaches, and no product's `[host_preferences]` set the option.

`working-but-undeclared` and `working-on-other-port` are drift only, and so
is a dead entry of a menu the entry inherits: they change the pin but print
no warning and leave the exit code alone.

(protocol-survey-pin)=

## The pin

Recon once, then pin. The survey's members join the userland members in
`probe`'s one pin block ({ref}`userland-capabilities` describes the block
and its order). Each is a JSON member to paste into the host's entry as it
stands. A host that writes port 22 for ssh and writes a `valid_terms` with
`telnet` first, where the survey found ssh only on 2222 and telnet closed:

```text
WARN     host dut1: valid_terms is declared "telnet" but it does not work on this host (closed on
         inherited port 23)
WARN     host dut1: ssh_options.port is declared "22" but measured "2222"
```

```text
                                drift
╭──────────┬──────┬───────────────────┬─────────────────────────────╮
│ protocol │ kind │ drift             │ detail                      │
├──────────┼──────┼───────────────────┼─────────────────────────────┤
│ ssh      │ term │ declared-but-dead │ closed on declared port 22  │
│ telnet   │ term │ declared-but-dead │ closed on inherited port 23 │
╰──────────┴──────┴───────────────────┴─────────────────────────────╯
```

The block ends with the survey's members, after the userland ones, and the
lines under it:

```text
"valid_terms": ["ssh"],
"ssh_options": {"port": 2222}

ssh_options: the entry's "extra" is not printed; keep it when you paste

valid_terms "telnet" is left out of the pin: it does not work on this host (closed on inherited port 23), and nothing was measured in its place.

2 declared values cannot work on this host (each is warned above), so probe exits 3.
```

A pinned menu is the host's own menu, in the host's own order, with only
the changes the survey has evidence for:

- an entry the drift table reports as `declared-but-dead` is dropped, unless
  the survey found it working on another port (then it stays, and a
  `*_options` fragment moves the port when exactly one such port was found);
- a protocol the survey found supported and the menu does not name is added
  at the end.

Everything else keeps its place: an entry whose state is an unknown, an
entry the survey has no row for, a term the survey cannot dial, such as
`console`, and an entry whose only fault is a failed login (that says
nothing against the protocol). A menu with nothing to change is not printed.

The pinned menu always loads, so two cases keep entries that do not work,
each with a line under the pin that says why:

- the entry's own `term` or `transfer` stays in its list, since a `term`
  outside `valid_terms` cannot load: change the field by hand to drop it;
- a menu in which nothing works and nothing was found in its place is left
  out of the pin, as an empty list cannot load:

  ```text
  valid_terms is left as written: none of ["ssh", "telnet"] works on this host and nothing was found working in its place, so a pinned list would be empty, which the host cannot load. Fix it by hand.
  ```

The order is kept because it decides the default: otto uses the first entry
of `valid_terms` and of `valid_transfers` unless the host's `term` or
`transfer` field, or a
{doc}`[host_preferences] <../../../configuration/lab/host-preferences>`
selector, picks another. So pasting the pin changes the first entry only
when the declared one is dead. To make a newly found protocol the first
choice, move it to the front by hand.

A `*_options` fragment appears for a protocol whose working port differs
from the declared one (`"snmp": {...}` for the monitoring block), and an
`nc_options` fragment also when the survey measured a netcat strategy
without `--user`. A fragment is the whole table as the entry writes it, with
the survey's changes over it, because pasting replaces the entry's table
whole. Keys withheld from lab output, such as `*_options.extra`,
`ftp_options.ssl` or `snmp.community`, are never printed; the note under the
pin names each one the entry writes, so you keep it when you paste.
A `telnet_options` fragment for another port sets `accepts_iac_nop` to `false` if
it was on: the server found there was not tested for it
({ref}`telnet-through-a-hop`).
Two or more supported ports that
are all undeclared produce no fragment at all — just a footnote naming the
choice: `ssh: supported on 2222 and 2223; choose one in ssh_options.port`.
For telnet it also says to turn `accepts_iac_nop` off there, if that was on, and
names a product's `[host_preferences]` if those have it on: they win over the
host's entry.
Nothing is applied for you.

(netcat-strategy-probe)=
### Netcat strategies

When the survey finds `nc` supported (or `nc_options.exec_name` names
another netcat) and the session is not a console, it also measures which {doc}`netcat strategy <../netcat>` works on the host:
a port strategy for finding a free port (`port_strategy`) and a listener
check for confirming the listener is up (`listener_check`). It tries each
one whose tool is on the host, in the `auto` order, and keeps the first
that works. A strategy that `nc_options` declares is run on its own first,
then the ladder is walked as for `auto`: the first strategy that works there
says nothing about whether the declared one does. To measure the listener checks, the probe opens one netcat
listener on a free port for a moment, asks each listener check to count it,
and closes it. Once it is closed, nothing of it is left on the host.

A measured strategy goes into the pin, in the same `nc_options` fragment
as a moved `port`. A declared strategy that works, or that could not be
checked, stays in the fragment as written, even where the ladder found
another first:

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
cap, the listener ends by itself within 90 seconds of its start. A declared
listener check is asked to count that listener whatever its tool.

Under `--user` the listener is opened and the strategies are measured as
that user, so each gets a line of its own and none goes into the pin, which
applies to every login of the host: run the probe without `--user` to get
one.

Each declared strategy gets a line saying what running it showed:

- `nc port_strategy: "proc" is declared and works` — the declared strategy
  ran and worked; the pin keeps it.
- `nc port_strategy: "proc" is declared and does not work: <reason>` — it
  ran and failed. That is a contradiction: one warning, and `probe` exits 3.
  The pin carries the strategy the ladder measured in its place, or leaves
  the key out, with a line saying so, when the ladder measured none.
- `nc port_strategy: "proc" is declared and was not measured: <reason>` —
  no definite answer: a timeout, a lost session, the survey budget, a
  `custom` strategy (the entry's own command, which the probe does not run),
  or `--user` (measured as another login, which says nothing about the
  host's own). It stays in the pin as written.

A strategy that is not in the pin gets a line of its own above it:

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
