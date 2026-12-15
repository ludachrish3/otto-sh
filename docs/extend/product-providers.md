# Programmatic products: providers

*How-to guide.*

Compute a host's products and dev tools in Python when a match table cannot
express them: one per version in the host's metadata, a different artifact
per variant, or any rule of your own. For products and dev tools declared in data, see
{doc}`../configuration/declared-products-tools`.

A declared entry is one product, and a `.jsonnet` list can write many from a
table. A **provider** is a function otto runs once per host as the lab is
ingested, returning the products that host should carry; a variant is, for
example, a different artifact under `--field` than under `--debug`.

```{literalinclude} ../examples/getting-started/libs/gs_example/versions.py
:language: python
:start-after: "# doc: begin provider"
:end-before: "# doc: end provider"
```

List the module in `init` in `.otto/settings.toml` so the registration runs.
The pattern: key on the host's product-agnostic attributes (`os_type`,
`element.metadata`, `id`), source versions and artifact paths from the
project's own configuration, build one instance of a kind's class per product
({class}`~otto.host.product.ShellProduct`, `KmodProduct`, ... or your subclass
of one, {ref}`class-entries`; a dev-tool provider builds `ShellTool`,
`KmodTool` or `KmodcovTool`), and read {func}`otto.context.variant` where the
run's variant matters — the registry does not consult `variant` for a provider,
the provider decides. A provider also anchors its own paths, as the example's
`ROOT` does: otto anchors an entry's `artifact` to its project, never a path a
provider builds.

(provider-instances-are-stamped)=
```{note}
otto stamps `kind`, `origin` and `owner` on every instance a provider
returns, so each instance must accept those three attribute assignments. A
frozen dataclass, a `__slots__` class without those slots, or a class that
makes any of them a read-only property fails when the lab loads. The
dev-tool provider seam stamps its instances the same way.
```

A provider's name must not be one a declared entry holds: a name is
defined in data **or** in code, and the lab refuses to load when both define
one. The rule, and what two providers returning one name do, are in
{ref}`one-definition`.

Registering a provider of either kind makes `[project]` `lab_patterns` required
({ref}`project-scope-required`), and otto does not call a provider for a host its
project did not declare ({ref}`provider-scope-gate`).

## What a provider can read

`os_type` is the entry's selector, so a host on the built-in `busybox` profile
reads `"busybox"`, not `"unix"`. The host attributes a provider can key on are
`element.name`, `element.id`, `os_type`, `id`, `ip`, `source_lab`
(the component lab the host came from), the two opaque tables `metadata` (the
host entry's) and `element.metadata` (its element's), and the two reservation
sets that ride beside them, `resources` (the host entry's) and
`element.resources` (its element's) — both `frozenset[str]`. Providers aggregate in registration order
and dedupe by `Product.name`.

```{warning}
**`host.lab_info` is not readable at provider time.** The factory stamps
`source_lab` and the host's `element` immediately before it
runs the providers, precisely so a provider can gate on them. `lab_info` is different: it is
stamped by an attribution sweep *after* the whole lab has loaded, because it
carries the lab's declared `resources` and `metadata`, which are only known
once every source has contributed. Inside a provider it still holds the
default `LabInfo()` — so `host.lab_info.metadata.get("site")` returns `None`
for every host, silently and forever. Gate on `source_lab` instead; read
`lab_info` later, from a test or instruction, where it is populated.
```

Code-constructed hosts (`UnixHost(..., products=[...])`) keep their explicit
list; providers apply only to hosts built from lab data.

(dev-tool-providers)=

## Dev-tool providers

The dev-tool twin of a product provider is
{func}`~otto.host.dev_tool.register_dev_tool_provider`, with the same
authoring model: a `DevTool` implements `stage`, `install`, `uninstall` and
`is_installed`.

```python
from otto.host import register_dev_tool_provider


def _provide(host):
    if host.os_type in ("unix", "busybox"):
        return [TraceHelper()]
    return None


register_dev_tool_provider(_provide)
```

Providers run once per lab-ingested host, aggregate in registration order, and
dedupe by `DevTool.name`. Each attached tool is owned by the registering
project; how ownership decides which tools a walk installs is in
{ref}`dev-tool-ownership`.
