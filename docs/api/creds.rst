creds
=====

The creds package supplies logins and passwords by inventory key, from a
store selected by ``[creds]`` in ``~/.otto/settings.toml`` or a project's
override. The inventory wraps the selected store in
:class:`otto.inventory.CredsOverlay`, which merges the store's entries into
each inventory record's own, by login; a ``creds`` list in the lab file
layers over both. otto ships a JSON file store. A store author implements the
``CredsStore`` protocol (``label``, ``lookup``, ``list_keys`` and
``fingerprint``) and registers it with ``register_creds_backend``.

.. rubric:: Example

Register a store from an ``init`` module, with a config model that parses the
``[creds]`` table and a factory that builds the store from it:

.. code-block:: python

   # libs/bench_creds_backend.py, imported from an init module
   from pathlib import Path

   from pydantic import ConfigDict

   from otto.creds import CredsEnv, register_creds_backend
   from otto.models import OttoModel
   from otto.registry import Configured

   from bench_creds import SecretsDirStore  # your CredsStore implementation


   class SecretsDirConfig(OttoModel):
       model_config = ConfigDict(frozen=True)

       root: Path


   def secrets_dir(c: Configured[SecretsDirConfig, CredsEnv]) -> SecretsDirStore:
       return SecretsDirStore(root=c.config.root)


   register_creds_backend("secrets-dir", config=SecretsDirConfig, factory=secrets_dir)

Then select it in ``~/.otto/settings.toml``:

.. code-block:: toml

   [creds]
   backend = "secrets-dir"
   root = "/run/secrets/lab"

.. rubric:: See also

- :doc:`../configuration/inventory`: configuring ``[creds]`` and the merge
  rules.
- :doc:`../extend/creds-backends`: write a store, including the
  ``SecretsDirStore`` used above, and test it.

.. automodule:: otto.creds
