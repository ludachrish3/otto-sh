# Host sources

*Reference.*

The `[[lab.sources]]` entries that say where a project's lab data comes from,
and how otto combines several sources. For the contents of a lab file itself,
see {doc}`lab-config`.

Otto builds its lab — the set of hosts a command can touch — from an ordered
list of **host sources**. Each project lists its sources as `[[lab.sources]]`
entries in `.otto/settings.toml`: the built-in `json` backend reading
`lab.json` files, a CMDB or inventory API you plug in by implementing one
small interface, or several of them at once. Otto reads every listed source
and combines them, later sources overriding earlier ones one **element** (or
one `labs` table entry) at a time.

```{note}
Choosing a host source is a one-time, team-level decision — part of setting otto
up for your team. See {ref}`team-setup-checklist`.
```

Otto is strictly a consumer of host data. It reads hosts; it never writes back
to your source of record.

## Declaring sources

The everyday setup keeps the lab files in a **lab repository** of their own,
which each user clones once and declares once, in their user-level settings
(`~/.otto/settings.toml`):

```toml
[[lab.sources]]
name = "site-labs"
backend = "json"
paths = ["~/src/acme-labs/labs"]
```

The example assumes the clone's `labs` directory holds a `lab.json`: a
directory entry reads the `lab.json` inside it ({ref}`lab-data-across-files`).

Each project that uses those labs **references** the source by its name:

```toml
name = "my_project"
version = "1.0.0"

[[lab.sources]]
key = "site-labs"
```

The name is the only thing the project and the user agree on: where the clone
lives is each user's business, so one lab repository serves every project and
nobody's path is committed.

(choosing-where-a-lab-source-lives)=

### Choosing where a source lives

