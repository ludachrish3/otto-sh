`libs`
: List of paths. Default `[]`. Python package directories otto adds to
  `sys.path` at startup: where your instruction modules, shared options and
  helper libraries live.

`tests`
: List of paths. Default `[]`. The project's test directories. `otto test`
  hands them to pytest, one session per project, and pytest collects them the
  way it always does: `test_*.py` files at any depth, each directory's
  `conftest.py`, `norecursedirs` honored. otto imports test files only inside
  a pytest session: `otto test`'s own, and the background collection that
  fills test-name completion. No other command imports them, so a test file or
  `conftest.py` must not register anything; registrations belong in `init`.
  See {doc}`otto test <../cli/test/index>`.

`init`
: List of dot-separated Python module names. Default `[]`. Modules otto
  imports at startup, after adding `libs` to `sys.path`: the place to register
  instructions (`@instruction()`), options classes, host classes, product
  kinds and backends. Each must be importable from a `libs` directory or
  `sys.path`. An empty list is legitimate: the project registers nothing
  (`otto init` reports the instructions area as not present).
