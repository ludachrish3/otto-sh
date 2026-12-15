// Needed only because qs_wordcount sets coverage: 'module': the coverage
// library, built from the vendored copy for dut's kernel, loaded on dut when
// the module installs, and unloaded by `otto run uninstall-tools` or
// `otto run cleanup`.
[
  {
    name: 'otto_kmodcov',
    kind: 'kmodcov',
    artifact: 'build/kmodcov/lib/otto_kmodcov.ko',
    source: 'third_party/otto_kmodcov',
    stage_dir: '/tmp',
    match: { id: 'dut' },
  },
]
