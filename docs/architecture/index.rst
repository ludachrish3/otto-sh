Architecture
============

These pages describe how otto is put together and why it is shaped the way
it is — written for contributors. The :doc:`CLI Reference <../cli/index>`
explains how to *use* each functional area; each page here explains the
moving parts behind one, and the two link across rather than repeat each
other.

Start with the overview, the shared command lifecycle, startup performance
on network filesystems, the test strategy, and the quality gates that
enforce all of it, then jump to the area you are changing. The extensibility
pages
describe the registry machinery every seam shares; the utilities are the
cross-cutting spines; the principles are the recurring design rules.
What otto promises for every host is tested on the test bed: how each kind
of host did is on :doc:`Host conformance results <support-matrix>`.

.. toctree::
   :caption: Overview
   :maxdepth: 1

   overview
   modules
   lifecycle
   startup-performance
   testing
   quality-gates
   support-matrix
   ssh-algorithms

.. toctree::
   :caption: Design by area
   :maxdepth: 1

   subsystems/hosts
   subsystems/docker-hosts
   subsystems/busybox-support
   subsystems/busybox-bed
   subsystems/kmodcov-guests
   subsystems/chaos-guest
   subsystems/execution
   subsystems/network
   subsystems/monitoring
   subsystems/security
   subsystems/coverage/index
   subsystems/reservations
   subsystems/bootstrap
   subsystems/completion
   subsystems/completion-cache
   subsystems/data-boundary

.. toctree::
   :caption: Extensibility
   :maxdepth: 1

   subsystems/registries
   subsystems/extension-points

.. toctree::
   :caption: Utilities
   :maxdepth: 1

   utilities/logging
   utilities/results

.. toctree::
   :caption: Principles
   :maxdepth: 1

   principles
