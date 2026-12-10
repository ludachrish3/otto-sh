reservations
============

The reservations package checks, before any command that works on a live
lab, that the effective user holds the resources the selected lab needs, and
refuses the run otherwise. The check itself is fixed; the question "who has
what reserved?" is answered by a
:class:`~otto.reservations.protocol.ReservationBackend`, either one otto ships
(``none`` and ``json``) or your own, registered by name and selected in
``.otto/settings.toml``. Script authors catch ``MissingReservationError``;
backend authors subclass ``ReservationBackendBase`` and register it.

.. rubric:: Example

A script that opens a run reports a refused reservation check plainly:

.. code-block:: python

   import asyncio

   import otto
   from otto.reservations import MissingReservationError


   async def main() -> None:
       try:
           async with otto.open_context(lab="bench") as ctx:
               ...  # work on the lab
       except MissingReservationError as e:
           raise SystemExit(f"bench is not reserved for you:\n{e}") from e


   asyncio.run(main())

A backend is registered from an ``init`` module with its config model and
factory. The shipped in-memory sample registers like this:

.. code-block:: python

   from otto.examples.reservations import ExampleReservationConfig, example_reservations
   from otto.reservations import register_reservation_backend

   register_reservation_backend("example", config=ExampleReservationConfig, factory=example_reservations)

and is selected in ``.otto/settings.toml``:

.. code-block:: toml

   [reservations]
   backend = "example"

.. rubric:: See also

- :doc:`../cli/reservation/index`: ``otto reservation``, what is checked and
  the fail-closed rules.
- :doc:`../extend/reservation-backends`: the full implementer's contract.
- :doc:`../extend/reservation-library`: using the reservation check from
  Python.
- :doc:`../developing/bed-case-study/reservations`: a worked example, from
  backend to conformance test.

The backend contract
--------------------

A backend satisfies the
:class:`~otto.reservations.protocol.ReservationBackend` protocol, which has
two read-only methods and no write methods: otto never changes a scheduler's
state. The recommended way to satisfy it is to inherit
:class:`~otto.reservations.ReservationBackendBase`, which declares both
methods abstract, adds the cached ``reservations`` member every consumer
reads, and keeps the ``url``, ``project_root`` and ``username`` your factory
hands it.

``fetch_reservations`` answers with
:class:`~otto.reservations.protocol.Reservation` records, so every backend
reports *when* a booking runs, and ``backend_name`` returns a plain ``str``.
The rules those times follow, the window predicate and what a ``None`` bound
means on the query and on a row, are stated once, under "The query window" in
:doc:`../extend/reservation-backends`. Porting an older backend is covered in
the same page's "Migrating from 0.10".

Two optional capabilities sit beside the contract. A backend that can list
its users implements ``list_usernames``, and one that can answer "who holds
this resource, and until when?" implements ``holders``. otto detects both
with ``isinstance``, so you implement the method or leave it out. Leaving out
``holders`` changes only the refusal message, which then reports the holders
as unknown.

Extension points for implementers
---------------------------------

A reservation backend is a *configured* backend. Register it from an ``init``
module with :func:`~otto.reservations.register_reservation_backend`
(``register_reservation_backend(name, *, config, factory, overwrite=False)``)
and select it by that name with ``backend = "<name>"`` in the
``[reservations]`` table. otto parses the ``[reservations.<name>]`` sub-table
with the config model, then calls the factory with a
:class:`~otto.registry.Configured` carrying that parsed configuration and a
:class:`~otto.reservations.ReservationEnv` (``url``, ``project_root``,
``username`` and ``origin``). The factory returns the backend. Any failure on
that path raises :class:`~otto.reservations.ReservationConstructionError`.
:data:`~otto.reservations.RESERVATION_BACKENDS` is the registry itself.

"Selecting it in settings" in :doc:`../extend/reservation-backends` is the
one home for that contract: the config model, the factory, the environment and
the errors.

The package
-----------

.. automodule:: otto.reservations
