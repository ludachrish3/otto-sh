docker
======

The docker package is the library behind ``otto docker``: it builds images on
a lab host (the *parent*), brings up and tears down *use cases* (named
deployments that several projects contribute compose fragments to), observes
the containers it started, and returns each container as a host you can run
commands on. Test and instruction authors import ``deploy``, ``teardown``,
``deployed`` and ``get_container_host`` from here; the observe verbs
(``list_containers``, ``container_logs`` and the rest) and the build verbs
(``build_on``, ``compose_build``) return reports rather than printing.

How fragments, providers, placement and the environment channels fit together
is documented in :doc:`/cli/docker/use-cases`.

.. rubric:: Example

Build the ``integration`` use case's images, then deploy it for the length of
one test. ``deployed`` tears the stack down afterwards, unless it was already
up when the test started:

.. code-block:: python

   from otto.docker import compose_build, deployed


   async def test_api_health():
       build = await compose_build("integration")
       assert build.ok, [(f.project, f.image) for f in build.failed]

       async with deployed("integration") as stack:
           api = stack.hosts["api"]
           result = (await api.run("curl -fsS http://localhost:8080/health")).only
           assert result.is_ok, result.output

.. rubric:: See also

- :doc:`../../cli/docker/index`: ``otto docker`` and which host is the parent.
- :doc:`../../cli/docker/first-deploy`: a first image, step by step.
- :doc:`../../setup/tracks/docker`: testing a containerized product.
- :doc:`../../extend/python-library`: building and deploying from a script.

.. automodule:: otto.docker
