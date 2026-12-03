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
| `await host.load(file, name=None, params="")` | Stage the `.ko` on the host, `insmod` it with *params* (`key=value` tokens) appended verbatim, then remove the staged file. `name` defaults to the file stem. |
| `await host.unload(name)` | `rmmod` the module. Idempotent: unloading a module that is not resident succeeds. |

`load` and `unload` elevate automatically — the `insmod`/`rmmod` runs under
`sudo` unless the session is already root (see [`current_user`](privilege.md#inspecting-the-effective-user-current_user)).
As `otto host` verbs:

```text
otto host <id> lsmod
otto host <id> load ./build/my_driver.ko
otto host <id> load ./build/my_driver.ko --params "debug=1"
otto host <id> unload my_driver
```

(`EmbeddedHost` has its own `load`/`unload` pair for loading binaries into the
device runtime via the host's binary loader — same verb names, different
signatures; see {doc}`../embedded`.)
