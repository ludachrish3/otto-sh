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

Tooling is not product: it lives in its own list and is never part of
`is_installed()`'s answer. The two kinds of tooling are declared and owned
differently:

| Kind | Declared | Owned by | Installed by | Removed by |
|------|----------|----------|--------------|------------|
| **Dev tool** | in `settings.toml` (`[[dev_tools]]`, {doc}`../../../configuration/declared-products-tools`) or in code, via a provider | the project that declared/registered it | `install-tools` (on by default) | `uninstall-tools` (on by default), `cleanup` |
| **Toolchain tool** | in lab data, per host | the host — shared by every project | `install-tools --toolchain` | `uninstall-tools --toolchain`, `cleanup` |

| Method | Behavior |
|--------|----------|
| `await host.install_tools(dev=True, toolchain=False)` | Dispatcher over the two below. |
| `await host.install_dev_tools(owner=None)` | Stage then install each dev tool, in declaration order (first failure wins). `owner` narrows the walk to one project's tools. |
| `await host.uninstall_dev_tools(owner=None)` | Remove each dev tool (best-effort, first failure returned), narrowed by `owner`. |
| `await host.install_toolchain_tools()` | Put each declared tool, rename it to its declared `name`, `chown` it to its declared `user`. |
| `await host.remove_toolchain_tools()` | Remove each declared tool (best-effort). |
| `await host.toolchain_tools_absent()` | True iff none of them is present — the host-wide half of `is_clean()`. |

(dev-tool-ownership)=

## Ownership

A dev tool a provider attaches is stamped with the registering project as its
owner **unless it already names one** — a tool that arrives with `owner`
already set keeps it, so one project can hand a tool to another's ownership
deliberately ({ref}`dev-tool-providers`).

That stamp is what the **owner-scoped** walk reads: `otto run install-tools`
runs per project and passes `owner=` down to `install_dev_tools`, so one project's
tooling installs while another's is left alone. The host verb is the
host-wide one — `otto host <id> install-tools` (and `host.install_tools()`)
takes no `owner=` and acts on every dev tool the host carries, whichever project
registered it.

## Installing and removing

`install-tools` installs dev tools by default; toolchain tools only when asked
for with `--toolchain`. `otto run uninstall-tools` is its removal twin across
the lab; `otto run uninstall` leaves dev tools installed.
