# Exit codes

*Reference.*

How a command's exit code follows from its result.

Every command derives its exit code from the {class}`~otto.result.Result` it
returns:

| Outcome | Exit code |
| --- | --- |
| Success (including `Status.Skipped`) | 0 |
| `Status.Failed` | 1 |
| `Status.Error` | 2 (Click also uses 2 for usage errors) |
| `Status.Unstable` | 3 |

`otto test` is the one command that reaches `Status.Unstable` without a
`Result`: a repeated run whose pass rate is below its `--threshold` exits 3,
and nothing else in `otto test` does (pytest's own code 3, an internal error in
pytest or a plugin, is reported as 2). The rule is under
[Repeating a test](test/index.md#repeating-a-test).

`otto host <id> probe` exits 3 when the lab data declares something the
device shows cannot work, and prints its whole report first. If the session
fails to open without contradicting a declaration, it exits 2. The rule is
under {ref}`probe-exit-code`.

Commands that run something on a host are ssh-like instead: they exit with the
remote command's own return code, or 255 when the command never ran because the
connection failed. Whether that exit code, and the command's output, mean the
same on every kind of host is answered on {ref}`Command contracts <command-contracts>`.

The setup checks, `otto link check` and `otto tunnel check`, exit by their
verdicts instead: see {doc}`check-verdicts`.
