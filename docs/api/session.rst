session
=======

The session package holds the steps a run is assembled from: choosing which
projects take part (``select_projects``), building the lab with every
project's host preferences applied (``build_lab``), and installing otto's
logging the way the CLI does (``install_logging``). :func:`otto.open_context
<otto.context.open_context>` runs these steps for you; import them directly
when a script or a CLI of your own builds a run by hand.

.. rubric:: Example

Build a lab and a run context without ``open_context``:

.. code-block:: python

   import asyncio

   from otto.bootstrap import bootstrap
   from otto.context import OttoContext, RunPolicy, reset_context, set_context
   from otto.session import build_lab, install_logging


   async def main() -> None:
       install_logging(log_level="INFO")
       lab = build_lab(bootstrap().projects, labs=["bench"])
       ctx = OttoContext(lab=lab, policy=RunPolicy(dry_run=False))
       token = set_context(ctx)
       try:
           print((await ctx.get_host("router1").run("uptime")).only.output)
       finally:
           try:
               await ctx.sweep_loop(asyncio.get_running_loop(), label="my script")
           finally:
               reset_context(token)


   asyncio.run(main())

.. rubric:: See also

- :doc:`../extend/python-library`: what ``open_context`` runs in which order,
  and the lower-level primitives.
- :doc:`../cli/projects`: which projects take part in a run.

.. automodule:: otto.session
   :members:
   :imported-members:
