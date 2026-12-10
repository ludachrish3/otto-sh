lab
===

The lab and its hosts: load a lab, select hosts from the active one, and run
a coroutine across them. Test and instruction authors import ``get_host``,
``all_hosts`` and ``do_for_all_hosts`` from here; a script that works without
a run context uses ``load_lab`` to read a lab directly.

.. rubric:: Example

A test that checks every router in the lab concurrently, then looks at one
host on its own:

.. code-block:: python

   from otto.lab import all_hosts, do_for_all_hosts, get_host


   async def free_flash(host) -> int:
       out = (await host.run("df --output=avail /flash | tail -1")).only.output
       return int(out.strip())


   async def test_routers_have_flash_space():
       routers = [host.id for host in all_hosts(filter=lambda h: h.id.startswith("router"))]
       assert routers, "the lab has no routers"

       free = await do_for_all_hosts(free_flash, filter=lambda h: h.id in routers)
       assert all(isinstance(kb, int) and kb > 10_000 for kb in free.values()), free

       assert (await get_host("router1").run("true")).is_ok

.. rubric:: See also

- :doc:`../setup/selecting-hosts`: ``filter=``, ``pattern=`` and the other
  ways to pick hosts.
- :doc:`../extend/async-patterns`: running work across hosts concurrently.
- :doc:`../extend/python-library`: the lab in a script.

.. automodule:: otto.lab
