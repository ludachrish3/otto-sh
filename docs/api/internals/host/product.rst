product internals
=================

The names ``otto.host.product`` defines outside its ``__all__``. They are not
public and carry no stability promise; they are documented so the guides
and the reference can link them. The public names are on :doc:`/api/host/product`.

.. currentmodule:: otto.host.product

.. autodata:: otto.host.product.LOGIN_HOME

.. autodata:: otto.host.product.LOGIN_HOME_PLACEHOLDER

.. autoclass:: otto.host.product.StageDirPlan

.. autoclass:: otto.host.product.StagedEntry

.. autofunction:: otto.host.product.validate_stage_dir

.. autofunction:: otto.host.product.stage_dir_key

.. autofunction:: otto.host.product.resolve_stage_dir

.. autofunction:: otto.host.product.has_stage_destination

.. autofunction:: otto.host.product.places_staged_file

.. autofunction:: otto.host.product.check_stage_collisions

.. autofunction:: otto.host.product.resolve_entry_stage_dir

.. autofunction:: otto.host.product.cov_dir_of_name

.. autofunction:: otto.host.product.cov_dir_of

.. autofunction:: otto.host.product.is_instrumented

.. autofunction:: otto.host.product.instrumented_products

.. autofunction:: otto.host.product.instrumented_by_host

.. autofunction:: otto.host.product.any_instrumented

.. autofunction:: otto.host.product.product_verdicts

.. autofunction:: otto.host.product.cov_dir_products

.. autofunction:: otto.host.product.stamp_cov_dir

.. autofunction:: otto.host.product.is_top_level_dir

.. autofunction:: otto.host.product.validate_cov_dir

.. autofunction:: otto.host.product.gcda_find_cmd

.. autofunction:: otto.host.product.gcda_remove_files

.. autofunction:: otto.host.product.gcda_prune_files

.. autofunction:: otto.host.product.cov_dir_absent_test

.. autofunction:: otto.host.product.gcda_delete_cmd

.. autofunction:: otto.host.product.gcda_list_cmd

.. autofunction:: otto.host.product.gcda_remove_dirs

.. autofunction:: otto.host.product.marker_cmd

.. autofunction:: otto.host.product.after_marker

.. autofunction:: otto.host.product.failure_detail

.. autofunction:: otto.host.product.gcda_check_cmd

.. autofunction:: otto.host.product.enoent_for_start

.. autoclass:: otto.host.product.GcdaFindError

.. autofunction:: otto.host.product.path_under

.. autofunction:: otto.host.product.classify_gcda_listing

.. autofunction:: otto.host.product.classify_gcda_check

.. autodata:: otto.host.product.LEFTOVERS_SHOWN

.. autodata:: otto.host.product.INSTRUMENTATION_MARKERS

.. autodata:: otto.host.product.ARCHIVE_SUFFIXES

.. autofunction:: otto.host.product.scan_for_instrumentation

.. autofunction:: otto.host.product.sharing_scans

.. autodata:: otto.host.product.PRODUCT_PROVIDERS

.. autodata:: otto.host.product.PRODUCT_KINDS

.. autodata:: otto.host.product.PRODUCT_KIND_BUILDER

.. autofunction:: otto.host.product.apply_declared_products

.. autofunction:: otto.host.product.defined_twice

.. autofunction:: otto.host.product.apply_product_providers
