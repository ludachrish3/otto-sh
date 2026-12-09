# Global options

*Reference.*

The options every `otto` command takes, and where on the command line they go.

| Option | Env var | Default | Description |
| ------ | ------- | ------- | ----------- |
| `--lab, -l` | `OTTO_LAB` | *(required)* | Lab name(s); combine several with `+` (e.g. `tech1+overlay`) |
| `--xdir, -x` | `OTTO_XDIR` | `$OTTO_HOME/otto-xdir` | Output directory for logs and artifacts (created if missing) — see [Output directories](output-directories.md) |
| `--include-projects, -I` | | | Force these projects active for this invocation, overriding lab inference — see {doc}`projects` |
| `--exclude-projects, -E` | | | Switch these projects off for this invocation, overriding lab inference — see {doc}`projects` |
| `--field / --debug` | `OTTO_FIELD_PRODUCTS` | `--debug` | Install each product's field or debug variant — a `[[products]]` entry's `variant`; see {ref}`product-variants` |
| `--log-days` | `OTTO_LOG_DAYS` | `30` | Number of days to retain logs |
| `--log-level` | `OTTO_LOG_LEVEL` | `INFO` | Logging level: `DEBUG`, `INFO`, `WARNING` (or `WARN`), `ERROR`, `CRITICAL` (or `CRIT`), in any case; any other value is a usage error (exit 2) |
| `--rich-log-file / --no-rich-log-file` | `OTTO_LOG_RICH` | `--no-rich-log-file` | Rich formatting in log files |
| `--show-time, -t` | | `False` | Show per-line timestamps on the live console (log files are always timestamped) |
| `--show-commands` | `OTTO_SHOW_COMMANDS` | `False` | Show each host command and its output on the console and in `console.log`. Without it they are written to `verbose.log` only, unless a host or a call sets log mode `normal` — see {ref}`log-mode-knob` |
| `--dry-run, -n` | | `False` | Validate, print what would run, and exit 0 **before the command body runs**. Never runs a command on any device — see {doc}`dry-run` |
| `--probe` | | `False` | With `--dry-run`: open a connection to each host the command names and report reachability. A connection only — never a command |
| `--holder USERNAME` | | current user | Check reservations as USERNAME instead of the current user |
| `--skip-reservation-check, -R` | | `False` | Bypass the reservation check entirely (emergency use only) |
| `--list-labs` | | | List the labs each project applies to and exit |
| `--list-hosts` | | | List the host IDs this run may target in the loaded lab and exit — see {ref}`project-scope` |
| `--list-products` | | | List the products the projects declare; with `--lab`, which hosts each lands on — see {ref}`list-products-flag` |
| `--list-tools` | | | List the dev tools the projects declare; with `--lab`, which hosts each lands on — see {ref}`list-products-flag` |
| `--show-lab` | | | Print the lab as a tree (each targetable host's id, kind, address, transports and products, then the links among them) and exit |
| `--lab-depth` | | `0` | How many levels of the `--show-lab` tree open: `1` = host ids and kinds, `2` = also their details and the links (`0` = all) |
| `--version` | | | Show version and exit |
| `--install-completion` | | | Install shell completion and exit |
| `--show-completion` | | | Print shell completion script and exit |
| `-h, --help` | | | Show help and exit |

```{important}
**Option placement matters.**  Global options (including `--lab`/`-l`) must
appear **before** the subcommand — they are parsed by the top-level `otto`
command, not the subcommand.  For example:

- ✅ `otto --lab my_lab run deploy --debug`
- ❌ `otto run deploy --debug --lab my_lab`

The same rule applies to `--dry-run`, `--xdir`, `--log-level`, and every
other option listed above.  Subcommand-specific options (like `--firmware`
for `otto test`, or `--interval` for `monitor`) go **after** the subcommand.
Placed after the subcommand, a global option is rejected with a message that
says so: `otto test -x dir` fails with "`-x` is a global option; global
options go before the subcommand: `otto -x ... test`".
```
