# Connection options

*How-to guide.*

Tune how otto connects over each protocol, with recipes for a non-standard SSH
port, host-key checking, port forwards, FTPS, SCP block size, telnet window
resizing and one-off overrides from Python. For every field that each options
table takes in `lab.json`, see {doc}`../configuration/host-options`.

Each protocol otto speaks (SSH, telnet, SFTP, SCP, FTP and netcat) has its own
options class in {mod}`otto.host.options`: `SshOptions`, `TelnetOptions`,
`SftpOptions`, `ScpOptions`, `FtpOptions` and `NcOptions`. A default-built
options object matches how otto connects when nothing is configured, so adding
one to a host never changes how it connects until you set a field.

## Where options come from

otto builds a host's options from four layers, lowest to highest:

1. **The class defaults** in `otto.host.options`: what you get when nothing
   else is set.
2. **The host's own entry** in `lab.json`, under the matching `*_options`
   table: what the lab says this host needs.
3. **Project preferences** in `.otto/settings.toml`, under
   `[host_preferences."<selector>".<protocol>_options]`, applied to every host
   whose id matches the selector. These values **win over** the host's own
   `lab.json` values. Use them for conventions that the whole project shares.
4. **One-off overrides** that you pass to `get_host()` or `all_hosts()` in
   Python. They last for that one lookup and never change the lab. Use them for
   tuning a single test.

Layers 1 to 3 merge key by key, so each layer changes only the fields it sets.
Layer 4 **replaces** the whole `*_options` object on the host it returns, so
you build the complete options object you want
({ref}`per-call-overrides`).

## Set options for every host in a project

When every host in a project needs the same few changes (a longer SSH connect
timeout, a wider telnet window, another `nc` binary), set them once in
`.otto/settings.toml` under `[host_preferences]`, and keep `lab.json` for what
is really different per host.

The selector is a Python regular expression matched against the host **id**:
`".*"` applies to every host. The option tables under a selector win over the
values in `lab.json`, key by key:

```toml
# .otto/settings.toml

[host_preferences.".*"]
ssh_options = { connect_timeout = 5.0, keepalive_interval = 30 }
telnet_options = { cols = 200 }
nc_options = { exec_name = "ncat", port_strategy = "proc" }

# A narrower selector overlays one group of hosts.
[host_preferences."router.*"]
telnet_options = { port = 9023 }
```

A host that sets only `port` in `lab.json` still gets `connect_timeout` from
the project preference:

```json
{
    "name": "router",
    "labs": ["wan"],
    "hosts": [
        {
            "ip": "10.10.200.20",
            "creds": [{ "login": "admin", "password": "secret" }],
            "ssh_options": { "port": 2222 }
        }
    ]
}
```

The resulting `SshOptions` for this host has `port=2222`,
`connect_timeout=5.0` and `keepalive_interval=30`.

When several projects are loaded together (through `OTTOPATH`), their
`[host_preferences]` are applied in the order the projects are listed, so later
projects overlay earlier ones. Within one project, selectors apply in the order
they are written, and a later selector wins on the same key. One project can
hold the shared conventions and others overlay it.

```{note}
The older `[host_defaults]` table has been removed. Move its option tables
under `[host_preferences."<selector>".<protocol>_options]`.
```

## Connect SSH on a non-standard port

::::{md-tab-set}
:::{md-tab-item} Python
```{doctest}
>>> from otto.host import Element, UnixHost
>>> from otto.host.login_proxy import Cred
>>> from otto.host.options import SshOptions
>>> host = UnixHost(
...     ip='10.10.200.12',
...     creds=[Cred(login='admin', password='secret')],
...     element=Element(name='lab'),
...     ssh_options=SshOptions(port=2222),
... )
>>> host.ssh_options.port
2222
```
:::
:::{md-tab-item} lab.json
The constructor's `Element` carries the element's `name`; the rest is its one
host entry:

```json
{
    "name": "lab",
    "labs": ["wan"],
    "hosts": [
        {
            "ip": "10.10.200.12",
            "creds": [{ "login": "admin", "password": "secret" }],
            "ssh_options": { "port": 2222 }
        }
    ]
}
```
:::
::::

## Turn off host-key checking for a lab host

otto checks SSH host keys by default, against `~/.ssh/known_hosts`, keyed by
host id rather than by address ({ref}`host-key-settings` shows the `lab.json`
and `settings.toml` forms). To turn the check off for one host from Python:

```python
from otto.host.options import SshOptions

ssh_options = SshOptions(verify_host_key=False)
```

To keep checking a host whose key changed on purpose, remove its old entry
instead ({ref}`forget-key`).

## Forward a local port through a host

Open a tunnel to an internal web service every time the SSH connection to a
host opens:

::::{md-tab-set}
:::{md-tab-item} Python
```{doctest}
>>> from otto.host.options import LocalPortForward, SshOptions
>>> ssh_options = SshOptions(
...     local_forwards=[
...         LocalPortForward(
...             listen_host='localhost', listen_port=8080,
...             dest_host='web.internal', dest_port=80,
...         ),
...     ],
... )
>>> ssh_options.local_forwards[0].dest_port
80
```
:::
:::{md-tab-item} lab.json
`local_forwards`, `remote_forwards` and `socks_forwards` are lists of plain
objects whose keys match the forward's fields. This is one entry of an
element's `hosts` array:

```json
{
    "ip": "10.10.200.12",
    "creds": [{ "login": "admin", "password": "secret" }],
    "ssh_options": {
        "local_forwards": [
            {
                "listen_host": "localhost", "listen_port": 8080,
                "dest_host": "web.internal", "dest_port": 80
            }
        ],
        "remote_forwards": [
            {
                "listen_host": "", "listen_port": 9000,
                "dest_host": "localhost", "dest_port": 22
            }
        ],
        "socks_forwards": [
            { "listen_host": "localhost", "listen_port": 1080 }
        ]
    }
}
```
:::
::::

