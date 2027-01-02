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

(when-otto-is-stopped)=

## When otto is stopped or your connection drops

If your connection dropped while otto was running a command, that command is
normally not still running on the host: otto stops it. The exceptions are
listed below.

Ctrl-C, `kill`, and closing the terminal or losing the connection to the
machine otto runs on all do the same: otto stops the commands it is running on
your hosts and closes its connections. It has 10 seconds for that
(`OTTO_TEARDOWN_DEADLINE`, {doc}`environment-variables`). When otto ends with
an error, it stops what it still runs in the same way, and keeps the exit code
of the error. A command that ignores the stop takes up to about five seconds.

| What ends otto | Exit code |
| --- | --- |
| The terminal was closed (SIGHUP) | 129 |
| Ctrl-C (SIGINT) | 130 |
| `kill` (SIGTERM) | 143 |

Press Ctrl-C a second time and otto exits at once, with its cleanup unfinished.

Once the terminal is closed, otto prints nothing more to it. If the command
writes a run directory, what otto logs from then on is in its log files
({ref}`run-directory-files`).

To keep otto running after you log out, start it with `nohup otto ...`.

A command can be left running on a host in these cases:

- it runs in a docker container: what otto stops is the `docker exec` on the
  parent host ({ref}`docker-exec-stop` has the workaround)
- otto was killed with `kill -9`, crashed, or its machine lost power
- the network to the host was down
- the cleanup was cut short, by a second Ctrl-C or the 10 seconds
- otto ended with an error while your own Python code had typed the command with
  a session's `send()`, or at the prompt of a program it had started there: otto
  does not know that such a command is still running
- otto was stopped just as it was ending, while a background task of your own
  Python code was still inside its own `open_context`

If your own code sets a time limit, such as `asyncio.wait_for`, and it runs out
while otto is ending, the host commands in its `finally` may not run to their end.

A command that has a terminal on the host, the default over ssh, normally ends
when its connection closes. One started with `--no-terminal`, and the commands
otto runs for its own work, do not. {ref}`What the stop reaches
<exec-stop-reach>` has the details for each kind of host.
