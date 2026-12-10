# Declaring toolchain tools in lab data

*Reference.*

The toolchain tools a host's lab entry declares: host-wide artifacts, such as
a cross-built `gdbserver` or a runtime `.so`, that otto installs once for
every project on the host. For the dev tools one project installs on its
hosts, see {doc}`../declared-products-tools`.

A **toolchain tool** belongs to the host, not to a project: one copy serves
every project that uses the host. You list them in the `tools` array of the
host's `toolchain` object, beside the coverage toolchain
({doc}`coverage-toolchain`).

## Declare a tool

```json
{
    "ip": "10.10.200.12",
    "creds": [{"login": "root", "password": "root"}],
    "toolchain": {
        "sysroot": "/opt/arm-toolchain",
        "tools": [
            {
                "name": "gdb",
                "source": "/opt/arm-toolchain/bin/arm-linux-gnueabihf-gdb",
                "dest": "/usr/local/bin"
            },
            {
                "name": "libtrace.so",
                "source": "/opt/arm-toolchain/lib/libtrace.so.1",
                "dest": "/usr/local/lib",
                "mode": "644"
            }
        ]
    }
}
```

`arm-linux-gnueabihf-gdb` installs as `/usr/local/bin/gdb`, owned by `root`
with mode `755`; the library installs as `/usr/local/lib/libtrace.so`,
readable but not executable.

## Tool fields

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `name` | string | required | The file name the tool is installed as under `dest`. It is a rename target, not a label ({ref}`toolchain-tools-install`). |
| `source` | string | required | The artifact on the otto machine. Write an absolute path. |
| `dest` | string | required | The directory on the host the tool is installed into. |
| `user` | string | `"root"` | The owner otto gives the installed file with `chown`, such as `"root"`, `"1000"` or `"1000:1000"`. A `user` that is empty, holds white space or begins with `-` is refused before any tool is installed. |
| `mode` | string | `"755"` | The octal permissions the file gets when it is transferred. Use `"644"` for a library or a configuration file. |

(toolchain-tools-install)=

## How otto installs and removes them

For each tool, in order, otto:

1. transfers `source` into `dest` with `mode`. A transfer always lands the
   file under its *source* file name;
2. as root, renames it to `name` when the two differ, which is how
   `arm-linux-gnueabihf-gdb` becomes plain `gdb`;
3. as root, runs `chown` to give it to `user`.

It checks every tool's `user` before it installs any, so a bad value never
leaves the host with half its tools. Destinations such as `/usr/local/bin`
are usually owned by root, so the host's creds must allow otto to act as
root.

Because one toolchain serves every project on a host, placing and removing it
is a host-wide step that no project's own actions touch. You ask for it
explicitly ({doc}`../../cli/run/defaults`):

```console
$ otto --lab bench run install-tools --toolchain
$ otto --lab bench run uninstall-tools --toolchain
```

Removal deletes `dest/name` from each host, carrying on past a failure so
one stuck file does not strand the rest.

The default `install_toolchain_tools` covers transfer, rename and ownership.
A toolchain that needs more, such as unpacking an archive or running
`ldconfig`, overrides that method on the host class.
