result
======

The result types every otto operation returns.
:meth:`Host.run <otto.host.host.Host.run>` returns :class:`~otto.result.Results`,
one :class:`~otto.result.CommandResult` per command, and ``exec`` returns one
``CommandResult``. Instructions, transfers and most library calls return a
plain :class:`~otto.result.Result` (a ``status``, a ``value`` and a ``msg``).
Test and instruction authors read these; a custom verb or instruction builds a
``Result`` to report its outcome. What the fields mean is in
:doc:`../architecture/utilities/results`; what otto promises about them on
each kind of host is on :ref:`Command contracts <command-contracts>`.

.. rubric:: Example

Run two commands in one shell, look at each result, and raise on the first
failure:

.. code-block:: python

   from otto.lab import get_host
   from otto.result import HostCommandError, Result
   from otto.utils import Status


   async def check_service() -> Result:
       host = get_host("router1")
       results = await host.run(["cd /opt/app", "./bin/app --version"])
       for r in results:
           print(r.command, r.retcode, r.timed_out, r.output)
       try:
           results.raise_for_status()            # HostCommandError names the command
       except HostCommandError as e:
           return Result(status=Status.Failed, msg=str(e))
       return Result(status=Status.Success, value=results[-1].output)  # the version string

.. rubric:: See also

- :doc:`../extend/async-patterns`: every field of a command's result.
- :doc:`../extend/exec-reference`: ``exec`` and its results.
- :doc:`../setup/writing-instructions`: returning a ``Result`` from an
  instruction.

.. automodule:: otto.result
