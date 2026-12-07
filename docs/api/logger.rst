logger
======

The logger package provides otto's logging setup: custom levels, formatters
and the root-logger installer. There is no otto-specific logger accessor:
otto's own modules and your code alike use the standard
``logging.getLogger(__name__)``, with nothing to register. Importing otto
configures no logging. A process that wants otto's console and log files opts
in with :func:`otto.logger.install <otto.logger.management.install>` and
undoes it with :func:`otto.logger.reset <otto.logger.management.reset>`; a
script that works with projects uses :func:`otto.session.install_logging`
instead, which also applies each project's ``[logging.levels]``.

.. rubric:: Example

Send every logger in the process to otto's console, and write otto's
``console.log`` and ``verbose.log`` pair to a directory:

.. code-block:: python

   import logging
   from pathlib import Path

   from otto.logger import install, reset

   install(log_level="DEBUG", output_dir=Path("logs"), overrides={"asyncssh": "WARNING"})

   logger = logging.getLogger(__name__)
   logger.info("shown on otto's console and in logs/console.log")

   reset()  # put the root logger back the way install() found it

.. rubric:: See also

- :doc:`../extend/python-library`: logging in a script, and every argument
  ``install`` takes.
- :doc:`../architecture/utilities/logging`: how this fits beside the CLI's
  own setup and a pytest run.
- :doc:`../configuration/settings`: ``[logging.levels]``.

.. automodule:: otto.logger
