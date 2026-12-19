# otto cov get

*Reference.*

Fetch the coverage counters of every instrumented product on the lab's
coverage hosts, one capture per host and product. To turn captures into a
report, see {doc}`report`.

`otto cov get` is the single retrieval command: it walks every host matched
by `[coverage].hosts`, and on each one every **product** whose build is
instrumented — Unix hosts over the network, embedded boards over the console.
Each product's counters are discovered under its own `cov_dir`
({doc}`../../configuration/declared-products-tools`), parsed with the
discovered toolchain, and written as one `capture.json` per host per product
(anchored to `base_commit`) plus debug artifacts — the raw `.gcda` and the
`.info` tracefiles otto captured from them — into
`cov/<host_id>/<product>/` under the command's output directory
({ref}`the run tree <run-tree>`).

`otto cov get` runs the [reservation gate](../reservation/index.md) before it
contacts a host.

By default `otto cov get` targets the lab's sole `e2e`-kind tier and
writes a capture that is **not** committed anywhere — it lives in the
output directory, the same as a run's other artifacts.  Selecting a
`manual`-kind tier switches the command into manual-capture mode: it
requires `--ticket`, annotates tester identity onto the capture, and
additionally copies the capture into the project's committed store at
`.otto/coverage/manual/`:

```bash
# Default: retrieve against the sole e2e-kind tier.
otto --lab my_lab cov get

# Manual session: anchor a capture, attach a ticket, commit it.
otto --lab my_lab cov get --tier manual --ticket PROJ-123 --note "verified failover via GDB"
```

A successful run prints one line per capture, then the summary; `--clean`
appends one reset line per product it zeroed:

```text
/path/to/output/cov/test1/myapp/capture.json
/path/to/output/cov/zephyr37-llext/cov_ext/capture.json
Coverage captured: 2 product(s) -> /path/to/output/cov
test1/myapp: counters cleared
zephyr37-llext/cov_ext: counters cleared
```

## Options

| Option | Description | Default |
|--------|-------------|---------|
| `--output, -o PATH` | Directory to write fetched coverage and per-product captures into | the command's standard per-invocation output directory |
| `--tier NAME` | Coverage tier to annotate onto each capture | the lab's sole `e2e`-kind tier (error if ambiguous or unknown, listing the configured tiers) |
| `--ticket STR` | Ticket reference annotated onto each capture. **Required** when `--tier` resolves to a `manual`-kind tier | none |
| `--note STR` | Free-text note annotated onto each capture | none |
| `--tester-name STR` | Tester name annotated onto each capture (`manual`-kind tiers only) | `getpass.getuser()` |
| `--tester-email STR` | Tester email annotated onto each capture (`manual`-kind tiers only) | `git config user.email`, omitted entirely (not annotated empty) when unset |
| `--clean` | Reset every product that captured — Unix and container counters under their `cov_dir`, embedded boards through `reset_fn` — after retrieval, for use before starting a manual session. A product that failed to capture keeps its counters | off |

`--ticket` and `--note` annotate a capture of any kind; only a
`manual`-kind tier requires `--ticket`. `--tester-name` and
`--tester-email` are only meaningful for a `manual`-kind retrieval: an
`e2e`-kind capture records no tester, so passing them against an
`e2e`-kind tier has no effect.

Retrieval requires a git repository — resolving `base_commit` and, for
a dirty tree, the offset remap both need it.  Outside a git repository,
`otto cov get` refuses with a clean error; `otto cov report`'s
`--tier NAME=PATH` escape hatch remains available for git-less flows
(see {ref}`coverage-tier-name-path`).  The project root does not have
to be the repository root: a project root checked out as a subdirectory of a
larger repository (a monorepo layout) anchors its captures against the
enclosing repository — its `HEAD` is the `base_commit`, and its working-tree
state decides dirtiness.

## Refusals

`otto cov get` calls {func}`~otto.coverage.get.get_coverage` with exactly its
parsed flags, so every refusal below is that function's. Before any host is
touched:

1. no `[coverage]` section, a malformed `hosts` selector, or a selector
   matching no host
2. an unknown or ambiguous `--tier`
3. a `manual`-kind `--tier` with no `--ticket`
4. nothing instrumented anywhere — the command refuses with every product's
   verdict
5. the project root is not a git checkout
6. no `--output` and no destination set for this invocation
7. an `--output` reused from an earlier collection that still holds products
   not yet captured, when that collection was at another tier or commit (or
   left no `.otto_cov_meta.json` saying which). The directory's metadata is
   shared by every product in it, so collecting again would capture the
   earlier counters against this collection's commit. Report the old
   directory first (`otto cov report` at the commit it names), or collect
   into a fresh `--output`. Reusing a directory at the same tier and commit,
   or one whose products are all captured, is fine

After that, hosts are touched: collection can still fail if it produced no
capture at all, naming every host and product searched.

A product that fails to capture does not stop the others, and neither does
one whose counters could not be fetched at all: a host that could not be
reached, an archive or dump command that failed, a transfer that broke off.
A failed fetch is a failed product, named as
`<host>/<product>: fetch failed: <reason>`. The command names each failed
product and exits `1`, but every product that did capture is kept: its
`capture.json` is written (and, for a `manual`-kind tier, copied into the
manual store), and `--clean` resets it. The failed product's counters stay
on the host — fix the cause and run `otto cov get` again to capture them.
A `kernel`-method product can lose them anyway: cleaning another
`kernel`-method product whose module is not loaded but whose counters the
kernel kept, on Linux 4.7 or later, resets every gcov counter on that host
({ref}`kmod-kernel-reset-limits`).
A product that cannot be fetched until a declaration changes says which
instead: an embedded product with no `dump_fn`, or a board with no binary
loader.

A bad `--tier`, `--ticket`, or `--output` exits `2`; every other refusal —
including the no-capture case above and a failed `--clean` — exits `1`.

(coverage-dirty-remap)=
## Locally-modified builds

Manual testing frequently happens against a **locally modified** build —
printf-and-recompile, a GDB session poking at a running binary.  These
sessions still run instrumented code, so real counters exist, but their line
numbers describe the modified tree, not the committed one.  `otto cov get`
detects a dirty working tree (`git status --porcelain` non-empty)
automatically and remaps the retrieved hits onto **committed-code line
numbers** before writing the capture — added/changed lines' hits are dropped,
unchanged lines remap exactly even when they've shifted.  The capture records
`dirty_remap: true`, which shows up in the report's run table (see
{ref}`coverage-runs`); no diff is stored.

## The capture file

Each `capture.json` — one per host per product — records line/branch hits in
committed-code coordinates, the commit they're anchored to, and — for
a manual capture — the human metadata:

```json
{
  "schema": 4,
  "tier": "manual",
  "product": "myproduct",
  "base_commit": "<commit sha>",
  "dirty_remap": true,
  "captured_at": "2026-07-02T18:40:00Z",
  "tester": {"name": "chris", "email": "chriscoll93@gmail.com"},
  "ticket": "PROJ-123",
  "note": "verified failover via GDB",
  "labs": ["lab1"],
  "board": "mps2_an385",
  "files": {
    "src/foo.c": {
      "blob": "<git blob sha of src/foo.c at base_commit>",
      "lines": {"12": 3, "13": 1},
      "branches": {"12": [[0, 0, 2], [0, 1, 0]]}
    }
  }
}
```

`base_commit` is the commit whose coordinates the line numbers mean;
each file's `blob` is the git blob SHA of that file at `base_commit`
— the rebase-tolerant anchor {ref}`coverage-validity` checks against.
An `e2e`-kind capture has the same shape but records no `tester`, and
carries `ticket`/`note` only when they were passed; at report time its `base_commit` acts as a strict guard — it
must equal the tree's current `HEAD` — and a dirty working tree only
triggers a line-number remap onto the current tree, never the manual
tier's validity pass (see {ref}`coverage-report-stale-builds`).
