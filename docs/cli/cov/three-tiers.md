# Collect and report three tiers

*How-to guide.*

Collect a manual, an e2e and a unit tier and report them together. For what
each tier kind is and how tiers are declared, see {doc}`tiers`.

This guide assumes the setup of {doc}`../../setup/coverage`: a `[coverage]`
table and a git-tracked project. A manual capture's `--ticket` is in
{doc}`get`.

## Collect the tiers in order

Collect the three tiers in this order:

1. Build your products and unit tests with coverage instrumentation (the
   commands are in the **unit** block below), then commit, since each capture
   records the commit it was taken at.
2. Install the build on the target, then zero its counters with
   `otto cov clean`.
3. Exercise the target by hand, then retrieve that session with
   `otto cov get --tier manual --ticket …`.
4. Commit the manual store.
5. Run your tests with `otto test --cov`.
6. Run the unit tests, then `otto cov report`
   ([Report all three tiers](#report-all-three-tiers) has the command). The
   unit run can come any time after the build: its counters stay in the build
   tree, which `otto cov clean` never touches.

The manual tier comes first because committing its store moves `HEAD`, and a
report refuses an e2e capture taken at any commit but `HEAD`
({ref}`the report's commit rule <coverage-capture-commit>`). So that commit
comes before the e2e run, never between the e2e run and its report.

**manual** — install the build on the target, zero its counters
({doc}`clean`), and exercise it by hand. Then retrieve and anchor that session
against the instrumented target, attaching a ticket, and commit it:

```bash
otto --lab my_lab cov clean
# ... exercise the target by hand ...
otto --lab my_lab cov get --tier manual --ticket PROJ-123 --note "verified failover via GDB"
git add .otto/coverage/manual/
git commit -m "cov: manual verification for PROJ-123"
```

**e2e** — run your tests with coverage on:

```bash
otto --lab my_lab test --cov TestMyDevice
```

**unit** — the unit tier counts only the sources of your project's
products, so it needs those products declared ({doc}`../../setup/defining-products-and-tools`)
in the lab you report with, and built with coverage instrumentation **on this
machine, under the project root** — otto reads which files each one is built
from out of its notes (`.gcno`); the products counted are the ones the lab's
hosts carry ({ref}`the unit filter <coverage-unit-filter>`). Build your unit
tests with coverage instrumentation too and run them as you always have. One
of the tier's views ({ref}`Distinct unit views <coverage-unit-views>`) must
reach the directories their objects were built in. The build is
step 1 of the order above; running the unit tests is step 6, or any time
after the build:

```bash
cmake -DCMAKE_C_FLAGS="--coverage" -DCMAKE_CXX_FLAGS="--coverage" \
      -DCMAKE_EXE_LINKER_FLAGS="--coverage" -B build ..
cmake --build build          # the products and the unit tests
./build/my_unit_tests
```

The unit tests' counters add up across runs
([clean the counters](instrumenting/gcc.md#clean-the-counters-after-a-rebuild)).
To report one unit run alone, delete the old counters before it:

```bash
find build -name '*.gcda' -delete
```

As long as a view under `[coverage.tiers.unit.products]` reaches `build`,
`otto cov report` finds and merges the counters itself. Without `--lab`, or with a lab that declares
none of the project's products, the report is refused.

## Report all three tiers

With every tier collected, report them together. `--overwrite-dir` replaces a
report already at `./cov_report`:

```bash
otto --lab my_lab cov report path/to/e2e_run_output/ --dir ./cov_report --overwrite-dir
```

`otto cov report` reads the e2e capture(s) from the given output
directory, harvests each unit view from the current
build tree, and loads every committed manual capture automatically —
no path arguments needed for the unit or manual tiers.

## Look at one tier on its own

The report counts every tier together. To see the coverage from one tier
alone, open the **Tiers** picker in the app bar and choose that tier, for
example **System**. The other tiers' columns dim but keep their own counts;
{ref}`the tier pin <coverage-tier-pin>` has the details. To see one
product's coverage in each tier, pin the product instead:
{ref}`product focus <coverage-product-focus>` shows it per tier.
