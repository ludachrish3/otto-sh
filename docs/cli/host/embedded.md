# Embedded hosts

*Reference.*

How otto drives an embedded host: its classes, command frames, filesystems,
file transfer and binary loading. For the lab fields an embedded host takes,
see {doc}`../../configuration/lab/hops-and-embedded`.

An *embedded host* is a firmware or RTOS target, such as a Zephyr board, that
otto reaches over its device shell: usually a Telnet connection, often through
an SSH hop. Each command is wrapped in a *command frame* that marks where the
command's output starts and ends, and reads its output and return code back
from the plain byte stream.

## What is different on an embedded host

Embedded hosts offer the same host API as Unix hosts (`run`, `exec`, `send`,
`expect`, `put`, `get`), so test code does not branch on the kind of host. The
differences are underneath:

- **One console.** An embedded target has a single shell. There is no second
  channel to run commands on, so `exec` shares the persistent session with
  `run` and is **not** safe to run concurrently.
- **No bash.** There is no `$?`, no command substitution, and no `scp`, `ftp` or
  `nc`. Command framing and file transfer use the device shell's own commands,
  not Unix tools.
- **Telnet or console, never SSH.** The shell is reached over Telnet at the
  device's own address, optionally through an SSH hop, or over the `console`
  term, through the Telnet server in front of its serial port
  ({ref}`console-term`). Either way there is no login step: an embedded host
  always runs with `login` off.
- **No other user.** `--user` and `--sudo` are refused, under a dry run too
  ({doc}`families`).
- **Output, exit codes and line length.** Which promises about a command's
  output, exit code and timeout hold on a Zephyr board, and the longest command
  line each target accepts, are on {ref}`Command contracts <command-contracts>`.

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

The `os_type` field of the host's `lab.json` entry selects the class:

| `os_type` | Class | Defaults |
| --------- | ----- | -------- |
| `"zephyr"` | `ZephyrHost` | The `zephyr` command frame and `os_name: "Zephyr"`. Record the exact kernel version in `os_version`, for example `"2.7"`, `"3.7"` or `"4.4"`. |
| `"embedded"` | `EmbeddedHost` | None. A bare embedded host has no default `command_frame`, so you must supply one. |

A bare `embedded` host with no frame **fails loud** when it is built:

```text
EmbeddedHost '<name>' has no command_frame. A bare 'embedded' host carries no
shell-framing dialect. Set os_type to a profile that supplies one (e.g.
"zephyr"), or pass an explicit command_frame.
```

Supply the frame through an OS profile ({doc}`../../configuration/os-profiles`)
or set `command_frame` directly on the host entry.

## Command frames

A command frame is a small, stateless object that:

1. wraps each command in unique markers (a BEGIN marker, an END marker and a
   return-code probe), and
2. parses the echoed byte stream back into the command's output and return
   code.

How the wrapping and parsing work differs from one target OS to another; that
variation is the frame's *dialect*.

### Built-in frames

| Name | Class | Notes |
|------|-------|-------|
| `zephyr` | `ZephyrFrame` | The stock Zephyr `retval` shell (3.7 and 4.4 LTS). The default for `ZephyrHost`. |
| `zephyr-serial` | `ZephyrSerialFrame` | The same framing as `zephyr`, with a different handshake. For a UART shell behind a Telnet bridge, such as QEMU `-serial telnet:` or a console server, rather than the in-guest `SHELL_BACKEND_TELNET`. |
| `bash` | `BashFrame` | POSIX bash; used internally by SSH and Telnet Unix sessions. |
| `ash` | `AshFrame` | BusyBox `ash`. Uses `BashFrame`'s framing unchanged. |
| `raw` | `RawFrame` | Landing only: no handshake and no framing, for a console whose landing state answers no frame. Valid only as `landing_frame` together with a `session_setup` hook; see {ref}`per-host-session-setup`. |

Declare a frame by name on the host entry, inside its element. This Zephyr
target's UART shell is bridged by QEMU to port 2325 on `test4`, and reached over
the `console` term. The frame and the term are chosen separately:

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
                "write_chunk_size": 64,
                "write_chunk_delay": 0.015
            }
        }
    ]
}
```

`write_chunk_size` and `write_chunk_delay` pace long writes so the UART's
receive buffer does not overrun ({ref}`console-term`).

## Embedded filesystems

The `filesystem` field names the filesystem on the device. It sets the mount
path, the optional `fs mount` command sent before the first transfer, and how
the file commands are formed.

### Built-in filesystems

| Name | Class | Mount path | Notes |
|------|-------|------------|-------|
| `none` | `NoFileSystem` | none | No filesystem; the default when `filesystem` is absent. Transfers and disk metrics stop at once with a clear error or no-op, rather than hanging. |
| `fat-ram` | `FatRamFileSystem` | `/RAM:` | FAT on a RAM disk. otto sends `fs mount fat /RAM:` before the first transfer, because Zephyr 3.7 LTS does not mount FAT automatically. |
| `littlefs` | `LittleFsFileSystem` | `/lfs` | LittleFS on simulated flash. Mounted at boot through `zephyr,fstab`, so no mount command is needed. |

The `max_filename_len` field caps the length of a file's base name, extension
included, that the target filesystem accepts. It defaults to `255`. Lower it for
firmware that enforces a tighter limit, for example `32` for a build with
`CONFIG_FS_FATFS_MAX_LFN=32` or `CONFIG_FS_LITTLEFS_NAME_MAX=32`.

Registering a dialect or a filesystem that otto does not ship is a Python
author's job; see {doc}`../../extend/extending-embedded`.

## File transfer

The `transfer` field selects the file transfer backend:

| Value | Description |
|-------|-------------|
| `console` | The default. Drives the device shell's `fs` commands (`fs write`, `fs read`). Needs a real filesystem, not `none`. |
| `tftp` | Registered, but not implemented: both directions raise `NotImplementedError`. |

The Unix protocols (`scp`, `sftp`, `ftp`, `nc`, `shell`) are not available on
embedded hosts, because they need a POSIX shell.

`put` and `get` on an embedded host move one file at a time, so `--concurrent`
has no effect, and they refuse `-r`, `--user` and `--mode`:

```console
$ otto --lab embedded host zephyr37_fat put ./config.bin /RAM:
$ otto --lab embedded host zephyr37_fat get /RAM:/config.bin ./out
```

## File operations

An embedded host supports the subset of file operations its device shell
offers:

| Verb | On an embedded host |
| ---- | ------------------- |
| `exists` | Runs `fs ls` on the path. |
| `ls` | Lists entry names with `fs ls`; `--all` has no effect. |
| `rm` | Removes the path with `fs rm`; `--recursive` and `--force` have no effect. |
| `mkdir`, `cp`, `mv`, `read-file`, `write-file`, `glob` | Not available. Use `get` and `put` to read and write files. |

```console
$ otto --lab embedded host zephyr37_fat ls /RAM:
$ otto --lab embedded host zephyr37_fat rm /RAM:/old.bin
```

From Python, the unavailable operations raise `NotImplementedError` with
`<name>() is not supported on embedded host '<host>'; the device shell has no
equivalent. Use get()/put() for reads/writes.`

## Loading binaries into the device runtime

An embedded host's `load` and `unload` push a binary into the target's runtime
loader, such as Zephyr LLEXT's `llext load_hex`, rather than writing a file to
its filesystem. They share their names with the Unix kernel-module verbs
({doc}`capabilities/modules`) but take different arguments:

| Method | Behaviour |
| ------ | --------- |
| `await host.load(file, name=...)` | Read *file*, format it into the device command through the host's loader, and send it. `name` is required: the name to register the binary under. The encoded payload is sent with logging set to `never`, so it does not flood the console or the logs. |
| `await host.unload(name)` | Unload *name*, repeating the loader's unload command until the binary is fully gone. Unloading a binary that is not loaded succeeds. |

Both need a binary loader on the host: set the `loader` field, for example
`"llext-hex"`, in the host's entry or profile
({doc}`../../configuration/lab/hops-and-embedded`). Without one they raise
`ValueError`: `EmbeddedHost '<name>' has no binary loader.`

```python
from pathlib import Path

result = await board.load(Path("build/hello.llext"), name="hello")
if not result:
    print(result.msg)          # the device's failure text
await board.unload("hello")
```

## Example

A Zephyr element, annotated: one element, with one host entry inside it.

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

| Field | What it does |
| ----- | ------------ |
| `labs: ["embedded"]` | Lab membership belongs to the *element*, so every host it holds joins the same labs. What lab `embedded` reserves is declared in the file's `labs` table, not here; see {doc}`../../configuration/lab-config`. |
| `os_type: "zephyr"` | Builds a `ZephyrHost`, with the `zephyr` command frame and `os_name: "Zephyr"`. |
| `os_version: "3.7"` | Recorded on the host; selects version-specific behaviour, for example the coverage SDK version. |
| `transfer: "console"` | File input and output over the device's `fs` shell commands. |
| `filesystem: "fat-ram"` | FAT on a RAM disk, mounted at `/RAM:`. |
| `max_filename_len: 32` | The firmware's `CONFIG_FS_FATFS_MAX_LFN` ceiling. |
| `hop: "test4"` | Every connection goes through the `test4` jump host. |
| `snmp` | Turns on SNMP metric collection, on a channel separate from the Telnet console. |

With that element in the lab, the usual verbs work:

```console
$ otto --lab embedded host zephyr37_fat exec "kernel version"
$ otto --lab embedded host zephyr37_fat put ./data.bin /RAM:
$ otto --lab embedded host zephyr37_fat reboot --wait
```

## See also

- {doc}`../../configuration/lab-config`: the full `lab.json` schema.
- {doc}`../../configuration/os-profiles`: custom host classes and data profile bundles.
- {doc}`../../extend/extending-embedded`: writing custom command frames and filesystems.
- {doc}`../cov/index`: cross-toolchain configuration for embedded coverage.
- {doc}`../monitor/index`: SNMP monitoring configuration.
