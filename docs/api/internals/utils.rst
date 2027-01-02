utils internals
===============

The names ``otto.utils`` defines outside its ``__all__``. They are not
public and carry no stability promise; they are documented so the guides
and the reference can link them. The public names are on :doc:`/api/utils`.

.. currentmodule:: otto.utils

.. autofunction:: otto.utils.as_utc

.. autofunction:: otto.utils.utc_instant

.. autofunction:: otto.utils.anchor_path

.. autofunction:: otto.utils.atomic_write_bytes

.. autofunction:: otto.utils.is_real_dir

.. autofunction:: otto.utils.answer_channel

.. autofunction:: otto.utils.point_at_devnull

.. autofunction:: otto.utils.print_stderr

.. autofunction:: otto.utils.leave_terminal

.. autofunction:: otto.utils.leave_terminals

.. autofunction:: otto.utils.ottopath_entries

.. autofunction:: otto.utils.root_key

.. autofunction:: otto.utils.parse_cache_ttl

.. autodata:: otto.utils.MIN_INTERVAL_SECONDS

.. autofunction:: otto.utils.compile_host_pattern

.. autofunction:: otto.utils.split_on

.. autofunction:: otto.utils.complete_separated_list

.. autofunction:: otto.utils.complete_marker_expression

.. autodata:: otto.utils.OpenedT

.. autoexception:: otto.utils.WaitTimeoutError

.. autofunction:: otto.utils.wait_for

.. autofunction:: otto.utils.wait_for_async

.. autodata:: otto.utils.DRY_RUN_HEADLINE

.. autodata:: otto.utils.DRY_RUN_HEADLINE_PROBED

.. autodata:: otto.utils.T

.. autofunction:: otto.utils.is_literal

.. autofunction:: otto.utils.annotation_is_subclass
