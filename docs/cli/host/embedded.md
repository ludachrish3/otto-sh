# Embedded hosts

*Reference.*

How otto drives an embedded host: its classes, command frames, filesystems and
file transfer. For the
lab fields an embedded host takes, see
{doc}`../../configuration/lab/hops-and-embedded`.

An embedded host is a firmware or RTOS target reached over a serial console —
typically via a telnet connection, often through an SSH hop.  Shell I/O is
wrapped in a *command frame* that encodes each command and parses the
output/return-code back from the plain telnet byte stream.

Embedded hosts expose the same `Host` API as Unix hosts (`run` / `exec` /
`send` / `expect` / `put` / `get`), so test code does not branch on host type.
The key differences are:

- **One console.** An embedded target exposes a single shell.  There is no
  second channel to run commands out-of-band, so `exec` shares the
  persistent session with `run` and is **not** concurrency-safe.  An
  interactive {ref}`login <embedded-login>` takes the same shell.
- **No bash.** No `$?`, no command substitution, no `scp`/`ftp`/`nc`.  Command
  framing and file transfer use a device-shell protocol, not Unix tools.
- **Telnet or console, never SSH.** The shell is reached over telnet at the
  device's own address (optionally through an SSH hop), or over the
  `console` term, through the telnet server fronting its serial port
  ({ref}`console-term`). Either way there is no login step: an embedded
  host always runs with `login` off.
- **Output, exit codes and line length.** Which promises about a command's
  output, exit code and timeout hold on a Zephyr board or a BusyBox device,
  and the longest command line each accepts, are on
  {ref}`Command contracts <command-contracts>`.

## Host class taxonomy

```text
Host (Protocol) / BaseHost (ABC)
├── LocalHost(BaseHost)            local machine, no network
├── RemoteHost(BaseHost)          abstract base for networked hosts
│   ├── UnixHost(RemoteHost)      SSH/Telnet shell; SCP/SFTP/FTP/nc transfer
│   └── EmbeddedHost(RemoteHost)  console-framed RTOS/firmware target;
│       │                         OS-agnostic — fails loud with no command_frame
│       └── ZephyrHost(EmbeddedHost)   concrete Zephyr defaults
└── DockerContainerHost(BaseHost) container host
```

## Selecting an embedded host

Set `os_type` in the host's `lab.json` entry to select the host class:

- `os_type: "zephyr"` builds a `ZephyrHost` with Zephyr-specific defaults
  (the `zephyr` command frame, `os_name: "Zephyr"`).  Use `os_version` to record
  the exact kernel version, e.g. `"2.7"`, `"3.7"` or `"4.4"`.
- `os_type: "embedded"` builds a bare `EmbeddedHost` with no OS-specific
  defaults.  Because `EmbeddedHost` carries no default `command_frame`, it
  **fails loud** at construction if none is supplied:

```text
EmbeddedHost '<name>' has no command_frame. A bare 'embedded' host carries no
shell-framing dialect. Set os_type to a profile that supplies one (e.g.
"zephyr"), or pass an explicit command_frame.
```

Supply a frame via a profile (see {doc}`../../configuration/os-profiles`), or by setting
`command_frame` directly in the host entry.



## Command frames

A command frame is a small stateless strategy object that:

1. wraps each command in unique sentinels (BEGIN/END markers, a return-code
   probe), and
2. parses the echoed byte stream back into `(output, retcode)`.

How the wrapping and parsing work differs per target OS — that variation is the
frame's dialect.

### Built-in frames

| Name | Class | Notes |
|------|-------|-------|
| `zephyr` | `ZephyrFrame` | Stock Zephyr `retval` shell (3.7 / 4.4 LTS).  Default for `ZephyrHost`. |
| `zephyr-serial` | `ZephyrSerialFrame` | Same framing as `zephyr`, with its own handshake. otto first types a marker line and waits for the shell to reject it, then types the command, `retval` and a closing marker together.  For a UART shell behind a telnet bridge — QEMU `-serial telnet:` or a console server — rather than the in-guest `SHELL_BACKEND_TELNET`. |
| `bash` | `BashFrame` | POSIX bash; used internally by SSH/telnet Unix sessions. |
| `ash` | `AshFrame` | BusyBox `ash`.  Uses `BashFrame`'s framing unchanged. |
| `raw` | `RawFrame` | landing-only, no handshake and no framing, for a console whose landing state answers no frame; only valid as `landing_frame` with a `session_setup` hook; see {ref}`per-host-session-setup`. |

Declare a frame by name on the host entry, inside its element. This is a
Zephyr target whose UART shell QEMU bridges to port 2325 on `test4`,
reached over the `console` term — the frame and the term are chosen
separately:

```json
{
    "name": "zephyr37_nofs",
    "labs": ["embedded"],
    "hosts": [
        {
            "ip": "192.0.2.37",
            "os_type": "zephyr",
            "command_frame": "zephyr-serial",
            "valid_terms": ["console"],
            "console_options": {
                "server": "test4",
                "port": 2325,
                "write_chunk_size": 16,
                "write_chunk_delay": 0.015
            }
        }
    ]
}
```

`write_chunk_size` / `write_chunk_delay` pace what otto types so the UART's
receive buffer does not overrun (see {ref}`console-term`). That buffer holds
64 bytes on a default Zephyr build, and the shell drops what does not fit.
When the closing marker is cut, otto never sees the command end, and the
command times out.

Choose the piece size from your firmware's
`CONFIG_SHELL_BACKEND_SERIAL_RX_RING_BUFFER_SIZE`:

- **64 bytes, the default:** use pieces of 16, as above. Pieces of 64 fill the
  buffer on their own, so two that arrive together after a short stall lose
  characters.
- **Several KB:** use 64. It sends about 4 KB a second instead of 1 KB, which
  matters when otto loads a module over the console.
- **In between:** start with a quarter of the buffer, so a few pieces that
  arrive together still fit.

## Embedded filesystems

The `filesystem` field declares the on-device filesystem variant.  It controls
the mount path, the optional `fs mount` command issued before the first
transfer, and the command-formation hooks the file transfer code drives.

### Built-in filesystems

| Name | Class | Mount path | Notes |
|------|-------|------------|-------|
| `none` | `NoFileSystem` | — | No filesystem.  Transfer and disk metrics short-circuit to a clear no-op / error. |
| `fat-ram` | `FatRamFileSystem` | `/RAM:` | FAT on a RAM disk.  Otto issues `fs mount fat /RAM:` on first transfer (Zephyr 3.7 LTS does not auto-mount FAT). |
| `littlefs` | `LittleFsFileSystem` | `/lfs` | LittleFS on simulated flash.  Auto-mounted at boot via `zephyr,fstab`; no mount command needed. |

The `max_filename_len` field caps the basename length (including extension)
accepted by the target filesystem.  Defaults to `255`.  Override per-host
when the firmware enforces a tighter limit — for example `32` for a build with
`CONFIG_FS_FATFS_MAX_LFN=32` or `CONFIG_FS_LITTLEFS_NAME_MAX=32`.

Registering a dialect or a filesystem otto does not ship is a Python
author's job — see {doc}`../../extend/extending-embedded`.

## File transfer

The `transfer` field selects the file-transfer backend for an embedded host:

| Value | Description |
|-------|-------------|
| `console` | Default.  Drives the device shell's `fs` commands (`fs write`, `fs read`). Requires a real filesystem (not `none`). |
| `tftp` | Not supported. |

This is distinct from the Unix transfer set (`scp`, `sftp`, `ftp`, `nc`), which
are unavailable on embedded hosts — they require a POSIX shell.

## Example

A Zephyr element, annotated — one element, one host entry inside it:

```json
{
    "name": "zephyr37_fat",
    "labs": ["embedded"],
    "hosts": [
        {
            "ip": "192.0.2.1",
            "os_type": "zephyr",
            "os_version": "3.7",
            "transfer": "console",
            "filesystem": "fat-ram",
            "max_filename_len": 32,
            "is_virtual": true,
            "hop": "test4",
            "snmp": {
                "address": "10.10.200.14",
                "port": 16101,
                "community": "public",
                "oids": [
                    "1.3.6.1.2.1.1.3.0",
                    "1.3.6.1.4.1.63245.1.1.0",
                    "1.3.6.1.4.1.63245.1.2.0",
                    "1.3.6.1.4.1.63245.1.3.0",
                    "1.3.6.1.4.1.63245.1.4.0"
                ]
            }
        }
    ]
}
```

Key fields:

- `labs: ["embedded"]` — membership belongs to the *element*, so every host it
  holds joins the same labs.  What lab `embedded` reserves is declared in the
  file's `labs` table, not here; see
  {doc}`../../configuration/lab-config`.
- `os_type: "zephyr"` — builds `ZephyrHost` with the `zephyr` command frame and
  `os_name: "Zephyr"`.
- `os_version: "3.7"` — recorded on the host; selects the correct test paths
  (e.g. coverage SDK version).
- `transfer: "console"` — file I/O over the device's `fs` shell commands.
- `filesystem: "fat-ram"` — FAT on RAM disk, mounted at `/RAM:`.
- `max_filename_len: 32` — firmware `CONFIG_FS_FATFS_MAX_LFN` ceiling.
- `hop: "test4"` — all connections route through the `test4` jump host.
- `snmp` block — enables SNMP-based metric collection alongside the telnet
  console (a separate channel).

## See also

- {doc}`../../configuration/lab-config` — full `lab.json` schema reference
- {doc}`../../configuration/os-profiles` — custom host classes and data profile bundles
- {doc}`../../extend/extending-embedded` — writing custom command frames and filesystems
- {doc}`../cov/index` — cross-toolchain configuration for embedded coverage
- {doc}`../monitor/index` — SNMP monitoring configuration
