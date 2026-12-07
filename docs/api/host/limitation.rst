host.limitation
===============

A ``Limitation`` records, in data, where otto's behaviour on one host family,
command frame or session falls short of a behaviour promise, such as exact
command output or ``sudo=`` support, and why. A host-class or frame author
imports it to declare what a device cannot do; otto prints each declaration
on the command contract pages. A limitation is checked when it is built: a
``kind`` other than ``"device"`` or ``"library"``, or an empty ``affects``,
``reason`` or ``measured_on``, raises ``ValueError``.

.. rubric:: Example

Declare that a device's shell has no privilege levels, and refuse ``sudo=``
on its host class:

.. code-block:: python

   import dataclasses
   from dataclasses import dataclass

   from otto.host import EmbeddedHost, OptionSupport
   from otto.host.limitation import Limitation

   NO_SUDO = Limitation(
       kind="device",
       affects="`sudo=` on `run` and `exec`",
       reason="The Acme RTOS shell has no privilege levels.",
       measured_on=["2026-11-18, acme-rtos 1.2: `sudo` answers `command not found`"],
   )


   @dataclass(slots=True, kw_only=True)
   class AcmeRtosHost(EmbeddedHost):
       capabilities = dataclasses.replace(
           EmbeddedHost.capabilities, sudo=OptionSupport.refused(limitation=NO_SUDO)
       )

.. rubric:: See also

- :doc:`../../extend/custom-host-classes`: declaring what a host class
  refuses.
- :ref:`Command contracts <command-contracts>`: the promises and their
  declared exceptions.

.. automodule:: otto.host.limitation
