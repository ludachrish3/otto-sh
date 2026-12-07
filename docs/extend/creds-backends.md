# Creds-store backends

*Reference.*

Write a creds store that hands otto a machine's logins from a vault, a
secrets manager or a team database, then register it and prove it with the
conformance helper. To keep credentials in a JSON file with the built-in
store, see {doc}`../configuration/inventory`.

otto reads credentials through a **creds store**: a small read-only class
that answers "which logins does the machine with this inventory key accept?"
with the same `creds` entries a lab file spells. One store ships with otto,
the `json` file ({ref}`credentials-layered`); anything else is a store you
register from your own project.

## When you need one

Write a creds store when your device passwords live somewhere other than a
file otto can read: HashiCorp Vault, a cloud secrets manager, a password
database your team already runs. otto then fetches each machine's logins
when it needs them, instead of you copying them into a file.

A creds store is keyed by **inventory key**: the name an inventory record is
filed under ({doc}`../configuration/inventory`). So a store only serves
hosts that reference an inventory, and a `[creds]` table without an
`[inventory]` table is an error. If your passwords already come back with
your inventory records, you need no store at all.

## The interface

A store satisfies the {class}`~otto.creds.CredsStore` protocol: one
attribute and three methods, all read-only. otto never writes to a store.

| Member | Contract |
| ------ | -------- |
| `label` | A non-empty string naming the store in provenance and errors, for example `json:/home/me/lab_data/creds.json`. A lookup failure names the file or source path itself, so a reader can find it without decoding the label: the built-in `json` store's errors all read `<path>: <reason>`. |
| `lookup(key)` | A `list` of {class}`~otto.models.CredSpec` for the inventory key. Return `[]` when the store holds none for it, never `None` and never a raise. Raise {class}`~otto.creds.CredsError` only when the store cannot answer at all (an unreadable file, an unreachable service). No two entries under one key may share an {ref}`identity <cred-protocols>` (login plus `protocols` scope), and a second call must return an equal list. |
| `list_keys()` | Every key the store holds, sorted, or `None` when the store cannot enumerate (a vault that hands out a secret by name but lists nothing). Never return `[]` to mean "cannot say": the doctor's orphan check reads `[]` as "no orphans". Never raise. |
| `fingerprint()` | A string that changes whenever the entries may have, or `None` for "not cacheable". otto folds it into the inventory's own fingerprint, so a rotated password invalidates shell completion the way an edited inventory does. Answer from local state only, and never fetch or probe the network. Never raise: a store that cannot answer from local state returns `None`. |

Optionally, also implement {class}`~otto.inventory.SupportsStatPaths`: a
`stat_paths()` method returning the files your fingerprint is derived from.
Shell completion then revalidates your store with `os.stat` alone, and the
doctor checks those files' permissions.

Two rules are easy to miss:

- **Construction does no I/O.** No socket, no file read, no environment
  variable that must be set. The first `lookup` does the work, so a lab with
  no referenced entry never touches the store.
- **Return whole entries, not bare passwords.** A `CredSpec` has the same
  fields as a lab file's `creds` entry: `login`, `password`, and optionally
  `proxy`, `via`, `params` and `protocols`. Most stores know only logins and
  passwords, and that is enough: the lab file adds routes on top
  ({ref}`credentials-layered`). Set `protocols` when your source of record
  knows a login is for one service only; it travels through the merge as
  part of the entry's identity.

## How otto uses a store

otto wraps the selected inventory in a creds overlay. For each host that
references an inventory key, it merges the store's entries **under** the
inventory record's own `creds`, and the lab file's entries over both,
matching entries by identity. A store therefore never overrides a password
the record or the lab file states; it fills in what they leave out. The full
layering rules are in {ref}`credentials-layered`.

## Example: a directory of credential files

This store reads one JSON file per inventory key from a directory, the way
a password manager's export or a mounted secrets volume often looks:

```text
/run/secrets/lab/
├── carrot-b1.json     {"admin": "s3cret", "operator": "op-pass"}
└── carrot-b2.json     {"admin": "other"}
```

```python
# libs/bench_creds.py
import json
from pathlib import Path

from otto.creds import CredsError
from otto.models import CredSpec


class SecretsDirStore:
    """Credentials from one JSON file per inventory key: {"login": "password", ...}."""

    def __init__(self, *, root: Path) -> None:
        self.root = root  # no I/O here: nothing is read until the first lookup
        self.label = f"secrets-dir:{root}"

    def _file(self, key: str) -> Path:
        return self.root / f"{key}.json"

    def lookup(self, key: str) -> list[CredSpec]:
        path = self._file(key)
        if not path.exists():
            return []
        try:
            logins = json.loads(path.read_text())
        except (OSError, ValueError) as e:
            raise CredsError(f"{path}: cannot read: {type(e).__name__}") from e
        return [CredSpec(login=login, password=pw) for login, pw in sorted(logins.items())]

    def list_keys(self) -> list[str] | None:
        try:
            return sorted(p.stem for p in self.root.glob("*.json"))
        except OSError:
            return None

    def fingerprint(self) -> str | None:
        try:
            stats = [
                (p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in self.root.glob("*.json")
            ]
        except OSError:
            return None
        return repr(sorted(stats))

    def stat_paths(self) -> list[Path] | None:
        try:
            return sorted(self.root.glob("*.json"))
        except OSError:
            return None
```

