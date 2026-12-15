// One declared product, attached to `dut`, so its details carry a
// `products:` line. Nothing is staged: these commands contact no host.
[
  {
    name: 'agent',
    kind: 'shell',
    artifact: 'build/agent',
    stage_dir: '/tmp/lab-inspection',
    match: { id: 'dut' },
  },
]
