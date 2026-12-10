# Lab source backends

*Reference.*

Write a lab source backend that builds otto's labs and hosts from a CMDB, an
inventory API or a scheduler's asset list, then register it and prove it with
the conformance helper. For declaring sources and their merge order, see
{doc}`../configuration/host-sources`.

otto reads its hosts through **lab sources** declared in `[[lab.sources]]`
in `.otto/settings.toml`. Each source names a **backend**: the code that
reads one kind of data. The `json` and `jsonnet` backends ship with otto;
anything else is a backend you register from your own project.

## When you need one

Write a lab source backend when the authoritative list of your labs, and
the hosts in them, lives in a system otto cannot read: a CMDB, a lab
scheduler, a spreadsheet export, an internal API. otto then asks your
backend for a lab by name and gets back real hosts, exactly as if they came
from a `lab.json` file.

If your lab files are fine but the machine facts (addresses, versions,
credentials) live elsewhere, you want an {doc}`inventory backend
<inventory-backends>` instead: the lab file keeps declaring hosts, and each
host references an inventory key for its facts.

## The interface

A lab source implements the [`LabRepository`](../api/labs.rst) protocol: two
read-only methods. otto passes configuration at construction time, so a
backend is built once and then queried.

`load_lab(name, *, preferences=None, inventory=None) -> Lab`
: Build and return the named lab.

  - `inventory` is the process inventory that referenced host entries resolve
    against. When it is `None`, a referenced entry is an error.
  - Raise [`LabNotFoundError`](../api/labs.rst) if the name is unknown.
  - Every host in the returned lab's `hosts` must be a
    {class}`~otto.host.RemoteHost`, stored under its own `id`. `Lab.hosts` is
    typed more loosely than that, but the contract is not: the
    [conformance helper](#test-it) fails a host of any other type, and one
    keyed by anything but its `id`.
  - Fill in the reservation identifiers at every level your equipment uses:
    `Lab.resources` for what the lab reserves as a whole, and, on each host,
    `element.resources` for the element it belongs to and `resources` for
    the host itself. Both host-side sets are `frozenset[str]`. A host built
    with [`create_host_from_dict`](../api/host/index.rst) gets the element's
    set from the `Element` passed as `element=`, and its own from the host
    dict's `resources` key. See {doc}`../cli/reservation/index` for what the
    three levels mean.

`list_labs() -> list[str]`
: The lab names this source **declares**. This is not a convenience listing:
  otto decides a lab *exists* from it, so a name you omit here cannot be
  loaded even if `load_lab` would build it.

```{important}
Return a **fresh `Lab`** from every `load_lab` call. When more than one source
is configured, otto merges the sources' labs **in place**, so a backend that
caches one `Lab` object and returns it from every call would eventually
return a lab an earlier merge has already changed.
```

```{warning}
**A level you leave empty is a level nobody reserves.** The reservation gate
reads `Lab.resources` *and* each in-play host's `element.resources` and
`resources`. A backend that sets only the first under-reserves **silently**:
the check passes, and two runs land on the same slot. Nothing catches it for
you: the conformance helper compares `Lab.resources` across calls but does
not inspect the host-level sets. If your equipment really is reservable only
as whole labs, leaving both host-side fields empty is the correct
declaration; make it a decision rather than an omission.
```

## Build hosts the way otto does

Inside `load_lab`, build each host with otto's own helpers, so your hosts
are validated and resolved exactly like hosts from a lab file:

1. Build one {class}`~otto.host.Element` per element (a chassis, a board, a
   VM) and share it between that element's hosts.
2. Resolve each host dict's inventory reference with
   {func}`~otto.inventory.resolve_host_entry`, passing the `inventory` you
   were given and the element. It is a pass-through when the dict carries no
   `inventory` key.
3. Build the host with
   {func}`~otto.host.create_host_from_dict`, passing the resolved dict, the
   element, `inventory_ref=` the resolution's `ref`, and `profiles=` the
   profiles otto handed your factory (see [Register it](#register-it)).
4. Add the host to a new `Lab` and set the lab's `resources`.

### Example: labs from a CSV export

This backend reads a CSV file with one row per host:

```text
lab,element,ip,login,password
east,router1,10.0.0.1,admin,admin
west,router2,10.0.1.1,admin,admin
```

```python
# libs/bench_labs.py
import csv
from pathlib import Path

from otto.host import Element, ProfileContext, create_host_from_dict
from otto.inventory import resolve_host_entry
from otto.lab import Lab
from otto.labs import LabNotFoundError, LabRepositoryError


class RackSheetSource:
    """Labs from a CSV file: one row per host, grouped by its `lab` column."""

    def __init__(self, *, path: Path, profiles: ProfileContext | None = None) -> None:
        self.path = path  # no I/O here: the file is read on each call
        self._profiles = profiles

    def _rows(self) -> list[dict[str, str]]:
        try:
            with self.path.open(newline="") as f:
                return list(csv.DictReader(f))
        except OSError as e:
            raise LabRepositoryError(f"{self.path}: cannot read: {e.strerror}") from e

    def list_labs(self) -> list[str]:
        return sorted({row["lab"] for row in self._rows()})

    def load_lab(self, name, *, preferences=None, inventory=None) -> Lab:
        rows = [row for row in self._rows() if row["lab"] == name]
        if not rows:
            raise LabNotFoundError(f"Lab {name!r} not found in {self.path}")
        lab = Lab(name=name, resources={name})  # these labs are reserved whole
        elements: dict[str, Element] = {}
        for row in rows:
            element = elements.setdefault(row["element"], Element(name=row["element"]))
            host_data = {
                "ip": row["ip"],
                "creds": [{"login": row["login"], "password": row["password"]}],
            }
            resolved = resolve_host_entry(host_data, inventory=inventory, element=element)
            lab.add_host(
                create_host_from_dict(
                    resolved.host_data,
                    preferences=preferences,
                    lab_name=name,
                    element=element,
                    inventory_ref=resolved.ref,
                    profiles=self._profiles,
                )
            )
        return lab
```

It reads the file afresh on every call and builds a new `Lab` each time, as
the interface requires. A read failure raises `LabRepositoryError` naming the
file; an unknown lab raises `LabNotFoundError`.

### The shipped sample

otto ships a small, dependency-free reference implementation,
[`otto.examples.lab_repository.ExampleLabRepository`](../api/examples.rst),
which you can copy from `src/otto/examples/lab_repository.py`. It holds a
mapping of lab name to element dicts, each grouping its own host dicts, and
follows the four steps above. Its resources live in a second mapping, lab
name to resource set, mirroring the `labs` table of `lab.json`. That is the
lab level only: the sample's routers are reserved as whole labs, so no host
dict or element dict carries `resources`. A backend for chassis-and-slot
equipment fills those in too.

```{doctest}
>>> from otto.examples.lab_repository import ExampleLabRepository
>>> repository = ExampleLabRepository()
>>> repository.list_labs()
['east', 'west']
>>> lab = repository.load_lab("east")
>>> lab.name
'east'
>>> sorted(lab.hosts)
['router1']
>>> sorted(lab.resources)
['router1']
```

Loading an unknown lab raises the contract's error, never a bare `KeyError`
or `None`:

```{doctest}
>>> from otto.labs import LabNotFoundError
>>> try:
...     repository.load_lab("does-not-exist")
... except LabNotFoundError:
...     print("not found")
not found
```

## Register it

Register a backend from an init module with
{func}`~otto.labs.register_lab_repository`: a name, the model that parses a
source's options, and the factory that builds the source. It is a
{ref}`configured backend <configured-backends>`, with the same shape as every
other configured seam. The shipped sample registers like this:

```python
# libs/bench_sources.py, listed in init = [...] in .otto/settings.toml
from otto.examples.lab_repository import ExampleLabSourceConfig, example_lab_source
from otto.labs import register_lab_repository

register_lab_repository("example", config=ExampleLabSourceConfig, factory=example_lab_source)
```

A `[[lab.sources]]` entry then selects it. Every key except `backend` and
`name` is an option the config model parses:

```toml
[[lab.sources]]
backend = "example"
```

The factory is where your constructor's signature lives; otto never calls
the class itself. The sample's factory passes its options and the profiles
on:

```python
def example_lab_source(c: Configured[ExampleLabSourceConfig, LabSourceEnv]) -> ExampleLabRepository:
    return ExampleLabRepository(labs=c.config.labs, resources=..., profiles=c.env.profiles)
```

A built-in name refuses a second registration unless you pass
`overwrite=True`, with one exception: otto's own `jsonnet` backend *yields*
its name. A backend you register as `jsonnet`, such as one written before
otto shipped its own, replaces otto's without `overwrite=True`, and otto
logs one warning naming both modules. otto's `jsonnet` source is then
unavailable in that process, and every `backend = "jsonnet"` entry selects
yours ({doc}`extending-backends`).

### When otto reads the entry

- **At settings parse**, otto checks only the entry's envelope: `backend`,
  `name`, and that names are unique within the project. The options are kept
  as written.
- **After every project's init modules have run**, otto *prepares* each
  source: it calls the config model's
  `model_validate(options, context={"env": env})` once. An unknown option or
  a bad value fails here, naming the source's settings file. Preparing a
  source while an init module is still being imported is refused, because
  registration is not complete then; so is building one, and so is
  {func}`otto.session.build_lab`.
- **When a lab is loaded**, otto calls the factory once per source with
  `Configured(config=..., env=...)`, and checks that what it returns has
  callable `load_lab` and `list_labs`.

`env` is a {class}`~otto.labs.LabSourceEnv`:

| Field | Meaning |
| ----- | ------- |
| `project_root` | The root of the project the source belongs to: its identity. |
| `project_name` | The declaring project's name, or `None` when unknown. |
| `anchor` | The directory a relative path anchors to: the project root, or otto's home for a user lab source. A property; read it rather than the underlying `anchor_dir` field. |
| `user_source` | The user lab source's name, or `None` for a source the project declares itself. |
| `label` | The source's label, `<project-name>/<name-or-default>`, used in messages. |
| `origin` | The settings file that declared the source. |
| `profiles` | The selected projects' `[os_profiles]` tables, as a {class}`~otto.host.ProfileContext`. |

Keep `profiles` and pass it as `profiles=` to every host helper you call
(`create_host_from_dict`, `host_identity`, `validate_host_dict`, each with
the element), so a host's `os_type` may name a table any selected project
declares. Without it, such a host is refused as an unknown `os_type`.

(lab-source-config-model)=
### A config model of your own

The CSV backend above takes a file path. Its config model parses it, and a
validator anchors a relative path at `info.context["env"].anchor`. Anchor
there, never at `project_root`: a source declared in the user's settings and
referenced by a project ({ref}`user-lab-sources`) belongs to that project
but anchors at otto's home, so a backend that anchors at `anchor` works as a
user source unchanged:

```python
# libs/bench_sources.py, listed in init = [...]
from pathlib import Path

from pydantic import ConfigDict, ValidationInfo, field_validator

from otto.labs import LabFileRule, LabSourceEnv, LabSourceFacts, register_lab_repository
from otto.models import OttoModel
from otto.registry import Configured

from bench_labs import RackSheetSource


class RackSheetConfig(OttoModel):
    model_config = ConfigDict(frozen=True)

    path: Path

    @field_validator("path", mode="after")
    @classmethod
    def _anchor(cls, value: Path, info: ValidationInfo) -> Path:
        if value.is_absolute():
            return value
        return info.context["env"].anchor / value

    def prepared_facts(self) -> LabSourceFacts:
        # Tell the completion cache which file this source reads (next section).
        return LabSourceFacts(
            file_inputs=(self.path,),
            file_rule=LabFileRule(suffix=".csv", directory_file="racks.csv"),
        )


def rack_sheet(c: Configured[RackSheetConfig, LabSourceEnv]) -> RackSheetSource:
    return RackSheetSource(path=c.config.path, profiles=c.env.profiles)


register_lab_repository("rack-sheet", config=RackSheetConfig, factory=rack_sheet)
```

```toml
[[lab.sources]]
backend = "rack-sheet"
path = "labs/racks.csv"
```

`OttoModel` refuses an unknown key, so a typo in the source's options fails
when the source is prepared, naming the field and the settings file. The
anchored path is part of the parsed configuration, so the factory never
needs the anchor itself; when it does, it reads `c.env.anchor`.
`c.env.project_root` stays the project the source belongs to, for anything
keyed on the project rather than on a path.

A source on an HTTPS service takes a URL and, optionally, a CA bundle file
the same way; build its client with {func}`otto.tls.os_trust_session`
({doc}`https-clients`).

### Files and the completion cache

otto's completion cache invalidates a source's hosts when the files it reads
change, but only if it knows which files those are. A config model tells it
by defining `prepared_facts()`, returning a
[`LabSourceFacts`](../api/labs.rst):

- `file_inputs` is a tuple of anchored paths: directories, files, or globs
  over files. otto fingerprints those files, and the directories they were
  found in, when it writes the cache.
- `file_rule` is a [`LabFileRule`](../api/labs.rst) that says how to read
  those paths. An entry ending in its `suffix` is a file; a glob expands to
  the files it matches that end in `suffix`; any other entry is a directory,
  which contributes its `directory_file`. Omitted, it is `JSON_FILE_RULE`
  (`.json` files, and `lab.json` from a directory), so a backend that reads
  any other kind of file must give its own rule, as the CSV backend above
  does.

A backend that reads YAML files says so:

```python
from otto.labs import LabFileRule, LabSourceFacts


def prepared_facts(self) -> LabSourceFacts:
    return LabSourceFacts(
        file_inputs=self.paths,
        file_rule=LabFileRule(suffix=".yaml", directory_file="lab.yaml"),
    )
```

otto's doctor, the next-steps panel and link completion read only the files
whose rule they understand, so they never try to read your `lab.yaml` as
JSON; the file still counts as one of the source's files.

A source whose config model defines no `prepared_facts()` is not file-backed:
nothing it reads can invalidate the cache, so otto gives every cache entry
written for the workspace the short TTL (five minutes). A source whose
backend is not registered yet is reported as unprepared (`otto cache info`),
and `otto init`'s doctor names it as checked after init.

## Optional capabilities

A backend can implement further methods to make completion faster, reach
named inventories, or share links with other sources. otto detects each one
structurally, by the method's presence: there is nothing to declare. **A
backend with none of them keeps working.**

### Host summaries for fast completion

`list_host_summaries(*, inventory=None) -> list[HostSummary]`
([`SupportsHostSummaries`](../api/labs.rst))
: Enumerate hosts *without building them*, for tab completion and tunnel
  path narrowing. `inventory` means the same as in `load_lab`; otto always
  passes it by keyword, and the conformance helper checks the signature.

The capability is purely an optimization. A backend without it still gets
completion, because otto falls back to `list_labs()` and `load_lab()`. That
fallback is the one exception to "completion loads no lab", and it serves
host completion only: `--lab <TAB>` asks every backend for its names alone
(`list_labs()`, or `list_lab_status()` where a backend has it) and never
calls `load_lab()`.

If you implement it, a summary must agree with the host `load_lab()` builds,
in three ways, all checked by the conformance helper:

- **Every ID you return must be one `load_lab()` produces**, or completion
  offers names that cannot dispatch (what completion may still over-offer
  from the composition itself is in {ref}`completion-lab-hosts`). Derive IDs
  with `host_identity(record, element=element, profiles=...)`, passing the
  same `element` and `profiles` you pass to `create_host_from_dict`, rather
  than formatting records by hand. It applies the same profile merge and
  validation as the host factory, which hand formatting gets wrong (a numeric
  field arriving as `3.0`, or an `os_profile` that supplies `board` or
  `slot`). See [`host_identity`](../api/host/index.rst).
- **Every host `load_lab()` produces must be summarized.** Otherwise
  completion stops offering it, and nothing says so.
- **Every field must match**, not just `id`. The fields of
  [`HostSummary`](../api/labs.rst) have defaults, so the dataclass lets you
  omit them, but each one drives something:

  | Field | Drives |
  | ----- | ------ |
  | `labs` | `otto host -l <lab> <TAB>`. Must be exactly the labs that contain the host: claiming one it is not in offers an ID that cannot dispatch there, and leaving one out hides it there. |
  | `docker_capable` | Which hosts `otto docker --parent` offers. |
  | `docker_priority` | The default docker parent (highest wins). |
  | `ip` | Tunnel path narrowing. |
  | `os_type` | Which verbs `otto host <id> <TAB>` offers. Left `None`, it offers every class's. |
  | `logins` | What `--user <TAB>` offers: one `LoginSummary` (`login`, `protocols`, `proxy`) per login. |

`lab_patterns` is the one field a backend may leave empty. A backend whose
lab membership is *pattern*-based, as the `json` one is (an element joins
labs by regular expression), fills it with the element's patterns and lets
otto resolve them against every source's declared labs, so `labs` ends up
complete across sources. A backend that knows its concrete lab names sets
`labs` and leaves `lab_patterns` empty.

otto bounds how long it waits for your backend during completion: 2 seconds
by default. If yours is slower, raise `OTTO_COMPLETION_HOST_TIMEOUT`; otto
logs a warning naming it rather than hanging the user's shell. Completion
then offers none of your backend's hosts, and that incomplete answer stays
in the completion cache for at most five minutes
({doc}`../architecture/subsystems/completion-cache`, "Freshness"). A source
that is regularly slower than the default should have the timeout raised,
rather than rely on the cache asking again every five minutes.

### Named inventories: the view capabilities

A process can hold several named inventories, and a host entry can reference
one with a qualified `{"name": "<inventory>", "key": "<key>"}` reference
({doc}`../configuration/inventory`). otto keeps them in an
[`InventoryView`](../api/inventory.rst). A backend that wants qualified
references to reach their inventory implements any of these:

`load_lab_in_view(name, *, preferences=None, view) -> Lab` ([`SupportsInventoryView`](../api/labs.rst))
: `load_lab`, with every entry resolved through the whole view by
  `resolve_view_entry(record, view=view, element=element)` instead of
  `resolve_host_entry`.

`list_host_summaries_in_view(*, view) -> list[HostSummary]` ([`SupportsHostSummariesInView`](../api/labs.rst))
: `list_host_summaries`, under the same contract and conformance rules,
  resolved through the view. Fill each summary's `inventory_ref` from the
  resolved entry's `ref`: that is the qualified identity it came from.

`list_lab_status(*, view) -> list[LabStatus]` ([`SupportsLabStatus`](../api/labs.rst))
: One [`LabStatus`](../api/labs.rst) per lab you declare. A lab that cannot
  be loaded now carries a `Diagnostic(where=..., reason=...)` as
  `unavailable`. Without this method, every `list_labs()` name is available.
  `--lab` completion offers the names it returns, inside the completion
  deadline. If it raises, completion offers none of your names, and
  `otto cache info` shows why; other sources keep theirs.

  With this method, the labs you declare are the ones it returns, and
  `list_labs()` becomes a diagnostic: otto calls it only when you declare a
  scope and this method has failed, to show the names it returns inside your
  scope as unavailable. otto's own `jsonnet` source works this way. Its labs
  are known only from a render, which needs the operation's view, so its
  `list_labs()` returns the names its last complete read declared when it is
  scoped, and `[]` when it is not ({ref}`Scope <lab-templating-scope>`).

`lab_scope() -> LabScope | None` ([`SupportsLabScope`](../api/labs.rst))
: The lab names you can declare at all: exact `names` and literal
  `prefixes` (a prefix is plain text, not a pattern). `None` means unscoped.
  otto never loads a lab outside the scope from you, even when you are
  healthy, so your elements reach only labs inside it. A status for a lab
  outside it is refused as a broken backend. In return, when you fail, only
  the labs inside your scope fail ({ref}`source-failure-scope`).

`declared_overrides() -> frozenset[str]` ([`SupportsOverridePolicy`](../api/labs.rst))
: The slugs of your elements that may replace an earlier source's element
  holding different machines. With it, otto refuses any other such
  replacement, as it does for the built-in `jsonnet` source
  ({ref}`Generated elements that replace others <lab-templating-overrides>`).
  Without it, your elements override by the plain rule
  ([Ordering and overrides](../configuration/host-sources.md#ordering-and-overrides)).

otto reaches every source through
[`load_lab_through`, `lab_statuses`, `lab_scope_of`](../api/labs.rst) and
[`host_summaries_in_view`](../api/labs.rst), which use the capability when it
exists and the plain call when it does not. A backend with none of these
receives, as `inventory` in `load_lab` and `list_host_summaries`:

- the process `default` inventory, in a project that has no
  `[[inventories]]` or binds `default` itself;
- `None` when no `default` is configured;
- a refusing stand-in, {class}`~otto.inventory.RefusedDefault`, in a project
  that declares `[[inventories]]` without binding `default`. Its `lookup`
  refuses each bare reference with
  {class}`~otto.inventory.BareReferenceRefused`, and the refusal is recorded
  once as a completion drop, so a backend that swallows `InventoryError` in
  its summaries still loses the entry visibly.

```{note}
The refusal holds for a backend that resolves references through
`resolve_host_entry`, `resolve_view_entry` or `inventory.lookup`. A backend
that reads references some other way (its own record store, or a field it
interprets itself) is outside this guarantee: otto cannot refuse what it
never sees.
```

Through `inventory=` alone a backend reaches `default` and nothing else:
`resolve_host_entry` refuses a qualified reference to any other inventory,
saying it needs a named-inventory view. Implement `load_lab_in_view` (and
`list_host_summaries_in_view`) for those references to resolve.

### Declared links: the contribution capability

A backend that puts declared links on its `Lab.links` resolves them itself,
against its own hosts, and otto keeps them as resolved when it merges the
sources. That is the default, and a backend without the capability below
keeps resolving its own links. Its hosts in the merged lab are still link
endpoints for the other sources: a `json` source's link may name a host your
backend builds for that lab. Such a backend supplies no addressing for its
other labs, so a host it holds only in another lab is not an endpoint.

`load_contribution(name, *, preferences, view) -> LabContribution` ([`SupportsLabContribution`](../api/labs.rst))
: Your hosts for the lab and your links **unresolved**, so otto resolves
  them once, after the merge, and they can name a host another source
  declares ({ref}`lab-links-across-sources`). Return a
  [`LabContribution`](../api/labs.rst):

  - `lab` is the lab `load_lab_in_view` builds. Its `links` are ignored,
    because otto replaces them with the links it composes. A source that does
    not hold the lab returns `lab=None` with the reason in `not_found`, and
    may still carry links.
  - `links` is a [`DeclaredLinkInputs`](../api/labs.rst). Its `entries` hold
    one [`DeclaredLinkEntry`](../api/link.rst) per raw `links` entry, with the
    file and the index its errors name. Its `addressing` is a function
    returning your hosts' [`HostAddressing`](../api/link.rst) (`ip` and
    `interfaces`) by host ID, every lab's hosts included, so a link to a host
    of another lab still resolves. otto calls it at most once per load, and
    only when an attached link needs an endpoint that neither its own source
    nor the merged lab addresses.
  - Its optional `skipped` is a function returning a
    [`SkippedHostRecord`](../api/labs.rst) (`element`, `origin`, `reason`) for
    each host record you found and could not read. otto calls it only when a
    link names a host nothing addresses, and then reports that the host's
    record was skipped and why, instead of "unknown host". Leave it out and
    such a link gets the plain error.

  otto reaches it through [`load_contribution_through`](../api/labs.rst), and
  the built-in `json` backend implements it.

`declared_link_entries(*, view) -> list[DeclaredLinkEntry]` ([`SupportsDeclaredLinks`](../api/labs.rst))
: Every raw `links` entry you hold, for all your labs, without building a
  host. `otto link` completion offers the links it returns, each one only
  where dispatch would attach it, and under your `lab_scope()` when you
  declare one. Without it, completion reads the `links` of the files your
  configuration lists.

Every name a contribution is built from is public:

```python
from otto.labs import (
    DeclaredLinkInputs,
    LabContribution,
    SkippedHostRecord,
    SupportsLabContribution,
)
from otto.link import DeclaredLinkEntry, HostAddressing
```

## Error contract

A backend signals trouble with two exceptions from
[`otto.labs`](../api/labs.rst):

[`LabNotFoundError`](../api/labs.rst)
: `load_lab` was asked for a name the backend does not know. Raise this;
  never return `None` or raise a bare `KeyError`.

[`LabRepositoryError`](../api/labs.rst)
: Any other failure (I/O, network, parsing, credentials) that prevents a
  definitive answer. `LabNotFoundError` is a subclass, so callers can catch
  the base.

otto raises a third, {class}`~otto.labs.LabSourceConstructionError` (a
`LabRepositoryError` and a `ValueError`), when a source cannot be prepared
or built: its backend is not registered, its options do not parse, your
factory raised, or it returned something that is not a lab source. Your
backend does not raise it. The message names the stage, the backend, the
module that registered it and the settings file that declared the source.

## Test it

{func}`~otto.testing.assert_lab_repository_conforms` checks a backend against
the full contract and reports **every** violation at once, in a single
`AssertionError`. The shipped sample conforms:

```{doctest}
>>> from otto.testing import assert_lab_repository_conforms
>>> from otto.examples.lab_repository import ExampleLabRepository
>>> assert_lab_repository_conforms(
...     ExampleLabRepository(), expected_labs=["east", "west"]
... )
```

Call it from your own suite. Build the source as otto builds it, by parsing
the options with an environment and calling the factory, so the test covers
what your registration hands otto. `expected_labs` also asserts that those
labs are listed and load:

```python
from otto.host import ProfileContext
from otto.labs import LabSourceEnv
from otto.registry import Configured
from otto.testing import assert_lab_repository_conforms

from bench_sources import RackSheetConfig, rack_sheet


def test_rack_sheet_conforms(tmp_path):
    (tmp_path / "racks.csv").write_text(
        "lab,element,ip,login,password\n"
        "east,router1,10.0.0.1,admin,admin\n"
        "west,router2,10.0.1.1,admin,admin\n"
    )
    env = LabSourceEnv(
        project_root=tmp_path, label="test/racks", origin="test", profiles=ProfileContext.empty()
    )
    config = RackSheetConfig.model_validate({"path": "racks.csv"}, context={"env": env})
    assert_lab_repository_conforms(
        rack_sheet(Configured(config=config, env=env)), expected_labs=["east", "west"]
    )
```

### Assert the capabilities you mean to keep

If your backend implements `list_host_summaries`, pass
`expect_host_summaries=True` as well. The capability is legitimately absent
from many backends, so the helper skips its rules by default. That means a
later cleanup that drops the method leaves conformance green while
completion quietly falls back to loading every lab. The keyword turns that
absence into a named failure.

### Inventory references in your test data

By default the helper loads every lab with `load_lab(name)` and no inventory,
so a lab whose hosts reference an inventory (`"inventory": "dut1"`) fails to
load. Pass the inventory your fixture's references resolve through as
`inventory=`. Every load, the repeated load, `expected_labs` and the
summaries cross-check then bind it, exactly as otto binds the process
`default`:

```{doctest}
>>> import json, tempfile
>>> from pathlib import Path
>>> from otto.examples.lab_repository import ExampleLabRepository
>>> from otto.inventory import JsonInventory
>>> from otto.testing import assert_lab_repository_conforms
>>> creds = [{"login": "admin", "password": "admin"}]
>>> repository = ExampleLabRepository(
...     labs={"east": [{"name": "router1", "hosts": [{"inventory": "dut1", "creds": creds}]}]}
... )
>>> with tempfile.TemporaryDirectory() as tmp:
...     path = Path(tmp) / "inventory.json"
...     _ = path.write_text(json.dumps({"dut1": {"ip": "10.0.0.5"}}))
...     assert_lab_repository_conforms(
...         repository, inventory=JsonInventory(path), expected_ips={"router1": "10.0.0.5"}
...     )
```

`expected_ips` maps a host ID to the address it must load at, and to the
address its summary must give when you offer summaries. It is the check a
backend cannot pass by accident: one that resolves a reference somewhere else
loads, but at the wrong address.

If your data holds qualified references to named inventories, pass `view=`
instead: an [`InventoryView`](../api/inventory.rst) holding those inventories
by name. Every probe then goes through
[`load_lab_through` and `host_summaries_in_view`](../api/labs.rst), the
adapters otto itself uses, so your backend is checked on the route it is
reached by. Pass `expected_ips` for a host whose reference names an inventory
other than `default`: it is what fails a backend that ignores the view.

### What the helper checks for each capability

Each optional capability is checked on its own, only when your backend
implements it ([the view capabilities](#named-inventories-the-view-capabilities)):

| Capability | The rule |
| ---------- | -------- |
| `list_lab_status` | The statuses name exactly the labs `list_labs()` returns, and every unavailable status states a reason. A lab reported unavailable is never loaded by any probe. |
| `lab_scope` | It returns `None` or a `LabScope`, and every lab you report is inside it. |
| `load_lab_in_view`, without `view=` | Under the view `inventory=` stands for (it reaches `default` only), each lab loads to the same hosts at the same addresses as `load_lab(name, inventory=inventory)`. |
| `load_lab_in_view`, with `view=` | The two loads are never compared, because `load_lab` rightly refuses a qualified reference to a named inventory. `expected_ips` is checked on the loads through the view instead. |
| `load_contribution` | Each lab's contribution holds the same hosts, at the same addresses, as the lab's load. |
| `list_host_summaries` and `list_host_summaries_in_view` | The summaries and the loads agree ID for ID and field for field, under the same binding. |

The unknown-name probe expects {class}`~otto.labs.LabNotFoundError`. A
{class}`~otto.labs.LabUnavailableError` is accepted instead when it reports
a failed source (`declared=False`), on the error's own word: the helper does
not check the failed source's scope. One that reports a declaration
(`declared=True`) fails, because nothing declares an unknown name.
