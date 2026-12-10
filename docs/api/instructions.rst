instructions
============

An *instruction* is a command a project adds under ``otto run``: an
``async def`` function decorated with ``@instruction()`` in an ``init``
module. Its keyword parameters, or an ``options=`` class, become command-line
flags, and what it returns is reported as the command's result.
``run_instruction`` calls a registered instruction by name from Python, with
the same options handling the CLI applies.

.. rubric:: Example

An instruction that fails when a router's flash is nearly full:

.. code-block:: python

   # in an init module
   from otto.instructions import instruction
   from otto.lab import get_host
   from otto.result import Result
   from otto.utils import Status


   @instruction()
   async def check_disk() -> Result:
       """Fail when the router's flash is more than 90% full."""
       router = get_host("router1")
       out = (await router.run("df --output=pcent /flash | tail -1")).only.output
       used = int(out.strip(" %"))
       status = Status.Failed if used > 90 else Status.Success
       return Result(status=status, msg=f"flash is {used}% full")

Run it with ``otto --lab bench run check-disk``, or from a script inside a
run with ``await run_instruction(ctx, name="check-disk")``.

.. rubric:: See also

- :doc:`../setup/writing-instructions`: writing instructions, their flags and
  results.
- :doc:`../setup/running-instructions` and :doc:`../cli/run/index`:
  ``otto run``.
- :doc:`../setup/options-classes`: sharing flags between instructions.

.. automodule:: otto.instructions
