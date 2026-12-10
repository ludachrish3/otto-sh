init
====

The ``otto.init`` package is the library behind ``otto init``: a scaffolder
(:func:`otto.init.scaffold`) that writes a new project's settings, lab data,
tests and instruction package, and a project doctor
(:func:`otto.init.check_project`) that reports, area by area, whether a
project is set up. Import from here to scaffold or check a project from a
script, such as a template repository's setup step or a CI check.

.. rubric:: Example

Scaffold a project's settings, lab data and tests into the current directory,
then check it:

.. code-block:: python

   from pathlib import Path

   from otto.init import InitConfig, check_project, scaffold, scaffold_candidates

   config = InitConfig.for_project(Path("."), name="acme")
   areas = scaffold_candidates(config.root, requested=["settings", "lab", "tests"])
   report = scaffold(config, areas=areas)
   for write in report.writes:
       print(write.outcome, write.path)        # created lab_data/lab.json ...

   doctor = check_project(config.root)
   for verdict in doctor.verdicts:
       print(f"{verdict.name:14} {verdict.state} {verdict.detail}")
   assert doctor.ok

.. rubric:: See also

- :doc:`../../cli/init`: ``otto init`` and each area it can write.
- :doc:`../../setup/index`: setting a project up for otto.

.. automodule:: otto.init
