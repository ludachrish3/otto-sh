monitor.snmp
============

SNMP metrics chart values the monitor polls over SNMP instead of running a
command, for hosts whose lab data has an ``snmp`` block. Import from this
namespace to add an OID to the set otto polls, as a ``gauge`` (charted as
read) or a ``counter`` (charted as a rate), from an ``init`` module.

.. rubric:: Example

Chart a vendor fan-speed OID on its own dashboard tab:

.. code-block:: python

   # libs/bench_snmp.py, imported from an init module
   from otto.monitor.snmp import SnmpMetric, register_snmp_metric

   register_snmp_metric(
       SnmpMetric(
           oid="1.3.6.1.4.1.99999.1.5.0",
           label="Fan Speed",
           chart="Fan",
           y_title="RPM",
           unit="rpm",
           tab="fans",
           tab_label="Fans",
       )
   )

.. rubric:: See also

- :doc:`../../extend/custom-parsers`: custom SNMP metrics beside command
  parsers.
- :doc:`../../configuration/lab/snmp`: enabling SNMP on a host.

.. automodule:: otto.monitor.snmp
