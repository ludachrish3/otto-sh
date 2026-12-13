inventory internals
===================

The join
--------

.. automodule:: otto.inventory.resolve
   :ignore-module-all:

What the settings declare
-------------------------

The one reading of a settings file's inventory tables. A command that builds
no inventory asks here whether one is declared, and loads nothing that
building one needs.

.. automodule:: otto.inventory.declarations
   :ignore-module-all:

Configuration
-------------

.. automodule:: otto.inventory.config
   :ignore-module-all:

The inventory view
------------------

.. automodule:: otto.inventory.view
   :ignore-module-all:

The backend contract
--------------------

.. automodule:: otto.inventory.protocol
   :ignore-module-all:

Credentials
-----------

The overlay and the by-login merge; the store itself is :doc:`../creds`.

.. automodule:: otto.inventory.creds
   :ignore-module-all:

Backend registry
----------------

.. automodule:: otto.inventory.registry
   :ignore-module-all:

The json backend
----------------

.. automodule:: otto.inventory.json_backend
   :ignore-module-all:

The netbox backend
------------------

.. automodule:: otto.inventory.netbox
   :ignore-module-all:

The stage-1 document
--------------------

.. automodule:: otto.inventory.snapshot
   :ignore-module-all:

The snapshot cache
------------------

.. automodule:: otto.inventory.cache
   :ignore-module-all:

The doctor
----------

.. automodule:: otto.inventory.doctor
   :ignore-module-all:

Exceptions
----------

.. automodule:: otto.inventory.errors
   :ignore-module-all:
