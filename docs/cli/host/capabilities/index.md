# Host capabilities

*Reference.*

What a host can do beyond the four core commands: power, products, logs,
tools, files, kernel modules, network impairments, userland and privilege, and
which of them are `otto host` verbs. For the core commands, see {doc}`../index`.

Many capabilities are also `otto host` verbs (auto-exposed from `@cli_exposed`
methods); some are Python-only. Full method signatures live in the
{doc}`API reference <../../../api/host/index>`; this page says what each
capability is for, and each capability's page shows how to use it.

| Capability | CLI verbs | Python-only |
|------------|-----------|-------------|
| {doc}`Power, reboot & reachability <power>` | `power`, `reboot`, `shutdown` | `is_reachable`, `wait_until_up`, `wait_until_down` |
| {doc}`Products & lifecycle <products>` | `stage`, `install`, `uninstall`, `cleanup`, `is-installed`, `is-uninstalled`, `is-clean`, `remove-coverage-dirs`, `coverage-dirs-clean`, `remove-staged-files`, `staged-files-absent` | — |
| [Log retrieval](products.md#log-retrieval) | `get-logs`, `get-product-logs`, `get-debug-logs` | `log_dest` |
| {doc}`Dev tools & toolchain tools <dev-tools>` | `install-tools`, `install-dev-tools`, `uninstall-dev-tools`, `install-toolchain-tools`, `remove-toolchain-tools` | `toolchain_tools_absent` |
| {doc}`Remote file operations <files>` | `exists`, `ls`, `glob`, `mkdir`, `rm`, `cp`, `mv`, `read-file`, `write-file` | — |
| {doc}`Kernel modules <modules>` | `lsmod`, `load`, `unload` | — |
| {doc}`Network impairments <impairments>` | `impair`, `repair`, `impairments` | — |
| {doc}`Userland capabilities <userland>` & {doc}`protocol survey <protocols>` | `probe` | — |
| {doc}`Privilege elevation <privilege>` | — | `run(sudo=True)`, `as_user`, `switch_user`, `current_user` |
