host.options
============

The connection and transfer options classes: one per protocol (SSH, Telnet,
SFTP, SCP, FTP, netcat, SNMP) plus the reboot timing. Lab data fills them from
a host's ``ssh_options``, ``scp_options`` and similar fields; a test or script
imports them to change a setting for one call, and a host-class author reads
them from the host. Each override replaces the whole field on a copy of the
host, so the lab's own host is left unchanged.

.. rubric:: Example

Reach a host through a non-default SSH port with a short timeout, and copy
files over SCP one at a time:

.. code-block:: python

   from otto.host.options import ScpOptions, SshOptions
   from otto.lab import get_host


   async def test_firmware_upload_over_forwarded_port():
       router = get_host(
           "router1",
           ssh_options=SshOptions(port=2222, connect_timeout=5.0),
           transfer="scp",
           scp_options=ScpOptions(preserve=True, max_concurrent_transfers=1),
       )
       assert (await router.exec("uname -m")).is_ok

The same settings in lab data:

.. code-block:: json

   {
     "ssh_options": {"port": 2222, "connect_timeout": 5.0},
     "transfer": "scp",
     "scp_options": {"preserve": true, "max_concurrent_transfers": 1}
   }

.. rubric:: See also

- :doc:`../../configuration/host-options`: every field of every options
  class, with lab-data examples.
- :doc:`../../extend/connection-options`: per-call overrides from tests and
  scripts.

.. automodule:: otto.host.options
