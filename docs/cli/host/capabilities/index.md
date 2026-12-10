# Host capabilities

*Reference.*

What a host can do beyond the four core verbs (power, products, logs, tools,
files, kernel modules, userland and privilege), and which of them you can call
as `otto host` verbs. For the core verbs, see {doc}`../index`.

A *capability* is a group of related host methods. Most capabilities are
`otto host` verbs as well as Python methods, because every method marked
`@cli_exposed` becomes a verb automatically; a few are Python only. Each page
below says what the capability is for and shows how to use it from both sides.
The full method signatures are in the {doc}`API reference <../../../api/host/index>`.

| Capability | `otto host` verbs | Python only |
|------------|-------------------|-------------|
| {doc}`Power, reboot & reachability <power>` | `power`, `reboot`, `shutdown` | `is_reachable`, `wait_until_up`, `wait_until_down` |
| {doc}`Products & lifecycle <products>` | `stage`, `install`, `uninstall`, `cleanup`, `is-installed`, `is-uninstalled`, `is-clean`, `remove-coverage-dirs`, `coverage-dirs-clean`, `remove-staged-files`, `staged-files-absent` | `install_product`, `uninstall_product` |
| [Log retrieval](products.md#log-retrieval) | `get-logs`, `get-product-logs`, `get-debug-logs` | `log_dest` |
| {doc}`Dev tools & toolchain tools <dev-tools>` | `install-tools`, `install-dev-tools`, `uninstall-dev-tools`, `install-toolchain-tools`, `remove-toolchain-tools` | `toolchain_tools_absent` |
| {doc}`Remote file operations <files>` | `exists`, `ls`, `glob`, `mkdir`, `rm`, `cp`, `mv`, `read-file`, `write-file` | none |
| {doc}`Kernel modules <modules>` | `lsmod`, `load`, `unload` | `insmod` |
| {doc}`Userland capabilities <userland>` & {doc}`protocol survey <protocols>` | `probe` | none |
| {doc}`Privilege elevation <privilege>` | none | `run(sudo=True)`, `as_user`, `switch_user`, `current_user` |

Which of these a given host offers depends on its class: `otto host <id> --help`
lists exactly the verbs that host has, and {doc}`../index` has a table of
verbs per class.

## Find the capability you need

| I want to | Use |
| --------- | --- |
| Power-cycle a board and wait until it answers again | `otto host <id> reboot --hard --wait` ({doc}`power`) |
| Deploy my project's products to one host | `otto host <id> install` ({doc}`products`) |
| Check from a script whether a host is clean | `otto host <id> is-clean` ({doc}`products`) |
| Collect a host's logs after a failure | `otto host <id> get-logs` ({doc}`products`) |
| Put my debugging tools on a host | `otto host <id> install-tools` ({doc}`dev-tools`) |
| Read or write a small text file on a host | `otto host <id> read-file`, `write-file` ({doc}`files`) |
| Load a kernel module I just built | `otto host <id> load ./my_driver.ko` ({doc}`modules`) |
| Learn what a host's shell and userland support, and pin it | `otto host <id> probe` ({doc}`userland`, {doc}`protocols`) |
| Run a block of Python as root | `async with host.as_user(user="root")` ({doc}`privilege`) |

## Examples

```console
$ otto --lab bench1 host router1 reboot --wait
$ otto --lab bench1 host router1 install
$ otto --lab bench1 host router1 get-logs --dest ./triage
$ otto --lab bench1 host router1 lsmod
$ otto --lab bench1 host router1 probe
```

The same capabilities from Python, in an instruction:

```python
from otto.instructions import instruction
from otto.lab import get_host


@instruction()
async def refresh_router():
    """Reinstall router1's products from a clean, freshly booted host."""
    router = get_host("router1")
    await router.reboot(wait=True)
    await router.uninstall()
    result = await router.install()
    if not await router.is_installed():
        await router.get_logs()
    return result
```
