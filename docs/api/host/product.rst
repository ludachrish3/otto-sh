host.product
============

A *product* is something your project installs on a host: an artifact otto
stages and then installs, checks and uninstalls under ``otto run install``,
``uninstall`` and ``status``. Most projects declare products in
``[[products]]`` in ``.otto/settings.toml``; import from this namespace when a
product needs Python: a ``Product`` subclass with its own ``install``, a new
product kind for ``[[products]]``, or a *provider* function that computes a
host's products from its lab data.

.. rubric:: Example

Give every unix host a ``ShellProduct`` for the run's variant, from a provider
registered in an ``init`` module:

.. code-block:: python

   # libs/bench_products.py, imported from an init module
   from pathlib import Path

   from otto.context import variant
   from otto.host import Host
   from otto.host.product import Product, ShellProduct, register_product_provider

   ROOT = Path(__file__).resolve().parents[1]


   def agent_for(host: Host) -> list[Product] | None:
       if host.os_type != "unix":
           return None  # no products from this provider
       build = ROOT / ("build/agent-field" if variant() == "field" else "build/agent-debug")
       return [
           ShellProduct(
               name="agent",
               artifact=build,
               stage_dir=Path("/opt/agent"),
               install_cmd=f"/opt/agent/{build.name} --install",
               check_cmd=f"test -x /opt/agent/{build.name}",
           )
       ]


   register_product_provider(agent_for)

.. rubric:: See also

- :doc:`../../setup/defining-products-and-tools`: declare products in
  ``settings.toml``.
- :doc:`../../extend/product-providers`: providers, ownership and product
  classes.
- :doc:`../../configuration/declared-products-tools`: the ``[[products]]``
  reference and custom kinds.
- :doc:`../../cli/run/defaults`: the ``install``, ``uninstall`` and
  ``status`` instructions that use them.

.. automodule:: otto.host.product
