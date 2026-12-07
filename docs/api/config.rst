config
======

The config package parses otto's inputs: the ``OTTO_*`` environment variables,
the user's ``~/.otto/settings.toml`` and each project's ``.otto/settings.toml``.
Import from it when a script or a backend needs to read those settings itself;
``Project``, the parsed form of one project's settings, is also what
:func:`otto.bootstrap.get_projects` returns. Importing ``otto.config`` does no
I/O and runs no project code.

Lab data lives elsewhere: the public lab and fleet API is :mod:`otto.lab`, and
the lab model and its loader are in :mod:`otto.labs`.

.. rubric:: Example

Read the user's settings file and environment, and report whether otto's
caches are on:

.. code-block:: python

   from otto.config import (
       cache_enabled,
       load_otto_env,
       load_user_settings,
       user_settings_path,
   )

   path = user_settings_path()          # ~/.otto/settings.toml
   settings = load_user_settings()      # None when the file does not exist
   print(f"{path}: {'found' if settings is not None else 'not found'}")

   env = load_otto_env()                # the OTTO_* variables, validated
   print("default lab:", env.lab, "| log level:", env.log_level)

   cache = cache_enabled()
   print("caches", "on" if cache.on else "off", f"({cache.source})")

.. rubric:: See also

- :doc:`../configuration/settings`: every ``settings.toml`` field.
- :doc:`../cli/environment-variables`: the ``OTTO_*`` variables.
- :doc:`../configuration/precedence`: which source wins when several set a
  value.

.. automodule:: otto.config
