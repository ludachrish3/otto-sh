# Templated labs: the rules

*Reference.*

The settings of a `backend = "jsonnet"` lab source, what a template reads,
`otto.libsonnet`, imports, the checks otto runs on a rendered document, and
the limits. Building a templated lab step by step is {doc}`templating`.

(the-sources-settings)=

## The source's settings

A `jsonnet` source is a `[[lab.sources]]` entry ({doc}`../host-sources`):

```toml
[[lab.sources]]
backend = "jsonnet"
paths = ["lab_data/layouts/router-lab.jsonnet"]
inventories = ["physical", "virtual"]
scope = { prefixes = ["router-lab."] }
```

| Key | Default | Meaning |
|-----|---------|---------|
| `paths` | required | The entry files to render. Each entry is a directory (its `lab.jsonnet`), a `.jsonnet` file, or a glob, anchored at the project root, as a json source's `paths` are ({ref}`lab-data-across-files`). A source whose paths name no entry file fails, listing the paths it searched. |
| `inventories` | `[]` | The inventories the templates read, by name. They are the only inventories a rendered document may reference. |
| `scope` | none | The lab names the source may declare: `{ names = [...], prefixes = [...] }`, exact names and literal prefixes. At least one of the two lists must be non-empty. See {ref}`Scope <lab-templating-scope>`. |
| `overrides` | `[]` | Element names whose replacement of another source's element with different machines is intended. See {ref}`Generated elements that replace others <lab-templating-overrides>`. |
| `import_paths` | `["lab_data/lib"]` | The directories imports resolve under, in order, anchored at the project root. A directory that does not exist is allowed; nothing resolves there. See {ref}`Imports <lab-templating-imports>`. |

A `jsonnet` source declared in your user settings ({ref}`user-lab-sources`)
anchors `paths` and `import_paths` alike, at otto's home. The default
`import_paths` would land there, in `~/.otto/lab_data/lib`, so a user-level
`jsonnet` source must state `import_paths`, `[]` included, and is refused
without it:

```toml
[[lab.sources]]
name = "router-templates"
backend = "jsonnet"
paths = ["~/src/acme-labs/layouts/router-lab.jsonnet"]
import_paths = ["~/src/acme-labs/lib"]
inventories = ["physical", "virtual"]
scope = { prefixes = ["router-lab."] }
```

A referenced user source renders with the referencing project's inventory
view, so the names in `inventories` must be inventories that project sees:
declare them in `~/.otto/settings.toml` to serve every referencing project,
or in each project's own `[[inventories]]` ({ref}`named-inventories`).

The import protections below apply wherever the paths lie. A shared lab
repository that holds templates and lab files together keeps its lab files
outside every import root, as any source must.

```{note}
`scope` is a table, never a list: an exact name and a prefix are spelled
apart, so `router-lab.east` in `names` is never read as a prefix.
```

Every entry file is evaluated with one top-level argument, `otto`. Each one
renders once per otto operation (one run, one `otto lab list`, one doctor pass),
and listing, loading, host summaries and the doctor share that one rendering.

(what-a-template-reads)=

## What a template reads

The `otto` argument holds three fields:

- `project`: the name of the project that declares the source. An entry
  loaded from Python with `search_paths=[...]` has no declaring project
  ({func}`otto.load_lab <otto.lab.load_lab>` says how it reads one), so
  there `project` is the empty string `""`.
- `inventories`: for each inventory the source declares, the list of its
  records, sorted by key.
