# Inventory backends

*Reference.*

Write an inventory backend that reads machine facts from your own CMDB, asset
database or service, then register it, cache it and prove it with the
conformance helper. For the `json` and `netbox` backends otto ships, see
{doc}`../configuration/inventory`.

otto splits what it knows about a host in two. The lab file says how a test
uses the machine; an **inventory** says what is true about the machine
itself: its address, interfaces, credentials, versions and location. otto
reads that second half through an **inventory backend**, a small read-only
class that answers "what is true about the machine with this key?". Two
backends ship with otto, the `json` file and `netbox`; anything else is a
backend you register from your own project.

Moving an existing lab onto an inventory is
{doc}`../configuration/adopting-an-inventory`.

## When you need one

Write an inventory backend when your machines are already listed somewhere
otto cannot read: an in-house asset database, a spreadsheet export, a
scheduler's asset list, a CMDB other than NetBox. Host entries in lab data
then reference a machine by its key (`"inventory": "edge-17"`), and otto
fills in the address and the other facts from your backend.

To build whole hosts and labs from such a source, rather than filling in
facts for hosts the lab file declares, write a {doc}`lab source
<lab-source-backends>` instead.

## The interface

A backend satisfies the {class}`~otto.inventory.Inventory` protocol: two
attributes and three methods, all read-only. otto never writes to an
inventory.

| Member | Contract |
| ------ | -------- |
| `label` | A non-empty string naming the inventory in provenance and errors, for example `json:/home/me/lab/inventory.json`. Normalise it: it is the identity a snapshot is keyed by, so two spellings of one URL must produce one label. |
| `supplies` | A `frozenset` of the record fields this instance supplies. Always contains `"ip"`. Fixed at construction from configuration, never discovered from records. |
| `lookup(key)` | The {class}`~otto.models.InventoryRecord` for `key`. Raise {class}`~otto.inventory.InventoryKeyError` when the inventory does not hold the key, and {class}`~otto.inventory.InventoryError` for anything else that stopped it answering. A second call must return an equal record. |
| `list_keys()` | Every key the inventory holds, sorted. Every key it lists must resolve. |
| `fingerprint()` | A string that changes whenever the records may have, or `None` for "not cacheable". Answer from local state and never fetch or probe the network ({ref}`below <inventory-fingerprint-contract>`). Never raise. |

An {class}`~otto.models.InventoryRecord` has these fields: `ip`,
`interfaces`, `creds`, `hw_version`, `sw_version`, `os_name`, `os_version`,
`board`, `site`, `rack`, `shelf`, `slot`, `is_virtual`, `element_id`,
`groups`, `labels` and `extra`. Each field's meaning is in the *Record fields*
table of {doc}`../configuration/inventory`.

Two rules are easy to miss:

- **Construction does no I/O.** No socket, no file read, no environment
  variable that must be set. Compute paths and parameters, and let the first
  `lookup` or `list_keys` do the work. A lab with no referenced entry then
  never touches the inventory, so a broken or unreachable inventory does not
  affect a run that does not need it.
- **A record may not carry a field outside `supplies`.** otto copies exactly
  the `supplies` fields onto the host, so a record that states more than the
  deployment declared is a violation, not a bonus. Four fields are exempt:
  - `element_id` is a cross-checked fact rather than a filled one. It is
    opt-in: named in `supplies` like any other field, and then checked
    against the host's `element.id` (never copied). Otherwise a stated value
    is ignored.
  - `extra` is opaque and has no host field to collide with.
  - `groups` and `labels` are discovery data that never reach a host.

Validate the `supplies` declaration with {func}`~otto.inventory.check_supplies`,
as both built-ins do. `None` means "every fillable record field"; a name
that is not a record field is refused, and so is a set without `"ip"`:

```python
from otto.inventory import check_supplies

supplies = check_supplies(["ip", "site", "sw_version"])
```

## Example: an inventory read from a CSV export

This backend reads a CSV file exported from an asset tracker. Each row is
one machine, keyed by its asset tag:

```text
key,ip,site,sw_version
edge-17,10.20.0.17,lab-east,4.2.1
edge-18,10.20.0.18,lab-east,4.2.1
ixia-9,10.20.1.9,lab-east,
```

