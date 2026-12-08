# Host options

*Reference.*

Every option table and tuning field a lab host takes (connection options per
protocol, the console term, `nc_options`, `reboot_options`,
`userland_options`, timeouts, shell history and session setup), with each
field's type and default and every place you can set it. For a host entry's
other fields, see {doc}`lab/host-fields`; for task-shaped recipes, see
{doc}`../extend/connection-options`.

Every field on this page has a default, so a host entry needs none of these
tables. Add one only to change how otto reaches or drives a host. For a
one-off change on the command line, see {doc}`../cli/host/connections`; for
the netcat transfer backend, see {doc}`../cli/host/netcat`.

(connection-options)=

## At a glance

### Option tables

Each table is a JSON object in a host entry of `lab.json` (one entry of its
element's `hosts` array, which is what every JSON example on this page shows).
The same table can also come from an OS profile, from `[host_preferences]` in
`.otto/settings.toml`, or from a per-call override in Python
([Where options can be set](#where-options-can-be-set)).

| Table | Configures | Python class | Hosts | `[host_preferences]` | Per call | Reference |
|---|---|---|---|---|---|---|
| `ssh_options` | SSH sessions | `SshOptions` | Unix | yes | yes | [SSH](#ssh) |
| `telnet_options` | telnet sessions | `TelnetOptions` | all | yes | yes | [Telnet](#telnet) |
| `console_options` | the `console` term: a serial console behind a telnet server | | all | no | no | [Console](#console) |
| `sftp_options` | SFTP transfers | `SftpOptions` | Unix | yes | yes | [SFTP](#sftp_options-fields) |
| `scp_options` | SCP transfers | `ScpOptions` | Unix | yes | yes | [SCP](#scp_options-fields) |
| `ftp_options` | FTP transfers | `FtpOptions` | Unix | yes | yes | [FTP](#ftp_options-fields) |
| `nc_options` | netcat transfers | `NcOptions` | Unix | yes | yes | {ref}`nc-options-reference` |
| `reboot_options` | the waits of `reboot(wait=True)` | `RebootOptions` | all | yes | yes | {ref}`reboot-options-reference` |
| `userland_options` | facts about the device's userland, otherwise probed | | Unix | yes | yes | [`userland_options`](#userland_options-reference) |
| `snmp` | SNMP polling for `otto monitor` | `SnmpOptions` | all | no | no | {ref}`per-host-snmp` |

The Python classes live in {mod}`otto.host.options`. A table with no public
class is set in lab data only.

### Tuning fields

These are plain fields of the host entry, not tables:

| Field | Type | Default | Hosts | What it does |
|---|---|---|---|---|
| `init_timeout` | number (seconds, > 0) | unset: 10 s, or `OTTO_INIT_TIMEOUT` | Unix | How long a new shell has to answer otto's readiness probe ({ref}`per-host-init-timeout`). |
| `shell_history` | boolean | `false` | Unix | Whether otto's commands are kept in the shell's history file ({ref}`per-host-shell-history`). |
| `session_setup` | string or object | unset | all | A registered hook that runs once on every shell otto opens ({ref}`per-host-session-setup`). |
| `landing_frame` | string | unset | all | The dialect of the shell otto lands in, when it is not `command_frame`'s ({ref}`session-landing-frame`). |
| `toolchain` | object | `{}` | all | The `gcov` and `lcov` binaries for this host's coverage reports ([Per-host toolchain](#per-host-toolchain)). |

### A host entry with options

```json
{
    "ip": "10.10.200.12",
    "creds": [{ "login": "admin", "password": "secret" }],
    "init_timeout": 30,
    "ssh_options": {
        "port": 2222,
        "connect_timeout": 5.0,
        "keepalive_interval": 30
    },
    "telnet_options": { "port": 2323, "cols": 200 },
    "scp_options": { "preserve": true },
    "nc_options": { "exec_name": "ncat" },
    "reboot_options": { "timeout": 300, "down_timeout": 30 }
}
```

## Where options can be set

The option tables are read from up to four places, from least to most
specific:

1. **The class defaults** in {mod}`otto.host.options`: what you get when
   nothing is set anywhere.
2. **The host's OS profile** (`[os_profiles.<name>]` in `.otto/settings.toml`,
   or a profile registered in code), which supplies defaults for a whole class
   of hosts ({doc}`os-profiles`).
3. **The host's own entry** in `lab.json`: the lab's values for that host.
4. **`[host_preferences."<selector>"]`** in `.otto/settings.toml`, applied to
   every host whose id the selector regular expression matches. These values
   **win over** `lab.json` ({ref}`host-preferences`).

Layers 1 to 4 merge **key by key**: each layer changes only the fields it
sets. A host that sets only `port` in `lab.json` still gets `connect_timeout`
from a preference, and every other field from the class default. The resolved
options are fixed when the host object is built.

A **per-call override** in Python comes last. It **replaces** the whole table
on the copy of the host it returns, so build the complete options object you
want. `--term` and `--transfer` on the command line choose which protocol a
command uses; they do not change option values.

::::{md-tab-set}
:::{md-tab-item} lab.json
```json
{
    "ip": "10.10.200.12",
    "creds": [{ "login": "admin", "password": "secret" }],
    "ssh_options": { "port": 2222 }
}
```
:::
:::{md-tab-item} settings.toml (preferences)
```toml
# .otto/settings.toml
[host_preferences.".*"]
ssh_options = { connect_timeout = 5.0, keepalive_interval = 30 }

[host_preferences."router1".ssh_options]
verify_host_key = false
```
:::
:::{md-tab-item} settings.toml (OS profile)
```toml
# .otto/settings.toml
[os_profiles.busybox]
base = "unix"
init_timeout = 30
ssh_options = { connect_timeout = 10.0 }
```
:::
:::{md-tab-item} Python (per call)
```python
from otto import get_host
from otto.host.options import SshOptions

# A copy of router1 that connects on 2222 with a 5 s timeout; the lab is unchanged.
router = get_host("router1", ssh_options=SshOptions(port=2222, connect_timeout=5.0))
```
:::
::::

With the first three tabs together, `router1` connects on port 2222 (from
`lab.json`) with a 5 s connect timeout and a keepalive every 30 s (from the `".*"`
preference), without host-key checking (from its own preference).

Where each kind of table can come from:

| Table | Class default | OS profile | `lab.json` | `[host_preferences]` | Per call |
|---|---|---|---|---|---|
| `ssh_options`, `telnet_options`, `sftp_options`, `scp_options`, `ftp_options`, `nc_options`, `userland_options`, `reboot_options` | yes | yes, key by key | yes, key by key | yes, key by key | yes, the whole table |
| `console_options`, `snmp` | yes | yes, as a whole table | yes, replaces the profile's table | no | no |

A `[host_preferences]` table names a host by its id: a full match of the
selector against the id, whose parts are joined with `-`. So `test1-.*`
matches every host of `test1` **and** of any element whose name begins
`test1-`; anchor on the board (`test1-bb-.*`), or spell the full id, when that
matters. With several projects loaded, their preferences apply in project
order, and within one project, selectors apply in the order they are written.
Per-call overrides are covered in {ref}`per-call-overrides`.

`init_timeout` and `shell_history` are plain host fields: an OS profile can
default them and a host's `lab.json` value wins. `[host_preferences]` does not
take them; besides the option tables above it takes only the menu-style
capabilities `term`, `transfer` and `impairer`. Anything else is refused:

```text
unknown [host_preferences] key 'console_options' under selector '.*'. Valid selections: impairer, term, transfer. Valid option tables: ftp_options, nc_options, reboot_options, scp_options, sftp_options, ssh_options, telnet_options, userland_options.
```

### How values are checked

Every table refuses a key it does not know, and checks each value's type
when the lab or settings file is read, naming the field:

```text
ssh_options.prot
  Extra inputs are not permitted
console_options.dial
  Input should be 'ssh' or 'direct'
```

(option-number-fields)=
**Numeric fields take a number.** Every numeric field of every table (a port,
a timeout, a size, a count) takes a JSON or TOML number, in `lab.json`, in
`[host_preferences]`, in a per-call override and in a direct `*Options(...)`
call alike. A boolean or a string is refused, naming the field, rather than
converted: `"down_timeout": false` is an error, not `0` (which would skip the
reboot's down phase), and `"port": "2222"` is an error, not `2222`. A seconds
field takes an integer or a decimal (`5` or `5.0`). A whole-number field (a
port, a size, a count, `cols`, `rows`) takes an integer, or a decimal with
nothing after the point (`2222.0` is read as `2222`); `7.5` is refused there.

```{doctest}
>>> from otto.host.options import RebootOptions, SshOptions
>>> SshOptions().port
22
>>> SshOptions(port=2222.0).port
2222
>>> SshOptions(port="2222")
Traceback (most recent call last):
  ...
TypeError: port must be an integer, got str: '2222'
>>> RebootOptions(down_timeout=False)
Traceback (most recent call last):
  ...
TypeError: down_timeout must be a number, got bool: False
```

**`extra` passes library options through.** `ssh_options`, `telnet_options`,
`console_options`, `sftp_options`, `scp_options` and `ftp_options` each carry
an `extra` object, forwarded as written to the library underneath (asyncssh,
telnetlib3 or aioftp) for an option otto does not expose as a field. A key in
`extra` that names one of the table's own fields is refused: a value has one
source, the field, so what otto reports and what it dials cannot differ.

```{doctest}
>>> SshOptions(extra={"port": 2})
Traceback (most recent call last):
  ...
ValueError: SshOptions.extra sets ['port'], which otto sets from its own field(s) or the host's creds; set those instead — a value has one source
```

`nc_options`, `reboot_options`, `userland_options` and `snmp` have no
`extra`.

## SSH

`ssh_options` configures the asyncssh connection behind every SSH session,
and the SSH connection that SFTP and SCP transfers ride on.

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

### `ssh_options` fields

| Field | Type | Default | What it does |
|---|---|---|---|
| `port` | integer | `22` | TCP port of the SSH server. |
| `known_hosts` | string (path) | `"~/.ssh/known_hosts"` | The OpenSSH-format file otto checks and records host keys in ({ref}`host-key-settings`). `null` is refused. |
| `verify_host_key` | boolean | `true` | Check the host's key against `known_hosts`; `false` turns checking off ({ref}`host-key-settings`). |
| `connect_timeout` | number (seconds) or `null` | `null` | Time allowed for the TCP connection and SSH handshake. `null` keeps asyncssh's default. |
| `keepalive_interval` | number (seconds) or `null` | `null` | Seconds between SSH-level keepalive messages. `null` keeps asyncssh's default (off). |
| `keepalive_count_max` | integer or `null` | `null` | Unanswered keepalive messages before the connection is closed. `null` keeps asyncssh's default. |
| `client_keys` | list of strings (paths) or `null` | `null` | Private keys for public-key authentication. `null` lets asyncssh find them. |
| `passphrase` | string or `null` | `null` | Decrypts an encrypted key in `client_keys`. Kept wrapped, never logged or shown. |
| `client_host_keys` | list of strings (paths) or `null` | `null` | Host keys for host-based authentication. |
| `agent_forwarding` | boolean | `false` | Forward your local SSH agent to the host. |
| `preferred_auth` | string or list of strings, or `null` | `null` | Authentication methods to try, in order, such as `"publickey,password"`. |
| `kex_algs` | list of strings or `null` | `null` | Allowed key-exchange algorithms, in preference order. |
| `encryption_algs` | list of strings or `null` | `null` | Allowed ciphers. |
| `mac_algs` | list of strings or `null` | `null` | Allowed MAC algorithms, in preference order. |
| `compression_algs` | list of strings or `null` | `null` | Allowed compression algorithms. |
| `server_host_key_algs` | list of strings or `null` | `null` | Allowed host-key algorithms. Unset, otto chooses them ({ref}`host-key-settings`). |
| `local_forwards` | list of objects | `[]` | Local port forwards opened with the connection ([Port forwarding](#port-forwarding)). |
| `remote_forwards` | list of objects | `[]` | Remote port forwards opened with the connection. |
| `socks_forwards` | list of objects | `[]` | Dynamic SOCKS forwards opened with the connection. |
| `extra` | object | `{}` | Passed as written to `asyncssh.connect()` (below). |
| `post_connect` | async callable | `None` | Python only: a hook called with the open connection, after the forwards ({doc}`../extend/connection-options`). |

The algorithm lists accept the names on the
{doc}`SSH algorithm matrix <../architecture/ssh-algorithms>`; a name not on it
is refused by asyncssh when it connects. A legacy server that speaks only
SHA-1 key exchange needs those algorithms listed in `kex_algs`, as
"Legacy SSH servers" in {doc}`settings` shows.

`otto host <id> probe` reports whether the SSH port answers and, when the
service listens elsewhere, prints the fragment to paste here
({doc}`../cli/host/capabilities/protocols`).

### Pass other asyncssh options through `extra`

Any keyword argument of `asyncssh.connect()` that is not a field above is
reachable through `extra`:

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

Besides the table's own field names, `extra` refuses `password` and
`passphrase` (a password comes from the host's `creds` and a passphrase from
the field above, never from a plain object) and the host-key controls
`host_key_alias` and `client_factory` ({ref}`host-key-settings`). A `username`
or `tunnel` in `extra` replaces otto's own login or hop tunnel, with a
warning. A `username` in `extra` does not name the account a docker parent
stages its files for ({ref}`docker-staging`).

(host-key-settings)=

### Host-key settings

Two `ssh_options` fields control how otto checks a host's SSH key:

`known_hosts`
: Path of the OpenSSH-format file otto checks and records keys in. Default
  `"~/.ssh/known_hosts"`; `~` is expanded against your home directory.
  Entries are keyed by the otto host id, never by address:
  `router1 ssh-ed25519 AAAA…`, or `[router1]:2222 …` for a port other than 22.
  Entries your own `ssh` wrote under an address are ignored. otto reads only
  this file: `UserKnownHostsFile`, `GlobalKnownHostsFile` and `HostKeyAlias`
  in `~/.ssh/config` are not consulted, so if your SSH configuration points
  elsewhere, set this field to match. `null` is refused; use `verify_host_key`
  to turn checking off. Writes are serialized across otto processes by a lock
  file, `known_hosts.lock`, beside the file.

`verify_host_key`
: Default `true`: a host with no entry is accepted and its key recorded, and
  a host whose entry holds a different key is refused. `false` turns checking
  off without a warning; connections then neither read nor write the file
  (`forget-key`, an explicit action, still edits it).

Turn checking off for one host, either for the whole project or in that
host's own entry:

::::{md-tab-set}
:::{md-tab-item} settings.toml
```toml
[host_preferences."router1".ssh_options]
verify_host_key = false
```
:::
:::{md-tab-item} lab.json
```json
{
    "ssh_options": { "verify_host_key": false }
}
```
:::
:::{md-tab-item} Python
```python
from otto.host.options import SshOptions

ssh_options = SshOptions(verify_host_key=False)
```
:::
::::

A key seen for the first time is recorded after the key exchange has proven
the host holds it, and before any credential is sent. Connections that reach
a host never seen before at the same moment (a fan-out, two otto processes,
the first connect after `forget-key`) all succeed and record one line: each
judges the presented key against the file as it is at the key exchange, so a
key another connection has just recorded is trusted, not a changed key. A hop
is checked under its own id with its own `ssh_options`, so a target reached
through a hop records two entries, the hop's and its own.

A refused connection fails before authentication, and the error names the
host whose key was refused (the hop's id when the hop leg failed), its
address, the file and the fix:

```text
SSH host key for router1 (10.10.200.12) refused: Host key is not trusted for host 10.10.200.12 with alias router1. /home/me/.ssh/known_hosts holds a different key for router1; if the host's key really changed, run `otto host router1 forget-key`
```

`otto run`, `otto test`, the host verbs and the survey all show this message.

- **Key types.** Unless `server_host_key_algs` is set, otto chooses the
  host-key algorithms it offers, as OpenSSH does: the recorded key's type
  first, then every default plain-key type. A host that changed its key type
  therefore still completes the handshake with its new key, and is refused as
  a changed key.
- **Revoked keys.** A key under an `@revoked` line for the host id or for
  `[<id>]:<port>` (`[<id>]:22` included) is refused with a message saying so
  and no `forget-key` advice, since `forget-key` leaves `@revoked` lines in
  place. A key revoked while the connection is being made is refused the same
  way, before any credential is sent, and is not recorded.
- **A file otto cannot write.** If a key must be recorded and the file cannot
  be written, the connection is refused with both fixes named: a writable
  `known_hosts` path, or `verify_host_key = false`. A read-only file whose
  entries all match keeps working.

Host certificates are covered in {ref}`host-certificates`.

(forget-key)=

### When a host's key changes

A rebuilt or reinstalled host comes back with a new key, and otto refuses it
until you remove the old entry. `otto host <id> forget-key` removes that
host's entries from its `known_hosts` file and does nothing else; the next
connection records the new key:

```console
$ otto host router1 forget-key
removed 2 entries for router1 from /home/me/.ssh/known_hosts
```

It handles one host per call, reads the same `known_hosts` setting the
connection does, and contacts nothing. It exits 0 whether or not there was an
entry, so a script can run it unconditionally. With nothing to remove it says
`no entry for router1 in /home/me/.ssh/known_hosts` and writes nothing, not
even its lock file, so it works on a read-only file in a read-only directory.
It fails when the file cannot be read, or when there is an entry to remove and
the file (or its directory, or the `known_hosts.lock` beside it) cannot be
written. From Python, the same method is `await host.forget_key()`, and
`str()` of what it returns is the same text.

An entry is the host id on port 22 and `[<id>]:<port>` on any other port, as
OpenSSH writes them, so a host whose `ssh_options.port` is `2222` has the
entry `[router1]:2222`. `forget-key` removes the bare form and the bracketed
form for any port, and a hashed entry for the host's configured port or
port 22. A line that also names another host or a wildcard, an
`@cert-authority` line and an `@revoked` line are left in place and listed
after the count as `kept: <line>`. With plain OpenSSH, the same removal is:

```console
$ ssh-keygen -R router1                # the port-22 entry
$ ssh-keygen -R '[router1]:2222'       # the entry for a port other than 22
```

**A floating IP or a host rebuilt every run.** When the machine behind a host
id changes on purpose (a floating IP moved to a new VM, a lab host reimaged by
each pipeline), run `otto host <id> forget-key` before connecting, or set
`verify_host_key = false` for that host alone, with its id as the selector.

(host-certificates)=

### Host certificates

A host that presents an OpenSSH host certificate is trusted only through an
`@cert-authority` line naming its host id (the bare form for port 22, or the
`[<id>]:<port>` form for any other port) with the certificate authority's
public key, in the same `known_hosts` file:

```text
@cert-authority router1,[router1]:2222,switch* ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA… lab CA
```

The certificate's principals must include the host id. With such a line, otto
accepts only that CA's certificates for the host: a host that offers a plain
key alone is refused before any credential is sent, nothing is recorded, and
the error says so and gives the fix:

```text
SSH host key for router1 (10.10.200.12) refused: Host key is not certified by the host's CA for host 10.10.200.12 with alias router1. An @cert-authority line in /home/me/.ssh/known_hosts covers router1, but the host presented a plain key, not a certificate signed by that CA; have the host present a certificate signed by that CA, or remove the @cert-authority line to accept a new key on first use again
```

`forget-key` is no fix here: it keeps `@cert-authority` lines. Without such a
line, otto offers no certificate algorithms, so a host that also holds a
certificate is checked, and recorded on first use, by its plain key; otto
never records a certificate.

### Host keys in CI

A CI runner needs one of three `known_hosts` setups, chosen by whether its
home directory persists between jobs: {doc}`host-keys-in-ci`.

### Port forwarding

Forwards are declared in the table and opened right after the connection
opens, on the host's own sessions only, never on a tunnel opened through
the host when it serves as a hop. Each list element maps to one asyncssh
`forward_*` call:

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

| List | Fields of each element (all required) |
|---|---|
| `local_forwards` | `listen_host` (string), `listen_port` (integer), `dest_host` (string), `dest_port` (integer) |
| `remote_forwards` | `listen_host` (string), `listen_port` (integer), `dest_host` (string), `dest_port` (integer) |
| `socks_forwards` | `listen_host` (string), `listen_port` (integer) |

An unknown field in an element is refused, and a port follows the numeric
rule above. For a forward that JSON cannot express (a UNIX-socket forward,
X11, a custom subsystem), build the `SshOptions` in Python and supply a
`post_connect` hook, as the
[connection options recipe](../extend/connection-options.md) shows.

## Telnet

`telnet_options` configures the telnetlib3 connection behind every telnet
session.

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

### `telnet_options` fields

| Field | Type | Default | What it does |
|---|---|---|---|
| `port` | integer | `23` | TCP port of the telnet server. |
| `connect_timeout` | number (seconds) or `null` | `null` | Time allowed for the TCP connection. `null` is no limit. |
| `echo_negotiation_timeout` | number (seconds) | `3.0` | How long to wait for the server to stop echoing during connect. |
| `cols` | integer | `400` | Terminal width reported to the server. The wide default avoids line wrapping in captured output. |
| `rows` | integer | `24` | Terminal height reported to the server. |
| `encoding` | string or `false` | `false` | Text encoding; `false` is bytes mode. |
| `login` | boolean | `true` | Log in from the login and password prompts. Set `false` for a shell with no login step. |
| `login_prompt` | string | `":"` | The text that ends the login and password prompts. The default matches `login:`, `Username:` and `Password:`. |
| `single_client_console` | boolean | `false` | The endpoint serves one client at a time ({ref}`single-client-console`). |
| `write_chunk_size` | integer | `0` | Split each command write into chunks of at most this many bytes; `0` sends it in one write. |
| `write_chunk_delay` | number (seconds) | `0.0` | Pause between chunks; ignored when `write_chunk_size` is `0`. |
| `auto_window_resize` | boolean | `false` | Send a window-size update on every local terminal resize, so remote full-screen programs reflow. |
| `extra` | object | `{}` | Passed as written to `telnetlib3.open_connection()`. |

Set `auto_window_resize` to `true` for interactive telnet sessions: otto then
installs a `SIGWINCH` handler (when standard input is a terminal) that sends a
NAWS update on every resize, so `vi`, `top` and `less` reflow as they do under
SSH. Leave it off for automated runs, whose output would otherwise vary with
terminal resizes.

`otto host <id> probe` reports whether the telnet port answers and, when the
service listens elsewhere, prints the fragment to paste here
({doc}`../cli/host/capabilities/protocols`).

### Embedded and UART-backed consoles

Four fields matter when the telnet endpoint is a QEMU `-serial telnet:` bridge
or an RTOS shell rather than a Unix `telnetd`. A serial console behind a
telnet server is usually better reached with the `console` term
([Console](#console)), which names the server rather than the device and
checks what state the line is in; these fields keep such a device working on
`telnet`:

- `write_chunk_size`: set a positive value (for example `64`) for a
  UART-backed RTOS shell that overruns its receive buffer on a multi-KB
  `llext load_hex` line. `0` is right for a host-terminated shell.
- `login`: set `false` for a bare-metal or RTOS shell with no login step;
  otherwise otto waits for a `login:` prompt that never arrives and the
  connection hangs.
- `login_prompt`: change it only for a device whose prompts do not end in a
  colon. A wrong password is offered twice for each session otto opens,
  because a failed open is retried ({ref}`per-host-init-timeout`); it is
  offered once on a host with `single_client_console`, whose opens are not
  retried.
- `single_client_console`: set `true` when the endpoint is a single-client
  console, such as Zephyr `shell_telnet`. otto then waits for the line to go
  quiet before it closes it, and if a test times out with the line still
  open, the embedded teardown frees it for the next connection. Leave it
  `false` for an ordinary multi-session `telnetd`.

```json
{
    "telnet_options": {
        "login": false,
        "single_client_console": true,
        "write_chunk_size": 64,
        "write_chunk_delay": 0.01
    }
}
```

(single-client-console)=

### Single-client consoles

A single-client console serves one connection at a time: a Zephyr
`shell_telnet` port, or a serial line behind a console server. Closing such a
line while the device still has output queued for otto can wedge the
console, so that it refuses every later connection. So when otto closes a
session on one, it first reads and discards what the device is still
printing, and closes the line only once it has gone quiet. A close takes a
fraction of a second longer for that, and at most 2 s when the device keeps
printing, after which otto closes the line anyway. Leave room for it in any
timeout you put around closing a host or a session.

A close that runs out of time or is cancelled, and the emergency teardown
after a test times out, do not wait for the line: they abort the connection
at once.

This applies to a `telnet` host with `single_client_console: true`, and to
every host on the `console` term, whatever its telnet options say.

```{note}
Connect one client at a time to a device that runs stock Zephyr 3.7. On that
release, a second client that connects to the `shell_telnet` port while a
session is in use can freeze that session: the device stops reading the
session's line, so a command already sent is not run and times out, and the
device accepts no other connection until the session sends more input or
disconnects. The defect is in the device's socket service, so otto cannot
prevent it from its side of the connection. Zephyr 4.4 does not have it.
```

(console-term)=

## Console

A **serial console** is a device's serial port (its UART): the line a Linux
box runs a `login:` prompt on (a *getty*), and the only shell many routers,
boards and RTOS targets have. Labs rarely cable those ports to a test machine
directly; a **console server** sits in front of them and turns each serial
port into a telnet port: `ser2net` on a Linux box, a Lantronix or Digi
appliance, or QEMU's `-serial telnet:` for a virtual board. The `console` term
is otto's client for that setup.

Choose it when the serial console is the way in: the device runs no SSH or
telnet daemon, its network is down or not yet configured, or what you are
testing is the console itself. Where the device has a working SSH, prefer
SSH: a serial line serves one client at a time, and that shapes what otto can
do over it ([One client at a time](#one-client-at-a-time)).

Unlike `telnet`, which dials the device's own address, the console term dials
**a port on another lab host**: the host that runs the telnet server. The
device's own `ip` and `hop` play no part in reaching the console (they still
address the device for anything that reaches it over its network, such as an
`scp` transfer). This is `test2` from otto's test bed, whose console is served
by `test1` on port 4001:

```json
{
    "ip": "10.10.200.12",
    "creds": [{ "login": "vagrant", "password": "vagrant" }],
    "valid_terms": ["telnet", "ssh", "console"],
    "console_options": { "server": "test1", "port": 4001 }
}
```

`test1` must be a host in the same lab. Put `console` first in `valid_terms`
(or pin `"term": "console"`) to use it by default, or select it for one
invocation with `--term console` ({doc}`../cli/host/connections`):

```console
$ otto --lab bed host test2 --term console run "uname -a"
```

`console_options` is set in the host's `lab.json` entry, or supplied as a
whole table by its OS profile. `[host_preferences]` does not take it, and
there is no per-call override.

### `console_options` fields

| Field | Type | Default | What it does |
|---|---|---|---|
| `server` | string (lab host id) | | The host that runs the telnet server. Required when the selected term is `console`. |
| `port` | integer, `1` to `65535` | | The console's telnet port on the server. Required when the selected term is `console`. |
| `dial` | `"ssh"` or `"direct"` | `"ssh"` | How otto reaches the server's port (below). |
| `login` | boolean | `true` | Log in from the `login:` prompt. Set `false` for a line with no login step (an RTOS shell); embedded hosts always use `false`. |
| `login_prompt` | string (regular expression) or `null` | from the OS profile | Matched against the *end* of what the line shows. Unset, the host's OS profile supplies it ({doc}`os-profiles`). |
| `password_prompt` | string (regular expression) or `null` | from the OS profile | As `login_prompt`, for the password prompt. |
| `login_timeout` | number (seconds, > 0) | `10.0` | How long to wait for each prompt after otto presses Enter or types a name. Also bounds the dial. Raise it when a boot log precedes `login:`. |
| `settle` | number (seconds, ≥ 0) | `0.5` | Output read and thrown away right after connecting, so stale bytes on the line are never mistaken for an answer. |
| `logout` | boolean | `true` | On close, send Ctrl-D and wait up to `login_timeout` for `login:`, so the next client finds the line logged out. The close then waits for the line to go quiet ({ref}`single-client-console`). |
| `write_chunk_size` | integer | `0` | Paced writes for a UART that overruns on a long line, as for telnet. |
| `write_chunk_delay` | number (seconds) | `0.0` | Pause between chunks, as for telnet. |
| `cols` | integer | `400` | Terminal width reported to the server. |
| `rows` | integer | `24` | Terminal height reported to the server. |
| `encoding` | string or `false` | `false` | Text encoding; `false` is bytes mode. |
| `echo_negotiation_timeout` | number (seconds) | `3.0` | How long to wait for the server to stop echoing. |
| `escapes_iac` | boolean | `true` | Whether the console server doubles a 0xFF byte from the device, as the telnet protocol requires (below). |
| `extra` | object | `{}` | Passed as written to `telnetlib3.open_connection()`. |

A prompt that is not a valid regular expression is refused when the lab is
read.

`dial` picks how otto reaches the server's port:

- **`"ssh"`** (the default): otto opens an SSH connection *into* the server,
  with the server's own credential and through the server's own `hop` chain
  if it has one, and forwards `localhost:<port>` from inside it. A listener
  bound only to the server's loopback (QEMU's usual bridge) is reachable this
  way. The server needs a credential otto can SSH with.
- **`"direct"`**: otto connects to `<server ip>:<port>` over TCP (through the
  server's `hop` chain, when it has one). For a console appliance that has no
  SSH of its own.

`escapes_iac` only declares what the server does: otto reads the console the
same way either way and does not compensate. Set it `false` for a server that
sends a 0xFF data byte as one byte, such as QEMU's `-serial telnet:` bridge;
the command contract then publishes what such a console loses, under
[Declared exceptions](../command-contracts/index.md#declared-exceptions).

A missing `server`, or a `port` outside `1`–`65535`, is checked for the term
the host will use. With no preferences applied (`otto init`'s doctor, host
listings), an entry passes when some term its menus and pins can select
passes; at load, the selected one must. So a host whose menu offers `console`
beside `ssh` lists, and passes the doctor, with no `server`, and fails to load
only when `console` is the term it selects. A `server` that names the host
itself, or a host not in the lab, is an error naming both, raised on the
first connect, as a bad `hop` is, not at lab load.

### What otto does on connect

It dials, waits `settle`, then presses Enter and reads until the output
*ends* in a prompt or `login_timeout` passes. Only a `login:` prompt it has
just seen lets it continue: it types the username, waits for the password
prompt, and types the password. The login happens before anything else runs
on the line ({ref}`What runs, in order <session-run-order>`). With
`login: false` there is no login step; the readiness handshake that follows
is the check that a shell answers.

Anything but a `login:` prompt is an error. otto never resets a console when
it connects and never proceeds on a session it did not open: **a console that
is already logged in always fails**, even if the session left on it is otto's
own from an earlier run. Resetting the line is an operator's decision:
{doc}`../cli/host/login` covers `otto host <id> logout` and `login --force`.
The one reset otto makes on its own is after a `reboot --wait` that did not
take (below).

(console-failures)=

### Console failures

Every console error starts with `<host>: console <server>:<port>
(dial=<mode>)` (the lab's names, never a forwarded local port), then says
which state the line was in, because each has a different fix:

| The message says | What the line was doing | What to do |
|---|---|---|
| `is stuck at a password prompt` | Someone typed a username and left. | `otto host <id> logout`. |
| `is busy: the server closed the connection before any prompt — another client holds the port, or the server has no serial device behind it right now (the line is down)` | The console server allows one client and another has it (a colleague's telnet, another otto run, a stale tunnel), or the server accepted and closed at once because its serial device is gone (a USB adapter unplugged; on the bed, the socat link while its far end reboots). During `reboot --wait` this is the down phase and expected. | Find and close the other client, or wait for the device to return. |
| `is silent: no login prompt within <N>s and no bytes received` | Nothing answered Enter. | Check the port, that a getty runs on the device's serial line, and the cable. |
| `did not show a login prompt; it is likely already logged in. Seen: '…'` | A shell, or a program in it, was left running. The quote is the last 200 characters the line showed, escape sequences stripped and the password replaced by `***`; it is left out when the password holds a control character, since otto cannot be sure a terminal's echo of it is masked. During `reboot --wait` an up phase that ends here can mean the reboot did not take: see below. | Read the quote; then `otto host <id> logout` (or `login --force`). |
| `login refused for '<user>'` | After the username the line showed `login:` again, or after the password it showed a login or password prompt. | Check the host's credential. |

Rarer ones name their cause the same way: `showed no password prompt after
the username`, `closed the connection after the username` (the device or
server hung up mid-login), `lost the connection: …` (the link dropped while
otto was reading), `could not be dialled: …`, `could not tunnel to console
server …`, and `no login prompt pattern` (or `no password prompt pattern`)
when neither the host nor its OS profile supplies that regular expression.
Passwords never appear in any of them.

### One client at a time

A serial line has one shell, so otto uses one session on it:

- `run()` works, on that session. So does `exec()` (and
  `otto host <id> exec`): on a console it is a special case of `run()`, one
  command on the same session with the same exit-code handling. It starts
  from what `run()` left there (its directory, variables and shell options),
  and what it changes (a `cd`, a variable, an `exit`) does not stay
  ({ref}`shell state <exec-frame-shell-state>`). Concurrent `run()`, `exec()`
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
  is on {doc}`lab/host-fields` (the `transfer` row); a transfer asked to run
  as a user other than the one logged in is refused too.
- Every command otto issues for itself (the userland probes, a transfer's
  helper commands, the `sudo` probe) is an `exec`, so it runs on the same
  session, one at a time. A `session_setup` hook that calls the host's
  `run()`, `exec()` or file operations (`put`, `exists`, `read_file` and the
  rest) on a console host therefore waits forever for the session its own
  hook is still setting up. Use the session handle the hook is given instead.
- Calling `login()` or `logout()` on a host in the same process ends that
  host's `run()` session: both close otto's own session first, since it holds
  the line. The next `run()` connects and logs in again. A reachability probe
  (`otto host <id> probe`, `is_reachable()`, and each poll of
  `reboot(wait=True)`) does the same and then dials fresh: the link to the
  server outlives a device reboot, so only a new login shows the device is
  up. During `reboot`'s down phase every term follows this rule: each poll
  releases the line, then dials through a throwaway connection that it closes
  before the next poll, so a connection cached while the host was shutting
  down never reads it as still up. Each poll waits out the console's own
  `login_timeout` before it gives up on the line, so it can tell a login
  prompt from a shell or a silent line.

:::{admonition} When a reboot over the console did not take
:collapsible:

A poll that finds output but no `login:` (the "already logged in" failure)
reads the device as not up: shutdown and boot messages look the same as a
shell. A reboot that did not take (a soft reboot the device ignored, or a hard
one that never cut power) therefore passes the down phase at once and times
out in the up phase. When the up phase runs out, the reboot fails with
``was still at a logged-in shell <N>s after the reboot (last seen: '…') — the
reboot likely did not take; otto logged the console line out`` only when all
of these hold:

- every up-phase poll found output and no `login:`, all ending on the same
  last line (the shell's prompt; a boot log's last line changes between
  polls);
- no down-phase poll found anything other than a shell (busy, silent,
  undialable, cut by its bound and so on); and
- that prompt is the last line of the first down-phase poll that found output
  and no `login:`.

With `--down-timeout 0` there is no down phase: the first condition decides,
and it needs at least two up-phase polls. A line that answers every poll with
only whitespace counts as a shell with an empty prompt, so it can give "did
not take" too. In every other case the reboot fails with the plain `did not
become reachable`.

On "did not take", and only then, otto logs the console line out before it
returns: it runs exactly what `otto host <id> logout` runs, so the line is back
at `login:`, and the message ends with that command's outcome in parentheses.
If the reset finds the line already at `login:`, the device got there after
the last poll, so the reboot may have taken late: the reboot still fails,
saying ``the console line was already back at its login prompt when otto went
to log it out (…) — the reboot may have taken late``. If the logout fails, the
message says so instead (``otto could not log the console line out (<why>);
run `otto host <id> logout` to log it out``); the reboot's verdict stands
either way.

On `did not become reachable` otto types nothing into the line: it may be
showing boot output, an `(initramfs)` shell or a bootloader prompt, where the
logout's Ctrl-C and Ctrl-D do harm, and telling those apart from the shell the
reboot was typed into is what the conditions above are for. Read what the line
shows before running `otto host <id> logout` yourself. The last poll of a wait
can run past `--timeout` by up to one poll's bound, and on "did not take" the
logout runs after it, within {ref}`its own bounds <host-logout>`.
:::

When otto closes the session it logs out (per `logout`), so the next client
finds `login:`, then waits for the line to go quiet before it releases it. A
`console`-term host always closes this way, whatever its telnet options say
({ref}`single-client-console`). Where otto does not log out, its close leaves
the shell on the line instead (next section).

(console-shell-outlives-session)=

### A shell that outlives otto's session

By default otto logs in when it connects to a console and logs out when it
closes, so the shell ends with otto's session. The shell stays on the line
after otto is done when otto does not log out at close:

- `logout` is `false`; or
- `login` is `false` (otto drives a shell that was already there), and no
  `session_setup` hook logged in itself. A hook can log in from a boot menu
  ({ref}`two dialects <session-landing-frame>`); then otto logs out at close as
  usual.

On such a console otto starts a child shell in the shell it finds, the
**work shell**, runs its whole session in it, and leaves it with `exit` when
the session closes. The shell that was there before, the console's own shell,
is then back as it was: its shell settings, its TAB completion, its `!`
history recall and its history settings are unchanged. (otto changes the
terminal's settings, echo and tabs, and puts them back at close.) A few of
otto's variables from its first line stay in that shell, and change no setting
({ref}`below <console-shell-otto-variables>`). A login proxy in `creds` (otto
logs in as one account, then switches to the one it runs as;
[Credentials and login proxies](host-sources.md#credentials-and-login-proxies)),
or a user switch left open, is the exception: its shell stays on the line
(below).

This applies when otto speaks `bash` or `ash` on the console, or a dialect
derived from them. otto calls a dialect a *frame*: the host's
`command_frame`, or its `landing_frame` when it has one
({ref}`two dialects <session-landing-frame>`). A Zephyr shell runs in the
shell it finds. After a `raw` landing (a boot menu that a hook drives by
hand), the work shell starts when the hook's session enters its bash frame.
`otto host <id> login` never starts a work shell: it hands you the console's
own shell ({doc}`../cli/host/login`).

**What this means for your commands.**

- **They run in a child shell.** It starts in the same directory, sees the
  exported variables and keeps the umask. It reads the startup files of an
  interactive shell that is not a login shell (`~/.bashrc`, the file `$ENV`
  names, `~/.zshrc`; not `~/.profile`). It does not see what was typed into
  the console's shell and not exported: variables, functions, aliases and
  shell options. So if you prepare a console by hand (`. ./env.sh`, then
  `login: false`), export what your commands need, or set it up in the
  shell's startup file.
- **What otto's commands set does not reach the next session.** A `cd`, an
  `export`, a `set` or a function ends with the work shell. The one exception
  is a work shell left behind (below), which the next session reuses. Put what
  every session needs in a {ref}`session_setup <per-host-session-setup>` hook
  or in the shell's startup file.
- **A console whose shell cannot start a child is refused**, as below.

Earlier releases ran these sessions in the console's own shell, which left
TAB completion and `!!` recall off there and, with `shell_history` off,
nothing recorded. A shell left that way stays that way: start a new shell
there once, for example `exec bash`.

**The refusal.** otto proves that the work shell started before it runs
anything in it. If it cannot, the open fails with a `ConsoleError`, and otto
never falls back to the console's own shell. The message begins with the
console's usual words, then `keeps its shell after otto's session
(console_options.login or logout is false), so otto runs its commands in a
work shell, a child of that shell, and`, then says what failed:

- `the shell is restricted`: the console's shell is a restricted shell
  (`rbash` or `bash -r`, `ksh -r`, `mksh -r`, a restricted `zsh`), which shows
  an `r` in its `$-`. A child it started would run unrestricted, so a command
  typed through otto could leave the restriction. otto starts none and refuses
  the open; it does not type into the restricted shell instead.
- `the shell started none`: the shell cannot start a copy of itself, it has
  no `alias` command, or the line that starts it was lost. A shell whose name
  does not end in `sh` cannot start a copy, such as a `dash` that `su -`
  started, which calls itself `-su`. The mark that proves the work shell is an
  alias, so a shell with no `alias` command is refused even where the copy
  started: BusyBox `hush`, and an `ash` built without alias support. That
  setup is not supported
  ([recorded gap](../architecture/subsystems/busybox-support.md#console-work-shell-without-alias)).
- `the child it tried to start did not answer`: the child started but never
  answered, for example because its startup file waits for input or never
  ends. That child is still on the line. otto's close typed the terminal's
  restore into it, where the program its startup file runs may have read it,
  so echo may still be off and you may not see what you type. End whatever
  its startup file waits on, type `exit` to get back to the console's own
  shell, then type `stty sane`.

The message ends with the two fixes: set `console_options.login` and
`console_options.logout` to `true`, so that otto logs in and out and its shell
ends with its session; or give the console a shell that can start a copy of
itself (for a restricted shell, one that is not restricted). The first fix
needs a login prompt on the line, which otto answers. A console where init
runs a shell straight on the line, with no `getty` or `login` in front of it,
has none, so there only the second fix works. A refused open changes no shell
setting in the console's own shell.

:::{admonition} What can be left behind or seen on such a console
:collapsible:

- **A close that did not leave the work shell.** otto types nothing at close
  when it was killed or the link dropped, when a command it ran timed out and
  is still running, or when an application shell is attached. A program still
  reading the line can also take the close line as its own input. Either way
  the work shell stays on the line, with otto's settings. Type `exit` once to
  get back to the console's own shell. If nobody does, the next otto session
  finds the work shell, reuses it, and leaves it at its close.
- **A stopped job** (Ctrl-Z, or `kill -STOP`) keeps the work shell from
  exiting, as any shell refuses to exit with a stopped job. otto kills no job.
  The work shell stays, and the next otto session reuses it. Resume the job
  (`fg`) or end it, then type `exit`. `dash` has one exception: if otto's last
  command stopped a job just before the close, dash may exit anyway. The job
  then has no shell, and the kernel's hang-up signal may end it. A job that is
  still running neither keeps the work shell nor ends with it: otto's `exit`
  first turns off bash's `checkjobs` and zsh's running-job check, which a
  startup file may have turned on.
- **A login proxy in `creds`.** Every session switches user through the proxy
  inside its work shell ({ref}`what runs, in order <session-run-order>`), and
  nothing leaves that shell at close. otto's `exit` reaches the proxy's shell,
  which is not the work shell, so it does nothing. So every otto session leaves
  two shells on the line: one for the hop, and the work shell under it. The
  next session starts inside them and adds one more of each. Type `exit` until
  you are back in the console's own shell.
- **A `switch_user` that is never switched back** leaves that user's shell
  above the work shell in the same way. Type `exit` until you are back in the
  console's own shell.
- **A `session_setup` hook that entered another dialect** (an application
  shell): otto types no `exit` into it, so the work shell stays under it.
  Leave the application, then type `exit`.
- **zsh with history suppressed** prints `locking failed for /dev/null` as the
  work shell exits. It is harmless.
- **zsh with no startup file in `HOME`** prints its new-user menu
  (`zsh-newuser-install`) in the work shell at every session. The space otto
  types first aborts the menu, no file is written, and the session goes on.
  `touch ~/.zshrc` stops the menu.
- **History of the console's own shell.** Every line otto types there starts
  with a space. A shell that ignores lines starting with a space (bash's
  `HISTCONTROL=ignorespace`, zsh's `HIST_IGNORE_SPACE`) keeps them out of its
  history. Any other shell can record the two lines that start the work
  shell. On mksh and ksh93, the work shell's first line can reach the history
  file too. That line is otto's proof that the work shell started. The same
  holds on zsh when its startup file sets `INC_APPEND_HISTORY` (or a similar
  option that writes each line as it is read).
- (console-shell-otto-variables)=
  **otto's variables.** The first line otto types, its readiness handshake
  ({ref}`per-host-session-setup`), runs in the console's own shell, so the few
  variables it sets stay there, as does `__otto_c` while a work shell runs or
  is left behind ({ref}`the list <exec-frame-shell-state>`). They change no
  setting.
- **The work shell's program.** otto starts the program that the running
  shell's name finds on `PATH`; bash is the exception, as it knows its own
  path. On a device whose shell was started as `busybox sh` while `sh` on
  `PATH` is dash, the work shell is dash.
- **Keys you type while otto's close runs** may be read by an exiting ksh or
  mksh work shell, and lost.
:::

## SFTP, SCP, FTP, Netcat

The transfer tables configure each file-transfer backend. SFTP and SCP ride
on the host's SSH connection, so connection-level tuning (port, keys,
timeouts) belongs in `ssh_options`.

```json
{
    "sftp_options": { "env": { "LANG": "C" } },
    "scp_options":  { "block_size": 65536, "preserve": true },
    "ftp_options":  { "port": 2121, "ssl": true, "socket_timeout": 30 }
}
```

### `sftp_options` fields

| Field | Type | Default | What it does |
|---|---|---|---|
| `env` | object of strings or `null` | `null` | Environment variables set in the remote SFTP process. |
| `send_env` | list of strings or `null` | `null` | Names of local environment variables forwarded to the remote SFTP process. |
| `max_concurrent_transfers` | integer (≥ 1) or `null` | `null` | Files of one transfer in flight at once, one SSH session each; `null` derives a bound that fits a default `sshd` ({ref}`transfer-channel-budget`). |
| `extra` | object | `{}` | Passed as written to asyncssh's `start_sftp_client()`. |

### `scp_options` fields

| Field | Type | Default | What it does |
|---|---|---|---|
| `preserve` | boolean | `false` | Keep each file's modification time, access time and mode. |
| `recurse` | boolean | `true` | Descend into directories. Set `false` to transfer a single file without descending. |
| `block_size` | integer (bytes) | `16384` | Chunk size; larger is faster on fast links and uses more memory. It is also the transfer's progress stride. |
| `max_concurrent_transfers` | integer (≥ 1) or `null` | `null` | As for `sftp_options`. |
| `extra` | object | `{}` | Passed as written to `asyncssh.scp()`. |

### `ftp_options` fields

| Field | Type | Default | What it does |
|---|---|---|---|
| `port` | integer | `21` | TCP port of the FTP control connection. |
| `encoding` | string | `"utf-8"` | Encoding of FTP commands and paths. |
| `ssl` | `true`, or `null` | `null` | `true` for FTPS. From Python it may also be an `ssl.SSLContext`. |
| `socket_timeout` | number (seconds) or `null` | `null` | Read and write timeout on the socket. `null` keeps aioftp's default. |
| `connection_timeout` | number (seconds) or `null` | `null` | Handshake timeout. |
| `path_timeout` | number (seconds) or `null` | `null` | Timeout of path operations such as list and stat. |
| `read_speed_limit` | integer (bytes per second) or `null` | `null` | Cap on downloads; `null` is unlimited. |
| `write_speed_limit` | integer (bytes per second) or `null` | `null` | Cap on uploads; `null` is unlimited. |
| `passive_commands` | list of strings | `["epsv", "pasv"]` | Passive-mode commands to try, in order. |
| `extra` | object | `{}` | Passed as written to `aioftp.Client()`. |

### Progress reporting

Each backend reports transfer progress at a fixed stride, the most the
progress bar may advance between two updates: 16 KiB for `sftp` and `scp`,
8 KiB for `ftp` and `nc`. Only `scp`'s follows your configuration: the
`block_size` that reaches asyncssh becomes the stride, and the field above is
the only way to set it. {ref}`The support-matrix page <matrix-progress-promises>`
lists every backend's promise and how a run measures it.

`otto host <id> probe` reports whether the FTP port answers and, when the
service listens elsewhere, prints the fragment to paste here
({doc}`../cli/host/capabilities/protocols`). Netcat has more options and
auto-detection strategies: see {ref}`nc-options-reference` below and
{doc}`../cli/host/netcat`.

(nc-options-reference)=

## `nc_options` reference

`nc_options` configures the netcat transfer backend. It has no `extra`: every
netcat setting is a field.

```json
{
    "nc_options": { "exec_name": "ncat", "port": 9500, "port_strategy": "ss" }
}
```

| Field | Type | Default | What it does |
|---|---|---|---|
| `exec_name` | string | `"nc"` | Netcat binary on both sides, such as `nc`, `ncat` or `netcat`; {doc}`which ones work <../cli/host/netcat-compatibility>`. |
| `port` | integer | `9000` | Base port; the ss/netstat/proc scans start at a random offset above it, so two otto processes scanning one host rarely choose the same port. |
| `port_strategy` | `"auto"`, `"ss"`, `"netstat"`, `"python"`, `"proc"` or `"custom"` | `"auto"` | How to find a free remote port ({doc}`../cli/host/netcat`; {ref}`measured by the probe <netcat-strategy-probe>`). |
| `port_cmd` | string or `null` | `null` | A shell command that prints a free port; used when `port_strategy` is `"custom"`. |
| `listener_check` | `"auto"`, `"ss"`, `"netstat"`, `"proc"` or `"custom"` | `"auto"` | How to check that the remote listener is ready ({doc}`../cli/host/netcat`; {ref}`measured by the probe <netcat-strategy-probe>`). |
| `listener_cmd` | string or `null` | `null` | A shell command, with `{port}` in it, that exits 0 when the port is listening; used when `listener_check` is `"custom"`. |
| `listener_timeout` | number (seconds) | `30.0` | How long otto waits for the remote listener to exit after a transfer ends. |
| `max_concurrent_transfers` | integer (≥ 1) or `null` | `null` | Files in flight at once; `null` fits a default `sshd` ({ref}`transfer-channel-budget`). |

`listener_timeout` is otto's own bound and is not passed to the remote
netcat. It caps the wait for the listener process to exit once a transfer has
ended, so a port-collision race that leaves a listener servicing someone else
surfaces as a named error instead of a hang. What ends the remote listener
itself is otto reaping it on every error path, plus the `timeout` prefix the
spawn carries; otto never passes `nc -w`.

### What a GET can fetch

The nc backend transfers **regular files**, and transfers exactly the number
of bytes the remote `stat` reports: that size is what ends otto's read,
because the spawn carries no netcat option that ends itself. A symlink is
followed and delivers its target. A directory or a device file is refused by
name: what `stat` reports for those is not what reading them delivers. procfs
and sysfs pseudo-files report a size that is not their content either
(`/proc/version` reports 0), and nothing in the remote `stat` tells them apart
from a genuinely empty file, so they are not refused: they simply arrive
empty. Use the `shell` backend for those. The default `scp` transfer has the
same limit, because the scp protocol also sends the size the remote reports:
read a pseudo-file with `exec 'cat …'` instead.

(transfer-channel-budget)=

## Concurrency and the remote channel budget

An nc transfer is not free of SSH channels just because it moves its bytes
over its own TCP connection: otto holds one channel (the `exec` session
running it) for the whole life of the remote `nc -l`, and the
listener-readiness poll takes another while it is held. A default OpenSSH
server allows `MaxSessions 10` channels per *connection* and **refuses** the
excess rather than queueing it, so an unbounded bulk transfer turns "many
files" into `open failed`, or into `remote readiness: not ready within ...`
when it is the readiness poll that loses its channel (see
{doc}`../cli/host/netcat` for the stages).

otto therefore caps the files in flight per host connection, for `nc`, `scp`
and `sftp` alike. The default comes from the OpenSSH default
(`MaxSessions 10`) less two channels of headroom for otto's own control
commands: 10 − 2 = **8 usable**.

| Backend | Channels per file | Default `max_concurrent_transfers` |
|---|---|---|
| `nc` | 2 | 8 ÷ 2 = 4 |
| `scp`, `sftp` | 1 | 4: half the usable budget, so the other half stays free for what else you run on that connection while the batch is in flight |

A `user=` transfer authenticates separately and rides its own SSH connection,
so it does not share this budget; it has one of its own. Set
`max_concurrent_transfers` on the protocol's own table when the remote `sshd`
is *not* default: raise it for a host with a raised `MaxSessions` to transfer
wider, and lower it for a host with a lowered one, which would otherwise lose
files. otto cannot read the server's setting, so this is the only way to tell
it.

```json
{
    "nc_options": { "max_concurrent_transfers": 12 },
    "scp_options": { "max_concurrent_transfers": 8 }
}
```

(reboot-options-reference)=

## `reboot_options` reference

`reboot_options` bounds the waits of `reboot(wait=True)` on every host family
(Unix, local, docker and embedded). It names no protocol.

| Field | Type | Default | Bound | What it does |
|---|---|---|---|---|
| `timeout` | number (seconds) | `600` | `> 0`, finite | The whole wait: down, up and recovery together. |
| `down_timeout` | number (seconds) | `120` | `>= 0`, finite | How long to wait for the host to go down. `0` skips the down phase. |
| `poll_interval` | number (seconds) | `2` | `>= 0`, finite | Pause between probes. |

A value that breaks a bound is refused when the lab entry or the
`[host_preferences]` table is read, naming the field. The values resolve
through the layers at the top of this page, key by key, so a host that sets
only `down_timeout` still gets `timeout` from a preference. The last word is
the `reboot` verb's own flag or keyword:

::::{md-tab-set}
:::{md-tab-item} lab.json
```json
{
    "reboot_options": { "timeout": 300, "down_timeout": 30 }
}
```
:::
:::{md-tab-item} settings.toml
```toml
[host_preferences."dut-.*".reboot_options]
poll_interval = 5
```
:::
:::{md-tab-item} CLI
```console
$ otto --lab bed host dut1 reboot --wait --timeout 900 --down-timeout 0
```
:::
:::{md-tab-item} Python
```python
from otto.host.options import RebootOptions

dut = get_host("dut1", reboot_options=RebootOptions(timeout=900.0))
await dut.reboot(wait=True, down_timeout=0)
```
:::
::::

## `userland_options` reference

`userland_options` names no protocol: it declares facts about the *device*
(which elevation mechanism it has, which `timeout` convention its applet
speaks) that otto otherwise probes for in each command that needs them. Every
field defaults to `null`, which means "probe it". `otto host <id> probe`
prints the table ready to paste ({doc}`lab/probing-hosts`,
{ref}`userland-capabilities`).

```json
{
    "userland_options": {
        "elevation": "su",
        "timeout_style": "dash-t",
        "applet_base64": "absent",
        "version": "BusyBox v1.27.2"
    }
}
```

| Field | Values | What it declares |
|---|---|---|
| `elevation` | `"sudo"`, `"su"`, `"none"` | How the device elevates to root. |
| `sudo_form` | `"shell"`, `"validate"` | How an `exec(sudo=True)` typed into a shell session elevates under sudo: `"shell"` runs the whole command in the login's shell with one sudo call; `"validate"` checks the password with `sudo -S -v`, then runs `sudo -n <cmd>`, which elevates only the first simple command. Used only when `elevation` resolves to `"sudo"`; `run(sudo=True)` does not read it. |
| `base64_flag` | `"-d"`, `"--decode"`, `"absent"` | The decode flag of `base64`, or that it is missing. BusyBox accepts only `-d`. |
| `stat_size` | `"stat"`, `"wc"`, `"absent"` | How to read a file's size: `stat -c %s`, or `wc -c`. |
| `checksum` | `"md5sum"`, `"absent"` | Whether `md5sum` is there to verify a `shell` transfer. Without it, sizes are compared. |
| `timeout_style` | `"coreutils"`, `"dash-t"`, `"absent"` | How `timeout` takes its duration: `timeout SECS PROG`, or BusyBox's older `timeout -t SECS PROG`. |
| `applet_base64` | `"present"`, `"absent"` | Whether a `base64` command exists. |
| `applet_nc` | `"present"`, `"absent"` | Whether a command named `nc` exists. The `nc` transfer runs `nc_options.exec_name`, which this does not check. |
| `applet_poweroff` | `"present"`, `"absent"` | Whether `poweroff` exists. |
| `applet_scp` | `"present"`, `"absent"` | Whether a remote `scp` binary exists, which the legacy SCP protocol needs. |
| `applet_shutdown` | `"present"`, `"absent"` | Whether `shutdown` exists. Read before `applet_poweroff` to choose how `shutdown()` powers off. |
| `applet_uudecode` | `"present"`, `"absent"` | Whether `uudecode` exists. |
| `applet_uuencode` | `"present"`, `"absent"` | Whether `uuencode` exists. |
| `version` | string | The userland's version, for documentation and profile selection only; it never changes behavior. |

A value outside its list, or an unknown field such as a misspelled
`applet_*`, is refused when the lab is read:

```text
userland_options.elevation
  Input should be 'sudo', 'su' or 'none'
```

A `shell_dialect` key is refused with the fix: the dialect is now the host's
`command_frame`. `userland_options` layers exactly like the protocol tables,
per-call override included.

(per-host-snmp)=

## SNMP monitoring block

A host that exposes metrics over SNMP rather than a shell carries an `snmp`
block ({class}`~otto.host.options.SnmpOptions`) instead of, or alongside, the
transport tables. A host with an `snmp` block is monitored over SNMP instead
of by running shell commands, which is how otto reads an embedded target's
metrics without competing for its one shell session.

```json
{
    "snmp": {
        "oids": ["1.3.6.1.2.1.1.3.0"],
        "community": "lab",
        "port": 1161
    }
}
```

| Field | Type | Default | What it does |
|---|---|---|---|
| `oids` | list of strings | `[]` | The OIDs read on each poll. |
| `community` | string | `"public"` | The SNMP v2c community string. |
| `port` | integer | `161` | UDP port of the agent, or of a relay standing in for it. |
| `version` | `"1"` or `"2c"` | `"2c"` | The SNMP version. |
| `address` | string or `null` | `null` | Where otto sends SNMP requests; `null` uses the host's own `ip`. Set it when the agent is reached elsewhere, such as at a relay or a named interface of the host. |

The full reference and a worked example are under
[SNMP monitoring](lab/snmp.md#snmp-monitoring) in the lab schema; see
{doc}`../cli/monitor/metrics` for what `otto monitor` does with the readings.

(per-host-init-timeout)=

## Shell readiness timeout

Every shell otto opens on a Unix host must answer a readiness probe before
otto sends it a command: the session behind `run`, the named sessions of
`open_session`, the shells `exec` uses, and the landing shell of an
`otto login` on a host with a `session_setup` hook. If no answer comes back in
time, the open fails with `shell never became ready after open`.

`init_timeout` sets that deadline in seconds, a number greater than 0; leave
it out for the default, 10.

```json
{
    "ip": "10.10.200.12",
    "creds": [{ "login": "admin", "password": "secret" }],
    "init_timeout": 30
}
```

- **When the clock starts.** Once the connection is up: over SSH when the
  channel opens, over telnet when the password has been sent. So on a telnet
  host it has to cover the login itself, the message of the day and the
  shell's startup files.
- **When to raise it.** For a host whose login is slow, or for a lab where the
  machine running otto is heavily loaded. To pick a value, time a manual
  telnet login on that host, from the password to the prompt, and allow a few
  times that.
- **For every host at once.** When the machine running otto is slow, so every
  host needs the same room, set `OTTO_INIT_TIMEOUT` (seconds) in the
  environment instead. It replaces the default (10 s here, 15 s on an embedded
  host) for every host without its own `init_timeout`, which still wins. An
  empty value counts as unset; any other value must be a finite number greater
  than 0, and otto refuses anything else before it connects, naming the
  variable. For the test suite on a slow machine, see
  {ref}`the contributing guide <slower-machines>`.
- **For a class of hosts.** Like `shell_history`, `init_timeout` can be
  defaulted from an `[os_profiles.<name>]` block.

```console
$ OTTO_INIT_TIMEOUT=25 otto --lab bed test
```

For the sessions otto opens for its own commands (all of the above but the
`otto login` landing shell), two more things hold. On a telnet host that is
not a console, the message ends with `Seen: '…'`: the last 200 characters the
device sent, otto's own probe lines left out, scrubbed as a console's quote is
({ref}`console failures <console-failures>`). A `Login incorrect` there means
the login was refused. And a failed open retries once, on a fresh connection,
after a 2 s pause, and fails if the second attempt does too. Three opens are
not retried: one on a console whose login has already typed the password; any
open on a telnet host with `single_client_console`, where a failed open nearly
always means another client holds the line; and a named or pooled session's on
a `console` host, whose one slot the host's own session may hold.

A higher value costs nothing when the shell answers quickly. It changes how
long a telnet login that never yields a shell (a wrong password, for example)
takes to fail: for each open that retries, two connection attempts, each up to
the deadline plus the time to connect, and the 2 s pause between them.
`otto host survey` sizes each login check from this, so it still reports such
a host as `login-failed`. The survey has 90 s for the whole host, though, so a
large value leaves its later checks less of that time, and those can report
`survey budget exhausted`. A command's own timeout starts once the shell is
ready, so it never cuts an open short; the exception is tunnel discovery's
30 s check that a container host is running, which runs a command on the
parent host and so includes opening the parent's shell when it needs one.

(per-host-shell-history)=

## Shell history

otto drives a Unix host through a persistent interactive shell, so without
intervention every command it runs is appended to that host's shell history,
burying a person's own history under automation traffic on a shared lab box.

By default otto suppresses this: on each shell it opens, it neutralizes
`HISTFILE` before running anything, so nothing it does reaches
`~/.bash_history`. Set `shell_history` to `true` on a host where otto's
commands *should* stay visible in the shell's own history, such as an audited
box where the history file is the record of what touched it. History expansion
(`!word`) is off whatever this field says
({ref}`what otto sets in a shell it drives <per-host-session-setup>`).

::::{md-tab-set}
:::{md-tab-item} lab.json
```json
{
    "ip": "10.10.200.12",
    "creds": [{ "login": "admin", "password": "secret" }],
    "shell_history": true
}
```
:::
:::{md-tab-item} settings.toml (OS profile)
```toml
[os_profiles.audited]
base = "unix"
shell_history = true
```
:::
::::

A host's own `lab.json` value overrides its profile's. `[host_preferences]`
does not take `shell_history`.

What suppression covers, and what it does not:

| Path | Suppressed? |
|------|-------------|
| SSH and telnet sessions (`host.run`, named sessions, application shells) | yes |
| Shells entered through a login proxy (`switch_user`, `as_user`) | yes; `su` starts a fresh shell that reads its startup files again, so it is applied again there |
| `host.exec(...)` on a session without a terminal | not needed: its shell reads a pipe, is not interactive, and keeps no history at all; an `exec` on a session with a terminal is covered by the first row |
| Local host commands | not needed: not interactive |
| `otto login` | **no**: see the note below |
| A console shell that stays alive after otto's session closes | yes, in the work shell otto runs its session in; the console's own shell keeps its history settings, though it can record the lines that start the work shell ({ref}`a shell that outlives otto's session <console-shell-outlives-session>`) |
| Embedded and Zephyr targets | not applicable: their shell history is a ring buffer in memory, never a file |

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
merely unsuppressed. To suppress history yourself (in a `session_setup` hook,
say), unset `HISTFILE`; never set `HISTSIZE=0`, which makes bash overwrite the
history file at exit.

(per-host-session-setup)=

## Session setup

A host that needs more than a login before its shell is fit to use names a
**session setup**: a registered async callable that runs once per shell
session, after otto's readiness handshake and after every login-proxy hop,
with a real session handle.

```json
{
    "ip": "10.10.200.11",
    "creds": [{ "login": "vagrant", "password": "vagrant" }],
    "session_setup": { "type": "provision-app", "env": "lab" }
}
```

A string selects the hook by name; an object names it in `type` and hands
every other key to the hook as `ctx.params`. The hook itself is project code,
registered from an `init` module: {doc}`../extend/extending-backends` has the
contract and a registration you can copy, and the bed case study's
{doc}`../developing/bed-case-study/customizations` page walks through three.

An alias that the shell's startup files or a session-setup hook defines
reaches your own `run()` and `exec()` wherever the shell expands aliases, and
not otto's own commands ({ref}`with the limits listed there <otto-own-exec>`).

### What otto types first

Without a hook, otto types one line of its own into every shell it opens, the
readiness handshake, and nothing else. On bash it reads (every `stty`
silenced with `2>/dev/null`):

```text
__otto_probe=READY__; __otto_echo=; stty -echo || __otto_echo=E; case : in *) stty tab0 iexten || :;; esac; echo; printf %sX\\r\\nY\\nZ\\rW\\tT\\012 $__otto_echo || :; unset __otto_echo; __otto_base=$(stty -g) || __otto_base=; __otto_e=; __otto_tty=; echo __OTTO_<id>_$__otto_probe
```

On a bash-family shell this line sets how the shell reads a command otto
types: `!` is literal, `#` starts a comment, and on bash, zsh and mksh a TAB is
a character, never completion. otto types each TAB after a Ctrl-V, and
`iexten` (set by the same `stty` as `tab0`) lets the terminal itself consume
that Ctrl-V where the shell has no line editor (a BusyBox console's terminal
can have it off), so the TAB arrives as one byte. On Unix hosts it also
suppresses history ({ref}`per-host-shell-history`).

- `__otto_base` keeps the terminal's settings as otto left them, which a
  pooled `exec` puts back after its command ({ref}`the exec frame <exec-frame>`);
  it is empty where `stty -g` cannot read them, and then nothing is put back.
- `__otto_echo` and `__otto_probe` are unset on the same line; the exec
  frame's variables stay ({ref}`the full list <exec-frame-shell-state>`).
- The `printf` is the calibration line: how its known bytes come back shows
  how the session's terminal translates line endings, which lets otto return a
  command's output exactly
  ({ref}`what a command's output holds <command-output-contract>`), and an `E`
  before its `X` shows that `stty -echo` did not take.

The handshake costs no extra round trip, and a target without `printf` or
`stty` still completes it, `set -e` included. The line holds the end of its
marker in a variable that its first statement sets, so a line cut short by a
login that flushes a console's input prints only half the marker, and otto
sends it again whole. On a console whose shell outlives otto's session, the
handshake goes first into the console's own shell without the reading
settings, then otto starts a work shell, proves it, and types the whole
handshake again there ({ref}`console-shell-outlives-session`).

(session-run-order)=

### What runs, in order

1. Transport hops (`hop`), then the connection lands.
2. The console login (term `console` only): from a `login:` prompt otto
   observed, never otherwise ([Console](#console)).
3. The readiness handshake, in the **landing** dialect. On a console whose
   shell outlives the session, the first handshake in a bash-family dialect
   also starts the work shell (or, after a raw landing, frame entry in step 6
   does), and the rest of the session runs in it
   ({ref}`console-shell-outlives-session`).
4. Every login-proxy hop (`creds` with `proxy`), with its identity proved.
5. The hook, over a session framed in the landing dialect.
6. **Frame entry**: the `command_frame`'s own handshake, in whatever shell the
   hook left. This runs after every hook, unconditionally, and is the
   confirmation that the shell is fit to use.

The hook runs on the persistent default session, on every named session, on
the pooled sessions `exec` uses on a hooked Unix host, and on the interactive
`otto host <id> login` bridge before you get the prompt. It does not run on
`as_user` or `switch_user` (identity changes inside a session that is already
set up) or under a dry run (no session opens). A pooled session for
`exec(user=...)` is opened as that user before its hook runs, so the hook sets
it up as them (`SetupContext.user` names them); see
{ref}`the exec pool <host-exec-pool>`.

A hook types through the session handle it receives. A call back into its own
host (`host.run()`, `host.exec()`, `host.send()` and the rest), or into any
host still opening above it, is refused while the session opens; so is a hook
that leaves a pooled session as someone other than its user
({ref}`why <session-setup-reentry>`).

(session-landing-frame)=

### Two dialects: `landing_frame`

When the shell otto lands in is not the shell `command_frame` describes (a
Linux login shell in front of a vendor CLI, a `python3` REPL, a boot menu in
front of a Zephyr shell), declare the landing dialect too:

```json
{
    "ip": "10.10.200.11",
    "creds": [{ "login": "vagrant", "password": "vagrant" }],
    "landing_frame": "bash",
    "command_frame": "pyrepl",
    "session_setup": "enter-python"
}
```

The handshake and the hops run in the landing dialect; the hook's `run()` is
framed in it too, until the hook calls `enter_frame()` or returns; then frame
entry runs the `command_frame`'s handshake. `landing_frame` is valid only with
`session_setup`, and a host whose `creds` include a proxied entry must land in
a bash-family dialect (the hop identity probe is bash).

`"raw"` is the landing for a console that answers no frame at all: no
handshake is sent, the hook works with `send` and `expect` alone (`run()`
refuses until `enter_frame()`), and frame entry still confirms the target.
`command_frame: "raw"` is refused: raw is a landing, never a destination.

A console whose line must be driven through a boot menu before Linux reaches
`login:` declares `console_options.login: false`, so the transport does not
try to log in, and lands raw; its hook calls `await session.console_login()`
once the prompt is in sight. That runs the same login and raises the same
{ref}`failures <console-failures>` as the transport would, once per session: a
second call, or a call on a console whose transport already logged in
(`login: true`), fails with `is already logged in by this connection`. On any
other term it is refused with an error naming the host.

### What a two-dialect host can do

| Verb | On a two-dialect host |
|------|-----------------------|
| `run`, `send`/`expect`, named sessions, application shells, `login` | work; every session ends in the application and speaks its dialect |
| `exec` | works: each pooled session runs the hook and enters the application on its own |
| `put`/`get` over `sftp`/`scp` | work: they are transport-level and land on the host the application runs on; whether the application sees the files is the project's concern |
| `run(sudo=True)`, `read_file`/`write_file`, `lsmod`, `shutdown`, `reboot(wait=True)`, the `shell` and `nc` transfer backends | unavailable: they assume a POSIX shell at the far end of `exec`, which is how otto resolves the host's userland |

`SshOptions.post_connect` ({doc}`../extend/connection-options`) is a different
thing: it runs against the SSH *connection* (port forwards, X11) and never
touches a shell.

## Per-host toolchain

A host can name the `gcov` and `lcov` binaries otto uses for its coverage
reports in a `toolchain` object; the fields and examples are on
{doc}`lab/coverage-toolchain`, and {ref}`coverage-gcov-resolution` gives the
order otto uses to pick a host's `gcov` when that object does not name one.
