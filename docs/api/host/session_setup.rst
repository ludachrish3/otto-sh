host.session_setup
==================

A *session setup* is an async function otto runs once on every shell session
it opens, after login and after any login-proxy hop. It is where per-session
preparation lives: exporting a variable, provisioning through an
:class:`~otto.host.app_shell.AppShell`, or moving from the shell otto lands in
to the application the host's ``command_frame`` describes. Register one from
an ``init`` module and name it with ``session_setup`` on a host entry.

.. rubric:: Example

Export an environment variable in every session, and create a database only
on the host's default session:

.. code-block:: python

   # libs/bench_setup.py, imported from an init module
   import shlex

   from otto.host import HostSession
   from otto.host.session_setup import SetupContext, register_session_setup


   async def provision_app(session: HostSession, ctx: SetupContext) -> None:
       await session.run(f"export APP_ENV={shlex.quote(ctx.params.get('env', 'lab'))}")
       if ctx.kind == "default":
           await session.run("app-admin create-db otto_test")


   register_session_setup("provision-app", provision_app)

A host entry names it, bare or as a table whose other keys become
``ctx.params``:

.. code-block:: json

   {"ip": "192.0.2.10", "session_setup": {"type": "provision-app", "env": "staging"}}

.. rubric:: See also

- :doc:`../../extend/extending-backends`: the session-setup contract and the
  fields of ``SetupContext``.
- :doc:`../../extend/sessions`: named sessions, which each run the setup.

.. automodule:: otto.host.session_setup
   :members:
