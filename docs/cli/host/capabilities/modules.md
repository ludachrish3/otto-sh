# Kernel modules

*Reference.*

List, load and unload a Unix host's kernel modules, from Python or as
`otto host` verbs. To manage a kernel module as a product, see the `kmod` kind
in {doc}`../../../configuration/declared-products-tools`.

Full signatures: {class}`~otto.host.unix_host.UnixHost`.

## Synopsis

```text
otto host <id> lsmod
otto host <id> load FILE [--name NAME] [--params TEXT] [--delete]
otto host <id> unload NAME
```

These verbs are offered for ssh and telnet Unix hosts. `local` and Docker
container hosts have no `lsmod`, `load` or `unload`; an embedded host's
`load` and `unload` are a different pair, covered at the end of this page.

| Verb | Argument or option | Default | Effect |
|------|--------------------|---------|--------|
| `lsmod` | none | | List the names of the loaded modules, read from `/proc/modules`. Needs no `sudo` and no `lsmod` binary. |
| `load` | `FILE` | required | The `.ko` to insert. |
| `load` | `--name NAME` | the file's stem, with `-` turned into `_` | The module name used in error text. It does not rename the module. |
| `load` | `--params TEXT` | empty | `insmod` parameters (`key=value` tokens), appended to the `insmod` line as given and unquoted. Quote a value that holds whitespace yourself. |
| `load` | `--delete` / `--no-delete` | `--no-delete` | Remove the copied `.ko` after the `insmod`. |
| `unload` | `NAME` | required | The module to remove with `rmmod`. A `-` in the name is read as `_`. |

`load` prints `Module loaded.` and `unload` prints `Module unloaded.` on
success; a failure exits non-zero with the `insmod` or `rmmod` error.

## Examples

```text
otto host <id> lsmod
otto host <id> load ./build/my_driver.ko
otto host <id> load ./build/my_driver.ko --params "debug=1"
otto host <id> load ./build/my_driver.ko --delete
otto host <id> unload my_driver
```

## What `load` does

1. Copies the `.ko` to the host with `put`, as the login user. It lands in the
   host's `default_dest_dir` when the host declares one, otherwise in the
   login user's home directory.
2. Runs `insmod <file> <params>` as root: under `sudo` unless the session is
   already root (see [`current_user`](privilege.md#inspecting-the-effective-user-current_user)).
3. With `--delete`, removes the copied file. That removal is best-effort and
   does not change the result.

`load` keeps the `.ko` it copied, as a declared `kmod` entry's does, and
`otto run cleanup` never removes it: a hand-loaded file has no declaration to
name it. `--delete` removes it after the `insmod`, so the host is left with
nothing but the loaded module.

`unload` is idempotent. It reads the loaded modules first, and when the
module is not resident it succeeds without running `rmmod`. When it is, the
`rmmod` runs elevated, as `insmod` does.

Under `otto --dry-run`, `lsmod` declines instead of reporting an empty list,
and `unload` skips the residency check and declines at the `rmmod`.

## Python reference

| Method | Behavior |
|--------|----------|
| `await host.lsmod()` | List loaded module names: a `Result` whose `value` is `list[str]`. A failed read is a non-ok `Result`, not an empty list. |
| `await host.load(file, name=None, params="", delete=False)` | Copy the `.ko` to the host and `insmod` it, as the verb does. |
| `await host.insmod(path, params="", name=None)` | Run `insmod` on a module already on the host at `path`. Nothing is copied or removed. Python-only. |
| `await host.unload(name)` | `rmmod` the module. Succeeds when the module is not resident. |

## Embedded hosts

`EmbeddedHost` has its own `load` and `unload` pair, for loading binaries
into the device runtime through the host's binary loader. The verb names are
the same and the signatures differ; see {doc}`../embedded`.
