# Collect and report three tiers

*How-to guide.*

Collect a manual, an end-to-end and a unit tier and report them together in
one HTML report. For what each tier kind is and how tiers are declared, see
{doc}`tiers`.

## Before you start

This guide assumes the setup of {doc}`../../setup/coverage`: a `[coverage]`
table, products declared with a `cov_dir`, and a project tracked in git. It
uses three tiers:

```toml
[coverage]
hosts = "router.*"

[coverage.tiers.system]
kind = "e2e"
precedence = 1

[coverage.tiers.unit]
kind = "unit"
precedence = 2

[coverage.tiers.unit.products]
firmware = ["build"]

[coverage.tiers.manual]
kind = "manual"
precedence = 3
max_age = "180d"
```

`firmware` names a `[[products]]` entry of the project; the unit tier counts
only that product's sources ({ref}`coverage-unit-filter`).

## The order matters

Collect the tiers in this order:

1. Build your products and unit tests with coverage instrumentation, then
   commit: each capture records the commit it was taken at.
2. Install the build on the target and zero its counters with
   `otto cov clean`.
3. Exercise the target by hand, then retrieve that session with
   `otto cov get --tier manual --ticket …`.
4. Commit the manual store.
5. Run your tests with `otto test --cov`.
6. Run the unit tests, then `otto cov report`.

The manual tier comes first because committing its store moves `HEAD`, and a
report refuses an end-to-end capture taken at any commit but `HEAD`
({ref}`coverage-capture-commit`). So that commit comes before the end-to-end
run, never between the run and its report. The unit tests can run any time
after the build: their counters stay in the build tree, which
`otto cov clean` never touches.

## Step 1: build with coverage

Build the products and the unit tests with `--coverage`, **on this machine,
under the project root**. otto reads which files each product is built from
out of its notes (`.gcno`), so a product built only elsewhere (in a container,
on a CI machine) contributes no unit sources. Then commit.

```console
$ cmake -DCMAKE_C_FLAGS="--coverage" -DCMAKE_CXX_FLAGS="--coverage" \
    -DCMAKE_EXE_LINKER_FLAGS="--coverage" -B build
$ cmake --build build
$ git commit -am "Build firmware 2.4 with coverage"
```

A unit test binary writes each object's `.gcda` beside that object's `.gcno`,
wherever the object was built, so one of the tier's views must reach the
directories the objects were built in. `firmware = ["build"]` above reaches
everything under `build` ({ref}`coverage-unit-views`).

## Steps 2 and 3: record a manual session

Install the build on the target, zero its counters ({doc}`clean`), and
exercise it by hand. Then retrieve and anchor the session, attaching a
ticket:

```console
$ otto --lab my_lab run install
$ otto --lab my_lab cov clean
$ # ... exercise the target by hand ...
$ otto --lab my_lab cov get --tier manual --ticket PROJ-123 --note "verified failover via GDB"
```

## Step 4: commit the manual store

```console
$ git add .otto/coverage/manual/
$ git commit -m "cov: manual verification for PROJ-123"
```

From now on every report includes this capture, until the code it covers
changes ({ref}`coverage-validity`).

## Step 5: run the end-to-end tests

```console
$ otto --lab my_lab test --cov --cov-dir ./e2e_run TestMyDevice
```

`--cov-dir` puts the coverage in a directory you name, which makes the next
step easier to type; without it, the run's own output directory holds it
({ref}`coverage-cov-dir`).

## Step 6: run the unit tests

Run your unit tests as you always have:

```console
$ ./build/my_unit_tests
```

Their counters add up across runs
([clean the counters](instrumenting/gcc.md#clean-the-counters-after-a-rebuild)).
To report one unit run on its own, delete the old counters first:

```console
$ find build -name '*.gcda' -delete
$ ./build/my_unit_tests
```

## Report all three tiers

With every tier collected, report them together. `--overwrite-dir` replaces a
report already at `./cov_report`:

```console
$ otto --lab my_lab cov report ./e2e_run --dir ./cov_report --overwrite-dir
```

`otto cov report` reads the end-to-end captures from the directory you give
it, sweeps each unit view from the current build tree, and loads every
committed manual capture by itself: the unit and manual tiers need no
arguments. Its `Sources:` line confirms what went in, in the form
`system — 2 capture(s) from 1 run dir(s); unit — 1 product view(s); manual — 1 manual capture(s)`.

The unit tier needs the lab that declares the products: without `--lab`, or
with a lab that declares none of the project's products, the report is
refused.

## If something goes wrong

- *"The e2e capture … was taken at commit A, but the tree is at B"*: you
  committed between the end-to-end run and the report. Check out the run's
  commit, or run the tests again ({ref}`coverage-capture-commit`).
- *"Coverage data does not match the current product build"*: the product
  was rebuilt after it was installed ({ref}`coverage-report-stale-builds`).
- The unit tier is missing from the report: check the INFO line
  `unit unit/firmware: kept … source files …`, and that the unit tests ran
  after the build ({ref}`coverage-unit-filter`).
