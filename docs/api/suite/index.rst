suite
=====

The suite package runs otto tests: plain pytest classes and functions, with
otto's fixtures (``expect``, ``monitor`` and the rest) and hooks layered on.
:func:`otto.suite.run_tests` is the library entry point behind ``otto test``;
``RunOptions`` carries the flags ``otto test`` takes, such as markers,
iterations and coverage. A script or CI job imports from here to run tests
and read the result without going through the CLI.

.. rubric:: Example

Run two tests with coverage and fail the job if they fail:

.. code-block:: python

   from otto.bootstrap import bootstrap
   from otto.suite import NoTestsMatchedError, RunOptions, run_tests

   bootstrap()  # load the projects, so their tests and options are registered

   try:
       result = run_tests(
           names=["TestDevice", "test_login"],
           run_options=RunOptions(markers="not integration", iterations=3, cov=True),
       )
   except NoTestsMatchedError as e:
       raise SystemExit(str(e)) from e

   print("JUnit files:", *result.junit_paths, sep="\n  ")
   if not result.passed:
       raise SystemExit(result.exit_code)

.. rubric:: See also

- :doc:`../../setup/writing-tests` and :doc:`../../setup/test-reference`:
  writing tests and the fixtures they use.
- :doc:`../../cli/test/index`: ``otto test`` and its flags.
- :doc:`../../extend/python-library`: running tests from Python.

.. automodule:: otto.suite
