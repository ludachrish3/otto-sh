# Instrumenting your product

The collection workflow in {doc}`../index` is the same for every product;
what differs is how the product itself is built and instrumented. How the
product is compiled decides which page you need:

| If your product is… | Read |
| --- | --- |
| built with GNU GCC on a Unix-like target | {doc}`gcc` |
| built with `clang --coverage` | {doc}`clang` |
| an embedded RTOS (Zephyr) image with no fetchable filesystem | {doc}`embedded` |
| a Linux kernel module (out of tree) | {doc}`kernel-modules` |
| a container image run by a docker daemon | {doc}`containers` |

Which toolchain otto reaches for is resolved per `<host>/<product>`
directory — see {ref}`coverage-gcov-resolution`.

```{toctree}
:caption: Topics
:hidden:

gcc
clang
embedded
embedded-reference
kernel-modules
kmodcov-reference
kmodcov-matrix
containers
```
