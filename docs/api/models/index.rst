models
======

Pydantic data models for otto's data: lab-data host fields and their options
(``SshOptionsSpec`` and the other ``*Spec`` classes), inventory records and
creds, settings, reservations, and monitor records and exports. A backend
author builds ``InventoryRecord`` and ``CredSpec`` values; a config model for
a configured backend subclasses ``OttoModel``, which refuses unknown keys; a
script reads a monitor export with ``MonitorExport``. Passwords are
``SecretStr`` values, so printing a model shows a mask.

.. rubric:: Example

Validate an inventory record the way an inventory backend returns one:

.. code-block:: python

   from otto.models import InventoryRecord

   record = InventoryRecord.model_validate(
       {
           "ip": "10.0.0.5",
           "site": "lab-east",
           "sw_version": "2.4.1",
           "creds": [{"login": "admin", "password": "s3cret"}],
       }
   )
   print(record.ip, record.site, record.sw_version)   # 10.0.0.5 lab-east 2.4.1
   print(record.creds[0].login, record.creds[0].password)  # admin **********

.. rubric:: See also

- :doc:`../../extend/inventory-backends` and
  :doc:`../../extend/creds-backends`: returning records and creds.
- :doc:`../../configuration/lab/host-fields`: the host fields these models
  validate.
- :doc:`../../cli/schema/index`: JSON Schemas generated from the models.

.. automodule:: otto.models
