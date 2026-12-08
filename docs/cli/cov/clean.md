# otto cov clean

*Reference.*

Zero the coverage counters of every instrumented product on the lab's coverage
hosts, without fetching anything, ahead of a fresh collection session. To
fetch the counters first, see {doc}`get`.

## Synopsis

```text
Usage: otto cov clean [OPTIONS]

Zero each instrumented product's counters on the lab's coverage hosts.
```

`otto cov clean` takes no options of its own besides `-h`/`--help`. The
global `--dry-run` (`-n`) works with it: each reset is printed as not run.

## When to use it

gcov counters add up: every run of an instrumented program adds its counts to
the `.gcda` files already there. Clean before a session whose coverage you
want to measure on its own, typically a manual test session:

```console
$ otto --lab my_lab cov clean
$ # ... exercise the target by hand ...
$ otto --lab my_lab cov get --tier manual --ticket PROJ-123
```

You often do not need it:

- `otto test` cleans by itself before a run with coverage on
  ({ref}`coverage-cov-clean-failures`), and again after it collects.
- `otto cov get --clean` fetches and then clears in one step.

Like `otto cov get`, `otto cov clean` runs the
[reservation gate](../reservation/index.md) before it contacts a host. It
writes nothing locally, so it creates no output directory.

## Examples

Clean every coverage host:

```console
$ otto --lab my_lab cov clean
```

Each reset product prints a line such as `router1/firmware: counters
cleared` ({ref}`the lines it prints <coverage-clean-output>`).

Preview what would be reset, without touching a host:

```console
$ otto --lab my_lab --dry-run cov clean
```

A host with no instrumented product is listed rather than skipped silently:

```console
$ otto --lab example_lab cov clean
example-device: no instrumented products
```

::::{md-tab-set}
:::{md-tab-item} CLI
```console
$ otto --lab my_lab cov clean
```
:::
:::{md-tab-item} Python
```python
import asyncio

import otto
from otto.coverage import clean_coverage


async def main() -> None:
    async with otto.open_context(lab="my_lab"):
        report = await clean_coverage()
        for host, product in report.cleared:
            print(f"{host}/{product}: counters cleared")
        for failed in report.failed:
            print(f"{failed.key.label}: {failed.reason}")
        if not report.ok:
            raise SystemExit(1)


asyncio.run(main())
```
:::
::::

`clean_coverage` never raises for a failed reset: it returns a `CleanReport`
whose `failed` list names each one, and whose `ok` is false when any reset
failed.

## What gets reset

The clean walks every host `[coverage].hosts` selects, containers included and
the otto runner itself excluded, and resets each instrumented product on it,
one product at a time. A product that is not a coverage build is left alone.
Each kind of product resets its own way:

| Product | How its counters are zeroed |
| --- | --- |
| Unix host or container | Deletes the `.gcda` files under the product's `cov_dir`, then the directories that removal left empty (see below). |
| {doc}`Kernel module <instrumenting/kernel-modules>` | Writes its sysfs `reset` file; with `coverage = "kernel"`, zeroes its own entries in the kernel's gcov tree. |
| Embedded board | Calls the product's exported `reset_fn` over the console. {ref}`coverage-embedded-reset` shows what that export looks like and the two rules it must follow. |

A coverage directory that does not exist yet has nothing to clear and counts
as cleared: gcov creates it when the product first exits, and a reboot empties
`/tmp`. One that exists but cannot be cleared is a failure.

(coverage-clean-directories)=
## Which directories it removes

Once the counters are gone, the clean tries to remove every directory below
the `cov_dir` that held a counter it removed: deleting
`<cov_dir>/a/b/c.gcda` makes it try `a/b`, then `a`. It works deepest first,
and a directory that still holds anything stays. A directory holding a file of
your own is kept, and so is every directory above it. A directory below the
`cov_dir` that was already empty, or that never held a counter, is not the
clean's to remove.

Last, the clean removes the `cov_dir` itself when it is empty, and keeps it
when anything at all is left in it: a file of your own, or an empty directory
the clean did not empty. Nothing above the `cov_dir` is ever touched. A
`cov_dir` that is a symbolic link stays, and so does the directory it points
to.

```text
before                         after otto cov clean
/tmp/firmware/                 /tmp/firmware/
├── .keep                      └── .keep
└── src/
    ├── main.gcda
    └── net/
        └── arp.gcda
```

Without the `.keep` file, `/tmp/firmware` itself would be removed too.

The next run creates the `cov_dir` again when it writes its first counters
(gcov, `otto_kmodcov` and the kernel's copy all create the directories they
write into), and the next `otto test` does not mistake a `cov_dir` the clean
removed for lost coverage.

One kind is the exception: a `docker_image` product's `cov_dir` is the source
of its running container's bind mount. Removing it would leave the container
writing into a deleted directory, so its emptied `cov_dir` is always kept.

The removal runs with the privilege that wrote the counters, so a kernel
module's root-owned tree (written with sudo) is removed with sudo too.
Removing a directory is best effort: one the clean cannot remove (a
permission error, say) is left in place and does not fail the clean, since
the counters are already gone. `otto run cleanup` goes further and removes
every empty directory under the `cov_dir`, the `cov_dir` included
({ref}`the coverage lifecycle <cov-dir-lifecycle>`).

```{important}
A `cov_dir` you created in advance with an owner, mode or ACL a product
relies on (a daemon running as another user, say) is removed once the clean
empties it. The next write must then create it with the writer's own owner
and umask, which fails when the writer may not create it there. Keep any file
in such a `cov_dir`, a `.keep` for example, and the clean always leaves the
directory in place.
```

## Running processes keep their counts

A process that is still running holds its counts in memory, so deleting its
`.gcda` files does not zero it: it writes the old counts back when it exits.
{ref}`coverage-clean-running-process` gives the order that does zero it. A
process that exits while the clean runs can also lose its counts outright.

(coverage-clean-output)=
## Output and exit codes

The command prints one line per host and product:

| Line | Meaning |
| --- | --- |
| `<host>/<product>: counters cleared` | The reset succeeded, or there was nothing to clear. |
| `<host>/<product>: not run (dry run)` | `--dry-run` declined the reset. |
| `<host>: no instrumented products` | The host carries no coverage build. |
| `<host>/<product>: <reason>` (in red) | The reset failed; the reason names the fix. |

| Exit | When |
| --- | --- |
| `0` | Every reset succeeded, or was declined by `--dry-run`. |
| `1` | Any reset failed; no `[coverage]` table; a malformed `hosts` selector; or a selector that matches no coverage host. |

A selector that matches nothing is refused before any host is contacted:

```console
$ otto --lab example_lab cov clean
ERROR    nothing to clean: pattern 'device' fullmatches none of the 2 host(s) this run may walk,
         so the selection is empty and nothing would be contacted.

         Host patterns are FULL matches, never substring searches. To match by prefix,
         append a wildcard — 'device.*' — wrapping any alternation first, as
         '(device).*'.
```

## See also

- {doc}`get`: fetch the counters, optionally cleaning afterwards with `--clean`.
- {doc}`long-running`: zero and flush a process that keeps running.
- {doc}`during-tests`: the clean `otto test` runs before and after a run.
