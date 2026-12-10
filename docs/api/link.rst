Link
====

The ``otto.link`` package models the connectivity between lab hosts as one
``Link`` type, whether the link comes from an SSH or Telnet hop or from a
route declared in ``lab.json``. It is also the library behind ``otto link``:
impair a link with NetEm delay, loss or a rate limit, read back what is
applied, repair it, and check that the link behaves as configured. Test
authors import ``impair_link`` and ``repair_link`` from here; a project that
impairs links with a tool other than NetEm implements ``LinkImpairer`` and
registers it with ``register_impairer``.

A link is a topology *edge*, the route that exists. The live tunnels built
over it belong to :doc:`tunnel`.

.. rubric:: Example

Add 50 ms of delay and 1% loss to the link ``edge`` for one test, and always
repair it afterwards:

.. code-block:: python

   from otto.lab import get_lab
   from otto.link import ImpairmentParams, impair_link, repair_link


   async def test_sync_survives_a_slow_link():
       lab = get_lab()
       report = await impair_link(
           lab, ident="edge", params=ImpairmentParams(delay_ms=50.0, loss_pct=1.0), expire=600
       )
       try:
           for applied in report.applied:
               print(applied.placement.host_id, applied.placement.netdev, applied.params.describe())
           ...  # exercise the system over the impaired link
       finally:
           await repair_link(lab, ident="edge")

``expire=600`` also removes the impairment after ten minutes if the test never
reaches its ``finally``.

.. rubric:: See also

- :doc:`../cli/link/index`: ``otto link`` and which hosts it impairs.
- :doc:`../extend/network-api`: the link and tunnel Python API in depth,
  port-scoped impairment and custom impairers.
- :doc:`../configuration/lab/links`: declaring links in lab data.
- :doc:`../cli/link/check`: what ``otto link check`` proves.

.. automodule:: otto.link
   :members:
