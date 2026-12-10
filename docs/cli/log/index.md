# otto log

*Reference.*

Work on the log files of a run that has ended. The group has one command,
`otto log sort`, which rebuilds a run's `synchronous.log`: the run's log
grouped by host instead of by time
({ref}`what the file holds <synchronous-log>`).

A run writes `synchronous.log` itself as it ends, so you need this command
only for a run that never got that far: one that crashed, was killed, or ran
under an otto older than the file.

```{raw} html
:file: ../../_static/generated/termynal/help-log.html
```

## Synopsis

```text
otto log sort OUTPUT_DIR
```

(log-sort)=
## sort

```bash
otto log sort ~/.otto/otto-xdir/run/20261210_150000_123_deploy
```

`OUTPUT_DIR` is the run's output directory, the one that holds `verbose.log`
({doc}`../output-directories` says where a run's directory is). The command
reads that `verbose.log`, writes `synchronous.log` beside it, and prints the
path of the file it wrote. A `synchronous.log` already there is replaced.

The file is the same one the run would have written: both are built from
`verbose.log` and the run's `command` file, by the same code. Rebuilding a
finished run's file therefore changes nothing in it.

It also works for a run of a project that turned the file off
({ref}`logging-synchronous-log`): that setting stops otto writing the file by
itself, not this command.

The command needs no lab and no project, contacts no host, and makes no
output directory of its own. It exits 1, with one line on standard error,
when `OUTPUT_DIR` is not a directory or holds no `verbose.log`.

A `verbose.log` written by an otto that did not yet tag its lines with a lane
has nothing to group by: its `synchronous.log` is one `main` section holding
every line.
