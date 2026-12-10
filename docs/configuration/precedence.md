(precedence)=

# Which value wins

*Reference.*

The order otto applies when one value is given in more than one place: on the
command line, in an environment variable, in a settings file, in lab data or
as a built-in default. For where the hosts themselves come from, see
{doc}`host-sources`.

## The general rule

When a value can be given in several places, otto takes the first of these
that gives one:

1. **A flag** on the command line, such as `--lab` or `--term`.
2. **An environment variable**, such as `OTTO_LAB`.
3. **A settings file**: the project's `.otto/settings.toml`, or your own
   `~/.otto/settings.toml`.
4. **The built-in default.**

Most values can be given in only two or three of these places, so read the
rule as an order, not a promise that every value has all four. The table
lists the values that can be given in more than one place, and where:

| Value | Flag | Environment variable | Settings | Default |
| --- | --- | --- | --- | --- |
| The lab | `--lab`, `-l` | `OTTO_LAB` | | none |
| The output directory | `--xdir`, `-x` | `OTTO_XDIR` | | `$OTTO_HOME/otto-xdir` |
| Field or debug products | `--field` / `--debug` | `OTTO_FIELD_PRODUCTS` | | debug |
| Log retention | `--log-days` | `OTTO_LOG_DAYS` | | `30` |
| Console log level | `--log-level` | `OTTO_LOG_LEVEL` | | `INFO` |
| Rich log files | `--rich-log-file` | `OTTO_LOG_RICH` | | off |
| A host's term and transfer | `--term`, `--transfer` | | `[host_preferences]` | the host's own list |
| A Docker build argument | `--build-arg` | | `[[docker.images]] build_args` | none |
| The `asyncssh` log floor | | `OTTO_SSH_DEBUG` | `[logging.levels]` | `WARNING` |
| Inventory and creds store | | | project table over user table | none |
| A flag your project registers | its flag | its `envvar`, if it names one | | the field's default |

An empty environment variable (`OTTO_LAB=`) counts as unset. Every variable
otto reads is on {doc}`../cli/environment-variables`.

### A flag beats its environment variable

`OTTO_LAB` chooses the lab when you give no `--lab`, and `--lab` wins when
you give both:

```console
$ export OTTO_LAB=acme-rack
$ otto --list-hosts

• dut9
• local

$ otto --lab acme-bench --list-hosts

• router1
• dut1
• local
```

The output directory works the same way. With neither set, a run writes under
`$OTTO_HOME/otto-xdir`:

```console
$ OTTO_XDIR=/tmp/ci-xdir otto --lab acme-bench host router1 exec true
...
Output directory: /tmp/ci-xdir/host/20261207_050214_106_exec

$ OTTO_XDIR=/tmp/ci-xdir otto --lab acme-bench --xdir /tmp/my-xdir host router1 exec true
...
Output directory: /tmp/my-xdir/host/20261207_050214_754_exec
```

A flag your own project registers follows the same order, with no settings
step in between: a settings file cannot give a value to a registered flag
({ref}`option-value-sources`).

### A flag beats a settings file

`[host_preferences]` picks a host's term and transfer from the host's own
`valid_terms` and `valid_transfers`, and a command's `--term` or `--transfer`
overrides that choice for the one session:

::::{md-tab-set}
:::{md-tab-item} settings.toml
```toml
[host_preferences.".*"]
term = ["ssh", "telnet"]
transfer = ["sftp", "scp"]
```
:::
:::{md-tab-item} Command line
```console
$ otto --lab acme-bench host --term telnet router1 exec "uname -a"
```
:::
::::

A Docker build merges the image's `build_args` with every `--build-arg` you
pass, and the flag wins for a key both name:

::::{md-tab-set}
:::{md-tab-item} settings.toml
```toml
[[docker.images]]
name = "acme-api"
dockerfile = "docker/api.Dockerfile"
context = "docker"
build_args = { APP_VERSION = "1.4.0", CHANNEL = "stable" }
```
:::
:::{md-tab-item} Command line
```console
$ otto --lab acme-bench docker build acme-api --build-arg APP_VERSION=1.5.0-rc1
```

The build gets `APP_VERSION=1.5.0-rc1` and `CHANNEL=stable`.
:::
::::

### An environment variable beats a settings file

