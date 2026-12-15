// The bed case study's one product: the agent, on every unix and BusyBox host.
// Its class is in libs/gs_example/products.py; the keys after it are the
// class's fields.
[
  {
    name: 'agent',
    class: 'gs_example.products:AgentBinary',
    artifact: 'build/agent',
    stage_dir: '/opt/agent',
    uninstall: '/opt/agent/agent --uninstall; rm -f /opt/agent/agent',
    check: 'test -x /opt/agent/agent',
    cov_dir: '/var/cov/agent',
    match: { os_type: ['unix', 'busybox'] },
  },
]
