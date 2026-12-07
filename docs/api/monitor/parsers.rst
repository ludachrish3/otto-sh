monitor.parsers
===============

A *metric parser* turns the output of one command run on a host into chart
points on the monitor dashboard. otto's built-in parsers (CPU, memory, disk,
load, network) are in ``DEFAULT_PARSERS``, keyed by the command each runs.
Import from this namespace to write a parser and register it for every host
with ``register_parsers`` or for some hosts with ``register_host_parsers``,
from an ``init`` module.

.. rubric:: Example

Chart a host's uptime from ``/proc/uptime`` on every monitored host:

.. code-block:: python

   # libs/bench_metrics.py, imported from an init module
   from otto.monitor.parsers import MetricDataPoint, MetricParser, ParseContext, register_parsers


   class UptimeParser(MetricParser):
       command = "cat /proc/uptime"
       chart = "Uptime"
       y_title = "Uptime"
       unit = "s"

       def parse(self, output: str, *, ctx: ParseContext) -> dict[str, MetricDataPoint]:
           try:
               return {"Uptime": MetricDataPoint(float(output.split()[0]))}
           except (IndexError, ValueError):
               return {}  # the series skips this tick


   register_parsers([UptimeParser()])

.. rubric:: See also

- :doc:`../../extend/custom-parsers`: parsers for some hosts, collection
  intervals, parser health and custom chart descriptors.
- :doc:`../../cli/monitor/metrics`: the built-in metrics and log-sourced data.
- :doc:`../../cli/monitor/index`: ``otto monitor``.

.. automodule:: otto.monitor.parsers