```python
# libs/bench_inventory.py
import csv
from pathlib import Path

from otto.inventory import InventoryError, InventoryKeyError, check_supplies
from otto.models import InventoryRecord

_COLUMNS = ("ip", "site", "sw_version")


class CsvInventory:
    """Machine facts from a CSV file with a `key` column and one column per field."""

    def __init__(self, *, path: Path) -> None:
        self.path = path  # no I/O here: the file is read on first use
        self.label = f"csv:{path}"
        self.supplies = check_supplies(_COLUMNS)
        self._records: dict[str, InventoryRecord] | None = None

    def _load(self) -> dict[str, InventoryRecord]:
        if self._records is None:
            try:
                with self.path.open(newline="") as f:
                    rows = list(csv.DictReader(f))
            except OSError as e:
                raise InventoryError(f"{self.path}: cannot read: {e.strerror}") from e
            self._records = {
                row["key"]: InventoryRecord.model_validate(
                    {c: row[c] for c in _COLUMNS if row.get(c)}
                )
                for row in rows
            }
        return self._records

    def lookup(self, key: str) -> InventoryRecord:
        records = self._load()
        if key not in records:
            raise InventoryKeyError(key, label=self.label)
        return records[key]

    def list_keys(self) -> list[str]:
        return sorted(self._load())

    def fingerprint(self) -> str | None:
        try:
            st = self.path.stat()
        except OSError:
            return "absent"
        return f"{st.st_mtime_ns}:{st.st_size}"

    def stat_paths(self) -> list[Path] | None:
        return [self.path]
```

Records are built with `InventoryRecord.model_validate`, which validates each
field as the built-in `json` backend does. `stat_paths()` is optional. It implements
{class}`~otto.inventory.SupportsStatPaths`: it names the files the
fingerprint is derived from, so shell completion can revalidate its cache with
`os.stat` alone, and the doctor can check those files' permissions.

## Register it

An inventory backend is a configured backend ({ref}`configured-backends`): a
config model parses the `[inventory]` table and a factory builds the backend
from it. Register both under a bare name with
{func}`~otto.inventory.register_inventory_backend`, from an init module listed
in `.otto/settings.toml`:

```python
# libs/bench_inventory_backend.py, listed in init = [...]
from pathlib import Path

from pydantic import ConfigDict, ValidationInfo, field_validator

from otto.inventory import InventoryEnv, register_inventory_backend
from otto.models import OttoModel
from otto.registry import Configured

from bench_inventory import CsvInventory


class CsvInventoryConfig(OttoModel):
    model_config = ConfigDict(frozen=True)

    path: Path

    @field_validator("path", mode="after")
    @classmethod
    def _anchor(cls, value: Path, info: ValidationInfo) -> Path:
        value = value.expanduser()
        return value if value.is_absolute() else info.context["env"].anchor_dir / value


def csv_inventory(c: Configured[CsvInventoryConfig, InventoryEnv]) -> CsvInventory:
    return CsvInventory(path=c.config.path)


# The file's stat is a fingerprint otto can trust, so no snapshot is needed.
register_inventory_backend(
    "csv", config=CsvInventoryConfig, factory=csv_inventory, snapshot_cache=False
)
```

Then select it by name:

```toml
[inventory]
backend = "csv"
path = "assets.csv"
```

What otto does with the table:

- **Parsing.** otto parses every key except its own (`backend` and
  `cache_ttl`) with your config model, so an unknown key or a bad value fails
  when the table is read. The error names the field, the backend and the
  settings file, and never quotes the rejected value.
- **The environment.** The factory receives the parsed configuration as
  `c.config` and an {class}`~otto.inventory.InventoryEnv` as `c.env`. Its
  `anchor_dir` is **the directory the declaration came from**: the project
  root for a project's `[inventory]` table, and `~/.otto` (otto's home) for
  the user settings file, where most declarations live. A validator reads it
  as `info.context["env"].anchor_dir` to anchor a relative path, as the
  built-in `json` backend's model does. Do not read it as "the project": for
  the usual declaration there is no project involved. `origin` is the
  settings file, for messages.
