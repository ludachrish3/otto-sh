# Remote file operations

*Reference.*

The `otto host` verbs and Python calls that manage files already on a host:
check, list, expand, create, remove, copy, move, read and write. To copy files
between your machine and a host, see {doc}`../put`.

Full signatures: {class}`~otto.host.unix_host.UnixHost`.

Posix-shell hosts ({class}`~otto.host.unix_host.UnixHost`,
{class}`~otto.host.local_host.LocalHost`, `DockerContainerHost`) expose
helpers shaped like the Unix commands they run, for files **already on** the
host. They complement {meth}`~otto.host.unix_host.UnixHost.put` and
{meth}`~otto.host.unix_host.UnixHost.get`, which move files between your
machine and the host. An embedded host has a smaller set, covered under
Embedded hosts at the end of this page.

## Synopsis

```text
otto host <id> exists PATH
otto host <id> ls [PATH] [--all]
otto host <id> glob PATTERN
otto host <id> mkdir PATH [--parents | --no-parents]
otto host <id> rm PATH [--recursive] [--force]
otto host <id> cp SRC DST [--recursive]
otto host <id> mv SRC DST
otto host <id> read-file PATH
otto host <id> write-file PATH --data TEXT [--append]
```

| Verb | Runs on the host | Options | Prints |
|------|------------------|---------|--------|
| `exists` | `test -e PATH` | none | `True` (exit 0) or `False` (exit 1) |
| `ls` | `ls -1 PATH` | `--all` adds `-A` for dotfiles; `PATH` defaults to `.` | the list of entry names |
| `glob` | a `for p in PATTERN` loop in the host's POSIX shell | none | the list of matching paths |
| `mkdir` | `mkdir -p PATH` | `--no-parents` drops the `-p` (default `--parents`) | the output directory |
| `rm` | `rm PATH` | `--recursive` adds `-r`, `--force` adds `-f` | the output directory |
| `cp` | `cp SRC DST` | `--recursive` adds `-r` | the output directory |
| `mv` | `mv SRC DST` | none | the output directory |
| `read-file` | `base64 PATH`, decoded on your machine | none | the file's text |
| `write-file` | `echo <base64> \| base64 -d > PATH` | `--data TEXT` (required); `--append` uses `>>` | the output directory |

A verb whose command fails exits 1 and prints the command's own error. The
query verbs (`exists`, `ls`, `glob`, `read-file`) write no output directory.

## Examples

Create a directory, write a file in two steps, and read it back:

```console
$ otto host local mkdir /tmp/demo/logs
$ otto host local write-file /tmp/demo/notes.txt --data first-line
$ otto host local write-file /tmp/demo/notes.txt --data second --append
$ otto host local read-file /tmp/demo/notes.txt
INFO     @localhost   | base64 /tmp/demo/notes.txt
INFO     @localhost > | Zmlyc3QtbGluZXNlY29uZA==
first-linesecond
```

`write-file` writes `--data` exactly as given and adds no newline, so the
append above lands on the same line.

List, test and expand:

```console
$ otto host local ls /tmp/demo
INFO     @localhost   | ls -1 /tmp/demo
INFO     @localhost > | logs
INFO     @localhost > | notes.txt
['logs', 'notes.txt']
$ otto host local exists /tmp/demo/missing
INFO     @localhost   | test -e /tmp/demo/missing
False
$ otto host local glob '/tmp/demo/*.txt'
INFO     @localhost   | for p in /tmp/demo/*.txt; do if [ -e "$p" ]; then printf '%s\n' "$p"; fi; done
INFO     @localhost > | /tmp/demo/notes.txt
['/tmp/demo/notes.txt']
```

Quote a `glob` pattern so your own shell leaves it alone: the host's shell is
the one that expands it. A pattern that matches nothing prints `[]` and exits 0.

Removing a directory needs `--recursive`:

```console
$ otto host local rm /tmp/demo/logs
INFO     @localhost   | rm /tmp/demo/logs
INFO     @localhost > | rm: cannot remove '/tmp/demo/logs': Is a directory
rm: cannot remove '/tmp/demo/logs': Is a directory
$ otto host local rm --recursive /tmp/demo/logs
INFO     @localhost   | rm -r /tmp/demo/logs
```

The first `rm` exits 1.

Under `otto --dry-run`, `write-file` announces the write without the payload:

```console
$ otto --dry-run host local write-file /tmp/demo/x --data hello
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will be contacted.
INFO     @localhost   | [DRY RUN] WRITE: 5 bytes -> /tmp/demo/x
[DRY RUN] WRITE: 5 bytes -> /tmp/demo/x
```

The query verbs refuse a dry run instead of guessing an answer: an empty list
or `False` would claim something nobody checked.

## Python reference

| Method | Behavior |
|--------|----------|
| `await host.exists(path)` | `True` if `path` exists. |
| `await host.ls(path=".", all=False)` | List entry names (`all` includes dotfiles). An `ls` that fails returns `[]`. |
| `await host.glob(pattern)` | Expand `pattern` in the host's shell and return the matching paths; `[]` when nothing matches. |
| `await host.mkdir(path, parents=True)` | Create a directory. |
| `await host.rm(path, recursive=False, force=False)` | Remove a path. |
| `await host.cp(src, dst, recursive=False)` | Copy on the host. |
| `await host.mv(src, dst)` | Move or rename on the host. |
| `await host.read_file(path)` | Return the text contents. Raises `FileNotFoundError` when the command fails (a missing path, permissions), `ValueError` when the device's output is not valid base64. |
| `await host.write_file(path, data=data, append=False)` | Write text, overwriting or appending. The payload travels base64-encoded, so quotes, newlines and other shell special characters arrive intact, and it is logged quietly (kept in `verbose.log`, off the console). |

`glob` does not quote its pattern, since quoting would stop the expansion.
Pass it patterns from your own configuration, the same trust you give an
`exec` command.

`read_file` and `write_file` both rely on the host's own `base64`. On a host
whose userland was declared or measured to have no `base64`, otto refuses
both up front and sends nothing, so an overwrite never truncates the file
first ({doc}`userland`).

Both carry text. For exact bytes or binary content, use
{meth}`~otto.host.unix_host.UnixHost.put` and
{meth}`~otto.host.unix_host.UnixHost.get`.

## Embedded hosts

`EmbeddedHost` supports the subset its filesystem provides: `exists`, `ls`
and `rm`, through the device's `fs ls` and `fs rm` commands. On those,
`--all`, `--recursive` and `--force` are accepted and have no effect. The
`mkdir`, `cp`, `mv`, `read-file`, `write-file` and `glob` verbs are not offered
for an embedded host, and the Python methods `mkdir`, `cp`, `mv`, `read_file`
and `write_file` raise `NotImplementedError`. Use `get` and `put` to read and
write device files.
