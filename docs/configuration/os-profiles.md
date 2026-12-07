# OS profiles

*Reference.*

How a host's `os_type` picks its host class and the field defaults that come
with it, and how to name a bundle of defaults of your own. To write a new host
class in Python instead, see {doc}`../extend/custom-host-classes`.

The `os_type` field of a host entry in `lab.json` names an **OS profile**. A
profile names a registered host class, its *base*, and can carry a bundle of
default field values that otto merges beneath the host's own fields. Many
hosts that share a characteristic, such as a particular Zephyr build's
`command_frame`, `filesystem` and `max_filename_len`, can then name that bundle
once instead of repeating it in every entry.

```json
{
    "ip": "192.0.2.5",
    "os_type": "busybox"
}
```

## Built-in profiles

otto ships four profiles. `unix`, `embedded` and `zephyr` are each their host
class's own profile; `busybox` is a bundle of defaults over the `unix` class.

| `os_type` | Host class | Console `login_prompt` / `password_prompt` | What it brings |
| --- | --- | --- | --- |
| `unix` | `UnixHost` | `login: ?$` / `[Pp]assword: ?$` | The default when `os_type` is absent. |
| `busybox` | `UnixHost` | `login: ?$` / `[Pp]assword: ?$` | A BusyBox userland: `has_bash = false`, `command_frame = "ash"`, and `valid_transfers = ["shell", "scp", "sftp", "ftp", "nc"]`, so the `shell` transfer comes first. |
| `embedded` | `EmbeddedHost` | none | An OS-agnostic bare-metal or RTOS host. It fails loudly without a `command_frame`. |
| `zephyr` | `ZephyrHost` | none | A Zephyr host: it supplies the Zephyr command frame and `os_name = "Zephyr"`. |

The prompt patterns are what the `console` term's login matches
({ref}`console-term`): regexes matched against the end of what the line
shows. A host's own `console_options.login_prompt` and `password_prompt` win
over its profile's. The two embedded profiles carry none because an RTOS
shell has no login.

A profile of your own carries no prompts either, unless its code registration
passes them ({doc}`../extend/custom-host-classes`); a data profile cannot. So a
console host that logs in under such a profile needs its prompts in its
`console_options`, or its first connect fails with `no login prompt pattern`.

To see what a profile gave a host, run `otto lab explain`. For a BusyBox host
that writes only its address, credentials and `"os_type": "busybox"`, three
fields come from the profile:

```console
$ otto --lab embedded lab explain bb1
╭─────────────────┬────────────┬─────────╮
│ field           │ layer      │ detail  │
├─────────────────┼────────────┼─────────┤
│ command_frame   │ os profile │ busybox │
│ creds.password  │ lab file   │ root    │
│ has_bash        │ os profile │ busybox │
│ ip              │ lab file   │         │
│ os_type         │ lab file   │         │
│ valid_transfers │ os profile │ busybox │
╰─────────────────┴────────────┴─────────╯
host: bb1
source: acme/json#1
entry: /work/acme/lab_data/lab.json (element 'bb1', hosts[0])
```

An `os_type` that names no profile stops the lab from loading, with the
closest name suggested:

```text
error: Lab file '/work/acme/lab_data/lab.json': element 'dut1' hosts[0] in lab 'acme-bench': Unknown os_type profile 'zephyr37'. Did you mean 'zephyr'? Registered: unix, embedded, zephyr, busybox, zephyr-3.7-fat32. Custom entries can be added via otto.host.os_profile.register_os_profile().
```

## A list you write wins over a profile's default

A profile fills only the fields a host entry leaves out, and that includes its
`term`, `transfer` and `impairer` defaults: a list the host entry writes
replaces the profile's list. Take a BusyBox host, which selects the built-in
profile with `"os_type": "busybox"`:

- If it writes no `valid_transfers`, it transfers with `shell`, the first
  entry of the profile's list.
- If it writes `"valid_transfers": ["scp", "shell"]`, it transfers with `scp`,
  the first entry of its own list.

`otto lab explain` shows the second host's list coming from the lab file:

```console
$ otto --lab embedded lab explain bb2
╭─────────────────┬────────────┬─────────╮
│ field           │ layer      │ detail  │
├─────────────────┼────────────┼─────────┤
│ command_frame   │ os profile │ busybox │
│ creds.password  │ lab file   │ root    │
│ has_bash        │ os profile │ busybox │
│ ip              │ lab file   │         │
│ os_type         │ lab file   │         │
│ valid_transfers │ lab file   │         │
╰─────────────────┴────────────┴─────────╯
```

The full rule, `[host_preferences]` and `--transfer` included, is in
{ref}`the selection rule <selection-rule>`.

So a host you move to the `busybox` profile that keeps its own
`valid_transfers` (the `otto init` example host writes `["scp", "sftp"]`)
does not get `shell`: put `shell` first in that list, or remove the list.

`os_type` is also the value a product's `match` compares
({doc}`declared-products-tools`). A `match = { os_type = "unix" }` no longer
matches a host moved to `busybox`; write
`match = { os_type = ["unix", "busybox"] }`.

## Where a profile comes from

A profile can come from three places. otto looks for the `os_type` name in
each, in this order, and the first that has it supplies the **whole**
profile:

1. **Code**: `register_os_profile()` called from an `init` module listed in
   `settings.toml` ({doc}`../extend/custom-host-classes`).
2. **Data**: an `[os_profiles.<name>]` table in a selected project's
   `.otto/settings.toml` ([Data profiles](#data-profiles)). When two projects
   declare the same name, the later project in `OTTOPATH` wins.
3. **The host class or a built-in**: the profile `register_host_class()` was
   given, or a built-in from the table above.

Fields never merge across these layers. A data table named `unix` replaces
the `unix` class's profile, console prompts included, so a console host
under it needs its prompts in `console_options`. A code profile wins over a
data table of the same name whichever is defined first, and a data table
named after a host class wins over that class's own profile even when the
class is registered after the table is read.

A data table is not a registration: otto reads it for the projects it runs
with, so a data profile whose `base` is a host class an `init` module
registers works.

## Data profiles

Add an `[os_profiles.<name>]` table to `.otto/settings.toml`:

| Key | Type | Default | What it does |
| --- | --- | --- | --- |
| `base` | string | required | The name of a registered host class: `"unix"`, `"embedded"`, `"zephyr"`, or one an `init` module registers. |
| any other key | that field's type | | A default for a field the base's host entry accepts from lab data: any field but `os_type` and `inventory`. |

otto merges the defaults beneath each matching host's own fields exactly as
written: it does not expand or anchor paths in them, so write any path here
absolute. (`~` works only if the field's own consumer expands it; otto does
not do so on the way in.)

For example, a profile for a specific Zephyr 3.7 build with a FAT file system:

```toml
[os_profiles."zephyr-3.7-fat32"]
base = "zephyr"
os_version = "3.7"
filesystem = "fat-ram"
max_filename_len = 32
```

```{important}
Quote a profile name that holds a dot. TOML reads a bare dot in a table
header as nesting, so an unquoted `zephyr-3.7-fat32` declares a profile named
`zephyr-3` holding a table `7-fat32`, and the settings file is refused with
`os_profiles.zephyr-3.base: Field required`.
```

With this profile in place, a host entry only needs to name it:

```json
{
    "name": "zephyr37_fat",
    "labs": ["embedded"],
    "hosts": [
        {
            "ip": "192.0.2.1",
            "os_type": "zephyr-3.7-fat32",
            "hop": "test4"
        }
    ]
}
```

and `otto lab explain` shows each default arriving from the profile:

```console
$ otto --lab embedded lab explain zephyr37-fat
╭──────────────────┬────────────┬──────────────────╮
│ field            │ layer      │ detail           │
├──────────────────┼────────────┼──────────────────┤
│ filesystem       │ os profile │ zephyr-3.7-fat32 │
│ hop              │ lab file   │                  │
│ ip               │ lab file   │                  │
│ max_filename_len │ os profile │ zephyr-3.7-fat32 │
│ os_type          │ lab file   │                  │
│ os_version       │ os profile │ zephyr-3.7-fat32 │
╰──────────────────┴────────────┴──────────────────╯
host: zephyr37-fat
source: acme/json#1
entry: /work/acme/lab_data/lab.json (element 'zephyr37_fat', hosts[0])
```

A profile can bundle any host field, not only embedded ones. This one gives
slow Unix hosts a longer shell readiness timeout and limits them to SSH:

```toml
[os_profiles.slow-unix]
base = "unix"
init_timeout = 30.0
valid_terms = ["ssh"]
```

A host's `init_timeout` from its profile counts as the host's own value, so it
wins over the `OTTO_INIT_TIMEOUT` environment variable ({doc}`precedence`).

### When a data profile is checked

Settings parsing checks a table's shape: a `base` string and default values.
What the table means is checked after every project's `init` modules have
run, so `base` may name a host class one of them registers. An unknown `base`
or an unknown default field name is that project's load error, named the way a
malformed settings file is:

```text
warning: project root /work/acme: failed to load .otto/settings.toml: ValueError("[os_profiles.bad-unix] in project 'acme': unknown default field(s) for base 'unix': ['max_filenme_len']")
```

otto treats it as it treats a project whose `init` module failed to import.
The project's `init` modules have already run, so the project keeps its place
in the dependency order, its dependents still load, and the other projects
keep working. A run the broken project takes part in fails loudly, and one it
does not take part in reports the error as a warning, so a typo never silently
does nothing. A project the dependency check skips never ran its `init`
modules, so only its tables' shape is checked.

`otto init`'s doctor reports the same problems. It does not run `init`
modules, so it also reports a table whose `base` is a host class only an
`init` module registers.

Registering a *code* profile, a new host class or a subclass of one otto
ships, is a Python author's job; see {doc}`../extend/custom-host-classes`.
