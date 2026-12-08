# Settings file

*Reference.*

Every table and key you can set in a project's `.otto/settings.toml` and in
your own `~/.otto/settings.toml`, with its type, default and an example. To
adopt otto for a team step by step instead, see {doc}`team-setup`.

```{note}
Three directories share the `.otto` name and hold different things. This page
is about the **project's** `.otto/`: source configuration, committed with the
code. The output directory (the *xdir*) holds run outputs, and `~/.otto`,
otto's user-level home, holds state otto can rebuild, beside the default run
tree `otto-xdir/` and the `tls/` convention, which it cannot.
See [The workspace home](../cli/workspace-home.md).
```

## The settings file

A **project** is a directory that holds `.otto/settings.toml`; that directory
is the **project root**. otto finds a project through the `OTTOPATH`
environment variable, a list of project roots, never through the directory you
run `otto` from
([Projects, project roots and OTTOPATH](../overview.md#projects-project-roots-and-ottopath)).

`otto init` writes a starter file with every optional table present but
commented out ({doc}`../cli/init`). The smallest file otto accepts has two
keys:

```toml
name = "acme"
version = "1.0.0"
```

A typical project adds its code, its tests and where its hosts come from:

```toml
#:schema ./schemas/settings.schema.json
name = "acme"
version = "1.0.0"

libs  = ["pylib"]
tests = ["tests"]
init  = ["acme_instructions"]

# Where otto's hosts come from, read in order: later sources override
# earlier ones one element (or one labs table entry) at a time. This one is
# the lab source of that name in your ~/.otto/settings.toml.
[[lab.sources]]
key = "site-labs"

# Optional: preferences for every host this project touches.
# The selector is a Python regex fullmatched against the host id; ".*" is all.
[host_preferences.".*"]
ssh_options = { connect_timeout = 5.0, keepalive_interval = 30 }
```

The `#:schema` line points your editor at the JSON Schema that `otto init`
writes under `.otto/schemas/`, so the editor completes and checks every key on
this page as you type ({doc}`../cli/schema/editors`).

otto reads the file on every command. A key it does not know, a missing
required key or a value of the wrong type keeps the project from loading, and
the warning names the file, the key and the problem:

```console
$ otto --list-labs
warning: project root /home/me/acme: failed to load .otto/settings.toml: test: Extra inputs are not permitted [type=extra_forbidden]
error: no otto project found: none of the OTTOPATH roots loaded as a project (/home/me/acme); see the warnings above for why
```

A few more of the messages you may meet, each naming the key and the reason:

```text
name: Field required [type=missing]
version: Value error, version '1.0' must be MAJOR.MINOR.PATCH with an optional '-', '+' or '.' suffix (e.g. 1.2.3, 1.2.3-rc1) [type=value_error]
halt_install_on_failure: Input should be a valid boolean [type=bool_type]
reservations.backend: Field required [type=missing]
```

### A complete example

This file sets every table a project can declare, and it loads as written:
with a `common-libs` project beside it in `OTTOPATH` and a `site-labs` source
in the user file, otto listed its labs and products from it. Copy the parts
you need; every key is optional except `name` and `version`.

::::{admonition} A complete .otto/settings.toml
:collapsible: open

```toml
#:schema ./schemas/settings.schema.json
# The project's identity. Both keys are required.
name = "acme"
version = "1.4.0"

# Where otto finds your code. Relative paths resolve against the project root.
libs = ["pylib"]
tests = ["tests"]
init = ["acme_instructions"]

# Stop every host's later install waves when one host fails to install.
halt_install_on_failure = false

# Where the hosts come from: a lab repository declared in your user settings,
# then this project's own lab files, which override it element by element.
[[lab.sources]]
key = "site-labs"

[[lab.sources]]
name = "acme-local"
backend = "json"
paths = ["lab_data"]

# The labs and hosts this project is about. Required once the project declares
# products or dev tools.
[project]
lab_patterns = ["acme-.*"]
host_patterns = ["router.*", "dut.*"]

[[products]]
name = "firmware"
kind = "shell"
artifact = "build/fw.bin"
install = "./fw.bin --daemon &"
match = { os_type = ["unix", "busybox"] }
install_order = 10

[[dev_tools]]
name = "trace-probe"
kind = "shell"
artifact = "tools/probe.sh"

# Other otto projects this one builds on.
[dependencies]
required = ["common-libs >= 2.1, < 3"]
optional = ["metrics"]

# Preferences for every host whose id the selector fullmatches.
[host_preferences.".*"]
term = ["ssh", "telnet"]
transfer = ["sftp", "scp"]

[host_preferences.".*".ssh_options]
connect_timeout = 5.0
keepalive_interval = 30

[host_preferences."legacy-.*".ssh_options]
kex_algs = ["diffie-hellman-group14-sha1"]
server_host_key_algs = ["ssh-rsa"]

# A named bundle of host defaults that lab.json entries select with os_type.
# Quote a name that holds a dot: TOML reads a bare dot as a nested table.
[os_profiles."zephyr-3.7-fat32"]
base = "zephyr"
os_version = "3.7"
filesystem = "fat-ram"
max_filename_len = 32

# The reservation gate.
[reservations]
backend = "json"

[reservations.json]
path = "lab_data/reservations.json"

# Per-library logging floors.
[logging.levels]
asyncssh = "DEBUG"
noisy_vendor_sdk = "ERROR"

# TLS for the otto monitor dashboard.
[monitor]
tls_cert = "~/.otto/tls/monitor-cert.pem"
tls_key = "~/.otto/tls/monitor-key.pem"

# Coverage collection and reporting.
[coverage]
hosts = "dut.*"

[coverage.tiers.e2e]
kind = "e2e"
precedence = 10
color = "#22c55e"

[coverage.tiers.unit]
kind = "unit"
precedence = 20

[coverage.tiers.unit.products]
firmware = ["build/fw-tests"]

[coverage.tiers.unit.toolchain]
coverage_tool = "gcov-13"
lcov_args = ["--rc", "geninfo_unexecuted_blocks=1"]

[coverage.tiers.manual]
kind = "manual"
precedence = 30
max_age = "180d"

[[coverage.exclusions.rules]]
kind = "marker"
name = "GCOV_EXCL"

[[coverage.exclusions.rules]]
kind = "path"
patterns = ["vendor/**"]

[coverage.report]
high = 85
medium = 70
fail_under = 60

[coverage.tickets]
pattern = "ACME-[0-9]+"
url = "https://tracker.example.com/browse/{0}"

[coverage.overrides]
file = ".otto/coverage-overrides.toml"

# Images and compose stacks for otto docker.
[[docker.images]]
name = "acme-api"
dockerfile = "docker/api.Dockerfile"
context = "docker"
target = "prod"
build_args = { VERSION = "1.4.0" }

[[docker.composes]]
name = "core"
path = "docker/compose.yml"
services = ["api", "db"]
users = { db = "postgres" }

[[docker.use_cases]]
name = "integration"
composes = ["core"]
env = { LOG_LEVEL = "debug" }
```

::::

The inventory and credentials tables, `[inventory]`, `[creds]` and
`[[inventories]]`, usually live in your user file instead; see
[User-level settings](#user-level-settings).

### Path resolution

Every path that otto itself interprets is expanded with `~` (your home
directory) and, if it is still relative, resolved against **the project
root**, the directory containing `.otto/`. An absolute path is used as
written.

```toml
tests = ["tests"]                   # <project>/tests
libs  = ["../shared/pylib"]         # <project>/../shared/pylib

[monitor]
tls_cert = "~/.otto/tls/cert.pem"   # $HOME/.otto/tls/cert.pem
```

A path is never interpreted relative to the directory you happen to run `otto`
from. Use `~` when you want a per-user location, such as TLS material. When
several projects are active at once (`OTTOPATH`), each `settings.toml`
resolves against its own project root.

Some values are not paths otto interprets, and otto hands them on unchanged:

- The option tables under `[host_preferences]`, such as `ssh_options`. Its
  `known_hosts` path, for example, is expanded with `~` and otherwise used as
  written, so a relative one is relative to the current directory.
- Paths in a host's own domain, such as a `[[products]]` entry's `stage_dir`
  or `cov_dir`.
- Defaults in an `[os_profiles]` table ({doc}`os-profiles`).

A backend's own keys are parsed by that backend. A lab-source backend anchors
a relative path at `LabSourceEnv.anchor`, never at `project_root`, which names
the project the source belongs to ({ref}`lab-source-config-model`). A
reservation backend receives `ReservationEnv.project_root` and can anchor a
relative path there, as the built-in `[reservations.json] path` does
({doc}`../cli/reservation/index`). In the user file, a relative path anchors
to otto's home directory, `~/.otto`, rather than to any project.

#### Removed: `${sut_dir}`

Earlier versions expanded `${sut_dir}` to the project root.  It is gone, and
no longer special in any way: a settings file still containing it gets a
directory literally named `${sut_dir}`.

Drop the prefix: `"${sut_dir}/tests"` becomes `"tests"`, and
`"${sut_dir}/../shared"` becomes `"../shared"`.

Values otto hands on without interpreting them, such as `ssh_options`, must
now be absolute.

## Field reference

Every top-level key and table of a project's `settings.toml`. The file
refuses any key not listed here, naming it.

| Key or table | Type | Default | Section |
| --- | --- | --- | --- |
| `name` | string | required | [Project identity and code](#project-identity-and-code) |
| `version` | string | required | [Project identity and code](#project-identity-and-code) |
| `libs` | list of paths | `[]` | [Project identity and code](#project-identity-and-code) |
| `tests` | list of paths | `[]` | [Project identity and code](#project-identity-and-code) |
| `init` | list of module names | `[]` | [Project identity and code](#project-identity-and-code) |
| `halt_install_on_failure` | boolean | `false` | [Project identity and code](#project-identity-and-code) |
| `[[lab.sources]]` | array of tables | none | [Lab sources](#lab-sources) |
| `[project]` | table | none | [The project's labs and hosts](#the-projects-labs-and-hosts) |
| `[[products]]`, `[[dev_tools]]` | arrays of tables | `[]` | [Products and dev tools](#products-and-dev-tools) |
| `[host_preferences]` | table of selectors | `{}` | [Host preferences](#host-preferences) |
| `[os_profiles]` | table of profiles | `{}` | [OS profiles](#os-profiles) |
| `[dependencies]` | table | no dependencies | [Declaring dependencies between projects](#declaring-dependencies-between-projects) |
| `[coverage]` | table | no coverage | [Coverage](#coverage) |
| `[reservations]` | table | no gate | [Reservations](#reservations) |
| `[inventory]`, `[creds]`, `[[inventories]]` | tables | none | [Inventories and credentials](#inventories-and-credentials) |
| `[monitor]` | table | no TLS | [Monitor](#monitor) |
| `[logging.levels]` | table | otto's defaults | {ref}`[logging.levels] <logging-levels>` |
| `[docker]` | table | no images or stacks | [Docker images and compose stacks](#docker-images-and-compose-stacks) |

### Project identity and code

`name`
: **Required.** String. The product or repository name, shown in CLI panels
  and log output. Other projects refer to this project by it in their
  `[dependencies]`.

`version`
: **Required.** String in the form `MAJOR.MINOR.PATCH`, optionally followed by
  a `-`, `+` or `.` suffix: `"1.2.3"`, `"1.2.3-rc1"`. `"1.0"` is refused.

```{include} ../examples/agent-skills/fragments/settings-fields.md
```

(settings-halt-install-on-failure)=
`halt_install_on_failure`
: Boolean. Default `false`. Whether one host's install failure stops this
  project's install waves on the other hosts. With `false`, the failed host
  drops out and the other hosts install this project's later waves. With
  `true`, once a host fails during one of this project's install waves, no
  later wave starts, and the other hosts report their remaining products as
  Skipped. Each project reads its own setting. A project that fails still
  stops the walk before the projects after it
  ([the walk](../cli/run/defaults.md#zero-effort-one-project-one-command)).
  Read by `otto run install`, `--ensure` and an `ensure("installed")` marker;
  `otto host <id> install`, `uninstall` and `cleanup` ignore it. The value
  must be a TOML boolean, so `"yes"` or `1` is refused. See
  {ref}`install-waves`.

  ```toml
  halt_install_on_failure = true
  ```

### Lab sources

`[[lab.sources]]` is an ordered array of **lab sources**: where otto's hosts
come from. Every source is read, in order, and a later source overrides an
earlier one, one element (or one `labs` table entry) at a time. A project may
declare none. The `[lab]` table holds nothing but `sources`, and a `[lab]`
table with an empty `sources` list is refused. {doc}`host-sources` is the full
treatment.

An entry takes one of two shapes.

**A declaration** names a backend and carries that backend's own keys inline:

| Key | Type | Default | What it does |
| --- | --- | --- | --- |
| `backend` | string | required | A registered lab-source backend. `"json"` and `"jsonnet"` ship with otto. |
| `name` | string | none | A label for the source in warnings and errors. |
| any other key | the backend's | | Parsed by the backend when otto prepares the source, after `init` has run. |

The built-in backends take these keys; relative paths anchor to the project
root:

| Backend | Key | Type | Default | What it does |
| --- | --- | --- | --- | --- |
| `json` | `paths` | non-empty list of paths | required | Directories (their `lab.json`), `.json` files or globs over `.json` files. |
| `jsonnet` | `paths` | non-empty list of paths | required | Directories (their `lab.jsonnet`), `.jsonnet` entry files or globs to render. |
| `jsonnet` | `import_paths` | list of paths | `["lab_data/lib"]` | Directories a template's imports resolve under, in order. |
| `jsonnet` | `inventories` | list of strings | `[]` | The inventories the templates read, and the only ones a rendered reference may name. |
| `jsonnet` | `scope` | table of `names`, `prefixes` | none | The lab names the source may declare, exactly or by literal prefix. |
| `jsonnet` | `overrides` | list of strings | `[]` | Elements that may replace another source's element with different machines. |

```toml
[[lab.sources]]
name = "bench"
backend = "json"
paths = ["lab_data", "extra/*.json"]

[[lab.sources]]
backend = "jsonnet"
paths = ["lab_data/racks.jsonnet"]
scope = { prefixes = ["rack-"] }
```

**A reference** has exactly one key, `key`, naming a user lab source declared
in `~/.otto/settings.toml` ([User-level settings](#user-level-settings)). The
name matches `^[a-z][a-z0-9_-]*$`:

```toml
[[lab.sources]]
key = "site-labs"
```

Settings parsing keeps a reference as written, so a malformed one does not
stop the project from loading; otto refuses it when it prepares the sources.
See {ref}`user-lab-sources` for the name rules, and
{ref}`choosing-where-a-lab-source-lives` for when to declare a source in the
project and when in the user file.

### The project's labs and hosts

`[project]` declares this project's **fleet of interest**: the labs it applies
to and the hosts it targets inside them. Both keys are lists of Python
regexes, matched with `re.fullmatch`, so `"bench"` does not match
`"bench-2"`; write `"bench.*"`.

| Key | Type | Default | What it does |
| --- | --- | --- | --- |
| `lab_patterns` | list of regexes | none | The labs this project applies to; a lab applies when any entry fullmatches its name. Leaving it unset means no lab, not every lab. |
| `host_patterns` | list of regexes | `[".*"]` | The hosts of interest inside those labs; a host is of interest when any entry fullmatches its id. |

```toml
[project]
lab_patterns = ["tech-[0-9]+", "bench"]
host_patterns = ["router.*", "dut.*"]
```

The table bounds every fleet walk the project drives and gates its product and
dev-tool providers. It becomes **required** once the project registers one of
those providers or declares a non-empty `[[products]]` or `[[dev_tools]]`
array: otto then refuses to start without it. A project with only `[docker]`
tables needs none. A pattern that Python's `re` module cannot compile is
refused when the file loads. See {ref}`project-scope` for the full schema and
{doc}`../cli/run/defaults` for what it does to a walk.

### Products and dev tools

`[[products]]` declares the software under test, and `[[dev_tools]]` the tools
otto puts on a host beside it. Each entry is matched to hosts and bound to a
registered *kind*, which installs it. The two arrays share one schema, except
`install_order`. {doc}`declared-products-tools` is the full treatment.

| Key | Type | Default | What it does |
| --- | --- | --- | --- |
| `name` | string | required | The entry's name. |
| `kind` | string | none | A registered kind. Products: `shell`, `kmod`, `docker_image`, `docker_compose`, `embedded`. Dev tools: `shell`, `kmod`, `kmodcov`. |
| `class` | string | none | A class to bind instead of a kind, as `"package.module:ClassName"`. Set exactly one of `kind` and `class`. |
| `match` | table | `{}`, every host | Which hosts get the entry: host fields mapped to a value or a list of values. |
| `variant` | string | none, both | `"debug"` installs only under `--debug`, `"field"` only under `--field`. |
| `install_order` | integer | the class's default | `[[products]]` only: the install wave. `[[dev_tools]]` refuses it. |
| any other key | the kind's | | A parameter for the kind, such as `artifact`, `install`, `cov_dir` or `stage_dir`. |

```toml
[[products]]
name = "firmware"
kind = "shell"
artifact = "build/fw.bin"
install = "./fw.bin --daemon &"
match = { os_type = ["unix", "busybox"], "metadata.hw_rev" = "rev2" }
variant = "field"
install_order = 10
cov_dir = "/tmp/firmware"

[[dev_tools]]
name = "trace-probe"
kind = "shell"
artifact = "tools/probe.sh"
```

A product entry is also where coverage is configured per product: `cov_dir`
(the host directory its counters are written under), `debug_log_globs` and
`instrumented`. Declaring either array makes `[project]` required.

### Host preferences

`[host_preferences]` sets values for every host whose id a selector matches,
so that you do not repeat them on each host entry. Each sub-table key is a
Python regex fullmatched against host ids; `".*"` is every host. Its values
win over the host's `lab.json` entry. {ref}`host-preferences` is the full
treatment, and {doc}`precedence` places it among a host's other layers.

Under a selector, two kinds of key are allowed:

`term`, `transfer`, `impairer`
: Ordered lists of backend names. otto uses the first one that is also in the
  host's own list (`valid_terms`, `valid_transfers`, `valid_impairers`), and
  skips a name the host does not offer.

`ssh_options`, `telnet_options`, `sftp_options`, `scp_options`, `ftp_options`, `nc_options`, `userland_options`, `reboot_options`
: Option tables, checked key by key against the same fields a host entry
  takes. Only the keys you write are applied; every other key keeps the
  host's value or otto's default. The keys of each table are on
  {doc}`host-options` (and {ref}`userland-capabilities` for
  `userland_options`).

```toml
[host_preferences.".*"]
term = ["ssh", "telnet"]
transfer = ["sftp", "scp"]

[host_preferences.".*".ssh_options]
connect_timeout = 5.0
keepalive_interval = 30

[host_preferences."router.*".telnet_options]
port = 2323
```

Any other key is refused, with the list of valid ones:

```text
host_preferences: Value error, unknown [host_preferences] key 'terms' under selector '.*'. Valid selections: impairer, term, transfer. Valid option tables: ftp_options, nc_options, reboot_options, scp_options, sftp_options, ssh_options, telnet_options, userland_options. [type=value_error]
```

The `[host_defaults]` table was removed; its option tables move under
`[host_preferences."<selector>".<opt>]`.

### Legacy SSH servers

`ssh_options` carries asyncssh's algorithm lists as preference-ordered
lists: the handshake uses the client's first entry that the server also
supports. An old SSH server (a 2012-era dropbear, for example) speaks only
SHA-1-era algorithms, some of which are not in the default offer.
[SSH algorithm matrix](../architecture/ssh-algorithms.md) lists every
algorithm otto can negotiate and which ones are. An option table may sit
under a selector, so one block can cover a family of hosts:

```toml
[host_preferences."legacy-.*".ssh_options]
kex_algs = ["diffie-hellman-group14-sha1", "diffie-hellman-group1-sha1"]
server_host_key_algs = ["ssh-rsa", "ssh-dss"]
encryption_algs = ["aes128-ctr", "aes128-cbc", "3des-cbc"]
mac_algs = ["hmac-sha1", "hmac-md5"]
```

The same table sits on a host's own record as `ssh_options` in lab data.
Names are asyncssh's; asyncssh refuses an unknown one at connect time.
A `server_host_key_algs` list replaces otto's own choice of host-key
algorithms ({ref}`host-key-settings`), so keep the type of the key otto
recorded for these hosts in it: a host that can no longer present that
type is refused as a changed key.

To see what otto offered and what the server agreed to:

- Run with `--log-level DEBUG`. otto logs the connect keyword arguments
  before each handshake (secrets redacted) and the negotiated cipher, MAC,
  compression and server banner after it.
- Set `OTTO_SSH_DEBUG=2` as well for asyncssh's own trace, the only place the
  chosen key-exchange algorithm is printed. A valid value also lifts otto's
  `asyncssh` logger floor to `DEBUG` (otto pins it at `WARNING` by default),
  so the trace reaches the console under `--log-level DEBUG`.
- The `[logging.levels] asyncssh = "DEBUG"` entry below lifts the same floor
  without the environment variable. A valid `OTTO_SSH_DEBUG` overrides it
  from the first connect on, for the rest of the process; unset the variable
  to get the project's entry back.

```{warning}
`OTTO_SSH_DEBUG=3` is asyncssh's raw packet dump. It logs the
password-authentication request and every channel byte, so passwords and
`sudo` or `su` answers appear in clear in the log. otto logs a warning saying
so the first time it applies level 3. Use it only against a test host, and
delete the log afterwards.
```

### OS profiles

`[os_profiles.<name>]` declares a named bundle of host defaults that a
`lab.json` entry selects with `"os_type": "<name>"`. {doc}`os-profiles` is the
full treatment.

| Key | Type | Default | What it does |
| --- | --- | --- | --- |
| `base` | string | required | A registered host class: `"unix"`, `"embedded"`, `"zephyr"`, or one an `init` module registers. |
| any other key | that field's type | | A default for a field the base's host entry accepts (any field but `os_type` and `inventory`), merged beneath each host's own fields. |

```toml
[os_profiles."zephyr-3.7-fat32"]
base = "zephyr"
os_version = "3.7"
filesystem = "fat-ram"
max_filename_len = 32
```

Quote a profile name that holds a dot, as above. Unquoted,
`[os_profiles.zephyr-3.7-fat32]` is two nested tables, `zephyr-3` and
`7-fat32`, and the file is refused with
`os_profiles.zephyr-3.base: Field required`.

Settings parsing checks only the shape: a `base` string and default values.
`base` and the field names are checked after every project's `init` modules
have run, so `base` may name a host class one of them registers.

(settings-coverage)=

### Coverage

`[coverage]` configures gcov collection and reporting. Where counters live on
a host is each product's business (its `cov_dir`), so this table carries only
what is lab-wide. otto collects coverage only for a project whose `[coverage]`
table sets `hosts`, `tiers` or `embedded`. An empty table, or one holding only
`exclusions`, `report`, `tickets` or `overrides`, counts as none, and
`otto test --cov` then refuses to run.

| Key or table | Type | Default | What it does |
| --- | --- | --- | --- |
| `hosts` | regex string | every host | Fullmatched against host ids: only matching hosts are collected from. An empty string is refused ({ref}`coverage-configuration`). |
| `[coverage.tiers.<name>]` | table | none | A coverage tier ({doc}`../cli/cov/tiers`). |
| `[coverage.embedded]` | table | none | Where an embedded product's `.gcno` files are ([Embedded coverage configuration](../cli/cov/instrumenting/embedded-reference.md#embedded-coverage-configuration)). |
| `[[coverage.exclusions.rules]]` | array of tables | `[]` | Rules that remove lines from the data ({doc}`../cli/cov/exclusions`). |
| `[coverage.report]` | table | defaults below | Color thresholds and the failure floor ({doc}`../cli/cov/thresholds`). |
| `[coverage.tickets]` | table | none | Ticket attribution from commit messages ({doc}`../cli/cov/tickets`). |
| `[coverage.overrides]` | table | none | The manual-testing override file ({doc}`../cli/cov/tickets`). |

**A tier**, `[coverage.tiers.<name>]`:

| Key | Type | Default | What it does |
| --- | --- | --- | --- |
| `kind` | `"e2e"`, `"unit"` or `"manual"` | required | What kind of evidence the tier holds. |
| `precedence` | integer | required | The tier's rank among the others. |
| `color` | string | none | A CSS color name or `#RRGGBB`. |
| `max_age` | string | none | `"<days>d"`, for example `"180d"`: evidence older than this is flagged as aging, never dropped. Meant for `manual` tiers. |
| `[coverage.tiers.<name>.products]` | table of lists of paths | `{}` | `unit` only. Named product views, each a list of build directories: `firmware = ["build/fw-tests"]`. A directory belongs to one view; one that equals or sits inside another is refused. |
| `[coverage.tiers.<name>.toolchain]` | table | none | `unit` only. The tools the tier's captures run ({ref}`coverage-unit-toolchain`). |

A tier's `toolchain` table takes `coverage_tool` (the reader of the build's
counters, such as `"gcov-13"` or `"llvm-cov"`; unset, the build's own stamps
choose it), `lcov` (unset, `lcov` from `PATH`) and `lcov_args` (extra
arguments, one per entry). A value without a `/` is looked up on `PATH`; one
with a `/` is a path, anchored at the project root. The removed `harvest_dirs`
key is refused with a pointer to `products`.

**An exclusion rule**, `[[coverage.exclusions.rules]]`, is one of four kinds.
Every rule also takes `stat`, `"line"` (the default) or `"branch"`:

| `kind` | Keys | What it excludes |
| --- | --- | --- |
| `"marker"` | `name` (required, one word) | Lines carrying a marker family: `GCOV_EXCL` covers `GCOV_EXCL_LINE`, `GCOV_EXCL_START` and `GCOV_EXCL_STOP`. |
| `"preprocessor"` | exactly one of `pattern` (a regex) or `macros` (a list) | Code inside matching preprocessor conditionals. |
| `"path"` | `patterns` (required, a list of globs) | Whole files. |
| `"regex"` | `pattern` (required, a regex) | Any source line matching the pattern. |

**Report thresholds**, `[coverage.report]`:

| Key | Type | Default | What it does |
| --- | --- | --- | --- |
| `high` | number, 0 to 100 | `80.0` | At or above this percentage, a figure renders green. |
| `medium` | number, 0 to 100 | `70.0` | At or above this, yellow; below it, red. Must not exceed `high`. |
| `fail_under` | number, 0 to 100 | none | `otto cov report` exits 1 when overall line coverage is below this. |

**Tickets and overrides**:

| Table | Key | Type | Default | What it does |
| --- | --- | --- | --- | --- |
| `[coverage.tickets]` | `pattern` | regex string | required | Finds ticket ids in commit messages. |
| `[coverage.tickets]` | `url` | string | none | A link for each ticket, with `{0}` or named groups from `pattern`. |
| `[coverage.overrides]` | `file` | path | `.otto/coverage-overrides.toml` | The manual-testing override file. |

```toml
[coverage]
hosts = "dut.*"

[coverage.tiers.nightly]
kind = "e2e"
precedence = 10

[coverage.tiers.unit]
kind = "unit"
precedence = 20

[coverage.tiers.unit.products]
app = ["build/app-tests"]

[[coverage.exclusions.rules]]
kind = "preprocessor"
macros = ["DEBUG_LOG"]
stat = "branch"

[coverage.report]
fail_under = 60
```

### Reservations

`[reservations]` turns on the **reservation gate**: otto refuses to start
live-lab commands against resources the current user does not hold. Leaving
the table out means no gate. Once the table is present, `backend` is required,
so a bare `[reservations]` header refuses the load rather than silently
allowing everything. {doc}`../cli/reservation/index` covers the backends, the
file format and the `--holder` and `-R` overrides.

| Key | Type | Default | What it does |
| --- | --- | --- | --- |
| `backend` | string | required | A registered reservation backend. `"none"` turns the gate off explicitly; `"json"` reads a reservation file. |
| `url` | string | none | The scheduler's address, for a backend that needs one. The `json` backend ignores it. |
| `[reservations.<backend>]` | table | | The backend's own keys. |

The `json` backend's table takes one key, `path` (required): the reservation
file, anchored to the project root.

::::{md-tab-set}
:::{md-tab-item} A reservation file
```toml
[reservations]
backend = "json"

[reservations.json]
path = "lab_data/reservations.json"
```
:::
:::{md-tab-item} No scheduler yet
```toml
[reservations]
backend = "none"
```
:::
::::

### Inventories and credentials

Three tables say where a host entry that references an **inventory** (a
tool-agnostic list of machines) reads its machine facts and credentials. Their
usual home is the user file ([User-level settings](#user-level-settings)); a
table in a project overrides the user file's for that project. When more than
one active project declares one, the tables must be identical or otto refuses
to start, naming both. {doc}`inventory` is the full treatment.

`[inventory]` selects the default inventory:

| Key | Type | Default | What it does |
| --- | --- | --- | --- |
| `backend` | string | required | A registered inventory backend: `"json"` and `"netbox"` ship with otto. |
| `cache_ttl` | string | `"24h"` | How long a fetched snapshot stays fresh: `"0"` (no caching), or `<n>m`, `<n>h` or `<n>d`. |
| any other key | the backend's | | Parsed by the backend. |

The built-in backends take these keys:

| Backend | Key | Type | Default | What it does |
| --- | --- | --- | --- | --- |
| `json` | `path` | path | required | The inventory file, anchored to the project root. A `.jsonnet` file is rendered first. |
| `json` | `supplies` | list of field names | every fillable field | The record fields this inventory supplies. |
| `json` | `import_paths` | list of paths | `[]` | Where a `.jsonnet` file's imports resolve. |
| `netbox` | `url` | string | required | Base URL of the NetBox instance. |
| `netbox` | `token_env` | string | `"NETBOX_TOKEN"` | The environment variable holding the API token. |
| `netbox` | `filter` | table | none | A device filter, forwarded verbatim. |
| `netbox` | `ip_source` | string | `"primary_ip4"` | A device's address: `"primary_ip4"`, `"oob_ip"` or `"cf:<custom field>"`. |
| `netbox` | `custom_fields` | table | none | Record field mapped to a NetBox custom field name. |
| `netbox` | `extra_custom_fields` | list of strings | none | Custom fields carried through in the record's `extra`. |
| `netbox` | `virtual_machines` | boolean | `false` | Also read virtual machines. |
| `netbox` | `vm_filter` | table | none | A virtual-machine filter, forwarded verbatim. |
| `netbox` | `vm_ip_source` | string | `"primary_ip4"` | A virtual machine's address: `"primary_ip4"` or `"cf:<custom field>"`. |
| `netbox` | `timeout` | number | `30.0` | Seconds one request to NetBox may take. |

`[creds]` selects the **creds store**, credentials by inventory key: the
lowest of the three credential layers (lab file over inventory record over
store, by login and its scope, {ref}`cred-protocols`). It takes `backend`
(`"json"` ships with otto) and the backend's keys; the `json` store takes
`path`, anchored to the project root. It is resolved independently of
`[inventory]`, and needs an inventory to be keyed against.

`[[inventories]]` declares **named inventories**, each read only by host
entries that name it. An entry reserves four keys: `name` (required,
non-empty, unique in the file), `backend` and `cache_ttl` (as above), and
`creds`, a sub-table holding that entry's own creds store with the keys of
`[creds]`. Every other key belongs to the backend. An entry named `default`
binds the inventory that bare references use, as `[inventory]` would. See
{ref}`named-inventories`.

::::{md-tab-set}
:::{md-tab-item} JSON files
```toml
[inventory]
backend = "json"
path = "lab_data/inventory.json"
supplies = ["ip"]

[creds]
backend = "json"
path = "lab_data/creds.json"
```
:::
:::{md-tab-item} NetBox
```toml
[inventory]
backend = "netbox"
url = "https://netbox.example.com"
token_env = "NETBOX_TOKEN"
filter = { site = "lab-a", status = "active" }
cache_ttl = "12h"
```
:::
:::{md-tab-item} Named inventories
```toml
[[inventories]]
name = "default"
backend = "json"
path = "lab_data/inventory.json"

[[inventories]]
name = "virtual"
backend = "json"
path = "lab_data/virtual.json"

[inventories.creds]
backend = "json"
path = "lab_data/virtual-creds.json"
```
:::
::::

One file may not say the same thing twice. otto refuses:

- two `[[inventories]]` entries with the same `name`;
- `[inventory]` beside an entry named `default`;
- `[creds]` beside a `creds` sub-table on the `default` entry;
- in a project file only, `[[inventories]]` and `[creds]` without binding
  `default` itself (by `[inventory]` or a `default` entry). That `[creds]`
  would bind to the process's `default` inventory; move it into the owning
  entry's `creds` sub-table.

The `creds_file` key that `[inventory]` once took is refused with a pointer to
`[creds]`. A key the backend does not know, or a value of the wrong type,
fails when the table is read, naming the field, the backend and the settings
file: `urll =` under a NetBox `[inventory]` stops there, not later when otto
first fetches. A value of the right type that the backend refuses when it is
built (NetBox's `ip_source` or `timeout`, say) fails the same way.

### Monitor

`[monitor]` points the `otto monitor` dashboard at TLS material. Without it,
the dashboard serves plain HTTP with a per-run access key.
{doc}`../cli/monitor/tls-certificates` gives the steps to create the files.

| Key | Type | Default | What it does |
| --- | --- | --- | --- |
| `tls_cert` | path | none | The certificate, or one PEM file holding both certificate and key. |
| `tls_key` | path | none | The private key. Refused without `tls_cert`. |

```toml
[monitor]
tls_cert = "~/.otto/tls/monitor-cert.pem"
tls_key = "~/.otto/tls/monitor-key.pem"
```

The file is committed and shared, so point it under `~/.otto/tls/`: the same
text resolves to each user's own files.

(logging-levels)=

### `[logging.levels]`

otto captures every logger in the process by propagation to the root
logger, so nothing needs registering. `[logging.levels]` shapes *what enters*
otto's logs: a logger name mapped to the minimum level otto admits from it.
otto ships its own per-library defaults (a few known-noisy dependencies
quieted at `WARNING`); entries here override or extend them.

```toml
[logging.levels]
asyncssh = "DEBUG"          # unmute one of otto's defaults for an SSH debugging session
noisy_vendor_sdk = "ERROR"  # quiet a library of your own
```

- **Enters, then shows.** This table decides what enters otto's logs; the
  log outputs decide what shows. `--log-level` still governs the console and
  `console.log`, and `verbose.log` has its own floor, so `asyncssh = "DEBUG"`
  reaches the console only once `--log-level DEBUG` is also given.
- **Defaults are overridable, not exhaustive.** A logger not listed here is
  captured normally; the table only quiets or un-quiets specific loggers.
  otto's own defaults are
  {data}`otto.logger.management.DEFAULT_LIBRARY_LEVELS`.
- **Logger names are free-form; levels are not.** An unknown logger name is
  accepted, so you can quiet a library before it is even installed. The level
  must be one of `DEBUG`, `INFO`, `WARNING`, `WARN`, `ERROR`, `CRITICAL` or
  `CRIT`, in any case.
- **`otto` and `otto.*` are refused.** otto's own verbosity is
  `--log-level`'s job, not this table's.
- **Tables from several projects merge.** When more than one active project
  sets `[logging.levels]`, the tables are combined; two projects setting the
  *same* logger to *different* levels is an error naming both projects and the
  logger. The same level twice is fine.

The `capture` key that used to live under `[logging]` is gone: capture is
automatic now that otto configures the root logger, so a `settings.toml` still
carrying it fails validation, naming the file and pointing here.

### Removed keys

These keys belonged to earlier versions. Each is refused by name, and the
message says what replaced it:

| Removed | Use instead |
| --- | --- |
| `[host_defaults]` | `[host_preferences."<selector>".<opt>]` |
| `labs = [...]`, `lab_data_type` | `[[lab.sources]]` entries |
| `[lab] backend` | `backend` on each `[[lab.sources]]` entry |
| `[env]` | nothing: `otto env` always uses the `uv` installed with otto |
| `[logging] capture` | nothing: capture is automatic; see `[logging.levels]` |
| `[inventory] creds_file` | a `[creds]` table |
| `[coverage.tiers.<name>] harvest_dirs` | `[coverage.tiers.<name>.products]` |
| `[docker] registry_url` | the registry in the image `name`, or `--tag` |
| `role`, `placement` on `[[docker.use_cases]]` | `--parent`, or a host's `docker_priority` |

## Settings outside the project

### User-level settings

One file sits outside every project root: `~/.otto/settings.toml`, otto's
**user-level** settings. It holds what is true of you and your machine rather
than of a project: `[inventory]`, `[creds]`, `[[inventories]]`,
`[[lab.sources]]` and `[cache]`.

```toml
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

The file lives under otto's home, so `OTTO_HOME` relocates it along with
everything else there, and a relative path inside it anchors to that
directory rather than to any project. A project-only table pasted into it
(`[reservations]`, say) is an error naming the key: this file is not a second
`settings.toml`. To have your editor complete and check it, see
{ref}`editor-user-settings`.

| Table | What it holds |
| --- | --- |
| `[inventory]`, `[creds]` | The same keys as in a project ([Inventories and credentials](#inventories-and-credentials)). A project's own table overrides the matching one here. |
| `[[inventories]]` | The same entries and rules as in a project, except one: `[creds]` beside named entries is not refused here; it stays the creds store for `default`. |
| `[[lab.sources]]` | **User lab sources**: declarations only, each with `name` required (matching `^[a-z][a-z0-9_-]*$`) and unique in the file. A reference (`key` without `backend`) is refused here. |
| `[cache]` | One key, `enabled` (boolean, default `true`): whether otto may use its caches. |

A project uses a user lab source by referencing its name
(`key = "<name>"`). otto never reads an entry no active project references, so
a mistake in one cannot turn the cache off or fail a project that references
nothing. A user source with `backend = "jsonnet"` must state `import_paths`
(an empty list is allowed), because the project default `lab_data/lib` would
resolve under otto's home. When to declare a source here and when in a
project is on {ref}`choosing-where-a-lab-source-lives`.

otto writes this file itself in two cases, keeping the rest of it as written:
`otto cache disable` creates or edits the `[cache]` table (and
`otto cache enable` edits an existing one), and `otto init --lab-source
NAME=PATH` adds one `[[lab.sources]]` entry when the file declares no source
`NAME` ({ref}`init-lab-source`). Otherwise you write it by hand, for example
when you adopt an inventory.

What turning the cache off covers and how to flip it is on
[Turning the cache off](../cli/cache/index.md#turning-the-cache-off). A user
settings file that does not parse or validate, or cannot be read (a directory
where the file should be, a permission error), turns the cache off until it is
fixed: `otto cache info` prints the error on its first line, and both
`otto cache enable` and `otto cache disable` refuse with a one-line error that
names the file's path (see
[enable and disable](../cli/cache/index.md#enable-and-disable)).

### Environment variables

A few settings come from the environment rather than a file: `OTTOPATH`,
`OTTO_HOME`, and the `OTTO_*` variables behind the global options, such as
`OTTO_LAB` for `--lab`. {doc}`../cli/environment-variables` lists every one,
and {doc}`precedence` gives the order in which a flag, a variable, a settings
file and a default win.

## What happens at startup

Every `otto` command starts the same way:

1. **Read the environment.** otto reads `OTTOPATH` to find the project roots.
2. **Discover the projects.** For each root, otto reads and validates its
   `.otto/settings.toml`.
3. **Apply the settings.** In dependency order, otto adds each project's
   `libs` directories to `sys.path` and imports the modules listed in its
   `init`, which register instructions, options and backends. Test files are
   not imported here, only inside a pytest session.
4. **Load the lab.** After every project's `init` modules have run, otto
   prepares each project's `[[lab.sources]]` entries through their backends
   (parsing each backend's own keys), concatenates them in `OTTOPATH` order,
   and loads the labs named by `--lab` or `OTTO_LAB`. A later source
   overrides an earlier one per record (an element, or a `labs` table entry),
   with a warning naming both. Several labs combine their hosts: name them
   with `+` (`--lab lab_a+lab_b`). The sources are pluggable; see
   {doc}`host-sources`.
5. **Create the run context.** otto builds the global context from the
   loaded projects and lab, which makes hosts available to the zero-argument
   accessors (`get_host`, `all_hosts`) in every command.

A project whose settings fail to load is reported as a warning and left out,
and the other projects keep working. See
{doc}`../architecture/subsystems/bootstrap` for how this sequence composes
several projects into one process and contains per-file failures.

## Multiple projects

One otto command can use several projects at once: list each project root in
`OTTOPATH`, separated by the operating system's path separator (`:` on Linux
and macOS, `;` on Windows), like `PATH`
([Projects, project roots and OTTOPATH](../overview.md#projects-project-roots-and-ottopath)).
A comma is not a separator; it is part of a path.

```console
$ export OTTOPATH=/work/acme:/work/common-libs
$ otto --list-labs
```

Each project keeps its own settings, `libs`, tests and lab sources, and
otto combines them at startup:

- Instructions and registered options from every project appear in the CLI.
  A flag that one project registers is offered on every command its class
  covers, whichever project's command you run, as long as that project takes
  part in the run. It drops out when the selected lab falls outside the
  project's `lab_patterns`, or when you switch the project off with `-E`
  ([When a project is out of scope](../setup/options-advanced.md#when-a-project-is-out-of-scope)).
- `otto test` finds tests in every project.
- Every project's `[[lab.sources]]` entries are concatenated in `OTTOPATH`
  order.
- `[host_preferences]` tables apply in `OTTOPATH` order: a later project's
  value wins.
- `[logging.levels]` tables merge, and `[inventory]` or `[creds]` tables that
  more than one project declares must be identical.

### Declaring dependencies between projects

When one project's libraries or tests build on another's, declare it in
`.otto/settings.toml`:

```toml
[dependencies]
required = ["vantage >= 2.1, < 3", "common-libs"]
optional = ["metrics >= 1.4"]
```

| Key | Type | Default | What it does |
| --- | --- | --- | --- |
| `required` | list of strings | `[]` | Projects that must be present and compatible. |
| `optional` | list of strings | `[]` | Projects used when present. |

Each entry is a project name, matched against other projects' `name` fields
ignoring case and punctuation, optionally followed by comma-separated version
constraints that must all hold, using `==`, `!=`, `>=`, `<=`, `>` and `<`.
Versions may be shortened (`< 3` means `< 3.0.0`). A version's extra tag
(`1.2.3-rc1`) is never compared, so `1.2.3-rc1` satisfies `>= 1.2.3`, and a
constraint may not carry one. When the file loads, otto refuses a constraint
that can never hold (`>= 3, < 2`), a project listed as both required and
optional, and a project that depends on itself.

After discovering every project in `OTTOPATH`, otto checks the declarations:

- A **required** dependency that is missing or version-incompatible fails
  that project loudly: its instructions and tests do not load, and other
  projects are unaffected. Projects that require a failed project are skipped
  too, with the root cause named.
- A required dependency whose `init` module fails to import (or whose
  `[os_profiles]` table fails its check) does **not** skip its dependents:
  their `init` modules still run. Instead, the failure is fatal for any run in
  which a project that requires it, directly or transitively, takes part, even
  if the failed project itself is switched off or outside the loaded labs. See
  {doc}`../cli/projects`.
- An **optional** dependency that is absent is fine. One that is present but
  incompatible prints a startup warning (the feature stays off) and never
  blocks commands.
- otto also checks that a compatible version is *possible* at all: if two
  projects' required constraints on the same project can never both hold
  (`>= 2` and `< 2`), every participant gets an error naming all the
  constraints.
- Projects load in dependency order: a dependency's `libs` and `init` modules
  load before its dependents'. Projects with no declared dependencies keep
  `OTTOPATH` order exactly.

`otto --list-labs` shows each project's dependencies and their status along
the bottom of its panel:

```text
╭──────────────── acme 1.4.0 ────────────────╮
│                                            │
│ • acme-bench                               │
│ • acme-rack                                │
│                                            │
╰─ ✓ common-libs 2.3.0 · ○ metrics (absent) ─╯
```

In Python, `ctx.unscoped.projects` holds every parsed project
({ref}`project-scope-python`; `ctx.projects` holds only those taking part),
and {func}`otto.bootstrap.get_projects` answers outside a run. Each project
carries a `dependencies` list with each dependency's status and the
provider's version.

### `[dependencies]` names projects; `pyproject.toml` names packages

The two are easy to confuse and never overlap:

| Where | What it declares | Read by | To decide |
| ----- | ---------------- | ------- | --------- |
| `[dependencies]` in `.otto/settings.toml` | Other **projects** in `OTTOPATH` this one needs | the dependency check at startup | the order projects load in, and which are skipped |
| `[project.dependencies]` in `pyproject.toml` | **Python packages** this project imports | the preflight, before every ordinary command | whether this environment can satisfy the project at all |

`otto env` reads the second: it installs each project from its
`pyproject.toml`, so that is where a Python requirement belongs. A project with
no `pyproject.toml` declares no Python dependencies to otto at all: `otto env`
skips it, and its `libs` reach `sys.path` at startup as usual.

So a missing *project* is a load-order problem and a missing *package* is an
environment problem, and each is reported by the part of otto that owns it.
See {doc}`../cli/env/index`, which also documents what the preflight does not
cover.

## Docker images and compose stacks

The `[docker]` table declares the images `otto docker` builds, the compose
files it knows and the use-cases it deploys, in three arrays:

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

**`[[docker.images]]`**, one entry per image otto builds:

| Key | Type | Default | What it does |
| --- | --- | --- | --- |
| `name` | string | required | The image name, verbatim, with an optional registry and path. It must not carry a tag. Unique among images. |
| `dockerfile` | path | required | The Dockerfile, anchored to the project root, never to `context`. With an archive `context`, a path inside the archive. |
| `context` | path | required | The build context: a directory or a tar archive. |
| `target` | string | none | A multi-stage build target. |
| `build_args` | table | `{}` | Build arguments; a scalar value is turned into a string. `--build-arg` adds to them, and wins for the same key. |
| `context_files` | table | `{}` | Files placed into a directory context when otto stages it: a path in the context mapped to a project file or directory. |

`dockerfile` and `context` are both paths on the machine running otto, with
the same base: `dockerfile = "Dockerfile"` with `context = "docker"` names
`<project root>/Dockerfile`, not `<project root>/docker/Dockerfile`; write
`dockerfile = "docker/Dockerfile"` for the second. A Dockerfile or context
that is not there is refused before anything is built, in one line naming the
image, the key and the path it resolved to. {doc}`../cli/docker/build`
explains the tag a build applies and how an archive is used.

Each `context_files` key is the path inside the context, as the Dockerfile
names it: relative, with forward slashes; `./x` and `x/` both mean `x`. Each
value is anchored to the project root like `dockerfile`. When settings load,
otto refuses an empty or absolute key, a key that climbs out of the context
with `..`, two keys that name the same path, one key under another (`a` and
`a/b`), and `context_files` with an archive `context`. The rules checked
against the disk, and what a build does with the files, are in
{doc}`../cli/docker/build`; {doc}`../cli/docker/deliverable` is a worked
example.

**`[[docker.composes]]`**, one entry per compose file:

| Key | Type | Default | What it does |
| --- | --- | --- | --- |
| `name` | string | the file's stem | The handle use-cases reference. One path segment; unique among composes. |
| `path` | path | required | The compose file. |
| `services` | list of strings | `[]` | The entries of this file's `services:` block that otto registers as container hosts. |
| `users` | table | `{}` | The default access user per service. Keys must name an entry in `services`; values are non-empty strings with no whitespace, passed to docker verbatim (`"1000:1000"`, `"postgres"`, `"postgres:staff"`). |

`services` is authoritative: it is the list otto registers container hosts
from, not a hint. Its length is unrelated to `[[docker.images]]`: one built
image can back several services, and a service may run a published image otto
never builds. See {ref}`container-users` for how commands use `users`.

**`[[docker.use_cases]]`**, the fragments `otto docker` deploys:

| Key | Type | Default | What it does |
| --- | --- | --- | --- |
| `name` | string | required | The use-case. Fragments sharing a name, in one project or several, join one use-case. |
| `composes` | list of strings | required, at least one | Compose handles from `[[docker.composes]]`. An unknown handle is refused. |
| `provides` | string | none | Makes the fragment a candidate provider of this capability. |
| `priority` | integer | `0` | Ranks providers: the higher wins. A non-zero value needs `provides`. |
| `env` | table | `{}` | Environment for the stack. Values may use `${otto:...}` references; a scalar is turned into a string. |
| `pass_env` | list of strings | `[]` | Variables copied from your shell. |

A use-case deploys on one parent host: `--parent`, or the lab's
`docker_priority` ({ref}`Which host <docker-which-host>`).
{doc}`../cli/docker/use-cases` explains how fragments compete, what
`${otto:...}` resolves to and where that syntax is valid, and how the
environment channels merge. {doc}`../cli/docker/index` lists the commands
that read this table.