`OTTO_SSH_DEBUG` (1 to 3) turns on asyncssh's own debug trace, and a valid
value also lifts the `asyncssh` logger's floor to `DEBUG`, overriding a
project's `[logging.levels] asyncssh` entry from the first connection on, for
the rest of the process. Unset the variable to get the project's entry back.
With neither, otto keeps `asyncssh` at `WARNING`
([Legacy SSH servers](settings.md#legacy-ssh-servers)).

### A project's settings beat your own

Your `~/.otto/settings.toml` holds what is true of you rather than of a
project. Where both files can declare a table, the project's wins for that
project: a project's `[inventory]` or `[creds]` table overrides the user
file's ({doc}`inventory`). A user lab source is read only when a project
references it by name ([User-level settings](settings.md#user-level-settings)).

### Exceptions

Two values do not follow the general rule:

- **A host's shell readiness timeout.** A host's own `init_timeout`, written
  in `lab.json` or given by its OS profile, wins over `OTTO_INIT_TIMEOUT`. The
  variable applies only to hosts that set none, and replaces the default of
  10 s (15 s on an embedded host)
  ([Shell readiness timeout](host-options.md#shell-readiness-timeout)).
- **A host's option values.** `[host_preferences]` in a project's settings
  wins over the host's own entry in `lab.json`, the reverse of what you might
  expect from a per-host file. The next section gives the full order.

## The layers of a host's values

otto builds each host from several layers of configuration. From lowest to
highest, a higher layer's value replacing a lower one's:

1. **The credentials store**: the `[creds]` store, or an inventory's own
   `creds` sub-table ({ref}`credentials-layered`). It holds credentials only.
2. **The OS profile**: the defaults of the host's `os_type` profile
   ({doc}`os-profiles`). A profile fills only the fields nothing above it
   states, and its `term`, `transfer` or `impairer` default yields to a list
   the entry writes ({ref}`the selection rule <selection-rule>`).
3. **The inventory record**: the machine facts of a host entry that
   references an inventory, and the credentials the record states
   ({doc}`inventory`).
4. **The lab file or the template**: the host entry itself, written in a
   `lab.json` ({doc}`lab-config`) or rendered by a Jsonnet template
   ({doc}`lab/templating-reference`). The two are one layer: a rendered entry
   is read exactly as a written one.
5. **`[host_preferences]`**: a project's per-host option values and its
   term, transfer and impairer preferences ({doc}`lab/host-preferences`).
   Projects apply in `OTTOPATH` order, so a later project's value wins.
6. **The command line**: a flag of the command being run, such as `--term`
   or `--transfer`.

The layers do not all state every value. Three rules decide which ones do:

- **A field the inventory supplies comes from the record alone.** A host
  entry that references an inventory may not state a field that inventory
  supplies; the load fails if it does
  ([Two layers, one rule](inventory.md#two-layers-one-rule)). Every other
  field is the entry's. Apart from credentials, the record and the entry
  therefore never state the same field.
- **Credentials combine field by field.** For each login (and its
  `protocols` scope), the record's credentials override the store's, field by
  field, and the entry's override the record's: lab file over record over
  store ([Three files, one key, one order](inventory.md#three-files-one-key-one-order)).
- **Option tables merge key by key**, from each option's built-in default
  through the profile's defaults and the entry's table to
  `[host_preferences]`. `[host_preferences]` picks the term and transfer from
  the entry's `valid_terms` and `valid_transfers`, and the command line's
  `--term` and `--transfer` have the last word ({doc}`lab/host-preferences`).

For example, with this entry in `lab.json`:

```json
{
    "ip": "192.0.2.10",
    "os_type": "slow-unix",
    "valid_terms": ["telnet", "ssh"],
    "ssh_options": { "connect_timeout": 20.0, "port": 2222 },
    "creds": [{ "login": "ops", "password": "ops" }]
}
```

and this in the project's settings:

```toml
[host_preferences.".*"]
term = ["ssh", "telnet"]
transfer = ["sftp", "scp"]

[host_preferences.".*".ssh_options]
connect_timeout = 5.0
keepalive_interval = 30

[os_profiles.slow-unix]
base = "unix"
init_timeout = 30.0
```

the host connects on port 2222 (the entry's) with a 5 s connect timeout (the
preference's, which wins over the entry's 20 s), and over SSH, because the
preference's list puts `ssh` before `telnet` and both are on the entry's
menu. Its `init_timeout` of 30 s comes from the profile.

Lab sources are not layers. When two sources hold the same element, each
source builds its own hosts from these layers first, and the later source's
element then replaces the earlier one whole
([Ordering and overrides](host-sources.md#ordering-and-overrides)).

## Seeing it for one host

`otto -l NAME lab explain HOST_ID` builds the lab exactly as a run builds it
and prints one row per value: the field, the layer it came from and which
part of that layer
([`otto lab explain`](../cli/lab/index.md#otto-lab-explain)). For the host
above:

```console
$ otto --lab acme-bench lab explain router1
╭────────────────────────────────┬──────────────────┬───────────╮
│ field                          │ layer            │ detail    │
├────────────────────────────────┼──────────────────┼───────────┤
│ creds.password                 │ lab file         │ ops       │
│ init_timeout                   │ os profile       │ slow-unix │
│ ip                             │ lab file         │           │
│ os_type                        │ lab file         │           │
│ ssh_options.connect_timeout    │ host preferences │ .*        │
│ ssh_options.keepalive_interval │ host preferences │ .*        │
│ ssh_options.port               │ lab file         │           │
│ term                           │ host preferences │ .*        │
│ transfer                       │ host preferences │ .*        │
│ valid_terms                    │ lab file         │           │
╰────────────────────────────────┴──────────────────┴───────────╯
host: router1
source: acme/acme-local
entry: /work/acme/lab_data/lab.json (element 'router1', hosts[0])
```

The detail column names the profile or the selector that supplied a value,
and for credentials, the login. For a host of the
{ref}`advanced templated-lab example <lab-templating-advanced>`, which reads
an inventory and a creds store:

```{literalinclude} ../examples/templating/output/explain.txt
:language: text
:end-before: "host: east-dut0"
```

Two things about the command:

- **It takes its lab from the global `-l`**, written before `lab`, as every
  other command does.
- **It presents no reservation gate.** It touches no host, so it works on a
  lab someone else has reserved.
