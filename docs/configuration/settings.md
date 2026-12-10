# Settings file

*Reference.*

Every setting in `.otto/settings.toml`, and what otto does with it at
startup. To adopt otto for a team step by step, see
{doc}`team-setup`.

Otto discovers your project through a `.otto/settings.toml` file at the
repository root.

```{note}
The `.otto` name is shared by three directories holding three different
kinds of thing.  This page is about the **project's** `.otto/` — source
config, committed with the code.  The xdir holds run outputs, and
`~/.otto` — otto's user-level home — holds derived state otto can rebuild,
beside the default run tree `otto-xdir/` and the `tls/` convention, which it
cannot.
See [The workspace home](../cli/workspace-home.md).
```

## The settings file

Create `.otto/settings.toml` in your project root:

```toml
name = "acme"
version = "1.0.0"

libs  = ["pylib"]
tests = ["tests"]
init  = ["acme_instructions"]

# Where otto's hosts come from, read in order — later sources override
# earlier ones one element (or one labs table entry) at a time.  This one is
# the lab source of that name in your ~/.otto/settings.toml.
[[lab.sources]]
key = "site-labs"

# Optional: product preferences applied to every host this project touches.
# Selector = Python regex matched against the host id; ".*" = all hosts.
# Values win over lab.json; CLI --term/--transfer win over everything.
[host_preferences.".*"]
ssh_options = { connect_timeout = 5.0, keepalive_interval = 30 }
```

### Legacy SSH servers

`ssh_options` carries asyncssh's algorithm lists as preference-ordered
lists: the client's first entry the server also supports is what the
handshake uses. An old sshd (a 2012-era dropbear, for example) speaks only
SHA-1-era algorithms, some of which are not in the default offer;
[SSH algorithm matrix](../architecture/ssh-algorithms.md) lists every algorithm
otto can negotiate and which ones are. An option table may sit under a
selector, so one block can cover a family of hosts:

```toml
[host_preferences."legacy-.*".ssh_options]
kex_algs = ["diffie-hellman-group14-sha1", "diffie-hellman-group1-sha1"]
server_host_key_algs = ["ssh-rsa", "ssh-dss"]
encryption_algs = ["aes128-ctr", "aes128-cbc", "3des-cbc"]
mac_algs = ["hmac-sha1", "hmac-md5"]
```

The same table sits on a host's own record as `ssh_options` in lab data.
Names are asyncssh's; an unknown one is refused by asyncssh at connect time.
A `server_host_key_algs` list replaces otto's own choice of host-key
algorithms ({ref}`host-key-settings`), so keep the type of the key otto
recorded for these hosts in it: a host that can no longer present that
type is refused as a changed key.
To see what left otto and what the server agreed to, run with
`--log-level DEBUG`: otto logs the connect keyword arguments before each
handshake (secrets redacted) and the negotiated cipher, MAC, compression
and server banner after it. `OTTO_SSH_DEBUG=2` adds asyncssh's own trace,
which is the only place the chosen key-exchange algorithm is printed — a
valid value also lifts otto's own `asyncssh` logger floor to `DEBUG` (otto
pins it at `WARNING` by default), so the trace actually reaches the console
under `--log-level DEBUG`. The `[logging.levels] asyncssh = "DEBUG"` entry
below does the same without the env var — but a valid `OTTO_SSH_DEBUG`
overrides it from the first connect on, for the rest of the process; unset
the env var to get the project entry back. `OTTO_SSH_DEBUG=3` is asyncssh's
raw packet dump: it logs the password-authentication request and every
channel byte, so passwords and sudo/su answers appear in clear in the log.
otto logs a warning saying so the first time it applies level 3. Use it only
against a test host, and delete the log afterwards.

### Path resolution

