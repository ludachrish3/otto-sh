# Instrumenting your product

These pages show how to build your product so that it records coverage, one
page for each way a product is built and run; collecting and reporting that
coverage is the same for every product and is covered in {doc}`../index`.

## Pick your page

| If your product is… | Read |
| --- | --- |
| built with GNU GCC and run on a Linux or other Unix-like host | {doc}`gcc` |
| built with `clang --coverage` | {doc}`clang` |
| a container image that a docker daemon runs | {doc}`containers` |
| a Zephyr LLEXT extension on a board with no filesystem otto can fetch from | {doc}`embedded` |
| an out-of-tree Linux kernel module | {doc}`kernel-modules` |

Every page builds on {doc}`gcc`. Its build flags, its one build requirement
and its rules for where counter files land apply to the other pages too, so
read it first whatever your product is.

## What an instrumented build produces

A coverage build has two kinds of output, and otto needs both:

`.gcno` notes files
: Written by the compiler at build time, one for each object file, beside the
  object. They describe the program's structure. Keep the build tree that
  produced the shipped binary: the report decodes the counters against these
  files.

`.gcda` counter files
: Written by the instrumented program at run time, when its process exits.
  They record how often each line, branch and function ran. otto fetches them
  from the host after the tests and pairs each one with its `.gcno` file.

A build and one run on your own machine show both:

```console
$ gcc --coverage -O0 -g -c -o build/src/main.o src/main.c
$ gcc --coverage -o build/myproduct build/src/main.o
$ ./build/myproduct
5
$ find build -name '*.gc*' | sort
build/src/main.gcda
build/src/main.gcno
```

On a lab host the program writes its `.gcda` files under the product's
`cov_dir` instead, which each page explains for its kind of product.

## Reference pages

Which `gcov` reads a product's counters is chosen for each
`<host>/<product>` directory; see {ref}`coverage-gcov-resolution`. The rules
behind embedded and kernel-module coverage are in {doc}`embedded-reference`
and {doc}`kmodcov-reference`, and the compilers and kernels `otto_kmodcov`
was last measured against are in {doc}`kmodcov-matrix`.
