# Host fields

*Reference.*

Every field a host entry inside an element accepts, with its type, default
and meaning, including the per-host option tables. For the element's own
fields, see {doc}`elements`.

## A complete host entry

A host entry is one addressable part of its element: a board, a console, a
management interface. Only `ip` is required. This element holds one Unix host
that sets most of the common fields:

```json
{
    "name": "test1",
    "labs": ["unix"],
    "hosts": [
        {
            "ip": "10.10.200.11",
            "os_type": "unix",
            "board": "cpu",
            "slot": 1,
            "creds": [
                {"login": "vagrant", "password": "vagrant"},
                {"login": "root", "password": "Password1"}
            ],
            "valid_terms": ["ssh", "telnet"],
            "valid_transfers": ["scp", "sftp", "ftp", "nc"],
            "site": "austin",
            "rack": "B4",
            "shelf": 2,
            "is_virtual": true,
            "docker_capable": true,
            "netem_capable": true,
            "default_dest_dir": "/var/tmp/otto",
            "debug_log_globs": ["/var/log/syslog", "/var/log/app/*.log"],
            "resources": ["test1-slot1"],
            "metadata": {"asset_tag": "AT-00412"},
            "interfaces": {
                "eth0": "10.10.200.11",
                "eth1": {"ip": "192.168.1.11", "subnet": "192.168.1.0/24"}
            },
            "ssh_options": {"connect_timeout": 10},
            "command_frame": "bash",
            "userland_options": {"elevation": "sudo", "timeout_style": "coreutils"}
        }
    ]
}
```

Its id is `test1-cpu-1` ({ref}`host-identity`). The sections below list
every field it uses, and the rest.

## Per-host fields

`element`, `element_id` and `labs` are not host fields: they are the
element's `name`, its `id` and its membership ({doc}`elements`). A host entry
that carries one fails the load, naming the key:

```text
element 'devbox': hosts[0] carries 'element', which now lives on the element, not the host entry
```

