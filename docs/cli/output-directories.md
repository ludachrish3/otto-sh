(invocation-output-directory)=
# Output directories

*Reference.*

Where a run writes its logs and artifacts, and the layout inside a run directory.

Most commands create a per-invocation output directory under the xdir
before the command body runs; the run's log files and artifacts are
written there, and the path is printed at the end of the run
(`Output directory: ...`). Every run's directory sits under its command's
directory in the xdir:

```text
<xdir>/<command>/<timestamp>[_<subcommand>]/
```

The xdir is `--xdir` (or `OTTO_XDIR`), created if it is missing. Without
either it is `$OTTO_HOME/otto-xdir` (`~/.otto/otto-xdir` by default), one tree
for every project you run, outside them all. Library calls with no output
directory of their own write into the same tree — see
[Where a library call writes its output](../extend/python-library.md#where-a-library-call-writes-its-output).
To keep a run's output in the project instead, pass `--xdir .`: the runs then
land in `./test/`, `./host/` and so on, beside the project's own files, so add
a line to the project's `.gitignore` (and to its `.dockerignore` if it builds
images with the project root as the context) for each command directory you
run, such as `/test/` or `/run/`.

- `<command>` is the top-level subcommand (`run`, `test`, `host`, ...)
  and `<subcommand>` is the leaf — the instruction name or {doc}`host verb <host/index>`.
  Commands with no distinct leaf (`test`, `monitor`) omit the suffix:
  `test/<timestamp>/`.
- `<timestamp>` is UTC with millisecond precision
  (`YYYYMMDD_HHMMSS_mmm`), so directories sort chronologically.
- Hyphens in command names become underscores (`write-file` →
  `write_file`).
- Every run directory otto creates holds an empty marker file, `.otto-run`.
  Log retention (`--log-days`) deletes a directory only when it has a run's
  name AND that marker and is older than the limit, so a project's own
  `test/20200101_000000_000/` under `--xdir .` is never touched. It never
  follows a symbolic link, and an entry it cannot read is skipped. Run
  directories made before otto wrote the marker (including any old
  `otto-output/` tree) carry none and are never pruned: delete them by hand.

When a command fails, both log files (`console.log` and `verbose.log`) keep
its traceback, with every frame's local variables, whatever `--log-level`
is: a crash's full traceback, the one the console printed, and the frames
of a failure the console showed as a single `error:` line. The local variables of the libraries that handle
passwords (asyncssh, telnetlib3, aioftp and a few others) are left out, in
the files as on the console.

Read-only commands create no directory: `otto reservation`, `otto inventory`,
`otto schema`, and `otto init` opt out entirely, as do `otto cov clean` and
read-only {doc}`host verbs <host/index>` such as `ls`, `exists`, `read-file`,
`is-installed`, and `is-uninstalled`.  `otto cov get` and `otto cov report` both write into it —
`get` retrieves counters and stages them there, and `report` (absent an
explicit `--dir`) renders its HTML report to `cov_report/` underneath it, the
same as `otto test --cov-report`.  Third-party commands control this with the
`output_dir=` flag at registration — see
[Metadata](../extend/extending-cli-reference.md#metadata).

(run-tree)=
## Inside a run directory

Everything a run writes that belongs to a *host* or to a *product* lands at
one documented path.  The `logs/` and `cov/` subtrees below are the contract,
and they share one shape below `<kind>/<host_id>/`:

```text
<run>/
  .otto-run                            the marker: otto made this run directory
  logs/<host_id>/<product>/product/    each product's own get_logs output
  logs/<host_id>/<product>/debug/      that product's debug_log_globs haul
  logs/<host_id>/debug/                the host's own debug_log_globs haul
  cov/<host_id>/<product>/             .gcda at their paths under cov_dir,
                                       board.info, board.resolved.info,
                                       capture.json or capture.failed
  cov/.otto_cov_meta.json              what the collection recorded: tier,
                                       commit, source roots, toolchains
  cov_report/                          the rendered HTML report
  <module>/[<Class>/]<test>/           one directory per test (otto test)
```

- `<host_id>` is the host's otto id; `<product>` is the product's `name`.
- A product's name must be a single path segment: no `/`, `\` or NUL inside
  it, and not `.` or `..` — a dot *within* a name (`agent.v2`) is fine.
  `debug` is **reserved**, because it names a sibling directory of the
  product directories under `logs/<host_id>/`.  A bad name is refused when
  settings or lab data load, never at first write.
- **The two subtrees differ in when they appear.**  Log retrieval lays out
  the host's `debug/` shell and each product's `product/` and `debug/`
  shells before it calls any hook, so an empty `debug/` means "nothing
  matched", not "nothing ran".  The coverage side is the opposite: a product's directory is
  created only once counters are known to exist, and a failed transfer takes
  the half-filled directory back out — so a missing `cov/<host_id>/<product>/`
  means nothing was retrieved.  {ref}`coverage-run-tree-product` says what
  each file in it is.

`cov_report/` and the per-test directories are the run dir's other tenants:
the report renderer writes the first, and the second mirror each test's
pytest ID — see [Where a run's files go](test/index.md#where-a-runs-files-go).

`<run>` is the per-invocation output directory above, unless a caller passes
an explicit destination: `dest=` on the log verbs, or `--cov-dir`, which
names a run directory and stages coverage into its `cov/`.
