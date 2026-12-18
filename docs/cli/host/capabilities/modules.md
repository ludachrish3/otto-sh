# Kernel modules

*Reference.*

List, load and unload a Unix host's kernel modules, from Python or as
`otto host` verbs. To manage a kernel module as a product, see the `kmod` kind
in {doc}`../../../configuration/declared-products-tools`.

Full signatures: {class}`~otto.host.unix_host.UnixHost`.

Unix hosts manage kernel modules with three verbs:

| Method | Behavior |
|--------|----------|
| `await host.lsmod()` | List loaded module names (`Result` whose `value` is `list[str]`). |
| `await host.load(file, name=None, params="", delete=False)` | Stage the `.ko` on the host and `insmod` it with *params* (`key=value` tokens) appended verbatim. The `.ko` stays where it was copied; `delete=True` removes it after the `insmod`. `name` defaults to the file stem. |
| `await host.unload(name)` | `rmmod` the module. Idempotent: unloading a module that is not resident succeeds. Residency is read from `/proc/modules`: when that read fails, `unload` is an error and runs no `rmmod`. |

`load` and `unload` elevate automatically — the `insmod`/`rmmod` runs under
`sudo` unless the session is already root (see [`current_user`](privilege.md#inspecting-the-effective-user-current_user)).
As `otto host` verbs:

```text
otto host <id> lsmod
otto host <id> load ./build/my_driver.ko
otto host <id> load ./build/my_driver.ko --params "debug=1"
otto host <id> load ./build/my_driver.ko --delete
otto host <id> unload my_driver
```

`load` keeps the `.ko` it copied, as a declared `kmod` entry's does, and
`otto run cleanup` never removes it: a hand-loaded file has no declaration to
name it. `--delete` removes it after the `insmod`, so the host is left with
nothing but the loaded module.

(`EmbeddedHost` has its own `load`/`unload` pair for loading binaries into the
device runtime via the host's binary loader — same verb names, different
signatures; see {doc}`../embedded`.)
