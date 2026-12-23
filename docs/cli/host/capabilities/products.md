# Products and lifecycle

*Reference.*

The Python calls and `otto host` verbs that stage, install, uninstall and
clean up a host's products, fetch their logs and handle their coverage. To
declare a project's products in its settings, see
{doc}`../../../configuration/declared-products-tools`.

Full signatures: {class}`~otto.host.host.BaseHost` and the `Product` classes.

Every host carries a list of **products** — units of software-under-test it
deploys. A product is a small injected strategy object; the host orchestrates.

## Defining a product

The common case — one artifact, matched to hosts, with optional
install/uninstall/check commands — needs no subclass at all: declare it as an
entry of `.otto/products.jsonnet` instead. See
{doc}`../../../configuration/declared-products-tools`. What follows is the
code path, for anything richer.

To change what one kind does, subclass that kind's class (`ShellProduct`,
`KmodProduct`, `DockerImageProduct`, `EmbeddedProduct`) and override the hook
that differs: {ref}`class-entries` has the table, the rules and a worked
example per kind. For an artifact with verbs of its own, subclass `Product`,
or `ArtifactProduct` for one file staged with `host.put`, or `ShellProduct`
as below, and implement the project-specific halves:

    from otto.host import ShellProduct, staged_path

    class MyApp(ShellProduct):
        async def install(self, host):
            tarball = await staged_path(self, host)
            return await host.run(f"mkdir -p /opt/myapp && tar xzf {tarball} -C /opt/myapp")
        async def uninstall(self, host):
            return await host.run("rm -rf /opt/myapp")
        async def is_installed(self, host):
            return (await host.run("test -d /opt/myapp")).status.is_ok

`stage`, `install`, and `uninstall` return a `Result` — usually just whatever
`host.run` / `host.put` handed back. The *failing* product's result is
returned whole, so the command's own retcode and output reach the process exit
code; a run where every product succeeds collapses to a bare success, since
with several products there is no single result to hand back. That includes a
run that passed over every product because each was already installed: the
per-product lines below say what was done.

`is_installed` is a plain predicate, and `host.install()` reads it for every
product before it stages anything:

- **True** skips the product, unless its `is_current` answers False. It is
  neither staged nor installed, and the run prints
  `<product>: skipped — already installed`.
- **False** permits installing it. That includes a False because the probe could
  not read the host. Whether the install that follows reports a failure depends
  on the product: one whose install is a no-op reports nothing.
- **An exception** comes back as the host's Error result, and nothing on that
  host is staged or installed.

Because it runs before staging, a product's own `is_installed` must be safe to
call then: it should only read the host, and it must not depend on the staged
artifact being present.

The lab-wide walks (`otto run install`, `status` and `status --full`)
ask every host at once by default and one product at a time on each host. One
product's `is_installed` can be running for several hosts at the same moment:
keep anything it remembers per host, never in one shared attribute.

There is no force mode. To install a product again, uninstall it first. The
one exception is an installed product that is not current
({ref}`class-entries`, ground rule 3).

## Injecting products

    host = UnixHost(ip="10.0.0.1", element=Element(name="box"), creds=[Cred(login="u", password="p")],
                    products=[MyApp(artifact=Path("dist/myapp.tgz"), stage_dir=Path("/opt"))])

## Lifecycle verbs

| Method | `owner=` | Behavior |
|--------|----------|----------|
| `await host.stage()` | yes | Stage every product (no install), installed or not. |
| `await host.install(stage_only=False)` | yes | Pass over every installed product, stage the rest, then install them in waves by `install_order`, lowest first, one product at a time (stage only, with `stage_only`). |
| `await host.uninstall()` | yes | Product logs, uninstall every product in waves, highest `install_order` first and in reverse declaration order, one product at a time, then debug logs (best-effort). |
| `await host.is_installed()` | yes | True iff ≥1 product and all installed. A partly installed host is not. |
| `await host.is_uninstalled()` | yes | True iff no product is installed (also with none declared). A partly installed host is neither installed nor uninstalled. |
| `await host.cleanup()` | no | `uninstall()`, then remove coverage data, dev tools, the files staged for products and tools, and toolchain tools. |
| `await host.is_clean()` | no | True iff no product, dev tool, coverage data, staged file, or toolchain tool is present. |

With no products, `stage`/`install`/`uninstall` are successful no-ops and
`is_installed()` is `False`. An exception a product raises comes back as that
product's Error result rather than being raised. {ref}`install-waves` has the
wave rules.

The five product verbs take `owner=` — the name of the project whose products to
act on (`None`, the default, means all of them). That is what keeps one project's
`install` off another project's products on a shared host; the empty-list rule
above applies to the *filtered* list, so a project with nothing here is not
reported installed by someone else's products. `cleanup()` and `is_clean()`
have no `owner=`: both reach past products into the host's dev tools and
toolchain tools, which are host-wide, so there is no per-project answer to give.

## Log retrieval

`uninstall()` gathers product logs **before** tearing anything down and debug
logs **after**, so the debug logs include the teardown. Both halves are also
callable directly:

| Method | Behavior |
|--------|----------|
| `await host.get_logs(product=True, debug=True)` | Both halves; `require_product_logs=True` makes an empty product haul a failure. |
| `await host.get_product_logs()` | Each product's `get_logs(host, dest=dest)` hook, then its `get_debug_logs(host=host, dest=dest)` hook — its own `debug_log_globs` (both best-effort). |
| `await host.get_debug_logs()` | Fetch the host's `debug_log_globs`. |

Retrieving zero logs is success. Files land in a documented tree, keyed by host
id and then product the way the coverage pipeline keys its own output — see
{ref}`the run tree <run-tree>`. `<run>` is the active command's output
directory unless a caller passes `dest=`.

A product carries a `debug_log_globs` of its own, hauled into that product's
`debug/` subtree by `get_debug_logs` on the product; the host-level
`debug_log_globs` below is swept once into `logs/<host_id>/debug/`.

The host's own `debug_log_globs` is a host field (settable per host class, per
OS profile, and per host in `lab.json`) holding remote paths — a pattern entry
is expanded on the device by `glob`, so a host family without that capability
(embedded, today) declares concrete paths or overrides `get_debug_logs`; a
pattern there fails loudly rather than silently retrieving nothing. A
product's own `debug_log_globs` (above) follows the same rules through the
same helper, into that product's subtree instead of the host's.

## Coverage hooks

| Method | Behavior |
|--------|----------|
| `await product.prepare_coverage(host)` | Puts this product's counters on disk before a fetch; default is a no-op success. |
| `await product.reset_coverage(host)` | Zeroes this product's counters; default deletes every `.gcda` under `cov_dir`. |

See {doc}`../../../architecture/subsystems/coverage/index` for how the
fetcher and the clean paths call these.

## `install` options

```text
otto host <HOST_ID> install [--stage-only]
```

| Option | Description |
| ------ | ----------- |
| `--stage-only / --no-stage-only` | Transfer products but skip the install step |

A product whose `is_installed` answers True (and `is_current` does not answer
False) is passed over, with or without `--stage-only`: it is neither staged
nor installed, and the command prints
`<product>: skipped — already installed`. To install it again, uninstall it
first (`otto host <HOST_ID> uninstall`), then install.