- **Identity.** otto decides which tables name the same inventory, and keys
  the snapshot cache, by the *parsed* configuration (plus `cache_ttl`; the
  snapshot key leaves out `max_stale`, below), never by the declaring
  directory or file. A relative path one project anchors and the absolute
  path another project writes are one inventory.
- **Errors.** A factory that raises, or returns something without the
  protocol's members, fails with
  {class}`~otto.inventory.InventoryConstructionError` naming the settings
  file, the backend and the module that registered it.
- **Names.** {func}`~otto.inventory.register_inventory_backend` refuses a
  duplicate name unless you pass `overwrite=True`, which is how you
  deliberately replace a built-in. A `backend` nobody registered raises when
  otto builds the inventory, and the error lists the registered names. This
  is the same registry engine otto uses for lab sources, reservation
  backends, transfer backends and host classes; see
  {doc}`Extension points <../architecture/subsystems/extension-points>`.

For an HTTPS CMDB signed by an internal certificate authority, build the
client with {func}`otto.tls.os_trust_session`, the same session otto's own
NetBox backend uses; see {doc}`https-clients`.

## Credentials are layered

`[creds]` is a **core** table, not a backend's. otto wraps the selected
inventory in a {class}`~otto.inventory.CredsOverlay`, which merges the
configured creds store's entries **under** the record's, by identity (login
plus scope, {ref}`cred-protocols`), and the lab file's over both
({ref}`credentials-layered`).

A backend therefore never has to see a password: leave `creds` out of your
records and `supplies`, and the store supplies them. It may carry them when
the source of record genuinely holds them; the record then overrides the
store for the logins it names. A backend whose `supplies` includes `creds`
is never snapshot-cached (below). Writing a store of your own is
{doc}`creds-backends`.

(inventory-discovery)=

## Declaring instances

A backend whose source of record knows which machines form one instance (a
rig, a pod) can say so by also implementing
{class}`~otto.inventory.SupportsDiscovery`: one method,
`inventory_discovery()`, returning a {class}`~otto.inventory.Discovery`
that holds every record and the instances, each an
{class}`~otto.models.InventoryInstance`.

```python
from otto.inventory import Discovery
from otto.models import InventoryInstance


class MyInventory:
    ...

    def inventory_discovery(self) -> Discovery:
        records = {key: self.lookup(key) for key in self.list_keys()}
        rigs = self._fetch_rigs()  # {"rig-7": {"dut": ["edge-17"], "tgen": ["ixia-9"]}}
        return Discovery(
            records=records,
            instances={name: InventoryInstance(roles=roles) for name, roles in rigs.items()},
        )
```

- The capability is optional and detected by the method's presence. otto
  reads every inventory through {func}`~otto.inventory.discover_inventory`,
  which calls `inventory_discovery()` when the backend has it and otherwise
  looks up every key `list_keys()` returns. The method name is deliberately
  distinctive, so a `discover()` method of your own is never mistaken for it.
- `instances=None` (the default) means your backend has no notion of
  instances. `{}` means it has one and declares none: return `{}` when the
  upstream has an instance map that happens to be empty.
- An instance has `roles` (a role name to a list of keys) and `members`
  (keys without a role). Members are **your own keys**, never another
  inventory's name or key. A member needs no record, so an instance whose
  machines have all gone is still reported.
- Each list in an instance is sorted for you. A key repeated in one list is
  refused, and so is a key in `members` that also plays a role. One key may
  play several roles.
- `records` holds what `lookup` returns for each key: the same records, not
  a second view of them. The creds overlay merges the store's creds into each
  record exactly as its own `lookup` does, and passes instances through.

The built-in `json` backend has the capability: its `otto.inventory.v2`
document declares instances ({doc}`../configuration/inventory`).

(inventory-fingerprint-contract)=

## Opting into the snapshot cache

Whether otto may cache a backend is first the registration's to say:
`register_inventory_backend(..., snapshot_cache=False)` keeps otto from ever
wrapping it, and from asking its `fingerprint()` while it builds it. The
default is `True`. The built-in `json` backend registers `False`; the
built-in `netbox` registers `True`.

