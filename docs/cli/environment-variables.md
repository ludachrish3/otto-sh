# Environment variables

*Reference.*

The environment variables `otto` reads, and the global option each one backs.

Most environment variables below back a {doc}`global option <global-options>`;
where one does, the flag always wins when both are present.  `OTTOPATH`,
`OTTO_HOME`, `OTTO_TEARDOWN_DEADLINE`, `OTTO_INIT_TIMEOUT`, `OTTO_SSH_DEBUG`,
`PYDANTIC_DISABLE_PLUGINS` and `COLUMNS` have no flag.

A project can give its own flags a variable too; those are the project's, not
otto's, and are not listed here ({ref}`option-value-sources`).

| Variable | Backs | Notes |
| --- | --- | --- |
| `OTTO_LAB` | `--lab` / `-l` | Combine several with `+` |
| `OTTO_XDIR` | `--xdir` / `-x` | Defaults to `$OTTO_HOME/otto-xdir` |
| `OTTO_FIELD_PRODUCTS` | `--field` / `--debug` | |
| `OTTO_CONCURRENCY` | `--concurrency` / `--no-concurrency` | `0`, `false`, `no` or `off` takes independent steps one at a time; the `concurrency` key of the user settings file is read when this is unset. See {doc}`concurrency` |
| `OTTO_LOG_DAYS` | `--log-days` | |
| `OTTO_LOG_LEVEL` | `--log-level` | |
| `OTTO_LOG_RICH` | `--rich-log-file` | |
| `OTTOPATH` | *(no flag)* | The project roots under test. Required when a development project is under test. See [Projects, project roots and OTTOPATH](../overview.md#projects-project-roots-and-ottopath) |
| `OTTO_HOME` | *(no flag)* | otto's user-level home; defaults to `~/.otto`.  Holds one workspace home per `OTTOPATH` set, and `otto-xdir/`, the default run tree — see [The workspace home](workspace-home.md) |
| `OTTO_TEARDOWN_DEADLINE` | *(no flag)* | Seconds an interrupted command's graceful cleanup may run before it is abandoned, and a timed `otto monitor` run's cleanup after it wrote its export ([When the clock starts](monitor/live.md#when-the-clock-starts)); a cleanup this deadline abandons logs a warning naming this variable; defaults to `10`; read when a run is prepared (the CLI, `open_context`, library `run_tests`). Outside them, the readers of this deadline (`run_command`, `sync_phase`, `compensate`) use 10 s, while a hand-built context's `ctx.sweep_loop(...)` without `deadline=` waits for every close — see {doc}`../architecture/lifecycle` |
| `OTTO_INIT_TIMEOUT` | *(no flag)* | Seconds a newly opened shell has to answer otto's readiness probe, for every host without its own `init_timeout`; replaces the default of `10` (`15` on an embedded host). What it accepts and what beats it: [Shell readiness timeout](../configuration/host-options.md#shell-readiness-timeout) |
| `OTTO_SSH_DEBUG` | *(no flag)* | asyncssh's own debug level, `1`..`3`; `2` prints the offered and chosen key-exchange, host-key, cipher and MAC lists under `--log-level DEBUG` (a valid value also lifts otto's own `asyncssh` logger floor to `DEBUG`); `3` logs raw packets, passwords included — see [Legacy SSH servers](../configuration/settings.md#legacy-ssh-servers) |
| `COLUMNS` | *(no flag)* | The width otto's help, tables and on-screen log lines render at (log files render at a fixed width, whatever `COLUMNS` is). Unless you set a usable value (a positive whole number), the CLI sets `COLUMNS` for its run: to your terminal's launch-time width when stdout is redirected but stdin or stderr is still a terminal, else to 200 when no terminal is attached. An unusable value is dropped. Every process the CLI starts inherits it, including the tests `otto test` runs in-process. A usable value you set is always kept; to keep 80 columns in your own tests, set `COLUMNS=80`. Importing otto as a library leaves it alone. A login's remote terminal still follows your real terminal's size. A narrow width folds table cells instead of ending them in "…" (a space on a fold, or a double-width character in a narrow cell, can still be dropped), and a path otto prints on its own line is never wrapped. Whenever stdout is not a terminal the CLI also sets `LINES`, unless you set a usable value: to that terminal's height, else to 25, so the width holds under forced color and `TERM=dumb` too. One exception, a terminal on stdout with forced color and `TERM=dumb`, is described under the table |
| `PYDANTIC_DISABLE_PLUGINS` | *(no flag)* | pydantic's own switch, which the `otto` command sets to `__all__` when you have not set it. Looking for pydantic plugins opens a file in every installed package on the first model build, a network round trip each when the venv is on NFS, and otto uses no pydantic plugins. It covers everything in the process, including the tests `otto test` runs in-process, and every process otto starts inherits it (a host command on `local`, a subprocess of a test). To use pydantic plugins, set it to the empty string (`PYDANTIC_DISABLE_PLUGINS=`); any value you set is kept. Importing otto as a library leaves it alone |

The `COLUMNS` exception: when stdout is a terminal, output is forced to a
terminal and `TERM` is `dumb` or `unknown`, Rich renders 80 columns unless
`LINES` is also set to a number. The forcing variables are `FORCE_COLOR` or `TTY_COMPATIBLE=1`, and, for
otto's help and error output, `PY_COLORS` or `GITHUB_ACTIONS`.
