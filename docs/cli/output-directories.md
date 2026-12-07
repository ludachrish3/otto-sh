(invocation-output-directory)=
# Output directories

*Reference.*

Find the logs and artifacts a run wrote, and read the layout of a run
directory. To find where otto keeps its rebuildable caches instead, see
{doc}`workspace-home`.

## Where a run's directory is

Most commands create a fresh *run directory* before they start work, write
their log files and artifacts into it, and print its path as the last line:

```console
$ otto --lab example_lab host local exec "echo hi"
INFO     @localhost   | echo hi
INFO     @localhost > | hi

Output directory: /home/you/.otto/otto-xdir/host/20261207_043519_348_exec
```

Every run directory sits under its command's directory in the *xdir*, the one
tree that holds all of your runs:

```text
<xdir>/<command>/<timestamp>[_<subcommand>]/
```

The xdir is `--xdir` (or `OTTO_XDIR`), created if it is missing. Without
either it is `$OTTO_HOME/otto-xdir` (`~/.otto/otto-xdir` by default), one tree
for every project you run, outside them all. Library calls with no output
directory of their own write into the same tree — see
[Where a library call writes its output](../extend/python-library.md#where-a-library-call-writes-its-output).

```console
$ ls ~/.otto/otto-xdir/host
20261207_043507_169_exec  20261207_043519_348_exec  20261207_043520_576_exec
```

To keep a run's output in the project instead, pass `--xdir .`: the runs then
land in `./test/`, `./host/` and so on, beside the project's own files.

```console
$ otto --xdir . --lab example_lab test TestExample
```

Add a line to the project's `.gitignore` (and to its `.dockerignore` if it
builds images with the project root as the context) for each command directory
you run, such as `/test/` or `/run/`.

## How run directories are named

- `<command>` is the top-level command (`run`, `test`, `host` and so on), and
  `<subcommand>` is the leaf: the instruction name or the
  {doc}`host verb <host/index>`. Commands with no separate leaf (`test`,
  `monitor`) leave the suffix off: `test/<timestamp>/`.
- `<timestamp>` is the start time in UTC, to the millisecond
  (`YYYYMMDD_HHMMSS_mmm`), so directories sort in the order they ran.
- Hyphens in command names become underscores: `write-file` becomes
  `write_file`.

For example, `otto run install` started at 09:15:02.481 UTC on
December 7, 2026 writes into `<xdir>/run/20261207_091502_481_install/`.

## How old runs are removed

Every run directory otto creates holds an empty marker file, `.otto-run`. At
the start of a run, log retention (`--log-days`, 30 days by default) deletes
the run directories that are older than the limit, and only those that have a
run's name **and** that marker. So a project's own
`test/20200101_000000_000/` under `--xdir .` is never touched. Retention never
follows a symbolic link, and skips an entry it cannot read. Run directories
made before otto wrote the marker (including any old `otto-output/` tree)
carry none and are never removed: delete them by hand.

```console
$ otto --log-days 7 --lab example_lab host local exec true
```

## Which commands create one

Read-only commands create no run directory: `otto reservation`,
`otto inventory`, `otto schema` and `otto init`, as well as `otto cov clean`
and the read-only {doc}`host verbs <host/index>` such as `ls`, `exists`,
`read-file`, `is-installed` and `is-uninstalled`.

`otto cov get` and `otto cov report` both write into the run directory. `get`
stages the counters it retrieves there, and `report` (unless you pass
`--dir`) renders its HTML report to `cov_report/` underneath it, the same as
`otto test --cov-report`.

A command from a project or plugin chooses with the `output_dir=` flag when it
is registered — see
[Metadata](../extend/extending-cli-reference.md#metadata).

(run-tree)=
## Inside a run directory

Everything a run writes that belongs to a *host* or to a *product* lands at
one documented path.  The `logs/` and `cov/` subtrees below are the contract,
and they share one shape below `<kind>/<host_id>/`:

```text
<run>/
  .otto-run                            the marker: otto made this run directory
  command                              how the run was started (below)
  console.log, verbose.log             the run's two log files (below)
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

(run-directory-files)=
### The command file and the log files

Besides its `.otto-run` marker, every run directory the `otto` command
creates holds three files of its own, beside the artifacts its command
writes:

- `command`: how the run was started, on one line you can paste back into a
  shell. Every otto environment variable that was set (`OTTOPATH` and each
  `OTTO_*` name) comes first as `NAME=value`, then the program's name
  (`otto`, or `python -m otto`) and every argument exactly as you typed it.
  The value of a secret option is written as `<hidden>` after its flag,
  the same mask `--dry-run` uses. A variable's value is written only when
  otto knows it is not a secret: `OTTOPATH`, `OTTO_HOME`, otto's machine
  settings, and each variable that sets one of the command's options that
  is not secret (`OTTO_LAB` and `OTTO_XDIR` among them). Any other `OTTO_*`
  variable, some of otto's own included, is written as `NAME='<hidden>'`.
  The file is written when the directory is created, so a run that fails
  or is interrupted still has it.
- `console.log`: the log records the console showed, at `--log-level`.
- `verbose.log`: every log record at INFO and above (DEBUG too with
  `--log-level DEBUG`), including the ones the console hid.

```console
$ cd ~/.otto/otto-xdir/host/20261207_043520_576_exec
$ ls -A
.otto-run  command  console.log  verbose.log
$ cat command
OTTOPATH=/work/acme OTTO_HOME=/home/you/.otto otto --lab example_lab -t host local exec 'echo hi'
```

To repeat a run a colleague left you, paste the `command` line into a shell.

When a command fails, both log files keep its traceback, with every frame's
local variables, whatever `--log-level` is: a crash's full traceback, the
one the console printed, and the frames of a failure the console showed as
a single `error:` line. The local variables of the libraries that handle
passwords (asyncssh, telnetlib3, aioftp and a few others) are left out, in
the files as on the console.

## See also

- {doc}`global-options`: `--xdir`, `--log-days` and the logging options.
- {doc}`workspace-home`: what else lives under `OTTO_HOME`.
- [Where a run's files go](test/index.md#where-a-runs-files-go): the
  per-test directories of an `otto test` run.
