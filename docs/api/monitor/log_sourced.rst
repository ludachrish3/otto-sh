monitor.log_sourced
===================

Log-sourced parsers read files a host already writes instead of sampling a
live counter. ``CsvMetricParser`` charts the newest rows of a CSV file, such
as a digest a cron job appends to; ``RegexLogEventParser`` turns matching log
lines into the rows of a table on its own dashboard tab. Both remember the
newest timestamp they have read, so a row is recorded once. Construct them
with the command that prints the data and register them with
:func:`otto.monitor.parsers.register_parsers` from an ``init`` module.

.. rubric:: Example

Chart a cron-written network digest, and show syslog lines as a table:

.. code-block:: python

   # libs/bench_logs.py, imported from an init module
   from otto.monitor.log_sourced import CsvMetricParser, RegexLogEventParser
   from otto.monitor.parsers import register_parsers

   SYSLOG = r"^(?P<ts>\S+) (?P<loghost>\S+) (?P<proc>[^:\[]+)(?:\[\d+\])?: (?P<message>.*)$"

   register_parsers(
       [
           CsvMetricParser(
               "cat /var/log/perf/net.csv",
               columns=["rx_kbps", "tx_kbps"],
               chart="Cron net digest",
               unit="kb/s",
               interval=60,
           ),
           RegexLogEventParser("tail -n 200 /var/log/syslog", pattern=SYSLOG, tab="syslog", tab_label="Syslog"),
       ]
   )

.. rubric:: See also

- :doc:`../../cli/monitor/metrics`: the CSV file format, timestamp formats and
  large files.

.. automodule:: otto.monitor.log_sourced