Once any session on this host opens, `curl localhost:8080` on your machine
reaches `web.internal:80` through the host. otto opens each forward when the
SSH connection is established; the forwards last as long as the connection and
close with the host.

## Use FTPS instead of plain FTP

Pass an `ssl.SSLContext` as `ssl` to choose exactly how the server's
certificate is checked:

```{doctest}
>>> import ssl
>>> from otto.host.options import FtpOptions
>>> ctx = ssl.create_default_context()
>>> ftp_options = FtpOptions(ssl=ctx, port=990)
>>> ftp_options.port
990
```

`ssl=True` asks for TLS with Python's default context
(`ssl.create_default_context()`), which verifies the server against the
certificate authorities your machine trusts. For a lab server with a
self-signed certificate, build a context that trusts that certificate and pass
it instead:

```python
import ssl

from otto.host.options import FtpOptions

ftp_options = FtpOptions(ssl=True)  # verify against the machine's trusted CAs

lab_ctx = ssl.create_default_context(cafile="lab-ftp-server.pem")
lab_ftp_options = FtpOptions(ssl=lab_ctx, port=990)  # trust the lab's own certificate
```

## Tune the SCP block size for slow links

The default block size of 16 KiB suits most links. On a link with high
latency or very high bandwidth, a larger block size is measurably faster:

```{doctest}
>>> from otto.host.options import ScpOptions
>>> ScpOptions(block_size=262144).block_size  # 256 KiB
262144
```

## Resize a telnet window with your terminal

An interactive telnet session can pass your terminal's size changes on to the
device, as SSH does. With `auto_window_resize=True` and a terminal on standard
input, otto sends the new size to the device every time you resize your
window, so full-screen programs there redraw to fit:

```{doctest}
>>> from otto.host.options import TelnetOptions
>>> TelnetOptions(auto_window_resize=True).auto_window_resize
True
```

Leave it off (the default) for automated runs, so captured output stays the
same whatever the width of the terminal otto runs in.

(per-call-overrides)=

## Per-call overrides on `get_host()` / `all_hosts()`

For a change that should last only for one lookup, such as a single test that
connects on another port or a run with a tighter timeout, pass an
`*_options=` keyword to `get_host()` or `all_hosts()` instead of editing the
lab:

```python
from otto.host.options import SshOptions, TelnetOptions
from otto.lab import all_hosts, get_host

# One host with a one-off SSH override.
host = get_host(
    "router1",
    ssh_options=SshOptions(port=9999, connect_timeout=2.0),
)

# Every host all_hosts() yields, with a wider telnet window.
for h in all_hosts(telnet_options=TelnetOptions(cols=300)):
    ...
```

The keywords are `ssh_options`, `telnet_options`, `sftp_options`,
`scp_options`, `ftp_options`, `nc_options`, `userland_options` and
`reboot_options`, plus `term` and `transfer`, which switch the protocol the
host uses for commands and for file transfers.

The host you get back is a fresh copy of the stored host, built with your
options: it opens its own connection on first use, and the stored host, with
any connection it already owns, is left alone. A keyword that does not apply
to a host is dropped for that host; for example, `ssh_options` is ignored for
an embedded board, which only has `telnet_options`. Without any override,
`get_host()` returns the stored host itself, so `get_host("x") is
get_host("x")` holds.

`do_for_all_hosts()` and `run_on_all_hosts()` take the same keywords:

```python
from otto.host.options import SshOptions
from otto.lab import run_on_all_hosts

results = await run_on_all_hosts(
    "uname -a",
    ssh_options=SshOptions(connect_timeout=10.0),
)
```

```{note}
An override **replaces** the whole `*_options` object on the copy it returns.
To keep some of the stored or project values, build the complete `SshOptions`
(or other options object) you want: there is no key-by-key merge at this
layer.
```

### Overrides and hop hosts

`UnixHost.hop` names another lab host, by host id, to use as an SSH jump host:
connections to the target are tunnelled through the hop's SSH connection, and
file transfers ride the same tunnel. Hops chain: when the hop host declares a
`hop` of its own, the whole chain is tunnelled, from the outermost hop in, and
a circular chain is refused. See
{doc}`Connections in the host guide <../cli/host/connections>` for details.

otto looks up hop hosts itself, through `get_host()`. An override that you pass
for the target host does **not** reach its hops.

## Run your own code after an SSH connection opens

For anything that is neither a keyword of `asyncssh.connect()` nor a standard
port forward, such as a UNIX-socket forward, X11 or a custom subsystem, build
the `SshOptions` in Python and give it a `post_connect` coroutine:

```python
from asyncssh import SSHClientConnection

from otto.host.options import SshOptions


async def setup(conn: SSHClientConnection) -> None:
    await conn.forward_local_path("/tmp/docker.sock", "/var/run/docker.sock")


ssh_options = SshOptions(post_connect=setup)
```

The hook runs on each newly opened connection, right after the forwards are
applied and before any session uses the connection. A function cannot be
written in JSON, so a host that needs the hook is built in Python rather than
loaded from `lab.json`.

Any other keyword of `asyncssh.connect()` goes in `extra`, which otto passes
on as given, for example `SshOptions(extra={"proxy_command": "corkscrew ..."})`.
A key that names a field of `SshOptions`, or `password`, `passphrase`,
`host_key_alias` or `client_factory`, is refused when the options are built:
passwords come from the host's creds, and a key passphrase from `passphrase`.

`post_connect` works on the SSH *connection* and never touches a shell. Setup
that belongs in the shell, such as an `export` or entering an application, is a
{ref}`session setup <per-host-session-setup>`.