Every path that otto itself interprets is expanded with `~` (your home
directory), and if it is still relative it resolves against **the project
root** — the directory containing `.otto/`.  Absolute paths are used as
written.  (`ssh_options` values, merged `host_preferences` fields, and any
path in the *host's* own domain — a product entry's `stage_dir` or
`cov_dir` — are opaque to otto's settings layer; they are handled by
whatever consumes them.)

```toml
tests    = ["tests"]                # <project>/tests
libs     = ["../shared/pylib"]      # <project>/../shared/pylib
tls_cert = "~/.otto/tls/cert.pem"   # [monitor] table: $HOME/.otto/tls/cert.pem
```

A path is never interpreted relative to the directory you happen to run `otto`
from.  Use `~` when you want a per-user location, such as TLS material.

When several projects are active at once (`OTTOPATH`), each `settings.toml`
resolves against its own project root.

#### Removed: `${sut_dir}`

Earlier versions expanded `${sut_dir}` to the project root.  It is gone, and
no longer special in any way: a settings file still containing it gets a
directory literally named `${sut_dir}`.

Drop the prefix: `"${sut_dir}/tests"` becomes `"tests"`, and
`"${sut_dir}/../shared"` becomes `"../shared"`.

Values otto hands on without interpreting them (`ssh_options`) must now be
absolute.  A custom lab-source or reservation backend's options are parsed by
its own config model. A lab-source backend anchors a relative path at
`LabSourceEnv.anchor`, never `project_root`, which names the project the
source belongs to ({ref}`lab-source-config-model`). A reservation backend
receives `ReservationEnv.project_root` and can anchor a relative path there,
as the built-in `[reservations.json] path` does — see
{doc}`../cli/reservation/index`.

### Field reference

name
: **Required.** Product or repository name.  Displayed in CLI panels and log
  output.

version
: **Required.** Semantic version string (e.g. `"1.0.0"`).

