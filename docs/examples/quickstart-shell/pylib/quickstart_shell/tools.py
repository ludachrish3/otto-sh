"""Run the staged tools on dut the way the tests do: once per call, with coverage on."""

import otto
from otto.lab import get_host


class ToolFailedError(RuntimeError):
    """A staged tool failed on dut: a non-zero exit, a timeout, a kill or a lost session."""


def _timeout() -> float:
    """Return the ``--shell-timeout`` in force: tests and instructions both come through here."""
    from .options import ShellOptions

    return otto.get_options(ShellOptions).shell_timeout


async def run_tool(name: str, args: str) -> str:
    """Run one staged tool on dut with coverage on; return what it printed.

    The build bakes each object's absolute path into the tool.
    ``product.gcov_prefix_strip``, which otto counts from the product's build
    root, drops the project root's own components from it, and GCOV_PREFIX
    puts what is left under the product's cov_dir, where `otto cov get` looks.
    ``args`` is shell text: it reaches dut's shell unquoted, so quote what needs it.
    The tool may run for ``--shell-timeout`` seconds.
    """
    host = get_host("dut")
    product = next((p for p in host.products if p.name == name), None)
    if product is None:
        raise LookupError(f"no product {name!r} on dut")
    env = f"GCOV_PREFIX={product.cov_dir} GCOV_PREFIX_STRIP={product.gcov_prefix_strip}"
    result = await host.exec(f"{env} /tmp/quickstart/{name} {args}", timeout=_timeout())
    if not result.is_ok:
        if result.timed_out:
            why = "timed out"
        elif result.retcode == -1:
            # The tool never exited on its own: a signal killed it, or the session was lost.
            why = f"did not finish: {result.output or result.status.name}"
        else:
            why = f"exit code {result.retcode}"
        raise ToolFailedError(f"{result.command!r} failed on dut: {why}")
    return result.output
