otto
====

The package root re-exports the names a script, a test or an instruction
reaches for first, so ``from otto import get_host`` works without knowing
where ``get_host`` lives. Start here when you write a script against a lab or
a project's ``init`` module; each name is documented at its home, and the list
below links there.

.. rubric:: Example

Open a run on the lab ``bench``, run a command on one host and then on every
host at once:

.. code-block:: python

   import asyncio

   import otto


   async def main() -> None:
       async with otto.open_context(lab="bench"):
           router = otto.get_host("router1")
           print((await router.run("uname -r")).only.output)

           results = await otto.run_on_all_hosts("uptime", timeout=10.0)
           for host_id, outcome in sorted(results.items()):
               ok = not isinstance(outcome, BaseException) and outcome.is_ok
               print(f"{host_id}: {'ok' if ok else 'failed'}")


   asyncio.run(main())

.. rubric:: See also

- :doc:`../extend/python-library`: drive otto from your own script.
- :doc:`../setup/writing-instructions` and :doc:`../setup/writing-tests`:
  the decorators and helpers a project uses.
- :doc:`stability`: what "public" promises before 1.0.

.. automodule:: otto
