# Host options

*Reference.*

The connection tuning a host entry in `lab.json` carries: connection options,
timeouts, shell history, session setup, `nc_options`, `reboot_options` and
concurrency. For a host entry's other fields, see
{doc}`lab/host-fields`.

For a one-off override on the command line, see
{doc}`../cli/host/connections`; for the custom netcat backend, see
{doc}`../cli/host/netcat`.

(connection-options)=

## Connection options

Every host can be configured with a dedicated options object per network
protocol.  Every field has a default, so a host entry needs none of these
objects.  To tune a protocol, add the matching ``*_options`` object to the host
entry — one entry of its element's ``hosts`` array, which is what every JSON
fragment on this page shows:

| Object            | Protocol                       |
|-------------------|--------------------------------|
| ``ssh_options``   | SSH sessions                   |
| ``telnet_options``| Telnet sessions                |
| ``console_options``| Serial-console sessions ({ref}`console-term`); ``lab.json`` only |
| ``sftp_options``  | SFTP transfers                 |
| ``scp_options``   | SCP transfers                  |
| ``ftp_options``   | FTP transfers (aioftp)         |
| ``nc_options``    | see {doc}`../cli/host/netcat`     |
| ``reboot_options``| the ``reboot`` verb, not a protocol ({ref}`reboot-options-reference`) |

One further table, ``userland_options``, sits alongside these but names no
protocol: it declares facts about the *device* (which elevation mechanism it
has, which ``timeout`` convention its applet speaks) that otto otherwise
probes for again in each command that needs them.  It layers exactly like the
protocol tables, per-call override included.  `otto host <id> probe` prints the
table ready to paste — see {doc}`lab/probing-hosts` and {ref}`userland-capabilities`.  See also {doc}`lab-config`.

``reboot_options`` is a second such table: it names no protocol either, and
bounds the ``reboot`` verb that every host family has (see
{ref}`reboot-options-reference`).  It layers like the others, with one
difference at the last step: the final word is the ``reboot`` CLI flag or
per-call keyword rather than ``--term`` / ``--transfer``.

The same tables — all but ``console_options``, which is read from the
host's ``lab.json`` entry alone — are recognized in four places, layered
from least to most specific:

1. **Hardcoded defaults** in `otto.host.options` — what you get when no
   `*_options` is supplied anywhere.
2. **Per-host `*_options`** in `lab.json` — the lab's own values for
   a single host.
3. **Product `[host_preferences]`** in `.otto/settings.toml` — applied
   to every host whose id matches the selector regex (a full match over
   the id, whose seams are `-` — `test1-.*` matches every host of
   `test1` **and** of any element whose name begins `test1-`, so anchor on
   the board, `test1-bb-.*`, or spell the full id when that matters).
   Product values
   **win over** `lab.json`.  See {ref}`host-preferences`.
4. **CLI `--term` / `--transfer`** — final word, applied at invocation
   time.

Merging is **per key** between layers (1)–(3).  A host that sets only
`port` in `lab.json` still inherits `connect_timeout` from the
product preference, and so on down to the dataclass default.  The
fully resolved options are baked into the `UnixHost` at construction
time.

