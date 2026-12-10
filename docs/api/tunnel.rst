Tunnel
======

The ``otto.tunnel`` package builds and removes *host-resident tunnels*:
forwarding paths that run as processes on the lab hosts themselves. A client
sends to the service port at one end and the traffic comes out on the same
port at the other end, after passing through every host named in between,
over the links :doc:`link` models. Either end can start a connection. Each ``add_tunnel`` call makes
one end-to-end path, as mirrored chains of processes along its hops. Every
process carries a tag in its command line, so ``discover_tunnels`` finds the
tunnels by reading the hosts' process lists, with no state kept anywhere
else. What each process runs is a pluggable *carrier*; ``socat`` is the
default, and a project registers another with ``register_carrier``.

This is the library behind ``otto tunnel add``, ``list``, ``remove`` and
``check``. ``check_tunnel`` sends traffic through a path and reports, hop by
hop, whether it arrived (a ``TunnelCheckReport``).

.. rubric:: Example

Forward TCP port 6001 from ``test1`` to ``test2`` for a test, list what is
running, and remove it again:

.. code-block:: python

   from otto.lab import get_lab
   from otto.tunnel import add_tunnel, discover_tunnels, remove_tunnel


   async def test_traffic_through_a_tunnel():
       lab = get_lab()
       added = await add_tunnel(lab, hosts=[("test1", "eth2"), ("test2", "eth2")], port=6001)
       try:
           found = await discover_tunnels(lab)
           assert added.tunnel.id in [t.tunnel.id for t in found.tunnels]
           ...  # send traffic to test1:6001
       finally:
           await remove_tunnel(lab, tunnel_id=added.tunnel.id)

.. rubric:: See also

- :doc:`../cli/tunnel/index`: ``otto tunnel``, multi-hop chains, Docker
  endpoints and host requirements.
- :doc:`../extend/network-api`: the tunnel Python API in depth.
- :doc:`../cli/tunnel/check`: what the check proves and how to read it.

.. automodule:: otto.tunnel
   :members:
