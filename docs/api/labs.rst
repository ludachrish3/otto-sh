labs
====

The labs package reads labs and hosts from *lab sources*: the built-in
``json`` and ``jsonnet`` backends read ``lab.json`` files and Jsonnet entry
files, and a project can register a backend of its own that reads a CMDB or an
API. Each ``[[lab.sources]]`` entry
in ``.otto/settings.toml`` selects a backend by name, and
:func:`otto.labs.build_lab_sources` constructs them. A backend author
implements the ``LabRepository`` protocol and registers it with
:func:`otto.labs.register_lab_repository` from an ``init`` module. The package
also holds the lab model and loader behind the public
:class:`otto.lab.Lab` and :func:`otto.lab.load_lab`.

.. rubric:: Example

Register the shipped example backend under the name ``example``, from an
``init`` module:

.. code-block:: python

   # libs/bench_sources.py, imported from an init module
   from otto.examples.lab_repository import ExampleLabSourceConfig, example_lab_source
   from otto.labs import register_lab_repository

   register_lab_repository("example", config=ExampleLabSourceConfig, factory=example_lab_source)

Then select it in the project's ``.otto/settings.toml``:

.. code-block:: toml

   [[lab.sources]]
   backend = "example"

.. rubric:: See also

- :doc:`../extend/lab-source-backends`: write a lab-source backend.
- :doc:`../configuration/host-sources`: configure ``[[lab.sources]]``.
- :doc:`../cli/lab/index`: ``otto lab``.

.. automodule:: otto.labs
