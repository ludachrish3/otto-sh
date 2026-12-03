# Creds-store backends

*Reference.*

The contract a creds store implements to hand otto a machine's logins from a
vault, a secrets manager or a team database, and how to select and prove one.
For the `[creds]` table and how credentials merge, see
{doc}`../configuration/inventory`.

Otto reads credentials through a **creds store**: a small class that answers
"which logins does the machine with this inventory key accept?" with the same
`creds` entries a lab file spells. One ships with otto, the `json` file
({ref}`credentials-layered`); anything else is a store you register from your
own project.

## The protocol

A store satisfies {class}`~otto.creds.protocol.CredsStore`: one attribute and
three methods, all read-only. Otto never writes to a store.

| Member | Contract |
| ------ | -------- |
| `label` | Non-empty string naming this store in provenance and errors, e.g. `json:/home/me/lab_data/creds.json`. An individual lookup failure is instead prefixed by the *file or source path* itself, so a reader can find the file without decoding the label — the built-in `json` store's errors all read `<path>: <reason>`. |
| `lookup(key)` | A `list` of {class}`~otto.models.CredSpec` for the inventory key — **`[]` when the store holds none for it**, never `None`, never a raise. Raise {class}`~otto.creds.errors.CredsError` only when the store cannot answer at all. No two entries under one key may share an {ref}`identity <cred-protocols>`; the list must be equal on a second call. |
| `list_keys()` | Every key this store holds, sorted — or **`None`** if the store cannot enumerate (a vault that hands out a secret by name but lists nothing). Never an empty list standing in for "cannot say": the doctor's orphan check reads `[]` as "no orphans". Never raises: "cannot say" is `None`, not a `CredsError` — the conformance helper counts a raise here as a violation. |
| `fingerprint()` | A value that changes whenever the entries may have; `None` means "not cacheable". Folded into the inventory's own fingerprint, so a rotated password invalidates shell completion the way an edited inventory does — and, like the inventory's ({doc}`inventory-backends`), it answers from local state and never fetches or probes the network. Never raises: a store that cannot answer from local state reports `None`, the same as "not cacheable" — the conformance helper counts a raise here as a violation too. |

Optionally implement {class}`~otto.inventory.protocol.SupportsStatPaths` —
`stat_paths()` returning the files your fingerprint is derived from — and the
completion shim revalidates your store by `os.stat` alone, and the doctor
checks those files' modes.

Two rules that are easy to miss:

- **Construction does no I/O.** No socket, no file read, no environment
  variable that must be set. The first `lookup` does the work, so a lab with
  no referenced entry never touches the store.
- **Return whole entries, not passwords.** An entry may carry a route
  (`proxy`, `via`, `params`) if your source of record holds one, but it need
  not: the lab file adds routes on top ({ref}`credentials-layered`), and a
  store that knows only logins and passwords is the common case. An entry may
  carry `protocols` too, when your source of record knows a login is for one
  service only; the field passes through the merge as part of the entry's
  identity.

```python
from otto.models import CredSpec


class MyVaultStore:
    def __init__(self, *, url, mount="lab"):
        self.url = url.rstrip("/")
        self.mount = mount
        self.label = f"vault:{self.url}/{mount}"

    def lookup(self, key):
        secret = self._client().read(f"{self.mount}/{key}")  # first I/O happens here
        if secret is None:
            return []
        return [CredSpec(login=login, password=pw) for login, pw in secret.items()]

    def list_keys(self):
        return None  # this vault cannot enumerate

    def fingerprint(self):
        return None
```

## Selecting it in settings

A creds store is a *configured* backend, registered with the one wrapper
shape every configured seam shares ({ref}`configured-backends`): a config
model that parses the `[creds]` table, and a factory that builds the store
from it. Register it under a bare name from an `init` module, then select it:

```python
# my_creds.py  (listed in init = [...])
from pydantic import ConfigDict

from otto.creds import CredsEnv, register_creds_backend
from otto.models import OttoModel
from otto.registry import Configured
from my_company.vault import MyVaultStore


class MyVaultConfig(OttoModel):
    model_config = ConfigDict(frozen=True)

    url: str
    mount: str = "lab"


def my_vault(c: Configured[MyVaultConfig, CredsEnv]) -> MyVaultStore:
    return MyVaultStore(url=c.config.url, mount=c.config.mount)


register_creds_backend("vault", config=MyVaultConfig, factory=my_vault)
```

```toml
[creds]
backend = "vault"
url = "https://vault.example"
mount = "lab"
```

Otto parses every key in the table except `backend` with `MyVaultConfig`,
so an unknown key or a bad value fails when the table is read, naming the
field, the backend and the settings file (never quoting the rejected value);
what a config model must be is stated once, under {ref}`configured-backends`.
The factory receives the parsed configuration as
`c.config`, and `c.env`, a {class}`~otto.creds.CredsEnv`, carries
`anchor_dir`, the directory the declaration came from (the repository root
for a project table, `~/.otto` for the user file), and `origin`, the
settings file. Two projects whose tables parse to the same configuration name
the same store.

For an HTTPS vault signed by an internal CA, build the client with
{func}`otto.tls.os_trust_session` — see {doc}`https-clients`.

A factory that raises, or that returns something without the protocol's
members, fails with {class}`~otto.creds.CredsConstructionError` naming the
settings file, the backend and the module that registered it. Through
{func}`~otto.inventory.build_inventory`, the caller gets an
{class}`~otto.inventory.InventoryConstructionError` instead, with the
`CredsConstructionError` as its `__cause__`.

{func}`~otto.creds.register_creds_backend` refuses a duplicate name unless
you pass `overwrite=True`. A name nobody registered raises when otto builds the store, and the
error lists the registered names. This is the same named-registry mechanism otto uses for
inventories, host sources and reservation backends — see
{doc}`Extension points <../architecture/subsystems/extension-points>`.

## Proving it

```python
from otto.testing import assert_creds_store_conforms


def test_my_store_conforms():
    assert_creds_store_conforms(MyVaultStore(url="https://vault.example"), known_key="carrot-b1")
```

{func}`~otto.testing.assert_creds_store_conforms` runs every structural rule
above and, with `known_key`, the behavioural ones, and raises once listing
every violation.
