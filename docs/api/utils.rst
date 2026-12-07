utils
=====

General-purpose names used across otto's API. ``Status`` is the outcome enum
every result carries (``Success``, ``Failed``, ``Error``, ``Unstable``,
``Skipped``, ``NotRun``). ``cli_exposed`` turns a method of a custom host
class into an ``otto host`` verb, with ``Arg`` and ``Opt`` describing its
positional arguments and options and ``Exclude`` hiding a parameter from the
command line.

.. rubric:: Example

Add an ``otto host <id> set-fans <profile>`` verb to a custom host class:

.. code-block:: python

   from typing import Annotated, Literal

   from otto.host import UnixHost, is_dry_run
   from otto.result import Result
   from otto.utils import Arg, Opt, Status, cli_exposed


   class AcmeGatewayHost(UnixHost):
       @cli_exposed(help_="Set the gateway's fan profile.", dry_run_preview=True)
       async def set_fans(
           self,
           profile: Annotated[Literal["quiet", "balanced", "max"], Arg(help="The fan profile.")],
           *,
           persist: Annotated[bool, Opt(help="Keep the profile across reboots.")] = False,
       ) -> Result:
           cmd = f"acmectl fans set {profile}" + (" --persist" if persist else "")
           if is_dry_run():
               return Result(status=Status.NotRun, msg=f"[DRY RUN] would run: {cmd}")
           return (await self.run(cmd, sudo=True)).only

.. rubric:: See also

- :doc:`../extend/cli-exposed-verbs`: exposing host methods as ``otto host``
  verbs.
- :doc:`../extend/custom-host-classes`: the host class around them.

.. automodule:: otto.utils
