(host-preferences)=

# Product host preferences

*Reference.*

Connection settings a project shares across many hosts, written once in
`[host_preferences]` in `.otto/settings.toml` instead of on every host entry.
For one host's own settings, see {doc}`../host-options`.

A project's hosts often share conventions: a non-standard SSH port, a longer
connect timeout, another `nc` binary, a preferred terminal or transfer
backend. Repeating those values on every host entry is tedious and easy to get
wrong. `[host_preferences]` states them once, for every host whose id matches
a pattern.

## An example

```toml
# .otto/settings.toml

# The selector is a Python regex, fullmatched against each host id (".*" = every host).
[host_preferences.".*"]
term = ["telnet"]
transfer = ["nc"]
ssh_options = { connect_timeout = 5.0, keepalive_interval = 30 }
telnet_options = { cols = 200, echo_negotiation_timeout = 1.0 }
nc_options = { exec_name = "ncat", port_strategy = "proc" }
reboot_options = { down_timeout = 30 }

# A narrower selector, later in the file, overlays a group of hosts.
[host_preferences."router.*"]
telnet_options = { port = 9023 }
```

Every host prefers telnet and netcat where its lab menu offers them, and gets
the SSH, telnet, netcat and reboot values above. The hosts whose id starts
with `router` also connect to telnet port `9023`.

A table per option reads better when it holds several keys:

```toml
[host_preferences."test1-bb-.*".ssh_options]
port = 2222
connect_timeout = 10.0
known_hosts = "~/.ssh/lab_known_hosts"
```

## Selectors

Each key of `[host_preferences]` is a **selector**: a Python regular
expression matched with `re.fullmatch` against each host's **id**, such as
`test1` or `router-seed-2` ({ref}`host-identity`). A selector that is not a
valid regular expression fails when the settings are read.

Every part of an id is joined by `-`, so a prefix selector such as `test1-.*`
matches the hosts of element `test1` **and** of any element whose name begins
`test1-`. Anchor on the board (`test1-bb-.*`), or spell the whole id, when the
difference matters.

## What a selector may hold

Two kinds of value are allowed under a selector:

**Selection lists** (`term`, `transfer`, `impairer`)
: An ordered list of preferred backends. otto picks the first entry that is in
  the host's own `valid_terms`, `valid_transfers` or `valid_impairers` menu,
  and skips entries outside it. A list may name a backend a project registers
  later; otto checks names only against each host's menu.

**Option tables** (`ssh_options`, `telnet_options`, `sftp_options`, `scp_options`, `ftp_options`, `nc_options`, `userland_options`, `reboot_options`)
: Values for individual fields of that table ({doc}`../host-options`). A
  numeric field takes a number, never a boolean or a string
  ({ref}`numeric fields take a number <option-number-fields>`).
  `console_options` is not among them: it describes where one host's console
  is, so it is read from the host entry only.

Any other key fails when the settings are read, so a typo is caught at once:

```text
unknown [host_preferences] key 'ssh_option' under selector '.*'. Valid selections: impairer, term, transfer. Valid option tables: ftp_options, nc_options, reboot_options, scp_options, sftp_options, ssh_options, telnet_options, userland_options.
```

`[host_defaults]`, the table that held these values in older versions, was
removed; its option tables move under `[host_preferences."<selector>".<opt>]`.

## Precedence

`[host_preferences]` values win over the host's `lab.json` entry. Its term and
transfer choice in turn yields to `--term` and `--transfer` on the command
line; {ref}`precedence` gives every layer. Projects are applied in `OTTOPATH`
order, the later project winning, and within a project, selectors are applied
in the order they are written, the later selector winning on the same key.

Option tables merge **field by field** at every layer. A host whose `lab.json`
entry sets only `ssh_options.port` still gets `connect_timeout` from the
project's preference, and every other field from the built-in default. The
merge happens once, when the host is built.

(selection-rule)=
**Which term, transfer and impairer a host gets.** The selection is the
first `[host_preferences]` entry that is in the host's list, else the pin the
lab entry writes (`term`, `transfer`, `impairer`), else the first entry of
the list. The list is the entry's `valid_terms`, `valid_transfers` or
`valid_impairers`; with none written, it is the one the host's OS profile or
host class supplies. A profile's or host class's own default applies only
when the entry writes no list: a list you write is honoured as written, and
its first entry is the default. A pin the entry writes must be in the list,
or the lab fails to load.

For example, with `term = ["telnet"]` in `[host_preferences.".*"]`:

| Host entry | Term it gets | Why |
|------------|--------------|-----|
| no `valid_terms`, no `term` | `telnet` | the default Unix menu `["ssh", "telnet"]` holds `telnet` |
| `"valid_terms": ["ssh"]` | `ssh` | `telnet` is not in the menu, so the first entry wins |
| `"valid_terms": ["ssh", "telnet"], "term": "ssh"` | `telnet` | a preference beats the lab's pin |
| any, with `--term ssh` on the command line | `ssh` | the command line beats the preference |
