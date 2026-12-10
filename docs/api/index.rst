API reference
=============

The reference documents otto's Python API in two halves. **Public API**
documents each namespace otto declares: a name is public if and only if it is
in one of these modules' ``__all__``, and its import path survives otto's
internal reorganisations. Before 1.0 every public name is provisional, and
:doc:`stability` says what that promises. **Internals** documents the rest of
otto's modules, for contributors and for the guides that link to them to
explain behaviour. Nothing there is a promise, so import only from the public
namespaces.

Public callables take keyword arguments only, except where a page notes the
positional parameters a callable accepts (:ref:`api-calling-conventions`).
What a command's result promises (its exit code, output and timeout) on each
kind of host is on :ref:`Command contracts <command-contracts>`.

Which namespace do I need?
--------------------------

.. list-table::
   :header-rows: 1
   :widths: 55 45

   * - To
     - Import from
   * - Open a run on a lab from a script, and reach the active run
     - :doc:`otto <otto>`, :doc:`context`
   * - Get hosts and run work across them in a test or instruction
     - :doc:`lab`
   * - Read a command's result, or return one
     - :doc:`result`, :doc:`utils` (``otto.utils.Status``)
   * - Add an ``otto run`` instruction
     - :doc:`instructions`
   * - Add flags with an options class
     - :doc:`params`
   * - Add a top-level ``otto`` command
     - :doc:`cli/registry`
   * - Run tests from Python
     - :doc:`suite/index`
   * - Install, uninstall or check a project's products
     - :doc:`project`, :doc:`host/product`, :doc:`host/dev_tool`
   * - Impair links, or build tunnels between hosts
     - :doc:`link`, :doc:`tunnel`
   * - Build and deploy containers
     - :doc:`docker/index`
   * - Collect coverage, or monitor a lab
     - :doc:`coverage/index`, :doc:`monitor/index`
   * - Drive an interactive program on a host
     - :doc:`host/app_shell`
   * - Teach otto a new device type
     - :doc:`host/index`, :doc:`host/limitation`, :doc:`utils` (``cli_exposed``)
   * - Write a transfer, terminal, login-proxy or session-setup backend
     - :doc:`host/transfer`, :doc:`host/login_proxy`,
       :doc:`host/session_setup`, :doc:`host/command_frame`
   * - Read labs, inventory, creds or reservations from your own systems
     - :doc:`labs`, :doc:`inventory`, :doc:`creds`, :doc:`reservations`
   * - Prove a backend keeps its contract
     - :doc:`testing`
   * - Start from a working sample
     - :doc:`examples`
   * - Catch otto's errors
     - :doc:`errors`

.. toctree::
   :caption: Public API
   :maxdepth: 1

   stability
   otto
   lab
   config
   bootstrap
   context
   host/index
   labs
   models/index
   link
   tunnel
   docker/index
   reservations
   inventory
   creds
   monitor/index
   coverage/index
   suite/index
   project
   session
   logger
   testing
   init/index
   instructions
   result
   errors
   utils
   registry
   params
   tls
   cli/registry
   examples

.. toctree::
   :caption: Internals
   :maxdepth: 1

   internals/index
