# Declaring toolchain tools in lab data

*Reference.*

The toolchain tools a host's lab entry declares: host-wide artifacts such as a
cross-built `gdbserver`. For the dev tools a project installs on its
hosts, see {doc}`../declared-products-tools`.

A runtime `.so` is one too. They sit beside the coverage toolchain in the
host's `lab.json` entry:

```json
"toolchain": {
    "sysroot": "/opt/arm-toolchain",
    "tools": [
        {
            "name": "gdb",
            "source": "build/arm-linux-gnueabihf-gdb",
            "dest": "/usr/local/bin",
            "user": "root",
            "mode": "755"
        }
    ]
}
```

`name` is a **rename target**, not a label: `put` lands every file under its
source basename, so a tool whose `name` differs is `mv`'d there before it is
chowned — which is how `arm-linux-gnueabihf-gdb` installs as plain `gdb`. Those
destinations are usually root-owned, hence the per-tool `user` and `mode`.
A `user` that is empty, holds whitespace or begins with `-` is refused before
any tool is installed.

One toolchain serves every owner on a host, so placing and removing it is a
host-wide step: no project's actions touch it (see
{doc}`../../cli/run/defaults`), and the default `install_toolchain_tools` is the method
most likely to need project surgery — override it on the host class.
