otto
====

.. The hero image stands in for the page heading (the Typer docs' layout):
   the "otto" title above stays for the browser tab and the nav, and the
   index-hero rules in _static/custom.css hide it on this page only.

.. raw:: html

   <div class="otto-index-hero">
     <img src="_static/otto-hero.png" alt="otto-sh: an otter hugging a turtle shell above a >_otto-sh prompt" width="450">
     <p><em>Our Trusty Testing Orchestrator</em> — deploy products to remote hosts, run tests on them, and watch them while they run.</p>
   </div>

Know what you want to do but not where the docs keep it? Start at
:doc:`I want to… <tasks>`: common goals, each linked to the section that answers it.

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
