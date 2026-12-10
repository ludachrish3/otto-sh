examples
========

Reference implementations of otto's extension points: small, dependency-free
samples you can copy as the starting point for your own. Each one satisfies
its interface's contract, and otto's own test suite checks that it does. They
are importable, so you can also register one as it is to try an extension
point before you write your own.

======================================  ==============================================
Module                                  Shows how to write
======================================  ==============================================
``otto.examples.lab_repository``        a lab-source backend
``otto.examples.reservations``          a reservation backend, with both optional
                                        capabilities
``otto.examples.reservations_cli``      a CLI of your own over the reservation library
``otto.examples.app_shell``             application shells and ``Parsed`` models
``otto.examples.login_proxy``           a login proxy
``otto.examples.session_setup``         session-setup hooks
``otto.examples.monitor``               a monitor metric parser
``otto.examples.options``               options classes
======================================  ==============================================

.. rubric:: Example

Register two samples from an ``init`` module, then select them in
``.otto/settings.toml`` with ``backend = "example"`` under
``[[lab.sources]]`` and ``[reservations]``:

.. code-block:: python

   # libs/try_examples.py, imported from an init module
   from otto.examples.lab_repository import ExampleLabSourceConfig, example_lab_source
   from otto.examples.monitor import UptimeParser
   from otto.examples.reservations import ExampleReservationConfig, example_reservations
   from otto.labs import register_lab_repository
   from otto.monitor.parsers import register_parsers
   from otto.reservations import register_reservation_backend

   register_lab_repository("example", config=ExampleLabSourceConfig, factory=example_lab_source)
   register_reservation_backend("example", config=ExampleReservationConfig, factory=example_reservations)
   register_parsers([UptimeParser()])

.. rubric:: See also

- :doc:`../extend/index`: every extension point and its guide.
- :doc:`testing`: the conformance helpers that check each sample.

.. automodule:: otto.examples.lab_repository

.. automodule:: otto.examples.reservations

.. automodule:: otto.examples.app_shell

.. automodule:: otto.examples.login_proxy

.. automodule:: otto.examples.monitor

.. automodule:: otto.examples.options
   :exclude-members: device_type, lab_env, retries, firmware, check_interfaces

.. automodule:: otto.examples.reservations_cli

.. automodule:: otto.examples.session_setup