The error message names the file and the kind of failure, never the file's
contents, because the contents are passwords.

A store backed by a network service has the same shape. A vault that can
hand out a secret by name but cannot list them returns `None` from
`list_keys()`, and one with no local state to fingerprint returns `None` from
`fingerprint()`:

```python
from otto.creds import CredsError
from otto.models import CredSpec


class VaultStore:
    def __init__(self, *, url: str, mount: str = "lab") -> None:
        self.url = url.rstrip("/")
        self.mount = mount
        self.label = f"vault:{self.url}/{mount}"

    def lookup(self, key: str) -> list[CredSpec]:
        try:
            secret = self._client().read(f"{self.mount}/{key}")  # the first I/O happens here
        except ConnectionError as e:
            raise CredsError(f"{self.url}: unreachable") from e
        if secret is None:
            return []
        return [CredSpec(login=login, password=pw) for login, pw in secret.items()]

    def list_keys(self) -> list[str] | None:
        return None  # this vault cannot enumerate

    def fingerprint(self) -> str | None:
        return None  # nothing local to fingerprint
```

For an HTTPS service signed by an internal certificate authority, build the
client with {func}`otto.tls.os_trust_session`; see {doc}`https-clients`.

## Register it

A creds store is a configured backend
({ref}`configured-backends`): a config model parses the `[creds]` table and
a factory builds the store from it. Register both under a bare name with
{func}`~otto.creds.register_creds_backend`, from an init module listed in
`.otto/settings.toml`:

```python
# libs/bench_creds_backend.py, listed in init = [...]
from pathlib import Path

from pydantic import ConfigDict, ValidationInfo, field_validator

from otto.creds import CredsEnv, register_creds_backend
from otto.models import OttoModel
from otto.registry import Configured

from bench_creds import SecretsDirStore


class SecretsDirConfig(OttoModel):
    model_config = ConfigDict(frozen=True)

    root: Path

    @field_validator("root", mode="after")
    @classmethod
    def _anchor(cls, value: Path, info: ValidationInfo) -> Path:
        value = value.expanduser()
        return value if value.is_absolute() else info.context["env"].anchor_dir / value


def secrets_dir(c: Configured[SecretsDirConfig, CredsEnv]) -> SecretsDirStore:
    return SecretsDirStore(root=c.config.root)


register_creds_backend("secrets-dir", config=SecretsDirConfig, factory=secrets_dir)
```

Then select it in the `[creds]` table, beside the `[inventory]` table it
serves:

```toml
[inventory]
backend = "json"
path = "~/.otto/inventory.json"

[creds]
backend = "secrets-dir"
root = "/run/secrets/lab"
```

What otto does with the table:

- **Parsing.** otto parses every key except `backend` with your config
  model, so an unknown key or a bad value fails when the table is read. The
  error names the field, the backend and the settings file, and never quotes
  the rejected value. What a config model must be is stated once, under
  {ref}`configured-backends`.
- **The environment.** The factory receives the parsed configuration as
  `c.config` and a {class}`~otto.creds.CredsEnv` as `c.env`. `anchor_dir` is
  the directory the declaration came from: the project root for a project's
  table, `~/.otto` for the user settings file. `origin` is the settings file,
  for messages.
- **Identity.** Two tables whose options parse to the same configuration name
  the same store, whichever project declared them.
- **Errors.** A factory that raises, or returns something without the
  protocol's members, fails with {class}`~otto.creds.CredsConstructionError`
  naming the settings file, the backend and the module that registered it.
  Through {func}`~otto.inventory.build_inventory`, the caller gets an
  {class}`~otto.inventory.InventoryConstructionError` instead, with the
  `CredsConstructionError` as its `__cause__`.
- **Names.** {func}`~otto.creds.register_creds_backend` refuses a duplicate
  name unless you pass `overwrite=True`. A `backend` nobody registered
  raises when otto builds the store, and the error lists the registered
  names. This is the same registry engine otto uses for inventories, lab
  sources and reservation backends; see
  {doc}`Extension points <../architecture/subsystems/extension-points>`.

## Test it

{func}`~otto.testing.assert_creds_store_conforms` checks a store against the
whole contract and raises one `AssertionError` listing every violation:

```python
import json

from otto.testing import assert_creds_store_conforms

from bench_creds import SecretsDirStore


def test_secrets_dir_store_conforms(tmp_path):
    (tmp_path / "carrot-b1.json").write_text(json.dumps({"admin": "s3cret"}))
    assert_creds_store_conforms(SecretsDirStore(root=tmp_path), known_key="carrot-b1")
```

It always checks the structural rules:

- the store satisfies the `CredsStore` protocol, and `label` is a non-empty
  string;
- `lookup` of an unknown key returns `[]`, without raising;
- `list_keys()` returns a sorted `list[str]` or `None`, without raising;
- `fingerprint()` returns a string or `None`, without raising;
- every listed key resolves to a non-empty list of `CredSpec` that repeats no
  identity, and a second lookup returns an equal list.

With `known_key`, that key must also resolve to a non-empty list and, when
the store enumerates, appear in `list_keys()`. Pass a key your fixture is
known to hold: it is what catches a store that never finds anything.