\[\[lab.sources\]\]
: Ordered array of **host-data source** declarations — where otto's hosts come
  from.  Each entry names a registered `backend` (`"json"` and `"jsonnet"` ship with otto), an
  optional `name` labelling it in warnings and errors, and that backend's own
  keys inline — for `json` that is `paths`, a non-empty list of directories
  (searched for `lab.json`), `.json` files, or globs.  Settings parse checks
  only `backend` and `name`; the backend's keys are checked when otto prepares
  the source, after `init`.  Every declared source is
  read, in order, and a later one overrides an earlier one one element (or one
  `labs` table entry) at a time.  An entry with no `backend` and only
  `key = "<name>"` references a user lab source instead (see
  [User-level settings](#user-level-settings), and
  {ref}`user-lab-sources` for the name rules and `key`).  A project may declare none;
  the `[lab]` table holds nothing but `sources`.  See {doc}`host-sources` for
  the full treatment.

```{include} ../examples/agent-skills/fragments/settings-fields.md
```

(settings-halt-install-on-failure)=
`halt_install_on_failure`
: Whether one host's install failure stops this project's install waves on
  the other hosts.  Defaults to `false`: the failed host drops out, and the
  other hosts install this project's later waves.  `true` stops every host:
  once a host fails during one of this project's install waves, no later wave
  starts, and the other hosts report their remaining products as Skipped.
  Each project reads its own setting.  A project that fails still stops the
  walk before the projects after it
  ([the walk](../cli/run/defaults.md#zero-effort-one-project-one-command)).
  Read by `otto run install`, `--ensure` and an `ensure("installed")` marker;
  `otto host <id> install`, uninstall and cleanup ignore it.  The value must
  be a TOML boolean, so `"yes"` or `1` is refused.  See {ref}`install-waves`.

\[host_preferences\]
: Optional table of product-wide selector-scoped preferences.  Each
  sub-table key is a Python regex matched against host ids; inner keys
  are `term`, `transfer` (ordered backend lists) or `*_options` tables
  (per-key option values that win over `lab.json`).  See
  {ref}`host-preferences` for the full schema and
  precedence rules.

  > **Migration note:** `[host_defaults]` was removed; its option
  > tables move under `[host_preferences."<selector>".<opt>]`.

\[project\]
: Optional table declaring this project's **fleet of interest** — `lab_patterns`
  (the labs it applies to) and `host_patterns` (the hosts it targets inside
  them).  Both are Python regexes matched with `re.fullmatch`; `host_patterns`
  defaults to `[".*"]` and `lab_patterns` has no default.  It bounds every
  fleet walk the project drives and gates its product/dev-tool providers, and it
  becomes **required** the moment the project registers one of those providers —
  or declares at least one product or dev tool ({doc}`declared-products-tools`):
  either way the project is *providing*, and bootstrap refuses a providing project
  with no `[project]` scope. See {ref}`project-scope` for
  the full schema and {doc}`../cli/run/defaults` for what it does to a walk.

(settings-declared)=
\[declared\]
: Optional table saying where the project's product and dev-tool lists live
  ({doc}`declared-products-tools`). By default they are
  `.otto/products.jsonnet` and `.otto/dev_tools.jsonnet`, or `.json` files
  of the same names. `products` and `dev_tools` each name a `.jsonnet` or
  `.json` file to read instead, relative to the project root; the file must
  exist, the default file must then not, since a list has one source, and
  the two lists may not name one file.
  `import_paths` is a list of directories a `.jsonnet` list imports from,
  searched in order after the project's `.otto/lib/`. None may be, or
  contain, the project's `.otto/` directory (`"."` is refused): otto writes
  there, and every file under an import directory is checked on each command.

  ```toml
  [declared]
  products = "config/products.jsonnet"
  import_paths = ["lab_data/lib"]
  ```

`[[products]]` and `[[dev_tools]]`
: **Deprecated**, removed in otto 0.26.0: the products and dev tools as
  arrays of tables in this file. They still load, with a warning at startup;
  `otto init --migrate-declared` moves them into the list files
  ({ref}`declared-toml-arrays`).

\[os_profiles\]
: Optional table of named OS-profile bundles.  Each `[os_profiles.<name>]`
  sub-table must contain a `base` key naming a registered host class
  (e.g. `"unix"`, `"zephyr"`, or a class registered by an `init` module)
  and may contain any default field values to bundle with that profile.
  A table is not a registration: otto reads it for the projects it runs with,
  so lab-data entries can select it by `os_type` name, and checks its
  `base` and defaults after `init`, naming the project.  See {doc}`os-profiles`
  for the full treatment.

(settings-coverage)=
\[coverage\]
: Optional table configuring gcov collection. Where counters live on a host
  is the *product's* business (`cov_dir`, above), so this table carries only
  what is lab-wide: an optional `hosts` regex scoping collection to a subset
  of the lab, the `[coverage.tiers.<name>]` tier declarations — including a
  unit tier's `[coverage.tiers.<name>.products]` views and its
  `[coverage.tiers.<name>.toolchain]` capture tools
  ({ref}`coverage-unit-toolchain`) — plus
  `[coverage.embedded]`, `[coverage.tickets]`, `[coverage.overrides]`,
  `[coverage.report]` and `[coverage.exclusions]`.
  otto collects coverage only for a project whose `[coverage]` table sets
  `hosts`, `tiers` or `embedded`. An empty table, or one holding only
  `exclusions`, `report`, `tickets` or `overrides`, is the same as none, and
  `otto test --cov` then refuses to run.
  Each part's reference: `hosts` in {ref}`coverage-configuration`; tiers in
  {doc}`../cli/cov/tiers`; `[coverage.exclusions]` in
  {doc}`../cli/cov/exclusions`; `[coverage.report]` in
  {doc}`../cli/cov/thresholds`; `[coverage.tickets]` and
  `[coverage.overrides]` in {doc}`../cli/cov/tickets`; `[coverage.embedded]`
  in [Embedded coverage configuration](../cli/cov/instrumenting/embedded-reference.md#embedded-coverage-configuration).

\[reservations\]
: Optional table enabling the **reservation gate** — otto refuses to start
  live-lab commands against resources the current user doesn't hold. Leaving
  the table out means no gate. Once the table is present, `backend` is
  required and names a registered scheduler source (`"none"` disables the
  gate explicitly; `"json"` reads a reservation file) — a table without it,
  even a bare `[reservations]` header, refuses the load rather than silently
  allowing everything. See {doc}`../cli/reservation/index` for backends,
  the file format, and the `--holder` / `-R` break-glass overrides.

\[inventory\]
: Optional table selecting the **host inventory** — the tool-agnostic layer a
  host entry reads its machine facts from.  Its usual home is the user-level
  file described below; a table here is a per-project **override**, and when
  more than one active project declares one, the tables must be identical or
  bootstrap fails naming both.  Two keys are otto's own: `backend` (a
  registered name — `"json"` and `"netbox"` ship with otto) and `cache_ttl`
  (`"0"`, or `<n>m` / `<n>h` / `<n>d`; default `"24h"`).  Every other key
  belongs to the selected backend: `path` (required) and `supplies` for
  `json`; `url`, `token_env`, `filter`, `ip_source`, `custom_fields`,
  `extra_custom_fields`, `virtual_machines`, `vm_filter`, `vm_ip_source` and
  `timeout` (seconds per request, default `30`) for `netbox`.  A relative
  `path` anchors to the project root, like every other settings path.  See
  {doc}`inventory` for the full treatment.

\[creds\]
: Optional table selecting the **creds store** — credentials by inventory key,
  the lowest of the three creds layers (lab file over inventory record over
  store, by identity — login plus scope, see {ref}`cred-protocols`). Same two
  homes and the same override-and-agree rule as `[inventory]`, resolved
  independently of it; requires an inventory to be keyed against. `backend` is
  otto's (`"json"` ships with otto); the `json` store takes `path`, anchored to
  the project root. See {doc}`inventory`.

\[\[inventories\]\]
: Optional array of tables declaring **named inventories**, one entry per
  inventory, each read only by references that name it.  An entry reserves
  four keys: `name` (required, non-empty, unique in the file), `backend` and
  `cache_ttl` (as in `[inventory]`), and `creds`, a sub-table
  (`[inventories.creds]`, the same keys as `[creds]`) holding the creds store
  for that entry alone.  Every other key belongs to the backend, `creds_file`
  included.  An entry named `default` binds the inventory bare references
  use, as `[inventory]` would, so one file may not declare both, nor give the
  `default` entry a `creds` sub-table beside a `[creds]` table.  A project
  that declares any `[[inventories]]` and a `[creds]` table without binding
  `default` itself (by `[inventory]` or a `default` entry) is refused: that
  `[creds]` would bind to the process `default`, so move it into the owning
  entry's `creds` sub-table.  See {ref}`named-inventories`.

\[logging.levels\]
: Optional table setting the per-library noise floor — which third-party
  loggers' records enter otto's funnel at all.  Otto quiets a few known-noisy
  libraries by default; entries here override or extend that default per
  logger name.  See {ref}`[logging.levels] <logging-levels>` below.

\[logging\] `synchronous_log`
: Optional boolean, default `true`.  `false` stops a run from writing
  `synchronous.log`.  See {ref}`its section <logging-synchronous-log>` below.

(logging-levels)=

### `[logging.levels]`

otto captures every logger in the process by propagation to the ROOT
logger — nothing needs registering.  `[logging.levels]` is the one knob
that shapes *what enters* that funnel: a logger name mapped to the minimum
level otto admits from it.  Otto ships its own per-library defaults (a few
known-noisy dependencies quieted at `WARNING`); entries here override or
extend them.

```toml
[logging.levels]
asyncssh = "DEBUG"          # unmute one of otto's defaults for an SSH debugging session
noisy_vendor_sdk = "ERROR"  # quiet a library of your own
```

- **Enters vs. shows.** This table decides what enters otto's funnel; the
  sinks decide what shows. `--log-level` still governs the console and
  `console.log`, and `verbose.log`'s own floor — so `asyncssh = "DEBUG"`
  only reaches the console once `--log-level DEBUG` is also given.
- **Defaults are overridable, not exhaustive.** A name not listed here
  inherits root and is captured normally; the table only quiets or
  un-quiets specific loggers. Otto's own defaults are
  {data}`otto.logger.management.DEFAULT_LIBRARY_LEVELS`.
- **Logger names are free-form; levels are not.** An unrecognized logger
  name validates fine — pre-quieting a library before it's even installed
  is legitimate. An unrecognized level name is a validation error.
- **`otto` and `otto.*` are rejected.** otto's own verbosity is
  `--log-level`'s job, not this table's.
- **Multi-project tables merge.** When more than one active project sets
  `[logging.levels]`, the tables union; two projects setting the *same*
  logger to *different* levels is a validation error naming both projects and
  the logger. The same level twice is fine.

The `capture` key that used to live under `[logging]` — a per-project
allowlist this table replaces — is gone: capture is automatic now that
otto configures the root logger, so a `settings.toml` still carrying it
fails validation, naming the file and pointing here.

(logging-synchronous-log)=

### `[logging]` `synchronous_log`

At the end of a command otto writes `synchronous.log` beside `verbose.log`:
the same lines, grouped by host ({ref}`synchronous-log`).  To turn that off
for a project, set the key to `false`:

```toml
[logging]
synchronous_log = false   # default true; false leaves the run with verbose.log only
```

- **`verbose.log` does not change.** Its lines still name their lane, so
  `otto log sort <run>` builds `synchronous.log` for any one run whenever you
  want it ({ref}`log-sort`).
- **Why turn it off.** The file roughly doubles the disk space a run's
  verbose log takes, and otto reads the whole of `verbose.log` to write it.
- **One `false` decides for the run.** A run has one log, whichever projects
  are active.  When more than one active project is on `OTTOPATH`, the file
  is written only if none of them sets `synchronous_log = false`.
- **Only a boolean.** `"no"`, `0` or any other value is a validation error
  naming the file.

### User-level settings

One file sits outside every project root: `~/.otto/settings.toml`, otto's
**user-level** settings.  It holds what is true of the person and the machine
rather than of a project — today that is `concurrency`, `[inventory]`,
`[creds]`, `[[inventories]]`, `[[lab.sources]]` and `[cache]`:

```toml
concurrency = false   # default true; false takes independent steps one at a time

[inventory]
backend = "json"
path = "~/lab/inventory.json"

[creds]
backend = "json"
path = "~/.otto/creds.json"

[cache]
enabled = false   # default true; false turns otto's cache off

[[lab.sources]]
name = "site-labs"   # a project references it with key = "site-labs"
backend = "json"
paths = ["~/src/acme-labs/labs"]
```

Otto writes this file in two cases: `otto cache disable` (the `[cache]`
table), and `otto init --lab-source NAME=PATH` when the file declares no lab
source `NAME` (one `[[lab.sources]]` entry, see {ref}`init-lab-source`). Both
keep the rest of the file as written. Otherwise you write it by hand, e.g.
when you adopt an inventory.  It lives under otto's home, so `OTTO_HOME` relocates it along
with everything else there, and a relative path inside it anchors to that
directory (`~/.otto`) rather than to any project.  A project-only table pasted into
it is an error naming the key — this file is not a second `settings.toml`.
To have your editor complete and check this file, see
{ref}`editor-user-settings`.

`[[lab.sources]]` here declares **user lab sources**: each entry takes the keys
a project's entry takes, with `name` required and unique in the file.  A
project uses one by referencing its name (`key = "<name>"`); otto never reads
an entry no active project references, so a mistake in one cannot turn the
cache off or fail a project that references nothing.  When to declare a source
here and when in a project is on {ref}`choosing-where-a-lab-source-lives`.

`[[inventories]]` takes the same entries as in a project file, under the
same rules, except one: the user file's `[creds]` beside named entries is
not refused: it stays the creds store for `default`, as today.  See
{ref}`named-inventories`.

`concurrency` is a top-level key, written above the first table. `false`
makes every run of yours on this machine take its independent steps one at a
time, as `otto --no-concurrency` does; `OTTO_CONCURRENCY` and the flag both
win over it. What that covers is on
[Running without concurrency](../cli/concurrency.md).

`[cache]` takes one key, `enabled`, and is otto's own rather than a
backend's. What turning it off covers and how to flip it is on
[Turning the cache off](../cli/cache/index.md#turning-the-cache-off).

A user settings file that does not parse or validate, or cannot be read (a
directory where the file should be, a permission error), turns the cache off
until it is fixed: `otto cache info` prints the error on its first line, and
both `otto cache enable` and `otto cache disable` refuse it with a one-line
error that names the file's path (see
[enable and disable](../cli/cache/index.md#enable-and-disable)).

Each table's keys other than `backend` (and `cache_ttl` for `[inventory]`)
belong to the selected backend, which parses them when the table is read.  A
key the backend does not know, or a value of the wrong type, fails at that
parse stage, naming the field, the backend and the settings file — `urll =`
under a NetBox `[inventory]` stops there, not later when otto first fetches.
A value of the right type that the backend refuses when it is built (NetBox's
`ip_source` or `timeout`, say) fails at the construction stage, named the
same way.

A project's own `[inventory]` or `[creds]` table overrides the matching one,
which is the seam for a project that has moved to a different inventory or store
ahead of the rest.  See {doc}`inventory`.

## What happens at startup

When you run any `otto` command, the following initialization sequence
occurs:

1. **Environment parsing** -- Otto reads `OTTOPATH` to find the project
   roots.

2. **Project discovery** -- For each path in `OTTOPATH`, otto creates a
   `Project` object and reads its `.otto/settings.toml`, then its product
   and dev-tool lists ({ref}`declared-list-loading`). A project whose
   settings or lists fail to load is skipped with an error; the others load.

3. **Apply settings** -- For each project, otto:
   - Adds `libs` directories to `sys.path`
   - Imports modules listed in `init` (this registers instructions)

   Test files are not imported here, only inside a pytest session (see
   `tests` above).

4. **Lab loading** -- After every project's `init` modules have run, otto
   prepares each project's `[[lab.sources]]` entries through their registered
   backends (parsing each backend's own keys), builds the host source via
   `build_lab_sources`, concatenating the entries in `OTTOPATH`
   order, and loads the lab(s) named by `--lab` or `OTTO_LAB`. Every declared
   source is live: a later one overrides an earlier one wholesale per record
   (an element, or a `labs` table entry), with a warning naming both.
   Multiple labs are merged, combining their hosts — name them with `+`
   (`--lab lab_a+lab_b`). The sources are pluggable — see
   {doc}`host-sources`.

5. **Context creation** -- The global `OttoContext` is created with the
   loaded projects and lab and installed via `set_context()`, making hosts
   available to the zero-argument accessors (`get_host`, `all_hosts`) in
   all commands.

See {doc}`../architecture/subsystems/bootstrap` for how this sequence
composes multiple projects into one process and contains per-file failures.

## Multiple projects

Otto supports multiple projects simultaneously: list each project root in
`OTTOPATH` (see
[Projects, project roots and OTTOPATH](../overview.md#projects-project-roots-and-ottopath)).
A comma is not a separator; it is part of a path.

```bash
export OTTOPATH=/path/to/project-a:/path/to/project-b
```

Each project has its own settings, libs, tests, and host-data sources.  They
are all merged at startup -- instructions and registered options from every
project appear in the CLI, `otto test` finds tests in every project, and
every project's `[[lab.sources]]` entries are concatenated in `OTTOPATH`
order.

### Declaring dependencies between projects

When one project's libs or tests build on another's, declare it in
`.otto/settings.toml`:

```toml
[dependencies]
required = ["vantage >= 2.1, < 3", "common-libs"]
optional = ["metrics >= 1.4"]
```

Entries are a project name (matched against other projects' `name` fields,
case- and punctuation-insensitively) optionally followed by comma-ANDed
version constraints using `==`, `!=`, `>=`, `<=`, `>`, `<`. Versions may be
shortened (`< 3` means `< 3.0.0`). A version's extra tag (`1.2.3-rc1`) is
never compared — `1.2.3-rc1` satisfies `>= 1.2.3` — and constraints may not
carry one.

At startup, otto validates the declarations after discovering every project in
`OTTOPATH`:

- A **required** dependency that is missing or version-incompatible fails
  that project loudly (its instructions and tests do not load; other projects are
  unaffected). Projects that require a failed project are skipped too, with the
  root cause named.
- A required dependency whose `init` module fails to import (or whose
  `[os_profiles]` table fails its check) does **not** skip its dependents:
  their `init` modules still run. Instead, the failure is fatal for any run in
  which a project that requires it, directly or transitively, is active, even
  if the failed project itself is switched off or outside the loaded labs. See
  {doc}`../cli/projects`.
- An **optional** dependency that is absent is fine. Present but
  incompatible prints a startup warning (the feature stays disabled) and
  never blocks commands.
- otto also checks that a compatible version is *possible* at all: if two
  projects' required constraints on the same project can never both hold
  (`>= 2` vs `< 2`), every participant gets an error naming all the
  constraints — no version hunt can fix a contradictory declaration set.
- Registration order follows the dependency graph (a dependency's libs and
  init modules load before its dependents'). Projects with no declared
  dependencies keep `OTTOPATH` order exactly.

Inspect the outcome at runtime through `ctx.unscoped.projects`, which holds
every parsed project ({ref}`project-scope-python`; `ctx.projects` holds only
those taking part), or {func}`otto.bootstrap.get_projects` outside a run. Each
project carries a `dependencies` list with per-dependency status and the
provider's version.

### `[dependencies]` names projects; `pyproject.toml` names packages

The two are easy to confuse and never overlap:

| Where | What it declares |
| ----- | ---------------- |
| `[dependencies]` in `.otto/settings.toml` | Other **projects** in `OTTOPATH` this one needs |
| `[project.dependencies]` in `pyproject.toml` | **Python packages** this project imports |

`otto env` reads the second: it installs each project from its `pyproject.toml`,
so that is where a Python requirement belongs. A project with no `pyproject.toml`
declares no Python dependencies to otto at all — it is skipped by `otto env`,
and its `libs` reach `sys.path` at bootstrap exactly as before.

The two are also read at different moments, which is the clearest way to keep
them apart:

| Where | Read by | To decide |
| ----- | ------- | --------- |
| `[dependencies]` | the dependency pass at bootstrap | the ORDER projects load in, and which are skipped |
| `[project.dependencies]` | the preflight, before every ordinary command | whether this environment can satisfy the project at all |

So a missing *project* is a load-order problem and a missing *package* is an
environment problem, and each is reported by the thing that owns it — see
{doc}`../cli/env/index`, which also documents what the preflight does not
cover.

## Docker images and compose stacks

```toml
[[docker.images]]
name = "api"                              # the image name, verbatim: what
                                          # `docker images` lists. It may carry
                                          # a registry and path
                                          # ("ghcr.io/me/api") and no tag
dockerfile = "docker/api.Dockerfile"
context = "docker"                        # a directory, or a tar archive
context_files = { "vendor/sdk.tar.gz" = "third_party/sdk/sdk-1.0.tar.gz" }
                                          # optional: path in the context =
                                          # file or directory to place there

[[docker.images]]
name = "db"
dockerfile = "docker/db.Dockerfile"
context = "docker"
build_args = { VERSION = "1.2.3" }       # optional; `--build-arg` adds to it
target = "prod"                          # optional multi-stage target

[[docker.composes]]                      # a pure file inventory
name = "core"                            # referenceable handle; optional,
                                         # defaults to the file stem; unique
path = "docker/compose.yml"
services = ["api", "db"]                 # authoritative: names the container
                                         # hosts otto registers
users = { db = "postgres", api = "1000:1000" }  # optional: declared default
                                         # access user per service; keys must
                                         # name a declared service

[[docker.use_cases]]                     # a FRAGMENT; repeatable, and two
name = "integration"                     # fragments sharing a name join one
composes = ["core"]                      # use-case. Handles from above.
provides = "edge"                        # optional: candidate provider of a
priority = 10                            # capability, higher priority wins
env = { LOG_LEVEL = "debug", PARENT_ADDR = "${otto:parent.ip}" }
pass_env = ["EDGE_TAG"]                  # allowlist copied from your shell
```

`name` is the image name, verbatim, and must not carry a tag. `context` is a
directory or a tar archive. {doc}`../cli/docker/build` is the home for what a
build does with them: the tag it applies and how an archive is used.

`dockerfile` and `context` are both paths on the machine running otto, and both
have the same base: a relative value is anchored to the **project root** (the
directory holding `.otto/`), never to `context`. So `dockerfile = "Dockerfile"`
with `context = "docker"` names `<project root>/Dockerfile`, not
`<project root>/docker/Dockerfile`; write `dockerfile = "docker/Dockerfile"` for
the second. The one exception is an archive `context`, whose `dockerfile` is a
path inside the archive. A Dockerfile or context that is not there is refused
before anything is built, in one line naming the image, the key and the path it
resolved to.

`context_files` places files from elsewhere in the project into a directory
context when otto stages it, for a Dockerfile that `ADD`s or `COPY`s them.
Each key is the path inside the context, as the Dockerfile names it: relative,
with forward slashes; `./x` and `x/` both mean `x`. Each value is a file or a
directory, anchored to the project root like `dockerfile`. When settings load,
otto refuses an empty or absolute key, a key that climbs out of the context
with `..`, two keys that name the same path, one key under another (`a` and
`a/b`), and `context_files` with an archive `context`. The rules checked
against the disk, and what a build does with the files, are in
{doc}`../cli/docker/build`; {doc}`../cli/docker/deliverable` is a worked
example.

`services` names the entries of *this* file's own `services:` block, and it is
authoritative: it is the list otto registers container hosts from, not a hint.
Its cardinality is unrelated to `[[docker.images]]`: one built image can back
several services, and a service may run a published image otto never builds.
(The per-project `compose_up` primitive additionally compares the declared list
against `docker compose config --services` after bringing the stack up and
warns on drift; the use-case deploy path registers from the declaration
alone.)

`users` declares the default access user per service — keys must name an
entry in `services`, and values are non-empty, whitespace-free strings passed
to docker verbatim (`"1000:1000"`, `"postgres"`, `"postgres:staff"`). See
{ref}`container-users` for how commands consume it.

Relative paths resolve against the project root — see
[Path resolution](#path-resolution).

A use-case fragment no longer takes `role` or `placement`: both are removed
and refused by name. The parent is `--parent`, or the lab's `docker_priority`
({ref}`Which host <docker-which-host>`).

{doc}`../cli/docker/use-cases` is the home for what these keys *mean* — how
fragments compete, what `${otto:...}` resolves to and where that
syntax is valid, and how the env channels merge. {doc}`../cli/docker/index`
lists the commands that read this block.
