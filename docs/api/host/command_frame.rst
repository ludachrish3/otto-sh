host.command_frame
==================

A *command frame* is how otto wraps each command it types into a shell so it
can find the command's output and exit status in the stream that comes back.
otto ships frames for bash, BusyBox ``ash``, the Zephyr shell and raw
consoles. Import from this namespace to write a frame for a shell otto does
not know, register it, and select it with ``command_frame`` in lab data.

.. rubric:: Example

Register a frame from an ``init`` module. A ``Ref`` defers the import of the
class until a host selects the frame:

.. code-block:: python

   # myproject/otto_frames.py, imported from an init module
   from otto.host.command_frame import FRAME_CLASSES, register_command_frame
   from otto.registry import Ref

   register_command_frame("myshell", Ref(target="myproject.frames:MyShellFrame"))

   assert "myshell" in FRAME_CLASSES

A host then selects it in lab data:

.. code-block:: json

   {"ip": "192.0.2.7", "os_type": "embedded", "command_frame": "myshell"}

.. rubric:: See also

- :doc:`../../extend/extending-embedded`: write a ``CommandFrame`` subclass
  step by step, and prove it with
  :func:`otto.testing.assert_command_frame_conforms`.
- :doc:`../../cli/host/embedded`: embedded hosts from the command line.

.. automodule:: otto.host.command_frame
