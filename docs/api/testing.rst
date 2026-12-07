testing
=======

Reusable conformance helpers for otto's pluggable interfaces: host classes,
command frames, transfer backends, lab sources, inventories, creds stores and
reservation backends. Call one per interface from a pytest test in your own
project; each raises a single ``AssertionError`` listing every contract
violation it found. ``assert_host_registrable`` is the one helper that is not
per interface: it asks whether ``register_host_class`` would accept a host
class.

.. rubric:: Example

Prove the shipped sample backends keep their contracts, as you would for your
own:

.. code-block:: python

   # tests/test_backends.py in your project
   from otto.examples.lab_repository import ExampleLabRepository
   from otto.examples.reservations import ExampleReservationBackend
   from otto.testing import assert_lab_repository_conforms, assert_reservation_backend_conforms


   def test_reservation_backend_conforms():
       backend = ExampleReservationBackend(username="alice")
       assert_reservation_backend_conforms(
           backend, known_user="alice", known_resources=["lab-a"], expect_holders=True
       )


   def test_lab_source_conforms():
       assert_lab_repository_conforms(ExampleLabRepository(), expected_labs=["east", "west"])

.. rubric:: See also

- :doc:`../extend/custom-host-classes`: testing a host class.
- :doc:`../extend/extending-embedded`: proving a command frame reports exact
  output.
- :doc:`../extend/lab-source-backends`, :doc:`../extend/inventory-backends`,
  :doc:`../extend/creds-backends` and
  :doc:`../extend/reservation-backends`: the testing section of each.

.. automodule:: otto.testing
