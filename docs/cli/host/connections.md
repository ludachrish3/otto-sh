# Connection control

*Reference.*

The flags that change how otto reaches a host for one invocation: `--hop`
through SSH jump hosts, and `--term` and `--transfer` for another protocol.
For persistent connection tuning in `lab.json`, see
{doc}`../../configuration/host-options`.

## Reaching hosts through hops

To change the final hop before a target host, use `--hop` to choose an
intermediate SSH jump host:

```bash
otto --lab my_lab host --hop jumpbox target-seed exec "uname -a"
```

The hop host must support SSH. The target host can use SSH or telnet --
otto tunnels the connection through the hop automatically. The `console`
term is the exception: it reaches a console *server*, through that
server's own hop chain, so the target's `hop` (and `--hop`) does not
apply to it ({ref}`console-term`).

Hops can be chained: if the hop host itself has a `hop` configured,
otto builds a recursive tunnel chain
(`otto -> hop1 -> hop2 -> ... -> target`).  Circular references are
detected and rejected at connection time.

How a hop's SSH host key is checked, and how to clear one that changed,
is in {ref}`host-key-settings` and {ref}`forget-key`.

The `--hop` option works with all subcommands:

```bash
otto --lab my_lab host --hop jumpbox target-seed put firmware.bin /tmp/
otto --lab my_lab host --hop jumpbox target-seed get /var/log/syslog ./logs/
```

For persistent hop configuration, set the `hop` field on the host entry in
`lab.json` (see {doc}`../../configuration/lab-config` for the full schema):

```json
{
    "ip": "10.10.200.12",
    "board": "seed",
    "hop": "jumpbox-seed",
    "creds": [{ "login": "admin", "password": "secret" }]
}
```

### File transfer protocols through hops

All file transfer protocols work through SSH hops:

- **SCP** (PUT and GET) — native SSH tunnel, no port forwarding needed.
- **SFTP** (PUT and GET) — piggybacks on the tunneled SSH connection.
- **FTP** (PUT and GET) — control and PASV data ports are forwarded
  automatically through the tunnel.
- **Netcat** (PUT and GET) — see {doc}`netcat`.

Embedded hosts using the **console** transfer backend are also hop-capable:
the telnet console session is tunnelled through the SSH hop in the same way
as any other telnet connection. See {doc}`embedded` for a worked example.

Commands on a `telnet` or `console` host behind a hop can often be made about 40 ms
faster each, where its telnet server allows it: {ref}`telnet-through-a-hop`.

## Overriding protocol for a single session

Use `--term` to override the terminal protocol and `--transfer` to override
the file transfer protocol for a single invocation without editing `lab.json`:

```bash
otto --lab my_lab host --term telnet router1 exec "show version"
otto --lab my_lab host --transfer sftp router1 put firmware.bin /tmp/
```

Both options can be combined:

```bash
otto --lab my_lab host --term telnet --transfer ftp router1 put config.txt /etc/
```

Term backends registered via `register_term_backend` complete the same way
built-ins do — a project-registered backend behaves identically to `ssh` or
`telnet` at the prompt:

```{raw} html
:file: ../../_static/generated/termynal/complete-term-backends.html
```

Valid values for the built-in backends (UnixHost):

- `--term`: `ssh`, `telnet`, `console`
- `--transfer`: `scp`, `sftp`, `ftp`, `nc`

`console` reaches the device's serial console through a telnet server on
another lab host, named with its port in the host's `console_options`;
`dial: "ssh"` (the default) tunnels into that server and `dial: "direct"`
connects to its address. {ref}`console-term` is the reference: what the
term is for, both dial modes, its options and its errors. It serves one
client at a time, so `exec` runs its command on that one session, one
call at a time, and `nc` cannot run over it:
`--term console` alone on a host whose transfer is `nc` takes the next
transfer in the host's `valid_transfers` order (it does not see
`[host_preferences]`); add `--transfer` to choose.

The accepted values are validated against the host's configured menu
(`valid_terms` / `valid_transfers` fields in `lab.json`); out-of-menu
selections are rejected at invocation time. See {doc}`../../configuration/lab-config` for
those fields. Projects can also register additional backends via
`register_term_backend` / `register_transfer_backend`; see
{doc}`../../extend/extending-backends`.

Embedded hosts use the `console` / `tftp` transfer backends instead — see
{doc}`embedded`.

The override applies only to the current invocation. To persist the change,
update the `term` or `transfer` field in `lab.json`.
