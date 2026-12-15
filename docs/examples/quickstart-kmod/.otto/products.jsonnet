// The module under test: otto loads it, unloads it and tests it from this
// entry. Its class is the kmod kind with one addition, --kmod-line passed to
// insmod (pylib/quickstart_kmod/products.py); a module of your own declares
// kind: 'kmod' instead, and the rest of the entry stays the same.
[
  {
    name: 'qs_wordcount',
    class: 'quickstart_kmod.products:QsWordcount',
    artifact: 'module/qs_wordcount.ko',
    stage_dir: '/tmp',
    match: { id: 'dut' },
    // Optional: how otto collects the module's coverage. A module built without
    // coverage leaves this line out and needs no otto_kmodcov. 'module' has
    // otto_kmodcov write the counters under cov_dir (/tmp/qs_wordcount by default).
    coverage: 'module',
  },
]