`fingerprint()` is otto's freshness question. otto asks it whenever it
validates or writes the shell-completion cache: on a TAB, on root
`otto --help`, and in the commands that record into the cache. So it must
answer from local state (a file's stat, a hash already on disk) and never
fetch or probe the network. Its answer decides whether a remote backend gets
a snapshot cache for free:

- **Return a string** and you have opted out. You are saying you can report
  freshness yourself, from local state.
- **Return `None`** and otto wraps you in a
  {class}`~otto.inventory.SnapshotCache` whenever `cache_ttl` is greater than
  zero (and your registration allows it). A snapshot younger than the TTL is
  served without calling you at all. An older one triggers one `list_keys()`
  and `lookup()` sweep and an atomic rewrite. When that sweep raises, the
  error class you raise decides whether the old snapshot is served
  ({ref}`inventory-backend-failures`). The cache supplies the fingerprint you
  could not, the snapshot's content hash, so completion caches normally.

A remote backend usually wants the cache:

```toml
[inventory]
backend = "mycmdb"
url = "https://cmdb.example.com"
cache_ttl = "24h"
```

The snapshot is written in the same document shape the `json` backend reads,
so an operator can copy one out of otto's home and point a `json` inventory
at it. In that document a `_`-prefixed key is a comment, so a record key or
instance name starting with `_` cannot be stored: otto refuses such a
discovery with {class}`~otto.inventory.InventoryDataError` before anything
is served or written, rather than lose the name on the next read.

A snapshot never holds credentials, so a backend whose own `supplies`
includes `creds` is **refused** the cache, rather than quietly losing them
for the rest of the TTL. The fix is on your side: leave `creds` out of
`supplies` and let the deployment's `[creds]` store carry them. An operator
who cannot change the backend can set `cache_ttl = "0"`. The error names
your backend and the settings file that declared it.

(inventory-backend-failures)=

### Saying why a fetch failed

When the snapshot cache wraps you and a fetch raises, the class you raise
decides whether the snapshot on disk is served in its place. otto makes the
decision, once, and shows the snapshot's age either way:

| You raise | Means | The snapshot on disk is |
| --------- | ----- | ----------------------- |
| {class}`~otto.inventory.InventoryDataError` | Bad data from the source: missing output, output that does not parse, a record missing a field you need. | Never served. |
| {class}`~otto.inventory.InventoryUnreachableError` | A transient outage: a refused connection, a timeout. | Served only while its total age is at most the `max_stale` you pass; without one, never served. |
| A plain {class}`~otto.inventory.InventoryError` | Anything else. The built-in NetBox backend raises only this. | Served at any age, with a warning. |

`max_stale` is your backend's setting. Add it to your config model as an
optional string and parse it with {func}`~otto.inventory.parse_max_stale`,
which reads the `cache_ttl` duration grammar and names `max_stale` in its
errors:

```python
from datetime import timedelta

from pydantic import ConfigDict

from otto.inventory import InventoryUnreachableError, parse_max_stale
from otto.models import OttoModel

from bench_cmdb import fetch_keys


class CmdbInventoryConfig(OttoModel):
    model_config = ConfigDict(frozen=True)

    url: str
    max_stale: str | None = None


class CmdbInventory:
    def __init__(self, *, url: str, max_stale: str | None) -> None:
        self.url = url
        self._max_stale: timedelta | None = parse_max_stale(text=max_stale)

    def list_keys(self) -> list[str]:
        try:
            return fetch_keys(self.url)
        except ConnectionError as e:
            raise InventoryUnreachableError(f"{self.url}: {e}", max_stale=self._max_stale) from e
```

```toml
[inventory]
backend = "mycmdb"
url = "https://cmdb.example.com"
cache_ttl = "24h"
max_stale = "7d"
```

Name the key exactly `max_stale`. Like `cache_ttl`, it is a key otto
interprets, whatever your backend does with it. Unlike `cache_ttl`, it is not
part of the snapshot's identity: an operator who raises it during an outage
is served the snapshot already on disk, instead of a fresh empty one. Any
other key name would move the snapshot when it changes. Never give
`max_stale` another meaning in your configuration.

## Test it

{func}`~otto.testing.assert_inventory_conforms` checks a backend against the
whole contract and raises one `AssertionError` listing every violation. The
shipped `json` backend conforms, which makes
{class}`~otto.inventory.JsonInventory` a useful reference to read alongside
this page:

```{doctest}
>>> import json, tempfile
>>> from pathlib import Path
>>> from otto.inventory import JsonInventory
>>> from otto.testing import assert_inventory_conforms
>>> with tempfile.TemporaryDirectory() as tmp:
...     path = Path(tmp) / "inventory.json"
...     _ = path.write_text(json.dumps({"dut1": {"ip": "10.0.0.5"}}))
...     assert_inventory_conforms(JsonInventory(path), expected_keys=["dut1"])
```

Call it from your own suite against a fixture:

```python
from otto.testing import assert_inventory_conforms

from bench_inventory import CsvInventory


def test_csv_inventory_conforms(tmp_path):
    path = tmp_path / "assets.csv"
    path.write_text("key,ip,site,sw_version\nedge-17,10.20.0.17,lab-east,4.2.1\n")
    assert_inventory_conforms(CsvInventory(path=path), expected_keys=["edge-17"])
```

The structural rules always run:

- the backend satisfies the `Inventory` protocol, and `label` is a non-empty
  string;
- `supplies` is a set of record fields that contains `"ip"`;
- `list_keys()` is a sorted list of strings, each of which resolves;
- `lookup` returns an equal record on a second call and never a field outside
  `supplies` (the exempt fields aside);
- an unknown key raises {class}`~otto.inventory.InventoryKeyError`;
- `fingerprint()` returns a string or `None`, and never raises.

The helper cannot see whether `fingerprint()` touches the network; that rule
is yours to keep.

`expected_keys` names keys your fixture is known to hold. Each must resolve
**and** appear in `list_keys()`, which catches a backend that answers a
lookup for a key it never lists.

If your backend implements `inventory_discovery()`
({ref}`inventory-discovery`), the helper also checks it against the rest of
your backend: discovery's record keys must equal `list_keys()`, each record
must equal what `lookup` returns for its key, and `instances` must be `None`
or a dict of {class}`~otto.models.InventoryInstance` by name. A discovery
that reads its upstream by a different route than `lookup` and drifts from
it fails here, instead of a template seeing one machine and a lab another.

### Prove a lab resolves through it

Pass a lab source as `repository` and a lab name as `lab`, and the helper
adds a **positive control**: the lab must fail to load without the inventory
and load with it, and at least one built host must carry a referenced
`inventory_ref`. It is the check a backend cannot pass by accident:

```python
from otto.examples.lab_repository import ExampleLabRepository
from otto.testing import assert_inventory_conforms

from bench_inventory import CsvInventory


def test_the_lab_resolves_through_the_inventory(tmp_path):
    path = tmp_path / "assets.csv"
    path.write_text("key,ip,site,sw_version\nedge-17,10.20.0.17,lab-east,4.2.1\n")
    creds = [{"login": "admin", "password": "admin"}]
    repository = ExampleLabRepository(
        labs={"east": [{"name": "edge", "hosts": [{"inventory": "edge-17", "creds": creds}]}]}
    )
    assert_inventory_conforms(
        CsvInventory(path=path), expected_keys=["edge-17"], repository=repository, lab="east"
    )
```

## Lab sources and the `inventory` argument

A lab source receives the process inventory on every load:
`load_lab(name, *, preferences=None, inventory=None)`, and
`list_host_summaries(*, inventory=None)` beside it
({doc}`lab-source-backends`). A lab source that builds hosts through otto's
host factory only has to pass the argument on. One that builds hosts itself
must resolve `inventory` references, or entries that reference the inventory
never get their addresses.

A lab source written before it took that argument fails in two different
ways:

- `load_lab` fails **loudly**: otto passes `inventory=` and Python raises
  `TypeError: load_lab() got an unexpected keyword argument`.
- Completion and discovery fail **silently**, and more broadly than you might
  guess. Summarising hosts is best-effort, so it never crashes a shell over
  one bad record: the `TypeError` is caught and logged at debug level, and
  the hosts stop appearing in tab completion. If the source implements
  `list_host_summaries`, the raise comes from that call and otto skips **the
  whole source**, every lab it declares. If it implements only `load_lab`,
  otto's fallback skips each lab as it loads.

The positive control above is the guard: a lab source that ignores
`inventory=` loads the lab it was supposed to fail on, and fails the
assertion.
