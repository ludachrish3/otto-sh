# otto cov get

*Reference.*

Fetch the coverage counters of every instrumented product on the lab's
coverage hosts and write one capture per host and product. To turn captures
into a report, see {doc}`report`; to collect coverage as part of a test run,
see {doc}`during-tests`.

## Synopsis

```text
Usage: otto cov get [OPTIONS]

Fetch .gcda from the lab's instrumented products; produce per-product captures.
```

```console
$ otto --lab my_lab cov get [--output PATH] [--tier NAME] [--ticket STR] [--note STR] \
    [--tester-name STR] [--tester-email STR] [--clean]
```

## What it does

`otto cov get` walks every host that `[coverage].hosts` selects, containers
included, and on each one every **product** whose build is instrumented:
Unix hosts and containers over the network, embedded boards over their
console. For each product it:

1. fetches the `.gcda` counters from the product's own `cov_dir`
   ({doc}`../../configuration/declared-products-tools`);
2. reads them with the toolchain the data calls for
   ({ref}`coverage-gcov-resolution`);
3. writes a `capture.json`, anchored to the commit you are on
   (`base_commit`), into `cov/<host_id>/<product>/` under the command's output
   directory ({ref}`the run tree <run-tree>`). The raw `.gcda` files and the
   `.info` tracefiles otto captured from them stay beside it for debugging.

Before it contacts a host, `otto cov get` runs the
[reservation gate](../reservation/index.md).

The tier you collect against decides what happens to the captures:

- **An `e2e`-kind tier** (the default). The captures stay in the output
  directory, like any other run artifact, and nothing is committed.
- **A `manual`-kind tier.** You must give `--ticket`. Each capture also
  records who tested (`--tester-name`, `--tester-email`) and is copied into
  the project's committed store, `.otto/coverage/manual/`, for you to commit.

Tier kinds are described in {doc}`tiers`.

## Options

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `--output`, `-o` | path | the command's per-invocation output directory | Directory to write the fetched counters and the captures into. They land in `cov/<host_id>/<product>/` under it. |
| `--tier` | string | the lab's only `e2e`-kind tier | Coverage tier to record on each capture. An unknown name, or no name when several `e2e`-kind tiers exist, is refused with the list of configured tiers. |
| `--ticket` | string | none | Ticket reference recorded on each capture. **Required** when `--tier` is a `manual`-kind tier; optional for any other kind. |
| `--note` | string | none | Free-text note recorded on each capture, of any kind. |
| `--tester-name` | string | your login name (`anon` when it has none) | Tester name recorded on a `manual`-kind capture. |
| `--tester-email` | string | `git config user.email`, read in the project's checkout | Tester email recorded on a `manual`-kind capture. When unset, the capture records no email rather than an empty one. |
| `--clean` | flag | off | After a successful retrieval, zero the counters of every product that captured, so a manual session can start from zero. A product that failed to capture keeps its counters. |
| `-h`, `--help` | flag | | Show the help and exit. |

`--tester-name` and `--tester-email` only matter for a `manual`-kind tier. An
`e2e`-kind capture records no tester, so against such a tier they have no
effect.

Without `--output`, the captures go to this invocation's output directory
under the xdir (`--xdir`, `$OTTO_XDIR`, default `$OTTO_HOME/otto-xdir`),
printed at the end of the command as `Output directory: …`
({ref}`invocation-output-directory`).

## Examples

Retrieve the lab's coverage against its only end-to-end tier:

```console
$ otto --lab my_lab cov get
```

Record a manual test session against a ticket, with a note:

```console
$ otto --lab my_lab cov get --tier manual --ticket PROJ-123 --note "verified failover via GDB"
```

The capture is copied into `.otto/coverage/manual/` under a name built from
the capture time, the ticket, the board and the product, for example
`20261207T090000Z-proj-123-router1-firmware.json`. Commit it so every later
report includes it:

```console
$ git add .otto/coverage/manual/
$ git commit -m "cov: manual verification for PROJ-123"
```

Record a session someone else ran, under their name:

