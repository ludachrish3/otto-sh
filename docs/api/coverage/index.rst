coverage
========

The coverage package collects code-coverage counters from instrumented
products on lab hosts (embedded targets and kernel modules included), merges
them into captures, and renders reports. It is the library behind
``otto cov get``, ``otto cov clean`` and ``otto cov report``, and behind
coverage during ``otto test``. A script imports ``get_coverage`` and
``clean_coverage`` from here, and catches the ``Coverage*Error`` classes,
which name the input or host that refused.

.. rubric:: Example

Clear the counters, run a workload, then fetch one capture per host and
product:

.. code-block:: python

   import asyncio
   from pathlib import Path

   import otto
   from otto.coverage import CoverageInputError, clean_coverage, get_coverage


   async def main() -> None:
       async with otto.open_context(lab="my_lab") as ctx:
           cleaned = await clean_coverage()
           if not cleaned.ok:
               raise SystemExit([f.reason for f in cleaned.failed])

           await ctx.run_on_all_hosts("/opt/app/bin/selftest", timeout=300.0)

           try:
               report = await get_coverage(output_dir=Path("cov/selftest"))
           except CoverageInputError as e:
               raise SystemExit(str(e)) from e
           print(f"{len(report.captures)} captures in {report.cov_dir}")


   asyncio.run(main())

.. rubric:: See also

- :doc:`../../setup/coverage`: set a project up for coverage.
- :doc:`../../cli/cov/index`: ``otto cov`` and the coverage workflow.
- :doc:`../../cli/cov/during-tests`: coverage during ``otto test``.
- :doc:`../../extend/python-library`: coverage from a script.

.. automodule:: otto.coverage
