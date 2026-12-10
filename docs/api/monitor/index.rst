monitor
=======

The monitor package collects live performance metrics from lab hosts and
serves them on an interactive web dashboard, and it opens a saved capture for
review. ``otto monitor`` and ``otto test --monitor`` are built on it; a script
imports from here to monitor a lab from its own code, and a project adds
metrics through the extension namespaces listed below.

.. rubric:: Example

Serve a live dashboard for every router on port 8080 until the server is
stopped, and keep the samples in an archive you can review later with
``otto monitor bench.db``:

.. code-block:: python

   import asyncio
   from pathlib import Path

   import otto
   from otto.monitor import NoMonitorableHostsError, run_live


   async def main() -> None:
       async with otto.open_context(lab="bench"):
           try:
               report = await run_live(hosts="router.*", interval=10.0, db=Path("bench.db"), port=8080)
           except NoMonitorableHostsError as e:
               raise SystemExit(str(e)) from e
       print(f"session {report.session_id}: {len(report.hosts)} hosts, saved to {report.db}")


   asyncio.run(main())

.. rubric:: See also

- :doc:`../../cli/monitor/index`: ``otto monitor``, live and in review.
- :doc:`../../cli/monitor/metrics`: what is collected.
- :doc:`../../setup/test-recipes`: monitoring from a test.

.. toctree::

   parsers
   snmp
   log_sourced

.. automodule:: otto.monitor
