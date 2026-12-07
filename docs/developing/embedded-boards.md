# Embedded coverage: the example on the bed

This page is for otto's maintainers. It explains how the embedded coverage
track's example is built and captured on the dev VM. A reader's walkthrough
of the same example is {doc}`../setup/tracks/embedded`, and the
instrumentation it relies on is {doc}`../cli/cov/instrumenting/embedded`.

## Where the pieces live

The bed's boards and how they are provisioned are not described here:

- The embedded coverage instance on the bed is in
  {ref}`the contributing guide's bed section <embedded-coverage-bed>`.
- The boards' firmware is built as
  [`tests/firmware/zephyr/README.md`](https://github.com/ludachrish3/otto-sh/blob/main/tests/firmware/zephyr/README.md)
  describes.
- otto's own embedded product is
  [`tests/project3/product/README.md`](https://github.com/ludachrish3/otto-sh/blob/main/tests/project3/product/README.md).
  Its **GCC coupling** notes pair each Zephyr version the bed runs with its
  SDK and GCC, and tie the report's `gcov` to the build's. The track page's
  captures were made on the Zephyr 3.7 pair.
- The tests that drive the product are
  [`tests/project3/tests/test_embedded_coverage.py`](https://github.com/ludachrish3/otto-sh/blob/main/tests/project3/tests/test_embedded_coverage.py).

## Building the example on the dev VM

The track page tells a reader to point a few environment variables at their
Zephyr workspace, SDK and embedded-gcov checkout, then run the example's build
script:

```bash
export ZEPHYR_WORKSPACE=/path/to/zephyrproject
export ZEPHYR_SDK_INSTALL_DIR=/path/to/zephyr-sdk-0.16.8
export EMBEDDED_GCOV_DIR=/path/to/embedded-gcov
ext/build.sh
```

The capture runner does the same through the bed overlay's script,
`docs/examples/bed/quickstart-embedded/ext/bed-build.sh`:

- It fills in `ZEPHYR_WORKSPACE`, `ZEPHYR_SDK_INSTALL_DIR` and `ZEPHYR_VENV`
  from the dev VM's Zephyr 3.7 workspace, SDK and virtual environment.
- It takes the patched embedded-gcov checkout as its argument.
- It requires `OTTO`, which the capture runner sets to the otto under test, so
  the build's `cov embedded-gcov finish` step runs that otto rather than the
  build script's default, the `otto` on the `PATH`.

## An uninitialized embedded-gcov submodule

otto's own project keeps embedded-gcov as a git submodule under
`tests/project3/third_party/`, and the capture set clones it from there at the
pinned commit. When the submodule was never initialized, the two paths fail
differently:

- `tests/project3`'s `product/build.sh` names the missing submodule (see its
  [README](https://github.com/ludachrish3/otto-sh/blob/main/tests/project3/product/README.md)).
- The capture set's runtime clone fails with git's own "repository does not
  exist" message.

The fix is the same for both:

```bash
git submodule update --init tests/project3/third_party/embedded-gcov
```

The upstream commit that the track page, the patch's README and the capture
set name is held to that submodule's commit by a unit test, so the three
cannot drift apart.
