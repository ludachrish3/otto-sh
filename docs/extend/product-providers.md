# Programmatic products: providers

*How-to guide.*

Compute a host's products and dev tools in Python when a match table cannot
express them: one per version in the host's metadata, a different artifact
per variant, or any rule of your own. For products and dev tools declared in
data, see {doc}`../configuration/declared-products-tools`.

A **product** is something otto installs on a host for a test run, such as
your agent, a kernel module or a container image. A `[[products]]` entry in
`.otto/settings.toml` declares one product for the hosts it matches. A
**provider** is a Python function that otto calls once per host, as it loads
the lab, and that returns the products that host should carry. Use a
provider when the list depends on data a match table cannot express: several
versions read from the host's metadata, or a different artifact under
`--field` than under `--debug` (a **variant** of the run).

## Write a product provider

A provider takes a host and returns a list of products, or `None` (or `[]`)
for none. Register it with {func}`~otto.host.product.register_product_provider`
at module level. This one gives every unix host one `agent` product per
version its element's metadata lists, built for the run's variant:

```{literalinclude} ../examples/getting-started/libs/gs_example/versions.py
:language: python
:start-after: "# doc: begin provider"
:end-before: "# doc: end provider"
```

For a host whose element declares two versions:

```json
{
  "name": "carrot", "labs": ["bench"],
  "metadata": { "agent_versions": ["1.4", "2.0"] },
  "hosts": [{ "ip": "192.0.2.20", "os_type": "unix" }]
}
```

the provider returns two products, `agent-1.4` and `agent-2.0`, and a run
with `--field` stages the `-field` builds of both.

The pattern every provider follows:

- **Key on the host's product-agnostic attributes**: `os_type`,
  `element.metadata`, `id` and the others listed in
  [What a provider can read](#what-a-provider-can-read).
- **Source versions and artifact paths** from the project's own
  configuration.
- **Build one instance of a kind's class per product**:
  {class}`~otto.host.product.ShellProduct`, `KmodProduct`, or your subclass
  of one ({ref}`class-entries`).
- **Read {func}`otto.context.variant`** where the run's variant matters. otto
  does not consult the variant for a provider; the provider decides.
- **Anchor your own paths**, as the example's `ROOT` does. otto anchors a
  `[[products]]` entry's `artifact` to its project, but never a path a
  provider builds.

## Register it

List the module under `init` in `.otto/settings.toml` so the registration
runs at startup:

```toml
libs = ["libs"]
init = ["gs_example.versions"]
```

The shipped example project does not list `versions.py`, because it defines
`agent` in data instead, and a name may be defined in only one place (below).

Registering a provider of either kind (products or dev tools) makes
`[project]` `lab_patterns` required ({ref}`project-scope-required`), and otto
does not call a provider for a host its project did not declare
({ref}`provider-scope-gate`).

(provider-instances-are-stamped)=
```{note}
otto stamps `kind`, `origin` and `owner` on every instance a provider
returns, so each instance must accept those three attribute assignments. A
frozen dataclass, a `__slots__` class without those slots, or a class that
makes any of them a read-only property fails when the lab loads. The
dev-tool provider seam stamps its instances the same way.
```

## How names are resolved

- A provider's product name must not be one a `[[products]]` entry declares:
  a name is defined in data **or** in code, and the lab refuses to load when
  both define it. The rule is in {ref}`one-definition`.
- Providers run in registration order, and the first product with a given
  name wins. A later product with the same name is dropped, and
  `otto --list-products` reports it as shadowed.
- Each product a provider returns is owned by the project that registered the
  provider, unless the product already names an owner.

## What a provider can read

otto stamps the host's lab, element and attributes immediately before it runs
the providers, so a provider can read:

| Attribute | Meaning |
| --------- | ------- |
| `os_type` | The entry's selector. A host on the built-in `busybox` profile reads `"busybox"`, not `"unix"`. |
| `id`, `ip` | The host's otto ID and address. |
| `element.name`, `element.id` | The element the host belongs to. |
| `source_lab` | The component lab the host came from. |
| `metadata` | The host entry's opaque `metadata` table. |
| `element.metadata` | The element's opaque `metadata` table. |
| `resources` | The host entry's reservation identifiers, a `frozenset[str]`. |
| `element.resources` | The element's reservation identifiers, a `frozenset[str]`. |

```{warning}
**`host.lab_info` is not readable at provider time.** otto fills in
`lab_info` only after the whole lab has loaded, because it carries the lab's
declared `resources` and `metadata`, which are known only once every source
has contributed. Inside a provider it still holds the default `LabInfo()`,
so `host.lab_info.metadata.get("site")` returns `None` for every host,
silently. Gate on `source_lab` instead, and read `lab_info` later, from a
test or an instruction, where it is populated.
```

Providers apply only to hosts built from lab data. A host you construct in
code (`UnixHost(..., products=[...])`) keeps the list you give it.

(dev-tool-providers)=

## Dev-tool providers

A **dev tool** is a helper otto installs on a host for development work
rather than as part of the product under test: a tracer, a debugger, a
coverage collector. The dev-tool twin of a product provider is
{func}`~otto.host.dev_tool.register_dev_tool_provider`, and it works the
same way: a provider takes a host and returns `DevTool` instances, such as
{class}`~otto.host.ShellTool`, `KmodTool` or `KmodcovTool`. A `DevTool`
implements `stage`, `install`, `uninstall` and `is_installed`; the built-in
kinds implement them for you.

```python
# libs/bench_tools.py, listed in init = [...]
from pathlib import Path

from otto.host import Host, ShellTool, register_dev_tool_provider

ROOT = Path(__file__).resolve().parents[1]


def trace_helper(host: Host) -> list[ShellTool] | None:
    if host.os_type not in ("unix", "busybox"):
        return None
    return [
        ShellTool(
            name="trace-helper",
            artifact=ROOT / "tools/trace-helper.sh",
            stage_dir=Path("/opt/trace-helper"),
            install_cmd="chmod +x /opt/trace-helper/trace-helper.sh",
            check_cmd="test -x /opt/trace-helper/trace-helper.sh",
        )
    ]


register_dev_tool_provider(trace_helper)
```

Dev-tool providers run once per host built from lab data, in registration
order, and the first tool with a given `DevTool.name` wins. Each attached
tool is owned by the registering project; how ownership decides which tools a
walk installs is in {ref}`dev-tool-ownership`.
