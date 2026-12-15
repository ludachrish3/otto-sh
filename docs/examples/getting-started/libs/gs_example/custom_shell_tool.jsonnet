// The customization as a project declares it, in .otto/dev_tools.jsonnet.
[
  {
    name: 'trace-probe',
    class: 'gs_example.custom_shell_tool:CheckedProbe',
    artifact: 'tools/probe.sh',
    stage_dir: '/opt/agent/tools',
    install: 'chmod +x /opt/agent/tools/probe.sh',
    uninstall: 'rm -f /opt/agent/tools/probe.sh',
  },
]
