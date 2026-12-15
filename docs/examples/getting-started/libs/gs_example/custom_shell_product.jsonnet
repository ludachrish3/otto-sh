// The customization as a project declares it, in .otto/products.jsonnet.
[
  {
    name: 'agent',
    class: 'gs_example.custom_shell_product:SelfTestedAgent',
    artifact: 'build/agent',
    stage_dir: '/opt/agent',
    install: 'chmod +x /opt/agent/agent',
    check: 'test -x /opt/agent/agent',
    uninstall: 'rm -f /opt/agent/agent',
  },
]
