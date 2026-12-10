inventory
=========

The inventory package supplies the tool-agnostic half of a host (address,
interfaces, credentials, versions, location) from a backend selected by
``[inventory]`` in ``~/.otto/settings.toml`` or a project's override, and
joins it to the otto-specific host entry in ``lab.json`` with
:func:`otto.inventory.resolve_host_entry`. otto ships a JSON file backend and
a NetBox backend. A backend author implements the ``Inventory`` protocol and
registers it with ``register_inventory_backend``; a script or a test can read
an inventory directly.

.. rubric:: Example

Read one machine's record from a JSON inventory file:

.. code-block:: python

   from pathlib import Path

   from otto.inventory import InventoryKeyError, JsonInventory

   inventory = JsonInventory(path=Path("inventory.json"))
   print(inventory.label, inventory.list_keys())   # json:inventory.json ['carrot-b1']

   try:
       record = inventory.lookup("carrot-b1")
   except InventoryKeyError as e:
       raise SystemExit(str(e)) from e
   print(record.ip, record.site, record.rack)      # 10.10.200.11 hq 3

where ``inventory.json`` holds:

.. code-block:: json

   {"carrot-b1": {"ip": "10.10.200.11", "site": "hq", "rack": 3}}

.. rubric:: See also

- :doc:`../configuration/inventory`: configuration, the JSON and NetBox
  backends, and the merge rules.
- :doc:`../configuration/adopting-an-inventory`: moving a lab onto an
  inventory.
- :doc:`../extend/inventory-backends`: write a backend of your own.
- :doc:`../cli/inventory/index`: ``otto inventory``.

.. automodule:: otto.inventory
