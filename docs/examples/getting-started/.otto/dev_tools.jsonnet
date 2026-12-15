// The bed case study's one dev tool: a trace probe, staged beside the agent.
[
  {
    name: 'trace-probe',
    kind: 'shell',
    artifact: 'tools/probe.sh',
    stage_dir: '/opt/agent/tools',
    install: 'chmod +x /opt/agent/tools/probe.sh',
    uninstall: 'rm -f /opt/agent/tools/probe.sh',
    check: 'test -x /opt/agent/tools/probe.sh',
    match: { os_type: ['unix', 'busybox'] },
  },
]
