libs
: List of Python package directories to add to `sys.path` at startup.
  This is where you put your instruction modules, shared options, and helper
  libraries.  Defaults to `[]`.

tests
: The project's test directories.  `otto test` hands them to pytest, one session
  per project, and pytest collects them the way it always does: `test_*.py` files
  at any depth, each directory's `conftest.py`, `norecursedirs` honored.  otto
  imports test files only inside a pytest session: `otto test`'s own, and the
  background collection that fills test-name completion.  No other command
  imports them, so a test file or conftest may not register anything;
  registrations belong in `init`.  Defaults to `[]`.  See
  {doc}`otto test <../cli/test/index>`.

pytest_plugins
: The installed pytest plugins the project's tests use, each written as
  pytest's `-p` takes it: the plugin's entry-point name or its module
  (`["pytest_mock"]`).  `otto test` loads these and the plugins otto runs
  with, and no other installed plugin.  Defaults to `[]`.  See
  {ref}`test-pytest-plugins`.

init
: List of Python module names (dot-separated) to import at startup.  Use
  this to register instructions (`@instruction()`) and shared option classes.
  These modules must be importable from a `libs` directory or `sys.path`.
  Defaults to `[]`; omitted or `[]` means the project has no init modules, which
  is legitimate (`otto init` reports the instructions area as not present).
