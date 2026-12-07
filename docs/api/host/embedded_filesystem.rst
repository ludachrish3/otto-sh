host.embedded_filesystem
========================

An embedded host's on-device filesystem is a typed object on the host: where
files live, the optional command that mounts the filesystem, and the shell
commands console transfers and the embedded disk metric use to read and
write files. otto ships ``none``, ``fat-ram`` and ``littlefs``, all for the
stock Zephyr ``fs`` shell. Import from this namespace to add a filesystem a
custom build has, register it, and select it with ``filesystem`` in lab data.

.. rubric:: Example

A build with NFFS mounted at ``/nffs`` and the same ``fs`` shell needs only
the class constants:

.. code-block:: python

   # myproject/otto_filesystems.py, imported from an init module
   from otto.host.embedded_filesystem import EmbeddedFileSystem, register_filesystem


   class NffsFileSystem(EmbeddedFileSystem):
       """NewtNFFS on simulated flash, mounted at /nffs."""

       type_name = "nffs"
       mount = "/nffs"
       # Mounted by zephyr,fstab at boot, so no mount_cmd is needed.


   register_filesystem("nffs", NffsFileSystem)

.. code-block:: json

   {"ip": "192.0.2.7", "os_type": "embedded", "filesystem": "nffs"}

.. rubric:: See also

- :doc:`../../extend/extending-embedded`: overriding the read, write and
  truncate commands for a shell with different syntax.
- :doc:`../../cli/host/embedded`: embedded hosts from the command line.
- :doc:`../../configuration/lab/hops-and-embedded`: the embedded lab-data
  fields.

.. automodule:: otto.host.embedded_filesystem
   :members:
   :member-order: bysource
