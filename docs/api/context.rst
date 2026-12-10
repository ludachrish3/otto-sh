context
=======

A *run context* is one run's lab, policy (dry run, command logging) and
active projects. ``open_context`` opens one; ``get_context`` and
``try_get_context`` reach the active one from anywhere inside it, such as a
product's install hook or a helper a test calls. ``variant()`` says whether
the run deploys debug or field builds. The most-used names are also exported
from the package root as ``otto.open_context``, ``otto.get_context`` and
``otto.try_get_context``.

.. rubric:: Example

A helper that works inside any run, and respects a dry run:

.. code-block:: python

   from otto.context import get_context, try_get_context, variant


   async def restart_agents() -> list[str]:
       ctx = get_context()  # raises outside a run; try_get_context() returns None
       service = "agent-debug" if variant() == "debug" else "agent"
       restarted = []
       for host in ctx.all_hosts():
           if ctx.dry_run:
               print(f"[dry run] would restart {service} on {host.id}")
               continue
           (await host.run(f"systemctl restart {service}", sudo=True)).raise_for_status()
           restarted.append(host.id)
       return restarted


   def in_a_run() -> bool:
       return try_get_context() is not None

.. rubric:: See also

- :doc:`../extend/python-library`: what ``open_context`` does, and building a
  context by hand.
- :doc:`../extend/dry-run-contract`: what a dry run promises.
- :doc:`../cli/dry-run`: ``--dry-run`` on the command line.

.. automodule:: otto.context
   :members:
   :imported-members:
