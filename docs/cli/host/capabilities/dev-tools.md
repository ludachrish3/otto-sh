# Dev tools and toolchain

*Reference.*

The Python calls and `otto host` verbs that install and remove a host's dev
tools and toolchain tools, and who owns each kind. To declare a dev tool in your settings, see
{doc}`../../../configuration/declared-products-tools`.

Full signatures: {class}`~otto.host.dev_tool.DevTool` and
{class}`~otto.host.toolchain.ToolchainTool`. A dev tool's classes are its own,
never a product's: `ShellTool`, `KmodTool` and `KmodcovTool` are the classes of
the `shell`, `kmod` and `kmodcov` dev-tool kinds, and a project customizes one
by subclassing it ({ref}`class-entries`).

## Two kinds of tooling

Tooling is not product: it lives in its own list and is never part of
`is_installed()`'s answer. The two kinds are declared and owned differently:

| Kind | Declared | Owned by | Installed by | Removed by |
|------|----------|----------|--------------|------------|
| **Dev tool** | in `settings.toml` (`[[dev_tools]]`, {doc}`../../../configuration/declared-products-tools`) or in code, through a provider | the project that declared or registered it | `install-tools` (on by default), `install-dev-tools` | `uninstall-dev-tools`, `otto run uninstall-tools`, `cleanup` |
| **Toolchain tool** | in lab data, per host | the host, shared by every project | `install-tools --toolchain`, `install-toolchain-tools` | `remove-toolchain-tools`, `otto run uninstall-tools --toolchain`, `cleanup` |

## Synopsis

```text
otto host <id> install-tools [--dev | --no-dev] [--toolchain | --no-toolchain]
otto host <id> install-dev-tools [--owner PROJECT]
otto host <id> uninstall-dev-tools [--owner PROJECT]
otto host <id> install-toolchain-tools
otto host <id> remove-toolchain-tools
```

There is no host verb called `uninstall-tools`: removing every kind of tooling
from one host is `cleanup`'s job, and the lab-wide removal is
`otto run uninstall-tools`.

| Verb | Option | Default | Effect |
|------|--------|---------|--------|
| `install-tools` | `--dev` / `--no-dev` | `--dev` | Install the host's dev tools. |
| `install-tools` | `--toolchain` / `--no-toolchain` | `--no-toolchain` | Also place the host's toolchain tools, after the dev tools. |
| `install-dev-tools` | `--owner PROJECT` | every tool | Install only the dev tools `PROJECT` attached. |
| `uninstall-dev-tools` | `--owner PROJECT` | every tool | Remove only the dev tools `PROJECT` attached. |

The asymmetric defaults of `install-tools` are deliberate: dev tools are small
and wanted on nearly every run, while toolchain artifacts are large and rarely
needed. A successful run prints only its `Output directory:` line and exits 0.

## Python reference

| Method | Behavior |
|--------|----------|
| `await host.install_tools(dev=True, toolchain=False)` | Dispatcher over the two installers below. Stops at the first failed dev tool before the toolchain starts. |
| `await host.install_dev_tools(owner=None)` | Stage then install each dev tool, in declaration order. Each tool finishes both phases before the next starts, and the first failure stops the walk. `owner` narrows the walk to one project's tools. |
| `await host.uninstall_dev_tools(owner=None)` | Remove each dev tool, narrowed by `owner`. Best-effort: every tool is tried, and the first failure is returned. |
| `await host.install_toolchain_tools()` | For each declared tool: `put` it with its declared mode, rename it to its declared `name` when that differs from the source's name, and `chown` it to its declared `user`. Every declared user is checked before anything runs. |
| `await host.remove_toolchain_tools()` | Remove each declared tool, best-effort. |
| `await host.toolchain_tools_absent()` | `True` when none of the declared toolchain tools is present: the host-wide half of `is_clean()`. Python-only; `otto host <id> is-clean` is the command-line question. |

Under `otto --dry-run`, `install_toolchain_tools()` declines at its first
transfer, before it would need to elevate to root.

(dev-tool-ownership)=

## Ownership

A dev tool a provider attaches is stamped with the registering project as its
owner **unless it already names one**. A tool that arrives with `owner`
already set keeps it, so one project can hand a tool to another's ownership
deliberately ({ref}`dev-tool-providers`).

That stamp is what the **owner-scoped** walk reads: `otto run install-tools`
runs per project and passes `owner=` down to `install_dev_tools`, so one project's
tooling installs while another's is left alone. `otto run uninstall-tools`
does the same with `uninstall_dev_tools`. The host verb `install-tools` is the
host-wide one: `otto host <id> install-tools` (and `host.install_tools()`)
takes no `owner=` and acts on every dev tool the host carries, whichever project
registered it. Use `install-dev-tools --owner` or `uninstall-dev-tools --owner`
to scope one host to one project.

## The toolchain is shared

One toolchain serves every project on a host, so no per-project step touches
it. `otto run uninstall-tools --toolchain` and a lab-level `otto run cleanup`
remove it once, across the fleet, after every project's own teardown.
`cleanup` on a single host is host-wide for the same reason: it takes no
`--owner`, and its last step removes the toolchain tools. Its order is
products, coverage data, dev tools, staged files, then toolchain tools.

`otto run uninstall` leaves dev tools installed; `otto run uninstall-tools`
removes them and leaves products installed.
