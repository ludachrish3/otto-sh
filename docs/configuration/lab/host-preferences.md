(host-preferences)=

# Product host preferences

*Reference.*

Shared connection settings for a product's hosts, written once in
`[host_preferences]` instead of on every host entry. For one host's own
settings, see {doc}`../host-options`.

Most products share a common set of connection conventions — a non-standard
SSH port, a longer connect timeout, an alternate `nc` binary, preferred
terminal or transfer backend.  Restating those values on every host entry is
repetitive and error-prone.  Move the shared values into
`[host_preferences]` in `.otto/settings.toml`.

> **Migration note:** `[host_defaults]` was removed; its option tables move
> under `[host_preferences."<selector>".<opt>]`.

The `[host_preferences]` block is a map whose keys are **Python regexes**
matched (`re.fullmatch`) against each host's **id** (e.g. `test1`,
`router-seed-2`).  Every seam of an id is `-`, so a prefix selector such as
`test1-.*` matches the hosts of `test1` **and** of any element whose name
begins `test1-`; anchor on the board (`test1-bb-.*`) or spell the full id when
that matters.  Under each selector, two kinds of values are allowed:

- **Selection lists** (`term`, `transfer`, `impairer`) — an ordered list of
  preferred backends.  Otto picks the first entry that is in the host's
  lab-defined `valid_terms` / `valid_transfers` / `valid_impairers` menu;
  out-of-menu entries are skipped.
- **Option tables** (`ssh_options`, `telnet_options`, `sftp_options`,
  `scp_options`, `ftp_options`, `nc_options`, `userland_options`,
  `reboot_options`) — per-key
  value overrides.  A numeric key takes a number, never a boolean or a
  string (see {ref}`numeric fields take a number <option-number-fields>`).

```toml
# .otto/settings.toml

# Selector = Python regex matched against host id (".*" = all hosts).
# Selections (term/transfer) are ordered preferences gated by each host's
# lab menu; option tables are per-key values that win over lab.json.
[host_preferences.".*"]
term = ["telnet"]
transfer = ["nc"]
ssh_options = { connect_timeout = 5.0, keepalive_interval = 30 }
telnet_options = { cols = 200, echo_negotiation_timeout = 1.0 }
nc_options = { exec_name = "ncat", port_strategy = "proc" }
reboot_options = { down_timeout = 30 }

# Narrower selectors overlay specific host groups.
[host_preferences."router.*"]
telnet_options = { port = 9023 }
```

Valid option-table names are: `ssh_options`, `telnet_options`,
`sftp_options`, `scp_options`, `ftp_options`, `nc_options`,
`userland_options`, `reboot_options`.  Unknown keys raise at startup so typos fail loudly
instead of silently no-opping.

**Precedence.** `[host_preferences]` values win over `lab.json`, and its term
and transfer choice yields to the command line's `--term` / `--transfer`;
{ref}`precedence` gives every layer. Projects are applied in `OTTOPATH` order (later project wins); within a
project, selectors are applied in definition order (later selector wins on the
same key). Every selector of a later project applies after every selector of
an earlier one, so a later project's `".*"` wins over an earlier project's
narrower `"dev.*"`, whether or not the earlier project also wrote `".*"`.
Across projects as within one, a later selection list (`term`, `transfer`,
`impairer`) replaces an earlier one, and option tables merge key by key.
`otto lab explain <host>` names the selector each value came from.

(selection-rule)=
**Which term, transfer and impairer a host gets.** The selection is the
first `[host_preferences]` entry that is in the host's list, else the pin the
lab entry writes (`term`, `transfer`, `impairer`), else the first entry of
the list. The list is the entry's `valid_terms`, `valid_transfers` or
`valid_impairers`; with none written, it is the one the host's os profile or
host class supplies. A profile's or host class's own default applies only
when the entry writes no list: a list you write is honoured as written, and
its first entry is the default. A pin the entry writes must be in the list,
or the lab fails to load.

Merging happens **per key** at every option-table layer.  Setting only
`port` on a host in `lab.json` still inherits `connect_timeout` from the
product preference, and so on down to the dataclass default.

The merge happens once, at host construction time.

For the full `*_options` field reference and per-field semantics, see
{doc}`../host-options`.
