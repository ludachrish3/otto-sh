project
=======

The project package is the layer between a project's products and a one-line
``otto run install``. :class:`otto.project.ProjectActions` is what one
project does to the lab: otto's defaults for the products and dev tools the
project owns, or the subclass the project registered with
:func:`otto.project.register_project_actions` to change a step. The
module-level functions (``install``, ``uninstall``, ``status``,
``ensure_installed`` and the rest) run those actions across every configured
project in dependency order, together with the host-wide steps that belong
to no project. The options classes an override takes (``InstallOptions`` and
its six siblings) are exported here too.

.. rubric:: Example

Stop a service before the default uninstall runs, with a flag of its own:

.. code-block:: python

   # in an init module
   from typing import Annotated

   import typer

   from otto import options
   from otto.instructions import instruction
   from otto.project import ProjectActions, UninstallOptions, register_project_actions
   from otto.result import Result


   @options
   class WidgetUninstallOpts(UninstallOptions):
       stop_timeout: Annotated[int, typer.Option(help="Seconds to wait for widgetd to stop.")] = 30


   @register_project_actions
   class WidgetActions(ProjectActions):
       @instruction(options=WidgetUninstallOpts)
       async def uninstall(self, opts: WidgetUninstallOpts) -> Result:
           for host in self.ctx.all_hosts():
               await host.run(f"timeout {opts.stop_timeout} systemctl stop widgetd", sudo=True)
           return await super().uninstall(opts)

From a script, bring the lab to the installed state, doing only the work its
current state needs:

.. code-block:: python

   import asyncio

   import otto
   from otto.project import ensure_installed, status


   async def main() -> None:
       async with otto.open_context(lab="bench"):
           result = await ensure_installed()
           print(result.status, result.msg)
           print((await status()).overall)


   asyncio.run(main())

.. rubric:: See also

- :doc:`../cli/run/defaults`: the project instructions, with their flag
  tables.
- :doc:`../setup/project-instructions` and
  :doc:`../setup/customizing-project-instructions`: using and overriding
  them.
- :doc:`../setup/defining-products-and-tools`: declaring what they install.

.. Each field's rendered annotation is ``Annotated[bool, <OptionInfo object
   at 0x...>]`` -- an address-bearing repr no cross-reference can
   resolve, so the fields are excluded here; every flag's documentation home
   is the guide page's table. THE LIST MUST GROW WITH THE CLASSES: a new
   first-party options field that is not named here renders its OptionInfo
   repr and fails the docs gate under -W, in a build whose error names an
   address rather than the field that was added.

.. automodule:: otto.project
   :exclude-members: ensure, recover_partial, product_logs, debug_logs,
                     reset_impairments, remove_tunnels, require_product_logs,
                     dev, toolchain, full