```console
$ otto --lab my_lab cov get --tier manual --ticket PROJ-123 \
    --tester-name "Dana Ortiz" --tester-email dana@example.com
```

Collect into a directory you choose, then report it:

```console
$ otto --lab my_lab cov get --output /var/artifacts/nightly
$ otto --lab my_lab cov report /var/artifacts/nightly --dir ./cov_report
```

Retrieve what is there and zero the counters in the same step, ready for the
next manual session:

```console
$ otto --lab my_lab cov get --clean
```

A successful run prints the path of each capture, one per line, then a
summary line, `Coverage captured: <n> product(s) -> <cov dir>`. With
`--clean`, one line per product follows, as {doc}`clean` prints them
(`<host>/<product>: counters cleared`).

::::{md-tab-set}
:::{md-tab-item} CLI
```console
$ otto --lab my_lab cov get --tier manual --ticket PROJ-123
```
:::
:::{md-tab-item} Python
```python
import asyncio

import otto
from otto.coverage import get_coverage


async def main() -> None:
    async with otto.open_context(lab="my_lab"):
        report = await get_coverage(tier="manual", ticket="PROJ-123")
        for path in report.captures:
            print(path)
        print(f"{len(report.manual_captures)} copied into the manual store")


asyncio.run(main())
```
:::
::::

`get_coverage` applies every rule this page describes. It returns a
`GetReport` with the output's `cov_dir`, the resolved `tier`, the `captures`
written, the `manual_captures` copied into the store, and the `clean` report
when you passed `clean=True`. More on driving coverage from Python is in
{doc}`../../extend/python-library`.

## Requirements

`otto cov get` needs a `[coverage]` table in `.otto/settings.toml`
({ref}`coverage-configuration`) and a git repository. Resolving
`base_commit`, and remapping the hits of a modified working tree, both need
git. Outside a git repository the command refuses with a clean error;
`otto cov report --tier NAME=PATH` remains available for flows without git
({ref}`coverage-tier-name-path`).

The project root does not have to be the repository root. A project checked
out as a subdirectory of a larger repository (a monorepo) anchors its
captures against the enclosing repository: that repository's `HEAD` is the
`base_commit`, and its working tree decides whether the tree is modified.

## Refusals and exit codes

These refusals come in this order, before any host is touched:

1. No `[coverage]` table, a malformed `hosts` selector, or a selector that
   matches no host.
2. An unknown or ambiguous `--tier`.
3. A `manual`-kind `--tier` with no `--ticket`.
4. Nothing instrumented on any coverage host. The refusal lists every
   product's verdict ({ref}`coverage-tristate`).
5. A project root that is not in a git checkout.
6. An `--output` reused from an earlier collection that still holds products
   not yet captured, when that collection was at another tier or commit, or
   left no `.otto_cov_meta.json` saying which. The metadata file is shared by
   every product in the directory, so collecting again would capture the
   earlier counters against this collection's commit. Report the old
   directory first, at the commit the message names, or collect into a fresh
   `--output`. Reusing a directory at the same tier and commit, or one whose
   products are all captured, is fine.

After that, hosts are contacted. The command still fails when it produced no
capture at all, naming every host and product it searched.

| Exit | When |
| --- | --- |
| `0` | Every instrumented product captured (and, with `--clean`, every reset succeeded). |
| `1` | Any refusal not listed under `2`, a product that failed to fetch or capture, no capture at all, or a failed `--clean` reset. |
| `2` | A bad `--tier`, a missing `--ticket`, or an unusable `--output` (refusals 2, 3 and 6). |

Real messages, from a project whose tiers are `system` and `manual`:

```console
$ otto --lab example_lab cov get --tier bogus
Usage: otto cov get [OPTIONS]
Try 'otto cov get -h' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────────────────────────╮
│ Invalid value for --tier: unknown tier 'bogus'; configured tiers: system, manual                 │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

```console
$ otto --lab example_lab cov get --tier manual
Usage: otto cov get [OPTIONS]
Try 'otto cov get -h' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────────────────────────╮
│ Invalid value for --ticket: tier 'manual' is a manual-kind tier and requires a ticket            │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

In a lab whose coverage hosts carry no products at all:

```console
$ otto --lab example_lab cov get --tier manual --ticket PROJ-1
ERROR    otto cov get: no products on any coverage host — coverage cannot be collected.
```

### When some products fail

A product that fails does not stop the others. That includes a product whose
counters could not be fetched at all: a host that could not be reached, an
archive or dump command that failed, a transfer that broke off. A failed
fetch is named as `<host>/<product>: fetch failed: <reason>`.

The command names each failed product and exits `1`, but keeps every product
that did capture: its `capture.json` is written, a `manual`-kind capture is
copied into the store, and `--clean` resets it. The failed product's counters
stay on the host: fix the cause and run `otto cov get` again to capture them.

A product that cannot be fetched until a declaration changes says so instead:
an embedded product with no `dump_fn`, or a board with no binary loader.

A product rebuilt after it was deployed fails with
*"Coverage data does not match the current product build"*; its remedies are
under {ref}`coverage-report-stale-builds`.

(coverage-dirty-remap)=
## Locally modified builds

Manual testing often happens against a **locally modified** build: a printf
added and recompiled, or a GDB session poking at a running binary. Those
sessions still run instrumented code, so real counters exist, but their line
numbers describe the modified tree, not the committed one.

`otto cov get` notices a modified working tree (`git status --porcelain` is
not empty) and remaps the hits onto the **committed** line numbers before it
writes the capture. Hits on added or changed lines are dropped; unchanged
lines remap exactly, even when they moved. The capture records
`dirty_remap: true`, which the report's run table shows
({ref}`coverage-runs`). No diff is stored.

## The capture file

Each `capture.json` records one product's line and branch hits on one host,
in committed-code line numbers, and the commit those numbers belong to. A
`manual`-kind capture also records who tested and why:

```json
{
  "schema": 4,
  "tier": "manual",
  "product": "firmware",
  "base_commit": "4799f3f8d69b3d3604e82e50199efa2d807bbbc6",
  "dirty_remap": true,
  "captured_at": "2026-07-02T18:40:00Z",
  "tester": {"name": "dana", "email": "dana@example.com"},
  "ticket": "PROJ-123",
  "note": "verified failover via GDB",
  "labs": ["lab1"],
  "board": "router1",
  "files": {
    "src/foo.c": {
      "blob": "<git blob sha of src/foo.c at base_commit>",
      "lines": {"12": 3, "13": 1},
      "branches": {"12": [[0, 0, 2], [0, 1, 0]]}
    }
  }
}
```

| Field | Meaning |
| --- | --- |
| `schema` | The capture format version. otto reads and writes version `4` only; any other version is refused with *"re-capture with otto cov get"*. |
| `tier`, `product`, `board` | The tier credited, the product, and the host the counters came from. |
| `base_commit` | The commit whose line numbers the hits use. |
| `dirty_remap` | `true` when the hits were remapped from a modified working tree. |
| `captured_at` | When the capture was taken, in UTC. |
| `tester` | `name` and, when known, `email`. Only on a `manual`-kind capture. |
| `ticket`, `note` | What you passed to `--ticket` and `--note`, when you did. |
| `labs` | The labs the command ran against. |
| `files` | Per source file: its git `blob` at `base_commit`, `lines` (line number to hit count) and `branches` (line number to `[block, branch, taken]` triples; `taken` is `null` for a branch that was never reached). |

Each file's `blob` is the anchor that survives a rebase: the validity pass
checks manual captures against it ({ref}`coverage-validity`). An
`e2e`-kind capture has the same shape but no `tester`. At report time its
`base_commit` must equal the tree's current `HEAD`, and a modified working
tree only remaps its line numbers onto the current tree; it never goes
through the manual tier's validity pass
({ref}`coverage-report-stale-builds`).

## See also

- {doc}`clean`: zero the counters without fetching them.
- {doc}`report`: build the report from the captures.
- {doc}`three-tiers`: a manual, an end-to-end and a unit tier, step by step.
- {doc}`during-tests`: the collection `otto test --cov` runs.
