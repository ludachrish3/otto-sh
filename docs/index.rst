otto
====

.. The hero image stands in for the page heading (the Typer docs' layout):
   the "otto" title above stays for the browser tab and the nav, and the
   index-hero rules in _static/custom.css hide it on this page only.

.. raw:: html

   <div class="otto-index-hero">
     <img src="_static/otto-hero.png" alt="otto-sh: an otter hugging a turtle shell above a >_otto-sh prompt" width="450">
     <p class="otto-tagline">Our Trusty Testing Orchestrator</p>
     <p class="otto-subtagline">Deploy your products to the machines in your lab, run your tests on them, and watch them while they run, from one command line and one Python API.</p>
   </div>

otto drives the hardware you test on: Linux servers and BusyBox boards over SSH
or telnet, firmware targets on a serial console, containers, and the machine
you run it on. You describe your lab once, in lab files, and your project once,
in ``.otto/settings.toml``. From then on the same short commands install your
builds, run your pytest tests, collect coverage and chart CPU and memory, on
any lab you point otto at.

New here? Read the :doc:`overview` for the ideas behind otto, then
:doc:`install it <installation>`. Know what you want to do but not where the
docs keep it? :doc:`I want to… <tasks>` lists common goals, each linked to the
section that answers it.

Find your way
-------------

.. grid:: 1 2 2 3
   :gutter: 3

   .. grid-item-card:: Set up a project
      :link: setup/index
      :link-type: doc

      Start a project of your own: describe your lab, declare the products
      otto installs, and write your first tests and instructions.

   .. grid-item-card:: Use a project
      :link: use/index
      :link-type: doc

      Someone handed you a project and a lab. Find out what is in it, install
      it, run its tests and read the results.

   .. grid-item-card:: Extend otto
      :link: extend/index
      :link-type: doc

      Support a new kind of device, add your own ``otto`` commands, chart your
      own metrics, or connect your team's inventory and reservation systems.

   .. grid-item-card:: CLI reference
      :link: cli/index
      :link-type: doc

      Every ``otto`` command and flag, what it prints and how it exits.

   .. grid-item-card:: Configuration
      :link: configuration/index
      :link-type: doc

      The settings file, lab files, host options and inventories, and where
      each value a host ends up with comes from.

   .. grid-item-card:: Python API
      :link: api/index
      :link-type: doc

      The classes and functions you import when you write instructions,
      tests, or scripts that use otto as a library.

What it looks like
------------------

From the shell, you list what a lab holds, install your products on it, run
your tests and watch the hosts:

.. code-block:: console

   $ export OTTOPATH=~/src/my_project
   $ otto --list-labs
   $ otto --lab my_lab --list-hosts
   $ otto --lab my_lab run install
   $ otto --lab my_lab host router1 exec "uname -a"
   $ otto --lab my_lab test TestDevice
   $ otto --lab my_lab monitor --live

From Python, the same lab is one ``async with`` block away. Every host answers
the same calls, whatever kind of machine it is and however otto reaches it:

.. code-block:: python

   import asyncio

   import otto


   async def main() -> None:
       async with otto.open_context(lab="my_lab"):
           router = otto.get_host("router1")
           result = await router.exec("uname -r")
           if result:
               print(router.id, result.output)

           # One command on every host your project targets, all at once.
           outcomes = await otto.run_on_all_hosts("uptime")
           for host_id, outcome in outcomes.items():
               print(host_id, outcome)


   asyncio.run(main())

Inside a test or an instruction you leave out the ``open_context()`` block:
otto has already loaded the lab, so ``otto.get_host("router1")`` works straight
away.

.. toctree::
   :caption: Start here
   :maxdepth: 2

   overview
   installation
   tasks

.. toctree::
   :caption: Set up a project
   :maxdepth: 2

   setup/index

.. toctree::
   :caption: Use a project
   :maxdepth: 2

   use/index

.. toctree::
   :caption: Extend otto
   :maxdepth: 2

   extend/index

.. toctree::
   :caption: Reference
   :maxdepth: 2

   cli/index
   cli/topics
   configuration/index
   glossary
   dependencies
   api/index
   release-notes/index
   command-contracts/index

.. toctree::
   :caption: Developing otto
   :maxdepth: 2

   developing/index