- `instances`: for each of those inventories, the instances its records
  declare (`{<instance>: {members, roles}}`), or `null` when its backend has
  no notion of instances ([Declaring instances](../inventory.md#declaring-instances-the-ottoinventoryv2-document)).

A record holds `inventory` (the inventory's name), `key`, and the public
fields its inventory states: `ip`, `interfaces`, `hw_version`, `sw_version`,
`os_name`, `os_version`, `board`, `site`, `rack`, `shelf`, `slot`,
`is_virtual`, `element_id`, `groups` and `labels`
([Record fields](../inventory.md#record-fields)). When the inventory declares
instances, a record also holds `instances`, the instances its key belongs to
and the role it plays in each. **A template never reads a credential**: a
record's `creds` and `extra` are never in it, nor is anything from a creds
store. No environment variable, external variable or native function reaches
a template either.

A field the inventory does not state for a record is **absent**, not `null`.
Read an optional field with a default, `std.get(record, 'rack', null)`.

(otto-libsonnet)=

## otto.libsonnet

`import 'otto.libsonnet'` always resolves to the library otto ships, whatever
the import roots hold. It is plain Jsonnet: a template may read it, wrap it or
ignore it. It provides:

- **Predicates** over a record, each a function returning true or false:
  `inGroup(name)`, `label(name, value)`, `fact(name, value)` and
  `inInventory(name)`, combined with `allOf([...])` and `anyOf([...])`, or
  with any predicate of your own.
- **Instances**, the sets of records that become one lab each:
  `instances(otto, inventory)` reads the instances an inventory declares, and
  `groupBy(records, scope)` derives them by grouping records on fields such as
  `['site', 'rack']`. Records from several inventories may share an instance.
- **`layout(spec)`**, which turns instances into a lab document: one lab per
  instance and one element per role member.
- **`element(name, record, host, labs)`**, one element with a qualified
  inventory reference, for a template that builds its document by hand.
- **`escapeName(s)`**, a membership pattern that matches only the lab `s`.
  A name that holds a NUL character is an error.

The library's comments are its reference. The instance shape:

```{literalinclude} ../../../src/otto/templating/otto.libsonnet
:language: jsonnet
:start-at: "  // Both instance providers return a list of instances of one shape:"
:end-before: "  // instances(otto, inventory):"
:dedent: 2
```

And `layout`'s spec:

```{literalinclude} ../../../src/otto/templating/otto.libsonnet
:language: jsonnet
:start-at: "  // layout(spec): a lab document with one lab per instance, and its elements."
:end-before: "  layout(spec)::"
:dedent: 2
```

(instances-roles-and-counts)=

### Instances, roles and counts

Each role states how many members it needs (`count`). An instance with a role
whose member count differs from `count`, with a `missing` member, or with an
`error` emits no element, and its lab is declared unavailable with the reason
(`tgen: expected 1, found 0 (none)` in the
{ref}`router example <lab-templating-advanced>`). The other instances' labs
load. Records are never paired by the order an inventory lists them: members
are taken in (inventory, key) order.

Lab and element names are yours to build from the instance's `id` and the
role. A name emitted twice fails the render.

(lab-templating-authoring-notes)=

### Authoring notes

- **`fact()` matches stated fields only.** `fact('is_virtual', false)` does
  not match a record that never states `is_virtual`, because an unstated
  field is absent from the record ({ref}`What a template reads <what-a-template-reads>`).
  The same holds for `label()`, which also compares types: `'7'` is not `7`.
- **`error` is a Jsonnet keyword.** Read an instance's error as `i['error']`,
  never `i.error`.
- **`missing` holds qualified keys:** `[{inventory, key}]`, one per member the
  inventory has no record for.
- **An error instance's `id` holds `null`.** A record that lacks a `groupBy`
  scope value gets an instance of its own, whose `id` holds `null` for that
  field and whose `error` says which field is missing. `lab(i)` is called for
  it too, so write `lab(i)` to tolerate `null`: `'router-lab.' + i.id.site`
  spells it `router-lab.null`, and that lab is listed unavailable with the
  error while every other lab loads. A `lab(i)` that does not tolerate it
  fails the whole file, loudly, because Jsonnet cannot catch an error: one
  that returns `i.id.site` itself fails naming the instance, and one that
  calls a std function on the `null`, such as `std.asciiLower(i.id.site)`,
  fails at that call.
- **Composing two layouts needs `+:`.** `o.layout(a) + o.layout(b)` keeps
  only `b`'s `labs`, `elements` and `_otto`, because `+` replaces a field.
  Merge each field instead, `_otto`'s `provenance` included:

  ```jsonnet
  local routers = o.layout(routerSpec);
  local switches = o.layout(switchSpec);
  routers + {
    labs+: switches.labs,
    elements+: switches.elements,
    _otto+: { provenance+: switches._otto.provenance },
  }
  ```

  Each `layout` checks its own names for duplicates; across the two, a lab
  named twice keeps the second entry, and two elements that compose one host
  id fail the source ({ref}`What otto checks <lab-templating-checks>`).
- **Instance order.** `groupBy` orders instances by their scope values, which
  is deterministic and independent of the records' order. Within one field it
  is the order of the values written as JSON, not their plain string order,
  so sites `'a b'`, `'a!'` and `'a'` come in that order. Name your labs from
  the values, never from an instance's position.

(lab-templating-imports)=

## Imports

One import rule serves `import`, `importstr` and `importbin`, in a lab
template and in a `.jsonnet` inventory alike. A project's `.jsonnet` product
and dev-tool lists follow it too, with their own roots in place of a source's
`import_paths`: `.otto/lib/`, then `[declared] import_paths`
({ref}`declared-list-files`).

- `otto.libsonnet` is always served, from otto itself.
- Every other import resolves under the source's `import_paths`, in order. A
  file imported from inside a root may also import relative to its own
  directory. The **entry file's own directory is not a root**, so a file
  beside an entry is importable only when a root holds it.
- Symlinks are collapsed before the check, and an import that resolves
  outside every root is refused. An absolute import path is refused.
- **A protected file is never served, even inside a root:** every settings
  file of the active projects and of `~/.otto/settings.toml`, and every file
  their inventory and credentials tables name. A template cannot read an
  inventory file, a creds store or a settings file. Every otto command builds
  that list from the settings; a library caller's hand-built
  `otto.inventory.InventoryView`, or an `otto.inventory.JsonInventory` built
  with no `env`, has none, and renders no template at all.
- **Lab files are not protected.** The list holds settings, inventory and
  credentials files, not the lab files of your file-backed lab sources, and
  a hand-written lab file may hold a literal password (`otto init
  --inline-hosts` writes one). Keep every lab file outside your import
  roots: an import root must not hold one.
- **No list, no render.** While `~/.otto/settings.toml` cannot be read or is
  invalid, the files it names are unknown, so no template renders: each one
  is refused with a message naming that file, and a hand-written lab file
  still loads. Fix the file and the templates render again.
- `JSONNET_PATH` and every other ambient search path are ignored.

(lab-templating-checks)=

## What otto checks in a rendered document

A rendered document is read by the same reader as a `lab.json`: the same
sections, the same `_`-prefixed comment space, the same host-entry checks.
Errors name the entry file, and a Jsonnet error names the file and line where
evaluation stopped. A generated document is held to three more rules, each
failing the source and naming the entry file:

- **Every inventory reference is qualified**, `{"name": <inventory>, "key":
  <key>}`, and names an inventory the source declares. A bare
  `"inventory": "<key>"` is refused ({doc}`inventory-references`).
- **Every host id is unique within the source**: two entries that compose one
  host id are refused, naming both.
- **In a scoped source**, everything stays inside the scope
  ({ref}`Scope <lab-templating-scope>`).

A document may carry a literal password, as a lab file may, but keep
passwords in the credentials store ({ref}`credentials-layered`) where
an inventory supplies the hosts. `otto lab render` prints each one redacted
({ref}`Passwords print redacted <lab-render-secrets>`).

(lab-templating-scope)=

## Scope: what fails when a template fails

A source without a `scope` might contribute to any lab, so when it fails
(an inventory is down, the template has an error, its `paths` match no entry
file), every lab load fails,
naming the source. A source with a `scope` fails only the labs inside it, and
otto asks it for no lab outside it ({ref}`source-failure-scope`).

When a source failed because an input inventory could not answer, its reason
names that inventory as `[[inventories]]` declares it, ahead of the backend's
own message: `inventory 'physical': netbox inventory http://…: ConnectionError …`.
Dispatch (`Lab '…' is unavailable: …`) and `otto lab list` give the same reason.

otto holds a scoped source to its scope on what it renders:

- every lab the document declares is inside the scope, and
- every element membership pattern names exactly one lab, and that lab is
  inside the scope. `layout` and `element` write such patterns. Shared
  equipment that joins labs by an open pattern, a console server for every
  `router-lab\..*`, belongs in a hand-written source.

A breach fails the source, naming the entry file and what was outside. Its
declared links are not checked against the scope: they reach only labs inside
it because otto never asks the source for another lab
({ref}`lab-links-across-sources`).

**The last labs a scoped source declared.** A template's labs are known only
by rendering it, so a source that fails cannot say which labs it would have
declared. A scoped source therefore records the lab names of its last
complete read, under `lab-names/` in otto's home
([otto cache](../../cli/cache/index.md)). Only a scoped source records them,
and only when they change. They are diagnostic: `otto lab list` shows them,
unavailable with the source's reason, only while the source is failing, and
they never let a lab load. `otto cache clear --all` and `otto cache prune`
remove them; the source writes them again on its next complete read.

(lab-templating-overrides)=

## Generated elements that replace others

Across sources, a later source's element replaces an earlier one's in the same
lab ([Ordering and overrides](../host-sources.md#ordering-and-overrides)).
When the replacing element is one a `jsonnet` source generated, otto first
compares the two elements' machines: the address of each host and the
inventory record it references. The same machines override
as any element does, with the override warning. Different machines are an
error, because a template that reuses an element name by accident would
otherwise replace a lab's real equipment.

An element listed in the source's `overrides` replaces the earlier one
with the override warning even when the machines differ. An entry is read as
the element's name, compared by its slug as elements are. An `overrides` entry
that names no element the source generates is a warning of `otto init`
({ref}`doctor-templated-labs`). A refused replacement and its fix are worked
through in {ref}`lab-templating-replace-on-purpose`.

(lab-templating-completion)=

## Completion

Templated labs and hosts complete on TAB like hand-written ones, a cold cache
included. A TAB renders a source only when its inputs changed: its entry
files, every file under its import roots, `otto.libsonnet`, and each
declared inventory. A warm TAB only checks those files' metadata, as it does for a
`lab.json`. A render that takes too long is given up on, and reported
({ref}`Limits <lab-templating-limits>`).

(lab-templating-limits)=

## Limits

Every evaluation runs under these limits:

| Limit | Value | What it bounds |
|-------|-------|----------------|
| Stack | 500 frames | Deeper recursion fails the render with `max stack frames exceeded`. |
| Output | 25 MiB | A larger rendered document is refused before otto parses or keeps any of it. |
| Error trace | 20 frames | The most stack frames a Jsonnet error message lists. |

What is **not** bounded:

- **Memory and CPU.** Neither binding can bound an evaluation's memory or be
  interrupted, and otto runs no evaluator in a separate process. A template
  that allocates without bound, or loops without recursing, runs until it
  ends.
- **A run's wait.** `--lab` and every other command wait for the template
  to finish, as they wait for a slow hand-written backend: a command has no
  time limit on a render.
- **Completion's wait** is bounded: the completion cache's build gives up on
  a project's enumeration at its deadline, 2 seconds unless
  `OTTO_COMPLETION_HOST_TIMEOUT` says otherwise
  ({doc}`../../extend/lab-source-backends`). The deadline bounds the whole
  enumeration of the project, every source in it together, not each source:
  one slow source can use the budget, and then completion offers none of
  that project's labs or hosts, its healthy sources' included, and reports
  the project as dropped in `otto cache info` ({doc}`../../cli/cache/index`).
  Lab names have a deadline of their own, so a slow host summary never costs
  `--lab` its names; when the names themselves time out, the host summaries
  are given up on with them, so one stalled source costs one deadline. A render that had not started by then never
  starts ({func}`~otto.templating.memo.current_cancellation`), and the
  cancelled read surfaces as the source's timeout, raised from a
  {class}`~otto.templating.errors.RenderCancelled`. An evaluation already
  running cannot be stopped: it keeps running until the process that started it
  exits (the cache's background refresher, or a TAB with the cache off).

**`std.trace` prints to standard error, as Jsonnet writes it**, during TAB
too, where it lands in your terminal. A trace can still print after
completion gave up, because the abandoned evaluation keeps running. otto
cannot capture or silence it: neither binding offers a trace sink per
evaluation (gojsonnet's C library has one per VM, out of Python's reach), and
redirecting standard error would capture unrelated output too. **Never trace
a secret.** A template's inputs hold none, but anything a template traces is
printed as it is.

(lab-templating-performance)=

## Performance notes for authors

A template renders on every operation, and in the completion cache's
background rebuild once its inputs changed, so its cost is felt in every command
and in how soon TAB catches up. Measured with gojsonnet 0.22 on an aarch64
Linux VM:

- **`%` and `std.format` cost about 0.3 ms a call** under gojsonnet, because
  `std.format` is itself written in Jsonnet. Build per-record and per-element
  strings with `+` and `std.toString`, as `otto.libsonnet` does: 2,000 calls
  alone cost about 0.6 s.
- **Object lookups are slower under gojsonnet.** `std.objectHas`, `std.get`
  and `in` each take time proportional to the object's number of fields, and
  `std.setMember` far more. Index a table directly (`table[key]`), building
  one that holds every key you will ask for.
- **The inventory projection costs about 23 µs per record**, about 116 ms at
  5,000 records, before the template itself runs.

With completion's default 2-second deadline, a fleet of a few thousand
records leaves the template most of the budget: `layout` over 500
instances of 4 roles each takes under half a second. A template that formats every element
with `%`, or probes large objects with `std.objectHas`, can spend the rest and
be dropped from completion. Raise `OTTO_COMPLETION_HOST_TIMEOUT` only for a
source that is legitimately slow.

## Known limitations

- **Two elements without machine identity replace each other unchecked.** The
  comparison in {ref}`lab-templating-overrides` reads each host's address and
  inventory record. An element
  whose hosts carry none, such as one that holds only containers, replaces an
  earlier element of the same name that also carries none with the override
  warning alone, even when `overrides` does not list it.
- **Only `otto init` reports an `overrides` entry that matches no element.** A
  load and `otto lab explain` do not ({ref}`doctor-templated-labs`).
- The doctor's own checks never render a template ({doc}`../../cli/init`).