`resources`, on the other hand, *is* a host field: the third reservation
level, beside the [labs table](files-and-membership.md#the-labs-table)'s and
the [element](elements.md#elements)'s. Any key that begins with `_` is a
comment, and any other key not listed on this page fails the load.

Some fields belong to one host family only. A **Unix** host is any `os_type`
built on the Unix host class (`unix`, `busybox` and profiles based on them);
an **embedded** host is one built on the embedded class (`embedded`,
`zephyr`). A field marked "Unix only" below is refused on an embedded host,
and the embedded-only fields are on {doc}`hops-and-embedded`.

### Required

| Field | Type | Description |
|-------|------|-------------|
| `ip` | string | The IP address or DNS hostname otto connects to; {ref}`host-ip-field` gives what it accepts. On a host that references an inventory record, the inventory may supply it instead ({doc}`inventory-references`). |

(host-ip-field)=
#### What `ip` accepts

`ip` takes an IPv4 or IPv6 address, or a DNS hostname: dot-separated labels
of letters, digits, `_` and inner hyphens, such as `router1.lab` or
`dc_01.corp.example`, with at most one trailing dot. A last label made only
of digits is refused, because `10.0.0.256` is a mistyped address, not a name.
A link-local IPv6 address may carry a scope ID, which must be an interface
name (`fe80::1%eth0`: 1 to 15 of letters, digits, `_`, `.`, `:`, `@` and `-`,
not starting with `-`). Anything else, such as a space, a quote or a `;`,
fails the load, and the error names the field. The same rule holds for an
inventory record's `ip`, including one NetBox supplies, and for
`snmp.address`. An interface's `ip` takes an address only, never a hostname.

### Common optional

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `creds` | array of objects | `[]` | The logins otto may use, in order: `[{"login": "dev", "password": "secret"}, ...]`. A protocol logs in as the first entry that applies to it ({ref}`cred-protocols`). An entry may carry `protocols` to scope it to some services, or `proxy`, `via` and `params` to describe a login-proxy hop. On a host that references an inventory record, this list layers over the inventory's and the creds store's entries by login and `protocols` scope, and its order is the login order ({ref}`credentials-layered`). See {ref}`host-fields-no-creds` for a host with none. |
| `name` | string | derived | A display-name override. otto otherwise builds the label from the element name, `board` and `slot`, exactly as written. Setting `name` replaces that label; it never changes the host id. |
| `metadata` | object | `{}` | Your own data, and the place for custom fields: otto never reads it. Reached as `host.metadata`; the element's as `host.element.metadata`, the lab's as `host.lab_info.metadata`. A docker use case's {ref}`fact references <docker-fact-references>` can pass its values to a container. |
| `resources` | array of strings | `[]` | This host's own reservation identifiers: a slot. Combined with the element's and the lab's ({doc}`../../cli/reservation/index`). Each entry must be a non-empty string. |
| `board` | string | none | The board type. Part of the host id when set; it must contain at least one letter or digit. |
| `slot` | integer | none | The physical slot of the board. Part of the host id, but only when `board` is set ({ref}`host-identity`). Must be `0` or more. |
| `site` | integer or string | none | The site the host is installed at, as a name or a number. A digit-only string such as `"3"` reads as the number `3`. Not part of the host id. |
| `rack` | integer or string | none | The rack within the site, read the same way as `site`. Not part of the host id. |
| `shelf` | integer | none | The shelf or rack position. Must be `0` or more. Not part of the host id. |
| `hop` | string | none | The host id of a jump host otto connects through to reach this one. Hops chain. See {ref}`lab-hops`. |
| `inventory` | string or object | none | The inventory record this host is resolved from, as a bare key or `{"name": ..., "key": ...}`. The fields the inventory supplies must then be absent here. See [Referencing the inventory](inventory-references.md#referencing-the-inventory). `null` means no reference; an empty string is refused. |
| `term` | string | first of `valid_terms` | The terminal backend this lab pins for the host. It must be in `valid_terms`, or the lab file is refused when it is validated (`otto init`'s doctor, host listings, load). `[host_preferences]` and `--term` can override it ({ref}`the selection rule <selection-rule>`). |
| `transfer` | string | first of `valid_transfers` | The file-transfer backend this lab pins for the host, checked against `valid_transfers` the same way. `[host_preferences]` and `--transfer` can override it. On a `console` term otto never picks `nc`, whose listener needs a second command channel: an `nc` entry in `[host_preferences]` falls through to the next, and a pin of `nc` (or a menu holding only `nc`) fails the load. |
| `impairer` | string | first of `valid_impairers` | Unix only. The link-impairment backend this lab pins for the host, checked against `valid_impairers`. It chooses *which* backend; `netem_capable` decides whether otto impairs through the host at all. `[host_preferences]` can override it. See {doc}`../../cli/link/index`. |
| `valid_terms` | string or array of strings | `["ssh", "telnet"]` (Unix), `["telnet"]` (embedded) | The terminal backends that may be selected for the host, in order; the first is the default. A single string is read as a one-entry list, and an empty list is refused. Allowed: `ssh`, `telnet`, `console` on a Unix host; `telnet`, `console` on an embedded host; and any backend registered with `register_term_backend` for that family. |
| `valid_transfers` | string or array of strings | `["scp", "sftp", "ftp", "nc"]` (Unix), `["shell", "scp", "sftp", "ftp", "nc"]` (`busybox`), `["console"]` (embedded) | The transfer backends that may be selected, in order; the first is the default. Allowed: `scp`, `sftp`, `ftp`, `nc`, `shell` on a Unix host; `console`, `tftp` on an embedded host; and any backend registered with `register_transfer_backend` for that family. |
| `valid_impairers` | string or array of strings | `["netem"]` | Unix only. The impairment backends that may be selected, in order. Allowed: `netem`, and any impairer registered with `register_impairer`. |
| `netem_capable` | boolean | `false` | Whether otto may impair links through this host. Without it, otto sends the host no impairment command (no `tc`, no `ip`, no probe), `otto link impair` refuses with a sentence naming this field, and the cleanup and status sweeps pass the host over. A host class's or profile's own default may turn it on; the entry's value wins. Refused on an embedded host, which has no impairer. See {ref}`lab-links-impairment`. |
| `default_dest_dir` | string | `"."` | The directory an empty or relative `put` or `get` destination resolves against. Left at `"."`, SCP and SFTP land in the login user's home directory (or the `--user` account's), and an embedded host with a mounted filesystem uses its mount point. On a `console` term, the `shell` transfer resolves it against the directory `run()` left ({ref}`console-term`). It is also the staging directory for a product or dev tool with no `stage_dir` of its own ({doc}`../declared-products-tools`), and in that role it must be absolute. |
| `max_filename_len` | integer | `255` | The longest file name (basename) the host's filesystem accepts: Linux's `NAME_MAX` and the usual LittleFS limit. Lower it where the firmware is stricter, such as `32` on a Zephyr build with a short-name FAT filesystem. |
| `debug_log_globs` | array of strings | `[]` | Remote log paths `get_debug_logs` fetches from this host. A pattern (`*`, `?`, `[`) is expanded on the device, so an embedded host, which has no shell to expand it, lists exact paths. See {doc}`../../cli/host/capabilities/index`. |
| `is_virtual` | boolean | `false` | `true` when the host is a virtual machine or an emulator. |
| `log` | string | `"normal"` | How this host's command input and output is logged: `"normal"` logs everywhere, `"quiet"` keeps it in `verbose.log` but off the console, `"never"` removes it from every log. Each command's own mode is combined with it, and the more restrictive wins. `true` and `false` are refused: write the mode name. |
| `docker_capable` | boolean | `false` | Unix only. `true` when the host can run Docker containers. See {doc}`docker`. |
| `docker_priority` | integer | `0` | Unix only. Ranks this host as the docker commands' default parent: highest wins ({ref}`Which host <docker-which-host>`). Strictly an integer (`true` is refused), and allowed only on a docker-capable host, even as `0`. |
| `has_bash` | boolean | `true` (Unix), `false` (embedded and `busybox`) | Whether the host has a working `bash` to tag processes through with `exec -a`. Decides which hosts can carry, or be scanned for, `otto tunnel` tunnels ({doc}`../../cli/tunnel/index`). |
| `shell_history` | boolean | `false` | Unix only. Whether otto's own commands are recorded in the host's shell history. By default otto neutralizes `HISTFILE` on each shell it opens, so automation does not bury a person's history. See {ref}`per-host-shell-history`. |
| `init_timeout` | number | none | Unix only. Seconds a newly opened shell has to answer otto's readiness check. Must be greater than `0`. Left out, otto uses `OTTO_INIT_TIMEOUT` when it is set, else 10 seconds. Raise it for a slow login or a loaded lab. See {ref}`per-host-init-timeout`. |
| `command_frame` | string | from the host class | The shell dialect otto frames commands in: `bash`, `ash`, `zephyr` or `zephyr-serial`, or one a project registers. `otto host <id> probe` prints the one it measured on a Unix host ({doc}`probing-hosts`). `raw` is refused here; it is valid only as `landing_frame`. An embedded host needs one unless its `os_type` supplies it (`zephyr` does). See {ref}`per-host-session-setup`. |
| `session_setup` | string or object | none | A registered session-setup hook that runs once on every shell session, after the readiness check and every login-proxy hop: it can export variables or move into the application `command_frame` describes. A string names the hook; an object names it in `type` and passes its other keys to the hook. See {ref}`per-host-session-setup`. |
| `landing_frame` | string | none | The dialect of the shell otto first lands in, when it is not the one `command_frame` describes: `"bash"` for a Linux login shell in front of a vendor CLI, `"raw"` for a landing that answers no frame at all, such as a boot menu. Valid only with `session_setup`. With a proxied cred, it must be a bash-family dialect. See {ref}`per-host-session-setup`. |
| `power_control` | string or object | none | The host's power controller. See {doc}`power`. |
| `interfaces` | object | `{}` | The host's named network devices and their addresses. See {doc}`network-interfaces`. |
| `snmp` | object | none | SNMP polling for `otto monitor`. See {doc}`snmp`. |
| `toolchain` | object | see page | The coverage toolchain and the tools otto installs on the host. See {doc}`coverage-toolchain` and {doc}`toolchain-tools`. |

The field `roles` was removed and is refused by name: choose the docker host
with `--parent` or `docker_priority` ({ref}`Which host <docker-which-host>`).
The field `user` was removed too: order `creds` instead, because a protocol
logs in as the first entry that applies to it.

(host-fields-no-creds)=
#### A host with no `creds`

`creds` is usually present but optional. With none, otto authenticates with
an empty login (an SSH login can instead come from `username` and `password`
in [`ssh_options.extra`](../host-options.md#ssh)):

- SSH is refused by the far end, and the error names the address.
- Telnet and `console` still run their login step unless that term's `login`
  option is `false` ([Telnet](../host-options.md#telnet),
  {ref}`Console <console-term>`).
- File transfers (SCP, SFTP, FTP) authenticate on their own connection, so a
  `put` can still fail.

So a host needs no creds only when its term has no login step and sets
`login: false`. Embedded hosts always skip the login step, since an RTOS
shell usually has none. A host that references an inventory record may get
its creds from the inventory or the creds store instead.

### Host type / OS

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `os_type` | string | `"unix"` | The profile that picks the host class and its defaults. Built in: `"unix"`, `"busybox"`, `"embedded"` and `"zephyr"`; a project can register more ({doc}`../os-profiles`). |
| `os_name` | string | none | A readable OS name, such as `"Linux"` or `"Zephyr"`. |
| `os_version` | string | none | The OS or kernel version, such as `"3.7"` or `"6.8"`. |
| `hw_version` | string | none | A free-form hardware version. otto never parses it. |
| `sw_version` | string | none | A free-form software version: what the host is declared to run, never what a probe found. otto never parses it. |

`busybox` is a Unix host with a BusyBox userland: it frames commands for
`ash`, has no `bash`, and lists the `shell` transfer first. `zephyr` is an
embedded host that supplies the `zephyr` command frame.

### Option tables

Each of these keys takes an object that sets some fields of one connection
option table. otto merges them field by field: the built-in default, then this
entry's value, then any `[host_preferences]` value ({doc}`host-preferences`),
which wins over the entry. {doc}`../host-options` lists every field of every
table, with its default.

| Key | Covers | Families |
|-----|--------|----------|
| `ssh_options` | SSH, as the term and for a hop | Unix only |
| `telnet_options` | Telnet, as the term and for the embedded console | both |
| `console_options` | The `console` term: the telnet server in front of a serial console, not this host. Read from this entry only, never from `[host_preferences]` | both |
| `sftp_options` | The SFTP transfer | Unix only |
| `scp_options` | The SCP transfer | Unix only |
| `ftp_options` | The FTP transfer | Unix only |
| `nc_options` | The netcat transfer | Unix only |
| `userland_options` | The device's own userland (below) | Unix only |
| `reboot_options` | How long `reboot(wait=True)` waits ({ref}`reboot-options-reference`) | both |

A numeric field takes a number, never a string or a boolean
({ref}`numeric fields take a number <option-number-fields>`). An unknown field
fails the load.

```json
{
    "ip": "10.10.200.20",
    "valid_terms": ["telnet"],
    "telnet_options": {"port": 2323, "cols": 200},
    "reboot_options": {"timeout": 900, "down_timeout": 60}
}
```

`userland_options` is the exception: it names no protocol. It records
answers about the *device*, such as which elevation mechanism it has or which
`timeout` calling convention its applet speaks, that otto would otherwise
probe for again in each command that needs them. Every key defaults to
"probe it", so write the table only to skip a probe or to correct one. Run
`otto host <id> probe` and otto prints the answers it settled as a
`userland_options` object ready to paste, with the shell it measured beside it
as `command_frame` ({doc}`probing-hosts`, {ref}`userland-capabilities`):

```json
"command_frame": "ash",
"userland_options": {"elevation": "su", "timeout_style": "dash-t"}
```
