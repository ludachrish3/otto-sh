host.dev_tool
=============

A *dev tool* is a helper your project installs on hosts for testing or
debugging, not as part of what it ships: a trace script, a coverage helper, a
kernel module. otto installs them under ``otto run install-tools`` and removes
them under ``uninstall-tools``. Declare them in ``[[dev_tools]]`` in
``.otto/settings.toml``, or import from this namespace to compute them in a
provider function or add a dev-tool kind of your own.

.. rubric:: Example

Give every unix host a shell-script tool, from a provider registered in an
``init`` module:

.. code-block:: python

   # libs/bench_tools.py, imported from an init module
   from pathlib import Path

   from otto.host import Host
   from otto.host.dev_tool import DevTool, ShellTool, register_dev_tool_provider

   ROOT = Path(__file__).resolve().parents[1]


   def trace_helper(host: Host) -> list[DevTool] | None:
       if host.os_type not in ("unix", "busybox"):
           return None
       return [
           ShellTool(
               name="trace-helper",
               artifact=ROOT / "tools/trace-helper.sh",
               stage_dir=Path("/opt/trace-helper"),
               install_cmd="chmod +x /opt/trace-helper/trace-helper.sh",
               check_cmd="test -x /opt/trace-helper/trace-helper.sh",
           )
       ]


   register_dev_tool_provider(trace_helper)

.. rubric:: See also

- :doc:`../../setup/defining-products-and-tools`: declare dev tools in
  ``settings.toml``.
- :doc:`../../extend/product-providers`: dev-tool providers and ownership.
- :doc:`../../cli/host/capabilities/dev-tools`: dev tools from the command
  line.

.. automodule:: otto.host.dev_tool
