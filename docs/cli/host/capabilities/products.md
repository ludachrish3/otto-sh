# Products and lifecycle

*Reference.*

The `otto host` verbs and Python calls that stage, install, uninstall and clean
up a host's products, fetch their logs and handle their coverage data. To
declare a project's products in its settings, see
{doc}`../../../configuration/declared-products-tools`.

Full signatures: {class}`~otto.host.host.BaseHost` and the `Product` classes.

Every host carries a list of **products**: the units of software under test
that it deploys. A product is a small strategy object that knows how to stage,
install, check and uninstall itself; the host runs them in the right order.

## Synopsis

```text
Usage: otto host [host_id] stage [OPTIONS]
Usage: otto host [host_id] install [OPTIONS]
Usage: otto host [host_id] uninstall [OPTIONS]
Usage: otto host [host_id] cleanup [OPTIONS]
Usage: otto host [host_id] is-installed [OPTIONS]
Usage: otto host [host_id] is-uninstalled [OPTIONS]
Usage: otto host [host_id] is-clean [OPTIONS]
Usage: otto host [host_id] remove-coverage-dirs [OPTIONS]
Usage: otto host [host_id] coverage-dirs-clean [OPTIONS]
Usage: otto host [host_id] remove-staged-files [OPTIONS]
Usage: otto host [host_id] staged-files-absent [OPTIONS]
Usage: otto host [host_id] get-logs [OPTIONS]
Usage: otto host [host_id] get-product-logs [OPTIONS]
Usage: otto host [host_id] get-debug-logs [OPTIONS]
```

A typical session on one host:

```console
$ otto --lab bench1 host router1 install
$ otto --lab bench1 host router1 is-installed
$ otto --lab bench1 host router1 uninstall
$ otto --lab bench1 host router1 cleanup
$ otto --lab bench1 host router1 is-clean
```

On a host with no products, the verbs succeed and change nothing:

```console
$ otto --lab example_lab host local install

Output directory: /tmp/scratch-home/otto-xdir/host/20261207_043629_066_install
$ otto --lab example_lab host local is-installed
False
$ otto --lab example_lab host local is-uninstalled
True
```

To act on every host of a lab at once, use the matching `otto run` actions
instead ({doc}`../../run/index`).

## Options

`--owner PROJECT` narrows a verb to the products (and, where the verb covers
them, the dev tools) that project attached. Without it, the verb acts on every
product the host carries, whichever project declared it. See
[Who owns a product](#who-owns-a-product).

| Verb | Option | Default | Description |
| ---- | ------ | ------- | ----------- |
| `stage` | `--owner PROJECT` | all projects | Stage only this project's products. |
| `install` | `--stage-only` / `--no-stage-only` | `--no-stage-only` | Transfer the products but skip the install step. |
| | `--owner PROJECT` | all projects | Install only this project's products. |
| `uninstall` | `--get-product-logs` / `--no-get-product-logs` | on | Fetch product logs before uninstalling. |
| | `--get-debug-logs` / `--no-get-debug-logs` | on | Fetch the host's debug logs after uninstalling. |
| | `--owner PROJECT` | all projects | Uninstall only this project's products, and fetch only their logs. |
| `cleanup` | `--get-product-logs` / `--no-get-product-logs` | on | Passed to the `uninstall` step. |
| | `--get-debug-logs` / `--no-get-debug-logs` | on | Passed to the `uninstall` step. |
| `is-installed` | `--owner PROJECT` | all projects | Ask about this project's products only. |
| `is-uninstalled` | `--owner PROJECT` | all projects | Ask about this project's products only. |
| `is-clean` | none | | |
| `remove-coverage-dirs` | `--owner PROJECT` | all projects | Sweep only this project's products. |
| `coverage-dirs-clean` | `--owner PROJECT` | all projects | Ask about this project's products only. |
| `remove-staged-files` | `--owner PROJECT` | all projects | Remove only this project's products' and dev tools' files. |
| `staged-files-absent` | `--owner PROJECT` | all projects | Ask about this project's entries only. |
| `get-logs` | `--product` / `--no-product` | on | Fetch product logs. |
| | `--debug` / `--no-debug` | on | Fetch the host's debug logs. |
| | `--require-product-logs` / `--no-require-product-logs` | off | Fail when no product log was retrieved. |
| | `--dest PATH` | the command's output directory | Local base directory for the logs. |
| | `--owner PROJECT` | all projects | Fetch only this project's product logs. |
| `get-product-logs` | `--dest PATH` | the command's output directory | Local base directory for the logs. |
| | `--owner PROJECT` | all projects | Fetch only this project's product logs. |
| `get-debug-logs` | `--dest PATH` | the command's output directory | Local base directory for the logs. |

Every verb also takes `-h`/`--help`. `cleanup` and `is-clean` take no
`--owner`; see [Who owns a product](#who-owns-a-product).

## Installing

`install` works in three layers, and stops at the host's first failure:

1. **Check.** It reads every product's `is_installed` before anything is
   staged.
2. **Stage.** It stages every product that is not installed yet.
3. **Install, in waves.** It installs those products in one wave per distinct
   `install_order`, lowest first, the products of a wave in declaration order,
   one at a time.

A failed check or stage installs nothing, and a failed wave starts no later
wave. {ref}`install-waves` has the wave rules.

### What happens to a product that is already installed

`is_installed` is a plain question, and its answer decides what `install` does
with each product:

- **True** skips the product, unless its `is_current` answers False. The
  product is neither staged nor installed, and the run prints
  `<product>: skipped — already installed`.
- **False** lets the product be installed. That includes a False because the
  check could not read the host. Whether the install that follows reports a
  failure depends on the product: one whose install does nothing reports
  nothing.
- **An exception** comes back as the host's Error result, and nothing on that
  host is staged or installed.

Because the check runs before staging, a product's own `is_installed` must be
safe to call then: it should only read the host, and it must not depend on the
staged artifact being present.

There is no force mode. To install a product again, uninstall it first:

```console
$ otto --lab bench1 host router1 uninstall
$ otto --lab bench1 host router1 install
```

The one exception is an installed product that is not current
({ref}`class-entries`, ground rule 3): it is staged and installed again like one
that is not installed.

`--stage-only` stops after the stage layer, which is useful for checking that
every artifact reaches the host before you commit to an install:

```console
$ otto --lab bench1 host router1 install --stage-only
```

An already-installed product is passed over with or without `--stage-only`.
`stage` on its own, by contrast, never asks `is_installed`: it stages every
product again, installed or not.

## Uninstalling and cleaning up

`uninstall` runs in waves too, highest `install_order` first, and inside a wave
in reverse declaration order, one product at a time. **The order is the
contract:** product logs come off the host once, before the first wave, and
debug logs come off after the last, so the debug logs include the teardown.

It is best-effort throughout: every product is attempted even if one fails, and
a failed log fetch is recorded as a failure but never stops the uninstall. The
result is the failure of the first product declared, else a failed product-log
fetch, else a failed debug-log fetch, else success.

```console
$ otto --lab bench1 host router1 uninstall --no-get-debug-logs
```

`cleanup` does strictly more than `uninstall`, in this order:

1. `uninstall` (with the log flags you passed);
2. remove the products' coverage data (`remove-coverage-dirs`);
3. remove every dev tool (`uninstall-dev-tools`);
4. remove the files staged for products and tools (`remove-staged-files`);
5. remove the toolchain tools (`remove-toolchain-tools`).

Each step runs even if an earlier one failed, and the first failure is the
result. `uninstall` leaves coverage data, dev tools and staged files on the
host: uninstalling unloads, and cleaning up removes what otto placed.

```console
$ otto --lab bench1 host router1 cleanup
$ otto --lab bench1 host router1 is-clean
```

## Checking a host's state

The predicate verbs print `True` or `False` and exit 0 for `True` and 1 for
`False` ({ref}`host-exit-codes`):

| Verb | `True` when |
| ---- | ----------- |
| `is-installed` | The host has at least one product and every one is installed. A host with no products is **not** installed. |
| `is-uninstalled` | No product is installed, which includes a host with no products. |
| `is-clean` | No product is installed, and no dev tool, coverage data, staged file or toolchain tool is present. |
| `coverage-dirs-clean` | No `.gcda` counter and no empty directory is left under any instrumented product's `cov_dir`. |
| `staged-files-absent` | Every file `remove-staged-files` would remove is confirmed gone. An empty stage directory does not count. |

A host with some products installed and some not is neither installed nor
uninstalled, so `is-installed` and `is-uninstalled` both print `False` for it.

```bash
otto --lab bench1 host router1 is-clean || otto --lab bench1 host router1 cleanup
```

`is-clean`, `coverage-dirs-clean` and `staged-files-absent` ask the host rather
than guess: under a dry run they refuse instead of reporting a host clean that
nobody looked at, and a probe that cannot tell raises.

## Coverage data and staged files

`remove-coverage-dirs` removes only `.gcda` counter files, and the directories
they leave empty, under each instrumented product's `cov_dir`. A `cov_dir` that
holds anything else keeps it, and keeps its parents. It applies to instrumented
products only, never on an embedded board, and a host with none is sent
nothing. {ref}`The coverage lifecycle <cov-dir-lifecycle>` describes when otto
runs it.

`remove-staged-files` removes the file each product and dev tool staged, by its
declared path (`<stage_dir>/<artifact basename>`), then each declared
`stage_dir` that is empty, deepest first. It covers `shell` products, a
tarball `docker_image`, `kmod` products and the kernel-module dev tools. It
never removes the host's `default_dest_dir` or the login home. The file is
named by its declaration, not by a record that otto put it there, so a
same-named file in that directory is removed too, even on a host where the
product was never installed. A directory that is missing, not empty, or that
the session cannot remove is kept and logged; a file that exists and cannot be
removed is an error. {ref}`The staged-file lifecycle <staged-file-lifecycle>`
has the details.

```console
$ otto --lab bench1 host router1 remove-coverage-dirs --owner myproject
$ otto --lab bench1 host router1 staged-files-absent
```

## Who owns a product

On a shared host, several projects may each attach products. Each product
carries its project as its *owner*, and `--owner PROJECT` (Python `owner=`)
narrows a verb to that project's products. `None`, the default, means all of
them. That is what keeps one project's `install` off another project's
products.

The empty-list rule applies to the *filtered* list, so a project with nothing
on the host is not reported installed because of another project's products:

```console
$ otto --lab bench1 host router1 is-installed --owner myproject
```

`cleanup` and `is-clean` have no `--owner`. Both reach past products into the
host's toolchain tools, which every project on the host shares, so there is no
per-project answer to give. A project that wants to tear down only its own work
uses `uninstall --owner` followed by `uninstall-dev-tools --owner`.

## Log retrieval

`uninstall` fetches product logs **before** tearing anything down and debug logs
**after**, so the debug logs include the teardown. Both halves can also be
fetched directly:

| Verb | Python | Fetches |
| ---- | ------ | ------- |
| `get-logs` | `await host.get_logs(product=True, debug=True)` | Both halves. `require_product_logs=True` makes an empty product-log fetch a failure. |
| `get-product-logs` | `await host.get_product_logs()` | Each product's `get_logs(host, dest=dest)` hook, then its `get_debug_logs(host=host, dest=dest)` hook, which fetches its own `debug_log_globs`. |
| `get-debug-logs` | `await host.get_debug_logs()` | The host's `debug_log_globs`. |

```console
$ otto --lab bench1 host router1 get-logs
$ otto --lab bench1 host router1 get-logs --no-debug --require-product-logs
$ otto --lab bench1 host router1 get-product-logs --owner myproject --dest ./triage
$ otto --lab bench1 host router1 get-debug-logs --dest ./triage
```

Retrieving zero logs is success. All three are best-effort: every product is
asked, both halves, even after one fails, and the first failure is the result.
`--require-product-logs` with `--no-product` is a contradiction and is refused
at once, with exit code 2:

```console
$ otto --lab example_lab host local get-logs --no-product --require-product-logs
require_product_logs cannot be satisfied when product logs are not gathered: the
product-log haul it requires is the step being skipped. Gather product logs, or drop the
requirement.
```

### Where the logs land

Files land in a fixed tree, keyed by host ID and then product, the same way the
coverage pipeline keys its output ({ref}`the run tree <run-tree>`):

```text
<run>/logs/<host_id>/<product>/product/   each product's own logs
<run>/logs/<host_id>/<product>/debug/     each product's debug_log_globs
<run>/logs/<host_id>/debug/               the host's debug_log_globs
```

`<run>` is the command's output directory unless you pass `--dest` (Python
`dest=`). From Python, `host.log_dest()` returns `<run>/logs/<host_id>` without
creating anything.

### Debug log globs

A product carries a `debug_log_globs` of its own, fetched into that product's
`debug/` directory. The host's own `debug_log_globs` is a host field, settable
per host class, per OS profile and per host in `lab.json`, and is swept once
into `logs/<host_id>/debug/`:

```json
{
    "ip": "10.10.200.12",
    "debug_log_globs": ["/var/log/messages", "/var/log/myapp/*.log"]
}
```

Each entry is a remote path. An entry with a glob character is expanded on the
device with `glob`, so a host family without that capability (embedded, today)
must declare concrete paths or override `get_debug_logs`: a pattern there fails
loudly rather than silently fetching nothing. A product's own
`debug_log_globs` follows the same rules.

## Defining a product

The common case, one artifact matched to hosts with optional install,
uninstall and check commands, needs no code: declare it as a `[[products]]`
entry in `settings.toml` ({doc}`../../../configuration/declared-products-tools`).
What follows is the code path, for anything richer.

To change what one kind of product does, subclass that kind's class
(`ShellProduct`, `KmodProduct`, `DockerImageProduct`, `EmbeddedProduct`) and
override the hook that differs; {ref}`class-entries` has the table, the rules
and a worked example per kind. For an artifact with steps of its own, subclass
`Product`, or `ArtifactProduct` for one file staged with `host.put`, or
`ShellProduct` as below, and implement the project-specific halves:

```python
from otto.host import ShellProduct, staged_path


class MyApp(ShellProduct):
    async def install(self, host):
        tarball = await staged_path(self, host)
        return await host.run(f"mkdir -p /opt/myapp && tar xzf {tarball} -C /opt/myapp")

    async def uninstall(self, host):
        return await host.run("rm -rf /opt/myapp")

    async def is_installed(self, host):
        return (await host.run("test -d /opt/myapp")).status.is_ok
```

`stage`, `install` and `uninstall` return a `Result`, usually whatever
`host.run` or `host.put` returned. The *failing* product's result is returned
whole, so the command's own exit status and output reach the process exit code.
A run where every product succeeds collapses to a plain success, since with
several products there is no single result to return. That includes a run that
passed over every product because each was already installed; the per-product
lines say what was done. An exception a product raises comes back as that
product's Error result rather than being raised.

### Attaching products to a host in code

```python
from pathlib import Path

from otto import Cred
from otto.host import Element, UnixHost

host = UnixHost(
    ip="10.0.0.1",
    element=Element(name="box"),
    creds=[Cred(login="u", password="p")],
    products=[MyApp(artifact=Path("dist/myapp.tgz"), stage_dir=Path("/opt"))],
)
```

## Python reference

| Method | `owner=` | Behaviour |
|--------|----------|-----------|
| `await host.stage()` | yes | Stage every product, installed or not; no install. |
| `await host.install(stage_only=False)` | yes | Pass over every installed product, stage the rest, then install them in waves by `install_order`, lowest first. |
| `await host.uninstall()` | yes | Product logs, then every product in waves, highest `install_order` first, then debug logs (best-effort). |
| `await host.is_installed()` | yes | True when there is at least one product and all are installed. |
| `await host.is_uninstalled()` | yes | True when no product is installed, also with none declared. |
| `await host.cleanup()` | no | `uninstall()`, then coverage data, dev tools, staged files and toolchain tools. |
| `await host.is_clean()` | no | True when no product, dev tool, coverage data, staged file or toolchain tool is present. |
| `await host.install_product(product)` | n/a | Install one product and log the outcome; the seam a custom host class overrides to install differently on its hardware. |
| `await host.uninstall_product(product)` | n/a | The uninstall counterpart of `install_product`. |

With no products, `stage`, `install` and `uninstall` succeed without doing
anything, and `is_installed()` is `False`.

### Coverage hooks

| Method | Behaviour |
|--------|-----------|
| `await product.prepare_coverage(host)` | Puts this product's counters on disk before a fetch; the default succeeds and does nothing. |
| `await product.reset_coverage(host)` | Zeroes this product's counters; the default deletes every `.gcda` under `cov_dir`. |

See {doc}`../../../architecture/subsystems/coverage/index` for how the fetcher
and the clean paths call these.

## See also

- {doc}`../../../configuration/declared-products-tools`: declaring products in settings.
- {doc}`dev-tools`: dev tools and toolchain tools.
- {ref}`install-waves`: how `install_order` groups products into waves.
- {doc}`../../run/index`: the lab-wide `otto run` actions.
