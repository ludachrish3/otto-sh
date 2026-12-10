# Hops and embedded hosts

*Reference.*

The `hop` field that sends otto's connection to a host through another host,
and the fields only embedded hosts take. For a data-plane route between two
hosts, see {doc}`links`.

(lab-hops)=

## Hops

A host's `hop` field names a **jump host**: another host of the lab that otto
connects to first and tunnels through to reach this one, the way `ssh -J`
does. Use it when the otto machine cannot reach a host directly, such as a
board on a private bench network behind a gateway:

```json
{
    "labs": {"bench": {}},
    "elements": [
        {
            "name": "gw",
            "labs": ["bench"],
            "hosts": [
                {"ip": "203.0.113.10", "creds": [{"login": "jump", "password": "secret"}]}
            ]
        },
        {
            "name": "dut1",
            "labs": ["bench"],
            "hosts": [
                {
                    "ip": "10.99.0.21",
                    "hop": "gw",
                    "creds": [{"login": "root", "password": "root"}]
                }
            ]
        }
    ]
}
```

Every connection to `dut1`, its term and its file transfers, goes through
`gw`:

```console
$ otto --lab bench --show-lab
╭──────────────────────────────────────╮
│ lab bench                            │
│ ├── gw  UnixHost                     │
│ │   ├── address: 203.0.113.10        │
│ │   └── transports: ssh, scp         │
│ ├── dut1  UnixHost                   │
│ │   ├── address: 10.99.0.21 (via gw) │
│ │   └── transports: ssh, scp         │
│ └── local  LocalHost                 │
│     └── address: this machine        │
╰──────────────────────────────────────╯
```

What to know about a hop:

- **`hop` holds a host id** ({ref}`host-identity`), not an address.
- **A hop is always an SSH tunnel.** otto logs in to the hop host as its SSH
  login, with the hop host's own `ssh_options` (port, keys, algorithms), so
  the hop host needs SSH creds even when the target is reached by telnet.
- **Hops chain.** A hop host may have a `hop` of its own, and otto tunnels
  through each in turn.
- **A hop needs only lab membership.** The hop host must be in the loaded
  lab, but no project has to target it: a shared jump host still carries the
  connection ({ref}`project-scope-hosts`).
- **The hop is resolved when otto connects**, not when the lab loads. An id
  the loaded lab does not hold fails the first connection, listing the hosts
  that are available.
- **For one command**, `otto host --hop <id> <host> ...` uses another jump
  host instead of the entry's `hop` ({doc}`../../cli/host/connections`).

A hop is a *management* path, and it needs no entry in `links`: otto derives
an implicit management link from each host to its hop, or to the built-in
`local` host when it has none. A {doc}`declared link <links>` is different:
it is a data-plane route you write in `links`. In the
{doc}`whole-lab example <../lab-config>`, the Zephyr host's `hop` names
`test4`: the path otto reaches the device by, not a declared link.

A chain of two hops, where the bench gateway is itself behind a site
gateway:

```json
{"ip": "10.99.0.21", "hop": "bench-gw"}
```

```json
{"ip": "172.16.5.1", "hop": "site-gw"}
```

The first entry belongs to the device, the second to the element `bench-gw`;
`site-gw` is reachable directly.

## Embedded-only fields

An embedded host is one whose `os_type` builds on the embedded host class:
`embedded`, `zephyr`, or a profile based on them. These fields apply to it
alone, and a Unix host refuses them. {doc}`../../cli/host/embedded` covers
working with embedded hosts in full.

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `filesystem` | string | none | The on-device filesystem: `"none"`, `"fat-ram"` (FAT on a RAM disk, mounted at `/RAM:`), `"littlefs"` (mounted at `/lfs`), or one a project registers. With a mounted filesystem and `default_dest_dir` left at `"."`, file transfers land at the mount point. An unregistered name is refused when the lab file is validated. |
| `loader` | string | none | How binaries are loaded into this target's runtime, by registered name, such as `"llext-hex"`. Leave it out on a target that never loads binaries; `host.load()` and `host.unload()` then fail with a clear error. Projects register their own with `register_binary_loader`. An unregistered name is refused when the lab file is validated. |

An embedded host also differs from a Unix host in its defaults:

| Field | Embedded default |
|-------|------------------|
| `os_type` | `"embedded"` (needs a `command_frame`; `"zephyr"` supplies one) |
| `valid_terms` | `["telnet"]`; `console` is the other choice |
| `valid_transfers` | `["console"]`; `tftp` is the other choice |
| `has_bash` | `false` |

It takes none of the Unix-only fields: no `ssh_options`, no SCP, SFTP, FTP or
netcat options, no `docker_capable`, and no `netem_capable` (setting it is a
load error). Embedded hosts always skip the login step on their console.

A Zephyr board with a FAT filesystem, reached through a hop:

```json
{
    "ip": "192.0.2.1",
    "os_type": "zephyr",
    "os_version": "3.7",
    "valid_transfers": ["console"],
    "filesystem": "fat-ram",
    "max_filename_len": 32,
    "hop": "test4"
}
```

A bare `embedded` host must name its command frame:

```json
{
    "ip": "192.0.2.2",
    "os_type": "embedded",
    "command_frame": "zephyr-serial",
    "filesystem": "littlefs",
    "loader": "llext-hex"
}
```

Without `command_frame`, otto refuses it:

```text
os_type 'embedded' builds a EmbeddedHost, which supplies no command_frame. Set os_type to a profile that supplies one (e.g. "zephyr"), or set command_frame.
```
