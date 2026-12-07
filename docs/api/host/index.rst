host
====

The host package is where otto talks to machines: the host classes
(``UnixHost``, ``EmbeddedHost``, ``ZephyrHost``, ``LocalHost``,
``DockerContainerHost``), their sessions, and the registries that teach otto a
new kind of device, terminal, transfer method or power controller. A test
usually gets its hosts from :mod:`otto.lab` and only needs this package for
type annotations; a project that adds a device type, a backend or a product
imports from here and from the extension namespaces listed below.

``run`` returns a :class:`~otto.result.Results` with one
:class:`~otto.result.CommandResult` per command, and ``exec`` returns one
``CommandResult`` (fields in :doc:`../../architecture/utilities/results`). What
the exit code, output and timeout promise on each kind of host is on
:ref:`Command contracts <command-contracts>`.

.. rubric:: Example

Teach otto a vendor gateway: a Linux host with its own login prompt and one
extra lab field. Register it from an ``init`` module, and select it with
``"os_type": "acme-gateway"`` in lab data:

.. code-block:: python

   # pylib/acme_otto/hosts.py, imported from an init module
   from dataclasses import dataclass

   from otto.host import ProfileFields, UnixHost, UnixHostSpec, register_host_class


   @dataclass(slots=True, kw_only=True)
   class AcmeGatewayHost(UnixHost):
       """An Acme gateway: Linux, with a fan profile set in lab data."""

       fan_profile: str = "balanced"


   class AcmeGatewaySpec(UnixHostSpec):
       fan_profile: str = "balanced"


   register_host_class(
       "acme-gateway",
       AcmeGatewayHost,
       spec=AcmeGatewaySpec,
       profile=ProfileFields(login_prompt=r"(?i)acme login: ?$"),
   )

.. rubric:: See also

- :doc:`../../extend/custom-host-classes`: host classes and code profiles in
  full.
- :doc:`../../extend/extending-backends`: terminal, transfer, login-proxy,
  session-setup and power backends.
- :doc:`../../cli/host/index`: the ``otto host`` verbs these classes power.
- :doc:`../../configuration/lab/host-fields`: the lab-data fields of a host.

.. toctree::

   transfer
   options
   command_frame
   limitation
   login_proxy
   session_setup
   app_shell
   embedded_filesystem
   product
   dev_tool

.. automodule:: otto.host
