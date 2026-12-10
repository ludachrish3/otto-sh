host.app_shell
==============

An *application shell* drives a program that has a prompt of its own, such as
a database shell, a vendor CLI or ``python3``, inside a host session. Subclass
``AppShell`` with the command that starts the program, a pattern for its
prompt and the line that quits it; otto then types each line for you and hands
back only the program's answer. ``Parsed`` turns that answer into a typed
object. Test authors, instruction authors and session-setup hooks import from
here.

.. rubric:: Example

Drive the Python REPL on a lab host from a test, and parse one answer:

.. code-block:: python

   import re

   from otto.host.app_shell import AppShell, AppShellLaunchError, Parsed
   from otto.lab import get_host


   class Version(Parsed):
       pattern = re.compile(r"(?P<major>\d+)\.(?P<minor>\d+)")
       major: int
       minor: int


   class PyRepl(AppShell):
       launch = "python3 -u -i"
       prompt = re.compile(r">>> \Z")
       quit_cmd = "exit()"


   async def test_python_is_recent():
       try:
           async with PyRepl(get_host("dut1")) as py:
               answer = await py.cmd("import sys; print(*sys.version_info[:2], sep='.')", parse=Version)
       except AppShellLaunchError as e:
           raise AssertionError(f"python3 did not start: {e.output}") from e
       assert (answer.parsed.major, answer.parsed.minor) >= (3, 10)
       assert py.exit_status == 0

.. rubric:: See also

- :doc:`../../extend/drive-an-application`: application shells in full:
  sessions, other users, timeouts and exit status.
- :doc:`../../extend/parse-command-output`: every form ``parse=`` accepts.

.. automodule:: otto.host.app_shell
