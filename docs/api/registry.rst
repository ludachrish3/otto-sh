registry
========

The registry engine behind every otto extension point: host classes,
terminal and transfer backends, lab sources, inventories, creds stores,
reservation backends, CLI commands and the rest. Each point keeps its own
``register_*`` function; this namespace holds the rules they share and the
types a backend author meets. ``Ref`` names a class or factory as a
``"module:attribute"`` string that otto imports only when it is first needed.
``Configured`` is what a configured backend's factory receives. A name already
taken raises ``DuplicateRegistration``, naming both registering modules,
unless you pass ``overwrite=True``.

.. rubric:: Example

Register lazily with a ``Ref``, and replace a registration on purpose:

.. code-block:: python

   # in an init module
   from otto.host.command_frame import register_command_frame
   from otto.host.session_setup import register_session_setup
   from otto.registry import DuplicateRegistration, Ref

   # Nothing is imported until a host selects "provision-app" or "fish".
   register_session_setup("provision-app", Ref(target="acme_otto.setup:provision_app"))
   register_command_frame("fish", Ref(target="acme_otto.frames:FishFrame"))

   try:
       register_command_frame("fish", Ref(target="acme_otto.frames:FishFrameV2"))
   except DuplicateRegistration as e:
       print(e)  # command frame 'fish' is already registered by ...

   register_command_frame("fish", Ref(target="acme_otto.frames:FishFrameV2"), overwrite=True)

.. rubric:: See also

- :doc:`../extend/extending-backends`: registration rules and configured
  backends.
- :doc:`../extend/index`: every extension point.

.. automodule:: otto.registry
