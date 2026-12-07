errors
======

The root of otto's exception hierarchy. Every exception class otto defines
subclasses :class:`~otto.errors.OttoError` as well as the standard exception
type it already had (``ValueError``, ``RuntimeError``, ``OSError`` and so on),
so existing ``except ValueError`` handlers keep working while one
``except OttoError`` catches all of otto's named failures. It does not catch
everything otto raises: many invalid arguments raise a plain ``ValueError``,
and a few calls exit the process with ``SystemExit``. Place
``except OttoError`` before any broad ``except ValueError`` or
``except RuntimeError`` in the same ``try``, since the first match wins.

.. rubric:: Example

Report any named otto failure in one line and exit non-zero:

.. code-block:: python

   import asyncio

   import otto
   from otto.errors import OttoError


   async def main() -> None:
       async with otto.open_context(lab="bench") as ctx:
           (await ctx.get_host("router1").run("systemctl is-active app")).raise_for_status()


   try:
       asyncio.run(main())
   except OttoError as e:
       raise SystemExit(f"{type(e).__name__}: {e}") from e

.. rubric:: See also

- :doc:`../cli/exit-codes`: how the CLI maps failures to exit codes.
- :doc:`../extend/python-library`: handling errors in a script.

.. automodule:: otto.errors
