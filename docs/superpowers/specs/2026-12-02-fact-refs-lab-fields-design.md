# Fact references name the lab's own fields (#1529)

Status: design approved by Chris 2026-12-02, revised after the Astra and Fable
reviews. Breaking, for 0.22.0.

## Intent

A use-case fragment's `env` table can carry `${otto:...}` references that otto
replaces with lab data when it plans a deployment. Today the names in a
reference are otto's own: `${otto:host.<id>.addr}` reads the host's `ip`, and
`addr` is the only host field reachable at all. Nothing in a lab file is called
`addr`, so a user who wrote `"ip": "10.0.0.20"` cannot guess the reference, and
cannot reach anything else they wrote (an interface address, a metadata value).

After this change a reference path is the path the user wrote in the lab data:
`${otto:host.edge.ip}`, `${otto:host.edge.interfaces.eth1.ip}`,
`${otto:host.edge.metadata.vlan}`, `${otto:element.rack-b4.metadata.site}`.

## Goals

- A reference to a host or element field is spelled with the lab schema's own
  key names, nested keys joined by dots.
- Every field a lab entry sets is reachable except what otto knows to be a
  secret. `metadata` is reachable, on hosts and on elements: it is the holding
  ground for user data and the most likely thing a template wants.
- Elements are reachable in their own namespace.
- A project's compose adapter reads the same data under the same names.
- A reference that cannot be resolved is refused before anything is staged,
  with a message that names the host or element and the full path.

## Non-goals

- Container hosts (`<host>.<use_case>.<service>`) and the built-in `local`
  host are not in the namespace.
- No `addr` alias, deprecated or otherwise.
- No route from a host to its element inside a path (`host.x.element...`);
  the element namespace is the way to an element.
- No otto syntax inside compose YAML: references stay in settings `env` values
  only, as today.
- No expressions, defaults or filters in a reference.

## Anti-goals

- A value otto knows to be a secret must never be reachable by reference or
  appear in the facts handed to an adapter: a resolved value is written to a
  staged launcher file on the parent and into a container's environment.
- Two spellings for one value (`parent` is the one sanctioned shorthand, for
  the host whose id a settings file cannot know).

## Reference forms

| Reference | Reads |
| --- | --- |
| `${otto:host.<host id>.<path>}` | a field of the lab host with that id |
| `${otto:element.<element id>.<path>}` | a field of that element |
| `${otto:parent.<path>}` | exactly what `host.<parent id>.<path>` reads, for the host the stack deploys on |
| `${otto:use_case}`, `${otto:compose_project}` | unchanged |

- These five forms are the whole grammar. The lookup dispatches on the first
  segment and never walks the facts mapping generically: `${otto:hosts...}`,
  `${otto:files...}` and `${otto:scratch_dir}` are unknown forms.
- **Host id** is the host's lab id, as `otto host` and every other command
  spell it (`edge`, `test1-bb-0`). `id` is itself a field, so
  `${otto:parent.id}` keeps working.
- **Element id** is the element's slug, the token that prefixes its hosts'
  ids. The docs call this "the element's id in host ids" and call the
  author-assigned number "the element's `id` field" (`element.<slug>.id`).
- Stock host ids and element slugs contain no dot, so the id is the one
  segment after `host.` or `element.`; the rest is the field path. A custom
  host class whose ids contain a dot is not addressable by reference.
- `${otto:role...}` keeps its existing refusal.

### Which hosts and elements

- A host is in the namespace when it is a `RemoteHost` (every host a lab entry
  builds, whatever its family, and one constructed in Python and added to the
  lab) and is in the scope of at least one participating project. Nothing
  else is asked of it. The built-in `local` host and container hosts are
  not `RemoteHost`s and are out. The scope rule itself is unchanged.
- The parent is always in, in scope or not. A parent that is not in the lab is
  refused while planning, as today.
- An element is in when at least one of its hosts is.

### Where values come from: the lab entry as written

A reference reads **what the lab data says about the host**, not the loaded
host's effective state and not what otto filled in around the entry.

- The **record** of a host is built where the host is built from a lab entry,
  on every route that does so, and kept on the host as plain data. It holds:
  - `id`, the host's lab id;
  - `ip`, the host's address, whatever supplied it (the entry, or an OS
    profile's default). This is the one field recorded from the loaded host
    and not from the entry: a reference to a host's address must not depend on
    where the address was written. An empty address is not recorded;
  - for each key **present in the host's lab entry** (after an `inventory`
    reference has been resolved into it), that key's validated value. The same
    holds per key at every depth of a schema table (an options table,
    `toolchain`, `snmp`, an interface): with `"snmp": {"oids": [...]}`,
    `snmp.port` is not set.
- The entry's value is the one recorded, as validated before a project's
  `[host_preferences]` are merged over it: an entry's `ssh_options.port` of
  2222 reads 2222 even where a preference makes the host use another.
- Not in the record, because the entry did not say them: `os_type` when the
  entry omits it (the factory always supplies one), an OS profile's defaults,
  the host class's capability lists, a project's `[host_preferences]` option
  values, schema defaults, generated names and resolved selections. The
  per-value attribution `otto lab explain` already uses tells the entry's
  values from the rest.
- Not in the record, because they are not lab data: `_`-prefixed comment keys
  and the `inventory` reference itself.
- Values are the validated ones, so they are normalised where the schema
  normalises: `"eth1": "10.0.0.5"` is read as `interfaces.eth1.ip`,
  `"slot": "03"` as `3`.
- The record is built in this order: take the validated values as Python
  values; remove what is not reachable (below); then convert to plain data (a
  path to its string, an enum to its value, bytes to the string the lab wrote,
  a tuple to a list, a set to a sorted list). A secret is therefore removed,
  never masked.
- A value that cannot be converted to plain data (lab data read from a file
  never holds one; a host or table built in Python can) is left out of the
  record, as if not set.
- A host constructed in Python without a lab entry has the record `id` and
  `ip`.
- An element's fields are the loaded element's data fields, put through the
  same removal and conversion: `name`, `metadata` and `resources` always (an
  empty table and an empty list when the lab data gave none), and `id` only
  when it has one (`0` is one). "A field the entry did not set is missing" is a rule for
  host records; an element keeps no trace of what was written. Its `labs`
  patterns and host list are not exposed.

### Paths

- A path is segments joined by `.`. At a table, a segment selects a key. At a
  list, a segment selects an element by its zero-based number, written in
  plain digits with no sign and no leading zero (`metadata.dns.0`).
- An empty segment (`host.edge..ip`, a trailing dot) is a malformed reference
  (row 1).
- **Keys that contain a dot.** At a table the lookup takes the longest run of
  the remaining segments that, joined with `.`, is a key of that table. So a
  VLAN sub-interface resolves as written: `interfaces.eth0.100.ip` reads the
  `eth0.100` entry. When both an `eth0.100` key and an `eth0` table with a
  `100` key exist, the longer key wins, and the shorter is not tried again if
  the rest of the path then fails.
- A reference must end on a single value: a string, a number or a boolean. It
  is substituted as text: a string as it is (an empty string included), an
  integer in plain decimal, a float in its JSON form, a boolean as `true` or
  `false`. A non-finite float is refused (row 7).
- A substituted value is not scanned again: a metadata string that happens to
  contain `${otto:` is passed through. Malformed references are detected on
  the env value as written, before substitution.

### What is not reachable

Two rules, both applied when a host's record and an element's fields are
built, so neither a reference nor an adapter can see what they remove.

**By type.** Any value otto holds as a secret (the types the existing
`contains_secret_type` helper recognises: `SecretStr`, `SecretBytes`,
`Secret`) is removed, wherever it is, on a host or an element. A list that
directly holds a secret is removed whole, so the positions of the values beside it
never shift. This covers `creds[*].password`, `ssh_options.passphrase`,
secret-typed fields of a project's own host spec, and also a `password` or
`passphrase` key inside `metadata`, which the lab reader already wraps as a
secret. That last case is the one exception to "metadata is reachable".

**By path.** On any host, at this path or below it:

- `creds`
- `snmp.community`
- `power_control`
- `session_setup`
- `<name>_options.extra`, for every options table (`ssh_options`,
  `sftp_options`, `scp_options`, `ftp_options`, `telnet_options`,
  `console_options`, and any added later)
- `sftp_options.env`
- `ftp_options.ssl`

The list is one constant in the code. Everything else is reachable, including
the rest of each options table (`ssh_options.port`).

**The boundary.** otto removes what it knows to be a secret. A secret a user
writes into free text (a command string, a `metadata` key not named `password`
or `passphrase`) is theirs, and is reachable like any other value they wrote.
The docs say so.

**Keeping the list honest.** A unit test walks every registered host spec and
its nested tables and fails when a field is an open table (`dict[str, Any]`,
`Any`) or is flagged by the existing secret-field helpers
(`contains_secret_type`, `sensitive_field_names`) and is not `metadata`, not
`inventory` (never recorded), not under a denied path and not removed by
type.

### Refusals

All are `UseCaseResolutionError`, raised while planning (a `-n` preview
included), before anything is staged. Each names the env key and the whole
reference (the parent-not-in-lab refusal, which no reference causes, names the
parent instead). Checked in this order; the first that applies is reported.

| # | Case | Message says |
| --- | --- | --- |
| 1 | Malformed reference (unterminated, empty path) | unchanged from today |
| 2 | `role...` | unchanged from today |
| 3 | Not one of the five forms (`host` or `element` with no id included) | the five forms |
| 4 | Unknown host or element id | the id and the ids in the namespace (at most 20, then a count of the rest) |
| 5 | Old spelling: the path is exactly `addr` (`host.<id>.addr`, `parent.addr`) | that `addr` is now `ip`, with the corrected reference written out |
| 6 | The path is on or under a denied path | that credentials and secrets cannot be referenced |
| 7 | The path cannot be followed, or its value is null | the host or element, the segment where it stopped, and the keys (or list length) at that point; for a top-level field, that only fields the lab entry sets can be referenced |
| 8 | The path ends on a table or list | that a reference must name a single value, and the keys (or length) beneath it |

