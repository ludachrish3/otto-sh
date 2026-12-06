# Remote file operations

*Reference.*

The Python calls that manage files already on a host: check, list, create,
remove, copy, move, read and write. To copy files between your machine and a
host, see {doc}`../put`.

Full signatures: {class}`~otto.host.unix_host.UnixHost`.

Posix-shell hosts ({class}`~otto.host.unix_host.UnixHost`,
{class}`~otto.host.local_host.LocalHost`, `DockerContainerHost`) expose
unix-CLI-style helpers for managing files **already on** the host — complementary
to {meth}`~otto.host.unix_host.UnixHost.put` and
{meth}`~otto.host.unix_host.UnixHost.get`, which move files between local and remote.

| Method | Behavior |
|--------|----------|
| `await host.exists(path)` | `True` if `path` exists. |
| `await host.ls(path=".", all=False)` | List entry names (`all` includes dotfiles). |
| `await host.mkdir(path, parents=True)` | Create a directory. |
| `await host.rm(path, recursive=False, force=False)` | Remove a path. |
| `await host.cp(src, dst, recursive=False)` | Copy on the host. |
| `await host.mv(src, dst)` | Move/rename on the host. |
| `await host.read_file(path)` | Return text contents (raises `FileNotFoundError` if the path is missing, `ValueError` if the device output is not valid base64). |
| `await host.write_file(path, data=data, append=False)` | Write text (base64 on the wire, injection-safe). |

`exists`, `ls` and `glob` answer from the command's result, so a command that
never answered is not read as an absence: when it timed out, or its session
died mid-command, they raise
{class}`~otto.host.errors.HostUnreachableError` rather than return `False` or
`[]`. On the command line, `otto host <id> ls` and `glob` then fail instead of
printing `[]`. A command that ran and failed (a missing path) still answers
`False` or `[]`.

`write_file` and `read_file` transfer text; for
exact-byte/binary fidelity use
{meth}`~otto.host.unix_host.UnixHost.put` and
{meth}`~otto.host.unix_host.UnixHost.get`.

## Embedded hosts

`EmbeddedHost` supports the subset its filesystem provides — `exists`, `ls`,
`rm` (via the device `fs` commands). `mkdir`/`cp`/`mv`/`read_file`/`write_file`
raise `NotImplementedError`; use `get`/`put` for device reads/writes.
