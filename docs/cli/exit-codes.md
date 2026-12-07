# Exit codes

*Reference.*

What each exit code from `otto` means, so a script or CI job can tell a failed
test from a usage mistake or from otto itself erroring. For the checks'
verdict-based codes, see {doc}`check-verdicts`.

## The codes at a glance

| Code | Meaning |
| --- | --- |
| `0` | Success. Also a skipped result, a dry run that printed its plan, and every `--help`, `--version` and listing |
| `1` | Failure: a test, a command or a check failed, or otto stopped with an error message (`error: ...`) |
| `2` | Usage error: an unknown option, a bad value or a missing `--lab`. Also a result with `Status.Error` |
| `3` | Unstable: a repeated `otto test` run whose pass rate fell below its `--threshold` |
| `4`, `5` | From `otto test`: pytest's usage-error and no-tests-collected codes |
| `130`, `143` | Interrupted: by Ctrl+C (SIGINT) or by SIGTERM. In general, 128 plus the signal number |
| `255` | A host command never ran because the connection failed |
| anything else | A host command's own exit code, passed through |

In a CI job, test the code rather than the output:

```bash
otto --lab bench test --all
case $? in
  0) echo "all tests passed" ;;
  1) echo "tests failed" ;;
  3) echo "flaky: below the stability threshold" ;;
  *) echo "otto could not run the tests" ;;
esac
```

## How a command's result becomes its code

Most commands return a {class}`~otto.result.Result`, and the exit code follows
from its `status`:

| Status | Exit code |
| --- | --- |
| `Status.Success` | 0 |
| `Status.Skipped` | 0 |
| `Status.Failed` | 1 |
| `Status.Error` | 2 |
| `Status.Unstable` | 3 |
| `Status.NotRun` | 0 on the command line (a dry run declined the command) |

A command that answers yes or no, such as `otto host <id> exists`, exits 0 for
yes and 1 for no.

You can read the same code from Python:

```{doctest}
>>> from otto.result import Result
>>> from otto.utils import Status
>>> Result(status=Status.Success).exit_code
0
>>> Result(status=Status.Failed).exit_code
1
>>> Result(status=Status.Unstable).exit_code
3
```

## Usage errors exit 2

Anything wrong with what you typed is a usage error, reported before the
command does any work. Click, the library otto's command line is built on,
uses exit code 2 for these:

```console
$ otto --lab example_lab --probe host local exec uptime
Usage: otto [OPTIONS] COMMAND [ARGS]...
Try 'otto -h' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────╮
│ Invalid value for --probe: --probe requires --dry-run/-n: it opens a         │
│ connection to each host the command names, which is only safe because a dry  │
│ run runs no command afterwards.                                              │
╰──────────────────────────────────────────────────────────────────────────────╯
```

```console
$ otto host local exec uptime
Error: Missing option '--lab' / '-l' (env var: 'OTTO_LAB'). See otto --list-labs.
```

Other common usage errors: a global option placed after the subcommand, an
unknown `--log-level`, an empty lab name such as `a++b`, a project in both
`-I` and `-E`, a project name that matches no project, and an options-class
value that does not validate.

## Errors otto reports exit 1

When otto cannot do what you asked, it prints one line starting `error:` and
exits 1. That covers a lab no source declares, an `OTTOPATH` root that does
not exist, no project found at all, an environment variable otto cannot
parse, and any other error otto raises with a message for you:

```console
$ otto --lab nosuch --list-hosts
error: Lab 'nosuch' is not declared by any configured source (acme/json#1). A
lab exists only once a 'labs' table entry (or a backend's list_labs) declares
it.
  acme/json#1: Lab 'nosuch' is neither declared in a 'labs' table nor matched by
any element's 'labs' patterns in:
  /work/acme/lab_data
```

An unexpected crash also exits 1, after printing its traceback. Both log files
in the run directory keep the full traceback either way
({ref}`run-directory-files`).

## Host commands pass through the remote code

Commands that run something on a host behave like `ssh`: they exit with the
remote command's own exit code.

```console
$ otto --lab example_lab host local exec "exit 7"
INFO     @localhost   | exit 7

Output directory: /home/you/.otto/otto-xdir/host/20261207_043519_920_exec
$ echo $?
7
```

Two cases differ:

- When the command never ran because the connection failed, the code is
  `255`, as with `ssh`.
- When the command exited 0 but otto still marked it failed (for example, its
  output did not match what was expected), the code is the status's, `1`.

Whether a command's exit code and output mean the same on every kind of host is
answered on {ref}`Command contracts <command-contracts>`.

## `otto test` uses pytest's codes

`otto test` exits with pytest's own code: `0` when every test passed, `1` when
a test failed, `4` for a pytest usage error, `5` when no test was collected.
Two codes differ from pytest's:

- `3` means only one thing: a repeated run (`--iterations` or `--duration`)
  with a test below its `--threshold`. The rule is under
  [Repeating a test](test/index.md#repeating-a-test).
- pytest's own `3`, an internal error in pytest or a plugin, is reported as
  `2`.

A selection that matches no test exits `1` with `No tests matched the
selection.`, and a test name no project knows is a usage error (`2`).

## Interrupted commands exit 128 plus the signal

Press Ctrl+C and otto cleans up, then exits `130` (128 + SIGINT). A SIGTERM
exits `143`. A second Ctrl+C, or cleanup running past
`OTTO_TEARDOWN_DEADLINE` (10 seconds by default), abandons the cleanup and
exits with the same code.

## Commands with their own codes

A few commands document codes of their own:

- `otto link check` and `otto tunnel check` exit by their verdicts: see
  {doc}`check-verdicts`.
- `otto init` exits 1 when any area fails validation and 2 for a bad flag
  value: see {doc}`init`.

## See also

- {doc}`global-options`: the options whose mistakes exit 2.
- {doc}`dry-run`: why a dry run exits 0.
- {doc}`test/index`: `otto test`'s exit codes in detail.
