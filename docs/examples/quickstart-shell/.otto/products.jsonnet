// Both tools are staged into /tmp/quickstart on dut. Each writes its coverage
// counters under its own cov_dir, /tmp/<name> by default. A tool with something
// to stop stops it in uninstall; these are only files, so uninstall removes the
// file and leaves cov_dir. otto run cleanup removes the staged file either way,
// and cov_dir.
[
  {
    name: 'wordcount',
    kind: 'shell',
    artifact: 'build/src/wordcount/wordcount',
    stage_dir: '/tmp/quickstart',
    check: 'test -x /tmp/quickstart/wordcount',
    uninstall: 'rm -f /tmp/quickstart/wordcount',
    match: { id: 'dut' },
  },
  {
    name: 'shout',
    kind: 'shell',
    artifact: 'build/src/shout/shout',
    stage_dir: '/tmp/quickstart',
    check: 'test -x /tmp/quickstart/shout',
    uninstall: 'rm -f /tmp/quickstart/shout',
    match: { id: 'dut' },
  },
]