Declare a source in your **user settings** and reference it from the project,
unless its lab data is tied to this project and the product under test: lab
files that change with the product's code, that a test in the repository
needs at the same commit, or that describe machines the project itself
deploys. Only such data is declared **in the project**, with its files
committed beside the code ({ref}`project-declared-lab-sources`). One project
may do both, in either order; the order of its entries is the override order
([Ordering and overrides](#ordering-and-overrides)).

(user-lab-sources)=

### User lab sources and references

A user file entry takes the keys a project's entry takes (below), with `name`
**required**: a lowercase letter, then lowercase letters, digits, `_` or `-`,
unique in the file. Its `backend` may be any registered backend, a custom one
included. A relative path in its options anchors to otto's home (`~/.otto`),
as every path in the user file does; `~` expands, so `~/src/...` is the usual
spelling.

A project entry with **no `backend`** and a `key` is a reference. It holds
`key` and nothing else, a project references a name at most once, and a source
the project declares itself may not take a name it also references. An entry
that has a `backend` is never a reference: there `key` is the backend's own
option.

A referenced source behaves as if its entry were written in the project's file
at the reference's position: it keeps that project's place in the override
order, its inventory view, its data profiles and its project scope. Its label
is `<project-name>/<name>` (`my_project/site-labs` above), and `otto init`'s
doctor ({ref}`init-lab-doctor`) and `otto cache info` mark it as a user source. An error in the user
entry's options names the user file; an error in the reference names the
project file.

Otto reads the user file's `[lab]` table only when an active project
references one of its sources, and prepares only the sources referenced. An
entry no project references is never read, so a mistake in it cannot turn the
cache off or fail a project that references nothing.

A reference otto cannot resolve is refused when otto prepares the project's
sources, with one of these reasons:

- **Not declared:** the user file has no source of that name. The error names
  the project's source, your user file's real path, and prints the entry to
  add, with `<path to your clone>` left for you to fill in.
- **Matches no file:** a referenced `json` source whose `paths` match no file
  at all. A project-declared `json` source skips a missing entry
  ({ref}`lab-data-across-files`); a user source that reads nothing is a
  wrong path or branch, so the error lists the paths it resolved.
- **Malformed:** a reference with a key beside `key`, a name referenced twice,
  a name both declared and referenced, or a reference or nameless entry in the
  user file. Each names the key and the file.

A refused reference fails the way a source whose options do not parse fails:
`otto --help`, TAB and lab-free commands still work, `otto --list-labs` shows
the error on that project's panel, and every lab load that selects the project
fails. It never allows a partial lab load.

A lab repository shared by several projects is read through each referencing
project's inventory view ({doc}`lab/inventory-references`). A bare inventory
reference in a shared lab file means each project's `default` inventory, and a
project that refuses bare references drops those hosts. Use qualified
references in a shared repository when its projects bind different
inventories.

A `jsonnet` user source must state `import_paths` (`[]` is allowed):
{ref}`the-sources-settings` says why.

(project-declared-lab-sources)=

### A source declared in the project

An entry with a `backend` declares a source in the project itself. Here it is
the built-in `json` backend reading the lab files committed beside the code,
which is what `otto init` scaffolds by default:

```toml
name = "my_project"
version = "1.0.0"

[[lab.sources]]
backend = "json"
paths = ["lab_data"]
```

Every entry, in a project or in the user file, takes two otto-owned keys:

`backend`
: **Required** (a project's reference has none). The name of a registered
  backend. `"json"` and `"jsonnet"` ship with otto; any other name must be
  registered by an `init` module — see [Custom backends
  as sources](#custom-backends-as-sources).

`name`
: Optional label for a project's source (required in the user file). The
  label otto prints in warnings and errors is always `<project-name>/<name>`,
  project-qualified so two projects may each call a source `"global"`. Omit it
  and the label defaults to `<backend>#<ordinal>` (1-based position in *that
  project's* list), e.g. `my_project/json#1`. Two entries in one project may
  not share an explicit `name`.

Every remaining key belongs to the backend the entry selected. Settings
parse checks only `backend` and `name`; the backend's own keys are parsed when
otto prepares the source, after every project's `init` modules have run, so a
backend registered by any project can serve an entry in any project. A json source's
`paths` (missing, empty, or `""`) fails there, naming the settings file.

A project with no `[lab]` table declares no sources — normal for a project that
ships only libs and tests. The table itself may hold nothing but `sources`.

(sources-are-not-inventories)=

Sources are not the host **inventory**, and the two never overlap. A source
says which hosts a lab has and what otto does with them: sources compose
*records*, several of them contribute elements, and a later one replaces an
earlier one wholesale, one element (or one `labs` table entry) at a time. An
inventory says what is true of each machine (its address, interfaces and
credentials), keyed by an inventory key: it supplies *fields* **within** a
record, the machine facts of a host entry that references it. A process holds
one inventory of each name, so no precedence question arises between
inventories at all. A lab file can come from any source and still reference an
inventory; see {doc}`inventory`. The two stay apart when templates are
involved: a `jsonnet` source *reads* the inventories it declares to decide
which labs and elements exist, and its hosts still *reference* those
inventories for their facts ({doc}`lab/templating`), while a `.jsonnet`
inventory file is an inventory, rendered into records
([A Jsonnet inventory file](inventory.md#a-jsonnet-inventory-file)).

The built-in `jsonnet` backend renders lab documents from Jsonnet templates
over the inventories' records. Its keys (`paths`, `inventories`, `scope`,
`overrides`, `import_paths`) are on {doc}`lab/templating-reference`, under
{ref}`The source's settings <the-sources-settings>`.

(lab-data-across-files)=

### json sources: splitting lab data across files and directories

A json source is not limited to one `lab.json` per directory. `paths` is
required and non-empty, and each entry is one of three forms:

- a **directory**, searched for a `lab.json` inside it;
- a path ending in **`.json`**, read directly as a lab file; or
- a **glob** — any entry containing `*`, `?` or `[` — expanded relative to its
  non-glob prefix, contributing every `.json` file it matches in sorted order.
  `**` matches directories at any depth, so a glob can recurse.

The files from all of a source's entries are combined into that one source
({ref}`one-source-several-files`).

Entries resolve like every other settings path: `~` expands, a relative path
anchors to the **project root** (otto's home for a user source; never the
directory you ran `otto` from), and an absolute path is used as written — so a file shared outside the project root is simply
an absolute entry:

```toml
[[lab.sources]]
backend = "json"
paths = ["lab_data", "/srv/lab/global-hosts.json"]
```

In a project-declared source, an entry that resolves to no existing file is
skipped rather than failing — an absent `lab.json`, or a glob that matches
nothing — so an optional-by-design location costs nothing. A user source
whose entries match no file at all is refused ({ref}`user-lab-sources`). `paths` is the *only* key the json backend accepts;
anything else is a typo and fails loud at startup.

#### Several files in one directory

A glob picks up every matching file. This source reads one file that declares
the labs and every file in `elements/`, one per site or per element:

```toml
[[lab.sources]]
backend = "json"
paths = ["lab_data/labs.json", "lab_data/elements/*.json"]
```

```text
lab_data/
├── labs.json          # the labs table: every lab, its resources, its metadata
└── elements/
    ├── rack-b4.json   # elements only
    └── bench1.json    # elements only
```

A plain **directory** entry only ever contributes that directory's own
`lab.json` — never a glob — so `lab_data/inventory.json` and
`lab_data/creds.json` ({doc}`inventory`) sitting beside it are safe by
default. A glob you write yourself for a split layout is not: `lab_data/*.json`
and `lab_data/**/*.json` would both parse those two files as lab files too, so
keep any such glob narrower than that, as `lab_data/elements/*.json` is.

#### A directory hierarchy

Put `**` in the glob to read a tree of lab files, however deeply it nests:

```toml
[[lab.sources]]
backend = "json"
paths = ["lab_data/labs.json", "lab_data/sites/**/*.json"]
```

```text
lab_data/
├── labs.json
└── sites/
    ├── east/
    │   └── rack-b4.json
    └── west/
        ├── bench1.json
        └── bench2.json
```

(one-source-several-files)=

#### How the files combine

Every file a source's `paths` name is a complete lab document that may carry
**any subset** of the three `lab.json` sections, and a source composes all of
its files by **union**: the `labs` tables merge, the `elements` arrays
concatenate, and so do the `links`. An element in one file joins a lab declared
in another, so the declarations can live apart from the equipment.

Within **one** source a duplicate is a typo, never an override: the same lab
declared by two of the source's files, or an element name repeated (compared
by slug, see {ref}`host-identity`) across two of them, fails the load naming
both files. Overriding is
the opt-in of a *second* `[[lab.sources]]` entry — see [Ordering and
overrides](#ordering-and-overrides) below.

The `lab.json` schema itself — the `labs` table, the element entry, every host
field, and the link entry — lives in {doc}`lab-config`.

```{tip}
Running `otto init` (or `otto init --lab`) scaffolds a `lab.json` with one
declared lab and one example element, plus a `lab_data/README.md` walking
through the three sections — a faster way to see a valid file than building
one from scratch. See {doc}`../setup/index`.
```

### Annotating entries with `_`-prefixed keys

`lab.json` is plain JSON, which has no comment syntax. Any key beginning with
`_` (e.g. `_comment`) is stripped before validation, so it leaves a note inline
without failing the load. It works at **every** level of the file — the
document, the `labs` table, a `labs` entry, an element, a host entry, a link —
so a note can sit next to whatever it explains:

```json
{
    "$schema": "../.otto/schemas/lab.schema.json",
    "_comment": "Bench 1's own equipment; racked devices live in the global source.",
    "labs": {
        "example_lab": { "resources": ["example-device"] }
    },
    "elements": [
        {
            "_comment": "Replace before connecting to a real device.",
            "name": "example-device",
            "labs": ["example_lab"],
            "hosts": [
                {
                    "ip": "192.0.2.1",
                    "os_type": "unix",
                    "valid_terms": ["ssh"],
                    "creds": [{ "login": "admin", "password": "CHANGE_ME" }]
                }
            ]
        }
    ],
    "links": []
}
```

A top-level `$schema` is comment space too — that is the key wiring the file
to the generated schema in your editor (see {doc}`../cli/schema/editors`).
The `_` idiom is scoped to `lab.json`; it is not a general convention
elsewhere in otto's JSON/TOML configuration.

## Combining sources

Sources are consulted **in declaration order**, and every declared source is
live — otto never drops one because another already answered.

### Ordering and overrides

The unit of override is the **element**, keyed by its name's slug — not the
host. When two sources carry the same element in the same lab, the **later**
source's element replaces the earlier one *wholesale* — its hosts, its
`metadata`, and the membership it states — and otto logs a warning naming both
labels:

```text
element 'alt1' in lab 'site': my_project/virtual overrides my_project/global
```

The warning appears in ordinary command output every time an override takes
effect. An override may repoint a host at a different `ip` — pointing the lab
at a re-imaged VM, say.

Because replacement is wholesale, overriding one board of a four-board chassis
means restating the whole element; a hybrid element — this source's hosts with
that source's metadata — never results.

Element-level `resources` replace with the element: a later source that
restates an element without `resources` removes that element's lock (the
override warning already names both sources).

Replacement happens per lab load, so it covers exactly the labs *both*
elements match. An override that **drops** a membership pattern therefore does
not take the element out of a lab the earlier source's element still matches —
that lab keeps loading the earlier element; to remove an element from a lab,
change it at the source that declares it.

A `labs` table entry overrides the same way. A later source that *declares*
the lab replaces the earlier declaration's `resources` and `metadata` together
— never half of one — with its own warning:

```text
labs entry 'site': my_project/virtual overrides my_project/global
```

A source that holds elements for a lab but declares no `labs` entry for it
contributes members only, and leaves the earlier declaration standing.

Declared links are not part of an element: every source's links resolve over
the merged lab, so a link may name a host another source declares, and a link
id two sources declare keeps the later source's link
({ref}`lab-links-across-sources`).

Inside a *single* source a duplicate is still an error, not an override: there
it is a typo (see {ref}`one-source-several-files` above). Splitting the
records across two `[[lab.sources]]` entries is the opt-in to override
semantics.

Overriding is per-lab and has nothing to do with combining labs: `--lab a+b`
still merges two *different* labs by otto's cross-lab rules (see
{doc}`lab-config`), after each lab has been assembled from the sources.

### Layering a project over a global source

A common layout keeps physical devices in a global source — a database or a
globally shared file — and the VMs and QEMU guests a project deploys, re-images
and reconfigures in the project's own source. Declare the global source first and
the project-owned one after it:

```toml
[[lab.sources]]
name = "global"              # optional label, used in warnings and errors
backend = "cmdb"             # any name registered via register_lab_repository
server = "cmdb.example.com"  # remaining keys = options that backend's config model parses

[[lab.sources]]
name = "virtual"
backend = "json"
paths = ["lab"]              # json-specific; directories, .json files, or globs
```

The same layering is how you **try a data change before it lands in the global
database**: paste the element into the project's json source with your edit
applied, run against it, and the override warning tells you — and anyone
reading the log afterwards — that a local element beat the global one. Because
the override is whole-element, paste the *whole* element — its `labs`
patterns and every one of its host entries: what you leave out is dropped, not
inherited from the source below.

### Multiple projects

With several projects on `OTTOPATH`, the process-wide list is every project's
list concatenated in `OTTOPATH` order, and all of it is live. A later
project's source overrides an earlier project's on a colliding element, with the same
warning, its labels project-qualified.

Two projects that reference the same user source each get their own copy of
it, read through that project's inventory view and kept at that project's
place in the order. Where both copies contribute the same thing (an element
with the same machines, or the same `labs` declaration) the later replaces the earlier
without a warning; a real difference between the two projects' views still
warns.

If *no* project declares a source, otto still starts and lab-free commands still
work; the failure arrives where a lab is actually demanded (when no project was
found at all, the failure says that instead — see the troubleshooting list
below):

```text
LabNotFoundError: Lab 'site' cannot be loaded: no project declares a [[lab.sources]] entry in .otto/settings.toml
```

(source-failure-scope)=

### When a source is down, and unavailable labs

Before it loads a lab, otto asks every source which labs it declares and
whether each one can be loaded now. What a failing source costs depends on
whether it declares a **scope**: the lab names it can contribute to at all,
as exact names and literal prefixes. The built-in `json` backend declares no
scope. A `jsonnet` source declares one with its `scope` key
({ref}`Scope <lab-templating-scope>`). A custom backend declares
one through `lab_scope()` ({doc}`../extend/lab-source-backends`).

- **A source without a scope fails every lab.** It could contribute an
  element to any lab, so no lab is complete without it. Its error propagates
  from every lab load, naming the source, as it always has.
- **A source with a scope fails only the labs inside it.** A lab outside the
  scope loads from the other sources, and the failed source is not asked for
  it at all. That holds for a healthy scoped source too: otto never loads a
  lab from a source whose scope excludes it, so its elements reach only the
  labs inside its scope, whatever their membership patterns match. A lab
  inside the scope fails, whether or not any source declares it, because the
  failed source might have contributed an element to it. A name inside the
  scope that nobody declares is therefore *unavailable*, not unknown. When
  the failed source can still list its lab names, `--list-labs` shows each of
  them, unavailable with the source's reason. Another source declaring the
  lab available does not clear the failure, in either source order:

  ```text
  LabUnavailableError: Lab 'bench' is unavailable: source my_project/cmdb failed: connection refused
  ```

  A scoped source that reports a lab outside its own scope is a broken
  backend, and every lab load fails naming it.

A `labs` entry can also mark a lab unavailable on purpose with
`"unavailable": "<reason>"` ({doc}`lab/files-and-membership`). Across sources
it follows the override rule of the entry it sits on: the **last** source that
declares the lab decides, wholesale. A later declaration without
`unavailable` makes the lab available again, and a later declaration with it
takes the lab out of service. The error names the reason and the declaration:

```text
LabUnavailableError: Lab 'bench' is unavailable: rack B is being recabled (/proj/lab/lab.json: lab 'bench')
```

The two causes read differently on purpose. A declared outage is a decision
someone wrote down: the error quotes their reason and where they wrote it. A
source failure is an accident: the error names the source that failed and its
own error text. That includes a scoped source that answered which labs it
declares but then failed while loading one of them; that load fails the same
way, naming the source. A source without a scope that fails while loading
propagates its own error, as before.

{class}`~otto.labs.LabUnavailableError` is a
[`LabRepositoryError`](../api/labs.rst) but not a
{class}`~otto.labs.LabNotFoundError`: the lab exists, it is out of reach.

## Credentials and login proxies

A host's `creds` field is an **ordered list** of cred entries, each with a
required `login` and four optional fields:

| Field | Type | Description |
|-------|------|--------------|
| `login` | string | The account name (required). |
| `password` | string or `null` | Password, or omit/`null` for key/agent auth on SSH (an empty line on telnet). |
| `proxy` | string | Name of a registered login proxy (see {doc}`../extend/extending-backends`) that drives the steps to *become* this login, after authenticating as `via`. Omit for a directly-loginable account — a proxy-less entry still uses the built-in `"su"` proxy when `switch_user`/`as_user` switches to it. |
| `via` | string | The `login` of another entry in this same list to authenticate as first. Only valid alongside `proxy`. Omit to default to the first proxy-less (directly-loginable) entry. |
| `params` | object | Free-form data handed to the proxy callable (e.g. a container name, a service name). Otto interprets only two keys: `login_shell` (default `true`) in the built-in `"su"` proxy, and `expect_prompt` for any proxy that declares a prompt — see below. |
| `protocols` | list of strings | The protocols this entry is **for** — names of self-authenticating backends: `console`, `ftp`, `ssh`, `telnet` (a custom backend that declares `authenticates` joins the list). Omit for an entry that applies to every protocol. See {ref}`cred-protocols`. |

On a host that references the inventory, this list is optional and is the
**highest** of three creds layers — it overrides the inventory record's and
the creds store's entries for the identities (login plus `protocols` scope)
it names, field by field, and its order is the login order. A login-only
entry is a placeholder whose fields
come from below. See {ref}`credentials-layered`.

The built-in `"su"` proxy switches with `su - <login>`, a **login shell**: the
target's environment is set up from its own profile and the shell starts in
the target's home directory, rather than inheriting the caller's `PATH`,
`HOME`, `USER` and cwd. That is what a service account almost always wants.
A cred that needs the old inheriting form asks for it explicitly:

```json
{"login": "mysql", "proxy": "su", "via": "admin",
 "params": {"login_shell": false}}
```

Note that `params` (like `via`) is only valid alongside `proxy`, so opting out
means naming `"proxy": "su"` even though it is the default.

The other key, `expect_prompt`, applies to any proxy that declares a password
prompt, the built-in `"su"` included. Otto does not wait to discover whether a
switch will ask for a password: it predicts it from **who is asking**. A hop
reached from `root` is taken as unchallenged and every other hop as
challenged, and otto watches for the prompt only on hops it predicts will be
challenged. `expect_prompt` overrides that prediction for one cred, either way.

Set it to `true` on a host whose PAM stack drops `pam_rootok` and challenges
even root. Without it the switch fails with an identity error: the shell
still answers as the calling account.

```json
{"login": "mysql", "proxy": "su", "via": "root",
 "params": {"expect_prompt": true}}
```

Set it to `false` for a switch that is never challenged even though the
caller is not root (a `pam_wheel` trust, for example). Without it that hop
waits out the full prompt watch, about five seconds, every time:

```json
{"login": "mysql", "proxy": "su", "via": "admin",
 "params": {"expect_prompt": false}}
```

**The first entry is the default login** — the login otto authenticates as,
unless a protocol has its own scoped cred (see below):

```json
"creds": [
    {"login": "admin", "password": "hunter2"},
    {"login": "mysql", "proxy": "mysql-su", "via": "admin",
     "params": {"service": "mysqld"}}
]
```

Here otto logs in as `admin` by default. Calling `switch_user(user="mysql")` at
runtime authenticates as `admin` first, then runs the `mysql-su` proxy to
become `mysql`. A different default is a different first entry: to make
`mysql` the session identity, move that entry to the front of the list. There
is no separate field for it — a lab file that still sets `user` fails to load
with a message saying so.

(cred-protocols)=

### Scoping a cred to a protocol

Some devices keep separate account tables per service — a small handmade FTP
daemon whose logins the unix side has never heard of. Name the protocols such a
cred is for, and list it ahead of the general entries:

```json
"creds": [
    {"login": "ftpuser", "password": "s3cret", "protocols": ["ftp"]},
    {"login": "admin", "password": "hunter2"}
]
```

Each protocol that logs in on its own (`ssh`, `telnet`, `ftp`) picks its login
by one rule: **the first entry in `creds` that applies to it** — an unscoped
entry applies to every protocol, a scoped one only to the protocols it names.
Here ssh and telnet log in as `admin` and ftp as `ftpuser`. A term's login is
the session identity, so ssh and telnet each take their own first applicable
entry the same way ftp does. Transfers that ride a term session — `scp`,
`sftp`, `shell`, `nc` — inherit that session's identity, so they cannot be
named as a scope.

Unscoped creds stay usable over every protocol; a scoped cred only changes the
default. The same login may appear twice with different scopes — `admin` with
the unix password, and `admin` scoped to `ftp` with the FTP one — because an
entry's identity is its login **plus** its scope; the duplicate rule and the
layered merge ({ref}`credentials-layered`) both key on that pair. A scoped
entry may carry `proxy`/`via`/`params` like any other; `via` resolves to the
entry with that login in the same scope, else the unscoped one.

Because order decides, a cred scoped to one protocol and placed after an
unscoped entry is never anyone's default — the unscoped entry is still first.
Once one entry in a list is scoped, scope the rest too, so every protocol's
default is stated rather than left to depend on position:

```json
"creds": [
  {"login": "ftpuser", "password": "…", "protocols": ["ftp"]},
  {"login": "admin",   "password": "…", "protocols": ["ssh", "telnet"]}
]
```

This is guidance, not a load rule — a mixed list of scoped and unscoped
entries stays legal.

Validated at load, alongside the usual schema checks: every entry's identity
(login plus `protocols` scope) is unique; `via`/`params` are only allowed
alongside `proxy`; `via` must name another entry in the same list, never
itself; a chain of `via` links must terminate at a proxy-less entry (a cycle
is rejected at load, not discovered mid-connection); `proxy` names are
checked against the live login-proxy registry the same way `term`/`transfer`
selectors are checked against theirs — an unregistered name fails loud,
listing what's registered, instead of failing later mid-connection; when
there are any entries, at least one applies to the host's term, so the term
never connects as nobody — for the term the file declares. A `--term`
override onto a term nothing applies to authenticates with an empty login,
as a host with no `creds` does
([the `creds` field](lab/host-fields.md#common-optional) says what follows): over
ssh the far end refuses it, and the error names the address, not the otto
host. And a `user` key is refused with a message pointing here — the field
is gone, order `creds` instead.

### Ownership when a login is proxied

Every *command* surface (`run`, `exec`, named sessions) executes as the
proxied user once a session has switched to it — but file **transfer** is not
uniform, because not every transfer protocol rides a shell:

- `nc` transfers ride pooled, already-proxied shell sessions, so a file it
  puts lands owned by the **target** (proxied) user.
- `scp` / `sftp` / `ftp` authenticate at the transport layer directly as the
  resolved *direct* (`via`) cred — they cannot replay proxy steps, since they
  are not interactive shells — so a file they put lands owned by the **via**
  user, not the proxied target. Whose pick that is depends on the transfer:
  `scp` and `sftp` ride the **ssh** pick even under a telnet term (they are
  ssh transports), while `ftp` uses the **ftp** pick, which is the one a
  scoped cred changes ({ref}`cred-protocols`).

Pick `nc` (`"transfer": "nc"`, or include it in `valid_transfers`) when a
proxied host's file ownership needs to match the target account rather than
the account otto authenticated as.

### Breaking change: `creds` was a dict, now a list

`creds` used to be a flat `{"login": "password"}` mapping; it is now the
ordered list described above. A `lab.json` still written in the old dict shape
is rejected loudly at load:

```text
ValueError: creds is now a list of cred objects: [{"login": "user", "password": "pw"}, ...]
(was: {user: password}). See the host sources guide.
```

Update every entry to `[{"login": ..., "password": ...}, ...]`. The first
entry keeps the old "first dict entry is the default login" behavior — now
explicit and ordered, rather than relying on dict insertion order.

## Custom backends as sources

Any **registered** backend can be named by a source entry. Register yours from
an `init` module (one of the modules listed in `init = [...]`) with the model
that parses its options and the factory that builds it, then select it. The
`LabRepository` protocol the backend must satisfy, and the registration
contract, are in {doc}`../extend/lab-source-backends`; its
{ref}`CMDB example <lab-source-config-model>` registers a `cmdb` backend with
the config model `CmdbConfig` and the factory `cmdb_source`, which this entry
selects:

```toml
[[lab.sources]]
name = "global"
backend = "cmdb"
url = "https://cmdb.example.com"
```

Otto parses every key other than `backend` and `name` with `CmdbConfig`, so an
unknown key or a bad value fails naming the field and the settings file, then
hands the parsed configuration to `cmdb_source`. The model's validator anchors
a relative path in your options at the declaring project's root, and the
factory's `c.env.profiles` holds the selected projects' `[os_profiles]` tables,
which a backend passes as `profiles=` to the host helpers it calls. Two entries
may name the same backend with different options (two databases, two files) —
each is prepared and built separately. Naming an unregistered backend raises
{class}`~otto.labs.LabSourceConstructionError` (a
[`LabRepositoryError`](../api/labs.rst)), listing the registered names.

```{note}
Otto prepares sources only after every project's `init` modules have run, so the
name is registered by the time a source is prepared, whichever project
registers it. Loading a lab from inside an `init` module is refused.
```

```{important}
**Pin a custom source's Unix hosts (BusyBox included) in the host records the
source emits:** paste what `otto --lab <lab> host <id> probe` prints there.
Unpinned, each otto command that needs a host's userland probes it again;
{doc}`lab/probing-hosts` shows what the pin looks like and where it goes.
```

See {doc}`Extension points <../architecture/subsystems/extension-points>` for the
registry machinery behind this and every other seam otto can be extended at.

## Troubleshooting

`"... lookup failed: Unknown lab repository backend '...'"`
: A `[[lab.sources]]` entry's `backend` names a backend that was never
  registered — raised per entry, as otto prepares that source. Check the
  name against the registered list the message prints, and confirm the `init`
  module that calls `register_lab_repository(...)` is listed in `init = [...]`.

`"element 'X' in lab 'Y': A overrides B"` / `"labs entry 'Y': A overrides B"`
: Sources `A` and `B` both carry element `X` (or both declare lab `Y`), and
  `A` — the later entry — won it whole. Expected when you are deliberately
  layering a project source over a global one. A *surprise* means two sources own
  the same element: drop it from one of them, or reorder the entries so the one
  you want wins last.

(host-id-collision)=

`LabRepositoryError: host id 'X' in lab 'Y': element ... collides with element ...`
: Two *different* elements — surviving the merge, so not an override — produce
  the same host id. The message names both elements — the composite adds the
  source each came from, the loader adds each side's board, slot and ip; give the elements distinct names, or set `board`/`slot`. The composite
  source and `Lab.add_host` raise the same message shape, and the inventory
  summary (completion, `--list-hosts`) records a drop when two elements at
  different ips compose one id, folding them when the ip is the same (one
  machine). The rule itself: {ref}`host-identity`.

``LabSourceConstructionError: my_project/site-labs: `key = 'site-labs'` (/home/you/src/my_project/.otto/settings.toml) references a user lab source that /home/you/.otto/settings.toml does not declare; add it there:``
: The project references a user lab source your user file does not declare,
  the usual first error after cloning a project that uses a shared lab
  repository ({ref}`user-lab-sources`). The message ends with the entry to
  add:

  ```toml
  [[lab.sources]]
  name = "site-labs"
  backend = "json"
  paths = ["<path to your clone>"]
  ```

  Add it to `~/.otto/settings.toml` with the path of your clone, or run
  `otto init --lab-source site-labs=PATH`, which adds it for you
  ({ref}`init-lab-source`).

`LabSourceConstructionError: my_project/site-labs: /home/you/.otto/settings.toml (user lab source 'site-labs') matches no lab file; a user lab source that reads nothing is a wrong path or branch. Its entries resolve to: ...`
: The user file declares the source, but none of its `paths` holds a lab
  file. The message lists each resolved path: correct the entry's `paths`, or
  check out the branch of the lab repository that holds the lab files.

`LabNotFoundError: Lab '...' is not declared by any configured source (...)`
: No source's `labs` table (or backend `list_labs`) declares that name. A lab
  exists only once it is declared — elements matching it by pattern are not
  enough, and the message says so explicitly when that is the case. Add the
  `labs` entry, or check `--lab` / `OTTO_LAB` against `otto --list-labs`. Labs
  are combined with `+`, not `,` — `--lab a,b` asks for one lab literally
  named `a,b`.

`LabRepositoryError: Lab '...' is declared by ... but no element in any source matches it`
: The declaration is there and nothing joins it. Add a `labs` pattern to an
  element, or drop the declaration — an empty lab is refused rather than
  loaded.

`LabNotFoundError: Lab '...' not found in any configured source: ...`
: A source declares the name but none could actually build it — the message
  lists every source label consulted. On a custom backend this means
  `list_labs()` and `load_lab()` disagree; check the name against
  `otto --list-labs`.

`error: no otto project found: ...`
: No project was found at all, so nothing could declare a source: `OTTOPATH`
  is unset, names no directory, or names roots none of which loaded. The
  message says which; see
  [Projects, project roots and OTTOPATH](../overview.md#projects-project-roots-and-ottopath).

`LabNotFoundError: Lab '...' cannot be loaded: no project declares a [[lab.sources]] entry`
: Projects were found, but none on `OTTOPATH` declares any source at all. Add an entry (`otto
  init` scaffolds one) — and if you expected a project to provide it, check
  startup output: a project whose `settings.toml` fails to parse is skipped with
  a framed error, and only the commands that need it fail.

`ValueError: ... was removed` at startup
: The settings file still uses a pre-sources spelling. Top-level
  `labs = [...]`, `[lab] backend` and the long-dead `lab_data_type` key are
  parse errors that name their replacement; a leftover `[lab.<backend>]` kwarg
  sub-table is refused too, since the `[lab]` table takes nothing but
  `sources`. The project is skipped with a framed startup error, so the commands
  that need its hosts fail loud. [Declaring sources](#declaring-sources) above
  has the full shape.

A host `otto --list-hosts` shows does not complete on TAB
: Completion never warns, so an entry it could not build is dropped silently.
  [`otto cache info`](../cli/cache/index.md#info) ends with a block for the
  current workspace: the cache entry's standing, the inventory as completion
  resolved it, the lab files each source read, the hosts offered, and every
  entry dropped with where it was and why. A supplement file missing from a
  source's `paths` shows as a lab file that is not listed; a reference to an
  inventory key that does not exist and a lab file that did not parse each show
  as a drop naming the entry; an `[inventory]` table that fails to build — one
  without a `path`, say — shows on the `inventory` line as `BROKEN`, naming the
  settings file and the error, and empties completion for every project until it
  is fixed.
