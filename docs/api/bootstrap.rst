bootstrap
=========

Bootstrapping discovers the projects under the run's search path and imports
every module each project lists under ``init``, which is where instructions,
CLI commands, options classes and backends register themselves. It runs once
per process; later calls return the cached result.
:func:`otto.open_context <otto.context.open_context>` calls it for you, so a
script imports from here only when it builds a run by hand or needs the
project list before a lab is loaded.

.. rubric:: Example

Load the projects and list them in dependency order:

.. code-block:: python

   from otto.bootstrap import bootstrap, get_ordered_projects

   result = bootstrap()

   # A project file that failed to import is reported here, not raised.
   for error in result.errors:
       print("error:", error)
   for warning in result.warnings:
       print("warning:", warning.message)

   for project in get_ordered_projects():
       print(f"{project.name} {project.version} at {project.root}")

.. rubric:: See also

- :doc:`../extend/python-library`: "What importing otto does" explains when
  bootstrapping happens.
- :doc:`../configuration/settings`: the ``init``, ``libs`` and
  dependency fields a project declares.
- :doc:`../cli/projects`: how otto finds projects.

.. automodule:: otto.bootstrap