A reference with an id and no path (`host.edge`, `parent`) ends on a table and
is row 8. Row 6 concerns hosts; an element has no denied path. Row 5 applies only to the exact path, so `metadata.addr` and
`interfaces.eth0.addr` are ordinary paths. A value removed by type at a path
the deny-list does not name (a `metadata.password`) is simply not there, and
row 7 reports it. Denied keys are never listed among "the keys at that point".

The eager "every unix host in scope has an address" check goes: a host whose
address is empty simply has no `ip` to reference (row 7). Row 1 is checked on the env value as
written, which moves today's scan from after substitution to before it.

## Adapter facts

The `facts` mapping handed to a project's compose adapter carries the same
recorded fields under the same names:

- `facts["hosts"][<host id>]` is that host's recorded fields.
- `facts["elements"][<element id>]` is that element's fields.
- `facts["parent"]` equals `facts["hosts"][<parent id>]`.
- `facts[...]["addr"]` is gone; the key is `ip`.
- `use_case`, `compose_project`, `files` and `scratch_dir` are unchanged.

It is JSON-able plain data: tables, lists, strings, numbers, booleans, and
`None` only where the lab data wrote an explicit null. A field a host's entry
did not set is a missing key. Each adapter receives its own deep copy, so one
adapter cannot change what the next one sees.

## Compatibility

Breaking, marked `!`:

- A settings file using `${otto:host.<id>.addr}` or `${otto:parent.addr}`
  stops resolving. The refusal names the replacement.
- An adapter reading `facts[...]["addr"]` gets a `KeyError`. The release notes
  name the replacement.

Not breaking:

- The resolved value of a migrated reference is identical, and the receipt
  digests resolved values only, so a compose product's stack is not redeployed
  merely because of this release once the settings are migrated.
- Hosts that were not in `facts["hosts"]` before (non-unix hosts, a parent out
  of scope) now are. Nothing that resolved before stops resolving.

## Approaches considered

1. **Pass-through with a deny-list (chosen, Chris's ruling).** Everything a
   lab entry sets is reachable except secrets by type and the named paths.
   Cost: a future open table must be added to the deny-list by whoever adds
   it; the guard test above fails until it is.
2. **Allow-list of data fields.** Safer by default, but every new field needs a
   decision before a user can reference it, and it contradicts "what is written
   in the lab file is what is written in the reference".
3. **Rename `addr` to `ip` only.** Fixes the motivating confusion and nothing
   else: interfaces and metadata stay unreachable.

For where values come from, three sources were weighed: the loaded host's
attributes (runtime objects, and effective values that differ from what was
written), the spec's full dump (schema defaults that differ from the host's
effective values), and the entry as set (chosen): it is the only one whose
answer a user can predict from their own lab data.

## Docs

- `docs/cli/docker/use-cases.md`: the fact table (its one home) becomes the
  five forms, the path rules, what is not reachable and the refusals; the
  adapter example reads `["ip"]`; "the names are otto's own" and "plain unix
  hosts only" go.
- `docs/cli/docker/deliverable.md` and `docs/examples/docker-deliverable/`:
  references become `.ip`; the section that maps `addr` to the lab's `ip` line
  is replaced by "the reference is the path you wrote", with one metadata and
  one interface example; its statements that `${otto:host.edge.ip}` is refused
  and that only unix hosts are reachable go; captured preview output is
  regenerated.
- `docs/configuration/settings.md`: its example reference.
- Release notes for 0.22.0: the migration (`addr` to `ip`, references and
  adapters). `docs/release-notes/0.17.0.md` is history and is not edited.
- `tests/project1/.otto/settings.toml` and every test that spells `addr` or
  pins the old message text.

## Left to the builder

- Where on the host the record lives and what the attribute is called (a
  run-time-only field), and the one function both host-building routes
  (`create_host_from_dict`, and `host_context` with `spec.to_host`) call to
  make it.
- Confirming that fields supplied by an inventory backend are keys of the
  resolved entry the record is built from.
- The exact wording of each refusal, within what the table requires.

## Review focus

- A secret reachable through a path neither rule anticipates: an open table
  added later, a controller key, a secret-typed field on a project's own host
  spec, a `SecretStr` that dumps as a mask instead of being removed.
- A value that is a number, float or boolean in the lab data: its text form.
- An entry field the user did not write (`os_type`, a profile default, a
  `[host_preferences]` option value): refused as not set, with the hint from
  row 7, and the same deployment's facts do not change with the project's
  preferences.
- An embedded host and a slotted host (`test1-bb-0`): reachable.
- `metadata.addr`, an empty-string metadata value, a metadata string
  containing `${otto:`, an interface named `eth0.100`: all resolve.
- `local` and a container host id: unknown ids.
- A compose product whose settings still say `addr`: `is_current` answers
  false with its warning, and the install that follows stops on the row 5
  message, so the user sees the migration hint.
