cli.registry
============

Add a top-level command to the ``otto`` CLI from a project. Decorate an
``async def`` function with ``@cli_command()`` in an ``init`` module: a
parameter annotated ``OttoContext`` is filled in for you, and an ``options=``
class becomes one flag per field. ``register_cli_command`` registers a whole
Typer application, or a command loaded only when it is used, without a
decorator. ``CLI_COMMANDS`` is the registry both write to.

.. rubric:: Example

A lab-bound ``otto sweep`` command with a ``--count`` flag:

.. code-block:: python

   # pylib/acme_otto/commands.py, imported from an init module
   from typing import Annotated

   import typer

   from otto import OttoContext, Result, Status, options
   from otto.cli.registry import cli_command


   @options
   class SweepOptions:
       count: Annotated[int, typer.Option(help="How many hosts to sample.")] = 1


   @cli_command(options=SweepOptions)
   async def sweep(ctx: OttoContext, opts: SweepOptions) -> Result:
       """Run `true` on the first hosts of the lab and report how many answered."""
       hosts = list(ctx.all_hosts())[: opts.count]
       for host in hosts:
           await host.run("true")
       return Result(status=Status.Success, value=f"swept {len(hosts)} host(s)")

Run it with ``otto --lab bench sweep --count 3``. A command that touches no
lab is registered with ``@cli_command(lab_free=True)`` and may be a plain
``def``.

.. rubric:: See also

- :doc:`../../extend/extending-cli`: top-level commands step by step.
- :doc:`../../extend/extending-cli-reference`: every ``cli_command`` and
  ``register_cli_command`` option.

.. automodule:: otto.cli.registry
