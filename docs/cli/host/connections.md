# Connection control

*Reference.*

The `otto host` options that change how otto reaches a host for one
invocation: `--hop` through an SSH jump host, and `--term` and `--transfer`
for another protocol. For lasting connection settings in `lab.json`, see
{doc}`../../configuration/host-options`.

All three are options of the `otto host` group, so they go after `host` and
apply to whichever verb follows:

```text
otto [GLOBAL OPTIONS] host [--hop ID] [--term TYPE] [--transfer TYPE] HOST_ID VERB ...
```

| Option | Values | Default | Description |
| ------ | ------ | ------- | ----------- |
| `--hop ID` | any host ID in the loaded lab | the host's `hop` field | Reach the target through this host as an SSH jump host. |
| `--term TYPE` | a name in the host's `valid_terms` | the host's `term` | Use this terminal protocol for this invocation. |
| `--transfer TYPE` | a name in the host's `valid_transfers` | the host's `transfer` | Use this file transfer protocol for this invocation. |

## Reaching hosts through hops

A *hop* is an intermediate host that otto connects to first and tunnels
through to reach the target, the way `ssh -J` does. Use `--hop` to choose the
last hop before the target for one invocation:

```console
$ otto --lab bench1 host --hop jumpbox target-seed exec "uname -a"
```

The hop host must speak SSH. The target can use SSH or Telnet: otto tunnels
the connection through the hop either way. The `console` term is the exception.
It reaches a console *server*, through that server's own hop chain, so the
target's `hop` field and `--hop` do not apply to it ({ref}`console-term`).

`--hop` works with every verb:

```console
$ otto --lab bench1 host --hop jumpbox target-seed put firmware.bin /tmp
$ otto --lab bench1 host --hop jumpbox target-seed get /var/log/syslog ./logs
$ otto --lab bench1 host --hop jumpbox target-seed login
```

### Hop chains

When the hop host has a `hop` of its own, otto builds a chain of tunnels,
`otto -> hop1 -> hop2 -> ... -> target`. A chain that leads back to a host
already in it is refused when otto connects, with
`Circular hop detected: '<id>' already in chain [...]`.

The `--hop` host need not be in your run's scope: any host in the loaded lab
can be a hop. Its reservation is still checked
([Which hosts you can name](index.md#which-hosts-you-can-name)). How a hop's SSH
host key is checked, and how to clear one that changed, is in
{ref}`host-key-settings` and {ref}`forget-key`.

### A lasting hop

To route a host through a hop every time, set the `hop` field on its entry in
`lab.json` ({doc}`../../configuration/lab-config` has the full schema):

```json
{
    "ip": "10.10.200.12",
    "board": "seed",
    "hop": "jumpbox-seed",
    "creds": [{ "login": "admin", "password": "secret" }]
}
```

`--hop` replaces that field for one invocation.

### File transfers through hops

Every file transfer protocol works through SSH hops:

| Protocol | How it crosses the hop |
| -------- | ---------------------- |
| SCP | Runs over the tunnelled SSH connection; no port forwarding is needed. |
| SFTP | Runs as a subsystem of the tunnelled SSH connection. |
| FTP | The control port and the passive-mode data ports are forwarded through the tunnel automatically. |
| Netcat | Uses SSH port forwarding; see {doc}`netcat`. |

Embedded hosts that use the `console` transfer are hop-capable too: the Telnet
console session is tunnelled through the SSH hop like any other Telnet
connection. {doc}`embedded` has a worked example.

## Overriding the protocol for one invocation

Use `--term` to change the terminal protocol and `--transfer` to change the
file transfer protocol for a single invocation, without editing `lab.json`:

```console
$ otto --lab bench1 host --term telnet router1 exec "show version"
$ otto --lab bench1 host --transfer sftp router1 put firmware.bin /tmp
```

The two combine, and combine with `--hop`:

```console
$ otto --lab bench1 host --term telnet --transfer ftp router1 put config.txt /etc
$ otto --lab bench1 host --hop jumpbox --transfer sftp router1 get /var/log/syslog ./logs
```

The override lasts for this invocation only. To make the change permanent,
set the host's `term` or `transfer` field in `lab.json`.

### Accepted values

The built-in protocols are:

| Host family | `--term` | `--transfer` |
| ----------- | -------- | ------------ |
| Unix | `ssh`, `telnet`, `console` | `scp`, `sftp`, `ftp`, `nc`, `shell` |
| Embedded | `telnet`, `console` | `console` (`tftp` is registered but not implemented) |

The value must also be in the host's own menu, its `valid_terms` or
`valid_transfers` field in `lab.json` ({doc}`../../configuration/lab-config`).
A value outside the menu is a usage error, exit 2:

```console
$ otto --lab example_lab host --transfer ftp example-device exec true
╭─ Error ──────────────────────────────────────────────────────────────────────────────────────────╮
│ Invalid value for --transfer: transfer 'ftp' is not in this host's transfer menu ['scp', 'sftp'] │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

A project can register additional backends with `register_term_backend` and
`register_transfer_backend` ({doc}`../../extend/extending-backends`). To select
one, list it in the host's menu. A project's term backends complete at the
prompt exactly as the built-in ones do:

```{raw} html
:file: ../../_static/generated/termynal/complete-term-backends.html
```

`--transfer` completes only to backends that serve unix hosts.

### The `console` term

`console` reaches the device's serial console through a Telnet server on
another lab host, named with its port in the host's `console_options`.
`dial: "ssh"` (the default) tunnels into that server, and `dial: "direct"`
connects to its address. {ref}`console-term` is the reference: what the term is
for, both dial modes, its options and its errors.

A console serves one client at a time, so `exec` runs its command on that one
session, one call at a time, and `nc` cannot run over it. `--term console`
alone on a host whose transfer is `nc` therefore switches to the next transfer
in the host's `valid_transfers` order (it does not consult
`[host_preferences]`). Add `--transfer` to choose one yourself:

```console
$ otto --lab bench1 host --term console --transfer scp router1 put app.bin /tmp
```

## See also

- {doc}`../../configuration/host-options`: per-protocol settings.
- {doc}`netcat`: the netcat transfer backend.
- {doc}`embedded`: transfers on embedded hosts.
- {doc}`index`: every `otto host` option.
