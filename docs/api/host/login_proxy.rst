host.login_proxy
================

A *login proxy* is an async function that becomes a user who cannot log in
directly, such as a service account with no login shell, after otto has
logged in as an account that can. ``creds`` entries in lab data name one with
``proxy``. otto ships ``su`` (the default); import from this namespace to
register your own, such as ``sudo -u`` or entering a container. A proxy only
sends the switch; otto answers the password prompt a proxy declares with
``prompt=``.

.. rubric:: Example

Register a proxy that enters a container, from an ``init`` module:

.. code-block:: python

   # libs/bench_proxies.py, imported from an init module
   from otto.host.login_proxy import ProxyContext, ProxyIO, register_login_proxy


   async def enter_container(io: ProxyIO, ctx: ProxyContext) -> None:
       container = ctx.target.params["container"]
       await io.send(f"docker exec -it {container} sh\n")


   register_login_proxy("docker-shell", enter_container)

Then select it on a ``creds`` entry. ``via`` names the account to log in as
first, and ``params`` reach the proxy as ``ctx.target.params``:

.. code-block:: json

   {
     "ip": "192.0.2.20",
     "creds": [
       {"login": "admin", "password": "hunter2"},
       {"login": "appuser", "proxy": "docker-shell", "via": "admin",
        "params": {"container": "app1"}}
     ]
   }

.. rubric:: See also

- :doc:`../../extend/extending-backends`: the proxy contract, the built-in
  ``su`` proxy and password handling.
- :doc:`../../configuration/host-sources`: the full ``creds`` reference.

.. automodule:: otto.host.login_proxy
