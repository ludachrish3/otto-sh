// The extension under test: loaded onto dut by `otto run install`, which then
// calls cov_init, and unloaded by `otto run uninstall`.
[
  {
    name: 'mathops',
    kind: 'embedded',
    artifact: 'build/ext/zephyr/mathops.stripped.llext',
    call_after_load: ['cov_init'],
    match: { id: 'dut' },
  },
]