(option-number-fields)=
**Numeric fields take a number.**  Every numeric field of every `*_options`
table (a port, a timeout, a size, a count) takes a JSON or TOML number,
in `lab.json`, in `[host_preferences]`, in a per-call override and in a
direct `*Options(...)` call alike.  A boolean or a string is refused, naming
the field, rather than converted: `"down_timeout": false` is an error, not
`0` (which would skip the reboot's down phase), and `"port": "2222"` is an
error, not `2222`.  A seconds field takes an integer or a decimal (`5` or
`5.0`); a whole-number field (a port, a size, a count, `cols`, `rows`)
takes an integer, or a decimal with nothing after the point (`2222.0` is
read as `2222`); `7.5` is refused there.

For one-off tuning at the call site (e.g. a single test wants a
different port), pass an `*_options=` keyword to `get_host()` /
`all_hosts()`.  See {ref}`per-call-overrides` under Extend.

### SSH

Set a non-standard port, keep this host's keys in a file of its own, and
tune the connect timeout:

```json
{
    "ip": "10.10.200.12",
    "creds": [{ "login": "admin", "password": "secret" }],
    "ssh_options": {
        "port": 2222,
        "known_hosts": "/srv/lab/known_hosts",
        "connect_timeout": 5.0,
        "keepalive_interval": 30
    }
}
```

An encrypted private key in `client_keys` is decrypted with
`"passphrase": "..."`, which otto keeps wrapped and never logs or shows; it
cannot be given through `extra`.

`otto host <id> probe` reports whether this port answers and, when the
service listens elsewhere, prints the fragment to paste here — see
{doc}`../cli/host/capabilities/protocols`.

Anything supported by ``asyncssh.connect()`` but not surfaced as a
curated field is reachable via ``extra``, which is forwarded verbatim. A key
in ``extra`` that names a curated field (``port``, ``known_hosts``, ...) is
refused when the lab is read: a value has one source, the field, so what the
survey declares and what the connect dials cannot differ. The same holds for
every ``*_options`` table that carries an ``extra``. ``extra`` also refuses
``password`` and ``passphrase``, and the host-key controls ``host_key_alias``
and ``client_factory`` (see {ref}`host-key-settings`). A ``username`` in
``extra`` does not name the account a docker parent stages its files for
({ref}`docker-staging`).

```json
{
    "ssh_options": {
        "extra": {
            "config": ["/etc/ssh/otto_ssh_config"],
            "proxy_command": "corkscrew proxy 8080 %h %p"
        }
    }
}
```

The algorithm lists (`kex_algs`, `server_host_key_algs`, `encryption_algs`,
`mac_algs`, `compression_algs`) accept the names on the
{doc}`SSH algorithm matrix <../architecture/ssh-algorithms>`; a name not on
it is refused by asyncssh at connect time.

(host-key-settings)=

#### Host-key settings

Two `ssh_options` fields control how otto checks a host's SSH key:

`known_hosts`
: Path of the OpenSSH-format file otto checks and records keys in. Default
  `"~/.ssh/known_hosts"`; `~` is expanded against your home directory.
  Entries are keyed by the otto host ID, never by address:
  `router1 ssh-ed25519 AAAA…`, or `[router1]:2222 …` for a non-22 port.
  Entries your own `ssh` wrote under an address are ignored. otto reads
  only this file: `UserKnownHostsFile`, `GlobalKnownHostsFile` and
  `HostKeyAlias` in `~/.ssh/config` are not consulted, so if your SSH
  config points elsewhere, set this field to match. `null` is refused; use
  `verify_host_key` to turn checking off. Writes are serialized across otto
  processes by a lock file, `known_hosts.lock`, beside the file.

`verify_host_key`
: Default `true`: a host with no entry is accepted and its key recorded,
  and a host whose entry holds a different key is refused. `false` turns
  checking off without a warning; connections then neither read nor write
  the file (`forget-key`, an explicit action, still edits it). Set it for
  the whole project with the `".*"` selector, or for one host with its
  ID, in {ref}`host-preferences`:

  ```toml
  [host_preferences."router1".ssh_options]
  verify_host_key = false
  ```

  or for one host in its own `lab.json` entry:

  ```json
  {
      "ssh_options": { "verify_host_key": false }
  }
  ```

A first-use key is recorded after the key exchange has proven the host
holds it and before any credential is sent. Connections that reach a
never-seen host at the same moment (a fan-out, two otto processes, the
first connect after `forget-key`) all succeed and record one line: each
judges the presented key against the file as it is at the key exchange, so a
key another connection has just recorded is trusted, not a changed key. A
hop is checked under its own ID with its own `ssh_options`, so a target
reached through a hop records two entries, the hop's and its own. A refused connection fails
before authentication, and the error names the host whose key was refused
(the hop's ID when the hop leg failed), its address, the file and the fix:

```text
SSH host key for router1 (10.10.200.12) refused: Host key is not trusted for host 10.10.200.12 with alias router1. /home/me/.ssh/known_hosts holds a different key for router1; if the host's key really changed, run `otto host router1 forget-key`
```

`otto run`, `otto test`, the host verbs and the survey all show this
message. Unless `server_host_key_algs` is set, otto chooses the host-key
algorithms it offers, as OpenSSH does: the recorded key's type first, then
every default plain-key type. A host that changed its key type therefore
still completes the handshake with its new key and is refused as a changed
key. A server that offers only `ssh-rsa` needs
[one setting](settings.md#legacy-ssh-servers), even when its key is already
recorded. A revoked key (an `@revoked` line under the host ID or under
`[<id>]:<port>`, `[<id>]:22` included) is refused with a message saying so
and no forget-key advice, since forget-key leaves `@revoked` lines in place;
a key revoked while the connection is being made is refused the same way,
before any credential is sent, and is not recorded. Host certificates are covered in
{ref}`host-certificates`. If a key must be
recorded and the file cannot be written, the connection is refused with
both fixes named: a writable `known_hosts` path, or
`verify_host_key = false`. A read-only file whose entries all match keeps
working.

(forget-key)=

#### When a host's key changes

A rebuilt or reinstalled host comes back with a new key, and otto refuses
it until you remove the old entry. `otto host <id> forget-key` removes that
host's entries from its `known_hosts` file and does nothing else; the next
connection records the new key:

```console
$ otto host router1 forget-key
removed 2 entries for router1 from /home/me/.ssh/known_hosts
```

It handles one host per call, reads the same `known_hosts` setting the
connection does, and contacts nothing. It exits 0 whether or not there
was an entry, so a script can run it unconditionally; with nothing to
remove it says `no entry for router1 in /home/me/.ssh/known_hosts` and
writes nothing, not even its lock file, so it works on a read-only file in
a read-only directory. It fails when the file cannot be read, or when there
is an entry to remove and the file (or its directory, or the
`known_hosts.lock` beside it) cannot be written. From Python, the same
method is `await host.forget_key()`, and `str()` of what it returns is the
same text.

An entry is the host ID on port 22 and `[<id>]:<port>` on any other port,
as OpenSSH writes them, so a host whose `ssh_options.port` is `2222` has
the entry `[router1]:2222`. forget-key removes the bare form and the
bracketed form for any port, and a hashed entry for the host's configured
port or port 22. A line that also names another host or a wildcard, an
`@cert-authority` line and an `@revoked` line are left in place and listed
after the count as `kept: <line>`. With plain OpenSSH, the same removal is:

```bash
ssh-keygen -R router1                # the port-22 entry
ssh-keygen -R '[router1]:2222'       # the entry for a non-22 port
```

**A floating IP or a host rebuilt every run.** When the machine behind a
host ID changes on purpose (a floating IP moved to a new VM, a lab host
reimaged by each pipeline), run `otto host <id> forget-key` before
connecting, or set `verify_host_key = false` for that host alone, with its
ID as the selector (see `verify_host_key` above).

(host-certificates)=

#### Host certificates

A host that presents an OpenSSH host certificate is trusted only through
an `@cert-authority` line naming its host ID, in the bare form for port 22
or the `[<id>]:<port>` form for any other port, with the certificate
authority's public key, in the same `known_hosts` file:

```text
@cert-authority router1,[router1]:2222,switch* ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA… lab CA
```

One of the certificate's principals must match the host ID: upper and lower case
are the same, and `*` and `?` are wildcards, as in OpenSSH. A certificate with no
principals is refused. So is one the CA signed with SHA-1 (`ssh-rsa`) or DSA
(`ssh-dss`), unless `extra` sets asyncssh's `ca_signature_algs` to allow it.
Host names in the file also match in either case.

With such a line, and no plain key recorded for the host, otto accepts only that
CA's certificates: a host that offers a plain key alone is refused before any
credential is sent, nothing is
recorded, and the error says so and gives the fix:

```text
SSH host key for router1 (10.10.200.12) refused: Host key is not certified by the host's CA for host 10.10.200.12 with alias router1. An @cert-authority line in /home/me/.ssh/known_hosts covers router1, but the host presented a plain key, not a certificate signed by that CA; have the host present a certificate signed by that CA, or remove the @cert-authority line to accept a new key on first use again
```

`forget-key` is no fix here: it keeps `@cert-authority` lines.
Without such a line, otto offers no certificate algorithms, so a host that
also holds a certificate is checked, and recorded at first use, by its plain
key; otto never records a certificate.

#### Host keys in CI

A CI runner needs one of three `known_hosts` setups, chosen by whether its
home directory persists between jobs: {doc}`host-keys-in-ci`.

#### Port forwarding

Structured forwards are declarative and applied right after the
connection opens.  Each list element maps straight to an
``asyncssh.SSHClientConnection.forward_*_port`` call:

```json
{
    "ssh_options": {
        "local_forwards": [
            {"listen_host": "localhost", "listen_port": 8080,
             "dest_host": "web.internal", "dest_port": 80}
        ],
        "remote_forwards": [
            {"listen_host": "", "listen_port": 9000,
             "dest_host": "localhost", "dest_port": 22}
        ],
        "socks_forwards": [
            {"listen_host": "localhost", "listen_port": 1080}
        ]
    }
}
```

For forwards that aren't expressible in JSON (UNIX-socket forwards,
X11, custom subsystems), build the ``SshOptions`` in Python and supply
a ``post_connect`` async hook — see the
[connection options recipe](../extend/connection-options.md).

### Telnet

```json
{
    "telnet_options": {
        "port": 2323,
        "cols": 200,
        "rows": 50,
        "echo_negotiation_timeout": 1.0
    }
}
```

Set ``auto_window_resize`` to ``true`` for interactive telnet sessions to have
otto install a SIGWINCH handler that sends NAWS updates on every local terminal
resize — remote TUIs (``vi``, ``top``, ``less``) then reflow like they do under
SSH.  It defaults to off; leave it off for automated runs, whose output would
otherwise vary with terminal resizes.

`otto host <id> probe` reports whether this port answers and, when the
service listens elsewhere, prints the fragment to paste here — see
{doc}`../cli/host/capabilities/protocols`.

(telnet-through-a-hop)=

#### Faster commands through a hop

A command on a `telnet` or `console` host behind an ssh hop can wait about 40 ms
that neither otto nor the device uses. Where the telnet server allows it, one
setting can remove that wait:

```json
{
    "hop": "jumpbox",
    "telnet_options": { "accepts_iac_nop": true }
}
```

The server sends its answer in small pieces and holds each one until the piece
before it was acknowledged. The hop's kernel delays that by 40 ms, but it
acknowledges at once when it has something to send. So with the setting on, otto
answers output with the telnet *no-operation* command (`IAC NOP`, two bytes that
a telnet server is meant to throw away). Without a hop there is nothing to set:
otto asks its own kernel, and sends nothing extra.

**Let `probe` find out first.** Run it once for each connection that you use,
so once with each `--term`:

```bash
otto --lab <lab> host --term telnet <id> probe
otto --lab <lab> host --term console <id> probe
```

Each run tests the connection it uses, when that goes through a hop: otto types
a word with the command inside it, and the shell at the far end says whether it
read the plain word. If it did, `probe` prints the setting to paste, or that the
setting is on already. Embedded hosts such as Zephyr are not tested, and the
table below decides.

The setting to paste names the server that was tested: its `port`, and for a
console `server` and `dial` too. So it is never turned on for another server,
also where the port came from an OS profile, a host class or your code. When a
product's `[host_preferences]` set the option or the port, they win over the lab
entry, so `probe` says to change it there instead. Turn it on there
only for hosts that were tested.

What `probe` saw is no proof. The terminal behind the server can drop the two
bytes, and a server can misread them when the network cuts between them or when
they arrive alone. So look your server up in the table too, and turn the setting
off again if commands arrive damaged.

**What decides is the program that answers telnet at the far end of the
connection**, not whether the line is a serial or a network one. A host can have
two such programs: its own telnet server on the network, and a console server
in front of its serial port. So there are two settings, `accepts_iac_nop` in
``telnet_options`` and in ``console_options``, and otto never takes one for the
other. Both are `false` by default. In an OS profile
({doc}`os-profiles`), `telnet_options` merges key by key with the host's own
table, but a host that has a ``console_options`` table of its own gets nothing
from the profile's: write the setting in the host's table then. A profile sets
it for every host of that OS, so set it there only when all of them run a server
from a "yes" row of the table below.

To find out which program answers, look at the process list of the device while
you are connected to it over telnet. For a console, the model of the console
server or its configuration tells you.

**Leave it off for a server that does not throw the command away.** Typed
characters are then lost or changed, and a command can fail or be a different
one.

| Program | Throws the command away? | Version whose source was read |
|---|---|---|
| BusyBox `telnetd` | yes, with the exception below | 1.16.1, 1.21.1, 1.28.1, 1.31.0, 1.35.0, 1.36.1 |
| `netkit-telnet` | yes | 0.17 |
| GNU `inetutils-telnetd` | yes | 2.2 |
| ser2net, on a port with telnet enabled | yes | `gensio` 2.8.7, its telnet library |
| NuttX | yes | 13.1.1 |
| Zephyr `shell_telnet` | yes | 3.7.0, 4.1.0, 4.4.2 |
| Zephyr `shell_telnet` | **no**: only at the start of a packet | 3.2.0, 3.5.0 |
| QEMU `-serial telnet:` | **no**: it also takes the character that follows | 8.2.0, 9.2.0 |
| a raw TCP port, such as a ser2net port without telnet | **no**: the device gets both bytes | |

This is what the source of that version says, not a guarantee, and it says
nothing about the versions between or about a changed build. Commands through a
hop were also run with the setting on against BusyBox 1.36.1. For any other
program, run `probe`, then try the setting on a device you can spare: run a few
hundred commands with known output and compare.

The exception: BusyBox's own source notes that its `telnetd` cannot process a
command that wraps around the end of its input buffer. That needs input that
arrives faster than the device reads it, such as a long text typed into a busy
program. otto cannot see it happen, and a typed character can then be lost.

otto sends at most 64 of these commands until something is typed again, so that
a program that prints something for every one of them cannot keep an exchange
going forever. Output that comes while otto has other bytes to send needs no
answer and does not count.

From the start of `probe` until the host is closed, otto answers no output, so it
works also where the setting is wrong, and runs without the speed-up.
The setting is about the server at the port you declare. When
[`otto host <id> probe`](../cli/host/capabilities/protocols.md) finds telnet on
another port, it does not use the setting there, and the fragment it prints for
the new port has `"accepts_iac_nop": false` if the setting was on.

A tunnel that you opened yourself (`ssh -L`) looks like a direct connection to
otto, so the setting has no effect there.

**Embedded / UART-backed consoles** — four extra fields matter when the
telnet endpoint is a QEMU ``-serial telnet:`` bridge rather than a Unix
telnetd ({class}`~otto.host.options.TelnetOptions`). A serial console behind
a telnet server is usually better reached with the `console` term
({ref}`console-term`), which names the server rather than the device and
checks what state the line is in; these fields keep such a device working on
`telnet`:

- ``write_chunk_size`` (default ``0``) — split each command write into
  chunks of at most this many bytes.  ``0`` sends the whole payload in
  one call (correct for a host-terminated shell).  Set a positive value
  for a UART-backed RTOS shell, whose small receive buffer loses part of a
  long line, or of a multi-KB ``llext load_hex``: ``16`` for Zephyr's default
  64-byte buffer ({doc}`../cli/host/embedded` says how to choose).  What otto
  types itself during ``otto host <id> login`` (a login proxy's lines, a
  ``session_setup`` hook's commands) is split the same way.
- ``write_chunk_delay`` (default ``0.0``) — seconds to pause between
  chunks; ignored when ``write_chunk_size`` is ``0``.
- ``login`` (default ``true``) — set ``false`` for a bare-metal / RTOS
  shell with no login step; otherwise otto waits for a ``login:`` prompt
  that never arrives and hangs the connection.
- ``login_prompt`` (default ``":"`` byte) — byte delimiter that ends the
  login / password prompts.  The default matches ``login:``,
  ``Username:``, ``Password:``, etc.

  A wrong password is offered twice for each session otto opens, because a
  failed open is retried ({ref}`per-host-init-timeout`). It is offered once
  on a `telnet` host with ``single_client_console``, whose opens are not
  retried.
- ``single_client_console`` (default ``false``) — set ``true`` when the
  endpoint is a single-client console (e.g. Zephyr ``shell_telnet``).
  otto then waits for the line to go quiet before it closes it (see
  {ref}`single-client-console`), and if a test times out with the line
  still open, the embedded teardown frees it for the next connection.
  Leave ``false`` for ordinary multi-session telnetd.

(single-client-console)=

#### Single-client consoles

A single-client console serves one connection at a time: a Zephyr
``shell_telnet`` port, or a serial line behind a console server. Closing
such a line while the device still has output queued for otto can wedge the
console, so that it refuses every later connection
([#386](https://github.com/ludachrish3/otto-sh/issues/386)). So when otto
closes a session on one, it first reads and discards what the device is
still printing, and closes the line only once the device has finished:

- After a `run()` on a Zephyr shell, that is when the prompt behind the command
  has arrived. otto then closes at once. While the prompt is missing it keeps
  waiting, also when the device pauses.
- Otherwise it is when the line has been silent for a while
  ({ref}`how long the line must be silent <release-quiet>`): on a Unix console, after a raw `send()`, or when the
  device printed something of its own after the prompt.

Either wait ends after 2 s when the device does not finish, and otto closes the
line anyway. Leave room for it in any timeout you put around closing a host or
a session.

A close that runs out of time or is cancelled, and the emergency teardown
after a test times out, do not wait for the line: they abort the connection
at once.

This applies to a `telnet` host with ``single_client_console: true``, and
to every host on the `console` term ({ref}`console-term`), whatever its
telnet options say.

(release-quiet)=

How long the line must be silent is the host's `release_quiet`, in seconds: 0.5
by default, and 0.45 on a host whose `os_type` is `zephyr` or a profile based on
it, since Zephyr sends a lost packet again after 200 to 300 ms. A host with
`os_type: embedded` and `command_frame: zephyr` has 0.5. Raise it when the line is slow or loses packets, or when the
device pauses longer than that in the middle of its output; the 2 s limit grows
by as much as the value is above 0.5 s. It is a field of the host, beside `term`, not of
``telnet_options`` or ``console_options``, so one value serves both terms, and
an OS profile can set it for all its hosts
({doc}`os-profiles`):

```json
{
    "ip": "192.0.2.7",
    "os_type": "zephyr",
    "release_quiet": 1.2
}
```

```{note}
Connect one client at a time to a device that runs stock Zephyr 3.7. On that
release, a second client that connects to the ``shell_telnet`` port while a
session is in use can freeze that session: the device stops reading the
session's line, so a command already sent is not run and times out, and the
device accepts no other connection until the session sends more input or
disconnects. The defect is in the device's socket service, so otto cannot
prevent it from its side of the connection. Zephyr 4.4 does not have it.
```

(console-term)=

### Console

A **serial console** is a device's serial port (its UART): the line a
Linux box runs a `login:` prompt on (a *getty*), and the only shell many
routers, boards and RTOS targets have. Labs rarely cable those ports to a
test machine directly; a **console server** sits in front of them and
turns each serial port into a telnet port — `ser2net` on a Linux box, a
Lantronix or Digi appliance, or QEMU's `-serial telnet:` for a virtual
board. The `console` term is otto's client for that shape.

Choose it when the serial console is the way in: the device runs no ssh or
telnet daemon, its network is down or not yet configured, or what you are
testing is the console itself. Where the device has a working ssh, prefer
ssh — a serial line serves one client at a time, and that shapes what otto
can do over it (see *One client at a time* below).

Unlike `telnet`, which dials the device's own address, the console term
dials **a port on another lab host**: the host that runs the telnet server.
The device's own `ip` and `hop` play no part in reaching the console (they
still address the device for anything that reaches it over its network,
such as an `scp` transfer). This is `test2` from otto's test bed, whose
console is served by `test1` on port 4001:

```json
{
    "ip": "10.10.200.12",
    "creds": [{ "login": "vagrant", "password": "vagrant" }],
    "valid_terms": ["telnet", "ssh", "console"],
    "console_options": { "server": "test1", "port": 4001 }
}
```

`test1` must be a host in the same lab. Put `console` first in
`valid_terms` (or pin `"term": "console"`) to use it by default, or select
it for one invocation with `--term console` ({doc}`../cli/host/connections`).

`dial` picks how otto reaches the server's port:

- **`"ssh"`** (the default) — otto opens an SSH connection *into* the
  server, with the server's own cred and through the server's own `hop`
  chain if it has one, and forwards `localhost:<port>` from inside it. A
  listener bound only to the server's loopback — QEMU's usual bridge — is
  reachable this way. The server needs a cred otto can SSH with.
- **`"direct"`** — otto connects to `<server ip>:<port>` over TCP (through
  the server's `hop` chain, when it has one). For a console appliance that
  has no SSH of its own.

A missing `server`, or a `port` outside `1`–`65535`, is checked for the
term the host will use: under no preferences (`otto init`'s doctor, host
listings) an entry passes when some selection its menus and pins can produce
passes; at load, the selected one must. So a host whose menu offers `console`
beside `ssh` lists and passes the doctor with no `server`, and fails to load
only when `console` is the term it selects. A `server` that names the host
itself, or a host not in the lab, is an error naming both, raised on the
first connect, as a bad `hop` is, not at lab load.

| Field | Default | Meaning |
|---|---|---|
| `server` | — | Lab host ID of the telnet server. Required when the selected term is `console`; missing, the lab fails to load. |
| `port` | — | The console's telnet port on the server, `1`–`65535`. Required when the selected term is `console`; missing or out of range, the lab fails to load. |
| `dial` | `"ssh"` | `"ssh"` or `"direct"`, as above. |
| `login` | `true` | Log in from the `login:` prompt. Set `false` for a line with no login step (an RTOS shell); embedded hosts always force `false`. |
| `login_prompt`, `password_prompt` | from the OS profile | Regexes matched against the *end* of what the line shows. Unset means the host's OS profile's patterns ({doc}`os-profiles`); set them for a device whose prompts read differently. |
| `login_timeout` | `10.0` | Seconds to wait for each prompt after otto presses Enter or types a name. Also bounds the dial. Raise it when a boot log precedes `login:`. |
| `settle` | `0.5` | Seconds of output read and thrown away right after connecting, so stale bytes on the line are never mistaken for an answer. Also how long a close keeps reading the console before it sends the logout: raise it if otto warns `login prompt did not return after logout` on a slow machine. |
| `logout` | `true` | On close, send Ctrl-D (end of input) and wait up to `login_timeout` for `login:`, so the next client finds the line logged out. The close then waits for the line to go quiet ({ref}`single-client-console`). |
| `write_chunk_size`, `write_chunk_delay` | `0`, `0.0` | Paced writes for a UART that overruns on a long line, as for telnet (above). |
| `cols`, `rows` | `400`, `24` | Initial terminal size reported to the server. |
| `encoding` | `false` | Text encoding; `false` is bytes mode. |
| `echo_negotiation_timeout` | `3.0` | Seconds to wait for the server to stop echoing. |
| `escapes_iac` | `true` | `console_options` only. Declares whether the console's server doubles a 0xFF byte from the device, as the telnet protocol requires; set `false` for one that does not, such as QEMU's `-serial telnet:` bridge. otto reads the console the same way either way and does not compensate: the field only declares what the server does, which the command contract publishes and the conformance suite checks. What such a console loses is under [Declared exceptions](../command-contracts/index.md#declared-exceptions). |
| `accepts_iac_nop` | `false` | Set `true` for faster commands through a hop, when the **console server** throws the telnet no-operation command away ({ref}`telnet-through-a-hop`). QEMU's `-serial telnet:` bridge does not. |
| `extra` | `{}` | Passed verbatim to `telnetlib3.open_connection()`. |

**What otto does on connect.** It dials, waits `settle`, then presses
Enter and reads until the output *ends* in a prompt or `login_timeout`
passes. Only a `login:` prompt it has just seen lets it continue: it types
the username, waits for the password prompt, and types the password. The
login happens before anything else runs on the line — see
{ref}`What runs, in order <session-run-order>`. With `login: false`
there is no login step; the readiness handshake that follows is the check
that a shell answers.

Anything but a `login:` prompt is an error. otto never resets a console
when it connects and never proceeds on a session it did not open — **a
console that is already logged in always fails**, even if the session left
on it is otto's own from an earlier run. Resetting the line is an
operator's decision: {doc}`../cli/host/login` covers `otto host <id> logout`
and `login --force`. The one reset otto makes on its own is after a
`reboot --wait` that did not take ({ref}`below <console-failures>`).

(console-failures)=

**The failures.** Every console error starts with the words
`<host>: console <server>:<port> (dial=<mode>)` — the lab's names, never a
forwarded local port — then says which state the line was in, because each
has a different fix:

| The message says | What the line was doing | What to do |
|---|---|---|
| `is stuck at a password prompt` | Someone typed a username and left. | `otto host <id> logout`. |
| `is busy: the server closed the connection before any prompt — another client holds the port, or the server has no serial device behind it right now (the line is down)` | The console server allows one client and another has it (a colleague's telnet, another otto run, a stale tunnel), or the server accepted and closed at once because its serial device is gone (a USB adapter unplugged; on the bed, the socat link while its far end reboots). During `reboot --wait` this is the down phase and expected. | Find and close the other client, or wait for the device to return. |
| `is silent: no login prompt within <N>s and no bytes received` | Nothing answered Enter. | Check the port, that a getty runs on the device's serial line, and the cable. |
| `did not show a login prompt; it is likely already logged in. Seen: '…'` | A shell, or a program in it, was left running. The quote is the last 200 characters the line showed, escape sequences stripped and the password replaced by `***`; it is left out when the password holds a control character, since otto cannot be sure a tty's echo of it is masked. During `reboot --wait` an up phase that ends here can mean the reboot did not take: see below. | Read the quote; then `otto host <id> logout` (or `login --force`). |
| `login refused for '<user>'` | After the username the line showed `login:` again, or after the password it showed a login or password prompt. | Check the host's cred. |

Rarer ones name their cause the same way: `showed no password prompt after
the username`, `closed the connection after the username` (the device or
server hung up mid-login), `lost the connection: …` (the link dropped while
otto was reading), `could not be dialled: …`, `could not tunnel to console
server …`, and `no login prompt pattern` (or `no password prompt pattern`)
when neither the host nor its OS profile supplies that prompt regex. Passwords never appear in any of them.

**One client at a time.** A serial line has one shell, so otto uses one
session on it:

- `run()` works, on that session. So does `exec()` (and
  `otto host <id> exec`): on a console it is a special case of `run()`, one
  command on the same session with the same exit-code handling. It starts
  from what `run()` left there (its directory, variables and shell options),
  and what it changes (a `cd`, a variable, an `exit`) does not stay
  ({ref}`shell state <exec-frame-shell-state>`).
  Concurrent `run()`, `exec()`
  and `shell`-transfer commands take turns on the one line
  ({ref}`the line turn <host-line-turn>`). `run(user=...)` and
  `exec(user=...)` switch the session for the call and back inside their
  turn. A scoped `as_user` block is outside it: keep what runs in one
  sequential rather than gathering it with other commands.
- The `shell` transfer works (its commands run on that session, as the
  logged-in user, so a relative remote path resolves against the directory
  `run()` left), and so do `scp`, `sftp` and `ftp`, which reach the device
  over its network rather than the console.
- Named sessions are refused on a Unix host, with `console is single-client
  (<server>:<port>, dial=<mode>); named sessions are not available on this
  term`: each one would be a second connection. On an embedded host `exec`
  already shares the one session ({doc}`../cli/host/embedded`).
- The `nc` transfer is refused: its remote listener would hold the session
  while its control commands need it too. How a menu that lists `nc` resolves
  is on {doc}`lab/host-fields` (the `transfer` row); a transfer asked to run as a
  user other than the one logged in is refused too.
- Every command otto issues for itself — the userland probes, a transfer's
  helper commands, the `sudo` probe — is an `exec`, so it runs on the same
  session, one at a time. A `session_setup` hook that calls the host's
  `run()`, `exec()` or file operations (`put`, `exists`, `read_file`, …) on
  a console host therefore waits for the session its own hook is still
  setting up, forever. Use the session handle the hook is given instead.
- Calling `login()` or `logout()` on a host in the same process ends that
  host's `run()` session: both close otto's own session first, since it
  holds the line. The next `run()` connects and logs in again. A
  reachability probe (`otto host <id> probe`, `is_reachable()`, and each
  poll of `reboot(wait=True)`) does the same and then dials fresh: the link
  to the server outlives a device reboot, so only a new login shows the
  device is up. During `reboot`'s down phase every term follows this rule:
  each poll releases the line, then dials through a throwaway connection
  that it closes before the next poll, so a connection cached while the host
  was shutting down never reads it as still up. Each poll waits out the
  console's own `login_timeout` before it gives up on the line, so it can
  tell a login prompt from a shell or a silent line.

  A target that reports its uptime (a Zephyr shell: `kernel uptime`) is also
  judged by it: when its uptime is shorter than the time since otto sent the
  reboot, the reboot has taken, whatever the polls saw (the rule is in
  {doc}`../cli/host/capabilities/power`).

  A poll that finds output but no `login:` (the "already logged in"
  failure) reads the device as not up: shutdown and boot messages look the
  same as a shell. A reboot that did not take (a soft reboot the device
  ignored, or a hard one that never cut power) therefore passes the down
  phase at once and times out in the up phase. When the up phase runs out,
  the reboot fails with ``was still at a logged-in shell <N>s after the
  reboot (last seen: '…') — the reboot likely did not take; otto logged the
  console line out`` only when all of these hold:

  - every up-phase poll found output and no `login:`, all ending on the
    same last line (the shell's prompt; a boot log's last line changes
    between polls);
  - no down-phase poll found anything other than a shell (busy, silent,
    undialable, cut by its bound, …); and
  - that prompt is the last line of the first down-phase poll that found
    output and no `login:`.

  With `--down-timeout 0` there is no down phase: the first condition
  decides, and it needs at least two up-phase polls. A line that answers
  every poll with only whitespace counts as a shell with an empty prompt,
  so it can give "did not take" too. In every other case the reboot fails
  with the plain `did not become reachable`.

  On "did not take", and only then, otto logs the console line out before
  it returns: it runs exactly what `otto host <id> logout` runs, so the
  line is back at `login:`, and the message ends with that command's
  outcome in parentheses. If the reset finds the line already at
  `login:`, the device got there after the last poll, so the reboot may
  have taken late: the reboot still fails, saying ``the console line was
  already back at its login prompt when otto went to log it out (…) — the
  reboot may have taken late``. If the logout fails, the message says so
  instead (``otto could not log the console line out (<why>); run `otto
  host <id> logout` to log it out``); the reboot's verdict stands either
  way. On `did not become reachable` otto types nothing into the line:
  there it may be showing boot output, an `(initramfs)` shell or a
  bootloader prompt, where the logout's Ctrl-C and Ctrl-D do harm, and
  telling those apart from the shell the reboot was typed into is what
  the conditions above are for. Read what the line shows before running
  `otto host <id> logout` yourself. The last poll of a wait can run past
  `--timeout` by up to one poll's bound, and on "did not take" the logout
  runs after it, within {ref}`its own bounds <host-logout>`.

When otto closes the session it logs out (per `logout`), so the next client
finds `login:`, then waits for the line to go quiet before it releases it.
A `console`-term host always closes this way, whatever its telnet options
say: see {ref}`single-client-console`. Where otto does not log out, its
close leaves the shell on the line instead (below).

(console-shell-outlives-session)=

#### A shell that outlives otto's session

By default otto logs in when it connects to a console and logs out when it
closes, so the shell ends with otto's session. The shell stays on the line
after otto is done when otto does not log out at close:

- `logout` is `false`; or
- `login` is `false` (otto drives a shell that was already there), and no
  `session_setup` hook logged in itself. A hook can log in from a boot menu
  ({ref}`two dialects <session-landing-frame>`); then otto logs out at close
  as usual.

On such a console otto starts a child shell in the shell it finds, the
**work shell**, runs its whole session in it, and leaves it with `exit` when
the session closes. The shell that was there before, the console's own
shell, is then back as it was. That covers its shell settings, its TAB
completion, its `!` history recall and its history settings: otto changes
none of them. (It changes the terminal's settings, echo and tabs, and puts
them back at close.) A few of otto's variables from its first line stay in
that shell, and change no setting ({ref}`below <console-shell-otto-variables>`).
A login proxy in `creds` (otto logs in as one account, then switches to
the one it runs as;
[Credentials and login proxies](host-sources.md#credentials-and-login-proxies)),
or a user switch left open, is the exception: its shell stays on the line
(below).

This applies when otto speaks `bash` or `ash` on the console, or a dialect
derived from them. otto calls a dialect a *frame*: the host's
`command_frame`, or its `landing_frame` when it has one
({ref}`two dialects <session-landing-frame>`). A Zephyr shell runs in the
shell it finds. After a `raw` landing (a boot menu that a hook drives by
hand), the work shell starts when the hook's session enters its bash
frame. `otto host <id> login` never starts a work shell: it hands you the
console's own shell ({doc}`../cli/host/login`).

**What changed for you.** Earlier releases ran these sessions in the
console's own shell. Now:

- **Your commands run in a child shell.** It starts in the same directory,
  sees the exported variables and keeps the umask. It reads the startup
  files of an interactive shell that is not a login shell (`~/.bashrc`,
  the file `$ENV` names, `~/.zshrc`; not `~/.profile`). It does not see
  what was typed into the console's shell and not exported: variables,
  functions, aliases and shell options. So if you prepare a console by hand
  (`. ./env.sh`, then `login: false`), export what your commands need, or
  set it up in the shell's startup file.
- **What otto's commands set does not reach the next session.** A `cd`, an
  `export`, a `set` or a function ends with the work shell. The one
  exception is a work shell left behind (below), which the next session
  reuses. Put what every session needs in a
  {ref}`session_setup <per-host-session-setup>` hook or in the shell's
  startup file.
- **A console whose shell cannot start a child is refused**, as below.

**The refusal.** otto proves that the work shell started before it runs
anything in it. If it cannot, the open fails with a `ConsoleError`, and
otto never falls back to the console's own shell. The message begins with
the console's usual words, then `keeps its shell after otto's session
(console_options.login or logout is false), so otto runs its commands in a
work shell, a child of that shell, and`, then says what failed:

- `the shell is restricted`: the console's shell is a restricted shell
  (`rbash` or `bash -r`, `ksh -r`, `mksh -r`, a restricted `zsh`), which
  shows an `r` in its `$-`. A child it started would run unrestricted, so
  a command typed through otto could leave the restriction. otto starts
  none and refuses the open; it does not type into the restricted shell
  instead. The fixes are set `login` and `logout` true (below), or give
  the console user a shell that is not restricted.
- `the shell started none`: the shell cannot start a copy of itself, it
  has no `alias` command, or the line that starts it was lost. A shell
  whose name does not end in `sh` cannot start a copy, such as a `dash`
  that `su -` started, which calls itself `-su`. The mark that proves the work shell is an
  alias, so a shell with no `alias` command is refused even where the copy
  started: BusyBox `hush`, and an `ash` built without alias support. That setup is not
  supported ([recorded gap](../architecture/subsystems/busybox-support.md#console-work-shell-without-alias)).
- `the child it tried to start did not answer`: the child started but
  never answered, for example because its startup file waits for input or
  never ends. That child is still on the line. otto's close typed the
  terminal's restore into it, where the program its startup file runs may
  have read it, so echo may still be off and you may not see what you
  type. End whatever its startup file waits on, type `exit` to get back to
  the console's own shell, then type `stty sane`.

The message ends with the two fixes: set `console_options.login` and
`console_options.logout` to `true`, so that otto logs in and out and its
shell ends with its session; or give the console a shell that can start a
copy of itself (for a restricted shell: one that is not restricted). The
first fix needs a login prompt on the line, which otto
answers. A console where init runs a shell straight on the line, with no
`getty` or `login` in front of it, has none, so there only the second fix
works. A refused open changes no shell setting in the console's own shell.

**What can be left behind or seen.**

- **A close that did not leave the work shell.** otto types nothing at
  close when it was killed or the link dropped, when a command it ran timed
  out and is still running, or when an application shell is attached. A
  program still reading the line can also take the close line as its own
  input. Either way the work shell stays on the line, with otto's settings.
  Type `exit` once to get back to the console's own shell. If nobody does,
  the next otto session finds the work shell, reuses it, and leaves it at
  its close.
- **A stopped job** (Ctrl-Z, or `kill -STOP`) keeps the work shell from
  exiting, as any shell refuses to exit with a stopped job. otto kills no
  job. The work shell stays, and the next otto session reuses it. Resume
  the job (`fg`) or end it, then type `exit`. Two shells have exceptions,
  and in both the job is left with no shell, so the kernel's hang-up signal
  may end it:
  - `dash`: if otto's last command stopped a job just before the close, dash
    may exit anyway.
  - ksh93u+m (seen in 1.0.8): if a job stops while ksh waits on a program,
    and the same command line then starts a second program, ksh forgets the
    stop. `jobs` lists the job as running, and the work shell exits at the
    close as it does with a running job.

  A job that is still running neither keeps the work shell nor ends with
  it: otto's `exit` first turns off bash's `checkjobs` and zsh's
  running-job check, which a startup file may have turned on.
- **A login proxy in `creds`.** Every session switches user through the
  proxy inside its work shell ({ref}`what runs, in order
  <session-run-order>`), and nothing leaves that shell at close. otto's
  `exit` reaches the proxy's shell, which is not the work shell, so it does
  nothing. So every otto session leaves two shells on the line: one for the
  hop, and the work shell under it. The next session starts inside them and
  adds one more shell for the hop and one more work shell. Type `exit` until
  you are back in the console's own shell. Issue
  [#1388](https://github.com/ludachrish3/otto-sh/issues/1388) tracks it.
- **A `switch_user` that is never switched back** leaves that user's shell
  above the work shell in the same way. Type `exit` until you are back in
  the console's own shell. Issue
  [#1388](https://github.com/ludachrish3/otto-sh/issues/1388) tracks this
  too.
- **A `session_setup` hook that entered another dialect** (an application
  shell): otto types no `exit` into it, so the work shell stays under it.
  Leave the application, then type `exit`.
- **zsh with history suppressed** prints `locking failed for /dev/null` as
  the work shell exits. It is harmless.
- **zsh with no startup file in `HOME`** prints its new-user menu
  (`zsh-newuser-install`) in the work shell at every session. The space
  otto types first aborts the menu, no file is written, and the session
  goes on.
  `touch ~/.zshrc` stops the menu.
- **History of the console's own shell.** Every line otto types there
  starts with a space. A shell that ignores lines starting with a space
  (bash's `HISTCONTROL=ignorespace`, zsh's `HIST_IGNORE_SPACE`) keeps them
  out of its history. Any other shell can record the two lines that start
  the work shell. On mksh and ksh93, the work shell's first line can reach
  the history file too. That line is otto's proof that the work shell
  started. The same holds on zsh when its startup file sets
  `INC_APPEND_HISTORY` (or a like option that writes each line as it is
  read).
- (console-shell-otto-variables)=
  **otto's variables.** The first line otto types, its readiness
  handshake ({ref}`per-host-session-setup`), runs in the console's own
  shell, so the few variables it sets stay there, as does `__otto_c` while
  a work shell runs or is left behind
  ({ref}`the list <exec-frame-shell-state>`). They change no setting.
- **The work shell's program.** otto starts the program that the running
  shell's name finds on `PATH`; bash is the exception, as it knows its own
  path. On a device whose shell was started as `busybox sh` while `sh` on
  `PATH` is dash, the work shell is dash.
- **Keys you type while otto's close runs** may be read by an exiting ksh
  or mksh work shell, and lost.

**A shell an earlier release left behind.** Earlier releases changed the
console's own shell: TAB did not complete, `!!` did not recall, and with
`shell_history` off nothing was recorded. A shell left that way stays that
way. Start a new shell there once, for example `exec bash`.

### SFTP, SCP, FTP, Netcat

```json
{
    "sftp_options": { "env": { "LANG": "C" } },
    "scp_options":  { "block_size": 65536, "preserve": true },
    "ftp_options":  { "port": 2121, "ssl": true, "socket_timeout": 30 }
}
```

``SftpOptions``, ``ScpOptions``, and ``FtpOptions`` each carry an ``extra``
dict that is forwarded verbatim to the underlying library (``asyncssh``,
``aioftp``) for any option not surfaced as a curated field; a key that names
a curated field is refused, as for ``ssh_options`` above.  ``NcOptions``
has no ``extra`` — all netcat knobs are curated fields.

``scp_options`` and ``sftp_options`` also carry ``max_concurrent_transfers``
(default ``null``): how many files of one transfer are in flight at once, one
SSH session each. ``null`` derives a bound that fits a default sshd — see
{ref}`transfer-channel-budget` below.

Each of these backends reports transfer progress at a fixed stride — the most
the bar may advance between two ticks: 16 KiB for ``sftp`` and ``scp``, 8 KiB
for ``ftp`` and ``nc``.  Only ``scp``'s follows your configuration: whatever
``block_size`` reaches ``asyncssh`` becomes the stride, and the field above
is the only way to set it.
{ref}`The support-matrix page <matrix-progress-promises>` lists every backend's
promise and how a run measures it.

**Notable SFTP fields** ({class}`~otto.host.options.SftpOptions`): ``env``
sets remote environment variables; ``send_env`` forwards named local
variables to the remote SFTP process.

**Notable SCP fields** ({class}`~otto.host.options.ScpOptions`): ``recurse``
(default ``true``) controls directory recursion — set it ``false`` to
transfer a single file without descending; ``preserve`` carries mtime/atime/mode.

**Notable FTP fields** ({class}`~otto.host.options.FtpOptions`): beyond
``port``, ``ssl``, and ``socket_timeout``, the impactful knobs are
``connection_timeout`` (handshake), ``path_timeout`` (list/stat),
``read_speed_limit`` / ``write_speed_limit`` (bytes/sec caps, ``null`` =
unlimited), and ``passive_commands`` (default ``["epsv", "pasv"]``).

`otto host <id> probe` reports whether this port answers and, when the
service listens elsewhere, prints the fragment to paste here — see
{doc}`../cli/host/capabilities/protocols`.

Netcat has additional options and auto-detection strategies — see {doc}`../cli/host/netcat`.

(per-host-init-timeout)=

## Shell readiness timeout

Every shell otto opens on a Unix host must answer a readiness probe before
otto sends it a command: the session behind `run`, the named sessions of
`open_session`, the shells `exec` uses, and the landing shell of an
`otto login` on a host with a `session_setup` hook. If no answer
comes back in time, the open fails with `shell never became ready after open`.

For the sessions otto opens for its own commands (all of these but the
`otto login` landing shell), two more things hold. On a telnet host that is
not a console, the message ends with `Seen: '…'`: the last 200 characters the
device sent, otto's own probe lines left out, scrubbed as a console's quote
is ({ref}`console failures <console-failures>`). A `Login incorrect` there means
the login was refused. And a failed open retries once, on a fresh connection,
after a 2 s pause, and fails if the second attempt does too. Three opens are
not retried: one on a console whose login has already typed the password;
any open on a telnet host with `single_client_console`, where a failed open
nearly always means another client holds the line; and a named or pooled
session's on a `console` host, whose one slot the host's own session may
hold.

`init_timeout` sets that deadline in seconds, a number greater than 0; leave it
out for the default, 10. The clock starts once the connection is up: over ssh
when the channel opens, over telnet when the password has been sent, so on a
telnet host it has to cover the login itself, the MOTD and the shell's startup
files. Raise it for a host whose login is slow, or for a lab where the machine
running otto is heavily loaded. When it is the machine running otto that is
slow, so every host needs the same room, set `OTTO_INIT_TIMEOUT` (seconds) in
the environment instead: it replaces the default, 10 s here and 15 s on an
embedded host, for every host without its own `init_timeout`, which still
wins. An empty value counts as unset; any other value must be a finite number
greater than 0, and otto refuses anything else before it connects, naming the
variable. For the test suite on a slow machine, see
{ref}`the contributing guide <slower-machines>`. To pick a value,
time a manual telnet login on that host, from the password to the prompt, and
allow a few times that:

```json
{
    "ip": "10.10.200.12",
    "creds": [{ "login": "admin", "password": "secret" }],
    "init_timeout": 30
}
```

A higher value costs nothing when the shell answers quickly. It changes how
long a telnet login that never yields a shell (a wrong password, for example)
takes to fail: for each open that retries, two connection attempts, each up to the
deadline plus the time to connect, and the 2 s pause between them.
`otto host survey` sizes each login check from this, so it still reports such
a host as `login-failed`. The survey has 90 s for the whole host, though, so a
large value leaves its later checks less of that time, and those can report
`survey budget exhausted`. A command's own timeout starts once the shell is
ready, so it never cuts an open short; the exception is tunnel discovery's
30 s check that a container host is running, which runs a command on the
parent host and so includes opening the parent's shell when it needs one.

Like `shell_history`, `init_timeout` can be defaulted for a class of hosts from
an `[os_profiles.<name>]` block.

(per-host-shell-history)=

## Shell history

otto drives a Unix host through a persistent interactive shell, so without
intervention every command it runs is appended to that host's shell history —
burying a human's own history under automation traffic on a shared lab box.

By default otto suppresses this: on each shell it opens it neutralizes
``HISTFILE`` before running anything, so nothing it does reaches
``~/.bash_history``. Set ``shell_history`` to ``true`` on a host where otto's
commands *should* stay visible in the shell's own history (e.g. an audited
box where the history file is the record of what touched it). History
expansion (`!word`) is off whatever this field says
({ref}`what otto sets in a shell it drives <per-host-session-setup>`).

```json
{
    "ip": "10.10.200.12",
    "creds": [{ "login": "admin", "password": "secret" }],
    "shell_history": true
}
```

Being a plain host field, it can also be defaulted for a whole class of hosts
from an ``[os_profiles.<name>]`` block in `.otto/settings.toml`, with a
per-host ``lab.json`` value overriding the profile. It is not accepted in
``[host_preferences]``, which takes only the menu-style capabilities
(``term`` / ``transfer`` / ``impairer``).

What suppression covers, and what it doesn't:

| Path | Suppressed? |
|------|-------------|
| SSH and telnet sessions (`host.run`, named sessions, app shells) | yes |
| Shells entered via a login proxy — `switch_user`, `as_user` | yes; `su` starts a fresh shell that re-reads rc files, so it is re-applied there |
| `host.exec(...)` on a session without a terminal | not needed — its shell reads a pipe, is not interactive, and keeps no history at all; an `exec` on a session with a terminal is covered by the first row |
| Local host commands | not needed — non-interactive |
| `otto login` | **no** — see the note below |
| A console shell that stays alive after otto's session closes | yes, in the work shell otto runs its session in; the console's own shell keeps its history settings, though it can record the lines that start the work shell ({ref}`a shell that outlives otto's session <console-shell-outlives-session>`) |
| Embedded / Zephyr targets | not applicable — their shell history is a RAM ring buffer, never a file |

```{note}
`otto login` hands *you* a real shell, with its history left on. If that
login goes through a login proxy (`--user`), otto's own
`__OTTO_…_RECOVER__` resync probe is written into the elevated shell and so
appears in *its* history; on a host with a `session_setup`, the hook's own
commands land in yours the same way. There is no way to suppress the probe
alone.

A session opened for you gets none of otto's script-line settings either: `!`
recall and TAB completion stay ({ref}`what otto sets <per-host-session-setup>`).
```

Suppression is best-effort and silent: a shell that refuses it keeps working,
merely unsuppressed. To suppress history yourself (say, in a `session_setup`
hook), unset ``HISTFILE``; never set ``HISTSIZE=0``, which makes bash overwrite
the history file at exit.

(per-host-session-setup)=

## Session setup

otto types one line of its own into every shell it opens, the readiness
handshake (`__otto_probe=READY__; __otto_echo=; stty -echo || __otto_echo=E;
case : in *) stty tab0 iexten || :;; esac; echo; printf %sX\\r\\nY\\nZ\\rW\\tT\\012 $__otto_echo || :; unset __otto_echo;
__otto_base=$(stty -g) || __otto_base=; __otto_e=; __otto_tty=;
echo __OTTO_<id>_$__otto_probe` on bash, every `stty` silenced with `2>/dev/null`),
and by default nothing else. The exception is a console whose shell
outlives otto's session: there the handshake goes first into the console's
own shell without the settings below, then otto starts a work shell, proves
it, and types the whole handshake again in it
({ref}`console-shell-outlives-session`). On a bash-family shell the handshake line sets how
the shell reads a command otto types: `!` is literal, `#` starts a comment,
and on bash, zsh and mksh a TAB is a character, never completion. otto types
each TAB after a Ctrl-V, and `iexten` (set by the same `stty` as `tab0`) lets the terminal itself consume
that Ctrl-V where the shell has no line editor (a BusyBox console's terminal
can have it off), so the TAB arrives as one byte. On Unix
hosts it also suppresses history ({ref}`per-host-shell-history`).
`__otto_base` keeps the terminal's settings as otto left them, which a pooled
`exec` puts back after its command ({ref}`the exec frame <exec-frame>`);
it is empty where `stty -g` cannot read them, and then nothing is put back.
`__otto_echo` and `__otto_probe` are unset on the same line; the exec frame's
variables stay ({ref}`the full list <exec-frame-shell-state>`). The `printf` is the
handshake's calibration line: how its known bytes come back shows how the
session's terminal translates line endings, which is what lets otto return a
command's output exactly ({ref}`what a command's output holds <command-output-contract>`), and an `E` before its
`X` shows that `stty -echo` did not take. It costs no extra
round trip, and a target without `printf` or `stty` still completes the
handshake, `set -e` included. The line holds the end of its marker in a
variable that its first statement sets, so a line cut short by a login that
flushes a console's input prints only half the marker, and otto sends it
again whole. The statements that set how the shell reads a line, and history
suppression, ride behind that statement. A host that
needs more before its shell is fit to use names a **session setup**: a registered
async callable that runs once per shell session, after the handshake and
after every login-proxy hop, with a real session handle.

```json
{
    "ip": "10.10.200.11",
    "creds": [{ "login": "vagrant", "password": "vagrant" }],
    "session_setup": { "type": "provision-app", "env": "lab" }
}
```

A string selects the hook by name; an object names it in `type` and hands
every other key to the hook as `ctx.params`. The hook itself is project
code, registered from an `init` module — {doc}`../extend/extending-backends`
has the contract and a copyable registration, and the bed case study's
{doc}`../developing/bed-case-study/customizations` page walks through three.

An alias that the shell's startup files or a session-setup hook defines
reaches your own `run()` and `exec()` wherever the shell expands aliases,
and not otto's own commands ({ref}`with the limits listed there <otto-own-exec>`).

(session-run-order)=

### What runs, in order

1. Transport hops (`hop`), then the connection lands.
2. The console login (term `console` only): from a `login:` prompt otto
   observed, never otherwise — see {ref}`console-term`.
3. The readiness handshake, in the **landing** dialect. On a console whose
   shell outlives the session, the first handshake in a bash-family dialect
   also starts the work shell (or, after a raw landing, frame entry in
   step 6), and the rest of the session runs in it
   ({ref}`console-shell-outlives-session`).
4. Every login-proxy hop (`creds` with `proxy`), identity-proved.
5. The hook, over a session framed in the landing dialect.
6. **Frame entry**: the `command_frame`'s own handshake, in whatever shell
   the hook left. This runs after every hook, unconditionally, and is the
   confirmation that the shell is fit to use.

The hook runs on the persistent default session, on every named session,
on the pooled sessions `exec` uses on a hooked Unix host, and on the
interactive `otto host <id> login` bridge before you get the prompt. It
does not run on `as_user`/`switch_user` (identity changes inside a session
that is already set up) or under a dry run (no session opens). A pooled
session for `exec(user=...)` is opened as that user before its hook runs, so
the hook sets it up as them (`SetupContext.user` names them); see
{ref}`the exec pool <host-exec-pool>`.

A hook types through the session handle it receives. A call back into its
own host (`host.run()`, `host.exec()`, `host.send()` and the rest), or into
any host still opening above it, is refused while the session opens; so is
a hook that leaves a pooled session as someone other than its user
({ref}`why <session-setup-reentry>`).

(session-landing-frame)=

### Two dialects: `landing_frame`

When the shell otto lands in is not the shell `command_frame` describes —
a Linux login shell in front of a vendor CLI, a `python3` REPL, a boot
menu in front of a Zephyr shell — declare the landing dialect too:

```json
{
    "ip": "10.10.200.11",
    "creds": [{ "login": "vagrant", "password": "vagrant" }],
    "landing_frame": "bash",
    "command_frame": "pyrepl",
    "session_setup": "enter-python"
}
```

The handshake and the hops run in the landing dialect; the hook's `run()`
is framed in it too, until the hook calls `enter_frame()` or returns; then
frame entry runs the `command_frame`'s handshake. `landing_frame` is only
valid with `session_setup`, and a host whose `creds` include a proxied
entry must land in a bash-family dialect (the hop identity probe is bash).

`"raw"` is the landing for a console that answers no frame at all: no
handshake is sent, the hook works with `send`/`expect` alone (`run()`
refuses until `enter_frame()`), and frame entry still confirms the target.
`command_frame: "raw"` is refused — raw is a landing, never a destination.

A console whose line must be driven through a boot menu before Linux
reaches `login:` declares `console_options.login: false`, so the transport
does not try to log in, and lands raw; its hook calls
`await session.console_login()` once the prompt is in sight. That runs the
same login and raises the same {ref}`failures <console-failures>` as the
transport would, once per session: a second call, or a call on a console
whose transport already logged in (`login: true`), fails with `is already
logged in by this connection`. On any other term it is refused with an
error naming the host.

### What a two-dialect host can do

| Verb | On a two-dialect host |
|------|-----------------------|
| `run`, `send`/`expect`, named sessions, application shells, `login` | work; every session ends in the application and speaks its dialect |
| `exec` | works — each pooled session runs the hook and enters the application on its own |
| `put`/`get` over `sftp`/`scp` | work — transport-level, they land on the host the application runs on — whether the application sees the files is the project's business |
| `run(sudo=True)`, `read_file`/`write_file`, `lsmod`, `shutdown`, `reboot(wait=True)`, the `shell` and `nc` transfer backends | unavailable — they assume a POSIX shell at the far end of `exec`, which is how otto resolves the host's userland |

`SshOptions.post_connect` ({doc}`../extend/connection-options`) is a
different thing: it runs against the SSH *connection* (port forwards, X11)
and never touches a shell.

(per-host-snmp)=

## SNMP monitoring block

A host that exposes metrics over SNMP rather than a shell carries an ``snmp``
block ({class}`~otto.host.options.SnmpOptions`) instead of (or alongside) the
``*_options`` transport objects.  The full field reference and a worked example
are under [SNMP monitoring](lab/snmp.md#snmp-monitoring) in the lab schema;
see {doc}`../cli/monitor/metrics` for what ``otto monitor`` does with the
readings.

`otto host <id> probe` reports whether this port answers and, when the
service listens elsewhere, prints the fragment to paste here — see
{doc}`../cli/host/capabilities/protocols`.

## Per-host toolchain

A host can name the ``gcov`` binary otto uses for its
coverage reports in a ``toolchain`` object; the fields and examples are on
{doc}`lab/coverage-toolchain`, and {ref}`coverage-gcov-resolution` gives the
order otto uses to pick a host's `gcov` when that object does not name one.


(nc-options-reference)=
## `nc_options` reference

The `nc_options` object accepts all eight fields of {class}`~otto.host.options.NcOptions`:

| Field                        | Default    | Purpose                                                                   |
|------------------------------|------------|---------------------------------------------------------------------------|
| ``exec_name``                | ``"nc"``   | Netcat binary on both sides; {doc}`which ones work <../cli/host/netcat-compatibility>`. |
| ``port``                     | ``9000``   | Base port; the ss/netstat/proc scans start at a random offset above it.   |
| ``port_strategy``            | ``"auto"`` | Strategy for finding a free remote port (see {doc}`../cli/host/netcat`; {ref}`measured by the probe <netcat-strategy-probe>`). |
| ``port_cmd``                 | ``null``   | Shell command printing a free port; used when ``port_strategy="custom"``. |
| ``listener_check``           | ``"auto"`` | Strategy for verifying the remote listener is ready (see {doc}`../cli/host/netcat`; {ref}`measured by the probe <netcat-strategy-probe>`). |
| ``listener_cmd``             | ``null``   | Shell command (``{port}``); exits 0 when ``listener_check="custom"``.     |
| ``listener_timeout``         | ``30.0``   | Seconds otto waits for the remote listener to exit after a transfer ends. |
| ``max_concurrent_transfers`` | ``null``   | Files in flight at once; ``null`` fits a default sshd (see below).        |

``listener_timeout`` is otto's own bound and is not passed to the remote
netcat.  It caps the wait for the listener process to exit once a transfer has
ended, so a port-collision race that leaves a listener servicing someone else
surfaces as a named error instead of a hang.  What ends the remote listener
itself is otto reaping it on every error path, plus the ``timeout`` prefix the
spawn carries; otto never passes ``nc -w``.

### What a GET can fetch

The nc backend transfers **regular files**, and transfers exactly the number
of bytes the remote ``stat`` reports — that size is what ends otto's read,
because the spawn carries no netcat option that ends itself.  A symlink is
followed and delivers its target.  A directory or a device file is refused by
name: what ``stat`` reports for those is not what reading them delivers.
procfs and sysfs pseudo-files report a size that is not their content either
(``/proc/version`` reports 0), and nothing in the remote ``stat`` tells them
apart from a genuinely empty file — so they are not refused, they simply
arrive empty.  Use the ``shell`` backend for those.  The default ``scp``
transfer has the same limit, because the scp protocol also sends the size the
remote reports: read a pseudo-file with ``exec 'cat …'`` instead.

`nc_options` participates in the same layered merge as the other transport
option objects, described at the top of this page.

```json
{
    "nc_options": { "exec_name": "ncat", "port": 9500 }
}
```

(reboot-options-reference)=

## `reboot_options` reference

The `reboot_options` object bounds the waits of `reboot(wait=True)` on every
host family (unix, local, docker and embedded) and accepts the three fields of
{class}`~otto.host.options.RebootOptions`:

| Field            | Default | Bound            | Purpose                                                      |
|------------------|---------|------------------|--------------------------------------------------------------|
| ``timeout``      | ``600`` | ``> 0``, finite  | Seconds for the whole wait (down, up and recovery together). |
| ``down_timeout`` | ``120`` | ``>= 0``, finite | Seconds to wait for the host to go down.                     |
| ``poll_interval``| ``2``   | ``>= 0``, finite | Seconds between probes.                                      |

``down_timeout = 0`` skips the down phase.  The bounds are enforced in one
place, `RebootOptions.__post_init__`; a lab entry or a `[host_preferences]`
table that breaks one is refused when it is read, naming the field.

The values resolve through the layers described at the top of this page:
defaults, then the host's `lab.json` table, then `[host_preferences]`, then
the CLI flag or per-call keyword.  Per-key merging applies, so a host that
sets only `down_timeout` still inherits `timeout` from a preference.

```json
{
    "reboot_options": { "timeout": 300, "down_timeout": 30 }
}
```

(transfer-channel-budget)=

## Concurrency and the remote channel budget

An nc transfer is not free of SSH channels just because it moves its bytes over
its own TCP connection: otto holds one channel (the `exec` session running it)
for the whole life of the remote ``nc -l``, and the listener-readiness poll
takes another while it is
held. A default OpenSSH server allows ``MaxSessions 10`` channels per
*connection* and **refuses** the excess rather than queueing it, so an
unbounded bulk transfer turns "many files" into ``open failed`` — or into
``remote readiness: not ready within ...`` when it is the readiness poll that
loses its channel (see {doc}`../cli/host/netcat` for the stages).

otto therefore caps the files in flight per host connection, for ``nc``,
``scp`` and ``sftp`` alike. The default is derived from the OpenSSH default
(``MaxSessions 10``) less two channels of headroom for otto's own control
commands — 10 − 2 = **8 usable**. An nc transfer holds two channels per file,
so its default is 8 ÷ 2 = 4. An scp or sftp transfer holds one session per
file, and the 8 is halved to 4 rather than spent: a full fan-out then takes
only half the usable budget and the other half is still there for whatever
else you run on that connection while the batch is in flight — your own
``run`` calls, a second transfer on another backend, an interactive session.
(A ``user=`` transfer authenticates separately and rides its own SSH
connection, so it does not share this budget; it has one of its own.) Set
``max_concurrent_transfers`` on the protocol's own options table when the
remote sshd is *not* default — raise it for a host with a raised
``MaxSessions`` to transfer wider, and lower it for a host with a lowered
one, which would otherwise lose files. otto cannot read the server's
setting, so this is the only way to tell it.

```json
{
    "nc_options": { "max_concurrent_transfers": 12 },
    "scp_options": { "max_concurrent_transfers": 8 }
}
```
