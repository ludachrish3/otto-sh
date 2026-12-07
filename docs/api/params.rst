params
======

*Options classes* are how a project adds command-line flags and reads their
values anywhere in a run. Decorate a class with ``@options`` (a dataclass whose
fields are ``Annotated`` with ``typer.Option``), name the commands it applies
to with ``verbs=``, and read the values with ``get_options(Cls)`` from a
product, a host method, a test or an instruction. ``use_options`` sets values
for a block of Python code, the way a flag would. The most-used names are
also exported from the package root (``otto.options``, ``otto.get_options``,
``otto.use_options``).

.. rubric:: Example

A flag on every command that accepts project options, read in a helper and
set from a script:

.. code-block:: python

   from typing import Annotated

   import typer

   from otto.params import EVERY_VERB, get_options, options, use_options


   @options(verbs=EVERY_VERB)
   class Acme:
       """The acme project's options."""

       debug_level: Annotated[int, typer.Option(help="Product debug log level.")] = 0


   def agent_args() -> str:
       return f"--log-level {get_options(Acme).debug_level}"


   with use_options(Acme(debug_level=3)):
       assert agent_args() == "--log-level 3"

With the class in an ``init`` module, ``otto --lab bench run install
--debug-level 3`` sets the same value.

.. rubric:: See also

- :doc:`../setup/options-classes`: options classes step by step.
- :doc:`../setup/options-advanced`: verbs, collisions, validation and reading
  values outside a command.

.. automodule:: otto.params
