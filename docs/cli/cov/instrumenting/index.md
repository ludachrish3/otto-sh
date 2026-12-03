# Instrumenting your product

Which page sets up coverage for your product, by how the product is built. For
collecting and reporting, which is the same for every product, see
{doc}`../index`.

| If your product is… | Read |
| --- | --- |
| built with GNU GCC on a Unix-like target | {doc}`gcc` |
| built with `clang --coverage` | {doc}`clang` |
| an embedded RTOS (Zephyr) image with no fetchable filesystem | {doc}`embedded` |
| a Linux kernel module (out of tree) | {doc}`kernel-modules` |
| a container image run by a docker daemon | {doc}`containers` |

Which toolchain otto reaches for is resolved per `<host>/<product>`
directory — see {ref}`coverage-gcov-resolution`. The rules for embedded and
kernel-module coverage are in {doc}`embedded-reference` and
{doc}`kmodcov-reference`, and otto_kmodcov's compatibility matrix is in
{doc}`kmodcov-matrix`.
