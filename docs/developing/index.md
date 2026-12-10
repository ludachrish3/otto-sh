# Developing otto

These pages are for people who work on otto itself: how it is built, how to
contribute a change, how a release is cut, and the test bed otto's own suites
run on. To use otto in your own project, start at {doc}`../overview` instead.

{doc}`../architecture/index`
: How otto is put together: its subsystems, the quality gates and the support
  matrix.

{doc}`../contributing`
: Setting up a development checkout, the gates a change passes before it
  lands, and the rules the documentation follows.

{doc}`../release_process`
: The runbook for cutting a release, from `make release` to the published
  wheel and documentation.

{doc}`bed-case-study/index`
: otto's own test bed, written up as an otto project: four Ubuntu VMs, five
  BusyBox guests, seven Zephyr targets and a Python REPL host.

{doc}`kmodcov-provisioning`
: How the kernel-module coverage library is proven on every kernel, ISA and
  compiler of its compatibility matrix.

{doc}`embedded-boards`
: How the embedded coverage track's example is built and captured on the dev
  VM.

```{toctree}
:maxdepth: 1

../architecture/index
../contributing
../release_process
bed-case-study/index
kmodcov-provisioning
embedded-boards
```
