# Kernel-module coverage without kernel gcov

*Explanation.*

Why `otto_kmodcov` exists. Collecting a module's coverage is in
{doc}`../../../cli/cov/instrumenting/kernel-modules`, and the library's rules
in {doc}`../../../cli/cov/instrumenting/kmodcov-reference`.

## What a module lacks

A user-space product needs nothing beyond `--coverage`: gcc's own
constructor registers each translation unit's counters before `main` runs,
and `__gcov_exit` flushes them when the process exits. Neither half of that
exists for an out-of-tree module on a stock kernel. `CONFIG_CONSTRUCTORS`
is off, so the kernel never runs a module's constructors and plain
`-fprofile-arcs` registers nothing with anyone. `CONFIG_GCOV_KERNEL` is
off too, so there is no in-kernel gcov and no
`/sys/kernel/debug/gcov/` tree to fall back on.

The way through is to run those constructors ourselves. Plain
`-fprofile-arcs` still emits one per translation unit — gcc's calls
`__gcov_init`, clang's `llvm_gcov_init` — into the module's `.init_array`;
the kernel keeps that section, it just never walks it. Two tiny sentinel
objects, linked first and last in the module's object list, bracket the
section so a runtime can call every constructor between them at the
module's own request. `otto_kmodcov` is that runtime.
